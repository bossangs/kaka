"""Regression coverage for the public build without external-site integration."""
from shop import create_app

SECRET = "R" * 48
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"


def app(tmp_path):
    return create_app({
        "TESTING": True,
        "SECRET_KEY": SECRET,
        "DATABASE": str(tmp_path / "removed-feature.db"),
        "PUBLIC_BASE_URL": "http://127.0.0.1:8080",
        "ADMIN_EMAIL": ADMIN_EMAIL,
        "ADMIN_PASSWORD": ADMIN_PASSWORD,
        "DEMO_SEED": True,
    })


def test_external_site_feature_is_absent_but_core_api_and_wallet_routes_remain(tmp_path):
    application = app(tmp_path)
    client = application.test_client()

    assert client.get("/api/admin/external-sites").status_code == 404
    assert client.get("/api/admin/external-sites/1/catalog").status_code == 404
    assert client.get("/api/wallet").status_code == 401
    assert client.get("/api/v1/products").status_code in {401, 429}

    admin_html = client.get("/admin").get_data(as_text=True)
    assert "externalSites" not in admin_html
    assert "/static/external-sites.js" not in admin_html

    with application.app_context():
        routes = {rule.rule for rule in application.url_map.iter_rules()}
    assert not any("external-sites" in route for route in routes)
    assert "/api/wallet" in routes
    assert "/api/v1/products" in routes
