import sqlite3
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from shop import create_app

@pytest.fixture
def app(tmp_path):
    return create_app({'TESTING': True, 'SECRET_KEY': 'T'*40,
        'DATABASE': str(tmp_path/'store.db'), 'PUBLIC_BASE_URL':'http://127.0.0.1:8080',
        'ADMIN_EMAIL':'admin@example.test', 'ADMIN_PASSWORD':'StrongAdminPass9'})

@pytest.fixture
def client(app): return app.test_client()

def csrf(c): return c.get('/api/bootstrap').json['csrf_token']
def admin(c):
    token=csrf(c)
    assert c.post('/api/auth/login', json={'email':'admin@example.test','password':'StrongAdminPass9'}, headers={'X-CSRF-Token':token}).status_code == 200
    return token

def pem():
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    return key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()).decode(), key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode()

def test_permission_and_csrf(client):
    assert client.get('/api/admin/payment-settings').status_code == 401
    token=csrf(client)
    assert client.put('/api/admin/payment-settings/paypal',json={'enabled':False,'values':{},'clear_secrets':[]}).status_code == 403
    admin(client)
    assert client.put('/api/admin/payment-settings/paypal',json={'enabled':False,'values':{},'clear_secrets':[]}).status_code == 403

def test_validation_encryption_secret_preserve_and_clear(client, app):
    token=admin(client); private, public=pem()
    payload={'enabled':False,'values':{'ALIPAY_APP_ID':'app','ALIPAY_PRIVATE_KEY':private,'ALIPAY_PUBLIC_KEY':public,'ALIPAY_ENDPOINT':'https://openapi.alipay.com/gateway.do'},'clear_secrets':[]}
    r=client.put('/api/admin/payment-settings/alipay',json=payload,headers={'X-CSRF-Token':token}); assert r.status_code==200
    stored=sqlite3.connect(app.config['DATABASE']).execute('select value_enc from payment_configs where key="ALIPAY_PRIVATE_KEY"').fetchone()[0]
    assert private not in stored
    r=client.put('/api/admin/payment-settings/alipay',json={'enabled':False,'values':{'ALIPAY_PRIVATE_KEY':'   '},'clear_secrets':[]},headers={'X-CSRF-Token':token}); assert r.status_code==200
    assert r.json['channels'][0]['fields'][1]['configured'] is True
    r=client.put('/api/admin/payment-settings/alipay',json={'enabled':False,'values':{},'clear_secrets':['ALIPAY_PRIVATE_KEY']},headers={'X-CSRF-Token':token}); assert r.status_code==200
    assert r.json['channels'][0]['fields'][1]['configured'] is False
    bad=client.put('/api/admin/payment-settings/alipay',json={'enabled':True,'values':{'ALIPAY_ENDPOINT':'http://127.0.0.1'},'clear_secrets':[]},headers={'X-CSRF-Token':token})
    assert bad.status_code==400

def test_enable_requires_complete_configuration(client):
    token=admin(client)
    r=client.put('/api/admin/payment-settings/bepusdt',json={'enabled':True,'values':{'BEPUSDT_API_TOKEN':'x'},'clear_secrets':[]},headers={'X-CSRF-Token':token})
    assert r.status_code==409
