"""Feature route registration."""
from flask import request, session, g, render_template, jsonify, Response
from werkzeug.security import check_password_hash, generate_password_hash
import csv, io, json, hashlib, hmac, os, re, secrets, sqlite3, time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from .common import APIError, digest, email, number, password, text, truth, utc
from . import payments

def register(app, services):
    db = services.namespace["db"]
    transaction = services.namespace["transaction"]
    fail = services.namespace["fail"]
    body = services.namespace["body"]
    success = services.namespace["success"]
    current = services.namespace["current"]
    require_user = services.namespace["require_user"]
    require_admin = services.namespace["require_admin"]
    user_view = services.namespace["user_view"]
    shop_info = services.namespace["shop_info"]
    product_view = services.namespace["product_view"]
    order_view = services.namespace["order_view"]
    order_by_no = services.namespace["order_by_no"]
    authorize_order = services.namespace["authorize_order"]
    rate_limit = services.namespace["rate_limit"]
    release_inventory = services.namespace["release_inventory"]
    expire_orders = services.namespace["expire_orders"]
    authenticate_api = services.namespace["authenticate_api"]
    encrypt = services.namespace["encrypt"]
    decrypt = services.namespace["decrypt"]
    payments = __import__("shop.payments", fromlist=["*"])
    def make_order():
        rate_limit('create-order', 30)
        data = body()
        api_key = getattr(g, 'api_key', None)
        reseller = services.namespace['reseller_account_for_key'](api_key) if api_key is not None and 'reseller_account_for_key' in services.namespace else None
        if reseller is not None:
            # 对接商户：按对接价从预存款扣款并立即交付，幂等键 = idempotency_key。
            services.namespace['reseller_check_ip'](reseller)
            items = data.get('items')
            if not isinstance(items, list) or not items or any(not isinstance(i, dict) for i in items): fail('商品明细格式错误')
            lines = [(number(i.get('product_id'), 1), number(i.get('quantity'), 1, 100)) for i in items]
            row, again = services.namespace['reseller_buy'](reseller, lines, text(data.get('idempotency_key', ''), 120), data.get('email') or None, data.get('notes', ''))
            return success(order=order_view(row, True), idempotent=again)
        user = None if api_key else current()
        address = email(data.get('email') or (user['email'] if user else ''))
        lookup = text(data.get('lookup_password', ''), 256)
        if not user and len(lookup) < 8:
            fail('游客查询密码至少8位')
        items = data.get('items')
        if not isinstance(items, list) or not 1 <= len(items) <= 30:
            fail('订单必须包含1至30种商品')
        quantities = {}
        for item in items:
            if not isinstance(item, dict): fail('商品明细格式错误')
            pid, quantity = number(item.get('product_id'), 1), number(item.get('quantity'), 1, 100)
            quantities[pid] = quantities.get(pid, 0) + quantity
            if quantities[pid] > 100: fail('单商品数量超过限制')
        note = text(data.get('notes', ''), 2000)
        idem = text(data.get('idempotency_key', ''), 120)
        if api_key and not idem: fail('外部订单需要idempotency_key')
        fingerprint = digest(json.dumps({'email': address, 'items': sorted(quantities.items()), 'notes': note}, sort_keys=True))
        token = secrets.token_urlsafe(32)
        lookup_hash = generate_password_hash(lookup) if lookup else None
        with transaction() as conn:
            if api_key:
                old = conn.execute('SELECT * FROM api_idempotency WHERE api_key_id=? AND idempotency_key=?', (api_key['id'], idem)).fetchone()
                if old:
                    if old['request_hash'] != fingerprint: fail('相同幂等键不能用于不同订单', 409)
                    row = conn.execute('SELECT * FROM orders WHERE id=?', (old['order_id'],)).fetchone()
                    return success(order=order_view(row, True), idempotent=True)
            lines, total = [], 0
            for pid, quantity in sorted(quantities.items()):
                product = conn.execute('SELECT * FROM products WHERE id=? AND active=1', (pid,)).fetchone()
                if not product or product_view(product)['stock'] < quantity: fail('商品不可用或库存不足', 409)
                lines.append((product, quantity))
                total += product['price_cents'] * quantity
            if total > 100000000: fail('订单总额超过上限')
            no = 'SH' + datetime.now(timezone.utc).strftime('%Y%m%d') + secrets.token_hex(6).upper()
            oid = conn.execute('INSERT INTO orders(order_no,user_id,api_key_id,email,lookup_hash,order_token_hash,status,total_cents,notes,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)', (no, user['id'] if user else None, api_key['id'] if api_key else None, address, lookup_hash, digest(token), 'pending', total, note, utc(), utc(app.config['ORDER_TTL']))).lastrowid
            for product, quantity in lines:
                pid = product['id']
                conn.execute('INSERT INTO order_items(order_id,product_id,name,quantity,unit_cents,delivery_type) VALUES(?,?,?,?,?,?)', (oid, pid, product['name'], quantity, product['price_cents'], product['delivery_type']))
                if product['delivery_type'] == 'auto':
                    cards = conn.execute("SELECT id FROM cards WHERE product_id=? AND status='available' ORDER BY id LIMIT ?", (pid, quantity)).fetchall()
                    for card in cards:
                        conn.execute("UPDATE cards SET status='reserved',order_id=? WHERE id=?", (oid, card['id']))
                else:
                    conn.execute('UPDATE products SET stock=stock-? WHERE id=?', (quantity, pid))
            from .notifications import enqueue_order
            enqueue_order(conn, oid, 'new_order')
            if api_key:
                conn.execute('INSERT INTO api_idempotency VALUES(?,?,?,?,?)', (api_key['id'], idem, fingerprint, oid, utc()))
        row = order_by_no(no)
        return success(order=order_view(row), order_token=token)
    app.add_url_rule('/api/orders', 'create_order', make_order, methods=['POST'])
    app.add_url_rule('/api/v1/orders', 'external_create_order', make_order, methods=['POST'])

    @app.get('/api/orders')
    def my_orders():
        user = require_user()
        return success(items=services.namespace['order_views'](db().execute('SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 200', (user['id'],)), True))

    def get_order(no):
        row = order_by_no(no); authorize_order(row)
        return success(order=order_view(row, True))
    app.add_url_rule('/api/orders/<no>', 'get_order', get_order)
    app.add_url_rule('/api/v1/orders/<no>', 'external_get_order', get_order)

    @app.post('/api/orders/lookup')
    def lookup_order():
        """Guest lookup: email + lookup password; order number optional (narrows to one order)."""
        rate_limit('lookup', 12)
        data = body()
        email = str(data.get('email', '')).strip().lower()
        order_no = str(data.get('order_no', '') or '').strip().upper()
        pwd = data.get('lookup_password', '')
        if not email or not isinstance(pwd, str) or not pwd:
            fail('请填写下单邮箱和查单密码', 400)
        check = services.namespace['check_secret']
        if order_no:
            rows = db().execute('SELECT * FROM orders WHERE order_no=? AND email=?', (order_no, email)).fetchall()
        else:
            # Newest 20 guest orders for this email that have a lookup password; each is checked separately.
            rows = db().execute('SELECT * FROM orders WHERE email=? AND lookup_hash IS NOT NULL ORDER BY id DESC LIMIT 20', (email,)).fetchall()
        matched = [row for row in rows if check(row['lookup_hash'], pwd)]
        if not rows:
            check(None, pwd)  # same work on a miss, so unknown emails are not faster
        if not matched:
            fail('邮箱或查单密码不匹配' if not order_no else '订单号、邮箱或查询密码不匹配', 403)
        results = []
        for row in matched:
            token = secrets.token_urlsafe(32)
            db().execute('UPDATE orders SET order_token_hash=? WHERE id=?', (digest(token), row['id']))
            results.append({'order': order_view(row, True), 'order_token': token})
        db().commit()
        return success(order=results[0]['order'], order_token=results[0]['order_token'], orders=results)

    @app.post('/api/orders/<no>/cancel')
    def cancel_order(no):
        row = order_by_no(no); authorize_order(row)
        with transaction() as conn:
            row = conn.execute('SELECT * FROM orders WHERE id=?', (row['id'],)).fetchone()
            if row['status'] != 'pending': fail('只有未付款订单可以取消', 409)
            release_inventory(conn, row, 'cancelled')
        return success(order=order_view(order_by_no(no)))

    def fulfill_auto(conn, row):
        settle = services.namespace.get('wallet_settle_topup')
        if settle and settle(conn, row): return
        for item in conn.execute("SELECT * FROM order_items WHERE order_id=? AND delivery_type='auto'", (row['id'],)).fetchall():
            cards = conn.execute("SELECT * FROM cards WHERE order_id=? AND product_id=? AND status='reserved' ORDER BY id", (row['id'], item['product_id'])).fetchall()
            if len(cards) != item['quantity']: fail('预留卡密数量异常，拒绝自动交付', 409)
            content = '\n'.join(decrypt(card['code_enc']) for card in cards)
            delivery_id = conn.execute('INSERT INTO deliveries(order_id,product_id,product_name,content_enc,delivery_type,created_at) VALUES(?,?,?,?,?,?)', (row['id'], item['product_id'], item['name'], encrypt(content), 'auto', utc())).lastrowid
            from .mailer import enqueue
            enqueue(conn, delivery_id)
            from .notifications import enqueue_delivery
            enqueue_delivery(conn, delivery_id)
            conn.execute("UPDATE cards SET status='delivered' WHERE order_id=? AND product_id=?", (row['id'], item['product_id']))
        manual = conn.execute("SELECT 1 FROM order_items WHERE order_id=? AND delivery_type='manual'", (row['id'],)).fetchone()
        hook = services.namespace.get('upstream_enqueue')
        if hook: hook(conn, row)
        from .notifications import enqueue_order
        enqueue_order(conn, row['id'], 'paid')
        conn.execute('UPDATE orders SET status=?,paid_at=? WHERE id=?', ('paid' if manual else 'fulfilled', utc(), row['id']))

    def apply_event(provider, event):
        if event.get('status') != 'succeeded': return
        with transaction() as conn:
            pay = conn.execute('SELECT * FROM payments WHERE payment_no=? AND provider=?', (event.get('payment_no'), provider)).fetchone()
            if not pay or event.get('amount_cents') != pay['amount_cents'] or event.get('currency') != pay['currency']:
                fail('支付单、金额或币种不匹配', 400)
            if provider == 'bepusdt':
                cached = json.loads(pay['checkout_json'] or '{}')
                if not cached or cached.get('trade_type') != 'usdt.trc20' or not pay['provider_order_id'] or event.get('provider_order_id') != pay['provider_order_id'] or not cached.get('address') or event.get('address') != cached['address']:
                    fail('USDT网关订单、网络或收款地址不匹配', 400)
                try:
                    actual, expected = Decimal(str(event.get('actual_amount'))), Decimal(str(cached.get('actual_amount')))
                    if not actual.is_finite() or not expected.is_finite() or actual <= 0 or actual != expected:
                        fail('USDT到账数量不匹配', 400)
                except (InvalidOperation, ValueError, TypeError):
                    fail('USDT到账数量格式不合法', 400)
            transaction_id = event.get('provider_transaction_id')
            if not transaction_id:
                fail('支付事件缺少交易号', 400)
            if conn.execute("SELECT 1 FROM payments WHERE provider=? AND provider_transaction_id=? AND id<>? AND status='succeeded'", (provider, str(transaction_id), pay['id'])).fetchone():
                fail('同一支付交易不能用于不同订单', 409)
            event_id = provider + ':' + str(event.get('event_id', ''))
            if not event.get('event_id'): fail('支付事件缺少唯一标识')
            if conn.execute('SELECT 1 FROM payment_events WHERE event_id=?', (event_id,)).fetchone() or pay['status'] == 'succeeded': return
            row = conn.execute('SELECT * FROM orders WHERE id=?', (pay['order_id'],)).fetchone()
            if row['status'] != 'pending' or row['expires_at'] <= utc(): fail('订单已过期或取消，需商户人工对账', 409)
            conn.execute('INSERT INTO payment_events VALUES(?,?,?)', (event_id, pay['payment_no'], utc()))
            conn.execute("UPDATE payments SET status='succeeded',provider_transaction_id=? WHERE id=?", (str(event.get('provider_transaction_id', '')), pay['id']))
            fulfill_auto(conn, row)
    services.namespace.update(fulfill_auto=fulfill_auto, apply_event=apply_event)
