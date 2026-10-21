"""Wallet security and accounting contract tests.

The tests intentionally exercise public HTTP routes and inspect only the test
DB for deterministic fixtures/assertions.  They do not weaken security
assertions merely to accommodate an implementation defect.
"""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from werkzeug.security import check_password_hash

from shop import create_app

SECRET = "W" * 48
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"


@pytest.fixture
def app(tmp_path):
    return create_app({
        "TESTING": True, "SECRET_KEY": SECRET,
        "DATABASE": str(tmp_path / "wallet.db"),
        "PUBLIC_BASE_URL": "http://127.0.0.1:8080",
        "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD,
        "DEMO_SEED": True,
    })


@pytest.fixture
def client(app):
    return app.test_client()


def csrf(c):
    r = c.get("/api/bootstrap")
    assert r.status_code == 200, r.get_json()
    return r.get_json()["csrf_token"]


def post(c, path, payload, token=None, **kwargs):
    # A missing token is useful in the explicit CSRF-negative tests.
    headers = {} if token is False else {"X-CSRF-Token": token or csrf(c)}
    return c.post(path, json=payload, headers=headers, **kwargs)


def login(c, email, password):
    r = post(c, "/api/auth/login", {"email": email, "password": password})
    assert r.status_code == 200, r.get_json()
    return r


def register_login(c, email="buyer@example.test", password="BuyerPass9Strong"):
    r = post(c, "/api/auth/register", {"email": email, "password": password})
    assert r.status_code in (200, 201), r.get_json()
    login(c, email, password)
    return email, password


def logout(c):
    r = post(c, "/api/auth/logout", {})
    assert r.status_code == 200, r.get_json()


def admin_login(c):
    login(c, ADMIN_EMAIL, ADMIN_PASSWORD)


def wallet(c):
    return c.get("/api/wallet")


def obj(body, *keys):
    for key in keys:
        if isinstance(body.get(key), dict):
            return body[key]
    return body


def recharge(c, amount=1000, key="recharge-key", note="manual"):
    r = post(c, "/api/wallet/recharges", {
        "amount_cents": amount, "note": note, "idempotency_key": key,
    })
    assert r.status_code in (200, 201), r.get_json()
    return obj(r.get_json(), "recharge")


def approve(c, rid, confirmed=True):
    return post(c, f"/api/admin/wallet/recharges/{rid}/approve",
                {"note": "核款", "confirmed": confirmed})


def reject(c, rid):
    return post(c, f"/api/admin/wallet/recharges/{rid}/reject", {"note": "拒绝"})


def paid_auto_product(c):
    r = c.get("/api/products")
    assert r.status_code == 200
    products = r.get_json()["items"]
    candidates = [p for p in products if p["price_cents"] > 0
                  and p["delivery_type"] == "auto" and p.get("stock", 0) > 0]
    assert candidates, "fixture must contain a paid auto-delivery product"
    return candidates[0]


def make_order(c, product_id, email, lookup="LookupPass9Strong", token=None,
               idem=""):
    payload = {"email": email, "lookup_password": lookup,
               "items": [{"product_id": product_id, "quantity": 1}]}
    if idem:
        payload["idempotency_key"] = idem
    r = post(c, "/api/orders", payload, token=token)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def fund_user(app, email, amount, key):
    c = app.test_client()
    register_login(c, email)
    r = recharge(c, amount, key)
    logout(c); admin_login(c)
    rid = r["id"]
    a = approve(c, rid)
    assert a.status_code == 200, a.get_json()
    logout(c); login(c, email, "BuyerPass9Strong")
    return c


def test_permissions_csrf_and_wallet_shape(client):
    assert wallet(client).status_code == 401
    assert client.get("/api/admin/wallet").status_code == 401
    assert post(client, "/api/wallet/redeem", {"code": "x"}, token=False).status_code == 403
    register_login(client)
    assert wallet(client).status_code == 200
    assert client.get("/api/admin/wallet").status_code == 403
    body = wallet(client).get_json()
    assert {"balance_cents", "currency", "ledger", "recharges"} <= body.keys()
    assert all({"id", "kind", "amount_cents", "balance_after_cents",
                 "reference", "created_at"} <= row.keys() for row in body["ledger"])
    # This request has the valid helper token, so it must succeed; the old
    # test accidentally expected CSRF-protected POST to fail.
    assert post(client, "/api/wallet/recharges", {
        "amount_cents": 1000, "note": "csrf", "idempotency_key": "csrf"
    }).status_code == 200
    assert post(client, "/api/wallet/recharges", {
        "amount_cents": 1001, "note": "missing", "idempotency_key": "missing"
    }, token=False).status_code == 403


def test_recharge_validation_approval_rejection_and_limits(client):
    register_login(client)
    for i, bad in enumerate([True, False, 1.5, "100", -1, 0, 10_000_001]):
        assert post(client, "/api/wallet/recharges", {
            "amount_cents": bad, "note": "bad", "idempotency_key": f"bad-{i}"
        }).status_code in (400, 422)
    before = wallet(client).get_json()["balance_cents"]
    pending = recharge(client, 1000, "approve-once")
    logout(client); admin_login(client)
    unconfirmed = recharge(client, 1000, "needs-confirmation")
    assert approve(client, unconfirmed["id"], confirmed=False).status_code == 400
    assert approve(client, unconfirmed["id"], confirmed=True).status_code == 200
    assert approve(client, pending["id"]).status_code == 200
    logout(client); login(client, "buyer@example.test", "BuyerPass9Strong")
    assert wallet(client).get_json()["balance_cents"] == before + 1000
    # Repeated approval is idempotent and never credits twice.
    logout(client); admin_login(client)
    again = approve(client, pending["id"])
    assert again.status_code == 200
    logout(client); login(client, "buyer@example.test", "BuyerPass9Strong")
    assert wallet(client).get_json()["balance_cents"] == before + 1000

    rejected = recharge(client, 2000, "reject-once")
    logout(client); admin_login(client)
    assert reject(client, rejected["id"]).status_code == 200
    assert approve(client, rejected["id"]).status_code == 409
    logout(client); login(client, "buyer@example.test", "BuyerPass9Strong")
    assert wallet(client).get_json()["balance_cents"] == before + 1000


def test_recharge_idempotency_and_admin_reads_actual_owner(client):
    register_login(client, "buyer@example.test")
    first = recharge(client, 1234, "same-key")
    second = recharge(client, 1234, "same-key")
    assert second["id"] == first["id"]
    assert post(client, "/api/wallet/recharges", {
        "amount_cents": 1235, "note": "different", "idempotency_key": "same-key"
    }).status_code == 409
    logout(client); admin_login(client)
    body = client.get("/api/admin/wallet").get_json()
    assert {"users", "ledger", "recharges", "cards"} <= body.keys()
    assert all("email" in row for row in body["ledger"] + body["recharges"])
    assert any(row["email"] == "buyer@example.test" for row in body["recharges"])


def test_cards_redacted_expired_revoked_and_single_winner(client, app):
    admin_login(client)
    assert post(client, "/api/admin/wallet/cards", {
        "amount_cents": 1, "count": 501, "label": "too-many",
        "expires_at": None,
    }).status_code in (400, 422)
    r = post(client, "/api/admin/wallet/cards", {
        "amount_cents": 321, "count": 2, "label": "batch", "expires_at": None,
    })
    assert r.status_code == 200
    codes = r.get_json()["codes"]
    assert len(codes) == 2 and all(isinstance(x, str) for x in codes)
    admin_text = client.get("/api/admin/wallet").get_data(as_text=True)
    assert all(code not in admin_text for code in codes)
    with app.app_context():
        dump = " ".join(str(tuple(row)) for row in app.db().execute("SELECT * FROM wallet_cards"))
        assert all(code not in dump for code in codes)
        assert app.db().execute("PRAGMA table_info(wallet_cards)").fetchall()

    # Two genuinely different users race on the same card.
    barrier, results = Barrier(2), []
    def redeem_once(i):
        c = app.test_client()
        register_login(c, f"card-race-{i}@example.test")
        barrier.wait(timeout=10)
        results.append(post(c, "/api/wallet/redeem", {"code": codes[0]}).status_code)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(redeem_once, range(2)))
    assert sum(s == 200 for s in results) == 1

    # Expiration is checked before redemption and revocation is terminal.
    expired = post(client, "/api/admin/wallet/cards", {
        "amount_cents": 99, "count": 1, "label": "expired",
        "expires_at": "2000-01-01T00:00:00Z",
    }).get_json()["codes"][0]
    logout(client); register_login(client, "card-expired@example.test")
    assert post(client, "/api/wallet/redeem", {"code": expired}).status_code == 409
    logout(client); admin_login(client)
    cid = next(x["id"] for x in client.get("/api/admin/wallet").get_json()["cards"]
               if x["label"] == "expired")
    assert post(client, f"/api/admin/wallet/cards/{cid}/revoke", {}).status_code == 200
    assert post(client, f"/api/admin/wallet/cards/{cid}/revoke", {}).status_code == 409


def test_wallet_payment_owner_external_guest_and_delivery(client, app):
    register_login(client, "buyer@example.test")
    product = paid_auto_product(client)
    created = make_order(client, product["id"], "buyer@example.test")
    order = created["order"]
    r = recharge(client, product["price_cents"], "pay-fund")
    logout(client); admin_login(client); assert approve(client, r["id"]).status_code == 200
    logout(client); login(client, "buyer@example.test", "BuyerPass9Strong")
    paid = post(client, f"/api/orders/{order['order_no']}/wallet-pay", {})
    assert paid.status_code == 200, paid.get_json()
    assert paid.get_json()["order"]["status"] == "fulfilled"
    assert len(paid.get_json()["order"]["deliveries"]) == 1
    # Same order is idempotent, including concurrent retries.
    barrier, statuses = Barrier(2), []
    def pay_again(_):
        c = app.test_client(); login(c, "buyer@example.test", "BuyerPass9Strong")
        barrier.wait(timeout=10)
        statuses.append(post(c, f"/api/orders/{order['order_no']}/wallet-pay", {}).status_code)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(pay_again, range(2)))
    assert statuses == [200, 200]
    with app.app_context():
        assert app.db().execute("SELECT count(*) FROM deliveries d JOIN orders o ON o.id=d.order_id WHERE o.order_no=?", (order["order_no"],)).fetchone()[0] == 1
        assert app.db().execute("SELECT count(*) FROM wallet_ledger WHERE reference LIKE ?", ("order:%",)).fetchone()[0] == 1

    # Changing an order's email does not change ownership: create it while a
    # genuinely different user is signed in, then test the original buyer.
    logout(client); register_login(client, "other@example.test")
    other = make_order(client, product["id"], "other@example.test")
    assert post(client, f"/api/orders/{other['order']['order_no']}/wallet-pay", {}).status_code in (409, 403)
    logout(client); login(client, "buyer@example.test", "BuyerPass9Strong")
    assert post(client, f"/api/orders/{other['order']['order_no']}/wallet-pay", {}).status_code == 403

    # An API order is never wallet-payable, even if the row is otherwise valid.
    with app.app_context():
        app.db().execute("INSERT INTO api_keys(name,key_hash,secret_enc,prefix,created_at) VALUES(?,?,?,?,?)", ("test", "x"*64, app.extensions["seo_secrets"]["encrypt"]("secret"), "x", "now"))
        keyid = app.db().execute("SELECT id FROM api_keys WHERE name='test'").fetchone()[0]
        api_order = make_order(client, product["id"], "buyer@example.test")["order"]
        app.db().execute("UPDATE orders SET api_key_id=? WHERE order_no=?", (keyid, api_order["order_no"]))
    assert post(client, f"/api/orders/{api_order['order_no']}/wallet-pay", {}).status_code == 403

    # Pending and succeeded external payment records block wallet payment.
    for state in ("pending", "succeeded"):
        fresh = make_order(client, product["id"], "buyer@example.test")["order"]
        with app.app_context():
            oid = app.db().execute("SELECT id FROM orders WHERE order_no=?", (fresh["order_no"],)).fetchone()[0]
            app.db().execute("INSERT INTO payments(order_id,provider,payment_no,amount_cents,currency,status,created_at) VALUES(?,?,?,?,?,?,?)", (oid, "alipay", "P"+state, fresh["total_cents"], "CNY", state, "now"))
        assert post(client, f"/api/orders/{fresh['order_no']}/wallet-pay", {}).status_code == 409


def test_wallet_payment_failure_rolls_back_and_two_orders_do_not_overdraw(app):
    c = app.test_client(); register_login(c, "race@example.test")
    product = paid_auto_product(c); amount = product["price_cents"]
    one = make_order(c, product["id"], "race@example.test")["order"]
    two = make_order(c, product["id"], "race@example.test")["order"]
    r = recharge(c, amount, "race-fund")
    logout(c); admin_login(c); assert approve(c, r["id"]).status_code == 200
    logout(c); login(c, "race@example.test", "BuyerPass9Strong")
    barrier, statuses = Barrier(2), []
    def pay(no):
        local = app.test_client(); login(local, "race@example.test", "BuyerPass9Strong")
        barrier.wait(timeout=10)
        statuses.append(post(local, f"/api/orders/{no}/wallet-pay", {}).status_code)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(pay, [one["order_no"], two["order_no"]]))
    assert sorted(statuses) == [200, 409]
    assert wallet(c).get_json()["balance_cents"] == 0

    broken = make_order(c, product["id"], "race@example.test")["order"]
    with app.app_context():
        oid = app.db().execute("SELECT id FROM orders WHERE order_no=?", (broken["order_no"],)).fetchone()[0]
        app.db().execute("DELETE FROM cards WHERE order_id=? AND status='reserved'", (oid,))
    before = wallet(c).get_json()["balance_cents"]
    assert post(c, f"/api/orders/{broken['order_no']}/wallet-pay", {}).status_code == 409
    assert wallet(c).get_json()["balance_cents"] == before
    with app.app_context():
        assert app.db().execute("SELECT count(*) FROM wallet_ledger WHERE reference=?", (f"order:{oid}",)).fetchone()[0] == 0


def test_guest_free_checkout_requires_order_token_and_preserves_password_history(client, app):
    product = client.get("/api/products").get_json()["items"][0]
    with app.app_context():
        app.db().execute("UPDATE products SET price_cents=0 WHERE id=?", (product["id"],))
    created = make_order(client, product["id"], "guest@example.test", "GuestLookup9")
    order, token = created["order"], created["order_token"]
    # Guest has no session identity: lookup obtains an order token, and all
    # order-mutating routes must require that token.
    csrf_token = csrf(client)
    assert client.post(f"/api/orders/{order['order_no']}/checkout",
                       json={"provider": "free"},
                       headers={"X-CSRF-Token": csrf_token}).status_code == 403
    done = client.post(f"/api/orders/{order['order_no']}/checkout",
                       json={"provider": "free"},
                       headers={"X-CSRF-Token": csrf_token,
                                "X-Order-Token": token})
    assert done.status_code == 200
    assert done.get_json()["order"]["status"] in ("paid", "fulfilled")
    lookup = post(client, "/api/orders/lookup", {"order_no": order["order_no"], "email": "guest@example.test", "lookup_password": "GuestLookup9"})
    assert lookup.status_code == 200

    with app.app_context():
        admin = app.db().execute("SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,)).fetchone()[0]
    rebuilt = create_app({"TESTING": True, "SECRET_KEY": SECRET, "DATABASE": app.config["DATABASE"], "PUBLIC_BASE_URL": "http://127.0.0.1:8080", "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True})
    with rebuilt.app_context():
        assert rebuilt.db().execute("SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,)).fetchone()[0] == admin
        assert rebuilt.db().execute("SELECT count(*) FROM orders WHERE order_no=?", (order["order_no"],)).fetchone()[0] == 1


def test_ledger_is_immutable_and_plaintext_codes_never_stored(client, app):
    register_login(client)
    r = recharge(client, 10, "immutable")
    with app.app_context():
        row = app.db().execute("SELECT id FROM wallet_recharges WHERE id=?", (r["id"],)).fetchone()
        # Create a ledger row through the public approval path.
    logout(client); admin_login(client); assert approve(client, r["id"]).status_code == 200
    with app.app_context():
        ledger = app.db().execute("SELECT * FROM wallet_ledger LIMIT 1").fetchone()
        with pytest.raises(sqlite3.DatabaseError):
            app.db().execute("UPDATE wallet_ledger SET note='x' WHERE id=?", (ledger["id"],))
        with pytest.raises(sqlite3.DatabaseError):
            app.db().execute("DELETE FROM wallet_ledger WHERE id=?", (ledger["id"],))
        cols = [x[1] for x in app.db().execute("PRAGMA table_info(wallet_cards)")]
        assert "code" not in cols and "plaintext" not in cols
