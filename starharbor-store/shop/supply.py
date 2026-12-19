"""下游供货（对接商户 / 分销）：其他站点从本站进货。

一个对接商户 = 一把 api_keys 记录 + reseller_accounts 扩展行（绑定一个钱包用户作为预存款账户）。
同一套核心（对接价、可见商品、IP 白名单、余额扣款、幂等、发卡）通过四种协议对外：

* starharbor：本站原生 HMAC API（/api/v1/...，X-Api-Key + 时间窗 + nonce 防重放）；
* acgfaka：  异次元发卡「店铺共享」兼容（POST 表单 /shared/...，app_id + md5 sign）；
* mcy：      萌次元 mcy-shop OpenApi 兼容（POST 表单 /plugin/open-api/...，Api-Id / Api-Signature 头）；
* dujiao：   独角数卡 Dujiao-Next 上游协议兼容（/api/v1/upstream/...，三头 HMAC-SHA256）。

供货范围：人民币、无 SKU 的本地商品（自动卡密与人工商品；人工商品付款后为“待发货”）。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from datetime import datetime, timezone

from flask import Response, g, jsonify, request
from werkzeug.security import generate_password_hash

from .common import APIError, digest, number, text, utc
from . import richtext

PROTOCOLS = {"starharbor": "星屿原生 API", "acgfaka": "异次元 acg-faka 店铺共享", "mcy": "萌次元 mcy-shop OpenApi", "dujiao": "独角数卡 Dujiao-Next"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS reseller_accounts(api_key_id INTEGER PRIMARY KEY REFERENCES api_keys(id),user_id INTEGER NOT NULL REFERENCES users(id),protocol TEXT NOT NULL DEFAULT 'starharbor',discount_bp INTEGER NOT NULL DEFAULT 10000 CHECK(discount_bp BETWEEN 1 AND 100000),all_products INTEGER NOT NULL DEFAULT 1,ip_whitelist TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reseller_prices(api_key_id INTEGER NOT NULL REFERENCES api_keys(id),product_id INTEGER NOT NULL REFERENCES products(id),price_cents INTEGER CHECK(price_cents IS NULL OR price_cents>=0),visible INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(api_key_id,product_id));
"""


def php_sign(data, key, drop_arrays=False):
    """PHP Str::generateSignature: drop sign & '' (and arrays for mcy-shop), ksort, raw k=v&..., + '&key=' + key, md5."""
    items = []
    for k in sorted(data):
        v = data[k]
        if k == "sign" or v is None or v == "" or (drop_arrays and isinstance(v, (list, dict))):
            continue
        items.append(f"{k}={v}")
    return hashlib.md5(("&".join(items) + "&key=" + str(key)).encode("utf-8")).hexdigest()


def dujiao_sign(secret, method, path, timestamp, body):
    message = f"{method}\n{path}\n{timestamp}\n{hashlib.md5(body).hexdigest()}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def yuan(cents):
    return f"{int(cents) / 100:.2f}"


def register(app, services):
    ns = services.namespace
    db, transaction, fail, body, success = ns["db"], ns["transaction"], ns["fail"], ns["body"], ns["success"]
    require_admin, rate_limit, encrypt, decrypt = ns["require_admin"], ns["rate_limit"], ns["encrypt"], ns["decrypt"]
    with app.app_context():
        db().executescript(SCHEMA)

    def note(kind):
        hook = ns.get("security_note")
        if hook: hook(kind)

    # ---------- core ----------
    def account_for_key(key_row):
        if key_row is None: return None
        return db().execute("SELECT r.*,k.name key_name,k.active key_active FROM reseller_accounts r JOIN api_keys k ON k.id=r.api_key_id WHERE r.api_key_id=?", (key_row["id"],)).fetchone()

    def check_ip(account):
        allowed = [x.strip() for x in (account["ip_whitelist"] or "").replace("\n", ",").split(",") if x.strip()]
        if not allowed: return
        try:
            ip = ipaddress.ip_address(request.remote_addr or "")
            if any(ip in ipaddress.ip_network(net, strict=False) for net in allowed): return
        except ValueError:
            pass
        raise APIError("来源 IP 不在对接白名单内", 403)

    def supply_price(account, product, override=None):
        if override is not None: return int(override)
        return (int(product["price_cents"]) * int(account["discount_bp"]) + 5000) // 10000

    def catalog(account, product_id=None):
        """Visible active products with stock and supply price for one reseller."""
        sql, args = "SELECT * FROM products WHERE active=1", []
        if product_id is not None: sql += " AND id=?"; args.append(int(product_id))
        rows = db().execute(sql + " ORDER BY id", args).fetchall()
        overrides = {r["product_id"]: r for r in db().execute("SELECT * FROM reseller_prices WHERE api_key_id=?", (account["api_key_id"],))}
        out = []
        base = app.config.get("PUBLIC_BASE_URL") or ""
        for value in ns["product_views"](rows):
            value["description_html"] = richtext.absolutize(value.get("description_html") or "", base)  # this site's cleaned copy, absolute picture URLs
            o = overrides.get(value["id"])
            visible = (o["visible"] == 1) if o is not None else bool(account["all_products"])
            if not visible: continue
            value["retail_price_cents"] = value["price_cents"]
            value["supply_price_cents"] = supply_price(account, value, o["price_cents"] if o is not None else None)
            out.append(value)
        return out

    def product_for(account, product_id):
        try: pid = int(str(product_id).strip())
        except (TypeError, ValueError): raise APIError("商品不存在", 404)
        items = catalog(account, pid)
        if not items: raise APIError("商品不存在或未开放对接", 404)
        return items[0]

    def balance(account):
        row = db().execute("SELECT balance_cents FROM wallet_accounts WHERE user_id=?", (account["user_id"],)).fetchone()
        return row["balance_cents"] if row else 0

    def buy(account, lines, request_no, email_address=None, notes=""):
        """Create, pay (from prepaid balance) and fulfil a reseller order. Idempotent per (key, request_no)."""
        request_no = str(request_no or "").strip()
        if not 1 <= len(request_no) <= 120: raise APIError("缺少幂等请求号（request_no / idempotency_key）")
        merged = {}
        for pid, qty in lines:
            pid, qty = number(int(pid), 1), number(int(qty), 1, 100)
            merged[pid] = merged.get(pid, 0) + qty
        if not 1 <= len(merged) <= 30: raise APIError("订单必须包含1至30种商品")
        fingerprint = digest(json.dumps(sorted(merged.items())))
        key_id = account["api_key_id"]
        owner = db().execute("SELECT email FROM users WHERE id=?", (account["user_id"],)).fetchone()
        address = (email_address or owner["email"]).strip().lower()[:254]
        token = secrets.token_urlsafe(32)
        with transaction() as conn:
            old = conn.execute("SELECT * FROM api_idempotency WHERE api_key_id=? AND idempotency_key=?", (key_id, request_no)).fetchone()
            if old:
                if old["request_hash"] != fingerprint: raise APIError("相同请求号不能用于不同订单", 409)
                return conn.execute("SELECT * FROM orders WHERE id=?", (old["order_id"],)).fetchone(), True
            priced, total = [], 0
            for pid, qty in sorted(merged.items()):
                item = product_for(account, pid)
                if item["stock"] < qty: raise APIError("库存不足", 409)
                priced.append((item, qty)); total += item["supply_price_cents"] * qty
            no = "SH" + datetime.now(timezone.utc).strftime("%Y%m%d") + secrets.token_hex(6).upper()
            oid = conn.execute("INSERT INTO orders(order_no,user_id,api_key_id,email,lookup_hash,order_token_hash,status,total_cents,notes,created_at,expires_at) VALUES(?,?,?,?,?,?,'pending',?,?,?,?)",
                               (no, account["user_id"], key_id, address, None, digest(token), total, text(notes or "", 2000), utc(), utc(app.config["ORDER_TTL"]))).lastrowid
            for item, qty in priced:
                conn.execute("INSERT INTO order_items(order_id,product_id,name,quantity,unit_cents,delivery_type) VALUES(?,?,?,?,?,?)", (oid, item["id"], item["name"], qty, item["supply_price_cents"], item["delivery_type"]))
                if item["delivery_type"] == "auto":
                    for card in conn.execute("SELECT id FROM cards WHERE product_id=? AND status='available' ORDER BY id LIMIT ?", (item["id"], qty)).fetchall():
                        conn.execute("UPDATE cards SET status='reserved',order_id=? WHERE id=?", (oid, card["id"]))
                else:
                    conn.execute("UPDATE products SET stock=stock-? WHERE id=?", (qty, item["id"]))
            if total > 0:
                ns["wallet_debit"](conn, account["user_id"], total, "order:" + str(oid))
                conn.execute("INSERT INTO payments(order_id,provider,payment_no,amount_cents,currency,status,created_at) VALUES(?,?,?,?,?,'succeeded',?)", (oid, "wallet", "WP" + secrets.token_hex(8).upper(), total, "CNY", utc()))
            conn.execute("INSERT INTO api_idempotency VALUES(?,?,?,?,?)", (key_id, request_no, fingerprint, oid, utc()))
            row = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            ns["fulfill_auto"](conn, row)
            return conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone(), False

    def cards_text(order_row):
        view = ns["order_view"](order_row, True)
        return "\n".join(d["content"] for d in view["deliveries"]), view

    ns.update(reseller_account_for_key=account_for_key, reseller_catalog=catalog, reseller_buy=buy, reseller_check_ip=check_ip)

    # ---------- native starharbor /api/v1 additions ----------
    def native_account():
        account = account_for_key(getattr(g, "api_key", None))
        if account is None: raise APIError("该 API key 不是对接商户", 403)
        check_ip(account)
        return account

    @app.get("/api/v1/products/<int:product_id>")
    def v1_product(product_id):
        account = account_for_key(getattr(g, "api_key", None))
        if account is None:
            row = db().execute("SELECT * FROM products WHERE id=? AND active=1", (product_id,)).fetchone()
            if not row: fail("商品不存在", 404)
            view = ns["product_view"](row)
            view["description_html"] = richtext.absolutize(view.get("description_html") or "", app.config.get("PUBLIC_BASE_URL") or "")
            return success(product=view)
        check_ip(account)
        return success(product=product_for(account, product_id))

    @app.get("/api/v1/balance")
    def v1_balance():
        account = native_account()
        return success(balance_cents=balance(account), currency="CNY")

    @app.post("/api/v1/balance/topup")
    def v1_topup():
        account = native_account(); data = body()
        amount = number(data.get("amount_cents"), 1, 10000000)
        owner = db().execute("SELECT email FROM users WHERE id=?", (account["user_id"],)).fetchone()
        no, token = ns["wallet_create_topup"](account["user_id"], owner["email"], amount, account["api_key_id"])
        return success(order=ns["order_view"](ns["order_by_no"](no)), order_token=token)

    @app.get("/api/v1/orders/<no>/cards")
    def v1_cards(no):
        row = ns["order_by_no"](no); ns["authorize_order"](row)
        content, view = cards_text(row)
        return success(order_no=no, status=view["status"], cards=[x for x in content.split("\n") if x], deliveries=view["deliveries"])

    # ---------- acg-faka 店铺共享兼容 ----------
    def acg_reply(data=None, msg="success", code=200):
        payload = {"code": code, "msg": msg}
        if data is not None: payload["data"] = data
        return jsonify(payload)

    def acg_auth():
        form = request.form.to_dict()
        app_id = form.get("app_id", "")
        if not str(app_id).isdigit(): raise APIError("商户ID不存在")
        key = db().execute("SELECT * FROM api_keys WHERE id=? AND active=1", (int(app_id),)).fetchone()
        account = account_for_key(key)
        if account is None or account["protocol"] != "acgfaka": raise APIError("商户ID不存在")
        expected = php_sign(form, decrypt(key["secret_enc"]))
        if not isinstance(form.get("sign"), str) or not hmac.compare_digest(expected, form["sign"].lower()):
            note("api_signature"); raise APIError("密钥错误")
        check_ip(account)
        return account, form

    def acg_route(path, handler):
        def view():
            try:
                rate_limit("supply-acg", 600, 60)
                account, form = acg_auth()
                return handler(account, form)
            except APIError as exc:
                return acg_reply(msg=exc.message, code=0)
        app.add_url_rule(path, "acg_" + path.strip("/").replace("/", "_"), view, methods=["POST"])

    def acg_item(account, p, detail=False):
        row = {"id": p["id"], "name": p["name"], "code": str(p["id"]), "price": yuan(p["retail_price_cents"]), "user_price": yuan(p["supply_price_cents"]),
               "factory_price": yuan(p["supply_price_cents"]), "stock": int(p["stock"]), "delivery_way": 0 if p["delivery_type"] == "auto" else 1,
               "draft_status": 0, "contact_type": 0, "password_status": 0, "minimum": 0, "maximum": 0, "seckill_status": 0,
               "cover": p.get("image_url") or "", "description": p.get("description_html") or ""}
        if detail: row.update(config={}, widget=None)
        return row

    def acg_items(account, form):
        cats = {r["id"]: r["name"] for r in db().execute("SELECT id,name FROM categories")}
        groups = {}
        for p in catalog(account):
            cid = p["category_id"] or 0
            groups.setdefault(cid, {"id": cid, "name": cats.get(cid, "未分类"), "children": []})["children"].append(acg_item(account, p))
        return acg_reply(list(groups.values()))

    def acg_code(form, *names):
        for n in names:
            if form.get(n): return form[n]
        raise APIError("商品代码不能为空")

    def acg_qty(form, key="num"):
        try: q = int(form.get(key, "1"))
        except ValueError: raise APIError("购买数量不正确")
        if not 1 <= q <= 100: raise APIError("购买数量不正确")
        return q

    def acg_trade(account, form):
        p = product_for(account, acg_code(form, "shared_code", "code"))
        qty = acg_qty(form)
        request_no = form.get("request_no") or ("acg-" + digest(json.dumps(sorted(form.items())))[:24])
        try:
            row, _ = buy(account, [(p["id"], qty)], request_no)
        except APIError as exc:
            if exc.status == 402: raise APIError("余额不足")
            raise
        content, view = cards_text(row)
        stock = product_for(account, p["id"])["stock"]
        return acg_reply({"url": None, "amount": yuan(row["total_cents"]), "tradeNo": row["order_no"], "secret": content or "商品正在发货中，请稍后查询",
                          "stock": str(stock), "delivery_status": 1 if view["status"] == "fulfilled" else 0})

    def acg_query(account, form):
        no = form.get("tradeNo") or form.get("trade_no") or ""
        row = db().execute("SELECT * FROM orders WHERE order_no=? AND api_key_id=?", (no, account["api_key_id"])).fetchone()
        if not row: raise APIError("订单不存在")
        content, view = cards_text(row)
        return acg_reply({"secret": content, "widget": None, "status": 1 if view["status"] in ("paid", "fulfilled") else 0,
                          "delivery_status": 1 if view["status"] == "fulfilled" else 0, "request_no": ""})

    def acg_query_by_request(account, form):
        rid = form.get("request_no", "")
        hit = db().execute("SELECT o.* FROM api_idempotency i JOIN orders o ON o.id=i.order_id WHERE i.api_key_id=? AND i.idempotency_key=?", (account["api_key_id"], rid)).fetchone()
        if not hit: return acg_reply({"found": False})
        content, view = cards_text(hit)
        return acg_reply({"found": True, "trade_no": hit["order_no"], "secret": content, "widget": None, "status": 1,
                          "delivery_status": 1 if view["status"] == "fulfilled" else 0, "request_no": rid})

    acg_route("/shared/authentication/connect", lambda a, f: acg_reply({"shopName": ns["shop_info"]()["name"], "balance": yuan(balance(a))}))
    acg_route("/shared/commodity/items", acg_items)
    acg_route("/shared/commodity/item", lambda a, f: acg_reply(acg_item(a, product_for(a, acg_code(f, "code", "sharedCode")), True)))
    acg_route("/shared/commodity/inventory", lambda a, f: (lambda p: acg_reply({"count": int(p["stock"]), "delivery_way": 0 if p["delivery_type"] == "auto" else 1, "draft_status": 0, "price": yuan(p["retail_price_cents"]), "user_price": yuan(p["supply_price_cents"]), "config": "", "factory_price": yuan(p["supply_price_cents"]), "is_category": False}))(product_for(a, acg_code(f, "sharedCode", "shared_code", "code"))))
    acg_route("/shared/commodity/inventoryState", lambda a, f: (lambda p, q: acg_reply([]) if p["stock"] >= q else acg_reply(msg="库存不足", code=0))(product_for(a, acg_code(f, "shared_code", "code")), acg_qty(f)))
    acg_route("/shared/commodity/stock", lambda a, f: acg_reply({"stock": str(int(product_for(a, acg_code(f, "code")) ["stock"]))}))
    acg_route("/shared/commodity/valuation", lambda a, f: (lambda p, q: acg_reply({"price": yuan(p["supply_price_cents"] * q), "currency_code": "CNY"}))(product_for(a, acg_code(f, "code")), acg_qty(f)))
    acg_route("/shared/commodity/trade", acg_trade)
    acg_route("/shared/commodity/query", acg_query)
    acg_route("/shared/commodity/queryByRequest", acg_query_by_request)

    # ---------- mcy-shop OpenApi 兼容 ----------
    def mcy_route(path, handler):
        def view():
            try:
                rate_limit("supply-mcy", 600, 60)
                app_id = request.headers.get("Api-Id", "")
                if not app_id.isdigit(): raise APIError("鉴权失败")
                key = db().execute("SELECT * FROM api_keys WHERE id=? AND active=1", (int(app_id),)).fetchone()
                account = account_for_key(key)
                if account is None or account["protocol"] != "mcy": raise APIError("鉴权失败")
                form = request.form.to_dict()
                expected = php_sign(form, decrypt(key["secret_enc"]), drop_arrays=True)
                if not hmac.compare_digest(expected, request.headers.get("Api-Signature", "").lower()):
                    note("api_signature"); raise APIError("签名错误")
                check_ip(account)
                return jsonify(code=200, msg="success", data=handler(account, form))
            except APIError as exc:
                return jsonify(code=0, msg=exc.message)
        app.add_url_rule("/plugin/open-api/" + path, "mcy_" + path.replace("/", "_"), view, methods=["POST"])

    def mcy_item(account, p):
        cats = {r["id"]: r["name"] for r in db().execute("SELECT id,name FROM categories")}
        return {"id": p["id"], "name": p["name"], "introduce": p.get("description_html") or "", "picture_url": p.get("image_url") or "", "widget": "",
                "category": {"name": cats.get(p["category_id"], "未分类")},
                "sku": [{"id": p["id"], "name": "默认", "picture_url": p.get("image_url") or "", "stock_price": yuan(p["supply_price_cents"]), "stock": int(p["stock"])}]}

    def mcy_qty(form):
        try: q = int(form.get("quantity", "1"))
        except ValueError: raise APIError("数量不正确")
        if not 1 <= q <= 100: raise APIError("数量不正确")
        return q

    def mcy_trade(account, form):
        p = product_for(account, form.get("sku_id")); qty = mcy_qty(form)
        trade_no = form.get("trade_no", "")
        if not trade_no: raise APIError("缺少 trade_no")
        try: row, _ = buy(account, [(p["id"], qty)], "mcy-" + trade_no)
        except APIError as exc:
            if exc.status == 402: raise APIError("余额不足")
            raise
        content, view = cards_text(row)
        return {"trade_no": row["order_no"], "amount": yuan(row["total_cents"]), "contents": content or "商品正在发货中"}

    mcy_route("connect", lambda a, f: {"username": a["key_name"], "balance": yuan(balance(a))})
    mcy_route("items", lambda a, f: [mcy_item(a, p) for p in catalog(a)])
    mcy_route("item", lambda a, f: mcy_item(a, product_for(a, f.get("id"))))
    mcy_route("sku/stock", lambda a, f: {"stock": int(product_for(a, f.get("sku_id"))["stock"])})
    mcy_route("sku/state", lambda a, f: {"state": product_for(a, f.get("sku_id"))["stock"] >= mcy_qty(f)})
    mcy_route("amount", lambda a, f: {"amount": yuan(product_for(a, f.get("sku_id"))["supply_price_cents"] * mcy_qty(f))})
    mcy_route("trade", mcy_trade)

    # ---------- Dujiao-Next 上游协议兼容 ----------
    def dj_error(status, code, message):
        return jsonify(ok=False, error_code=code, error_message=message), status

    def dj_auth():
        key_text = request.headers.get("Dujiao-Next-Api-Key", ""); ts = request.headers.get("Dujiao-Next-Timestamp", ""); sig = request.headers.get("Dujiao-Next-Signature", "")
        if not key_text or not ts or not sig: return None, dj_error(401, "missing_auth_headers", "missing authentication headers")
        if not ts.lstrip("-").isdigit() or abs(int(time.time()) - int(ts)) > 60: return None, dj_error(401, "timestamp_expired", "timestamp expired")
        key = db().execute("SELECT * FROM api_keys WHERE key_hash=? AND active=1", (digest(key_text),)).fetchone()
        account = account_for_key(key)
        if account is None or account["protocol"] != "dujiao": return None, dj_error(403, "invalid_api_key", "api key is invalid or disabled")
        expected = dujiao_sign(decrypt(key["secret_enc"]), request.method, request.path, ts, request.get_data(cache=True))
        if not hmac.compare_digest(expected, sig.lower()):
            note("api_signature"); return None, dj_error(401, "invalid_signature", "signature verification failed")
        try: check_ip(account)
        except APIError as exc: return None, dj_error(403, "ip_not_allowed", exc.message)
        return account, None

    def dj_product(p):
        return {"id": p["id"], "title": {"zh-CN": p["name"]}, "description": {"zh-CN": p.get("summary") or ""}, "content": {"zh-CN": p.get("description_html") or ""}, "price_amount": yuan(p["supply_price_cents"]),
                "category_id": p["category_id"] or 0, "images": [p["image_url"]] if p.get("image_url") else [], "is_active": True, "stock_status": "in_stock" if p["stock"] > 0 else "out_of_stock",
                "stock_quantity": int(p["stock"]), "fulfillment_type": "auto" if p["delivery_type"] == "auto" else "manual",
                "skus": [{"id": p["id"], "sku_code": p.get("slug") or str(p["id"]), "price_amount": yuan(p["supply_price_cents"]), "stock_quantity": int(p["stock"]), "is_active": True, "spec_values": {}}]}

    def dj_order(account, row):
        content, view = cards_text(row)
        status = {"fulfilled": "delivered", "paid": "paid", "pending": "pending_payment"}.get(view["status"], "canceled")
        out = {"ok": True, "order_id": row["id"], "order_no": row["order_no"], "status": status, "amount": yuan(row["total_cents"]), "refunded_amount": "0.00", "currency": "CNY",
               "items": [{"product_id": i["product_id"], "sku_id": i["product_id"], "title": i["name"], "quantity": i["quantity"], "unit_price": yuan(i["unit_cents"]), "total_price": yuan(i["unit_cents"] * i["quantity"]), "fulfillment_type": i["delivery_type"]} for i in view["items"]]}
        if view["status"] == "fulfilled":
            out["fulfillment"] = {"type": "auto", "status": "delivered", "payload": content, "delivered_at": view["deliveries"][0]["created_at"] if view["deliveries"] else None}
        return out

    def dj_route(rule, methods, endpoint):
        def deco(fn):
            def view(**kwargs):
                rate_limit("supply-dujiao", 600, 60)
                account, error = dj_auth()
                if error: return error
                try: return fn(account, **kwargs)
                except APIError as exc:
                    code = {402: "insufficient_balance", 404: "product_unavailable", 409: "insufficient_stock"}.get(exc.status, "bad_request")
                    return dj_error(exc.status if exc.status in (402, 404, 409) else 400, code, exc.message)
            app.add_url_rule("/api/v1/upstream" + rule, endpoint, view, methods=methods)
            return fn
        return deco

    @dj_route("/ping", ["POST"], "dj_ping")
    def dj_ping(account):
        return jsonify(ok=True, site_name=ns["shop_info"]()["name"], protocol_version="1.0", user_id=account["user_id"], balance=yuan(balance(account)), currency="CNY", member_level=None)

    @dj_route("/categories", ["GET"], "dj_categories")
    def dj_categories(account):
        return jsonify(ok=True, categories=[{"id": r["id"], "name": r["name"], "parent_id": 0} for r in db().execute("SELECT id,name FROM categories ORDER BY id")], product_category_filter=False, product_updated_after_filter=False)

    @dj_route("/products", ["GET"], "dj_products")
    def dj_products(account):
        try: page = max(1, int(request.args.get("page", "1"))); size = min(100, max(1, int(request.args.get("page_size", "50"))))
        except ValueError: raise APIError("bad page")
        items = catalog(account)
        return jsonify(ok=True, items=[dj_product(p) for p in items[(page - 1) * size: page * size]], total=len(items), page=page, page_size=size, includes_inactive=False)

    @dj_route("/products/<pid>", ["GET"], "dj_product_detail")
    def dj_product_detail(account, pid):
        return jsonify(ok=True, product=dj_product(product_for(account, pid)))

    @dj_route("/orders", ["POST"], "dj_create_order")
    def dj_create(account):
        data = request.get_json(silent=True)
        if not isinstance(data, dict): raise APIError("invalid request body")
        sku, qty, no = data.get("sku_id"), data.get("quantity"), data.get("downstream_order_no")
        if isinstance(sku, bool) or not isinstance(sku, int) or isinstance(qty, bool) or not isinstance(qty, int) or qty < 1: raise APIError("invalid order parameters")
        if not isinstance(no, str) or not no.strip(): raise APIError("downstream_order_no required")
        row, _ = buy(account, [(sku, qty)], "dj-" + no.strip())
        o = dj_order(account, row)
        return jsonify(ok=True, order_id=o["order_id"], order_no=o["order_no"], status=o["status"], amount=o["amount"], currency="CNY")

    @dj_route("/orders/<oid>", ["GET"], "dj_get_order")
    def dj_get(account, oid):
        if oid.isdigit(): row = db().execute("SELECT * FROM orders WHERE id=? AND api_key_id=?", (int(oid), account["api_key_id"])).fetchone()
        else: row = db().execute("SELECT * FROM orders WHERE order_no=? AND api_key_id=?", (oid, account["api_key_id"])).fetchone()
        if not row: return dj_error(404, "order_not_found", "order not found")
        return jsonify(dj_order(account, row))

    @dj_route("/orders/<oid>/cancel", ["POST"], "dj_cancel_order")
    def dj_cancel(account, oid):
        return dj_error(409, "cancel_not_allowed", "order cannot be canceled in current status")

    # ---------- admin ----------
    def account_view(row):
        key = db().execute("SELECT id,name,prefix,active,created_at FROM api_keys WHERE id=?", (row["api_key_id"],)).fetchone()
        user = db().execute("SELECT email FROM users WHERE id=?", (row["user_id"],)).fetchone()
        return {"id": row["api_key_id"], "name": key["name"], "prefix": key["prefix"], "active": bool(key["active"]), "protocol": row["protocol"], "protocol_name": PROTOCOLS.get(row["protocol"], row["protocol"]),
                "discount_bp": row["discount_bp"], "all_products": bool(row["all_products"]), "ip_whitelist": row["ip_whitelist"], "wallet_email": user["email"] if user else "",
                "balance_cents": balance(row), "created_at": row["created_at"],
                "app_id": str(row["api_key_id"]) if row["protocol"] in ("acgfaka", "mcy") else None}

    def parse_common(data, partial=False):
        out = {}
        if not partial or "discount_bp" in data: out["discount_bp"] = number(data.get("discount_bp", 10000), 1, 100000)
        if not partial or "all_products" in data:
            v = data.get("all_products", True)
            if not isinstance(v, bool): fail("可见范围参数不合法")
            out["all_products"] = int(v)
        if not partial or "ip_whitelist" in data:
            raw = text(data.get("ip_whitelist", "") or "", 2000)
            nets = [x.strip() for x in raw.replace("\n", ",").split(",") if x.strip()]
            for n in nets:
                try: ipaddress.ip_network(n, strict=False)
                except ValueError: fail(f"白名单地址不合法：{n}")
            out["ip_whitelist"] = ",".join(nets)
        return out

    @app.get("/api/admin/resellers")
    def admin_resellers():
        require_admin()
        return success(items=[account_view(r) for r in db().execute("SELECT * FROM reseller_accounts ORDER BY api_key_id DESC")], protocols=[{"id": k, "name": v} for k, v in PROTOCOLS.items()])

    @app.post("/api/admin/resellers")
    def admin_create_reseller():
        admin = require_admin(); data = body()
        name = text(data.get("name", ""), 100)
        if not name: fail("对接商户名称必填")
        protocol = data.get("protocol", "starharbor")
        if protocol not in PROTOCOLS: fail("对接协议不合法")
        common = parse_common(data)
        api_key, secret = "sk_" + secrets.token_urlsafe(24), secrets.token_urlsafe(40)
        with transaction() as conn:
            kid = conn.execute("INSERT INTO api_keys(name,key_hash,secret_enc,prefix,created_at) VALUES(?,?,?,?,?)", (name, digest(api_key), encrypt(secret), api_key[:11], utc())).lastrowid
            mail = f"reseller-{kid}-{secrets.token_hex(3)}@reseller.invalid"
            uid = conn.execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,?,?)", (mail, generate_password_hash(secrets.token_urlsafe(32)), "user", utc())).lastrowid
            conn.execute("INSERT INTO reseller_accounts(api_key_id,user_id,protocol,discount_bp,all_products,ip_whitelist,created_at) VALUES(?,?,?,?,?,?,?)", (kid, uid, protocol, common["discount_bp"], common["all_products"], common["ip_whitelist"], utc()))
            conn.execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (admin["id"], "reseller.create", str(kid), utc()))
        creds = {"api_key": api_key, "api_secret": secret}
        if protocol in ("acgfaka", "mcy"): creds = {"app_id": str(kid), "app_key": secret, "api_key": api_key}
        row = db().execute("SELECT * FROM reseller_accounts WHERE api_key_id=?", (kid,)).fetchone()
        return success(reseller=account_view(row), credentials=creds)

    @app.put("/api/admin/resellers/<int:kid>")
    def admin_update_reseller(kid):
        admin = require_admin(); data = body(); common = parse_common(data, partial=True)
        with transaction() as conn:
            if not conn.execute("SELECT 1 FROM reseller_accounts WHERE api_key_id=?", (kid,)).fetchone(): fail("对接商户不存在", 404)
            for k, v in common.items(): conn.execute(f"UPDATE reseller_accounts SET {k}=? WHERE api_key_id=?", (v, kid))
            if "active" in data:
                if not isinstance(data["active"], bool): fail("状态不合法")
                conn.execute("UPDATE api_keys SET active=? WHERE id=?", (int(data["active"]), kid))
            if "prices" in data:
                prices = data["prices"]
                if not isinstance(prices, list) or len(prices) > 2000: fail("对接价列表不合法")
                for item in prices:
                    if not isinstance(item, dict): fail("对接价列表不合法")
                    pid = number(item.get("product_id"), 1)
                    price = item.get("price_cents")
                    if price is not None: price = number(price, 0)
                    visible = item.get("visible", True)
                    if not isinstance(visible, bool): fail("可见参数不合法")
                    if price is None and visible == bool(conn.execute("SELECT all_products FROM reseller_accounts WHERE api_key_id=?", (kid,)).fetchone()[0]):
                        conn.execute("DELETE FROM reseller_prices WHERE api_key_id=? AND product_id=?", (kid, pid))
                    else:
                        conn.execute("INSERT OR REPLACE INTO reseller_prices(api_key_id,product_id,price_cents,visible) VALUES(?,?,?,?)", (kid, pid, price, int(visible)))
            conn.execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (admin["id"], "reseller.update", str(kid), utc()))
        return admin_reseller_detail(kid)

    @app.get("/api/admin/resellers/<int:kid>")
    def admin_reseller_detail(kid):
        require_admin()
        row = db().execute("SELECT * FROM reseller_accounts WHERE api_key_id=?", (kid,)).fetchone()
        if not row: fail("对接商户不存在", 404)
        overrides = {r["product_id"]: dict(r) for r in db().execute("SELECT * FROM reseller_prices WHERE api_key_id=?", (kid,))}
        products = []
        for p in ns["product_views"](db().execute("SELECT * FROM products WHERE active=1 ORDER BY id")):
            o = overrides.get(p["id"])
            products.append({"id": p["id"], "name": p["name"], "retail_price_cents": p["price_cents"], "stock": p["stock"],
                             "override_cents": o["price_cents"] if o else None, "visible": (o["visible"] == 1) if o else bool(row["all_products"]),
                             "supply_price_cents": supply_price(row, p, o["price_cents"] if o else None)})
        return success(reseller=account_view(row), products=products)

    @app.post("/api/admin/resellers/<int:kid>/balance")
    def admin_reseller_balance(kid):
        admin = require_admin(); data = body()
        if data.get("confirmed") is not True: fail("调整余额需二次确认")
        delta = data.get("amount_cents")
        if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0 or abs(delta) > 10000000: fail("调整金额不合法")
        note = text(data.get("note", ""), 200)
        with transaction() as conn:
            row = conn.execute("SELECT * FROM reseller_accounts WHERE api_key_id=?", (kid,)).fetchone()
            if not row: fail("对接商户不存在", 404)
            ref = "adjust:" + secrets.token_hex(8)
            if delta > 0: ns["wallet_credit"](conn, row["user_id"], delta, "adjustment", ref)
            else:
                acct = ns["wallet_ensure_account"](conn, row["user_id"])
                if acct["balance_cents"] + delta < 0: fail("余额不足以扣减", 409)
                ns["wallet_credit"](conn, row["user_id"], delta, "adjustment", ref)
            conn.execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (admin["id"], "reseller.balance", f"{kid}:{delta}:{note}"[:120], utc()))
        return admin_reseller_detail(kid)

    @app.post("/api/admin/resellers/<int:kid>/rotate")
    def admin_reseller_rotate(kid):
        admin = require_admin(); data = body()
        if data.get("confirmed") is not True: fail("重置密钥需二次确认")
        row = db().execute("SELECT * FROM reseller_accounts WHERE api_key_id=?", (kid,)).fetchone()
        if not row: fail("对接商户不存在", 404)
        api_key, secret = "sk_" + secrets.token_urlsafe(24), secrets.token_urlsafe(40)
        with transaction() as conn:
            conn.execute("UPDATE api_keys SET key_hash=?,secret_enc=?,prefix=? WHERE id=?", (digest(api_key), encrypt(secret), api_key[:11], kid))
            conn.execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (admin["id"], "reseller.rotate", str(kid), utc()))
        creds = {"api_key": api_key, "api_secret": secret}
        if row["protocol"] in ("acgfaka", "mcy"): creds = {"app_id": str(kid), "app_key": secret, "api_key": api_key}
        return success(credentials=creds)
