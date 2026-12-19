"""商品图片 + 前台隐藏货源：上传/URL/删除、/uploads 路由、迁移、SEO、上游四协议导入图片与补全、下游输出、备份恢复。网络全部 mock。"""
import hashlib
import json
import sqlite3
import struct
import zlib
from urllib.parse import urlsplit

import pytest

from shop import create_app, images, netguard, upstream
from tests.test_supply_chain import ADMIN_EMAIL, ADMIN_PASSWORD, SECRET_A, SECRET_B, create_reseller, csrf, login_admin, site_creds, buyer_pays_with_wallet


def png(color=(10, 120, 200), size=4):
    raw = b"".join(b"\x00" + bytes(color) * size for _ in range(size))
    def chunk(kind, data): return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


PNG = png()
GIF = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"


def make(tmp_path, name, secret, **extra):
    cfg = {"TESTING": True, "SECRET_KEY": secret, "DATABASE": str(tmp_path / name / "store.db"), "PUBLIC_BASE_URL": f"https://{name}.example.com",
           "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True}
    cfg.update(extra)
    return create_app(cfg)


class FakeResponse:
    def __init__(self, r):
        self.status_code, self._r = r.status_code, r
        self.headers = dict(r.headers)
        self.content = r.get_data()

    def json(self):
        return json.loads(self._r.get_data(as_text=True))


@pytest.fixture
def pair(tmp_path, monkeypatch):
    supplier = make(tmp_path, "supplier", SECRET_B)
    shop = make(tmp_path, "shop", SECRET_A)
    sc, ac = supplier.test_client(), shop.test_client()
    state = {"calls": [], "broken_images": False}

    def fake_http(method, url, **kwargs):
        netguard.check_url(url)
        parts = urlsplit(url)
        assert parts.hostname == "supplier.example.com"
        state["calls"].append((method, parts.path))
        if parts.path.startswith("/uploads/") and state["broken_images"]:
            raise ConnectionError("down")
        path = parts.path + ("?" + parts.query if parts.query else "")
        return FakeResponse(sc.open(path, method=method, data=kwargs.get("data"), headers=kwargs.get("headers") or {}))

    monkeypatch.setattr(upstream, "_http", fake_http)
    return supplier, shop, sc, ac, state


def upload(c, h, pid, data=PNG, ctype="application/octet-stream"):
    return c.post(f"/api/admin/products/{pid}/image", data=data, headers={**h, "Content-Type": ctype})


def product_by_slug(c, slug):
    return next(p for p in c.get("/api/products").json["items"] if p["slug"] == slug)


def test_upload_serve_delete_and_validation(tmp_path):
    app = make(tmp_path, "solo", "S" * 48); c = app.test_client(); h = login_admin(c)
    pid = product_by_slug(c, "creator-license")["id"]
    assert product_by_slug(c, "creator-license")["image"] == ""
    r = upload(c, h, pid)
    assert r.status_code == 200, r.json
    img = r.json["product"]["image"]
    assert img.startswith("/uploads/products/") and img.endswith(".png")
    assert r.json["product"]["image_url"] == "https://solo.example.com" + img
    served = c.get(img)
    assert served.status_code == 200 and served.mimetype == "image/png" and served.data == PNG
    assert "immutable" in served.headers["Cache-Control"] and "max-age=31536000" in served.headers["Cache-Control"]
    assert served.headers["X-Content-Type-Options"] == "nosniff"
    assert (tmp_path / "solo" / "uploads" / img[len("/uploads/"):]).is_file()
    # public listing carries the picture
    assert product_by_slug(c, "creator-license")["image"] == img
    # bad magic / svg / too big / multipart
    assert upload(c, h, pid, b"<svg xmlns='http://www.w3.org/2000/svg'/>" * 3).status_code == 400
    assert upload(c, h, pid, b"\xff\xd8\xff" + b"0" * (5 * 1024 * 1024)).status_code in (400, 413)
    multi = c.post(f"/api/admin/products/{pid}/image", data={"file": (__import__("io").BytesIO(GIF), "a.gif")}, headers=h, content_type="multipart/form-data")
    assert multi.status_code == 200 and multi.json["product"]["image"].endswith(".gif")
    assert not c.get(img).status_code == 200  # replaced picture is removed from disk
    # traversal / unknown names
    for bad in ("/uploads/../store.db", "/uploads/products/../../store.db", "/uploads/products/x.png", "/uploads/products/" + "a" * 32 + ".svg", "/uploads/%2e%2e/store.db"):
        assert c.get(bad).status_code == 404, bad
    # needs admin + csrf
    anon = app.test_client()
    assert anon.post(f"/api/admin/products/{pid}/image", data=PNG, headers={"X-CSRF-Token": csrf(anon), "Content-Type": "application/octet-stream"}).status_code == 401
    assert c.post(f"/api/admin/products/{pid}/image", data=PNG, headers={"Content-Type": "application/octet-stream"}).status_code == 403
    # delete
    gone = c.delete(f"/api/admin/products/{pid}/image", json={}, headers=h)
    assert gone.status_code == 200 and gone.json["product"]["image"] == ""
    assert not list((tmp_path / "solo" / "uploads" / "products").iterdir())


def test_image_from_url_uses_guarded_download(tmp_path, monkeypatch):
    app = make(tmp_path, "solo", "S" * 48); c = app.test_client(); h = login_admin(c)
    pid = product_by_slug(c, "creator-license")["id"]
    seen = []

    class R:
        def __init__(self, status, ctype, body): self.status_code, self.headers, self.content = status, {"Content-Type": ctype}, body

    def fake(method, url, **kw):
        seen.append((url, kw.get("timeout")))
        return {"https://cdn.example.org/a.png": R(200, "image/png", PNG), "https://cdn.example.org/html": R(200, "text/html", b"<html>" * 10),
                "https://cdn.example.org/fake.png": R(200, "image/png", b"<?php system($_GET[1]); ?>"), "https://cdn.example.org/404": R(404, "text/html", b"")}[url]
    monkeypatch.setattr(netguard, "request", fake)
    ok = c.post(f"/api/admin/products/{pid}/image", json={"url": "https://cdn.example.org/a.png"}, headers=h)
    assert ok.status_code == 200 and ok.json["product"]["image"].startswith("/uploads/products/")
    assert c.get(ok.json["product"]["image"]).data == PNG  # stored locally, never hot-linked
    for url in ("https://cdn.example.org/html", "https://cdn.example.org/fake.png", "https://cdn.example.org/404", "http://127.0.0.1/a.png", "file:///etc/passwd"):
        r = c.post(f"/api/admin/products/{pid}/image", json={"url": url}, headers=h)
        assert r.status_code == 400, url
    assert all(u.startswith("https://cdn.example.org/") for u, _ in seen)  # the private / file URLs never left the guard


def test_migration_adds_column_and_strips_upstream_badge(tmp_path):
    db = tmp_path / "old" / "store.db"; db.parent.mkdir()
    conn = sqlite3.connect(db)
    conn.executescript(open("shop/schema.sql").read())
    conn.execute("INSERT INTO products(name,description,price_cents,delivery_type,stock,badge,created_at) VALUES('旧上游','',100,'manual',3,'上游货源','2024-01-01')")
    conn.commit(); conn.close()
    app = create_app({"TESTING": True, "SECRET_KEY": "M" * 48, "DATABASE": str(db), "PUBLIC_BASE_URL": "https://old.example.com", "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD})
    with app.app_context():
        row = app.db().execute("SELECT badge,image FROM products").fetchone()
        assert row["badge"] == "" and row["image"] == ""
        assert "remote_image" in {r[1] for r in app.db().execute("PRAGMA table_info(upstream_products)")}
    assert "上游" not in app.test_client().get("/api/products").get_data(as_text=True)


def test_seo_page_and_jsonld_use_absolute_image(tmp_path):
    app = make(tmp_path, "solo", "S" * 48); c = app.test_client(); h = login_admin(c)
    p = product_by_slug(c, "creator-license")
    img = upload(c, h, p["id"]).json["product"]["image"]
    page = c.get("/products/creator-license").get_data(as_text=True)
    assert f'<meta property="og:image" content="https://solo.example.com{img}">' in page
    ld = json.loads(page.split('<script type="application/ld+json">')[1].split("</script>")[0])
    assert ld["image"] == ["https://solo.example.com" + img]
    assert f'src="{img}"' in page and 'loading="lazy"' not in page.split("<h1>")[0]
    cid = p["category_id"]
    slug = c.get("/api/categories").json["items"][[x["id"] for x in c.get("/api/categories").json["items"]].index(cid)]["slug"]
    cat = c.get(f"/categories/{slug}").get_data(as_text=True)
    assert f'src="{img}"' in cat and '"image":"https://solo.example.com' in cat


@pytest.mark.parametrize("protocol", ["starharbor", "acgfaka", "mcy", "dujiao"])
def test_import_downloads_picture_and_hides_supplier(pair, protocol):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license")
    sc.put(f"/api/admin/products/{src['id']}", json={"description": "<p>正版授权</p><img src=\"/assets/a.png\">售后请访问 https://supplier.example.com/help 或 www.supplier.example.com 联系 kf@supplier.example.com"}, headers=bh)
    supplier_img = upload(sc, bh, src["id"]).json["product"]["image"]
    kid, creds = create_reseller(sc, bh, protocol)
    # downstream compat surfaces expose the absolute picture URL
    if protocol == "starharbor":
        adapter = upstream.StarharborAdapter("https://supplier.example.com", creds["api_key"], creds["api_secret"])
    elif protocol == "acgfaka":
        adapter = upstream.AcgFakaAdapter("https://supplier.example.com", creds["app_id"], creds["app_key"])
    elif protocol == "mcy":
        adapter = upstream.McyAdapter("https://supplier.example.com", creds["app_id"], creds["app_key"])
    else:
        adapter = upstream.DujiaoAdapter("https://supplier.example.com", creds["api_key"], creds["api_secret"])
    listed = next(x for x in adapter.list_products() if x["name"].startswith("创作工具授权"))
    assert listed["image"] == "https://supplier.example.com" + supplier_img

    ah = login_admin(ac)
    cid, secret = site_creds(protocol, creds)
    sid = ac.post("/api/admin/upstream/sites", json={"name": "主货源", "protocol": protocol, "base_url": "https://supplier.example.com", "cred_id": cid, "cred_secret": secret,
                                                     "markup_type": "percent", "markup_value": 1000}, headers=ah).json["site"]["id"]
    imported = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": [listed["id"]]}, headers=ah)
    assert imported.status_code == 200 and imported.json["images"]["filled"] == 1, imported.json
    pid = imported.json["product_ids"][0]
    local = ac.get(f"/api/products/{pid}").json["product"]
    assert local["image"].startswith("/uploads/products/") and local["image"] != supplier_img
    assert local["image_url"] == "https://shop.example.com" + local["image"]
    assert ac.get(local["image"]).data == PNG
    assert local["badge"] == "" and local["auto_delivery"] is True and local["delivery_type"] == "manual"
    assert "<img" not in local["description"] and ("正版授权" in local["description"] or protocol == "acgfaka")  # acg-faka lists carry no description
    # admin can still tell it is an upstream product
    admin_item = next(p for p in ac.get("/api/admin/products").json["items"] if p["id"] == pid)
    assert admin_item["upstream_site"] == "主货源"
    # buyer-visible surfaces: no supplier host, site name or 上游/货源 wording
    no = buyer_pays_with_wallet(ac, ah, pid)
    order = ac.get(f"/api/orders/{no}").json["order"]
    assert order["status"] == "fulfilled" and order["deliveries"][0]["delivery_type"] == "auto" and order["items"][0]["delivery_type"] == "auto"
    slug = local["slug"]
    for body in (ac.get("/api/products").get_data(as_text=True), ac.get(f"/api/products/{pid}").get_data(as_text=True),
                 ac.get(f"/products/{slug}").get_data(as_text=True), ac.get(f"/api/orders/{no}").get_data(as_text=True), ac.get("/").get_data(as_text=True)):
        for word in ("supplier.example.com", "上游", "货源", "主货源"):
            assert word not in body, (word, body[:300])
    # the shop never hot-links: the only image fetch went to the supplier once, and pages reference local paths only
    assert sum(1 for m, p in state["calls"] if p.startswith("/uploads/")) == 1


def test_failed_download_is_filled_by_sync_and_fill_button(pair):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license"); upload(sc, bh, src["id"])
    kid, creds = create_reseller(sc, bh, "starharbor")
    ah = login_admin(ac)
    sid = ac.post("/api/admin/upstream/sites", json={"name": "S", "protocol": "starharbor", "base_url": "https://supplier.example.com", "cred_id": creds["api_key"], "cred_secret": creds["api_secret"]}, headers=ah).json["site"]["id"]
    rid = next(x["id"] for x in ac.get(f"/api/admin/upstream/sites/{sid}/remote-products").json["items"] if x["name"] == "创作工具授权")
    state["broken_images"] = True
    r = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": [rid]}, headers=ah)
    assert r.status_code == 200 and r.json["imported"] == 1 and r.json["images"]["failed"] == 1  # import still succeeds
    pid = r.json["product_ids"][0]
    assert ac.get(f"/api/products/{pid}").json["product"]["image"] == ""
    state["broken_images"] = False
    assert ac.post(f"/api/admin/upstream/sites/{sid}/sync", json={}, headers=ah).status_code == 200
    assert ac.get(f"/api/products/{pid}").json["product"]["image"].startswith("/uploads/products/")
    # a product imported before pictures existed: no remote_image recorded -> 「补全图片」 re-reads the listing
    with shop.app_context():
        shop.db().execute("UPDATE products SET image='' WHERE id=?", (pid,)); shop.db().execute("UPDATE upstream_products SET remote_image=''")
    filled = ac.post("/api/admin/upstream/fill-images", json={}, headers=ah)
    assert filled.status_code == 200 and filled.json["filled"] == 1 and filled.json["remaining"] == 0, filled.json
    assert ac.get(f"/api/products/{pid}").json["product"]["image"].startswith("/uploads/products/")
    # CLI used on the server after deploy
    with shop.app_context():
        shop.db().execute("UPDATE products SET image='' WHERE id=?", (pid,))
    out = shop.test_cli_runner().invoke(args=["fill-upstream-images"])
    assert out.exit_code == 0 and json.loads(out.output)["filled"] == 1


def test_adapters_resolve_relative_picture_paths(monkeypatch):
    def respond(body):
        class R:
            status_code = 200
            def json(self): return body
        return R()
    acg = {"code": 200, "data": [{"name": "G", "children": [{"code": "c1", "name": "A", "price": "1.00", "stock": 3, "cover": "/assets/cache/image/a.png"},
                                                            {"code": "c2", "name": "B", "price": "1.00", "stock": 3, "cover": "/favicon.ico"}]}]}
    monkeypatch.setattr(upstream, "_http", lambda m, u, **k: respond(acg))
    items = upstream.AcgFakaAdapter("https://up.example.net/", "1", "k").list_products()
    assert [i["image"] for i in items] == ["https://up.example.net/assets/cache/image/a.png", ""]
    mcy = {"code": 200, "data": [{"name": "M", "introduce": "", "picture_url": "/assets/item.png", "category": {"name": "x"},
                                  "sku": [{"id": 1, "name": "a", "stock_price": "1", "stock": 1, "picture_url": "https://img.example.org/s.webp"}, {"id": 2, "name": "b", "stock_price": "1", "stock": 1}]}]}
    monkeypatch.setattr(upstream, "_http", lambda m, u, **k: respond(mcy))
    assert [i["image"] for i in upstream.McyAdapter("https://m.example.net", "1", "k").list_products()] == ["https://img.example.org/s.webp", "https://m.example.net/assets/item.png"]
    dj = {"ok": True, "total": 1, "items": [{"id": 9, "title": {"zh-CN": "D"}, "description": {"zh-CN": "说明"}, "images": ["/uploads/p.jpg", "/uploads/q.jpg"], "skus": [{"id": 5, "price_amount": "2.00", "stock_quantity": 1, "is_active": True}]}]}
    monkeypatch.setattr(upstream, "_http", lambda m, u, **k: respond(dj))
    item = upstream.DujiaoAdapter("https://d.example.net", "k", "s").list_products()[0]
    assert item["image"] == "https://d.example.net/uploads/p.jpg" and item["description"] == "说明"
    assert images.resolve("https://a.example.net", "javascript:alert(1)") == "" and images.resolve("https://a.example.net", "//cdn.example.org/x.png") == "https://cdn.example.org/x.png"


def test_backup_restore_brings_pictures_back(tmp_path):
    app = make(tmp_path, "solo", "S" * 48); c = app.test_client(); h = login_admin(c)
    pid = product_by_slug(c, "creator-license")["id"]
    img = upload(c, h, pid).json["product"]["image"]
    name = c.post("/api/admin/system/backups", json={"confirmed": True}, headers=h).json["name"]
    raw = c.get(c.post(f"/api/admin/system/backups/{name}/token", json={"confirmed": True}, headers=h).json["url"]).data
    c.delete(f"/api/admin/products/{pid}/image", json={}, headers=h)
    assert c.get(img).status_code == 404
    init = c.post("/api/admin/system/restore/init", json={"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}, headers=h).json["upload_id"]
    for off in range(0, len(raw), 200 * 1024):
        c.put(f"/api/admin/system/restore/{init}/chunk?offset={off}", data=raw[off:off + 200 * 1024], headers={**h, "Content-Type": "application/octet-stream"})
    done = c.post(f"/api/admin/system/restore/{init}/finish", json={"confirmed": True, "confirm_text": "恢复备份"}, headers=h)
    assert done.status_code == 200, done.json
    assert c.get(img).data == PNG
    assert app.test_client().get(f"/api/products/{pid}").json["product"]["image"] == img


def test_downstream_compat_outputs_include_absolute_picture(pair):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license"); img = upload(sc, bh, src["id"]).json["product"]["image"]
    absolute = "https://supplier.example.com" + img
    kid, creds = create_reseller(sc, bh, "acgfaka")
    from shop.supply import php_sign
    form = {"app_id": creds["app_id"], "code": str(src["id"])}; form["sign"] = php_sign(form, creds["app_key"])
    assert sc.post("/shared/commodity/item", data=form).json["data"]["cover"] == absolute
    kid, creds = create_reseller(sc, bh, "mcy")
    data = {"id": str(src["id"])}
    item = sc.post("/plugin/open-api/item", data=data, headers={"Api-Id": creds["app_id"], "Api-Signature": php_sign(data, creds["app_key"], drop_arrays=True)}).json["data"]
    assert item["picture_url"] == absolute and item["sku"][0]["picture_url"] == absolute
