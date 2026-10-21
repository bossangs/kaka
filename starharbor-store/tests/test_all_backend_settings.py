from unittest.mock import Mock
import pytest
from test_business_config import app,client,login
from shop import mailer,business_config,seo


def test_seo_managed_only_by_backend_and_secret_not_echoed(client,app,monkeypatch):
    monkeypatch.setenv('SEO_INDEXING_ENABLED','true');monkeypatch.setenv('INDEXNOW_ENABLED','true');monkeypatch.setenv('INDEXNOW_KEY','forbidden-env-key')
    assert client.get('/api/admin/seo').status_code==401
    token=login(client);h={'X-CSRF-Token':token}
    d=client.get('/api/admin/seo').json['seo'];assert d['enabled']=='0' and d['indexnow']=='0' and not d['indexnow_key_configured']
    r=client.put('/api/admin/seo',json={'enabled':True,'indexnow':True},headers=h);assert r.status_code==400
    secret='Local-IndexNow-Only-1234'
    post=Mock(side_effect=AssertionError('must not use network'));monkeypatch.setattr(seo.requests,'post',post)
    r=client.put('/api/admin/seo',json={'site_title':'测试站点','enabled':True,'indexnow':True,'indexnow_key':secret,'indexnow_endpoint':'https://api.indexnow.org/indexnow'},headers=h)
    assert r.status_code==200 and secret not in r.get_data(as_text=True)
    assert client.get('/api/admin/seo').json['seo']['indexnow_key_configured'] is True
    assert secret not in client.get('/seo-admin').get_data(as_text=True)
    html=client.get('/seo-admin').get_data(as_text=True);assert token in html and 'name="indexnow_key"' in html
    assert client.put('/api/admin/seo',json={'site_description':'仅更新描述','indexnow_key':''},headers=h).status_code==200
    assert client.get('/api/admin/seo').json['seo']['site_title']=='测试站点'
    with app.app_context():
        cipher=app.db().execute("select value from seo_settings where key='indexnow_key_enc'").fetchone()[0]
        assert secret not in cipher
        enabled,key,endpoint=seo._indexnow_config(app,app.db());assert enabled and key==secret
    # Preview is a local calculation even when IndexNow has been configured.
    assert client.post('/api/admin/seo/indexnow',json={'dry_run':True},headers=h).status_code==200
    post.assert_not_called()
    r=client.put('/api/admin/seo',json={'indexnow':False,'clear_indexnow_key':True},headers=h)
    assert r.status_code==200 and not r.json['seo']['indexnow_key_configured']

@pytest.mark.parametrize('data',[{'enabled':'false'},{'indexnow_endpoint':{}},{'indexnow_key':[]},{'clear_indexnow_key':'yes'}])
def test_seo_malformed_settings_are_4xx(client,data):
    token=login(client)
    assert client.put('/api/admin/seo',json=data,headers={'X-CSRF-Token':token}).status_code==400


def test_notification_malformed_and_corrupted_can_disable(client,app):
    token=login(client);h={'X-CSRF-Token':token}
    assert client.put('/api/admin/notification-settings/mail',json={'enabled':False,'values':{},'clear_secrets':[{}]},headers=h).status_code==400
    body={'enabled':True,'values':{'TELEGRAM_BOT_TOKEN':'123456:abcdefghijklmnopqrstuvwxyz','TELEGRAM_CHAT_ID':'-1001234567890','TELEGRAM_NEW_ORDER':'true'}}
    r=client.put('/api/admin/notification-settings/telegram',json=body,headers=h);assert r.status_code==200
    for value in body['values'].values():
        if value!='true':assert value not in r.get_data(as_text=True)
    with app.app_context():app.db().execute("update business_configs set value_enc='corrupt' where key='TELEGRAM_BOT_TOKEN'")
    with app.app_context():assert app.extensions['business_config']['get']('telegram')['__enabled']=='false'
    r=client.put('/api/admin/notification-settings/telegram',json={'enabled':False},headers=h);assert r.status_code==200
    assert client.put('/api/admin/notification-settings/telegram',json=body,headers=h).status_code==200


def test_regular_user_cannot_manage_any_settings(client):
    token=client.get('/api/bootstrap').json['csrf_token'];h={'X-CSRF-Token':token}
    assert client.post('/api/auth/register',json={'email':'ordinary@example.test','password':'OnlyForTests123!'},headers=h).status_code==200
    for url in ['/api/admin/payment-settings','/api/admin/notification-settings','/api/admin/seo','/api/admin/api-keys','/api/admin/notifications']:
        assert client.get(url).status_code==403
    for url in ['/api/admin/notification-settings/mail','/api/admin/notification-settings/telegram','/api/admin/seo']:
        assert client.put(url,json={'enabled':False,'values':{}},headers=h).status_code==403


def test_mail_env_cannot_override_backend_defaults(client,app,monkeypatch):
    monkeypatch.setenv('MAIL_ENABLED','true');monkeypatch.setenv('SMTP_HOST','old.example.test');monkeypatch.setenv('SMTP_PASSWORD','forbidden-old-password')
    with app.app_context():
        assert not mailer.mail_status()['enabled']
        assert mailer._env('SMTP_HOST')=='' and mailer._env('SMTP_PASSWORD')==''
        assert not mailer.enqueue(app.db(),1)
    assert mailer.process_batch(app)['waiting']==1
