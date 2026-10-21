import base64, json, os, time
from decimal import Decimal
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from shop import payments


def pem_pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private, private.public_key()


def set_wechat(monkeypatch):
    private, public = pem_pair()
    monkeypatch.setenv("WECHAT_ENABLED", "true")
    monkeypatch.setenv("WECHAT_APPID", "wx-test")
    monkeypatch.setenv("WECHAT_MCHID", "mch-test")
    monkeypatch.setenv("WECHAT_SERIAL_NO", "serial")
    monkeypatch.setenv("WECHAT_PRIVATE_KEY", private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
    monkeypatch.setenv("WECHAT_PLATFORM_PUBLIC_KEY", public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    monkeypatch.setenv("WECHAT_API_V3_KEY", "k" * 32)


def test_disabled_and_quote(monkeypatch):
    monkeypatch.delenv("PAYPAL_ENABLED", raising=False)
    assert payments.payment_status()[2]["enabled"] is False
    monkeypatch.setenv("PAYPAL_CNY_PER_USD", "7.20")
    assert payments.quote("paypal", 720) == (100, "USD")
    with pytest.raises(ValueError): payments.quote("paypal", 1)


def test_wechat_valid_and_bad_signature(monkeypatch):
    set_wechat(monkeypatch)
    plain = json.dumps({"appid":"wx-test","mchid":"mch-test","out_trade_no":"P1","transaction_id":"T1","trade_state":"SUCCESS","amount":{"total":720,"currency":"CNY"}}).encode()
    nonce = "n" * 12; aad = "transaction"; key = b"k" * 32
    encrypted = AESGCM(key).encrypt(nonce.encode(), plain, aad.encode())
    body = json.dumps({"id":"EV1","resource":{"nonce":nonce,"associated_data":aad,"ciphertext":base64.b64encode(encrypted).decode()}}).encode()
    ts = str(int(time.time())); sig = payments._load_pem(os.environ["WECHAT_PLATFORM_PUBLIC_KEY"], "key")
    # Sign using the matching private key, then verify through the public API.
    private = serialization.load_pem_private_key(os.environ["WECHAT_PRIVATE_KEY"].encode(), None)
    signature = private.sign(f"{ts}\nnonce\n".encode() + body + b"\n", padding.PKCS1v15(), hashes.SHA256())
    headers = {"Wechatpay-Timestamp":ts,"Wechatpay-Nonce":"nonce","Wechatpay-Signature":base64.b64encode(signature).decode()}
    assert payments.verify_notification("wechat", body, headers, {})["status"] == "succeeded"
    headers["Wechatpay-Signature"] = "bad"
    with pytest.raises(ValueError): payments.verify_notification("wechat", body, headers, {})


def test_wechat_expired(monkeypatch):
    set_wechat(monkeypatch)
    with pytest.raises(ValueError): payments.verify_notification("wechat", b"{}", {"Wechatpay-Timestamp":"1"}, {})


def test_paypal_capture_mock_and_amount_failure(monkeypatch):
    monkeypatch.setenv("PAYPAL_ENABLED", "true"); monkeypatch.setenv("PAYPAL_CLIENT_ID", "id"); monkeypatch.setenv("PAYPAL_CLIENT_SECRET", "secret"); monkeypatch.setenv("PAYPAL_API_BASE", "https://api-m.paypal.com")
    class R:
        def __init__(self, d): self.d=d
        def raise_for_status(self): pass
        def json(self): return self.d
    def post(url, **kwargs):
        if url.endswith("oauth2/token"): return R({"access_token":"tok"})
        return R({"id":"O1","status":"COMPLETED","purchase_units":[{"invoice_id":"P1","payments":{"captures":[{"id":"C1","status":"COMPLETED","amount":{"value":"1.00","currency_code":"USD"}}]}}]})
    with patch.object(payments.requests, "post", side_effect=post):
        event = payments.capture_paypal({"payment_no":"P1","amount_cents":100,"currency":"USD"}, "O1")
    assert event["status"] == "succeeded" and event["amount_cents"] == 100
    with patch.object(payments.requests, "post", side_effect=post):
        with pytest.raises(ValueError): payments.capture_paypal({"payment_no":"P1","amount_cents":101,"currency":"USD"}, "O1")


def test_paypal_webhook_verify_is_network_mocked(monkeypatch):
    monkeypatch.setenv("PAYPAL_ENABLED", "true"); monkeypatch.setenv("PAYPAL_CLIENT_ID", "id"); monkeypatch.setenv("PAYPAL_CLIENT_SECRET", "secret"); monkeypatch.setenv("PAYPAL_API_BASE", "https://api-m.paypal.com"); monkeypatch.setenv("PAYPAL_WEBHOOK_ID", "W")
    class R:
        def __init__(self,d): self.d=d
        def raise_for_status(self): pass
        def json(self): return self.d
    def post(url, **kwargs): return R({"access_token":"tok"}) if url.endswith("oauth2/token") else R({"verification_status":"SUCCESS"})
    body=json.dumps({"id":"E","event_type":"PAYMENT.CAPTURE.COMPLETED","resource":{"id":"C","status":"COMPLETED","invoice_id":"P1","amount":{"value":"1.00","currency_code":"USD"}}}).encode()
    h={"PAYPAL-AUTH-ALGO":"SHA256withRSA","PAYPAL-CERT-URL":"https://api-m.paypal.com/cert","PAYPAL-TRANSMISSION-ID":"t","PAYPAL-TRANSMISSION-SIG":"s","PAYPAL-TRANSMISSION-TIME":"now"}
    with patch.object(payments.requests, "post", side_effect=post):
        event = payments.verify_notification("paypal", body, h, {})
        assert event["status"] == "succeeded" and event["amount_cents"] == 100 and event["payment_no"] == "P1"


def set_alipay(monkeypatch):
    private, public = pem_pair()
    monkeypatch.setenv('ALIPAY_ENABLED', 'true')
    monkeypatch.setenv('ALIPAY_APP_ID', 'app-test')
    monkeypatch.setenv('ALIPAY_PRIVATE_KEY', private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
    monkeypatch.setenv('ALIPAY_PUBLIC_KEY', public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    return private, public


def test_alipay_notification_rsa2_and_identity(monkeypatch):
    private, _ = set_alipay(monkeypatch)
    values = {'app_id':'app-test','notify_id':'N1','out_trade_no':'P1','trade_no':'T1','trade_status':'TRADE_SUCCESS','total_amount':'7.20','sign_type':'RSA2'}
    def sign(data):
        raw='&'.join(f'{k}={data[k]}' for k in sorted(data) if k not in {'sign','sign_type'})
        data['sign']=base64.b64encode(private.sign(raw.encode(),padding.PKCS1v15(),hashes.SHA256())).decode()
    sign(values)
    event=payments.verify_notification('alipay',b'',{},values)
    assert event['amount_cents']==720 and event['payment_no']=='P1'
    values['total_amount']='0.01'
    with pytest.raises(ValueError):payments.verify_notification('alipay',b'',{},values)
    values['app_id']='other';sign(values)
    with pytest.raises(ValueError):payments.verify_notification('alipay',b'',{},values)


def test_alipay_precreate_raw_signature_and_notify_location(monkeypatch):
    import requests
    private, public=set_alipay(monkeypatch)
    # Preserve intentional whitespace and escaped Unicode: re-serialization must fail.
    fragment='{ "code" : "10000", "qr_code" : "https://qr.alipay.com/test", "msg" : "\\u6210\\u529f", "out_trade_no":"P1" }'
    signature=base64.b64encode(private.sign(fragment.encode(),padding.PKCS1v15(),hashes.SHA256())).decode()
    response=requests.Response();response.status_code=200
    response._content=('{"alipay_trade_precreate_response":'+fragment+',"sign":'+json.dumps(signature)+'}').encode()
    def post(url,**kwargs):
        params=kwargs['data']
        assert params['notify_url']=='https://shop.example.com/api/payments/notify/alipay'
        assert 'notify_url' not in json.loads(params['biz_content'])
        canonical='&'.join(f'{k}={params[k]}' for k in sorted(params) if k!='sign')
        public.verify(base64.b64decode(params['sign']),canonical.encode(),padding.PKCS1v15(),hashes.SHA256())
        assert kwargs['allow_redirects'] is False
        return response
    monkeypatch.setattr(payments.requests,'post',post)
    checkout=payments.create_checkout('alipay',{'payment_no':'P1','amount_cents':720,'currency':'CNY'},{'order_no':'O1'},'https://shop.example.com')
    assert checkout['kind']=='qr'
    response._content=response.content.replace(b'10000',b'10001')
    with pytest.raises(ValueError):payments.create_checkout('alipay',{'payment_no':'P1','amount_cents':720,'currency':'CNY'},{'order_no':'O1'},'https://shop.example.com')


def test_wechat_native_authorization_and_cents(monkeypatch):
    set_wechat(monkeypatch)
    class R:
        def raise_for_status(self):pass
        def json(self):return {'code_url':'weixin://test'}
    def post(url,**kwargs):
        auth=kwargs['headers']['Authorization']
        assert 'appid=' not in auth and len(auth.split(','))==5
        assert json.loads(kwargs['data'])['amount']['total']==720
        assert json.loads(kwargs['data'])['notify_url'].endswith('/api/payments/notify/wechat')
        return R()
    monkeypatch.setattr(payments.requests,'post',post)
    assert payments.create_checkout('wechat',{'payment_no':'P1','amount_cents':720,'currency':'CNY'},{'order_no':'O1'},'https://shop.example.com')['kind']=='qr'
    plain=json.dumps({'appid':'wx-test','mchid':'mch-test','out_trade_no':'P1','transaction_id':'T1','trade_state':'SUCCESS','amount':{'total':720,'currency':'CNY'}}).encode()
    nonce='n'*12;aad='transaction';encrypted=AESGCM(b'k'*32).encrypt(nonce.encode(),plain,aad.encode())
    raw=json.dumps({'id':'E1','resource':{'nonce':nonce,'associated_data':aad,'ciphertext':base64.b64encode(encrypted).decode()}}).encode()
    ts=str(int(time.time()));private=serialization.load_pem_private_key(os.environ['WECHAT_PRIVATE_KEY'].encode(),None)
    sig=private.sign(f'{ts}\nnonce\n'.encode()+raw+b'\n',padding.PKCS1v15(),hashes.SHA256())
    headers={'wechatpay-timestamp':ts,'wechatpay-nonce':'nonce','wechatpay-signature':base64.b64encode(sig).decode()}
    assert payments.verify_notification('wechat',raw,headers,{})['amount_cents']==720


@pytest.mark.parametrize('value',['NaN','Infinity','-0.01','1.001','nonsense'])
def test_invalid_decimal_amount_rejected(value):
    with pytest.raises(ValueError):payments._strict_cents(value)


@pytest.mark.parametrize('url,provider',[
    ('https://api-m.paypal.com.evil.example','paypal'),
    ('https://attacker@api-m.paypal.com','paypal'),
    ('https://api-m.paypal.com:8443','paypal'),
    ('http://openapi.alipay.com/gateway.do','alipay'),
    ('https://127.0.0.1/gateway.do','alipay'),
    ('https://evil.example/v3/pay/transactions/native','wechat'),
])
def test_payment_endpoint_allowlist(url,provider):
    with pytest.raises(ValueError):payments._https(url,provider=provider)


@pytest.mark.parametrize('rate',['NaN','Infinity','0','-1','invalid'])
def test_invalid_paypal_rate(monkeypatch,rate):
    monkeypatch.setenv('PAYPAL_CNY_PER_USD',rate)
    with pytest.raises(ValueError):payments.quote('paypal',720)
