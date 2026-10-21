"""External site administration; transport/signing lives in :mod:`site_protocols`."""
import ipaddress
import json
import secrets
import sqlite3
from urllib.parse import urlsplit
from flask import request
from .common import APIError, text, number, utc

MAX_CATEGORIES, MAX_PRODUCTS, MAX_JSON = 5000, 20000, 8 * 1024 * 1024
PROTOCOLS = {"dujiao_next", "acg_faka"}
PROFILE_KEYS = {"site_name", "protocol_version", "currency", "balance"}


def register(app, services):
    ns = services.namespace
    db, transaction, body, success = ns["db"], ns["transaction"], ns["body"], ns["success"]
    fail, require_admin, rate_limit = ns["fail"], ns["require_admin"], ns["rate_limit"]
    encrypt, decrypt = ns["encrypt"], ns["decrypt"]
    current = ns.get("current")
    with app.app_context():
        conn = db()
        conn.executescript((services.root / "shop/external_sites_schema.sql").read_text())
        # Existing SQLite databases predate protocol.  PRAGMA is intentional: ALTER
        # is only attempted when the column is absent and is safe on old deployments.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(external_sites)")}
        if "protocol" not in cols:
            conn.execute("ALTER TABLE external_sites ADD COLUMN protocol TEXT NOT NULL DEFAULT 'dujiao_next'")
        if "updated_at" not in cols:
            conn.execute("ALTER TABLE external_sites ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        conn.commit()
    app.config.setdefault("EXTERNAL_SITES_NETWORK_ENABLED", False)

    def site_row(site_id):
        row = db().execute("SELECT * FROM external_sites WHERE id=?", (site_id,)).fetchone()
        if not row:
            fail("外部站点不存在", 404)
        return row

    def valid_origin(value):
        value = text(value, 2048)
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            fail("base_url包含非法控制字符")
        try:
            p = urlsplit(value)
            host_value = p.hostname
        except (ValueError, UnicodeError):
            fail("base_url必须是严格的HTTPS origin")
        try:
            port = p.port
        except (ValueError, UnicodeError):
            fail("base_url端口不合法")
        if p.scheme != "https" or not host_value or port not in (None, 443) or p.path not in ("", "/") or p.query or p.fragment or p.username or p.password:
            fail("base_url必须是严格的HTTPS origin")
        host = host_value.rstrip(".").lower()
        try:
            # Validate IDNA rather than allowing malformed/unencodable hostnames.
            host_ascii = host.encode("idna").decode("ascii")
            if not host_ascii or any(not label for label in host_ascii.split(".")):
                fail("base_url主机名不合法")
            if ":" not in host_ascii and any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in host_ascii):
                fail("base_url主机名不合法")
        except (UnicodeError, ValueError):
            fail("base_url主机名不合法")
        if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost") or host.endswith(".local"):
            fail("base_url主机名不允许")
        ip = None
        try:
            ip = ipaddress.ip_address(host_ascii)
            if not ip.is_global:
                fail("base_url IP必须是公网地址")
        except ValueError:
            # A domain is valid after IDNA validation; IP literals were handled above.
            if any(ch in host_ascii for ch in ("/", "\\", "@", ":")):
                fail("base_url主机名不合法")
        rendered = host_ascii
        try:
            if isinstance(ip, ipaddress.IPv6Address):
                rendered = "[" + rendered + "]"
        except UnboundLocalError:
            pass
        return f"https://{rendered}" + (f":{port}" if port else "")

    def require_protocol(value):
        if value is None or value == "":
            value = "dujiao_next"
        if not isinstance(value, str):
            fail("protocol必须是文本")
        if value not in PROTOCOLS:
            fail("protocol必须是dujiao_next或acg_faka")
        return value

    def secret(value, label):
        value = text(value, 4096)
        if not value:
            fail(label + "不能为空")
        return value

    def view(row, include_count=True):
        connection = {k: row[k] for k in ("id", "name", "protocol", "base_url", "enabled", "status", "last_test_at", "last_sync_at", "last_error", "created_at")}
        connection["enabled"] = bool(connection["enabled"])
        out = dict(connection)
        out["connection"] = connection
        out["has_api_key"] = bool(row["api_key_enc"]); out["has_api_secret"] = bool(row["api_secret_enc"])
        if include_count:
            out["mapping_count"] = db().execute("SELECT count(*) FROM external_site_mappings WHERE site_id=?", (row["id"],)).fetchone()[0]
        return out

    def capabilities(protocol=None):
        return {"protocol": protocol, "simulated": bool(app.config.get("TESTING", False) and callable(app.config.get("EXTERNAL_SITES_TEST_TRANSPORT"))), "readonly_catalog": True, "test": True, "sync": True, "mappings": True, "manual_import": True, "purchase": False, "callbacks": False, "reverse_supply": False, "network_enabled": bool(app.config.get("EXTERNAL_SITES_NETWORK_ENABLED", False))}

    def safe_cache(data):
        if not isinstance(data, dict) or not isinstance(data.get("categories"), list) or not isinstance(data.get("products"), list):
            fail("协议返回必须是包含categories/products列表的标准dict", 502)
        categories = []
        for x in data["categories"]:
            if not isinstance(x, dict) or not x.get("id") or not isinstance(x.get("name"), str):
                fail("分类必须包含id/name", 502)
            categories.append({"id": str(x["id"]), "name": x["name"]})
        products = []
        for x in data["products"]:
            if not isinstance(x, dict) or not x.get("id") or not (x.get("name") or x.get("title")):
                fail("商品必须包含id及name/title", 502)
            y = dict(x)
            y["id"] = str(x["id"])
            if "skus" in y and not isinstance(y["skus"], list):
                fail("商品skus必须是列表", 502)
            products.append(y)
        if len(categories) > MAX_CATEGORIES or len(products) > MAX_PRODUCTS:
            fail("上游返回数量超过限制", 502)
        cj = json.dumps(categories, ensure_ascii=False, separators=(",", ":"))
        pj = json.dumps(products, ensure_ascii=False, separators=(",", ":"))
        if len(cj.encode()) > 2 * 1024 * 1024 or len(pj.encode()) > MAX_JSON:
            fail("缓存超过大小限制", 502)
        return categories, products, cj, pj

    def version():
        return utc() + "-" + secrets.token_urlsafe(12)

    def audit(conn, action, site_id):
        user = current() if callable(current) else None
        conn.execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", ((user["id"] if user else None), action, str(site_id), utc()))

    def snapshot(row):
        return (row["updated_at"] if "updated_at" in row.keys() else None, int(row["enabled"]), row["api_key_enc"], row["api_secret_enc"], row["protocol"])

    def transport_imports():
        # Kept in one place so routes never implement protocol/network semantics.
        from .site_protocols import test_connection, fetch_catalog
        return test_connection, fetch_catalog

    def protocol_site(row):
        return {k: row[k] for k in row.keys()}

    def credentials(row):
        return (decrypt(row["api_key_enc"]) if row["api_key_enc"] else "",
                decrypt(row["api_secret_enc"]) if row["api_secret_enc"] else "")

    def operation_failure(site_id, snap, message, status):
        # Never let an in-flight request write over a concurrent disable/edit.
        if status != 503:
            with transaction() as conn:
                current = conn.execute("SELECT * FROM external_sites WHERE id=?", (site_id,)).fetchone()
                if current and snapshot(current) == snap and current["enabled"]:
                    conn.execute("UPDATE external_sites SET status='error',last_error=? WHERE id=?", (message, site_id))
        fail(message, status)

    @app.route("/api/admin/external-sites", methods=["GET", "POST"])
    @app.route("/api/admin/external-sites/<int:site_id>", methods=["PUT", "DELETE"])
    def external_sites(site_id=None):
        require_admin()
        if request.method == "GET":
            rows = db().execute("SELECT * FROM external_sites ORDER BY id DESC").fetchall()
            return success(items=[view(r) for r in rows], capabilities={p: capabilities(p) for p in sorted(PROTOCOLS)})
        rate_limit("external-sites-write", 30)
        if request.method == "DELETE":
            with transaction() as conn:
                if not conn.execute("SELECT 1 FROM external_sites WHERE id=?", (site_id,)).fetchone(): fail("外部站点不存在", 404)
                conn.execute("UPDATE external_sites SET enabled=0,status='disabled',last_error='',updated_at=? WHERE id=?", (version(), site_id))
                audit(conn, "external-site.archive", site_id)
            return success()
        data = body(); old = site_row(site_id) if site_id else None
        name = text(data.get("name", old["name"] if old else ""), 120)
        base = valid_origin(data.get("base_url", old["base_url"] if old else ""))
        protocol = require_protocol(data.get("protocol", old["protocol"] if old and "protocol" in old.keys() else "dujiao_next"))
        if not name: fail("名称不能为空")
        clear = data.get("clear_credentials") is True
        if clear:
            requested_enabled = data.get("enabled", False)
            if not isinstance(requested_enabled, bool): fail("enabled必须是布尔值")
            if requested_enabled:
                if old:
                    with transaction() as conn:
                        conn.execute("UPDATE external_sites SET api_key_enc='',api_secret_enc='',enabled=0,status='disabled',last_error='',updated_at=? WHERE id=?", (version(), site_id))
                        audit(conn, "external-site.update", site_id)
                fail("启用站点必须配置完整密钥", 400)
            key, sec, enabled = "", "", False
        else:
            kv, sv = data.get("api_key"), data.get("api_secret")
            key = old["api_key_enc"] if old and (kv is None or (isinstance(kv, str) and not kv.strip())) else (encrypt(secret(kv, "api_key")) if kv is not None else "")
            sec = old["api_secret_enc"] if old and (sv is None or (isinstance(sv, str) and not sv.strip())) else (encrypt(secret(sv, "api_secret")) if sv is not None else "")
            enabled = data.get("enabled", bool(old["enabled"]) if old else False)
            if not isinstance(enabled, bool): fail("enabled必须是布尔值")
            if enabled and (not key or not sec): fail("启用站点必须配置完整密钥", 400)
        with transaction() as conn:
            if old:
                if protocol != old["protocol"] or base != old["base_url"]:
                    if (conn.execute("SELECT 1 FROM external_site_mappings WHERE site_id=? LIMIT 1", (site_id,)).fetchone()
                            or conn.execute("SELECT 1 FROM external_site_cache WHERE site_id=?", (site_id,)).fetchone()):
                        fail("已有缓存或映射时不可修改protocol或base_url", 409)
                try:
                    conn.execute("UPDATE external_sites SET name=?,protocol=?,base_url=?,api_key_enc=?,api_secret_enc=?,enabled=?,status=?,updated_at=? WHERE id=?", (name, protocol, base, key, sec, int(enabled), "enabled" if enabled else "disabled", version(), site_id))
                except sqlite3.IntegrityError:
                    fail("base_url已存在", 409)
                audit(conn, "external-site.update", site_id)
            else:
                try:
                    site_id = conn.execute("INSERT INTO external_sites(name,protocol,base_url,api_key_enc,api_secret_enc,enabled,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)", (name, protocol, base, key, sec, int(enabled), "enabled" if enabled else "disabled", utc(), version())).lastrowid
                except sqlite3.IntegrityError:
                    fail("base_url已存在", 409)
                audit(conn, "external-site.create", site_id)
        return success(site=view(site_row(site_id)))

    @app.get("/api/admin/external-sites/<int:site_id>/catalog")
    def catalog(site_id):
        require_admin(); site = site_row(site_id)
        cache = db().execute("SELECT * FROM external_site_cache WHERE site_id=?", (site_id,)).fetchone()
        return success(protocol=site["protocol"], products=json.loads(cache["products_json"]) if cache else [], categories=json.loads(cache["categories_json"]) if cache else [], mappings=[dict(r) for r in db().execute("SELECT id,product_id,upstream_product_id,upstream_sku_id,created_at FROM external_site_mappings WHERE site_id=? ORDER BY id", (site_id,))], cached_at=cache["updated_at"] if cache else None)

    @app.post("/api/admin/external-sites/<int:site_id>/test")
    def test_site(site_id):
        require_admin(); rate_limit("external-site-test", 20); site = site_row(site_id)
        if not site["enabled"] or site["status"] == "disabled": fail("禁用站点不能测试", 409)
        snap = snapshot(site); key, sec = credentials(site)
        if not key or not sec: fail("启用站点必须配置完整密钥", 409)
        test_connection, _ = transport_imports()
        try: profile = test_connection(protocol_site(site), key, sec, app)
        except APIError as exc:
            operation_failure(site_id, snap, "外部站点测试失败", exc.status)
        except Exception:
            operation_failure(site_id, snap, "外部站点测试失败", 502)
        if not isinstance(profile, dict): operation_failure(site_id, snap, "外部站点测试失败", 502)
        summary = {k: profile[k] for k in PROFILE_KEYS if k in profile}
        now = utc()
        with transaction() as conn:
            current = conn.execute("SELECT * FROM external_sites WHERE id=?", (site_id,)).fetchone()
            if not current or snapshot(current) != snap or not current["enabled"]:
                fail("外部站点连接已变更，请重试", 409)
            conn.execute("UPDATE external_sites SET status='ok',last_test_at=?,last_error='' WHERE id=?", (now, site_id))
            audit(conn, "external-site.test", site_id)
        return success(profile=summary, tested_at=now)

    @app.post("/api/admin/external-sites/<int:site_id>/sync")
    def sync_site(site_id):
        require_admin(); rate_limit("external-site-sync", 10); site = site_row(site_id)
        if not site["enabled"] or site["status"] == "disabled": fail("禁用站点不能同步", 409)
        snap = snapshot(site); key, sec = credentials(site)
        if not key or not sec: fail("启用站点必须配置完整密钥", 409)
        _, fetch_catalog = transport_imports()
        try: result = fetch_catalog(protocol_site(site), key, sec, app)
        except APIError as exc:
            operation_failure(site_id, snap, "外部站点同步失败", exc.status)
        except Exception:
            operation_failure(site_id, snap, "外部站点同步失败", 502)
        cats, products, cj, pj = safe_cache(result); now = utc()
        with transaction() as conn:
            current = conn.execute("SELECT * FROM external_sites WHERE id=?", (site_id,)).fetchone()
            if not current or snapshot(current) != snap or not current["enabled"]: fail("外部站点连接已变更，请重新同步", 409)
            conn.execute("INSERT INTO external_site_cache(site_id,categories_json,products_json,updated_at) VALUES(?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET categories_json=excluded.categories_json,products_json=excluded.products_json,updated_at=excluded.updated_at", (site_id, cj, pj, now))
            conn.execute("UPDATE external_sites SET status='ok',last_sync_at=?,last_error='' WHERE id=?", (now, site_id))
            audit(conn, "external-site.sync", site_id)
        return success(counts={"categories": len(cats), "products": len(products)}, synced_at=now)

    def cached_product(conn, site_id, up, sku):
        row = conn.execute("SELECT products_json FROM external_site_cache WHERE site_id=?", (site_id,)).fetchone()
        if not row: return False
        try: items = json.loads(row[0])
        except (TypeError, ValueError): return False
        for x in items:
            if isinstance(x, dict) and str(x.get("id", x.get("product_id", ""))) == up:
                if not sku: return True
                sku_items = x.get("skus", [])
                if not isinstance(sku_items, list): sku_items = []
                if str(x.get("sku_id", x.get("sku", ""))) == sku: return True
                for s in sku_items:
                    if isinstance(s, dict) and str(s.get("id", s.get("sku_id", s.get("sku", "")))) == sku: return True
        return False

    @app.post("/api/admin/external-sites/<int:site_id>/mappings")
    def add_mapping(site_id):
        require_admin(); rate_limit("external-site-mapping", 30); data = body(); product_id = number(data.get("product_id"), 1); up = text(data.get("upstream_product_id", ""), 256); sku = text(data.get("upstream_sku_id", ""), 256)
        with transaction() as conn:
            if not conn.execute("SELECT 1 FROM external_sites WHERE id=?", (site_id,)).fetchone(): fail("外部站点不存在", 404)
            if not conn.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone(): fail("本地商品不存在", 404)
            if not cached_product(conn, site_id, up, sku): fail("远端商品或SKU不在缓存中", 400)
            try: mid = conn.execute("INSERT INTO external_site_mappings(site_id,product_id,upstream_product_id,upstream_sku_id,created_at) VALUES(?,?,?,?,?)", (site_id, product_id, up, sku, utc())).lastrowid
            except Exception: fail("映射已存在", 409)
            audit(conn, "external-site.mapping.create", site_id)
        return success(mapping=dict(db().execute("SELECT * FROM external_site_mappings WHERE id=?", (mid,)).fetchone()))

    @app.delete("/api/admin/external-sites/<int:site_id>/mappings/<int:mapping_id>")
    def delete_mapping(site_id, mapping_id):
        require_admin(); rate_limit("external-site-mapping", 30)
        with transaction() as conn:
            if conn.execute("DELETE FROM external_site_mappings WHERE id=? AND site_id=?", (mapping_id, site_id)).rowcount != 1: fail("映射不存在", 404)
            audit(conn, "external-site.mapping.delete", site_id)
        return success()

    @app.post("/api/admin/external-sites/<int:site_id>/import")
    def import_product(site_id):
        require_admin(); rate_limit("external-site-import", 20); data = body(); up = text(data.get("upstream_product_id", ""), 256); sku = text(data.get("upstream_sku_id", ""), 256); price = number(data.get("price_cents"), 0, 1000000000); name = text(data.get("name", ""), 120) or ("外部商品 " + up)
        with transaction() as conn:
            if not conn.execute("SELECT 1 FROM external_sites WHERE id=?", (site_id,)).fetchone(): fail("外部站点不存在", 404)
            if not cached_product(conn, site_id, up, sku): fail("远端商品或SKU不在缓存中", 400)
            if conn.execute("SELECT 1 FROM external_site_mappings WHERE site_id=? AND upstream_product_id=? AND upstream_sku_id=?", (site_id, up, sku)).fetchone(): fail("映射已存在", 409)
            pid = conn.execute("INSERT INTO products(name,description,price_cents,delivery_type,stock,accent,badge,active,created_at) VALUES(?,?,?,?,?,?,?,?,?)", (name, "外部站点导入草稿", price, "manual", 0, "#dcebe6", "外部草稿", 0, utc())).lastrowid
            mid = conn.execute("INSERT INTO external_site_mappings(site_id,product_id,upstream_product_id,upstream_sku_id,created_at) VALUES(?,?,?,?,?)", (site_id, pid, up, sku, utc())).lastrowid
            audit(conn, "external-site.import", site_id)
        return success(product_id=pid, mapping_id=mid, draft=True)
