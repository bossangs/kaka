"""上下游对接：两个星屿实例互为上下游（网络全部 mock 到对方的 Flask test client）。"""
import hashlib
import json
from urllib.parse import urlsplit

import pytest

from shop import create_app, netguard, upstream
from shop.supply import php_sign, dujiao_sign

SECRET_A, SECRET_B = "A" * 48, "B" * 48
ADMIN_EMAIL, ADMIN_PASSWORD = "admin@example.test", "StrongAdminPass9"


def make(tmp_path, name, secret):
    return create_app({"TESTING": True, "SECRET_KEY": secret, "DATABASE": str(tmp_path / f"{name}.db"),
                       "PUBLIC_BASE_URL": f"https://{name}.example.com", "ADMIN_EMAIL": ADMIN_EMAIL,
                       "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True})


def csrf(c):
    return c.get("/api/bootstrap").json["csrf_token"]


def login_admin(c):
    assert c.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": csrf(c)}).status_code == 200
    return {"X-CSRF-Token": csrf(c)}


class FakeResponse:
    def __init__(self, r):
        self.status_code, self._r = r.status_code, r

    def json(self):
        return json.loads(self._r.get_data(as_text=True))


@pytest.fixture
def pair(tmp_path, monkeypatch):
    supplier = make(tmp_path, "supplier", SECRET_B)
    shop = make(tmp_path, "shop", SECRET_A)
    sc, ac = supplier.test_client(), shop.test_client()
    calls = []

    def fake_http(method, url, **kwargs):
        netguard.check_url(url)
        parts = urlsplit(url)
        assert parts.hostname == "supplier.example.com"
        calls.append((method, parts.path))
        path = parts.path + ("?" + parts.query if parts.query else "")
        return FakeResponse(sc.open(path, method=method, data=kwargs.get("data"), headers=kwargs.get("headers") or {}))

    monkeypatch.setattr(upstream, "_http", fake_http)
    return supplier, shop, sc, ac, calls


def create_reseller(sc, h, protocol, discount_bp=8000, topup=10000, **extra):
    r = sc.post("/api/admin/resellers", json={"name": f"下游-{protocol}", "protocol": protocol, "discount_bp": discount_bp, "all_products": True, **extra}, headers=h)
    assert r.status_code == 200, r.json
    kid, creds = r.json["reseller"]["id"], r.json["credentials"]
    if topup:
        assert sc.post(f"/api/admin/resellers/{kid}/balance", json={"amount_cents": topup, "confirmed": True}, headers=h).status_code == 200
    return kid, creds


def site_creds(protocol, creds):
    if protocol in ("acgfaka", "mcy"): return creds["app_id"], creds["app_key"]
    return creds["api_key"], creds["api_secret"]


def buyer_pays_with_wallet(ac, ah, product_id, quantity=1):
    """Register a buyer on the shop, fund them with a wallet card and pay an order with the balance."""
    card = ac.post("/api/admin/wallet/cards", json={"amount_cents": 100000, "count": 1}, headers=ah).json["codes"][0]
    ac.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": csrf(ac)})
    t = csrf(ac)
    assert ac.post("/api/auth/register", json={"email": "buyer@example.test", "password": "BuyerPassword9"}, headers={"X-CSRF-Token": t}).status_code == 200
    t = csrf(ac)
    assert ac.post("/api/wallet/redeem", json={"code": card}, headers={"X-CSRF-Token": t}).status_code == 200
    order = ac.post("/api/orders", json={"items": [{"product_id": product_id, "quantity": quantity}]}, headers={"X-CSRF-Token": t})
    assert order.status_code == 200, order.json
    no = order.json["order"]["order_no"]
    paid = ac.post(f"/api/orders/{no}/wallet-pay", json={}, headers={"X-CSRF-Token": t})
    assert paid.status_code == 200, paid.json
    return no


def supplier_product(sc, slug="creator-license"):
    return next(p for p in sc.get("/api/products").json["items"] if p["slug"] == slug)


@pytest.mark.parametrize("protocol", ["starharbor", "acgfaka", "mcy", "dujiao"])
def test_end_to_end_procurement_over_each_protocol(pair, protocol):
    supplier, shop, sc, ac, calls = pair
    bh = login_admin(sc)
    kid, creds = create_reseller(sc, bh, protocol)
    product = supplier_product(sc)  # 29.00 retail, 12 auto cards
    ah = login_admin(ac)
    cid, secret = site_creds(protocol, creds)
    site = ac.post("/api/admin/upstream/sites", json={"name": "主货源", "protocol": protocol, "base_url": "https://supplier.example.com",
                                                      "cred_id": cid, "cred_secret": secret, "markup_type": "percent", "markup_value": 1000}, headers=ah)
    assert site.status_code == 200, site.json
    sid = site.json["site"]["id"]
    assert ac.post(f"/api/admin/upstream/sites/{sid}/test", json={}, headers=ah).status_code == 200
    remote = ac.get(f"/api/admin/upstream/sites/{sid}/remote-products").json["items"]
    item = next(x for x in remote if x["name"].startswith("创作工具授权"))
    assert item["cost_cents"] == 2320 and item["stock"] == 12 and item["suggested_price_cents"] == 2552
    imported = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": [item["id"]]}, headers=ah)
    assert imported.status_code == 200 and imported.json["imported"] == 1
    local_id = imported.json["product_ids"][0]
    local = next(p for p in ac.get("/api/products").json["items"] if p["id"] == local_id)
    assert local["price_cents"] == 2552 and local["stock"] == 12 and local["delivery_type"] == "manual"
    assert ac.post(f"/api/admin/upstream/sites/{sid}/sync", json={}, headers=ah).status_code == 200

    no = buyer_pays_with_wallet(ac, ah, local_id)
    order = ac.get(f"/api/orders/{no}").json["order"]
    assert order["status"] == "fulfilled", order
    assert order["deliveries"][0]["content"].startswith("TEST-STARHARBOR-")
    # supplier charged the reseller's prepaid balance at the supply price
    bal = sc.get(f"/api/admin/resellers/{kid}").json["reseller"]["balance_cents"]
    assert bal == 10000 - 2320
    buys = [c for c in calls if c[0] == "POST" and c[1].endswith(("/orders", "/trade"))]
    assert len(buys) == 1
    # supplier-side order belongs to the reseller key and is fulfilled
    login_admin(sc)
    sorders = sc.get("/api/admin/orders").json["items"]
    assert any(o["source"]["type"] == "api" and o["status"] == "fulfilled" for o in sorders)


def test_upstream_failure_goes_to_manual_queue_and_retry_is_idempotent(pair):
    supplier, shop, sc, ac, calls = pair
    bh = login_admin(sc)
    kid, creds = create_reseller(sc, bh, "starharbor", topup=0)  # no prepaid balance -> supplier refuses
    ah = login_admin(ac)
    sid = ac.post("/api/admin/upstream/sites", json={"name": "S", "protocol": "starharbor", "base_url": "https://supplier.example.com", "cred_id": creds["api_key"], "cred_secret": creds["api_secret"], "markup_type": "fixed", "markup_value": 100}, headers=ah).json["site"]["id"]
    rid = next(x["id"] for x in ac.get(f"/api/admin/upstream/sites/{sid}/remote-products").json["items"] if x["name"] == "创作工具授权")
    local_id = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": [rid]}, headers=ah).json["product_ids"][0]
    no = buyer_pays_with_wallet(ac, ah, local_id)
    ah = login_admin(ac)
    assert ac.get(f"/api/admin/orders?status=paid").json["items"][0]["order_no"] == no
    summary = ac.get("/api/admin/upstream/summary").json
    assert summary["failed_jobs"] == 1
    job = ac.get("/api/admin/upstream/jobs?status=failed").json["items"][0]
    assert "余额不足" in job["last_error"] and job["attempts"] == 1
    # never retried automatically
    with shop.app_context():
        shop.extensions["upstream_tick"]()
    assert ac.get("/api/admin/upstream/jobs").json["items"][0]["attempts"] == 1
    assert ac.post(f"/api/admin/upstream/jobs/{job['id']}/retry", json={}, headers=ah).status_code == 400  # needs confirmation
    sc.post(f"/api/admin/resellers/{kid}/balance", json={"amount_cents": 5000, "confirmed": True}, headers=login_admin(sc))
    r = ac.post(f"/api/admin/upstream/jobs/{job['id']}/retry", json={"confirmed": True}, headers=ah)
    assert r.status_code == 200 and r.json["job"]["status"] == "done"
    assert ac.get(f"/api/admin/orders?status=fulfilled").json["items"][0]["order_no"] == no
    # a second buy with the same request number returns the same supplier order (no duplicate purchase)
    with shop.app_context():
        site = shop.db().execute("SELECT * FROM upstream_sites").fetchone()
        req = shop.db().execute("SELECT request_no FROM upstream_jobs").fetchone()[0]
        adapter = upstream.StarharborAdapter(site["base_url"], creds["api_key"], creds["api_secret"])
        first = adapter.buy(rid, 1, req); second = adapter.buy(rid, 1, req)
    assert first["remote_order_no"] == second["remote_order_no"]
    assert sc.get(f"/api/admin/resellers/{kid}", headers=login_admin(sc)).json["reseller"]["balance_cents"] == 5000 - 2320
    assert ac.post(f"/api/admin/upstream/jobs/{job['id']}/retry", json={"confirmed": True}, headers=ah).status_code == 409


def test_reseller_pricing_visibility_ip_whitelist_and_native_api(pair):
    supplier, shop, sc, ac, calls = pair
    bh = login_admin(sc)
    kid, creds = create_reseller(sc, bh, "starharbor", discount_bp=9000)
    products = sc.get(f"/api/admin/resellers/{kid}").json["products"]
    hidden = products[0]["id"]; special = products[1]["id"]
    r = sc.put(f"/api/admin/resellers/{kid}", json={"prices": [{"product_id": hidden, "visible": False}, {"product_id": special, "price_cents": 1}]}, headers=bh)
    assert r.status_code == 200
    adapter = upstream.StarharborAdapter("https://supplier.example.com", creds["api_key"], creds["api_secret"])
    listed = {p["id"]: p for p in adapter.list_products()}
    assert str(hidden) not in listed and listed[str(special)]["cost_cents"] == 1
    sc.put(f"/api/admin/resellers/{kid}", json={"ip_whitelist": "10.0.0.0/8"}, headers=bh)
    with pytest.raises(upstream.UpstreamError) as exc:
        adapter.list_products()
    assert exc.value.kind == "rejected"
    assert sc.put(f"/api/admin/resellers/{kid}", json={"ip_whitelist": "not-an-ip"}, headers=bh).status_code == 400


def test_signature_vectors_and_rejections(pair):
    supplier, shop, sc, ac, calls = pair
    # PHP: md5(urldecode(http_build_query(ksorted non-empty)) . "&key=" . key)
    assert php_sign({"b": "x y", "a": 1, "c": "", "sign": "zz"}, "K") == hashlib.md5(b"a=1&b=x y&key=K").hexdigest()
    assert php_sign({"a": 1, "arr": ["x"]}, "K", drop_arrays=True) == hashlib.md5(b"a=1&key=K").hexdigest()
    assert dujiao_sign("s", "GET", "/api/v1/upstream/products", "100", b"") == __import__("hmac").new(b"s", ("GET\n/api/v1/upstream/products\n100\n" + hashlib.md5(b"").hexdigest()).encode(), "sha256").hexdigest()
    bh = login_admin(sc)
    kid, creds = create_reseller(sc, bh, "acgfaka")
    bad = sc.post("/shared/authentication/connect", data={"app_id": creds["app_id"], "sign": "0" * 32}).json
    assert bad["code"] == 0 and bad["msg"] == "密钥错误"
    form = {"app_id": creds["app_id"]}; form["sign"] = php_sign(form, creds["app_key"])
    ok = sc.post("/shared/authentication/connect", data=form).json
    assert ok["code"] == 200 and ok["data"]["balance"] == "100.00"
    # wrong protocol cannot use another compat surface
    headers = {"Api-Id": creds["app_id"], "Api-Signature": php_sign({}, creds["app_key"], drop_arrays=True)}
    assert sc.post("/plugin/open-api/connect", data={}, headers=headers).json["code"] == 0
    assert sc.get("/api/v1/upstream/categories", headers={"Dujiao-Next-Api-Key": "x", "Dujiao-Next-Timestamp": "1", "Dujiao-Next-Signature": "y"}).status_code == 401


def test_outbound_requests_are_ssrf_guarded(pair, monkeypatch):
    supplier, shop, sc, ac, calls = pair
    ah = login_admin(ac)
    for url in ("http://127.0.0.1:8080", "http://10.1.2.3", "http://172.16.0.1", "http://192.168.1.1", "http://169.254.169.254", "http://[::1]", "ftp://supplier.example.com", "https://user:pw@supplier.example.com", "http://localhost", "http://0.0.0.0"):
        r = ac.post("/api/admin/upstream/sites", json={"name": "x", "protocol": "starharbor", "base_url": url, "cred_id": "a", "cred_secret": "b"}, headers=ah)
        assert r.status_code == 400, url
    monkeypatch.setattr(netguard.socket, "getaddrinfo", lambda host, port, **kw: [(2, 1, 6, "", ("10.0.0.5", port))])
    with pytest.raises(netguard.BlockedDestination):
        netguard.public_addresses("rebind.example.com", 443)
    monkeypatch.setattr(netguard.socket, "getaddrinfo", lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))])
    assert netguard.public_addresses("example.com", 443) == ["93.184.216.34"]


def test_supply_admin_endpoints_require_admin(pair):
    supplier, shop, sc, ac, calls = pair
    for path in ("/api/admin/resellers", "/api/admin/upstream/sites", "/api/admin/upstream/jobs", "/api/admin/upstream/summary"):
        assert ac.get(path).status_code == 401
