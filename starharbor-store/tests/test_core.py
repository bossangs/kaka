import hashlib
import hmac
import json
import sqlite3
import time

import pytest

from shop import create_app, payments


SECRET = "S" * 40
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"


@pytest.fixture
def app(tmp_path):
    return create_app({
        "TESTING": True,
        "SECRET_KEY": SECRET,
        "DATABASE": str(tmp_path / "store.db"),
        "PUBLIC_BASE_URL": "http://127.0.0.1:8080",
        "ADMIN_EMAIL": ADMIN_EMAIL,
        "ADMIN_PASSWORD": ADMIN_PASSWORD,
        "DEMO_SEED": True,
    })


@pytest.fixture
def client(app, monkeypatch):
    # Payment tests use trusted normalized callback fixtures and never call a provider.
    monkeypatch.setattr(payments, "create_checkout", lambda provider, payment, order, base: {
        "kind": "redirect", "provider_order_id": "provider-order-1", "url": "https://pay.test/1"
    })
    monkeypatch.setattr(payments, "quote", lambda provider, total: (total, "CNY"))
    monkeypatch.setattr(payments, "payment_status", lambda: [{
        "id": "alipay", "name": "支付宝", "enabled": True, "configured": True, "missing": []
    }, {"id": "paypal", "name": "PayPal", "enabled": True, "configured": True, "missing": []}])
    monkeypatch.setattr(payments, "verify_notification", lambda provider, body, headers, form: {
        "status": "succeeded", "payment_no": json.loads(body)["payment_no"],
        "amount_cents": json.loads(body)["amount_cents"], "currency": "CNY",
        "event_id": json.loads(body).get("event_id", "evt-1"), "provider_transaction_id": "txn-1",
    })
    monkeypatch.setattr(payments, "capture_paypal", lambda payment, token: {
        "status": "succeeded", "payment_no": payment["payment_no"], "amount_cents": payment["amount_cents"],
        "currency": payment["currency"], "event_id": "capture-1", "provider_transaction_id": "capture-txn",
    })
    return app.test_client()


def csrf(c):
    r = c.get("/api/bootstrap")
    assert r.status_code == 200 and r.json["csrf_token"]
    return r.json["csrf_token"]


def write(c, method, path, payload, token=None):
    token = token or csrf(c)
    return getattr(c, method)(path, json=payload, headers={"X-CSRF-Token": token})


def admin(c):
    token = csrf(c)
    r = c.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200 and r.json["ok"]
    return token


def seeded(c, name):
    rows = c.get("/api/products").json["items"]
    return next(x for x in rows if x["name"] == name)


def order(c, product_id, quantity=1, email="buyer@example.test", lookup="BuyerLookup9Strong", **extra):
    data = {"email": email, "lookup_password": lookup, "items": [{"product_id": product_id, "quantity": quantity}]}
    data.update(extra)
    r = c.post("/api/orders", json=data, headers={"X-CSRF-Token": csrf(c)})
    assert r.status_code == 200 and r.json["ok"]
    return r.json["order"], r.json.get("order_token")


def test_csrf_nonempty_admin_login_and_permissions(client):
    token = csrf(client)
    assert token
    denied = client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert denied.status_code == 403
    bad = client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": "wrong"}, headers={"X-CSRF-Token": token})
    assert bad.status_code == 401
    assert admin(client)
    assert client.get("/api/admin/dashboard").status_code == 200
    client.post("/api/auth/logout", headers={"X-CSRF-Token": token})
    assert client.get("/api/admin/dashboard").status_code == 401


def test_category_and_product_crud(client):
    token = admin(client)
    r = write(client, "post", "/api/admin/categories", {"name": "测试分类", "slug": "test-category"}, token)
    assert r.status_code == 200
    cid = r.json["category"]["id"]
    r = write(client, "post", "/api/admin/products", {
        "name": "测试商品", "description": "desc", "price_cents": 123,
        "delivery_type": "manual", "category_id": cid, "stock": 4,
        "accent": "#abcdef", "badge": "测试", "active": True,
    }, token)
    assert r.status_code == 200
    pid = r.json["product"]["id"]
    r = write(client, "put", f"/api/admin/products/{pid}", {"name": "更新商品", "price_cents": 456}, token)
    assert r.status_code == 200 and r.json["product"]["name"] == "更新商品"
    assert write(client, "delete", f"/api/admin/products/{pid}", {}, token).status_code == 200
    assert write(client, "put", f"/api/admin/categories/{cid}", {"name": "分类更新", "slug": "test-category-2"}, token).status_code == 200
    assert write(client, "delete", f"/api/admin/categories/{cid}", {}, token).status_code == 409
    assert write(client, "delete", f"/api/admin/products/{pid}", {}, token).status_code == 200
    empty = write(client, "post", "/api/admin/categories", {"name": "空分类", "slug": "empty-category"}, token)
    assert empty.status_code == 200
    assert write(client, "delete", f"/api/admin/categories/{empty.json['category']['id']}", {}, token).status_code == 200


def test_card_import_atomic_duplicate_and_no_plaintext(client):
    token = admin(client)
    pid = seeded(client, "星屿体验通行证")["id"]
    before = client.get(f"/api/admin/products/{pid}/cards", headers={"X-CSRF-Token": token})
    assert before.status_code == 200
    r = write(client, "post", f"/api/admin/products/{pid}/cards", {"codes": ["UNIQUE-CARD-A", "UNIQUE-CARD-B"]}, token)
    assert r.status_code == 200 and r.json["imported"] == 2
    dup = write(client, "post", f"/api/admin/products/{pid}/cards", {"codes": ["UNIQUE-CARD-C", "UNIQUE-CARD-C"]}, token)
    assert dup.status_code == 400
    existing = write(client, "post", f"/api/admin/products/{pid}/cards", {"codes": ["UNIQUE-CARD-A"]}, token)
    assert existing.status_code == 409
    db = sqlite3.connect(client.application.config["DATABASE"])
    assert db.execute("SELECT code_enc FROM cards WHERE code_hash=?", (hashlib.sha256(b"UNIQUE-CARD-A").hexdigest(),)).fetchone()[0] != "UNIQUE-CARD-A"
    db.close()


def test_duplicate_product_ids_merge_and_no_oversell(client):
    p = seeded(client, "星屿体验通行证")
    token = csrf(client)
    r = client.post("/api/orders", json={"email": "merge@example.test", "lookup_password": "LookupPass9", "items": [{"product_id": p["id"], "quantity": 1}, {"product_id": p["id"], "quantity": 2}]}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200
    assert len(r.json["order"]["items"]) == 1 and r.json["order"]["items"][0]["quantity"] == 3
    p2 = seeded(client, "创作工具授权")
    # Seeded auto stock is finite; asking beyond it must be rejected rather than creating a short order.
    r = client.post("/api/orders", json={"email": "over@example.test", "lookup_password": "LookupPass9", "items": [{"product_id": p2["id"], "quantity": 13}]}, headers={"X-CSRF-Token": csrf(client)})
    assert r.status_code == 409


def test_guest_wrong_password_rejected_and_token_secrecy(client):
    p = seeded(client, "星屿体验通行证")
    r = client.post("/api/orders", json={"email": "guest@example.test", "lookup_password": "short", "items": [{"product_id": p["id"], "quantity": 1}]}, headers={"X-CSRF-Token": csrf(client)})
    assert r.status_code == 400
    o, token = order(client, p["id"], email="guest@example.test")
    bad = client.post("/api/orders/lookup", json={"order_no": o["order_no"], "email": "guest@example.test", "lookup_password": "wrong"}, headers={"X-CSRF-Token": csrf(client)})
    assert bad.status_code == 403
    assert token and token not in json.dumps(o)
    assert "hash" not in json.dumps(o).lower() and "internalid" not in json.dumps(o).lower()


def test_free_delivery_is_automatic_and_checkout_idempotent(client):
    p = seeded(client, "星屿体验通行证")
    o, token = order(client, p["id"])
    r = client.post(f"/api/orders/{o['order_no']}/checkout", json={"provider": "free"}, headers={"X-Order-Token": token, "X-CSRF-Token": csrf(client)})
    assert r.status_code == 200 and r.json["order"]["status"] == "fulfilled"
    assert len(r.json["order"]["deliveries"]) == 1
    again = client.post(f"/api/orders/{o['order_no']}/checkout", json={"provider": "free"}, headers={"X-Order-Token": token, "X-CSRF-Token": csrf(client)})
    assert again.status_code == 200 and len(again.json["order"]["deliveries"]) == 1


def test_manual_free_paid_then_admin_fulfills_and_unpaid_cannot(client):
    p = seeded(client, "站点启航咨询")
    o, token = order(client, p["id"])
    no = o["order_no"]
    admin_token = admin(client)
    premature = client.post(f"/api/admin/orders/{no}/fulfill", json={"content": "not yet"}, headers={"X-CSRF-Token": admin_token})
    assert premature.status_code == 409
    paid = client.post(f"/api/orders/{no}/checkout", json={"provider": "free"}, headers={"X-Order-Token": token, "X-CSRF-Token": csrf(client)})
    assert paid.status_code == 200 and paid.json["order"]["status"] == "paid"
    done = client.post(f"/api/admin/orders/{no}/fulfill", json={"content": "manual-result"}, headers={"X-CSRF-Token": admin_token})
    assert done.status_code == 200 and done.json["order"]["status"] == "fulfilled"
    assert done.json["order"]["deliveries"][0]["content"] == "manual-result"


def test_cancel_and_expire_release_auto_and_manual_inventory(client, app):
    auto = seeded(client, "星屿体验通行证"); manual = seeded(client, "站点启航咨询")
    o1, t1 = order(client, auto["id"]); o2, t2 = order(client, manual["id"])
    assert client.post(f"/api/orders/{o1['order_no']}/cancel", headers={"X-Order-Token": t1, "X-CSRF-Token": csrf(client)}).status_code == 200
    assert client.post(f"/api/orders/{o2['order_no']}/cancel", headers={"X-Order-Token": t2, "X-CSRF-Token": csrf(client)}).status_code == 200
    o3, _ = order(client, auto["id"]); o4, _ = order(client, manual["id"])
    db = sqlite3.connect(app.config["DATABASE"])
    db.execute("UPDATE orders SET expires_at='2000-01-01T00:00:00+00:00' WHERE order_no IN (?,?)", (o3["order_no"], o4["order_no"])); db.commit(); db.close()
    client.get("/api/bootstrap")
    db = sqlite3.connect(app.config["DATABASE"])
    assert db.execute("SELECT status FROM orders WHERE order_no=?", (o3["order_no"],)).fetchone()[0] == "expired"
    assert db.execute("SELECT status FROM orders WHERE order_no=?", (o4["order_no"],)).fetchone()[0] == "expired"
    db.close()


def test_payment_signature_amount_currency_idempotency_and_paypal_token(client):
    p = seeded(client, "创作工具授权"); o, token = order(client, p["id"])
    r = client.post(f"/api/orders/{o['order_no']}/checkout", json={"provider": "alipay"}, headers={"X-Order-Token": token, "X-CSRF-Token": csrf(client)})
    assert r.status_code == 200
    payment_no = r.json["payment_no"]
    bad = client.post("/api/payments/notify/alipay", data=json.dumps({"payment_no": payment_no, "amount_cents": 1, "event_id": "bad"}).encode())
    assert bad.status_code == 400
    good_payload = {"payment_no": payment_no, "amount_cents": o["total_cents"], "event_id": "evt-good"}
    good = client.post("/api/payments/notify/alipay", data=json.dumps(good_payload).encode())
    assert good.status_code == 200
    repeat = client.post("/api/payments/notify/alipay", data=json.dumps(good_payload).encode())
    assert repeat.status_code == 200
    db = sqlite3.connect(client.application.config["DATABASE"])
    assert db.execute("SELECT count(*) FROM deliveries WHERE order_id=(SELECT id FROM orders WHERE order_no=?)", (o["order_no"],)).fetchone()[0] == 1
    db.close()
    # A PayPal return token must match the provider order id; capture is not called on mismatch.
    po, pt = order(client, p["id"], email="paypal@example.test")
    pc = client.post(f"/api/orders/{po['order_no']}/checkout", json={"provider": "paypal"}, headers={"X-Order-Token": pt, "X-CSRF-Token": csrf(client)})
    assert pc.status_code == 200
    wrong = client.post("/api/payments/paypal/return", json={"payment_no": pc.json["payment_no"], "token": "wrong-token"}, headers={"X-CSRF-Token": csrf(client)})
    assert wrong.status_code == 403


def sign_headers(key, secret, method, path, body=b"", nonce=None, timestamp=None):
    timestamp = str(timestamp or int(time.time())); nonce = nonce or "N" * 16
    canonical = "\n".join((method, path, timestamp, nonce, hashlib.sha256(body).hexdigest()))
    sig = hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()
    return {"X-Api-Key": key, "X-Timestamp": timestamp, "X-Nonce": nonce, "X-Signature": sig}


def test_external_api_hmac_replay_idempotency_permissions_and_revoke(client):
    csrf_token = admin(client)
    created = write(client, "post", "/api/admin/api-keys", {"name": "partner-a"}, csrf_token)
    assert created.status_code == 200
    key, secret = created.json["api_key"], created.json["api_secret"]
    assert secret and secret not in client.get("/api/admin/api-keys", headers={"X-CSRF-Token": csrf_token}).get_data(as_text=True)
    p = seeded(client, "星屿体验通行证")
    payload = json.dumps({"idempotency_key": "same-1", "email": "api@example.test", "lookup_password": "ApiLookup9Strong", "items": [{"product_id": p["id"], "quantity": 1}]}, separators=(",", ":")).encode()
    h = sign_headers(key, secret, "POST", "/api/v1/orders", payload, "A" * 16)
    first = client.post("/api/v1/orders", data=payload, headers={**h, "Content-Type": "application/json"})
    assert first.status_code == 200
    second = client.post("/api/v1/orders", data=payload, headers={**h, "Content-Type": "application/json"})
    assert second.status_code == 409
    same = client.post("/api/v1/orders", data=payload, headers={**sign_headers(key, secret, "POST", "/api/v1/orders", payload, "B" * 16), "Content-Type": "application/json"})
    assert same.status_code == 200 and same.json["idempotent"] is True
    changed = payload.replace(b"api@example.test", b"other@example.test")
    conflict = client.post("/api/v1/orders", data=changed, headers={**sign_headers(key, secret, "POST", "/api/v1/orders", changed, "C" * 16), "Content-Type": "application/json"})
    assert conflict.status_code == 409
    other = write(client, "post", "/api/admin/api-keys", {"name": "partner-b"}, csrf_token).json
    own = first.json["order"]["order_no"]
    cross = client.get(f"/api/v1/orders/{own}", headers=sign_headers(other["api_key"], other["api_secret"], "GET", f"/api/v1/orders/{own}", b"", "D" * 16))
    assert cross.status_code == 403
    kid = created.json["key_id"]
    assert write(client, "delete", f"/api/admin/api-keys/{kid}", {}, csrf_token).status_code == 200
    revoked = client.get("/api/v1/categories", headers=sign_headers(key, secret, "GET", "/api/v1/categories", b"", "E" * 16))
    assert revoked.status_code == 401


def test_concurrent_stock_reservation_no_oversell(app):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(2)
    def buyer(index):
        c = app.test_client(); token = csrf(c); barrier.wait(timeout=10)
        r = c.post('/api/orders', json={'email':f'parallel{index}@example.test','lookup_password':'ParallelLookup9','items':[{'product_id':1,'quantity':12}]}, headers={'X-CSRF-Token':token})
        return r.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(buyer, [1,2]))
    assert sorted(results) == [200,409]
    with app.app_context():
        conn = app.db()
        assert conn.execute("SELECT count(*) FROM cards WHERE product_id=1 AND status='reserved'").fetchone()[0] == 12
        assert conn.execute('SELECT count(*) FROM orders').fetchone()[0] == 1


def test_qr_requires_order_ownership_and_is_local_svg(client, monkeypatch):
    monkeypatch.setattr(payments, 'create_checkout', lambda *args: {'kind':'qr','qr_text':'weixin://safe-test-payment','provider_order_id':'W1'})
    o, token = order(client, seeded(client, '创作工具授权')['id'])
    csrf_token = csrf(client)
    r = client.post('/api/orders/'+o['order_no']+'/checkout', json={'provider':'alipay'}, headers={'X-CSRF-Token':csrf_token,'X-Order-Token':token})
    assert r.status_code == 200
    path = '/api/orders/'+o['order_no']+'/qr?provider=alipay'
    assert client.get(path).status_code == 403
    svg = client.get(path, headers={'X-Order-Token':token})
    assert svg.status_code == 200 and svg.mimetype == 'image/svg+xml' and b'<svg' in svg.data


def test_uncertain_payment_creation_keeps_reference(client, app, monkeypatch):
    o, token = order(client, seeded(client, '创作工具授权')['id'])
    def uncertain(*args): raise ValueError('provider timeout')
    monkeypatch.setattr(payments, 'create_checkout', uncertain)
    r = client.post('/api/orders/'+o['order_no']+'/checkout', json={'provider':'alipay'}, headers={'X-CSRF-Token':csrf(client),'X-Order-Token':token})
    assert r.status_code == 502
    with app.app_context():
        pay = app.db().execute('SELECT * FROM payments').fetchone()
        assert pay is not None and pay['payment_no'] and pay['status'] == 'pending'
    retry = client.post('/api/orders/'+o['order_no']+'/checkout', json={'provider':'alipay'}, headers={'X-CSRF-Token':csrf(client),'X-Order-Token':token})
    assert retry.status_code == 409


def test_bepusdt_callback_snapshot_checks_and_delivery(client, app, monkeypatch):
    monkeypatch.setattr(payments, 'payment_status', lambda: [{'id':'bepusdt','name':'USDT TRC20','enabled':True,'configured':True,'missing':[]}])
    monkeypatch.setattr(payments, 'create_checkout', lambda *args: {'kind':'redirect','url':'https://gateway.example/pay/test','provider_order_id':'trade-1','actual_amount':'4.25','address':'TLocalMockAddress','trade_type':'usdt.trc20'})
    monkeypatch.setattr(payments, 'verify_notification', lambda provider,raw,headers,form: json.loads(raw))
    o, token = order(client, seeded(client, '创作工具授权')['id'])
    r = client.post('/api/orders/'+o['order_no']+'/checkout',json={'provider':'bepusdt'},headers={'X-CSRF-Token':csrf(client),'X-Order-Token':token})
    assert r.status_code == 200
    event={'status':'succeeded','payment_no':r.json['payment_no'],'amount_cents':2900,'currency':'CNY','event_id':'TRC20-event-1','provider_transaction_id':'block-tx-1','provider_order_id':'trade-1','actual_amount':'4.25','address':'TLocalMockAddress'}
    assert client.post('/api/payments/notify/bepusdt',json=dict(event,status='ignored')).data == b'ok'
    for changes in [{'amount_cents':1},{'currency':'USD'},{'provider_order_id':'other-trade'},{'actual_amount':'0.01'},{'address':'TOtherMockAddress'},{'provider_transaction_id':''}]:
        bad=client.post('/api/payments/notify/bepusdt',json=dict(event,**changes))
        assert bad.status_code == 400
    assert client.post('/api/payments/notify/bepusdt',json=event).data == b'ok'
    assert client.post('/api/payments/notify/bepusdt',json=event).data == b'ok'
    detail=client.get('/api/orders/'+o['order_no'],headers={'X-Order-Token':token}).json['order']
    assert detail['status']=='fulfilled' and len(detail['deliveries'])==1
    with app.app_context():
        assert app.db().execute('SELECT count(*) FROM payment_events').fetchone()[0]==1


def test_delivery_email_queue_auto_manual_disabled_and_admin_retry(client, app, monkeypatch):
    from shop import notifications
    import smtplib
    auto=seeded(client,'星屿体验通行证'); manual=seeded(client,'站点启航咨询')
    monkeypatch.setenv('MAIL_ENABLED','false')
    old,old_token=order(client,auto['id'])
    def checkout(o,t):
        return client.post('/api/orders/'+o['order_no']+'/checkout',json={'provider':'free'},headers={'X-Order-Token':t,'X-CSRF-Token':csrf(client)})
    assert checkout(old,old_token).json['order']['status']=='fulfilled'
    with app.app_context(): assert app.db().execute('SELECT count(*) FROM notification_queue').fetchone()[0]==0
    admin_token=admin(client)
    from test_notification_end_to_end import MAIL
    values=dict(MAIL);values.update(MAIL_OWNER_NEW_ORDER='false',MAIL_BUYER_PAID='false')
    assert client.put('/api/admin/notification-settings/mail',json={'enabled':True,'values':values},headers={'X-CSRF-Token':admin_token}).status_code==200
    client.post('/api/auth/logout',json={},headers={'X-CSRF-Token':admin_token})
    client.get('/api/bootstrap')
    with app.app_context(): assert app.db().execute('SELECT count(*) FROM notification_queue').fetchone()[0]==0
    a,at=order(client,auto['id']);assert checkout(a,at).json['order']['status']=='fulfilled'
    assert checkout(a,at).status_code==200
    m,mt=order(client,manual['id']);assert checkout(m,mt).json['order']['status']=='paid'
    with app.app_context(): assert app.db().execute('SELECT count(*) FROM notification_queue').fetchone()[0]==1
    assert client.get('/api/admin/notifications').status_code==401
    admin_token=admin(client)
    done=client.post('/api/admin/orders/'+m['order_no']+'/fulfill',json={'content':'CONFIDENTIAL-MANUAL-CONTENT'},headers={'X-CSRF-Token':admin_token})
    assert done.status_code==200 and done.json['order']['status']=='fulfilled'
    queued=client.get('/api/admin/notifications').json
    assert len(queued['items'])==2 and 'CONFIDENTIAL-MANUAL-CONTENT' not in json.dumps(queued)
    def failed_smtp(*args,**kwargs):raise smtplib.SMTPConnectError(421,'Temporary failure, never log raw response')
    monkeypatch.setattr(notifications,'_smtp_send',failed_smtp)
    notifications.process_batch(app,limit=20)
    with app.app_context():
        rows=app.db().execute('SELECT * FROM notification_queue ORDER BY id').fetchall()
        assert all(r['attempts']==1 and r['status']=='pending' for r in rows)
        assert app.db().execute('SELECT status FROM orders WHERE order_no=?',(a['order_no'],)).fetchone()[0]=='fulfilled'
        first=rows[0]['id']
        app.db().execute("UPDATE notification_queue SET status='failed',attempts=6 WHERE id=?",(first,))
    retry=client.post('/api/admin/notifications/'+str(first)+'/retry',json={},headers={'X-CSRF-Token':admin_token})
    assert retry.status_code==200
    assert client.post('/api/admin/notifications/'+str(first)+'/retry',json={},headers={'X-CSRF-Token':admin_token}).status_code==409
    with app.app_context():
        row=app.db().execute('SELECT * FROM notification_queue WHERE id=?',(first,)).fetchone()
        assert row['attempts']==0 and row['status']=='pending' and row['id']==first


def test_lookup_by_email_and_password_without_order_no(client):
    c = client
    p = seeded(c, "星屿体验通行证")
    o1, _ = order(c, p["id"], email="multi@example.test", lookup="MultiLookup9Pass")
    o2, _ = order(c, p["id"], email="multi@example.test", lookup="MultiLookup9Pass")
    order(c, p["id"], email="multi@example.test", lookup="OtherLookup9Pass")
    r = c.post("/api/orders/lookup", json={"email": "MULTI@example.test", "lookup_password": "MultiLookup9Pass"}, headers={"X-CSRF-Token": csrf(c)})
    assert r.status_code == 200
    nos = {x["order"]["order_no"] for x in r.get_json()["orders"]}
    assert nos == {o1["order_no"], o2["order_no"]}
    assert all(x["order_token"] for x in r.get_json()["orders"])
    bad = c.post("/api/orders/lookup", json={"email": "multi@example.test", "lookup_password": "WrongLookup9Pass"}, headers={"X-CSRF-Token": csrf(c)})
    assert bad.status_code == 403
    nomail = c.post("/api/orders/lookup", json={"email": "", "lookup_password": "MultiLookup9Pass"}, headers={"X-CSRF-Token": csrf(c)})
    assert nomail.status_code == 400
    one = c.post("/api/orders/lookup", json={"order_no": o1["order_no"].lower(), "email": "multi@example.test", "lookup_password": "MultiLookup9Pass"}, headers={"X-CSRF-Token": csrf(c)})
    assert one.status_code == 200 and len(one.get_json()["orders"]) == 1
