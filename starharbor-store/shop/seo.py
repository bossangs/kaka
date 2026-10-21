"""SEO routes and metadata storage for the store."""
import html
import ipaddress
import os
import re
from urllib.parse import urljoin, urlparse

import requests
from flask import Response, jsonify, render_template, request

KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,128}$")
ENDPOINTS = {"https://api.indexnow.org/indexnow", "https://www.bing.com/indexnow"}


def _bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _base(app):
    value = str(app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    return value or request.url_root.rstrip("/")


def _public_base(app):
    return _base(app)


def _validate_canonical(value, allow_empty=True):
    value = str(value or "").strip()
    if not value and allow_empty:
        return ""
    # Canonicals are local absolute paths only.  In particular, prevent // and
    # /https:// tricks which urljoin would otherwise turn into another origin.
    parsed = urlparse(value)
    if (not value.startswith("/") or value.startswith("//") or "\\" in value or
            "#" in value or "\r" in value or "\n" in value or
            parsed.scheme or parsed.netloc or "://" in value or
            re.match(r"^/[A-Za-z][A-Za-z0-9+.-]*:", value)):
        raise ValueError("canonical必须是本站相对路径且不得包含scheme、fragment或反斜线")
    return value[:500]


def _same_public_url(app, path):
    path = _validate_canonical(path, allow_empty=False)
    # urljoin is safe after validation, and this also normalizes the origin.
    return urljoin(_public_base(app) + "/", path.lstrip("/"))


def _safe_json(value):
    import json
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def _row_dict(row):
    return dict(row) if row is not None else None


def _admin_result(require_admin):
    result = require_admin()
    if hasattr(result, "status_code"):
        return None, result
    return result, None


def _meta(conn, entity, entity_id):
    row = conn.execute("SELECT entity,entity_id,title,description,canonical FROM seo_meta WHERE entity=? AND entity_id=?", (entity, entity_id)).fetchone()
    return _row_dict(row) if row else {"entity": entity, "entity_id": entity_id, "title": "", "description": "", "canonical": ""}


def _site(conn):
    rows = conn.execute("SELECT key,value FROM seo_settings").fetchall()
    out = {r[0]: r[1] for r in rows}
    out.setdefault("site_title", "星屿 STARHARBOR · 数字商品航站")
    out.setdefault("site_description", "星屿精选数字商品，清晰交付，可靠查单。")
    # A production-enabled env defaults the admin gate to enabled, while an
    # explicit database value remains the second AND gate.
    out.setdefault("enabled", "1" if _bool("SEO_INDEXING_ENABLED") else "0")
    out.setdefault("indexnow", "1" if _bool("INDEXNOW_ENABLED") else "0")
    out.setdefault("site_canonical", "/")
    try:
        out["site_canonical"] = _validate_canonical(out["site_canonical"] or "/", allow_empty=False)
    except ValueError:
        out["site_canonical"] = "/"
    return out


def _effective_site(app, conn):
    out = _site(conn)
    out["enabled"] = "1" if (_bool("SEO_INDEXING_ENABLED") and out.get("enabled") == "1") else "0"
    return out


def _upsert_meta(conn, entity, entity_id, data):
    title = str(data.get("title") or "").strip()[:200]
    description = str(data.get("description") or "").strip()[:500]
    canonical = _validate_canonical(data.get("canonical"), allow_empty=True)
    conn.execute("INSERT INTO seo_meta(entity,entity_id,title,description,canonical) VALUES(?,?,?,?,?) ON CONFLICT(entity,entity_id) DO UPDATE SET title=excluded.title,description=excluded.description,canonical=excluded.canonical", (entity, int(entity_id), title, description, canonical))


def _allowed_urls(app, conn):
    urls = [_same_public_url(app, "/")]
    for r in conn.execute("SELECT id FROM products WHERE active=1 ORDER BY id").fetchall():
        urls.append(_same_public_url(app, f"/products/{r[0]}"))
    for r in conn.execute("SELECT c.id FROM categories c WHERE EXISTS (SELECT 1 FROM products p WHERE p.category_id=c.id AND p.active=1) ORDER BY c.id").fetchall():
        urls.append(_same_public_url(app, f"/categories/{r[0]}"))
    return urls


def _indexnow_config(app, conn):
    key = os.getenv("INDEXNOW_KEY", "").strip()
    endpoint = os.getenv("INDEXNOW_ENDPOINT", "https://api.indexnow.org/indexnow").strip()
    enabled = _bool("INDEXNOW_ENABLED") and _site(conn).get("indexnow") == "1"
    return enabled, key, endpoint


def _public_https(app):
    parsed = urlparse(_public_base(app))
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        return False
    try:
        return not ipaddress.ip_address(host).is_private
    except ValueError:
        return True


def home_meta(app=None, db=None):
    if app is None:
        from flask import current_app
        app = current_app
    if db is None:
        db = app.extensions.get("seo_db")
    if db is None:
        raise RuntimeError("SEO has not been registered")
    c = db() if callable(db) else db
    s = _effective_site(app, c)
    canonical = _same_public_url(app, s.get("site_canonical") or "/")
    return {"title": s["site_title"], "description": s["site_description"], "canonical": canonical, "robots": "index,follow" if s["enabled"] == "1" else "noindex,nofollow"}


def register(app, db, require_admin, product_view):
    app.extensions["seo_db"] = db
    conn = db()
    conn.executescript("""CREATE TABLE IF NOT EXISTS seo_meta(entity TEXT,entity_id INT,title TEXT NOT NULL DEFAULT '',description TEXT NOT NULL DEFAULT '',canonical TEXT NOT NULL DEFAULT '',PRIMARY KEY(entity,entity_id)); CREATE TABLE IF NOT EXISTS seo_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);""")
    conn.commit()

    @app.get("/api/admin/seo")
    def seo_site_get():
        _, fail = _admin_result(require_admin)
        if fail: return fail
        return jsonify(ok=True, seo=_site(db()))

    @app.put("/api/admin/seo")
    def seo_site_put():
        _, fail = _admin_result(require_admin)
        if fail: return fail
        data = request.get_json(silent=True) or {}; c = db()
        try:
            vals = {"site_title": str(data.get("site_title") or "").strip()[:200], "site_description": str(data.get("site_description") or "").strip()[:500]}
            if "site_canonical" in data: vals["site_canonical"] = _validate_canonical(data.get("site_canonical"), allow_empty=False)
            for key in ("enabled", "indexnow"):
                if key in data: vals[key] = "1" if bool(data[key]) else "0"
            for k, v in vals.items(): c.execute("INSERT INTO seo_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
            c.commit(); return jsonify(ok=True, seo=_site(c))
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400

    @app.get("/api/admin/seo/<entity>/<int:entity_id>")
    def seo_entity_get(entity, entity_id):
        _, fail = _admin_result(require_admin)
        if fail: return fail
        if entity not in {"product", "category"}: return jsonify(ok=False, error="实体类型无效"), 400
        return jsonify(ok=True, meta=_meta(db(), entity, entity_id))

    @app.put("/api/admin/seo/<entity>/<int:entity_id>")
    def seo_entity_put(entity, entity_id):
        _, fail = _admin_result(require_admin)
        if fail: return fail
        if entity not in {"product", "category"}: return jsonify(ok=False, error="实体类型无效"), 400
        try:
            c = db(); _upsert_meta(c, entity, entity_id, request.get_json(silent=True) or {}); c.commit()
            return jsonify(ok=True, meta=_meta(c, entity, entity_id))
        except ValueError as e: return jsonify(ok=False, error=str(e)), 400

    @app.get("/seo-admin")
    def seo_admin_page():
        _, fail = _admin_result(require_admin)
        if fail: return fail
        return render_template("seo_admin.html", seo=_site(db()))

    @app.get("/products/<int:entity_id>")
    def seo_product(entity_id):
        p = db().execute("SELECT * FROM products WHERE id=? AND active=1", (entity_id,)).fetchone()
        if not p: return jsonify(ok=False, error="商品不存在"), 404
        public = product_view(p); m = _meta(db(), "product", entity_id); title = m["title"] or public.get("name", p["name"]); desc = m["description"] or public.get("description", p["description"]); canonical = _same_public_url(app, _validate_canonical(m["canonical"] or f"/products/{entity_id}", allow_empty=False))
        price = int(public.get("price_cents", p["price_cents"])); stock = int(public.get("stock", p["stock"]))
        offer = {"@type":"Offer", "priceCurrency":"CNY", "price":f"{price/100:.2f}", "availability":"https://schema.org/InStock" if stock > 0 else "https://schema.org/OutOfStock", "url":canonical}
        return render_template("seo.html", title=title, description=desc, canonical=canonical, heading=title, body=desc, products=[{"id": entity_id, "name": public.get("name", p["name"]), "price": f"{price/100:.2f}", "stock": stock}], jsonld=_safe_json({"@context":"https://schema.org","@type":"Product","name":public.get("name",p["name"]),"description":desc,"offers":offer}), seo=_effective_site(app, db()))

    @app.get("/categories/<int:entity_id>")
    def seo_category(entity_id):
        c = db().execute("SELECT * FROM categories WHERE id=?", (entity_id,)).fetchone()
        if not c: return jsonify(ok=False, error="分类不存在"), 404
        products = db().execute("SELECT id,name,description,price_cents,stock FROM products WHERE category_id=? AND active=1 ORDER BY id", (entity_id,)).fetchall()
        if not products: return jsonify(ok=False, error="分类不存在"), 404
        m = _meta(db(), "category", entity_id); title = m["title"] or c["name"]; desc = m["description"] or f"{c['name']}分类商品"; canonical = _same_public_url(app, _validate_canonical(m["canonical"] or f"/categories/{entity_id}", allow_empty=False))
        items = [{"@type":"ListItem","position":i,"url":_same_public_url(app,f"/products/{p['id']}"),"name":p["name"]} for i,p in enumerate(products,1)]
        listing = [{"id":p["id"],"name":p["name"],"description":p["description"],"price":f"{int(p['price_cents'])/100:.2f}","stock":int(p["stock"])} for p in products]
        return render_template("seo.html", title=title, description=desc, canonical=canonical, heading=title, body=desc, products=listing, jsonld=_safe_json({"@context":"https://schema.org","@type":"ItemList","name":title,"itemListElement":items}), seo=_effective_site(app, db()))

    @app.get("/sitemap.xml")
    def sitemap():
        xml = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">" + "".join(f"<url><loc>{html.escape(u, quote=True)}</loc></url>" for u in _allowed_urls(app, db())) + "</urlset>"
        return Response(xml, mimetype="application/xml")

    @app.get("/robots.txt")
    def robots():
        lines = ["User-agent: *"]
        if _effective_site(app, db())["enabled"] != "1": lines.append("Disallow: /")
        else: lines += ["Disallow: /admin", "Disallow: /api", "Disallow: /seo-admin", "Disallow: /account"]
        lines.append("Sitemap: " + _same_public_url(app, "/sitemap.xml")); return Response("\n".join(lines) + "\n", mimetype="text/plain")

    @app.get("/<key>.txt")
    def indexnow_key(key):
        enabled, configured, _ = _indexnow_config(app, db())
        if enabled and configured and KEY_RE.fullmatch(key) and key == configured: return Response(key + "\n", mimetype="text/plain")
        return Response("Not found\n", status=404, mimetype="text/plain")

    @app.post("/api/admin/seo/indexnow")
    def indexnow():
        _, fail = _admin_result(require_admin)
        if fail: return fail
        enabled, key, endpoint = _indexnow_config(app, db()); allowed = _allowed_urls(app, db()); data = request.get_json(silent=True) or {}
        if "urls" in data:
            requested = data.get("urls")
            if not isinstance(requested, list) or not requested or any(u not in allowed for u in requested):
                return jsonify(ok=False, error="URL列表为空或包含不允许的URL"), 400
            urls = requested
        else:
            urls = allowed
        preview = {"endpoint": endpoint, "urlList": urls, "count": len(urls), "dry_run": True}
        if data.get("dry_run", True) is not False: return jsonify(ok=True, preview=preview)
        if data.get("confirm") != "SUBMIT" or not enabled or not KEY_RE.fullmatch(key) or endpoint not in ENDPOINTS or not _public_https(app): return jsonify(ok=False, error="未满足IndexNow提交条件", preview=preview), 400
        payload = {"host": urlparse(_public_base(app)).hostname, "key": key, "keyLocation": _same_public_url(app, f"/{key}.txt"), "urlList": urls}
        try:
            response = requests.post(endpoint, json=payload, timeout=10, allow_redirects=False)
        except requests.RequestException:
            return jsonify(ok=False, error="IndexNow网络请求失败", preview=preview), 502
        if not 200 <= response.status_code < 300:
            return jsonify(ok=False, error="IndexNow返回非成功状态", status=response.status_code, preview=preview), 502
        return jsonify(ok=True, status=response.status_code, submitted=len(urls))

    return app
