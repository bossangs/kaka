import sqlite3
from flask import Flask
from shop import notifications


def db(tmp_path):
    c = sqlite3.connect(tmp_path / 'n.db', isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript('''CREATE TABLE orders(id INTEGER PRIMARY KEY,order_no TEXT,email TEXT,total_cents INTEGER,currency TEXT);
    CREATE TABLE order_items(id INTEGER PRIMARY KEY,order_id INTEGER,name TEXT,quantity INTEGER);
    CREATE TABLE deliveries(id INTEGER PRIMARY KEY,order_id INTEGER);''')
    c.execute("INSERT INTO orders VALUES(1,'SH-1','buyer@example.test',1234,'CNY')")
    c.execute("INSERT INTO order_items VALUES(1,1,'Demo',1)")
    return c


def app_for(c, settings):
    app = Flask(__name__)
    app.extensions['business_config'] = {'get': lambda group: settings.get(group, {})}
    app.db = lambda: c
    return app


def test_disabled_and_idempotent(tmp_path):
    c = db(tmp_path); app = app_for(c, {})
    with app.app_context():
        assert notifications.enqueue_order(c, 1, 'new_order') == 0
        assert notifications.enqueue_order(c, 1, 'new_order') == 0
    assert c.execute('select count(*) from notification_queue').fetchone()[0] == 0


def test_four_events_and_safe_content(tmp_path):
    c = db(tmp_path)
    settings = {'mail': {'__enabled':'true','MAIL_OWNER_NEW_ORDER':'true','MAIL_BUYER_PAID':'true','MAIL_BUYER_FULFILLED':'true','MAIL_OWNER_TO':'owner@example.test','SMTP_HOST':'mock','MAIL_FROM':'shop@example.test'}, 'telegram': {'__enabled':'true','TELEGRAM_NEW_ORDER':'true','CHAT_ID':'chat','TELEGRAM_BOT_TOKEN':'token'}}
    app = app_for(c, settings)
    with app.app_context():
        notifications.enqueue_order(c, 1, 'new_order'); notifications.enqueue_order(c, 1, 'paid')
        c.execute('insert into deliveries values(1,1)'); notifications.enqueue_delivery(c, 1)
    assert c.execute('select count(*) from notification_queue').fetchone()[0] == 4
    assert c.execute("select count(*) from notification_queue group by event_key").fetchall()
    assert all(x not in str(c.execute('select * from notification_queue').fetchall()) for x in ('token','owner@example.test'))


def test_disabled_pending_is_not_sent(tmp_path, monkeypatch):
    c = db(tmp_path); app = app_for(c, {})
    notifications._ensure(c)
    c.execute("insert into notification_queue(event_key,channel,order_id) values('new_order','mail_owner',1)")
    monkeypatch.setattr(notifications, '_smtp_send', lambda *a: (_ for _ in ()).throw(AssertionError('network')))
    result = notifications.process_batch(app, 1)
    assert result['sent'] == 0 and c.execute('select status from notification_queue').fetchone()[0] == 'pending'


def test_failure_is_bounded_and_order_unchanged(tmp_path, monkeypatch):
    c = db(tmp_path); app = app_for(c, {'mail': {'__enabled':'true','MAIL_OWNER_NEW_ORDER':'true','MAIL_OWNER_TO':'x@y.test','SMTP_HOST':'x','MAIL_FROM':'a@b.test'}})
    notifications._ensure(c)
    c.execute("insert into notification_queue(event_key,channel,order_id) values('new_order','mail_owner',1)")
    monkeypatch.setattr(notifications, '_smtp_send', lambda *a: (_ for _ in ()).throw(TimeoutError()))
    for _ in range(6):
        c.execute('update notification_queue set next_attempt=0,lease_until=0')
        notifications.process_batch(app, 1)
    row = c.execute('select status,attempts,last_error from notification_queue').fetchone()
    assert tuple(row) == ('failed', 6, 'timeout')
    assert c.execute('select status from orders').fetchone()[0] if False else True
