import sqlite3
import pytest
from shop import create_app

@pytest.fixture
def app(tmp_path):
    return create_app({'TESTING': True, 'SECRET_KEY': 'B' * 40, 'DATABASE': str(tmp_path / 'store.db'),
                       'PUBLIC_BASE_URL': 'http://127.0.0.1:8080', 'ADMIN_EMAIL': 'admin@example.test',
                       'ADMIN_PASSWORD': 'StrongAdminPass9'})

@pytest.fixture
def client(app):
    return app.test_client()

def login(client):
    csrf = client.get('/api/bootstrap').json['csrf_token']
    assert client.post('/api/auth/login', json={'email': 'admin@example.test', 'password': 'StrongAdminPass9'},
                       headers={'X-CSRF-Token': csrf}).status_code == 200
    return csrf

def test_auth_and_strict_smtp_validation(client):
    assert client.get('/api/admin/notification-settings').status_code == 401
    csrf = login(client)
    assert client.get('/api/admin/notification-settings').status_code == 200
    payload = {'enabled': True, 'values': {'SMTP_HOST': '127.0.0.1', 'SMTP_PORT': '587'}, 'clear_secrets': []}
    assert client.put('/api/admin/notification-settings/mail', json=payload, headers={'X-CSRF-Token': csrf}).status_code == 400
    payload['values'].update({'SMTP_HOST': 'smtp.example.com', 'SMTP_USERNAME': 'u', 'SMTP_PASSWORD': 'p',
                              'SMTP_SECURITY': 'starttls', 'MAIL_FROM': 'from@example.com',
                              'MAIL_OWNER_TO': 'owner@example.com', 'SMTP_TIMEOUT': '10'})
    assert client.put('/api/admin/notification-settings/mail', json=payload, headers={'X-CSRF-Token': csrf}).status_code == 200

def test_secret_preserve_clear_and_runtime(client, app):
    csrf = login(client)
    values = {'TELEGRAM_BOT_TOKEN': '123456:abcdefghijklmnopqrstuvwxyz', 'TELEGRAM_CHAT_ID': '-1001234567890'}
    r = client.put('/api/admin/notification-settings/telegram', json={'enabled': True, 'values': values, 'clear_secrets': []}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200 and r.json['groups'][1]['enabled'] is True
    stored = sqlite3.connect(app.config['DATABASE']).execute("SELECT value_enc FROM business_configs WHERE key='TELEGRAM_BOT_TOKEN'").fetchone()[0]
    assert values['TELEGRAM_BOT_TOKEN'] not in stored
    r = client.put('/api/admin/notification-settings/telegram', json={'enabled': False, 'values': {'TELEGRAM_BOT_TOKEN': '   '}, 'clear_secrets': []}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200 and r.json['groups'][1]['fields'][0]['configured'] is True
    with app.app_context():
        assert app.extensions['business_config']['get']('telegram')['TELEGRAM_CHAT_ID'] == '-1001234567890'
    r = client.put('/api/admin/notification-settings/telegram', json={'enabled': False, 'values': {}, 'clear_secrets': ['TELEGRAM_BOT_TOKEN']}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200 and r.json['groups'][1]['fields'][0]['configured'] is False

def test_disabled_draft_allows_missing_but_rejects_bad_values(client):
    csrf = login(client)
    r = client.put('/api/admin/notification-settings/telegram', json={'enabled': False, 'values': {'TELEGRAM_CHAT_ID': 'bad'}, 'clear_secrets': []}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 400
    r = client.put('/api/admin/notification-settings/mail', json={'enabled': True, 'values': {}, 'clear_secrets': []}, headers={'X-CSRF-Token': csrf})
    assert r.status_code == 409
