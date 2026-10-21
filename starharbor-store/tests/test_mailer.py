import os
import sqlite3
from email import policy
from email.parser import BytesParser
from flask import Flask

from shop import mailer


def _db(tmp_path):
    conn = sqlite3.connect(tmp_path / "mail.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
      CREATE TABLE orders(id INTEGER PRIMARY KEY, order_no TEXT, email TEXT);
      CREATE TABLE deliveries(id INTEGER PRIMARY KEY, order_id INTEGER, product_name TEXT, content_enc TEXT, delivery_type TEXT);
      CREATE TABLE delivery_emails(id INTEGER PRIMARY KEY, delivery_id INTEGER UNIQUE, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL DEFAULT 0, lease_until INTEGER NOT NULL DEFAULT 0, message_id TEXT NOT NULL UNIQUE, last_error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, sent_at TEXT);
    """)
    conn.execute("INSERT INTO orders VALUES (1,'SH-1','buyer@example.test')")
    conn.execute("INSERT INTO deliveries VALUES (1,1,'Demo product','CARD-SECRET','auto')")
    return conn


def _app(conn):
    app = Flask(__name__)
    app.config.update(SECRET_KEY="S" * 40, PUBLIC_BASE_URL="https://shop.example")
    app.db = lambda: conn
    app.extensions["delivery_mail"] = {"decrypt": lambda value: value, "shop_info": lambda: {"name": "Shop"}}
    return app


def test_disabled_enqueue_is_noop(monkeypatch, tmp_path):
    monkeypatch.setenv("MAIL_ENABLED", "false")
    conn = _db(tmp_path)
    assert mailer.enqueue(conn, 1) is False
    assert conn.execute("SELECT count(*) FROM delivery_emails").fetchone()[0] == 0


def test_secure_send_default_omits_delivery(monkeypatch, tmp_path):
    monkeypatch.setenv("MAIL_ENABLED", "true")
    monkeypatch.setenv("APP_SECRET_KEY", "S" * 40)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("MAIL_FROM", "shop@example.test")
    monkeypatch.setenv("SMTP_SECURITY", "ssl")
    monkeypatch.delenv("MAIL_INCLUDE_DELIVERY", raising=False)
    conn = _db(tmp_path)
    mailer.enqueue(conn, 1)
    captured = []
    class FakeSMTP:
        def __init__(self, *args, **kwargs): self.args, self.kwargs = args, kwargs
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def send_message(self, msg): captured.append(msg)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(mailer.ssl, "create_default_context", lambda: object())
    result = mailer.process_batch(_app(conn), 1)
    assert result["sent"] == 1
    assert conn.execute("SELECT status FROM delivery_emails").fetchone()[0] == "sent"
    text = captured[0].get_content()
    assert "Demo product" in text and "CARD-SECRET" not in text
    assert captured[0]["Message-ID"].endswith("-1@starharbor.invalid>")


def test_enqueue_is_idempotent_and_retries(monkeypatch, tmp_path):
    monkeypatch.setenv("MAIL_ENABLED", "true")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_ALLOW_LOCAL_PLAINTEXT", "true")
    monkeypatch.setenv("SMTP_SECURITY", "plain")
    monkeypatch.setenv("MAIL_FROM", "shop@example.test")
    conn = _db(tmp_path)
    assert mailer.enqueue(conn, 1) is True and mailer.enqueue(conn, 1) is True
    assert conn.execute("SELECT count(*) FROM delivery_emails").fetchone()[0] == 1
    class Broken:
        def __init__(self, *a, **k): raise TimeoutError()
    monkeypatch.setattr(mailer.smtplib, "SMTP", Broken)
    for _ in range(6):
        conn.execute("UPDATE delivery_emails SET next_attempt=0, lease_until=0")
        mailer.process_batch(_app(conn), 1)
    row = conn.execute("SELECT status,attempts,last_error FROM delivery_emails").fetchone()
    assert tuple(row) == ("failed", 6, "timeout")


def _config(monkeypatch):
    monkeypatch.setenv('MAIL_ENABLED','true');monkeypatch.setenv('SMTP_HOST','smtp.example.test');monkeypatch.setenv('MAIL_FROM','sender@example.test');monkeypatch.setenv('SMTP_SECURITY','starttls');monkeypatch.setenv('SMTP_USERNAME','testuser');monkeypatch.setenv('SMTP_PASSWORD','private-password');monkeypatch.setenv('MAIL_INCLUDE_DELIVERY','false')


def test_starttls_login_and_multiline_content(monkeypatch,tmp_path):
    _config(monkeypatch);monkeypatch.setenv('MAIL_INCLUDE_DELIVERY','true')
    conn=_db(tmp_path);conn.execute("UPDATE deliveries SET content_enc='CARD-ONE\nCARD-TWO'")
    mailer.enqueue(conn,1);calls=[];captured=[]
    class FakeSMTP:
        def __init__(self,*args,**kwargs):calls.append('connect')
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def starttls(self,context):assert context.check_hostname;calls.append('tls')
        def login(self,*args):calls.append('login')
        def send_message(self,msg):assert not conn.in_transaction;calls.append('send');captured.append(msg)
    monkeypatch.setattr(mailer.smtplib,'SMTP',FakeSMTP)
    result=mailer.process_batch(_app(conn),20)
    assert result['sent']==1 and calls==['connect','tls','login','send']
    assert 'CARD-ONE\nCARD-TWO' in captured[0].get_content()
    assert captured[0]['To']=='buyer@example.test' and '已发货' in captured[0]['Subject']
    assert 'private-password' not in str(mailer.mail_status())


def test_invalid_config_rejects_plain_remote_and_header_injection(monkeypatch,tmp_path):
    _config(monkeypatch);conn=_db(tmp_path);mailer.enqueue(conn,1)
    monkeypatch.setenv('SMTP_SECURITY','plain');monkeypatch.setenv('SMTP_ALLOW_LOCAL_PLAINTEXT','true')
    assert not mailer.mail_status()['configured']
    monkeypatch.setattr(mailer,'_smtp_send',lambda *a: (_ for _ in ()).throw(AssertionError('network must not be touched')))
    assert mailer.process_batch(_app(conn))['claimed']==0
    monkeypatch.setenv('SMTP_SECURITY','starttls');monkeypatch.setenv('MAIL_FROM','sender@example.test\r\nBcc:someone@example.test')
    assert not mailer.mail_status()['configured']
    assert mailer.process_batch(_app(conn))['claimed']==0


def test_backoff_and_exhausted_crash_lease(monkeypatch,tmp_path):
    _config(monkeypatch);conn=_db(tmp_path);mailer.enqueue(conn,1);clock=[1000];calls=[]
    monkeypatch.setattr(mailer.time,'time',lambda:clock[0])
    def broken(*args):calls.append(1);raise TimeoutError('private-response-must-not-be-stored')
    monkeypatch.setattr(mailer,'_smtp_send',broken)
    assert mailer.process_batch(_app(conn),20)['claimed']==1
    row=conn.execute('SELECT * FROM delivery_emails').fetchone()
    assert row['status']=='pending' and row['attempts']==1 and row['next_attempt']==1060
    assert mailer.process_batch(_app(conn),20)['claimed']==0
    clock[0]=1060
    assert mailer.process_batch(_app(conn),20)['claimed']==1
    assert conn.execute('SELECT next_attempt FROM delivery_emails').fetchone()[0]==1180
    conn.execute("UPDATE delivery_emails SET status='sending',attempts=6,lease_until=999")
    assert mailer.process_batch(_app(conn),20)['claimed']==0
    assert conn.execute('SELECT status,last_error FROM delivery_emails').fetchone()[:]==('failed','lease_expired')
    assert len(calls)==2


def test_two_workers_do_not_send_same_active_lease(monkeypatch,tmp_path):
    import threading
    from flask import g
    _config(monkeypatch);conn=_db(tmp_path);mailer.enqueue(conn,1);conn.close()
    app=_app(None)
    def db():
        if 'test_db' not in g:
            g.test_db=sqlite3.connect(tmp_path/'mail.db',isolation_level=None,timeout=2);g.test_db.row_factory=sqlite3.Row
        return g.test_db
    app.db=db
    @app.teardown_appcontext
    def close(_error):
        c=g.pop('test_db',None)
        if c is not None:c.close()
    entered=threading.Event();release=threading.Event();sent=[];results=[]
    def send(cfg,msg):entered.set();assert release.wait(3);sent.append(msg['Message-ID'])
    monkeypatch.setattr(mailer,'_smtp_send',send)
    worker=threading.Thread(target=lambda:results.append(mailer.process_batch(app,1)))
    worker.start();assert entered.wait(3)
    try:assert mailer.process_batch(app,1)['claimed']==0
    finally:release.set();worker.join(5)
    assert not worker.is_alive() and len(sent)==1 and results[0]['sent']==1
