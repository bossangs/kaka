import hashlib, json
from unittest.mock import patch
import pytest
from shop import bepusdt

class R:
    def __init__(self, data): self.data = data
    def raise_for_status(self): pass
    def json(self): return self.data

def setup(monkeypatch):
    monkeypatch.setenv('BEPUSDT_ENABLED','true')
    monkeypatch.setenv('BEPUSDT_API_URL','https://gateway.example')
    monkeypatch.setenv('BEPUSDT_API_TOKEN','token')

def test_status_quote_and_disabled(monkeypatch):
    monkeypatch.delenv('BEPUSDT_ENABLED', raising=False)
    assert bepusdt.payment_status()['enabled'] is False
    assert bepusdt.quote(720) == (720, 'CNY')
    with pytest.raises(ValueError): bepusdt.quote(0)

def test_checkout_and_amount_wire(monkeypatch):
    setup(monkeypatch)
    def post(url, **kw):
        body = kw['json']
        assert url.endswith('/api/v1/order/create-transaction')
        assert body['amount'] == 7.2 and body['fiat'] == 'CNY' and body['trade_type'] == 'usdt.trc20'
        assert body['signature'] == hashlib.md5(('amount=7.2&fiat=CNY&name=O1&notify_url=https://shop.example/api/payments/notify/bepusdt&order_id=P1&redirect_url=https://shop.example/?payment_no=P1&timeout=600&trade_type=usdt.trc20' + 'token').encode()).hexdigest()
        return R({'status_code':200,'data':{'order_id':'P1','trade_id':'T1','fiat':'CNY','amount':'7.20','actual_amount':'4.2500','token':'Tfake','payment_url':'https://gateway.example/pay/T1'}})
    with patch.object(bepusdt.requests, 'post', side_effect=post):
        out = bepusdt.create_checkout({'payment_no':'P1','amount_cents':720,'currency':'CNY'}, {'order_no':'O1'}, 'https://shop.example')
    assert out == {'kind':'redirect','url':'https://gateway.example/pay/T1','provider_order_id':'T1','actual_amount':'4.2500','address':'Tfake','trade_type':'usdt.trc20'}

def notification(status=2, **extra):
    p={'trade_id':'T1','order_id':'P1','amount':'7.20','actual_amount':'4.25','token':'Tfake','block_transaction_id':'B1','status':status}
    p.update(extra); p['signature']=bepusdt._sign(p); return json.dumps(p,separators=(',',':')).encode()

def test_notification_success_ignored_and_tamper(monkeypatch):
    setup(monkeypatch)
    raw=notification(2, trade_type='usdt.trc20')
    out=bepusdt.verify_notification(raw, {}, {})
    assert out['status']=='succeeded' and out['amount_cents']==720 and out['address']=='Tfake' and out['trade_type']=='usdt.trc20'
    assert bepusdt.verify_notification(notification(1), {}, {})['status']=='ignored'
    assert bepusdt.verify_notification(notification(3), {}, {})['status']=='ignored'
    bad=json.loads(raw); bad['amount']='7.21'
    with pytest.raises(ValueError): bepusdt.verify_notification(json.dumps(bad).encode(), {}, {})
    bad=json.loads(raw); bad['trade_type']='usdt.erc20'
    with pytest.raises(ValueError): bepusdt.verify_notification(json.dumps(bad).encode(), {}, {})

def test_reject_http_chain_and_reflected_checkout(monkeypatch):
    setup(monkeypatch)
    with pytest.raises(ValueError): bepusdt.create_checkout({'payment_no':'P1','amount_cents':100,'currency':'CNY'}, {'order_no':'O1'}, 'http://shop.example')
    monkeypatch.setenv('BEPUSDT_API_URL','http://gateway.example')
    with pytest.raises(ValueError): bepusdt.create_checkout({'payment_no':'P1','amount_cents':100,'currency':'CNY'}, {'order_no':'O1'}, 'https://shop.example')
    monkeypatch.setenv('BEPUSDT_API_URL','https://gateway.example')
    def post(url, **kw): return R({'status_code':200,'data':{'order_id':'P1','trade_id':'T1','fiat':'CNY','amount':'1','actual_amount':'1','token':'T','payment_url':'https://evil.example/pay'}})
    with patch.object(bepusdt.requests, 'post', side_effect=post), pytest.raises(ValueError):
        bepusdt.create_checkout({'payment_no':'P1','amount_cents':100,'currency':'CNY'}, {'order_no':'O1'}, 'https://shop.example')

def test_timeout_remaining(monkeypatch):
    setup(monkeypatch)
    with pytest.raises(ValueError): bepusdt.create_checkout({'payment_no':'P1','amount_cents':100,'currency':'CNY'}, {'order_no':'O1','expires_at':1}, 'https://shop.example')


@pytest.mark.parametrize('cents,wire',[(1000,'10'),(10000,'100'),(2900,'29'),(2901,'29.01')])
def test_integer_amount_never_loses_zero(cents,wire):
    assert bepusdt._wire_amount(cents)==wire


def test_actual_precision_and_iso_expiry(monkeypatch):
    from datetime import datetime,timedelta,timezone
    assert bepusdt._positive_actual(0.000001)=='0.000001'
    assert bepusdt._positive_actual('4.2500')=='4.2500'
    with pytest.raises(ValueError):bepusdt._positive_actual('0.0000001')
    with pytest.raises(ValueError):bepusdt._positive_actual('NaN')
    expiry=(datetime.now(timezone.utc)+timedelta(seconds=300)).isoformat()
    assert 295<=bepusdt._remaining({'expires_at':expiry})<=300
    assert not bepusdt._same_origin('https://attacker@gateway.example/pay','https://gateway.example')
    assert not bepusdt._same_origin('https://gateway.example:invalid/pay','https://gateway.example')


def test_status_requires_exact_protocol_state(monkeypatch):
    setup(monkeypatch)
    for status in (1,3):
        event=bepusdt.verify_notification(notification(status,block_transaction_id=''),{}, {})
        assert event['status']=='ignored'
    for status in (True,2.9,9):
        with pytest.raises(ValueError):bepusdt.verify_notification(notification(status),{}, {})
