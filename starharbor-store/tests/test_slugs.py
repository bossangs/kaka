"""Editable product/category URL slugs: validation, uniqueness, SEO output and 301 history."""
import json
import sqlite3

from shop import create_app

SECRET = "L" * 48
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"


def make(tmp_path, seed=True):
    return create_app({"TESTING": True, "SECRET_KEY": SECRET, "DATABASE": str(tmp_path / "slug.db"),
                       "PUBLIC_BASE_URL": "https://shop.example.com", "ADMIN_EMAIL": ADMIN_EMAIL,
                       "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": seed})


def admin(client):
    token = client.get("/api/bootstrap").json["csrf_token"]
    assert client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": token}).status_code == 200
    return {"X-CSRF-Token": client.get("/api/bootstrap").json["csrf_token"]}


def test_product_slug_auto_custom_unique_and_redirects(tmp_path):
    client = make(tmp_path).test_client(); h = admin(client)
    r = client.post("/api/admin/products", json={"name": "Steam Gift Card 50", "price_cents": 100, "delivery_type": "manual", "stock": 3}, headers=h)
    assert r.status_code == 200 and r.json["product"]["slug"] == "steam-gift-card-50"
    pid = r.json["product"]["id"]
    zh = client.post("/api/admin/products", json={"name": "中文商品", "price_cents": 1, "delivery_type": "manual", "stock": 1}, headers=h).json["product"]
    assert zh["slug"] == f"product-{zh['id']}"
    for bad in ("Bad Slug", "UPPER", "-lead", "trail-", "a--b", "123", "a/b", "x" * 81):
        assert client.put(f"/api/admin/products/{pid}", json={"slug": bad}, headers=h).status_code == 400, bad
    taken = client.put(f"/api/admin/products/{pid}", json={"slug": zh["slug"]}, headers=h)
    assert taken.status_code == 409 and "已被" in taken.json["error"]
    assert client.put(f"/api/admin/products/{pid}", json={"slug": "steam-50"}, headers=h).status_code == 200
    # partial update without slug keeps it
    assert client.put(f"/api/admin/products/{pid}", json={"active": True}, headers=h).json["product"]["slug"] == "steam-50"
    page = client.get("/products/steam-50")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'rel="canonical" href="https://shop.example.com/products/steam-50"' in html
    ld = json.loads(html.split('application/ld+json">')[1].split("</script>")[0])
    assert ld["url"] == ld["offers"]["url"] == "https://shop.example.com/products/steam-50"
    for old in (f"/products/{pid}", "/products/steam-gift-card-50"):
        r = client.get(old)
        assert r.status_code == 301 and r.headers["Location"].endswith("/products/steam-50")
    xml = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/products/steam-50" in xml and "/products/steam-gift-card-50" not in xml
    # an old slug can be reused by another product; the live slug wins over history
    assert client.put(f"/api/admin/products/{zh['id']}", json={"slug": "steam-gift-card-50"}, headers=h).status_code == 200
    assert client.get("/products/steam-gift-card-50").status_code == 200
    # blank slug regenerates from the name
    assert client.put(f"/api/admin/products/{pid}", json={"slug": ""}, headers=h).json["product"]["slug"] == "steam-gift-card-50-2"
    assert client.get("/products/steam-50").headers["Location"].endswith("/products/steam-gift-card-50-2")
    assert client.get("/products/does-not-exist").status_code == 404


def test_category_slug_optional_and_redirect(tmp_path):
    client = make(tmp_path).test_client(); h = admin(client)
    c = client.post("/api/admin/categories", json={"name": "Game Keys"}, headers=h)
    assert c.status_code == 200 and c.json["category"]["slug"] == "game-keys"
    cid = c.json["category"]["id"]
    client.post("/api/admin/products", json={"name": "Key A", "price_cents": 1, "delivery_type": "manual", "stock": 1, "category_id": cid}, headers=h)
    assert client.put(f"/api/admin/categories/{cid}", json={"name": "Game Keys", "slug": "keys"}, headers=h).status_code == 200
    assert client.put(f"/api/admin/categories/{cid}", json={"name": "Renamed"}, headers=h).json["category"]["slug"] == "keys"
    html = client.get("/categories/keys").get_data(as_text=True)
    assert 'href="https://shop.example.com/categories/keys"' in html and "/products/key-a" in html
    for old in (f"/categories/{cid}", "/categories/game-keys"):
        r = client.get(old)
        assert r.status_code == 301 and r.headers["Location"].endswith("/categories/keys")
    assert client.post("/api/admin/categories", json={"name": "Dup", "slug": "keys"}, headers=h).status_code == 409


def test_migration_backfills_slugs_for_existing_databases(tmp_path):
    db = tmp_path / "slug.db"
    make(tmp_path, seed=False)  # creates the schema
    conn = sqlite3.connect(db)
    conn.execute("DROP INDEX uq_products_slug")
    conn.execute("ALTER TABLE products DROP COLUMN slug")
    conn.execute("INSERT INTO products(name,description,price_cents,delivery_type,stock,created_at) VALUES('Legacy Item','',100,'manual',1,'2025-01-01T00:00:00+00:00')")
    conn.execute("INSERT INTO products(name,description,price_cents,delivery_type,stock,created_at) VALUES('Legacy Item','',100,'manual',1,'2025-01-01T00:00:00+00:00')")
    conn.execute("INSERT INTO products(name,description,price_cents,delivery_type,stock,created_at) VALUES('旧商品','',100,'manual',1,'2025-01-01T00:00:00+00:00')")
    conn.commit(); conn.close()
    client = make(tmp_path, seed=False).test_client()
    slugs = [p["slug"] for p in sorted(client.get("/api/products").json["items"], key=lambda p: p["id"])]
    assert slugs[:2] == ["legacy-item", "legacy-item-2"] and slugs[2].startswith("product-")
    assert client.get("/products/1").status_code == 301
