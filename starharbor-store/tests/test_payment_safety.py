import socket
from unittest.mock import Mock
import pytest
from shop import payments, bepusdt, payment_transport, payment_config
from test_payment_config import app, client, admin

@pytest.mark.parametrize('address', ['127.0.0.1','10.0.0.1','169.254.169.254','172.16.1.1','192.168.1.1','::1','fe80::1','224.0.0.1'])
def test_gateway_rejects_nonpublic_dns(monkeypatch, address):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(socket.AF_INET,socket.SOCK_STREAM,6,'',(address,443))])
    with pytest.raises(ValueError): payment_transport.public_addresses('gateway.example.test')

def test_gateway_pins_validated_ip_preserves_tls_host(monkeypatch):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.8.8',443))])
    fake_socket=object(); calls=[]
    def connect(target,*a,**k): calls.append(target); return fake_socket
    monkeypatch.setattr(payment_transport,'create_connection',connect)
    connection=payment_transport.PublicHTTPSConnection('gateway.example.test',port=443)
    assert connection._new_conn() is fake_socket
    assert calls==[('8.8.8.8',443)]
    assert connection.host=='gateway.example.test'

def test_gateway_mixed_dns_is_rejected(monkeypatch):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(2,1,6,'',('8.8.8.8',443)),(2,1,6,'',('127.0.0.1',443))])
    with pytest.raises(ValueError):payment_transport.public_addresses('gateway.example.test')

@pytest.mark.parametrize('url',['https://127.0.0.1','https://169.254.169.254','https://[::1]','https://gateway.example.test:8443','http://gateway.example.test'])
def test_endpoint_private_or_nonhttps_rejected(url):
    with pytest.raises(ValueError):payment_config.validate('BEPUSDT_API_URL',url)

def test_corrupt_config_can_disable_and_replace(client,app):
    token=admin(client); headers={'X-CSRF-Token':token}
    body={'enabled':True,'values':{'BEPUSDT_API_URL':'https://gateway.example.test','BEPUSDT_API_TOKEN':'test-only-token'},'clear_secrets':[]}
    assert client.put('/api/admin/payment-settings/bepusdt',json=body,headers=headers).status_code==200
    with app.app_context():app.db().execute("update payment_configs set value_enc='corrupt' where key='BEPUSDT_API_TOKEN'")
    with app.app_context():assert not bepusdt._enabled()
    r=client.put('/api/admin/payment-settings/bepusdt',json={'enabled':False,'values':{},'clear_secrets':['BEPUSDT_API_TOKEN']},headers=headers)
    assert r.status_code==200
    assert client.put('/api/admin/payment-settings/bepusdt',json=body,headers=headers).status_code==200

def test_config_failure_cannot_fall_back_to_env(app,monkeypatch):
    monkeypatch.setenv('ALIPAY_APP_ID','forbidden-env-app')
    monkeypatch.setenv('BEPUSDT_API_TOKEN','forbidden-env-token')
    monkeypatch.setenv('ALIPAY_ENABLED','true');monkeypatch.setenv('BEPUSDT_ENABLED','true')
    monkeypatch.setattr(payment_config,'_raw_values',Mock(side_effect=RuntimeError('test unavailable')))
    with app.app_context():
        assert payments._env('ALIPAY_APP_ID')==''
        assert bepusdt._env('BEPUSDT_API_TOKEN')==''
        assert not payments._enabled('alipay') and not bepusdt._enabled()
        assert all(not row['enabled'] for row in payments.payment_status())

def test_save_keeps_other_channel_status_and_optional_payload(client):
    token=admin(client);headers={'X-CSRF-Token':token}
    assert client.put('/api/admin/payment-settings/bepusdt',json={'enabled':True,'values':{'BEPUSDT_API_URL':'https://gateway.example.test','BEPUSDT_API_TOKEN':'test-only-token'}},headers=headers).status_code==200
    r=client.put('/api/admin/payment-settings/paypal',json={'enabled':False},headers=headers)
    assert r.status_code==200
    assert next(x for x in r.json['channels'] if x['id']=='bepusdt')['enabled'] is True
    r=client.put('/api/admin/payment-settings/paypal',json={'enabled':False,'clear_secrets':[{}]},headers=headers)
    assert r.status_code==400
