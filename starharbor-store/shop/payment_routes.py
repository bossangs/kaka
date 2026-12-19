"""Feature route registration."""
from flask import request, session, g, render_template, jsonify, Response
from werkzeug.security import check_password_hash, generate_password_hash
import csv, io, json, hashlib, hmac, os, re, secrets, sqlite3, time
from datetime import datetime, timezone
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
    fulfill_auto = services.namespace["fulfill_auto"]
    apply_event = services.namespace["apply_event"]
    def checkout(no):
        row = order_by_no(no); authorize_order(row)
        provider = body().get('provider')
        if row['status'] in ('paid', 'fulfilled'):
            return success(order=order_view(row, True), checkout={'kind': 'free' if row['total_cents'] == 0 else 'completed'})
        if row['status'] != 'pending': fail('订单不可支付', 409)
        if provider == 'free':
            if row['total_cents'] != 0: fail('非零订单不可免费结账')
            with transaction() as conn:
                fresh = conn.execute('SELECT * FROM orders WHERE id=?', (row['id'],)).fetchone()
                if fresh['status'] == 'pending': fulfill_auto(conn, fresh)
            return success(order=order_view(order_by_no(no), True), checkout={'kind': 'free'})
        if row['total_cents'] == 0:
            fail('零元订单请使用free结账，不调用支付网关', 400)
        status = next((item for item in payments.payment_status() if item['id'] == provider), None)
        if not status or not status['enabled'] or not status['configured']: fail('支付渠道未配置或未启用', 503)
        with transaction() as conn:
            row = conn.execute('SELECT * FROM orders WHERE id=?', (row['id'],)).fetchone()
            if row['status'] in ('paid','fulfilled'):
                return success(order=order_view(row, True), checkout={'kind':'completed'})
            if row['status'] != 'pending' or row['expires_at'] <= utc(): fail('订单不可支付',409)
            pay = conn.execute('SELECT * FROM payments WHERE order_id=? AND provider=?', (row['id'], provider)).fetchone()
            if pay and pay['checkout_json']:
                return success(checkout=json.loads(pay['checkout_json']), payment_no=pay['payment_no'])
            if pay: fail('支付创建结果尚未确认，请先查单或让管理员核对，不要重复付款', 409)
            amount, currency = payments.quote(provider, row['total_cents'])
            payment_no = 'SP' + secrets.token_hex(12).upper()
            conn.execute('INSERT INTO payments(order_id,provider,payment_no,amount_cents,currency,created_at) VALUES(?,?,?,?,?,?)', (row['id'], provider, payment_no, amount, currency, utc()))
        pay = dict(db().execute('SELECT * FROM payments WHERE payment_no=?', (payment_no,)).fetchone())
        try:
            result = payments.create_checkout(provider, pay, dict(row), app.config['PUBLIC_BASE_URL'])
        except (ValueError, RuntimeError) as exc:
            fail('支付创建结果不确定，请先查单或由管理员核对，不要重复付款', 502)
        db().execute('UPDATE payments SET provider_order_id=?,checkout_json=? WHERE payment_no=?', (result.get('provider_order_id'), json.dumps(result), payment_no))
        return success(checkout=result, payment_no=payment_no)
    app.add_url_rule('/api/orders/<no>/checkout', 'checkout', checkout, methods=['POST'])
    app.add_url_rule('/api/v1/orders/<no>/checkout', 'external_checkout', checkout, methods=['POST'])

    @app.get('/api/orders/<no>/qr')
    def payment_qr(no):
        import qrcode
        import qrcode.image.svg
        row = order_by_no(no); authorize_order(row)
        pay = db().execute('SELECT checkout_json FROM payments WHERE order_id=? AND provider=?', (row['id'], request.args.get('provider'))).fetchone()
        checkout_data = json.loads(pay['checkout_json']) if pay and pay['checkout_json'] else {}
        if checkout_data.get('kind') != 'qr' or not checkout_data.get('qr_text'):
            fail('支付二维码尚未生成', 404)
        image = qrcode.make(checkout_data['qr_text'], image_factory=qrcode.image.svg.SvgPathImage, border=4)
        stream = io.BytesIO(); image.save(stream)
        return Response(stream.getvalue(), mimetype='image/svg+xml')

    @app.post('/api/payments/notify/<provider>')
    def notification(provider):
        if provider not in ('alipay', 'wechat', 'paypal', 'bepusdt'): fail('未知支付渠道', 404)
        try:
            event = payments.verify_notification(provider, request.get_data(cache=True), dict(request.headers), request.form.to_dict())
            apply_event(provider, event)
        except (ValueError, RuntimeError, KeyError, TypeError, AttributeError):
            fail('支付通知验签失败', 400)
        if provider == 'alipay': return Response('success', mimetype='text/plain')
        if provider == 'wechat': return jsonify(code='SUCCESS', message='成功')
        if provider == 'bepusdt': return Response('ok', mimetype='text/plain')
        return success()

    @app.route('/api/payments/notify/epay', methods=['GET', 'POST'])
    def epay_notification():
        from . import epay
        params = request.args.to_dict() if request.method == 'GET' else (request.form.to_dict() or request.args.to_dict())
        try:
            event = epay.verify_notification(params)
        except (ValueError, RuntimeError, KeyError, TypeError):
            return Response('fail', status=400, mimetype='text/plain')
        pay = db().execute("SELECT provider FROM payments WHERE payment_no=? AND substr(provider,1,5)='epay_'", (event['payment_no'],)).fetchone()
        if not pay: return Response('fail', status=404, mimetype='text/plain')
        if event['status'] == 'succeeded':
            apply_event(pay['provider'], event)
        return Response('success', mimetype='text/plain')

    @app.post('/api/payments/paypal/return')
    def paypal_return():
        data = body()
        pay = db().execute("SELECT * FROM payments WHERE payment_no=? AND provider='paypal'", (data.get('payment_no'),)).fetchone()
        if not pay: fail('支付单不存在', 404)
        row = db().execute('SELECT * FROM orders WHERE id=?', (pay['order_id'],)).fetchone(); authorize_order(row)
        if not data.get('token') or data['token'] != pay['provider_order_id']: fail('PayPal订单不匹配', 403)
        if pay['status'] != 'succeeded':
            try: event = payments.capture_paypal(dict(pay), data['token'])
            except (ValueError, RuntimeError): fail('PayPal捕获未成功，请查询订单', 502)
            apply_event('paypal', event)
        return success(order=order_view(order_by_no(row['order_no']), True))
    # Payment routes consume the stable order/payment service entry points.
    services.namespace.update(ns_payment_routes=True)
