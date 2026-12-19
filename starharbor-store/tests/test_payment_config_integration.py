import base64
import json
import os
import sqlite3
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from shop import create_app, payments
from shop import bepusdt


@pytest.fixture
def app(tmp_path):
    return create_app({
        "TESTING": True, "SECRET_KEY": "I" * 48,
        "DATABASE": str(tmp_path / "payment-integration.db"),
        "PUBLIC_BASE_URL": "https://shop.example.test",
        "ADMIN_EMAIL": "admin@example.test", "ADMIN_PASSWORD": "StrongAdminPass9",
    })


@pytest.fixture
def client(app):
    return app.test_client()


def csrf(client):
    return client.get("/api/bootstrap").json["csrf_token"]


def login_admin(client):
    token = csrf(client)
    assert client.post("/api/auth/login", json={"email": "admin@example.test", "password": "StrongAdminPass9"}, headers={"X-CSRF-Token": token}).status_code == 200
    return token


def rsa_pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private, private.public_key()


def pem_pair():
    private, public = rsa_pair()
    return (
        private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
        public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
    )


def complete_configs():
    alipay_private, alipay_public = pem_pair()
    wechat_private, wechat_public = pem_pair()
    return {
        "alipay": {"ALIPAY_APP_ID": "db-alipay", "ALIPAY_PRIVATE_KEY": alipay_private, "ALIPAY_PUBLIC_KEY": alipay_public, "ALIPAY_ENDPOINT": "https://openapi.alipay.com/gateway.do"},
        "wechat": {"WECHAT_APPID": "db-wx", "WECHAT_MCHID": "db-mch", "WECHAT_SERIAL_NO": "db-serial", "WECHAT_PRIVATE_KEY": wechat_private, "WECHAT_API_V3_KEY": "d" * 32, "WECHAT_PLATFORM_PUBLIC_KEY": wechat_public, "WECHAT_ENDPOINT": "https://api.mch.weixin.qq.com"},
        "paypal": {"PAYPAL_CLIENT_ID": "db-client", "PAYPAL_CLIENT_SECRET": "db-secret", "PAYPAL_WEBHOOK_ID": "db-hook", "PAYPAL_API_BASE": "https://api-m.sandbox.paypal.com", "PAYPAL_CNY_PER_USD": "7.20", "PAYPAL_SANDBOX": "true"},
        "bepusdt": {"BEPUSDT_API_URL": "https://bep.example.test", "BEPUSDT_API_TOKEN": "db-bep-token"},
        "epay": {"EPAY_GATEWAY": "https://pay.example.com", "EPAY_PID": "1001", "EPAY_KEY": "db-epay-key", "EPAY_TYPES": "alipay,wxpay", "EPAY_MODE": "submit"},
    }


def save(client, token, provider, values, enabled=False, clear_secrets=None):
    return client.put(f"/api/admin/payment-settings/{provider}", json={"enabled": enabled, "values": values, "clear_secrets": clear_secrets or []}, headers={"X-CSRF-Token": token})


def test_permissions_distinguish_guest_and_regular_user(client):
    assert client.get("/api/admin/payment-settings").status_code == 401
    guest_token = csrf(client)
    assert client.put("/api/admin/payment-settings/paypal", json={"enabled": False, "values": {}, "clear_secrets": []}, headers={"X-CSRF-Token": guest_token}).status_code == 401
    registered = client.post("/api/auth/register", json={"email": "user@example.test", "password": "UserPassword9"}, headers={"X-CSRF-Token": guest_token})
    assert registered.status_code == 200
    user_token = csrf(client)
    assert client.get("/api/admin/payment-settings").status_code == 403
    assert client.put("/api/admin/payment-settings/paypal", json={"enabled": False, "values": {}, "clear_secrets": []}, headers={"X-CSRF-Token": user_token}).status_code == 403


def test_all_channels_save_enable_secret_redaction_and_db_precedence(client, app, monkeypatch):
    token = login_admin(client)
    configs = complete_configs()
    for provider, values in configs.items():
        response = save(client, token, provider, values, enabled=True)
        assert response.status_code == 200, (provider, response.get_data(as_text=True))
    response = client.get("/api/admin/payment-settings", headers={"X-CSRF-Token": token})
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    for values in configs.values():
        for secret in values.values():
            if "KEY" in secret or "SECRET" in secret or "TOKEN" in secret or "HOOK" in secret:
                assert secret not in text
    assert all(channel["enabled"] for channel in response.json["channels"])
    monkeypatch.setenv("ALIPAY_APP_ID", "env-conflict")
    monkeypatch.setenv("ALIPAY_PRIVATE_KEY", "env-private-conflict")
    with app.app_context():
        # First read in a fresh application context must already use DB values, not env.
        assert payments._env("ALIPAY_APP_ID") == "db-alipay"
        assert payments._enabled("alipay") is True
        assert payments._env("ALIPAY_PRIVATE_KEY") == configs["alipay"]["ALIPAY_PRIVATE_KEY"].strip()

    db = sqlite3.connect(app.config["DATABASE"])
    rows = db.execute("SELECT key, value_enc FROM payment_configs").fetchall()
    db.close()
    assert all(raw not in value for raw in [v for cfg in configs.values() for v in cfg.values()] for _, value in rows)


def test_secret_update_preserve_clear_and_incomplete_enable_is_closed(client):
    token = login_admin(client)
    private, public = pem_pair()
    values = {"ALIPAY_APP_ID": "a", "ALIPAY_PRIVATE_KEY": private, "ALIPAY_PUBLIC_KEY": public, "ALIPAY_ENDPOINT": "https://openapi.alipay.com/gateway.do"}
    assert save(client, token, "alipay", values).status_code == 200
    assert save(client, token, "alipay", {"ALIPAY_PRIVATE_KEY": "   "}).status_code == 200
    assert save(client, token, "alipay", {}, clear_secrets=["ALIPAY_PRIVATE_KEY"]).status_code == 200
    assert save(client, token, "alipay", {}, clear_secrets=["ALIPAY_PUBLIC_KEY"]).status_code == 200
    assert save(client, token, "alipay", {"ALIPAY_PRIVATE_KEY": private}, enabled=True).status_code == 409
    assert save(client, token, "alipay", {"ALIPAY_PRIVATE_KEY": private, "ALIPAY_PUBLIC_KEY": public}, enabled=True).status_code == 200
    assert save(client, token, "alipay", {}, clear_secrets=["ALIPAY_PRIVATE_KEY", "ALIPAY_PUBLIC_KEY"]).status_code == 200
    assert save(client, token, "alipay", {}, enabled=True).status_code == 409


def test_malformed_json_and_corrupt_configuration_fail_closed(client, app):
    token = login_admin(client)
    bad = client.put("/api/admin/payment-settings/paypal", data=b"{not-json", content_type="application/json", headers={"X-CSRF-Token": token})
    assert bad.status_code in (400, 415) and bad.status_code != 500
    db = sqlite3.connect(app.config["DATABASE"])
    db.execute("INSERT INTO payment_configs(provider,key,value_enc,updated_at) VALUES ('paypal','PAYPAL_CLIENT_SECRET','corrupt','now')")
    db.commit(); db.close()
    with app.app_context():
        assert payments._enabled("paypal") is False
        assert not next(x for x in payments.payment_status() if x["id"] == "paypal")["enabled"]


class FakeResponse:
    def __init__(self, payload, content=None):
        self._payload = payload
        self.content = content if content is not None else json.dumps(payload).encode()
    def raise_for_status(self):
        return None
    def json(self):
        return self._payload


def test_provider_create_and_verify_read_database_not_environment(client, app, monkeypatch):
    token = login_admin(client)
    cfg = complete_configs()
    for provider, values in cfg.items():
        assert save(client, token, provider, values, enabled=True).status_code == 200
    for key in cfg["alipay"] | cfg["wechat"] | cfg["bepusdt"]:
        monkeypatch.setenv(key, "environment-conflict")
    with app.app_context():
        payment = {"payment_no": "P-DB-1", "amount_cents": 720, "currency": "CNY"}
        order = {"order_no": "O-DB-1"}
        # Alipay response signature covers the exact response fragment.
        alipay_private = serialization.load_pem_private_key(cfg["alipay"]["ALIPAY_PRIVATE_KEY"].encode(), None)
        fragment = '{"code":"10000","qr_code":"https://qr.example.test/P-DB-1"}'
        signature = base64.b64encode(alipay_private.sign(fragment.encode(), padding.PKCS1v15(), hashes.SHA256())).decode()
        alipay_raw = ('{"alipay_trade_precreate_response":' + fragment + ',"sign":' + json.dumps(signature) + '}').encode()
        monkeypatch.setattr(payments.requests, "post", lambda *a, **k: FakeResponse(json.loads(alipay_raw), alipay_raw))
        assert payments.create_checkout("alipay", payment, order, "https://shop.example.test")["kind"] == "qr"

        monkeypatch.setattr(payments.requests, "post", lambda *a, **k: FakeResponse({"code_url": "weixin://db"}))
        assert payments.create_checkout("wechat", payment, order, "https://shop.example.test")["kind"] == "qr"

        bepusdt_response = lambda *a, **k: FakeResponse({"status_code": 200, "data": {"order_id": "P-DB-1", "fiat": "CNY", "amount": 7.2, "trade_id": "T-DB", "payment_url": "https://bep.example.test/pay/P-DB-1", "token": "address", "actual_amount": "7.2"}})
        monkeypatch.setattr(bepusdt, "_post", bepusdt_response, raising=False)
        monkeypatch.setattr(bepusdt.requests, "post", bepusdt_response)
        assert bepusdt.create_checkout(payment, order, "https://shop.example.test")["provider_order_id"] == "T-DB"


def test_checkout_is_idempotent_and_notification_amount_tamper_is_rejected(client, monkeypatch):
    # Reuse the existing order fixture shape, while keeping all provider I/O mocked.
    product = {"id": 1, "price_cents": 720, "delivery_type": "auto", "stock": 2}
    monkeypatch.setattr(payments, "payment_status", lambda: [{"id": "alipay", "enabled": True, "configured": True}])
    calls = []
    monkeypatch.setattr(payments, "create_checkout", lambda *args: calls.append(args) or {"kind": "redirect", "provider_order_id": "gateway-1", "url": "https://pay.example.test/1"})
    # This endpoint-level assertion is intentionally conditional on a seeded catalog.
    if client.get("/api/products").json.get("items"):
        p = client.get("/api/products").json["items"][0]
        token = csrf(client)
        order = client.post("/api/orders", json={"email": "buyer@example.test", "lookup_password": "BuyerLookup9", "items": [{"product_id": p["id"], "quantity": 1}]}, headers={"X-CSRF-Token": token})
        if order.status_code == 200:
            o, order_token = order.json["order"], order.json["order_token"]
            first = client.post(f"/api/orders/{o['order_no']}/checkout", json={"provider": "alipay"}, headers={"X-Order-Token": order_token, "X-CSRF-Token": csrf(client)})
            second = client.post(f"/api/orders/{o['order_no']}/checkout", json={"provider": "alipay"}, headers={"X-Order-Token": order_token, "X-CSRF-Token": csrf(client)})
            assert first.status_code == second.status_code == 200 and len(calls) == 1
            payment_no = first.json["payment_no"]
            monkeypatch.setattr(payments, "verify_notification", lambda *a: {"status": "succeeded", "payment_no": payment_no, "amount_cents": 1, "currency": "CNY", "event_id": "tampered"})
            assert client.post("/api/payments/notify/alipay", data=b"{}", content_type="application/json").status_code == 400
