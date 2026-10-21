"""Contract tests for the admin-managed external-site connections.

These tests deliberately use the application test transport only in TESTING mode;
no test is allowed to contact an upstream site.
"""
import json
from urllib.parse import parse_qs

import pytest

from shop import create_app


SECRET = "E" * 48
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"


@pytest.fixture
def app(tmp_path):
    calls = []

    def transport(site, method, path, query, body, headers):
        calls.append((site, method, path, query, body, headers))
        if site.get("protocol") == "acg_faka":
            assert method == "POST" and path == "/shared/commodity/items"
            params = parse_qs(body.decode("ascii"), keep_blank_values=True)
            assert params.get("app_id") == ["acg-key"]
            assert "sign" in params and params["sign"]
            assert "app_key" not in params
            return {"code": 200, "data": [{"id": 3, "name": "ACG类", "children": [
                {"id": 7, "code": "UP-CODE", "name": "ACG模拟", "price": "2.00",
                 "user_price": "1.80", "stock": 9, "status": 1}
            ]}]}
        if site.get("protocol") != "dujiao_next":
            raise AssertionError(f"unexpected protocol: {site.get('protocol')}")
        if method == "POST" and path == "/api/v1/upstream/ping":
            return {"ok": True, "site_name": "模拟都叫兽", "protocol_version": "1.0",
                    "balance": "100", "currency": "CNY", "unknown": {"ignored": True}}
        if method == "GET" and path == "/api/v1/upstream/categories":
            return {"ok": True, "categories": [{"id": 1, "name": {"zh-CN": "分类"}}],
                    "future_field": "ignored"}
        if method == "GET" and path == "/api/v1/upstream/products":
            return {"ok": True, "items": [{"id": 101, "title": {"zh-CN": "模拟商品"},
                    "price_amount": "1.20", "skus": [{"id": 201, "sku_code": "A",
                    "stock_quantity": 9}]}], "total": 1, "page": 1, "page_size": 50}
        raise AssertionError(f"unexpected upstream request: {method} {path} {query}")

    application = create_app({
        "TESTING": True, "SECRET_KEY": SECRET, "DATABASE": str(tmp_path / "external.db"),
        "PUBLIC_BASE_URL": "http://127.0.0.1:8080", "ADMIN_EMAIL": ADMIN_EMAIL,
        "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True,
        "EXTERNAL_SITES_NETWORK_ENABLED": False,
        "EXTERNAL_SITES_TEST_TRANSPORT": transport,
    })
    application.extensions["external_test_calls"] = calls
    return application


@pytest.fixture
def client(app):
    return app.test_client()


def csrf(client):
    return client.get("/api/bootstrap").get_json()["csrf_token"]


def login_admin(client):
    token = csrf(client)
    response = client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
                           headers={"X-CSRF-Token": token})
    assert response.status_code == 200, response.get_json()
    return csrf(client)


def request_json(client, method, path, payload=None, token=None):
    headers = {} if token is None else {"X-CSRF-Token": token}
    return client.open(path, method=method, json=payload, headers=headers)


def create_site(client, token, **overrides):
    payload = {"name": "Dujiao测试站", "protocol": "dujiao_next",
               "base_url": "https://dujiao.example.test", "api_key": "key-A",
               "api_secret": "secret-A", "enabled": True}
    payload.update(overrides)
    response = request_json(client, "POST", "/api/admin/external-sites", payload, token)
    assert response.status_code in (200, 201), response.get_json()
    return response.get_json()["site"]


def create_acg_site(client, token, **overrides):
    payload = {"name": "ACG测试站", "protocol": "acg_faka",
               "base_url": "https://acg.example.test", "api_key": "acg-key",
               "api_secret": "acg-secret", "enabled": True}
    payload.update(overrides)
    response = request_json(client, "POST", "/api/admin/external-sites", payload, token)
    assert response.status_code in (200, 201), response.get_json()
    return response.get_json()["site"]


def test_external_sites_require_admin_csrf_and_redact_credentials(client):
    assert client.get("/api/admin/external-sites").status_code == 401
    token = csrf(client)
    assert request_json(client, "POST", "/api/admin/external-sites", {
        "name": "without-csrf", "base_url": "https://public.example.test",
    }).status_code == 403
    assert client.post("/api/auth/register", json={"email": "buyer@example.test", "password": "BuyerPass9Strong"},
                       headers={"X-CSRF-Token": token}).status_code in (200, 201)
    assert client.get("/api/admin/external-sites").status_code == 403

    client.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": csrf(client)})
    token = login_admin(client)
    site = create_site(client, token)
    listing = client.get("/api/admin/external-sites")
    assert listing.status_code == 200
    item = listing.get_json()["items"][0]
    assert item["connection"]["id"] == site["connection"]["id"]
    assert item["has_api_key"] and item["has_api_secret"]
    text = listing.get_data(as_text=True)
    assert "secret-A" not in text and "key-A" not in text
    assert {"dujiao_next", "acg_faka"} <= set(listing.get_json()["capabilities"])


def test_external_site_crud_validation_clear_credentials_and_private_origins(client):
    token = login_admin(client)
    for origin in ("http://public.example.test", "https://localhost", "https://127.0.0.1",
                   "https://10.0.0.8", "https://public.example.test/path", "https://public.example.test/?x=1"):
        response = request_json(client, "POST", "/api/admin/external-sites", {
            "name": "bad", "base_url": origin, "api_key": "k", "api_secret": "s",
        }, token)
        assert response.status_code in (400, 422), (origin, response.get_json())

    site = create_site(client, token, base_url="https://public-a.example.test")
    site_id = site["connection"]["id"]
    blank_update = request_json(client, "PUT", f"/api/admin/external-sites/{site_id}", {
        "name": "renamed", "base_url": "https://public-a.example.test", "api_key": " ",
        "api_secret": "", "enabled": True,
    }, token)
    assert blank_update.status_code == 200, blank_update.get_json()
    clear = request_json(client, "PUT", f"/api/admin/external-sites/{site_id}", {
        "base_url": "https://public-a.example.test", "clear_credentials": True, "enabled": True,
    }, token)
    assert clear.status_code in (200, 400, 409)
    if clear.status_code == 200:
        assert clear.get_json()["site"]["connection"]["enabled"] is False
        assert request_json(client, "POST", f"/api/admin/external-sites/{site_id}/test", token=token).status_code == 409
    else:
        # Clearing credentials may not be combined with enabling; it must never leave an enabled site.
            state = next(x["connection"] for x in client.get("/api/admin/external-sites").get_json()["items"]
                         if x["connection"]["id"] == site_id)
            assert not state["enabled"]

    no_key = request_json(client, "POST", "/api/admin/external-sites", {
        "name": "no credentials", "base_url": "https://public-no-key.example.test", "enabled": True,
    }, token)
    assert no_key.status_code in (400, 422)


def test_dujiao_test_uses_injected_transport_and_returns_safe_profile(client, app):
    token = login_admin(client)
    site = create_site(client, token)
    site_id = site["connection"]["id"]
    response = request_json(client, "POST", f"/api/admin/external-sites/{site_id}/test", token=token)
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["profile"] == {"site_name": "模拟都叫兽", "protocol_version": "1.0",
                                "balance": "100", "currency": "CNY"}
    assert "unknown" not in json.dumps(body, ensure_ascii=False)
    assert app.extensions["external_test_calls"][-1][1:3] == ("POST", "/api/v1/upstream/ping")
    assert "secret-A" not in json.dumps(body, ensure_ascii=False)


def test_disabled_test_sync_and_default_network_never_touch_upstream(client, app, monkeypatch, tmp_path):
    token = login_admin(client)
    disabled = create_site(client, token, name="disabled", base_url="https://disabled.example.test", enabled=False)
    sid = disabled["connection"]["id"]
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/test", token=token).status_code == 409
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token).status_code == 409

    # A separate app has no injected callback and must fail closed with 503.
    def unexpected(*args, **kwargs):
        raise AssertionError("real network must not be attempted")
    monkeypatch.setattr("urllib3.HTTPSConnectionPool.request", unexpected)
    isolated = create_app({"TESTING": True, "SECRET_KEY": "N" * 48,
                           "DATABASE": str(tmp_path / "no-network.db"), "PUBLIC_BASE_URL": "http://127.0.0.1:8080",
                           "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD,
                           "EXTERNAL_SITES_NETWORK_ENABLED": False})
    isolated_client = isolated.test_client()
    isolated_token = login_admin(isolated_client)
    created = create_site(isolated_client, isolated_token, base_url="https://no-network.example.test")
    assert request_json(isolated_client, "POST", f"/api/admin/external-sites/{created['connection']['id']}/test",
                        token=isolated_token).status_code == 503


def test_sync_caches_nested_dujiao_catalog_and_mapping_sku(client, app):
    token = login_admin(client)
    site = create_site(client, token)
    sid = site["connection"]["id"]
    sync = request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token)
    assert sync.status_code == 200, sync.get_json()
    assert sync.get_json()["counts"] == {"categories": 1, "products": 1}
    catalog = client.get(f"/api/admin/external-sites/{sid}/catalog")
    assert catalog.status_code == 200
    data = catalog.get_json()
    assert len(data["categories"]) == 1 and len(data["products"]) == 1
    assert data["products"][0]["skus"][0]["id"] == "201"

    # Use a real local product, then require the nested upstream SKU to exist.
    with app.app_context():
        product_id = app.db().execute("SELECT id FROM products ORDER BY id LIMIT 1").fetchone()[0]
    mapping = request_json(client, "POST", f"/api/admin/external-sites/{sid}/mappings", {
        "product_id": product_id, "upstream_product_id": "101", "upstream_sku_id": "201",
    }, token)
    assert mapping.status_code == 200, mapping.get_json()
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/mappings", {
        "product_id": product_id, "upstream_product_id": "101", "upstream_sku_id": "missing",
    }, token).status_code == 400


def test_import_is_inactive_manual_zero_stock_and_guest_hidden(client, app):
    token = login_admin(client)
    site = create_site(client, token)
    sid = site["connection"]["id"]
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token).status_code == 200
    imported = request_json(client, "POST", f"/api/admin/external-sites/{sid}/import", {
        "upstream_product_id": "101", "upstream_sku_id": "201", "price_cents": 120,
    }, token)
    assert imported.status_code == 200, imported.get_json()
    pid = imported.get_json()["product_id"]
    with app.app_context():
        row = app.db().execute("SELECT delivery_type,stock,active,price_cents FROM products WHERE id=?", (pid,)).fetchone()
    assert tuple(row) == ("manual", 0, 0, 120)
    assert all(p["id"] != pid for p in client.get("/api/products").get_json()["items"])
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/import", {
        "upstream_product_id": "101", "upstream_sku_id": "201", "price_cents": 120,
    }, token).status_code == 409


def test_failed_sync_keeps_previous_cache_atomically(client, app):
    token = login_admin(client)
    site = create_site(client, token)
    sid = site["connection"]["id"]
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token).status_code == 200
    before = client.get(f"/api/admin/external-sites/{sid}/catalog").get_json()

    original = app.config["EXTERNAL_SITES_TEST_TRANSPORT"]
    def broken(site_config, method, path, query, body, headers):
        if method == "GET" and path == "/api/v1/upstream/products":
            return {"ok": True, "items": [{"title": {"zh-CN": "不应提交"}}],
                    "total": 1, "page": 1, "page_size": 50}
        return original(site_config, method, path, query, body, headers)
    app.config["EXTERNAL_SITES_TEST_TRANSPORT"] = broken
    failed = request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token)
    assert failed.status_code in (400, 502), failed.get_json()
    after = client.get(f"/api/admin/external-sites/{sid}/catalog").get_json()
    assert after["products"] == before["products"] and after["categories"] == before["categories"]


def test_acg_protocol_crud_test_sync_and_import_uses_form_signature(client, app):
    token = login_admin(client)
    site = create_acg_site(client, token)
    sid = site["connection"]["id"]
    listed = client.get("/api/admin/external-sites").get_json()
    item = next(x for x in listed["items"] if x["connection"]["id"] == sid)
    assert item["connection"]["protocol"] == "acg_faka"
    assert item["has_api_key"] and item["has_api_secret"]

    tested = request_json(client, "POST", f"/api/admin/external-sites/{sid}/test", token=token)
    assert tested.status_code == 200, tested.get_json()
    assert tested.get_json()["profile"]["protocol_version"] == "ACG shared/items"
    synced = request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token)
    assert synced.status_code == 200, synced.get_json()
    catalog = client.get(f"/api/admin/external-sites/{sid}/catalog").get_json()
    assert catalog["products"] == [{
        "id": "UP-CODE", "code": "UP-CODE", "remote_id": "7", "name": "ACG模拟",
        "category_id": "3", "price_amount": "1.80", "currency": "",
        "stock_quantity": 9, "is_active": True, "fulfillment_type": "", "skus": [],
        "variants_supported": False, "stock_is_snapshot": True,
    }]

    with app.app_context():
        local_id = app.db().execute("SELECT id FROM products ORDER BY id LIMIT 1").fetchone()[0]
    imported = request_json(client, "POST", f"/api/admin/external-sites/{sid}/import", {
        "upstream_product_id": "UP-CODE", "price_cents": 180,
    }, token)
    assert imported.status_code == 200, imported.get_json()
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/mappings", {
        "product_id": local_id, "upstream_product_id": "UP-CODE", "upstream_sku_id": "missing",
    }, token).status_code == 400


def test_credentials_update_test_and_concurrent_disable_cannot_restore_ok(client, app):
    token = login_admin(client)
    site = create_site(client, token)
    sid = site["connection"]["id"]
    updated = request_json(client, "PUT", f"/api/admin/external-sites/{sid}", {
        "api_key": "new-key", "api_secret": "new-secret", "enabled": True,
    }, token)
    assert updated.status_code == 200, updated.get_json()

    original = app.config["EXTERNAL_SITES_TEST_TRANSPORT"]
    def disable_during_request(site_config, method, path, query, body, headers):
        with app.app_context():
            app.db().execute("UPDATE external_sites SET enabled=0,status='disabled' WHERE id=?", (sid,))
            app.db().commit()
        return original(site_config, method, path, query, body, headers)
    app.config["EXTERNAL_SITES_TEST_TRANSPORT"] = disable_during_request
    response = request_json(client, "POST", f"/api/admin/external-sites/{sid}/test", token=token)
    assert response.status_code in (200, 409)
    state = next(x for x in client.get("/api/admin/external-sites").get_json()["items"]
                 if x["connection"]["id"] == sid)["connection"]
    assert state["status"] != "ok" or not state["enabled"]


def test_protocol_and_origin_validation_duplicate_origin_and_cached_mapping_guard(client, app):
    token = login_admin(client)
    assert request_json(client, "POST", "/api/admin/external-sites", {
        "name": "bad protocol", "protocol": {"name": "dujiao_next"},
        "base_url": "https://protocol-object.example.test", "api_key": "k", "api_secret": "s",
    }, token).status_code == 400
    assert request_json(client, "POST", "/api/admin/external-sites", {
        "name": "bad url", "base_url": "https://bad host", "api_key": "k", "api_secret": "s",
    }, token).status_code == 400
    draft = request_json(client, "POST", "/api/admin/external-sites", {
        "name": "credential draft", "base_url": "https://draft.example.test",
    }, token)
    assert draft.status_code in (200, 201)
    duplicate = request_json(client, "POST", "/api/admin/external-sites", {
        "name": "duplicate", "base_url": "https://draft.example.test",
    }, token)
    assert duplicate.status_code == 409

    site = create_site(client, token, base_url="https://mapped.example.test")
    sid = site["connection"]["id"]
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token).status_code == 200
    with app.app_context():
        local_id = app.db().execute("SELECT id FROM products ORDER BY id LIMIT 1").fetchone()[0]
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/mappings", {
        "product_id": local_id, "upstream_product_id": "101", "upstream_sku_id": "201",
    }, token).status_code == 200
    changed = request_json(client, "PUT", f"/api/admin/external-sites/{sid}", {
        "protocol": "acg_faka", "base_url": "https://mapped.example.test",
        "api_key": "acg-key", "api_secret": "acg-secret", "enabled": True,
    }, token)
    assert changed.status_code == 409


def test_mapping_does_not_change_local_product_delivery_configuration(client, app):
    token = login_admin(client)
    site = create_site(client, token)
    sid = site["connection"]["id"]
    assert request_json(client, "POST", f"/api/admin/external-sites/{sid}/sync", token=token).status_code == 200
    with app.app_context():
        row = app.db().execute("SELECT id,delivery_type,active FROM products ORDER BY id LIMIT 1").fetchone()
        product_id, delivery_type, active = row
    mapped = request_json(client, "POST", f"/api/admin/external-sites/{sid}/mappings", {
        "product_id": product_id, "upstream_product_id": "101", "upstream_sku_id": "201",
    }, token)
    assert mapped.status_code == 200
    with app.app_context():
        after = app.db().execute("SELECT delivery_type,active FROM products WHERE id=?", (product_id,)).fetchone()
    assert tuple(after) == (delivery_type, active)


def test_mapping_isolation_and_wallet_regression(client, app):
    token = login_admin(client)
    a = create_site(client, token, base_url="https://site-a.example.test")
    b = create_site(client, token, base_url="https://site-b.example.test")
    products = client.get("/api/admin/products").get_json()["items"]
    pa = products[0]["id"] if products else None
    assert pa is not None
    assert request_json(client, "POST", f"/api/admin/external-sites/{a['connection']['id']}/mappings", {
        "product_id": pa, "upstream_product_id": "101", "upstream_sku_id": "201",
    }, token).status_code == 400
    assert client.get(f"/api/admin/external-sites/{b['connection']['id']}/catalog").status_code == 200
    client.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": csrf(client)})
    assert client.get("/api/wallet").status_code == 401
