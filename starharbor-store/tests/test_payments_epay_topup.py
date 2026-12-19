"""易支付渠道 + 钱包通过支付渠道充值。"""
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest

from shop import create_app, epay, payments

ADMIN_EMAIL, ADMIN_PASSWORD = "admin@example.test", "StrongAdminPass9"
KEY = "epay-secret-key"


@pytest.fixture
def client(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "E" * 48, "DATABASE": str(tmp_path / "e.db"), "PUBLIC_BASE_URL": "https://shop.example.com",
                      "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True})
    c = app.test_client()
    t = c.get("/api/bootstrap").json["csrf_token"]
    c.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": t})
    t = c.get("/api/bootstrap").json["csrf_token"]
    r = c.put("/api/admin/payment-settings/epay", json={"enabled": True, "values": {"EPAY_GATEWAY": "https://pay.example.com/submit.php", "EPAY_PID": "1001", "EPAY_KEY": KEY, "EPAY_TYPES": "alipay,wxpay,qqpay", "EPAY_MODE": "submit"}, "clear_secrets": []}, headers={"X-CSRF-Token": t})
    assert r.status_code == 200, r.json
    c.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": t})
    return c


def token(c): return c.get("/api/bootstrap").json["csrf_token"]


def notify(c, payment_no, money, status="TRADE_SUCCESS", trade_no="T1", key=KEY, method="get"):
    p = {"pid": "1001", "trade_no": trade_no, "out_trade_no": payment_no, "type": "alipay", "name": "x", "money": money, "trade_status": status}
    p["sign"] = hashlib.md5(("&".join(f"{k}={p[k]}" for k in sorted(p)) + key).encode()).hexdigest(); p["sign_type"] = "MD5"
    return c.get("/api/payments/notify/epay", query_string=p) if method == "get" else c.post("/api/payments/notify/epay", data=p)


def test_sign_matches_reference_algorithm():
    p = {"pid": "1", "money": "1.00", "name": "a b", "empty": "", "sign": "x", "sign_type": "MD5"}
    assert epay.sign(p, "K") == hashlib.md5(b"money=1.00&name=a b&pid=1K").hexdigest()


def test_epay_subchannels_listed_checkout_and_notify(client):
    boot = client.get("/api/bootstrap").json
    ids = {p["id"] for p in boot["payments"] if p["enabled"]}
    assert {"epay_alipay", "epay_wxpay", "epay_qqpay"} <= ids
    pid = next(p["id"] for p in client.get("/api/products").json["items"] if p["price_cents"] == 2900)
    t = token(client)
    o = client.post("/api/orders", json={"email": "b@example.test", "lookup_password": "lookup-pass", "items": [{"product_id": pid, "quantity": 1}]}, headers={"X-CSRF-Token": t}).json
    no, otok = o["order"]["order_no"], o["order_token"]
    r = client.post(f"/api/orders/{no}/checkout", json={"provider": "epay_wxpay"}, headers={"X-CSRF-Token": t, "X-Order-Token": otok})
    assert r.status_code == 200, r.json
    url = urlsplit(r.json["checkout"]["url"]); q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.path == "/submit.php" and q["type"] == "wxpay" and q["money"] == "29.00" and q["notify_url"] == "https://shop.example.com/api/payments/notify/epay"
    assert epay.verify(q, KEY)
    payment_no = r.json["payment_no"]
    assert notify(client, payment_no, "29.00", key="wrong").status_code == 400
    assert notify(client, payment_no, "1.00").status_code == 400  # amount mismatch
    ok = notify(client, payment_no, "29.00")
    assert ok.status_code == 200 and ok.data == b"success"
    again = notify(client, payment_no, "29.00", method="post")
    assert again.status_code == 200 and again.data == b"success"
    order = client.get(f"/api/orders/{no}", headers={"X-Order-Token": otok}).json["order"]
    assert order["status"] == "fulfilled" and len(order["deliveries"]) == 1


def test_wallet_topup_through_payment_channel_credits_once(client):
    t = token(client)
    client.post("/api/auth/register", json={"email": "u@example.test", "password": "UserPassword99"}, headers={"X-CSRF-Token": t})
    t = token(client)
    r = client.post("/api/wallet/topups", json={"amount_cents": 1234}, headers={"X-CSRF-Token": t})
    assert r.status_code == 200
    no, otok = r.json["order"]["order_no"], r.json["order_token"]
    assert client.post(f"/api/orders/{no}/wallet-pay", json={}, headers={"X-CSRF-Token": t}).status_code == 409
    c = client.post(f"/api/orders/{no}/checkout", json={"provider": "epay_alipay"}, headers={"X-CSRF-Token": t, "X-Order-Token": otok})
    assert c.status_code == 200
    assert notify(client, c.json["payment_no"], "12.34", trade_no="TOP1").status_code == 200
    assert notify(client, c.json["payment_no"], "12.34", trade_no="TOP1").status_code == 200
    wallet = client.get("/api/wallet").json
    assert wallet["balance_cents"] == 1234 and [x["kind"] for x in wallet["ledger"]] == ["recharge"]
    assert client.get(f"/api/orders/{no}").json["order"]["status"] == "fulfilled"


def test_epay_gateway_validation(client):
    t = token(client)
    client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": t})
    t = token(client)
    for bad in ("http://127.0.0.1/submit.php", "ftp://pay.example.com", "https://10.0.0.1"):
        r = client.put("/api/admin/payment-settings/epay", json={"enabled": False, "values": {"EPAY_GATEWAY": bad}, "clear_secrets": []}, headers={"X-CSRF-Token": t})
        assert r.status_code == 400, bad
    r = client.put("/api/admin/payment-settings/epay", json={"enabled": False, "values": {"EPAY_TYPES": "alipay,bitcoin"}, "clear_secrets": []}, headers={"X-CSRF-Token": t})
    assert r.status_code == 400
    channel = next(c for c in client.get("/api/admin/payment-settings").json["channels"] if c["id"] == "epay")
    assert any(f.get("options") for f in channel["fields"]) and KEY not in str(channel)
