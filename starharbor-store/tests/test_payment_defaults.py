"""支付配置：官方接口地址内置默认值（正式/沙箱自动切换、可选覆盖）+ 回调地址按站点地址自动生成（只读）。网络全部 mock。"""
import pytest

from shop import payment_config, payments
from tests.test_payment_config import admin, pem
from shop import create_app


@pytest.fixture
def app(tmp_path):
    return create_app({'TESTING': True, 'SECRET_KEY': 'P' * 40, 'DATABASE': str(tmp_path / 'store.db'), 'PUBLIC_BASE_URL': 'https://shop.example.com',
                       'ADMIN_EMAIL': 'admin@example.test', 'ADMIN_PASSWORD': 'StrongAdminPass9'})


@pytest.fixture
def client(app): return app.test_client()


def channel(r, cid): return next(c for c in r.json['channels'] if c['id'] == cid)
def field(ch, key): return next(f for f in ch['fields'] if f['key'] == key)


def test_official_defaults_and_generated_callbacks(client):
    token = admin(client)
    r = client.get('/api/admin/payment-settings')
    assert r.status_code == 200 and r.json['callback_warning'] == '' and r.json['public_base_url'] == 'https://shop.example.com'
    ali, wx, pp, bep, ep = (channel(r, x) for x in ('alipay', 'wechat', 'paypal', 'bepusdt', 'epay'))
    assert field(ali, 'ALIPAY_ENDPOINT')['default'] == 'https://openapi.alipay.com/gateway.do' and field(ali, 'ALIPAY_ENDPOINT')['required'] is False
    assert field(wx, 'WECHAT_ENDPOINT')['default'] == 'https://api.mch.weixin.qq.com' and field(wx, 'WECHAT_ENDPOINT')['required'] is False
    assert field(pp, 'PAYPAL_API_BASE')['default'] == 'https://api-m.paypal.com' and field(pp, 'PAYPAL_API_BASE')['required'] is False
    # gateways that differ per provider keep an input with an example placeholder and no default
    assert 'default' not in field(bep, 'BEPUSDT_API_URL') and field(bep, 'BEPUSDT_API_URL')['placeholder'].startswith('https://')
    assert 'default' not in field(ep, 'EPAY_GATEWAY') and field(ep, 'EPAY_GATEWAY')['required'] is True
    urls = {c['id']: [x['url'] for x in c['callbacks']] for c in r.json['channels']}
    assert urls['alipay'] == ['https://shop.example.com/api/payments/notify/alipay']
    assert urls['wechat'] == ['https://shop.example.com/api/payments/notify/wechat']
    assert urls['paypal'][0] == 'https://shop.example.com/api/payments/notify/paypal' and urls['paypal'][2] == 'https://shop.example.com/?payment_cancelled=1'
    assert urls['bepusdt'][0].endswith('/api/payments/notify/bepusdt') and urls['epay'][0].endswith('/api/payments/notify/epay')
    # sandbox switches flip the defaults
    client.put('/api/admin/payment-settings/alipay', json={'enabled': False, 'values': {'ALIPAY_SANDBOX': 'true'}, 'clear_secrets': []}, headers={'X-CSRF-Token': token})
    r = client.put('/api/admin/payment-settings/paypal', json={'enabled': False, 'values': {'PAYPAL_SANDBOX': 'true'}, 'clear_secrets': []}, headers={'X-CSRF-Token': token})
    assert field(channel(r, 'paypal'), 'PAYPAL_API_BASE')['default'] == 'https://api-m.sandbox.paypal.com'
    assert field(channel(r, 'alipay'), 'ALIPAY_ENDPOINT')['default'] == 'https://openapi-sandbox.dl.alipaydev.com/gateway.do'


def test_channels_enable_without_typing_any_endpoint(client):
    token = admin(client); private, public = pem()
    r = client.put('/api/admin/payment-settings/alipay', json={'enabled': True, 'values': {'ALIPAY_APP_ID': 'a', 'ALIPAY_PRIVATE_KEY': private, 'ALIPAY_PUBLIC_KEY': public}, 'clear_secrets': []}, headers={'X-CSRF-Token': token})
    assert r.status_code == 200 and channel(r, 'alipay')['enabled'] is True, r.json
    r = client.put('/api/admin/payment-settings/paypal', json={'enabled': True, 'values': {'PAYPAL_CLIENT_ID': 'c', 'PAYPAL_CLIENT_SECRET': 's', 'PAYPAL_WEBHOOK_ID': 'w', 'PAYPAL_CNY_PER_USD': '7.2'}, 'clear_secrets': []}, headers={'X-CSRF-Token': token})
    assert r.status_code == 200 and channel(r, 'paypal')['enabled'] is True, r.json
    # overrides stay restricted to official hosts and must match the sandbox switch
    bad = client.put('/api/admin/payment-settings/alipay', json={'enabled': True, 'values': {'ALIPAY_ENDPOINT': 'https://evil.example.com/gateway.do'}, 'clear_secrets': []}, headers={'X-CSRF-Token': token})
    assert bad.status_code == 400
    bad = client.put('/api/admin/payment-settings/alipay', json={'enabled': True, 'values': {'ALIPAY_ENDPOINT': 'https://openapi-sandbox.dl.alipaydev.com/gateway.do'}, 'clear_secrets': []}, headers={'X-CSRF-Token': token})
    assert bad.status_code == 400 and '沙箱' in bad.json['error']
    ok = client.put('/api/admin/payment-settings/wechat', json={'enabled': False, 'values': {'WECHAT_ENDPOINT': 'https://api2.mch.weixin.qq.com'}, 'clear_secrets': []}, headers={'X-CSRF-Token': token})
    assert ok.status_code == 200


def test_effective_endpoint_helpers():
    assert payment_config.alipay_gateway('', False) == 'https://openapi.alipay.com/gateway.do'
    assert payment_config.alipay_gateway('', True) == 'https://openapi-sandbox.dl.alipaydev.com/gateway.do'
    assert payment_config.alipay_gateway('https://openapi.alipay.com', False) == 'https://openapi.alipay.com/gateway.do'
    assert payment_config.wechat_native_url('') == 'https://api.mch.weixin.qq.com/v3/pay/transactions/native'
    assert payment_config.wechat_native_url('https://api.mch.weixin.qq.com') == 'https://api.mch.weixin.qq.com/v3/pay/transactions/native'
    assert payment_config.wechat_native_url('https://api2.mch.weixin.qq.com/v3/pay/transactions/native') == 'https://api2.mch.weixin.qq.com/v3/pay/transactions/native'
    assert payment_config.paypal_api('', True) == 'https://api-m.sandbox.paypal.com' and payment_config.paypal_api('', False) == 'https://api-m.paypal.com'


def test_checkout_uses_builtin_endpoints(monkeypatch):
    """Outside Flask the adapters read the environment: no endpoint variables set -> official URLs are called."""
    import uuid
    for k in ('ALIPAY_ENDPOINT', 'WECHAT_ENDPOINT', 'PAYPAL_API_BASE', 'ALIPAY_SANDBOX', 'PAYPAL_SANDBOX'): monkeypatch.delenv(k, raising=False)
    private, public = pem()
    monkeypatch.setenv('WECHAT_ENABLED', 'true'); monkeypatch.setenv('WECHAT_APPID', 'wx'); monkeypatch.setenv('WECHAT_MCHID', 'm'); monkeypatch.setenv('WECHAT_SERIAL_NO', 's')
    monkeypatch.setenv('WECHAT_PRIVATE_KEY', private)
    seen = []

    class R:
        status_code = 200
        def __init__(self, body): self.body = body
        def json(self): return self.body
        def raise_for_status(self): pass
        text = ''
        headers = {}
    def fake_post(url, **kw):
        seen.append(url)
        if url.endswith('/oauth2/token'): return R({'access_token': 't'})
        if url.endswith('/v2/checkout/orders'): return R({'id': 'O1', 'links': [{'rel': 'approve', 'href': 'https://www.sandbox.paypal.com/x'}]})
        return R({'code_url': 'weixin://x'})
    monkeypatch.setattr(payments.requests, 'post', fake_post)
    pay = {'payment_no': 'P' + uuid.uuid4().hex[:10], 'amount_cents': 100, 'currency': 'CNY'}
    payments._checkout_wechat(pay, {'order_no': 'SH1'}, 'https://shop.example.com')
    assert seen[-1] == 'https://api.mch.weixin.qq.com/v3/pay/transactions/native'
    monkeypatch.setenv('PAYPAL_SANDBOX', 'true'); monkeypatch.setenv('PAYPAL_CLIENT_ID', 'c'); monkeypatch.setenv('PAYPAL_CLIENT_SECRET', 's')
    payments._checkout_paypal({'payment_no': 'P2', 'amount_cents': 100, 'currency': 'USD'}, {'order_no': 'SH2'}, 'https://shop.example.com')
    assert seen[-2] == 'https://api-m.sandbox.paypal.com/v1/oauth2/token' and seen[-1] == 'https://api-m.sandbox.paypal.com/v2/checkout/orders'


def test_http_site_shows_callback_warning(tmp_path):
    app = create_app({'TESTING': True, 'SECRET_KEY': 'Q' * 40, 'DATABASE': str(tmp_path / 's.db'), 'PUBLIC_BASE_URL': 'http://127.0.0.1:8080',
                      'ADMIN_EMAIL': 'admin@example.test', 'ADMIN_PASSWORD': 'StrongAdminPass9'})
    c = app.test_client(); admin(c)
    r = c.get('/api/admin/payment-settings')
    assert 'HTTPS' in r.json['callback_warning']
    assert channel(r, 'alipay')['callbacks'][0]['url'] == 'http://127.0.0.1:8080/api/payments/notify/alipay'
