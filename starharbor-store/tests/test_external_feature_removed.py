"""上下游对接（上游站点 / 对接商户）已重新提供：取代旧的 external-sites 实现。"""
from shop import create_app

SECRET = "R" * 48
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"


def app(tmp_path):
    return create_app({"TESTING": True, "SECRET_KEY": SECRET, "DATABASE": str(tmp_path / "supply.db"), "PUBLIC_BASE_URL": "http://127.0.0.1:8080",
                       "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True})


def test_supply_chain_routes_are_registered_and_protected(tmp_path):
    application = app(tmp_path)
    client = application.test_client()
    # the legacy external-sites endpoints stay gone; their replacement lives under /api/admin/upstream
    assert client.get("/api/admin/external-sites").status_code == 404
    for path in ("/api/admin/upstream/sites", "/api/admin/upstream/jobs", "/api/admin/resellers"):
        assert client.get(path).status_code == 401
    assert client.get("/api/wallet").status_code == 401
    assert client.get("/api/v1/products").status_code in {401, 429}
    # compat surfaces answer in their own protocol formats instead of the shop's HTML
    assert client.post("/shared/authentication/connect", data={}).json["code"] == 0
    assert client.post("/plugin/open-api/connect", data={}).json["code"] == 0
    assert client.post("/api/v1/upstream/ping").json["error_code"] == "missing_auth_headers"
    with application.app_context():
        routes = {rule.rule for rule in application.url_map.iter_rules()}
    assert {"/api/admin/upstream/sites", "/api/admin/resellers", "/shared/commodity/trade", "/plugin/open-api/trade", "/api/v1/upstream/orders", "/api/v1/orders/<no>/cards", "/api/v1/balance"} <= routes
