"""上游货源（本站从其他站点进货）。

结构：
* 适配器（Adapter 子类）只负责协议：ping / list_products / buy / query，统一返回本模块的字典格式；
* 站点、导入商品、加价、同步、采购任务（upstream_jobs）与交付由本模块的服务代码处理；
* 所有出站请求经 netguard.request（仅 http/https、超时、禁止内网与重定向）。

下单策略：每个采购任务自动尝试一次，绝不自动重试；超时、断连、响应异常、上游拒绝一律转为
「待处理」，由管理员在后台核对上游订单后手动重试或人工交付。手动重试沿用同一个本地幂等号
（starharbor/acg-faka 的 request_no、Dujiao 的 downstream_order_no 由上游按号去重；mcy-shop
的 trade_no 是否被上游去重未经核实，重试前务必先到上游核对）。
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlsplit

from flask import g, request

from . import images, netguard, richtext
from .common import APIError, number, text, utc
from .supply import dujiao_sign, php_sign

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS upstream_sites(id INTEGER PRIMARY KEY,name TEXT NOT NULL,protocol TEXT NOT NULL,base_url TEXT NOT NULL,cred_id_enc TEXT NOT NULL,cred_secret_enc TEXT NOT NULL,markup_type TEXT NOT NULL DEFAULT 'percent' CHECK(markup_type IN ('percent','fixed')),markup_value INTEGER NOT NULL DEFAULT 0,sync_minutes INTEGER NOT NULL DEFAULT 30,active INTEGER NOT NULL DEFAULT 1,last_sync_at TEXT,last_error TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS upstream_products(product_id INTEGER PRIMARY KEY REFERENCES products(id),site_id INTEGER NOT NULL REFERENCES upstream_sites(id),remote_id TEXT NOT NULL,remote_name TEXT NOT NULL DEFAULT '',cost_cents INTEGER,remote_stock INTEGER,markup_type TEXT NOT NULL DEFAULT 'percent',markup_value INTEGER NOT NULL DEFAULT 0,synced_at TEXT,UNIQUE(site_id,remote_id));
CREATE TABLE IF NOT EXISTS upstream_jobs(id INTEGER PRIMARY KEY,order_id INTEGER NOT NULL REFERENCES orders(id),product_id INTEGER NOT NULL REFERENCES products(id),site_id INTEGER NOT NULL REFERENCES upstream_sites(id),remote_id TEXT NOT NULL,quantity INTEGER NOT NULL,request_no TEXT NOT NULL UNIQUE,status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','waiting','done','failed')),remote_order_no TEXT NOT NULL DEFAULT '',attempts INTEGER NOT NULL DEFAULT 0,last_error TEXT NOT NULL DEFAULT '',note TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(order_id,product_id));
CREATE INDEX IF NOT EXISTS idx_upstream_jobs_status ON upstream_jobs(status,updated_at);
"""


def ensure_columns(conn):
    """Idempotent: upstream_products.remote_image (the remote picture URL, kept for later re-download)."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(upstream_products)")}
    if columns and "remote_image" not in columns:
        conn.execute("ALTER TABLE upstream_products ADD COLUMN remote_image TEXT NOT NULL DEFAULT ''")
    # description sync bookkeeping: remote_desc_hash = sha256 of the raw upstream description last applied
    # ('' = never / incomplete, retry); desc_hash = sha256 of products.description as written by the import.
    # A local description whose hash differs from desc_hash was edited by an admin and is never overwritten.
    if columns and "remote_desc_hash" not in columns:
        conn.execute("ALTER TABLE upstream_products ADD COLUMN remote_desc_hash TEXT NOT NULL DEFAULT ''")
    if columns and "desc_hash" not in columns:
        conn.execute("ALTER TABLE upstream_products ADD COLUMN desc_hash TEXT NOT NULL DEFAULT ''")


def scrubber_for(base_url, site_name=""):
    host = (urlsplit(base_url).hostname or "").lower()
    return richtext.Scrubber([host] if host else [], [site_name] if site_name else [], emails=True)


def clean_description(value, base_url):
    """Legacy plain-text cleaner (kept to recognise descriptions imported before rich text was supported).
    Plain text for buyers: strip HTML (remote <img> are dropped, never hot-linked) and every mention of
    the upstream host, so the supplier cannot be identified from the product page."""
    if isinstance(value, dict): value = value.get("zh-CN") or value.get("zh") or next(iter(value.values()), "")
    value = str(value or "")
    if "<" in value and ">" in value:
        value = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", value)
        value = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", value)
        value = re.sub(r"<[^>]+>", "", value)
    value = html.unescape(value)
    host = (urlsplit(base_url).hostname or "").lower()
    if host:
        bare = host[4:] if host.startswith("www.") else host
        h = re.escape(bare)
        value = re.sub(r"(?i)(?:https?:)?//(?:[a-z0-9-]+\.)*" + h + r"(?::\d+)?[^\s\"'<>()]*", "", value)
        value = re.sub(r"(?i)(?<![a-z0-9.\-/])(?:[a-z0-9-]+\.)*" + h + r"(?![a-z0-9\-]|\.[a-z0-9])", "", value)
    value = re.sub(r"[ \t]+\n", "\n", value)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def _image_http(method, url, **kwargs):
    return _http(method, url, **kwargs)  # late-bound so tests patching _http also cover image downloads


class UpstreamError(Exception):
    """kind: rejected (上游明确拒绝，未成交) | uncertain (可能已成交，需人工核对) | unsupported"""
    def __init__(self, message, kind="uncertain"):
        super().__init__(message); self.message, self.kind = message, kind


def _http(method, url, **kwargs):
    """Single guarded request (patched in tests)."""
    return netguard.request(method, url, **kwargs)


def _cents(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not d.is_finite() or d < 0: return None
    return int((d * 100).to_integral_value())


def _stock(value):
    if isinstance(value, bool): return None
    if isinstance(value, int): return max(0, value)
    if isinstance(value, str) and value.strip().isdigit(): return int(value.strip())
    return None  # 文字库存（如“大量”）记为未知


def _json(response):
    try:
        data = response.json()
    except ValueError:
        raise UpstreamError("上游响应不是 JSON", "uncertain")
    if not isinstance(data, (dict, list)): raise UpstreamError("上游响应格式不正确", "uncertain")
    return data


class Adapter:
    protocol = ""
    supports_query = False
    cred_labels = ("凭据 ID", "凭据密钥")

    def __init__(self, base_url, cred_id, cred_secret):
        self.base = base_url.rstrip("/"); self.cred_id = cred_id; self.secret = cred_secret

    def img(self, src):
        """Absolute URL for a remote picture field (relative paths are joined to the upstream site root)."""
        url = images.resolve(self.base, src)
        return "" if url.lower().split("?")[0].endswith("/favicon.ico") else url  # acg-faka placeholder = no picture

    def ping(self): raise NotImplementedError
    def list_products(self): raise NotImplementedError
    def describe(self, item):
        """Full description from the single-item endpoint (only used when the listing returned none)."""
        return ""
    def buy(self, remote_id, quantity, request_no): raise NotImplementedError
    def query(self, remote_order_no, request_no): raise UpstreamError("该协议不支持查单", "unsupported")

    def call(self, method, path, **kwargs):
        try:
            return _http(method, self.base + path, **kwargs)
        except netguard.BlockedDestination as exc:
            raise UpstreamError(str(exc), "rejected")
        except Exception as exc:  # timeout / connection reset / body too large
            raise UpstreamError(f"连接上游失败：{type(exc).__name__}", "uncertain")


class StarharborAdapter(Adapter):
    protocol, supports_query = "starharbor", True
    cred_labels = ("API Key", "API Secret")

    def _signed(self, method, path, payload=None):
        body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        ts, nonce = str(int(time.time())), secrets.token_hex(16)
        canonical = "\n".join((method, path, ts, nonce, hashlib.sha256(body).hexdigest()))
        headers = {"X-Api-Key": self.cred_id, "X-Timestamp": ts, "X-Nonce": nonce, "Accept": "application/json",
                   "X-Signature": hmac.new(self.secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()}
        if payload is not None: headers["Content-Type"] = "application/json"
        r = self.call(method, path, data=body if payload is not None else None, headers=headers)
        data = _json(r)
        if not isinstance(data, dict) or data.get("ok") is not True:
            msg = data.get("error") if isinstance(data, dict) else ""
            raise UpstreamError(f"上游拒绝：{msg or r.status_code}", "uncertain" if r.status_code >= 500 else "rejected")
        return data

    def ping(self):
        d = self._signed("GET", "/api/v1/balance")
        return {"balance_cents": d.get("balance_cents"), "name": "星屿站点"}

    def list_products(self):
        d = self._signed("GET", "/api/v1/products")
        return [{"id": str(p["id"]), "name": p.get("name", ""), "description": p.get("description_html") or p.get("description", ""), "description_alt": p.get("description", ""),
                 "cost_cents": int(p.get("supply_price_cents", p.get("price_cents", 0))), "stock": _stock(p.get("stock")), "category": str(p.get("category_id") or ""),
                 "image": self.img(p.get("image_url") or p.get("image"))}
                for p in d.get("items", []) if isinstance(p, dict) and "id" in p]

    def _result(self, order):
        content = "\n".join(x.get("content", "") for x in order.get("deliveries") or [])
        state = "delivered" if order.get("status") == "fulfilled" and content else ("waiting" if order.get("status") in ("paid", "pending", "fulfilled") else "failed")
        return {"state": state, "remote_order_no": order.get("order_no", ""), "cards": content, "amount_cents": order.get("total_cents")}

    def buy(self, remote_id, quantity, request_no):
        d = self._signed("POST", "/api/v1/orders", {"idempotency_key": request_no, "items": [{"product_id": int(remote_id), "quantity": int(quantity)}]})
        return self._result(d.get("order") or {})

    def query(self, remote_order_no, request_no):
        return self._result(self._signed("GET", "/api/v1/orders/" + remote_order_no).get("order") or {})


class AcgFakaAdapter(Adapter):
    """异次元发卡店铺共享：POST 表单 + app_id + sign（已按官方文档与 acg-faka 源码 Str::generateSignature 核实）。"""
    protocol, supports_query = "acgfaka", True
    cred_labels = ("商户 ID（app_id）", "商户密钥（app_key）")

    def post(self, path, data=None):
        form = {k: v for k, v in (data or {}).items() if v is not None}
        form["app_id"] = self.cred_id
        form["sign"] = php_sign(form, self.secret)
        r = self.call("POST", path, data=form, headers={"Accept": "application/json"})
        body = _json(r)
        if not isinstance(body, dict) or "code" not in body: raise UpstreamError("上游响应缺少 code", "uncertain")
        if body.get("code") != 200:
            msg = str(body.get("msg") or "上游返回失败")
            raise UpstreamError("上游拒绝：" + msg, "duplicate" if "request ID already exists" in msg else "rejected")
        return body.get("data")

    def ping(self):
        d = self.post("/shared/authentication/connect") or {}
        return {"name": d.get("shopName", ""), "balance": d.get("balance")}

    def list_products(self):
        out = []
        for group in self.post("/shared/commodity/items") or []:
            for item in (group or {}).get("children") or []:
                code = item.get("code")
                if not code: continue
                cost = _cents(item.get("user_price", item.get("price")))
                out.append({"id": str(code), "name": item.get("name", ""), "description": item.get("description") or "", "description_alt": item.get("description") or "", "cost_cents": cost,
                            "stock": _stock(item.get("stock")), "category": group.get("name", ""), "image": self.img(item.get("cover"))})
        return out

    def describe(self, item):
        d = self.post("/shared/commodity/item", {"code": item["id"]}) or {}
        return d.get("description") or "" if isinstance(d, dict) else ""

    def _parse(self, d, trade_no):
        secret_text = d.get("secret") or ""
        status = d.get("delivery_status")
        if status is None:  # 旧版上游不返回发货状态
            state = "delivered" if secret_text else "waiting"
        else:
            state = "delivered" if int(status) == 1 and secret_text else "waiting"
        return {"state": state, "remote_order_no": trade_no, "cards": secret_text if state == "delivered" else "", "amount_cents": _cents(d.get("amount"))}

    def buy(self, remote_id, quantity, request_no):
        try:
            d = self.post("/shared/commodity/trade", {"shared_code": remote_id, "num": int(quantity), "request_no": request_no, "contact": "starharbor", "device": 0})
        except UpstreamError as exc:
            if exc.kind != "duplicate": raise
            found = self.post("/shared/commodity/queryByRequest", {"request_no": request_no}) or {}
            if not found.get("found"): raise UpstreamError("上游提示请求号已存在但查不到原单，请人工核对", "uncertain")
            return self._parse(found, found.get("trade_no", ""))
        if not isinstance(d, dict) or not d.get("tradeNo"): raise UpstreamError("上游下单响应缺少 tradeNo", "uncertain")
        return self._parse(d, str(d["tradeNo"]))

    def query(self, remote_order_no, request_no):
        d = self.post("/shared/commodity/query", {"tradeNo": remote_order_no}) or {}
        return self._parse(d, remote_order_no)


class McyAdapter(Adapter):
    """萌次元 mcy-shop OpenApi：POST 表单，Api-Id / Api-Signature 头。签名算法按 mcy-shop kernel/Util/Str.php
    generateSignature（去空值与数组、ksort、k=v&...&key=）核实；端点与字段按 acg-faka 的 mcyRequest 客户端核实；
    OpenApi 插件服务端源码未公开，未与真实萌次元站点联调。"""
    protocol = "mcy"
    cred_labels = ("对接 ID（Api-Id）", "对接密钥")

    def post(self, path, data=None):
        form = {k: v for k, v in (data or {}).items() if v is not None}
        headers = {"Api-Id": self.cred_id, "Api-Signature": php_sign(form, self.secret, drop_arrays=True), "Accept": "application/json"}
        body = _json(self.call("POST", "/plugin/open-api/" + path, data=form, headers=headers))
        if not isinstance(body, dict) or "code" not in body: raise UpstreamError("上游响应缺少 code", "uncertain")
        if body.get("code") != 200: raise UpstreamError("上游拒绝：" + str(body.get("msg") or "失败"), "rejected")
        return body.get("data")

    def ping(self):
        d = self.post("connect") or {}
        return {"name": d.get("username", ""), "balance": d.get("balance")}

    def list_products(self):
        out = []
        for item in self.post("items") or []:
            skus = item.get("sku") or []
            for sku in skus:
                name = item.get("name", "") + ("" if len(skus) == 1 else " · " + str(sku.get("name", "")))
                out.append({"id": str(sku.get("id")), "item_id": str(item.get("id") or ""), "name": name, "description": item.get("introduce") or "", "description_alt": item.get("introduce") or "", "cost_cents": _cents(sku.get("stock_price")),
                            "stock": _stock(sku.get("stock")), "category": (item.get("category") or {}).get("name", ""),
                            "image": self.img(sku.get("picture_url") or item.get("picture_url"))})
        return out

    def describe(self, item):
        if not item.get("item_id"): return ""
        d = self.post("item", {"id": item["item_id"]}) or {}
        return (d.get("introduce") or "") if isinstance(d, dict) else ""

    def buy(self, remote_id, quantity, request_no):
        trade_no = hashlib.md5(request_no.encode()).hexdigest()[:24]
        d = self.post("trade", {"sku_id": int(remote_id), "quantity": int(quantity), "trade_no": trade_no}) or {}
        contents = str(d.get("contents") or "")
        if not contents or "发货中" in contents or "没有发货信息" in contents:
            raise UpstreamError("上游未返回卡密（可能为人工发货或占位文案），请到上游核对订单 " + trade_no, "uncertain")
        return {"state": "delivered", "remote_order_no": trade_no, "cards": contents, "amount_cents": _cents(d.get("amount"))}


class DujiaoAdapter(Adapter):
    """独角数卡 Dujiao-Next 上游协议：三头 HMAC-SHA256（METHOD\\nPATH\\nTS\\nmd5(body)），已按官方仓库
    internal/upstream/signer.go 与 upstream API handler 核实；未与真实站点联调。"""
    protocol, supports_query = "dujiao", True
    cred_labels = ("API Key", "API Secret")

    def req(self, method, path, payload=None, query=None):
        body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        full = "/api/v1/upstream" + path
        ts = str(int(time.time()))
        headers = {"Dujiao-Next-Api-Key": self.cred_id, "Dujiao-Next-Timestamp": ts, "Dujiao-Next-Signature": dujiao_sign(self.secret, method, full, ts, body), "Content-Type": "application/json", "Accept": "application/json"}
        r = self.call(method, full + ("?" + urlencode(query) if query else ""), data=body if payload is not None else None, headers=headers)
        data = _json(r)
        if not isinstance(data, dict) or data.get("ok") is not True:
            code = data.get("error_code") if isinstance(data, dict) else ""
            raise UpstreamError(f"上游拒绝：{code or r.status_code}", "uncertain" if r.status_code >= 500 or code == "order_in_progress" else "rejected")
        return data

    def ping(self):
        d = self.req("POST", "/ping")
        return {"name": d.get("site_name", ""), "balance": d.get("balance")}

    def list_products(self):
        out, page = [], 1
        while page <= 40:
            d = self.req("GET", "/products", query={"page": page, "page_size": 50})
            for p in d.get("items") or []:
                title = p.get("title")
                if isinstance(title, dict): title = title.get("zh-CN") or next(iter(title.values()), "")
                pics = [x for x in (p.get("images") or []) if isinstance(x, str) and x.strip()] if isinstance(p.get("images"), list) else []
                # content = rich-text detail (HTML from the admin RichEditor); description = short summary (often empty)
                short = richtext.pick_lang(p.get("description"))
                desc = richtext.pick_lang(p.get("content")) or short
                for sku in p.get("skus") or [{"id": p.get("id"), "price_amount": p.get("price_amount"), "stock_quantity": p.get("stock_quantity"), "is_active": p.get("is_active", True)}]:
                    if not sku.get("is_active", True): continue
                    out.append({"id": str(sku.get("id")), "product_id": str(p.get("id") or ""), "name": str(title or "") + ("" if len(p.get("skus") or []) <= 1 else " · " + str(sku.get("sku_code", ""))),
                                "description": str(desc or ""), "description_alt": str(short or ""), "cost_cents": _cents(sku.get("price_amount")),
                                "stock": _stock(sku.get("stock_quantity")), "category": str(p.get("category_id") or ""), "image": self.img(pics[0]) if pics else ""})
            total = d.get("total") or 0
            if page * 50 >= total or not d.get("items"): break
            page += 1
        return out

    def describe(self, item):
        if not item.get("product_id"): return ""
        p = self.req("GET", "/products/" + item["product_id"]).get("product") or {}
        return richtext.pick_lang(p.get("content")) or richtext.pick_lang(p.get("description"))

    def _order(self, oid):
        d = self.req("GET", "/orders/" + str(oid))
        f = d.get("fulfillment") or {}
        stopped = d.get("status") in ("canceled", "refunded")
        state = "failed" if stopped else ("delivered" if f.get("status") == "delivered" and f.get("payload") else "waiting")
        return {"state": state, "remote_order_no": str(d.get("order_id") or oid), "cards": f.get("payload", "") if state == "delivered" else "", "amount_cents": _cents(d.get("amount"))}

    def buy(self, remote_id, quantity, request_no):
        d = self.req("POST", "/orders", {"sku_id": int(remote_id), "quantity": int(quantity), "downstream_order_no": request_no, "trace_id": request_no})
        oid = d.get("order_id") or d.get("order_no")
        if not oid: raise UpstreamError("上游下单响应缺少 order_id", "uncertain")
        try:
            return self._order(oid)
        except UpstreamError:
            return {"state": "waiting", "remote_order_no": str(oid), "cards": "", "amount_cents": _cents(d.get("amount"))}

    def query(self, remote_order_no, request_no):
        return self._order(remote_order_no)


ADAPTERS = {a.protocol: a for a in (StarharborAdapter, AcgFakaAdapter, McyAdapter, DujiaoAdapter)}
NAMES = {"starharbor": "星屿 STARHARBOR", "acgfaka": "异次元 acg-faka", "mcy": "萌次元 mcy-shop", "dujiao": "独角数卡 Dujiao-Next"}


def price_with_markup(cost, markup_type, markup_value):
    if cost is None: return None
    if markup_type == "fixed": return max(0, cost + int(markup_value))
    return max(0, -(-cost * (10000 + int(markup_value)) // 10000))  # 向上取整到分


def register(app, services):
    ns = services.namespace
    db, transaction, fail, body, success = ns["db"], ns["transaction"], ns["fail"], ns["body"], ns["success"]
    require_admin, encrypt, decrypt = ns["require_admin"], ns["encrypt"], ns["decrypt"]
    with app.app_context():
        db().executescript(SCHEMA)
        ensure_columns(db())

    def adapter_for(site):
        cls = ADAPTERS.get(site["protocol"])
        if cls is None: raise UpstreamError("不支持的上游协议", "unsupported")
        return cls(site["base_url"], decrypt(site["cred_id_enc"]), decrypt(site["cred_secret_enc"]))

    def audit(action, target):
        user = ns["current"]()
        db().execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (user["id"] if user else None, action, str(target)[:120], utc()))

    # ----- order hook: enqueue procurement jobs when a paid order contains upstream products -----
    def enqueue(conn, order_row):
        lines = conn.execute("SELECT i.product_id,i.quantity,u.site_id,u.remote_id FROM order_items i JOIN upstream_products u ON u.product_id=i.product_id WHERE i.order_id=? AND i.delivery_type='manual'", (order_row["id"],)).fetchall()
        for line in lines:
            request_no = "SH" + hashlib.sha256(f"{order_row['order_no']}:{line['product_id']}".encode()).hexdigest()[:30]
            conn.execute("INSERT OR IGNORE INTO upstream_jobs(order_id,product_id,site_id,remote_id,quantity,request_no,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                         (order_row["id"], line["product_id"], line["site_id"], line["remote_id"], line["quantity"], request_no, utc(), utc()))
        if lines:
            try: g.setdefault("upstream_orders", []).append(order_row["id"])
            except RuntimeError: pass
    ns["upstream_enqueue"] = enqueue

    def deliver(conn, job, cards):
        if conn.execute("SELECT 1 FROM deliveries WHERE order_id=? AND product_id=?", (job["order_id"], job["product_id"])).fetchone():
            return
        item = conn.execute("SELECT name FROM order_items WHERE order_id=? AND product_id=?", (job["order_id"], job["product_id"])).fetchone()
        did = conn.execute("INSERT INTO deliveries(order_id,product_id,product_name,content_enc,delivery_type,created_at) VALUES(?,?,?,?,?,?)", (job["order_id"], job["product_id"], item["name"], encrypt(cards), "upstream", utc())).lastrowid
        from .mailer import enqueue as mail_enqueue
        from .notifications import enqueue_delivery
        mail_enqueue(conn, did); enqueue_delivery(conn, did)
        remaining = conn.execute("SELECT 1 FROM order_items i WHERE i.order_id=? AND i.delivery_type='manual' AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.order_id=i.order_id AND d.product_id=i.product_id)", (job["order_id"],)).fetchone()
        if not remaining: conn.execute("UPDATE orders SET status='fulfilled' WHERE id=? AND status='paid'", (job["order_id"],))

    def run_job(job_id, manual=False):
        """Exactly one upstream call for this job. Never retried automatically."""
        with transaction() as conn:
            job = conn.execute("SELECT * FROM upstream_jobs WHERE id=?", (job_id,)).fetchone()
            if not job: return None
            allowed = ("pending", "failed") if manual else ("pending",)
            if job["status"] not in allowed: return dict(job)
            conn.execute("UPDATE upstream_jobs SET status='processing',attempts=attempts+1,updated_at=? WHERE id=?", (utc(), job_id))
            site = conn.execute("SELECT * FROM upstream_sites WHERE id=?", (job["site_id"],)).fetchone()
        try:
            adapter = adapter_for(site)
            if job["remote_order_no"] and adapter.supports_query:
                result = adapter.query(job["remote_order_no"], job["request_no"])
            else:
                result = adapter.buy(job["remote_id"], job["quantity"], job["request_no"])
            error = None
        except UpstreamError as exc:
            result, error = None, exc
        except Exception as exc:  # defensive: unexpected adapter bug must not lose the job
            log.exception("upstream_job_crash")
            result, error = None, UpstreamError(f"适配器异常：{type(exc).__name__}", "uncertain")
        with transaction() as conn:
            job = conn.execute("SELECT * FROM upstream_jobs WHERE id=?", (job_id,)).fetchone()
            if error is not None:
                note = "上游明确拒绝，未成交" if error.kind == "rejected" else "结果不确定，请先到上游核对是否已成交"
                conn.execute("UPDATE upstream_jobs SET status='failed',last_error=?,note=?,updated_at=? WHERE id=?", (error.message[:300], note, utc(), job_id))
            elif result["state"] == "delivered":
                deliver(conn, job, result["cards"])
                conn.execute("UPDATE upstream_jobs SET status='done',remote_order_no=?,last_error='',note='',updated_at=? WHERE id=?", (result["remote_order_no"] or job["remote_order_no"], utc(), job_id))
            elif result["state"] == "waiting":
                conn.execute("UPDATE upstream_jobs SET status='waiting',remote_order_no=?,note='上游已下单，等待上游发货',updated_at=? WHERE id=?", (result["remote_order_no"] or job["remote_order_no"], utc(), job_id))
            else:
                conn.execute("UPDATE upstream_jobs SET status='failed',remote_order_no=?,last_error='上游订单已取消或退款',note='请人工处理',updated_at=? WHERE id=?", (result.get("remote_order_no", ""), utc(), job_id))
            return dict(conn.execute("SELECT * FROM upstream_jobs WHERE id=?", (job_id,)).fetchone())

    def process_order(order_id):
        for job in db().execute("SELECT id FROM upstream_jobs WHERE order_id=? AND status='pending'", (order_id,)).fetchall():
            run_job(job["id"])

    @app.after_request
    def kick_upstream(response):
        for oid in g.pop("upstream_orders", []) or []:
            try: process_order(oid)
            except Exception: log.exception("upstream_after_request")
        return response

    def poll_waiting(site_id=None):
        sql = "SELECT j.id,j.site_id FROM upstream_jobs j JOIN upstream_sites s ON s.id=j.site_id WHERE j.status='waiting' AND s.active=1"
        args = []
        if site_id: sql += " AND j.site_id=?"; args.append(site_id)
        for job in db().execute(sql, args).fetchall():
            site = db().execute("SELECT * FROM upstream_sites WHERE id=?", (job["site_id"],)).fetchone()
            if not ADAPTERS[site["protocol"]].supports_query: continue
            with transaction() as conn:
                conn.execute("UPDATE upstream_jobs SET status='pending' WHERE id=? AND status='waiting'", (job["id"],))
            run_job(job["id"])

    image_budget = 25  # seconds of picture downloads per sync / import request

    def download_missing(site_id=None, deadline=None, limit=None):
        """Download pictures for linked products that have none yet. Failures only mean 'still no picture'."""
        sql = "SELECT u.product_id,u.remote_image FROM upstream_products u JOIN products p ON p.id=u.product_id WHERE p.image='' AND u.remote_image<>''"
        args = []
        if site_id: sql += " AND u.site_id=?"; args.append(site_id)
        rows = db().execute(sql + " ORDER BY u.product_id", args).fetchall()
        filled = failed = 0
        for index, row in enumerate(rows):
            if (deadline is not None and time.monotonic() >= deadline) or (limit is not None and index >= limit):
                break
            name = images.fetch_and_store(app, row["remote_image"], _image_http)
            if not name:
                failed += 1; continue
            with transaction() as conn:
                if conn.execute("UPDATE products SET image=? WHERE id=? AND image=''", (name, row["product_id"])).rowcount:
                    filled += 1
                else:
                    images.delete_if_unused(app, conn, name)
        remaining = max(0, len(rows) - filled - failed)
        return {"filled": filled, "failed": failed, "remaining": remaining}

    def refresh_remote_images(site):
        """Re-read picture URLs from the upstream listing (for products imported before pictures were supported)."""
        remote = {p["id"]: p for p in adapter_for(site).list_products()}
        with transaction() as conn:
            for link in conn.execute("SELECT product_id,remote_id FROM upstream_products WHERE site_id=?", (site["id"],)).fetchall():
                item = remote.get(link["remote_id"])
                if item is not None:
                    conn.execute("UPDATE upstream_products SET remote_image=? WHERE product_id=?", (item.get("image") or "", link["product_id"]))

    def fill_images(site_id=None, deadline=None):
        """Admin 「补全图片」: refresh picture URLs from each upstream site, then download the missing ones."""
        sql, args = "SELECT * FROM upstream_sites", []
        if site_id: sql += " WHERE id=?"; args.append(site_id)
        errors = []
        for site in db().execute(sql, args).fetchall():
            pending = db().execute("SELECT 1 FROM upstream_products u JOIN products p ON p.id=u.product_id WHERE u.site_id=? AND p.image='' LIMIT 1", (site["id"],)).fetchone()
            if not pending: continue
            try: refresh_remote_images(site)
            except UpstreamError as exc: errors.append(f"{site['name']}：{exc.message}")
        result = download_missing(site_id, deadline=deadline)
        result["no_picture"] = db().execute("SELECT count(*) FROM upstream_products u JOIN products p ON p.id=u.product_id WHERE p.image='' AND u.remote_image=''" + (" AND u.site_id=?" if site_id else ""), ([site_id] if site_id else [])).fetchone()[0]
        result["errors"] = errors
        return result

    # ----- descriptions (rich text, pictures stored locally) -----
    def build_description(site, raw, deadline=None):
        """Clean an upstream description into the stored form. Returns (stored, complete); complete=False when a
        picture could not be fetched because the time budget ran out (the next sync retries)."""
        state = {"complete": True, "cache": {}}

        def hook(src):
            url = images.resolve(site["base_url"], src)
            if not url or url.lower().split("?")[0].endswith("/favicon.ico"): return ""  # acg-faka placeholder
            if url in state["cache"]: return state["cache"][url]
            if deadline is not None and time.monotonic() >= deadline:
                state["complete"] = False; return ""
            name = images.fetch_and_store(app, url, _image_http)
            state["cache"][url] = images.public_path(name) if name else ""
            return state["cache"][url]
        stored = richtext.sanitize(raw, image_hook=hook, scrub=scrubber_for(site["base_url"], site["name"]))
        return stored, state["complete"]

    def drop_images(conn, names):
        for name in names: images.delete_if_unused(app, conn, name)

    def description_due(site, link, local, item):
        """Should the upstream description replace the local one? Never when an admin edited it."""
        local = local or ""
        rhash = richtext.digest(item.get("description") or "")
        if link["desc_hash"]:
            if richtext.digest(local) != link["desc_hash"]: return False  # admin edited it since the import
            return link["remote_desc_hash"] != rhash
        if not local.strip(): return True
        legacy = {clean_description(item.get(k) or "", site["base_url"])[:10000] for k in ("description", "description_alt")}
        return local in legacy  # imported by an older version and never edited

    def sync_descriptions(site, remote, deadline=None, fetch_detail=False):
        """Refresh imported descriptions from an upstream listing ({remote_id: item}). Returns counters."""
        result = {"updated": 0, "skipped_edited": 0, "unchanged": 0, "empty": 0, "incomplete": 0}
        adapter = adapter_for(site) if fetch_detail else None
        links = db().execute("SELECT u.*,p.description local FROM upstream_products u JOIN products p ON p.id=u.product_id WHERE u.site_id=? ORDER BY u.product_id", (site["id"],)).fetchall()
        for link in links:
            item = remote.get(link["remote_id"])
            if item is None: continue
            if not (item.get("description") or "").strip() and adapter is not None:
                try: item = dict(item, description=adapter.describe(item) or "")
                except UpstreamError: pass
            if not description_due(site, link, link["local"], item):
                if link["desc_hash"] and richtext.digest(link["local"] or "") != link["desc_hash"]: result["skipped_edited"] += 1
                elif link["desc_hash"] or (link["local"] or "").strip(): result["unchanged"] += 1
                continue
            if deadline is not None and time.monotonic() >= deadline:
                result["incomplete"] += 1; continue
            raw = item.get("description") or ""
            stored, complete = build_description(site, raw, deadline)
            with transaction() as conn:
                now = conn.execute("SELECT description FROM products WHERE id=?", (link["product_id"],)).fetchone()
                if now is None or (now["description"] or "") != (link["local"] or ""):  # changed meanwhile: keep it
                    drop_images(conn, richtext.local_images(stored)); continue
                conn.execute("UPDATE products SET description=? WHERE id=?", (stored, link["product_id"]))
                conn.execute("UPDATE upstream_products SET remote_desc_hash=?,desc_hash=? WHERE product_id=?",
                             (richtext.digest(raw) if complete else "", richtext.digest(stored), link["product_id"]))
                drop_images(conn, [n for n in richtext.local_images(link["local"]) if n not in richtext.local_images(stored)])
            if not complete: result["incomplete"] += 1
            if stored: result["updated"] += 1
            else: result["empty"] += 1
        return result

    def fill_descriptions(site_id=None, deadline=None):
        """Admin 「同步描述」 / flask fill-upstream-descriptions: re-read every site's listing and refresh
        descriptions that are empty or still exactly as imported (single-item endpoint used when the listing has none)."""
        sql, args = "SELECT * FROM upstream_sites", []
        if site_id: sql += " WHERE id=?"; args.append(site_id)
        total = {"updated": 0, "skipped_edited": 0, "unchanged": 0, "empty": 0, "incomplete": 0, "errors": []}
        for site in db().execute(sql, args).fetchall():
            if not db().execute("SELECT 1 FROM upstream_products WHERE site_id=? LIMIT 1", (site["id"],)).fetchone(): continue
            try:
                remote = {p["id"]: p for p in adapter_for(site).list_products()}
                part = sync_descriptions(site, remote, deadline, fetch_detail=True)
            except UpstreamError as exc:
                total["errors"].append(f"{site['name']}：{exc.message}"); continue
            for k, v in part.items(): total[k] += v
        return total

    def sync_site(site_id):
        site = db().execute("SELECT * FROM upstream_sites WHERE id=?", (site_id,)).fetchone()
        if not site: raise APIError("上游站点不存在", 404)
        try:
            remote = {p["id"]: p for p in adapter_for(site).list_products()}
            error = ""
        except UpstreamError as exc:
            remote, error = None, exc.message
        changed = 0
        with transaction() as conn:
            if remote is not None:
                for link in conn.execute("SELECT * FROM upstream_products WHERE site_id=?", (site_id,)).fetchall():
                    item = remote.get(link["remote_id"])
                    if item is None:
                        conn.execute("UPDATE products SET stock=0 WHERE id=?", (link["product_id"],)); changed += 1
                        continue
                    cost = item["cost_cents"] if item["cost_cents"] is not None else link["cost_cents"]
                    price = price_with_markup(cost, link["markup_type"], link["markup_value"])
                    held = conn.execute("SELECT coalesce(sum(i.quantity),0) FROM order_items i JOIN orders o ON o.id=i.order_id WHERE i.product_id=? AND o.status='pending'", (link["product_id"],)).fetchone()[0]
                    if price is not None: conn.execute("UPDATE products SET price_cents=? WHERE id=?", (price, link["product_id"]))
                    if item["stock"] is not None: conn.execute("UPDATE products SET stock=? WHERE id=?", (max(0, item["stock"] - held), link["product_id"]))
                    conn.execute("UPDATE upstream_products SET cost_cents=?,remote_stock=?,remote_name=?,remote_image=?,synced_at=? WHERE product_id=?", (cost, item["stock"], item["name"], item.get("image") or "", utc(), link["product_id"]))
                    changed += 1
            conn.execute("UPDATE upstream_sites SET last_sync_at=?,last_error=? WHERE id=?", (utc(), error[:300], site_id))
        if remote is not None:
            try: download_missing(site_id, deadline=time.monotonic() + image_budget)
            except Exception: log.exception("upstream_image_fill")
            try: sync_descriptions(site, remote, deadline=time.monotonic() + image_budget)
            except Exception: log.exception("upstream_description_sync")
            poll_waiting(site_id)
        if error: raise APIError("同步失败：" + error, 502)
        return changed

    ns.update(upstream_run_job=run_job, upstream_sync_site=sync_site, upstream_poll_waiting=poll_waiting, upstream_fill_images=fill_images,
              upstream_fill_descriptions=fill_descriptions)

    @app.cli.command("fill-upstream-descriptions")
    def fill_upstream_descriptions_cli():
        """Import full (rich-text) descriptions for imported upstream products that are empty or unedited (no time limit)."""
        import click
        click.echo(json.dumps(fill_descriptions(), ensure_ascii=False))

    @app.cli.command("fill-upstream-images")
    def fill_upstream_images_cli():
        """Download missing pictures for every imported upstream product (no time limit)."""
        import click
        result = fill_images()
        click.echo(json.dumps(result, ensure_ascii=False))
    app.extensions["upstream_tick"] = lambda: tick()

    def tick():
        now = time.time()
        for site in db().execute("SELECT * FROM upstream_sites WHERE active=1").fetchall():
            last = site["last_sync_at"]
            from datetime import datetime
            due = True
            if last:
                try: due = now - datetime.fromisoformat(last).timestamp() >= site["sync_minutes"] * 60
                except ValueError: due = True
            if due:
                try: sync_site(site["id"])
                except APIError: pass
        for job in db().execute("SELECT id FROM upstream_jobs WHERE status='pending' AND attempts=0 AND updated_at<=?", (utc(-30),)).fetchall():
            run_job(job["id"])  # pending jobs whose request-time attempt never ran (crash/restart): still a single attempt
        with transaction() as conn:  # a crash mid-call leaves 'processing': the outcome is unknown, so hand it to a human
            conn.execute("UPDATE upstream_jobs SET status='failed',last_error='处理中断，结果未知',note='结果不确定，请先到上游核对是否已成交',updated_at=? WHERE status='processing' AND updated_at<?", (utc(), utc(-600)))

    # ----- admin -----
    def site_view(row):
        return {"id": row["id"], "name": row["name"], "protocol": row["protocol"], "protocol_name": NAMES.get(row["protocol"], row["protocol"]), "base_url": row["base_url"],
                "cred_id_hint": (decrypt(row["cred_id_enc"])[:4] + "…") if row["cred_id_enc"] else "", "markup_type": row["markup_type"], "markup_value": row["markup_value"],
                "sync_minutes": row["sync_minutes"], "active": bool(row["active"]), "last_sync_at": row["last_sync_at"], "last_error": row["last_error"],
                "products": db().execute("SELECT count(*) FROM upstream_products WHERE site_id=?", (row["id"],)).fetchone()[0],
                "supports_query": ADAPTERS[row["protocol"]].supports_query if row["protocol"] in ADAPTERS else False}

    def parse_site(data, partial=False):
        out = {}
        if not partial or "name" in data:
            out["name"] = text(data.get("name", ""), 100)
            if not out["name"]: fail("站点名称必填")
        if not partial or "protocol" in data:
            if data.get("protocol") not in ADAPTERS: fail("上游协议不合法")
            out["protocol"] = data["protocol"]
        if not partial or "base_url" in data:
            try: out["base_url"] = netguard.check_url(text(data.get("base_url", ""), 500)).rstrip("/")
            except netguard.BlockedDestination as exc: fail("API 地址不合法：" + str(exc))
        for key, col in (("cred_id", "cred_id_enc"), ("cred_secret", "cred_secret_enc")):
            if not partial or data.get(key):
                value = text(data.get(key, ""), 500)
                if not value: fail("请填写对接凭据")
                out[col] = encrypt(value)
        if not partial or "markup_type" in data:
            if data.get("markup_type", "percent") not in ("percent", "fixed"): fail("加价方式不合法")
            out["markup_type"] = data.get("markup_type", "percent")
        if not partial or "markup_value" in data: out["markup_value"] = number(data.get("markup_value", 0), 0, 100000000)
        if not partial or "sync_minutes" in data: out["sync_minutes"] = number(data.get("sync_minutes", 30), 5, 10080)
        if "active" in data:
            if not isinstance(data["active"], bool): fail("状态不合法")
            out["active"] = int(data["active"])
        return out

    @app.get("/api/admin/upstream/sites")
    def up_sites():
        require_admin()
        return success(items=[site_view(r) for r in db().execute("SELECT * FROM upstream_sites ORDER BY id DESC")],
                       protocols=[{"id": k, "name": NAMES[k], "cred_labels": list(v.cred_labels), "supports_query": v.supports_query} for k, v in ADAPTERS.items()])

    @app.post("/api/admin/upstream/sites")
    def up_create():
        require_admin(); values = parse_site(body())
        with transaction() as conn:
            cols = ",".join(values) + ",created_at"
            sid = conn.execute(f"INSERT INTO upstream_sites({cols}) VALUES({','.join('?' * (len(values) + 1))})", tuple(values.values()) + (utc(),)).lastrowid
        audit("upstream.site.create", sid)
        return success(site=site_view(db().execute("SELECT * FROM upstream_sites WHERE id=?", (sid,)).fetchone()))

    @app.put("/api/admin/upstream/sites/<int:sid>")
    def up_update(sid):
        require_admin(); values = parse_site(body(), partial=True)
        with transaction() as conn:
            if not conn.execute("SELECT 1 FROM upstream_sites WHERE id=?", (sid,)).fetchone(): fail("上游站点不存在", 404)
            for k, v in values.items(): conn.execute(f"UPDATE upstream_sites SET {k}=? WHERE id=?", (v, sid))
        audit("upstream.site.update", sid)
        return success(site=site_view(db().execute("SELECT * FROM upstream_sites WHERE id=?", (sid,)).fetchone()))

    def site_or_404(sid):
        site = db().execute("SELECT * FROM upstream_sites WHERE id=?", (sid,)).fetchone()
        if not site: fail("上游站点不存在", 404)
        return site

    @app.post("/api/admin/upstream/sites/<int:sid>/test")
    def up_test(sid):
        require_admin(); ns["rate_limit"]("upstream-test", 30, 60)
        try: return success(result=adapter_for(site_or_404(sid)).ping())
        except UpstreamError as exc: fail("连接失败：" + exc.message, 502)

    @app.get("/api/admin/upstream/sites/<int:sid>/remote-products")
    def up_remote(sid):
        require_admin(); ns["rate_limit"]("upstream-remote", 30, 60)
        site = site_or_404(sid)
        try: items = adapter_for(site).list_products()
        except UpstreamError as exc: fail("拉取上游商品失败：" + exc.message, 502)
        linked = {r["remote_id"]: r["product_id"] for r in db().execute("SELECT remote_id,product_id FROM upstream_products WHERE site_id=?", (sid,))}
        for item in items:
            item["imported_product_id"] = linked.get(item["id"])
            item["suggested_price_cents"] = price_with_markup(item["cost_cents"], site["markup_type"], site["markup_value"])
        return success(items=items)

    @app.post("/api/admin/upstream/sites/<int:sid>/import")
    def up_import(sid):
        require_admin(); data = body(); site = site_or_404(sid)
        wanted = data.get("remote_ids")
        if not isinstance(wanted, list) or not 1 <= len(wanted) <= 500: fail("请选择 1 至 500 个上游商品")
        markup_type = data.get("markup_type", site["markup_type"])
        if markup_type not in ("percent", "fixed"): fail("加价方式不合法")
        markup_value = number(data.get("markup_value", site["markup_value"]), 0, 100000000)
        category_id = data.get("category_id") or None
        if category_id is not None and not db().execute("SELECT 1 FROM categories WHERE id=?", (number(category_id, 1),)).fetchone(): fail("分类不存在")
        try: remote = {p["id"]: p for p in adapter_for(site).list_products()}
        except UpstreamError as exc: fail("拉取上游商品失败：" + exc.message, 502)
        from . import slugs
        created, prepared = [], {}
        deadline = time.monotonic() + image_budget
        existing = {r["remote_id"] for r in db().execute("SELECT remote_id FROM upstream_products WHERE site_id=?", (sid,))}
        for rid in wanted:  # pictures are downloaded before the write transaction
            item = remote.get(str(rid))
            if item is None or item["id"] in existing or item["id"] in prepared or item["cost_cents"] is None: continue
            prepared[item["id"]] = build_description(site, item.get("description") or "", deadline)
        try:
          with transaction() as conn:
            for rid in wanted:
                item = remote.get(str(rid))
                if item is None: fail(f"上游商品 {rid} 不存在")
                if conn.execute("SELECT 1 FROM upstream_products WHERE site_id=? AND remote_id=?", (sid, item["id"])).fetchone(): continue
                if item["cost_cents"] is None: fail(f"上游商品 {item['name']} 没有可用的拿货价")
                price = price_with_markup(item["cost_cents"], markup_type, markup_value)
                description, complete = prepared.get(item["id"]) or build_description(site, item.get("description") or "", time.monotonic())
                # badge stays empty: buyers must not be able to tell the item is resold from another site
                pid = conn.execute("INSERT INTO products(name,description,price_cents,delivery_type,category_id,stock,accent,badge,active,slug,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                   (item["name"][:120] or f"商品 {item['id']}", description, price, "manual", category_id, item["stock"] or 0, "#d7f5ea", "", 1, slugs.placeholder(), utc())).lastrowid
                slugs.assign(conn, "product", pid, "", item["name"])
                conn.execute("DELETE FROM slug_redirects WHERE entity='product' AND target_id=?", (pid,))
                conn.execute("INSERT INTO upstream_products(product_id,site_id,remote_id,remote_name,cost_cents,remote_stock,markup_type,markup_value,remote_image,synced_at,remote_desc_hash,desc_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (pid, sid, item["id"], item["name"], item["cost_cents"], item["stock"], markup_type, markup_value, item.get("image") or "", utc(),
                              richtext.digest(item.get("description") or "") if complete else "", richtext.digest(description)))
                created.append(pid)
        except Exception:
            with transaction() as conn:  # nothing was written: remove the description pictures downloaded for it
                drop_images(conn, [n for stored, _ in prepared.values() for n in richtext.local_images(stored)])
            raise
        audit("upstream.import", f"{sid}:{len(created)}")
        pictures = {"filled": 0, "failed": 0, "remaining": 0}
        if created:  # outside the transaction; whatever is left over is picked up by the next sync
            try: pictures = download_missing(sid, deadline=time.monotonic() + image_budget)
            except Exception: log.exception("upstream_import_images")
        return success(imported=len(created), product_ids=created, images=pictures)

    @app.post("/api/admin/upstream/fill-images")
    def up_fill_images():
        require_admin(); ns["rate_limit"]("upstream-fill-images", 20, 300)
        data = request.get_json(silent=True) or {}
        site_id = data.get("site_id") if isinstance(data, dict) else None
        if site_id is not None: site_or_404(number(site_id, 1))
        result = fill_images(site_id, deadline=time.monotonic() + 30)
        audit("upstream.fill_images", f"{site_id or 'all'}:{result['filled']}")
        return success(**result)

    @app.post("/api/admin/upstream/fill-descriptions")
    def up_fill_descriptions():
        require_admin(); ns["rate_limit"]("upstream-fill-descriptions", 20, 300)
        data = request.get_json(silent=True) or {}
        site_id = data.get("site_id") if isinstance(data, dict) else None
        if site_id is not None: site_or_404(number(site_id, 1))
        result = fill_descriptions(site_id, deadline=time.monotonic() + 40)
        audit("upstream.fill_descriptions", f"{site_id or 'all'}:{result['updated']}")
        return success(**result)

    @app.post("/api/admin/upstream/sites/<int:sid>/sync")
    def up_sync(sid):
        require_admin(); site_or_404(sid)
        changed = sync_site(sid); audit("upstream.sync", sid)
        return success(updated=changed)

    @app.get("/api/admin/upstream/products")
    def up_products():
        require_admin()
        rows = db().execute("SELECT u.*,p.name,p.price_cents,p.stock,p.active,p.image,s.name site_name FROM upstream_products u JOIN products p ON p.id=u.product_id JOIN upstream_sites s ON s.id=u.site_id ORDER BY u.product_id DESC").fetchall()
        return success(items=[dict(r) for r in rows])

    @app.put("/api/admin/upstream/products/<int:pid>")
    def up_product_markup(pid):
        require_admin(); data = body()
        if data.get("markup_type") not in ("percent", "fixed"): fail("加价方式不合法")
        value = number(data.get("markup_value"), 0, 100000000)
        with transaction() as conn:
            link = conn.execute("SELECT * FROM upstream_products WHERE product_id=?", (pid,)).fetchone()
            if not link: fail("该商品不是上游商品", 404)
            conn.execute("UPDATE upstream_products SET markup_type=?,markup_value=? WHERE product_id=?", (data["markup_type"], value, pid))
            price = price_with_markup(link["cost_cents"], data["markup_type"], value)
            if price is not None: conn.execute("UPDATE products SET price_cents=? WHERE id=?", (price, pid))
        audit("upstream.markup", pid)
        return success()

    def job_view(row):
        value = dict(row)
        order = db().execute("SELECT order_no,status FROM orders WHERE id=?", (row["order_id"],)).fetchone()
        site = db().execute("SELECT name,protocol FROM upstream_sites WHERE id=?", (row["site_id"],)).fetchone()
        product = db().execute("SELECT name FROM products WHERE id=?", (row["product_id"],)).fetchone()
        value.update(order_no=order["order_no"], order_status=order["status"], site_name=site["name"], protocol=site["protocol"], product_name=product["name"] if product else "")
        return value

    @app.get("/api/admin/upstream/jobs")
    def up_jobs():
        require_admin(); status = request.args.get("status", "")
        sql, args = "SELECT * FROM upstream_jobs", []
        if status: sql += " WHERE status=?"; args.append(status)
        counts = {r["status"]: r["n"] for r in db().execute("SELECT status,count(*) n FROM upstream_jobs GROUP BY status")}
        return success(items=[job_view(r) for r in db().execute(sql + " ORDER BY id DESC LIMIT 300", args)], counts=counts)

    @app.post("/api/admin/upstream/jobs/<int:jid>/retry")
    def up_retry(jid):
        require_admin(); data = body()
        if data.get("confirmed") is not True: fail("手动重试需确认已在上游核对过原订单")
        job = db().execute("SELECT * FROM upstream_jobs WHERE id=?", (jid,)).fetchone()
        if not job: fail("任务不存在", 404)
        if job["status"] not in ("failed", "waiting"): fail("只有待处理或等待中的任务可以重试", 409)
        if job["status"] == "waiting":
            with transaction() as conn: conn.execute("UPDATE upstream_jobs SET status='pending' WHERE id=?", (jid,))
            result = run_job(jid)
        else:
            result = run_job(jid, manual=True)
        audit("upstream.job.retry", jid)
        return success(job=job_view(db().execute("SELECT * FROM upstream_jobs WHERE id=?", (jid,)).fetchone()), result_status=result["status"] if result else None)

    @app.post("/api/admin/upstream/jobs/<int:jid>/resolve")
    def up_resolve(jid):
        require_admin(); data = body()
        if data.get("confirmed") is not True: fail("请确认已人工处理")
        content = text(data.get("content", ""), 20000)
        with transaction() as conn:
            job = conn.execute("SELECT * FROM upstream_jobs WHERE id=?", (jid,)).fetchone()
            if not job: fail("任务不存在", 404)
            if job["status"] == "done": fail("任务已完成", 409)
            if content: deliver(conn, job, content)
            conn.execute("UPDATE upstream_jobs SET status='done',note='管理员人工处理',updated_at=? WHERE id=?", (utc(), jid))
        audit("upstream.job.resolve", jid)
        return success()

    @app.get("/api/admin/upstream/summary")
    def up_summary():
        require_admin()
        failed = db().execute("SELECT count(*) FROM upstream_jobs WHERE status='failed'").fetchone()[0]
        waiting = db().execute("SELECT count(*) FROM upstream_jobs WHERE status='waiting'").fetchone()[0]
        errors = db().execute("SELECT count(*) FROM upstream_sites WHERE active=1 AND last_error<>''").fetchone()[0]
        return success(failed_jobs=failed, waiting_jobs=waiting, site_errors=errors)


def start_worker(app):
    if app.config.get("TESTING"): return None
    import threading

    def run():
        while True:
            time.sleep(60)
            try:
                with app.app_context():
                    app.extensions["upstream_tick"]()
            except Exception:
                log.error("upstream_tick_error")
    thread = threading.Thread(target=run, name="upstream", daemon=True); thread.start(); return thread
