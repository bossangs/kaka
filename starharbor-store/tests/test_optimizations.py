"""Regression tests for the hark/optimize-ui pass: proxy-aware rate limits, SEO stock,
LIKE escaping, batched views and static asset caching."""
import gzip

from shop import create_app

SECRET = "O" * 48
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"


def make_app(tmp_path, **extra):
    config = {
        "TESTING": True,
        "SECRET_KEY": SECRET,
        "DATABASE": str(tmp_path / "opt.db"),
        "PUBLIC_BASE_URL": "http://127.0.0.1:8080",
        "ADMIN_EMAIL": ADMIN_EMAIL,
        "ADMIN_PASSWORD": ADMIN_PASSWORD,
        "DEMO_SEED": True,
    }
    config.update(extra)
    return create_app(config)


def csrf(client, **kw):
    return client.get("/api/bootstrap", **kw).json["csrf_token"]


def test_seo_category_page_counts_auto_delivery_cards_as_stock(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    # Demo category 1 holds only auto-delivery products with 12 cards each; products.stock is 0 for them.
    page = client.get("/categories/1", follow_redirects=True).get_data(as_text=True)
    assert "库存 12" in page and "缺货" not in page


def test_search_treats_like_wildcards_literally(tmp_path):
    client = make_app(tmp_path).test_client()
    assert client.get("/api/products?q=%25").json["items"] == []
    assert client.get("/api/products?q=_").json["items"] == []
    assert len(client.get("/api/products?q=体验").json["items"]) >= 1


def test_product_list_reports_card_stock_in_batch(tmp_path):
    client = make_app(tmp_path).test_client()
    items = client.get("/api/products").json["items"]
    auto = [p for p in items if p["delivery_type"] == "auto"]
    manual = [p for p in items if p["delivery_type"] == "manual"]
    assert auto and all(p["stock"] == 12 for p in auto)
    assert manual and all(p["stock"] in (20, 25) for p in manual)
    assert all(p["active"] is True for p in items)


def test_rate_limit_uses_forwarded_client_ip_only_when_proxy_is_trusted(tmp_path):
    # Untrusted (default): X-Forwarded-For is ignored, so a spoofed header cannot dodge the limit.
    app = make_app(tmp_path / "a")
    client = app.test_client()
    token = csrf(client)
    codes = [client.post("/api/orders/lookup", json={"order_no": "x", "email": "a@b.cc", "lookup_password": "nope1234"},
                         headers={"X-CSRF-Token": token, "X-Forwarded-For": f"10.0.0.{i}"}).status_code for i in range(14)]
    assert codes.count(429) >= 1

    # Trusted single proxy hop: each real visitor gets its own bucket.
    app = make_app(tmp_path / "b", TRUSTED_PROXY_HOPS=1)
    client = app.test_client()
    token = csrf(client)
    codes = [client.post("/api/orders/lookup", json={"order_no": "x", "email": "a@b.cc", "lookup_password": "nope1234"},
                         headers={"X-CSRF-Token": token, "X-Forwarded-For": f"10.0.0.{i}"}).status_code for i in range(14)]
    assert 429 not in codes and set(codes) == {403}


def test_invalid_proxy_hops_is_rejected(tmp_path):
    import pytest
    with pytest.raises(RuntimeError):
        make_app(tmp_path, TRUSTED_PROXY_HOPS="many")


def test_templates_use_versioned_assets_and_static_is_cached_and_gzipped(tmp_path):
    client = make_app(tmp_path).test_client()
    for page in ("/", "/admin"):
        html = client.get(page).get_data(as_text=True)
        assert "?v=" in html
    html = client.get("/").get_data(as_text=True)
    start = html.index("/static/store.css?v=")
    url = html[start:html.index('"', start)]
    versioned = client.get(url, headers={"Accept-Encoding": "gzip"})
    assert versioned.status_code == 200
    assert "immutable" in versioned.headers["Cache-Control"]
    assert versioned.headers.get("Content-Encoding") == "gzip"
    assert b":root" in gzip.decompress(versioned.data)
    bare = client.get("/static/store.css")
    assert bare.headers["Cache-Control"] == "no-cache" and "Content-Encoding" not in bare.headers


def test_failed_login_for_unknown_email_and_wrong_password_share_message(tmp_path):
    client = make_app(tmp_path).test_client()
    token = csrf(client)
    a = client.post("/api/auth/login", json={"email": "nobody@example.test", "password": "x"}, headers={"X-CSRF-Token": token})
    b = client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": "WrongPassword99"}, headers={"X-CSRF-Token": token})
    c = client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": 12345}, headers={"X-CSRF-Token": token})
    assert a.status_code == b.status_code == c.status_code == 401
    assert a.json["error"] == b.json["error"] == c.json["error"]
    ok = client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": token})
    assert ok.status_code == 200


def test_admin_order_list_batches_items_deliveries_and_api_source(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(client)
    products = client.get("/api/products").json["items"]
    free_auto = next(p for p in products if p["price_cents"] == 0 and p["delivery_type"] == "auto")
    created = []
    for _ in range(3):
        r = client.post("/api/orders", json={"email": "buyer@example.test", "lookup_password": "lookup-pass",
                                             "items": [{"product_id": free_auto["id"], "quantity": 1}]}, headers={"X-CSRF-Token": token})
        assert r.status_code == 200
        created.append((r.json["order"]["order_no"], r.json["order_token"]))
    no, order_token = created[0]
    paid = client.post(f"/api/orders/{no}/checkout", json={"provider": "free"}, headers={"X-CSRF-Token": token, "X-Order-Token": order_token})
    assert paid.status_code == 200 and paid.json["order"]["status"] == "fulfilled"
    client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": token})
    token = csrf(client)
    items = client.get("/api/admin/orders").json["items"]
    by_no = {o["order_no"]: o for o in items}
    assert len(by_no[no]["deliveries"]) == 1 and by_no[no]["deliveries"][0]["content"].startswith("TEST-STARHARBOR-")
    assert all(len(by_no[n]["items"]) == 1 and by_no[n]["source"] == {"type": "web", "name": "商城前台"} for n, _ in created)
    assert by_no[created[1][0]]["deliveries"] == []
    dash = client.get("/api/admin/dashboard").json
    assert dash["recent_orders"] and all("deliveries" in o for o in dash["recent_orders"])
