import json
from unittest.mock import Mock
from test_business_config import app,client,login
from shop import notifications,payments,notification_transport

MAIL={'SMTP_HOST':'smtp.example.test','SMTP_PORT':'587','SMTP_USERNAME':'test-only-user','SMTP_PASSWORD':'test-only-password','SMTP_SECURITY':'starttls','MAIL_FROM':'shop@example.test','MAIL_OWNER_TO':'owner@example.test','SMTP_TIMEOUT':'10','MAIL_OWNER_NEW_ORDER':'true','MAIL_BUYER_PAID':'true','MAIL_BUYER_FULFILLED':'true','MAIL_INCLUDE_DELIVERY':'false'}
TG={'TELEGRAM_BOT_TOKEN':'123456:abcdefghijklmnopqrstuvwxyz','TELEGRAM_CHAT_ID':'-1001234567890','TELEGRAM_NEW_ORDER':'true'}

class Response:
    status_code=200
    def __init__(self,payload):self.payload=payload
    def iter_content(self,*a,**k):yield json.dumps(self.payload).encode()
    def close(self):pass


def setup_order(client,app):
    token=login(client);h={'X-CSRF-Token':token}
    for group,values in [('mail',MAIL),('telegram',TG)]:
        assert client.put('/api/admin/notification-settings/'+group,json={'enabled':True,'values':values},headers=h).status_code==200
    p=client.post('/api/admin/products',json={'name':'隔离测试商品','price_cents':1234,'delivery_type':'manual','stock':2,'active':True},headers=h).json['product']
    r=client.post('/api/orders',json={'email':'buyer@example.test','lookup_password':'LocalLookupOnly123!','items':[{'product_id':p['id'],'quantity':1}]},headers=h)
    assert r.status_code==200
    return h,r.json['order']['order_no']


def test_four_events_from_saved_config_and_callback_idempotence(client,app,monkeypatch):
    h,no=setup_order(client,app)
    with app.app_context():
        conn=app.db();oid=conn.execute('select id from orders where order_no=?',(no,)).fetchone()[0]
        conn.execute("insert into payments(order_id,provider,payment_no,amount_cents,currency,created_at) values(?,?,?,?,?,datetime('now'))",(oid,'alipay','LOCAL-PAYMENT-1',1234,'CNY'))
    event={'status':'succeeded','payment_no':'LOCAL-PAYMENT-1','amount_cents':1234,'currency':'CNY','provider_transaction_id':'LOCAL-TX-1','event_id':'LOCAL-EVENT-1'}
    monkeypatch.setattr(payments,'verify_notification',lambda *a,**k:event)
    assert client.post('/api/payments/notify/alipay',data=b'local mock').status_code==200
    assert client.post('/api/payments/notify/alipay',data=b'local duplicate mock').status_code==200
    assert client.post('/api/admin/orders/'+no+'/fulfill',json={'content':'LOCAL-DELIVERY-SECRET-ONLY'},headers=h).status_code==200
    assert client.post('/api/admin/orders/'+no+'/fulfill',json={'content':'ignored'},headers=h).status_code==409
    with app.app_context():
        assert app.db().execute('select count(*) from notification_queue').fetchone()[0]==4
        assert app.db().execute('select count(*) from delivery_emails').fetchone()[0]==0
    messages=[];tgs=[]
    def smtp(cfg,msg):assert cfg['restricted'];assert cfg['username']==MAIL['SMTP_USERNAME'];messages.append(msg)
    def telegram(session,url,**kwargs):
        assert not session.trust_env and kwargs['allow_redirects'] is False and kwargs['stream']
        assert kwargs['data']['chat_id']==TG['TELEGRAM_CHAT_ID'];tgs.append(kwargs['data']['text']);return Response({'ok':True})
    monkeypatch.setattr(notifications,'_smtp_send',smtp);monkeypatch.setattr(notifications,'_telegram_post',telegram)
    result=notifications.process_batch(app,20);assert result['sent']==4 and result['failed']==0
    assert len(messages)==3 and len(tgs)==1
    assert {str(m['To']) for m in messages}=={'owner@example.test','buyer@example.test'}
    assert len({str(m['Message-ID']) for m in messages})==3
    for text in [m.get_content() for m in messages]+tgs:
        assert '12.34 CNY' in text and '1234 CNY' not in text
        assert 'LOCAL-DELIVERY-SECRET-ONLY' not in text and 'LocalLookupOnly123!' not in text
    assert 'buyer@example.test' not in tgs[0]
    assert notifications.process_batch(app)['claimed']==0
    report=client.get('/api/admin/notifications');assert report.status_code==200 and len(report.json['items'])==4
    for value in [MAIL['SMTP_PASSWORD'],TG['TELEGRAM_BOT_TOKEN'],TG['TELEGRAM_CHAT_ID'],'buyer@example.test','LOCAL-DELIVERY-SECRET-ONLY']:
        assert value not in report.get_data(as_text=True)


def test_pending_disabled_does_not_consume_retries_or_starve_other_group(client,app,monkeypatch):
    h,no=setup_order(client,app)
    assert client.put('/api/admin/notification-settings/mail',json={'enabled':False,'values':{}},headers=h).status_code==200
    monkeypatch.setattr(notifications,'_smtp_send',Mock(side_effect=AssertionError('disabled must not send')))
    monkeypatch.setattr(notifications,'_telegram_post',lambda *a,**k:Response({'ok':True}))
    result=notifications.process_batch(app,20);assert result['sent']==1 and result['waiting']==1
    with app.app_context():
        row=app.db().execute("select status,attempts from notification_queue where channel='mail_owner'").fetchone()
        assert tuple(row)==('pending',0)


def test_telegram_ok_false_retries_without_token_in_logs(client,app,monkeypatch,caplog):
    h,no=setup_order(client,app)
    assert client.put('/api/admin/notification-settings/mail',json={'enabled':False},headers=h).status_code==200
    monkeypatch.setattr(notifications,'_telegram_post',lambda *a,**k:Response({'ok':False,'description':'do not expose '+TG['TELEGRAM_BOT_TOKEN']}))
    result=notifications.process_batch(app,20);assert result['failed']==1 and result['sent']==0
    with app.app_context():
        row=app.db().execute("select status,attempts,last_error from notification_queue where channel='telegram'").fetchone()
        assert tuple(row)==('pending',1,'send_error')
    assert TG['TELEGRAM_BOT_TOKEN'] not in caplog.text


def test_smtp_pin_uses_checked_address_and_tls_original_name(monkeypatch):
    monkeypatch.setattr(notification_transport,'public_addresses',lambda *a:['8.8.8.8'])
    captured=[];sock=object()
    monkeypatch.setattr(notification_transport.socket,'create_connection',lambda target,*a,**k:(captured.append(target) or sock))
    assert notification_transport._public_socket('smtp.example.test',587,10) is sock
    assert captured==[('8.8.8.8',587)]
