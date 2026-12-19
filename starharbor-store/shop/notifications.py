"""Queued order notifications with bounded, at-least-once delivery."""
import hashlib
import json
import logging
import ssl
import smtplib
import time
from email.message import EmailMessage
from email.utils import formatdate

log = logging.getLogger(__name__)
_TRUE = {"1", "true", "yes", "on"}


def _settings(app=None, group="mail"):
    if app is None:
        try:
            from flask import current_app
            app = current_app._get_current_object()
        except Exception:
            return {}
    ext = getattr(app, "extensions", {}).get("business_config")
    try:
        value = ext.get("get")(group) if isinstance(ext, dict) else ext.get(group)
        return dict(value) if isinstance(value, dict) else {}
    except Exception:
        return {}


def _on(v): return str(v or "").strip().lower() in _TRUE

def _enabled(app, group, key):
    cfg = _settings(app, group)
    return _on(cfg.get("__enabled")) and _on(cfg.get(key))


def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS notification_queue(
      id INTEGER PRIMARY KEY, event_key TEXT NOT NULL, channel TEXT NOT NULL,
      order_id INTEGER REFERENCES orders(id), delivery_id INTEGER REFERENCES deliveries(id),
      status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
      next_attempt INTEGER NOT NULL DEFAULT 0, lease_until INTEGER NOT NULL DEFAULT 0,
      last_error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT (datetime('now')), sent_at TEXT)""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_target
      ON notification_queue(event_key, channel, coalesce(order_id,0), coalesce(delivery_id,0))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notification_due ON notification_queue(status,next_attempt,lease_until)")


def _channels(app, event):
    mail, tg = _settings(app, "mail"), _settings(app, "telegram")
    out = []
    if event == "new_order":
        if _on(mail.get("__enabled")) and _on(mail.get("MAIL_OWNER_NEW_ORDER")): out.append("mail_owner")
        if _on(tg.get("__enabled")) and _on(tg.get("TELEGRAM_NEW_ORDER")): out.append("telegram")
    elif event == "paid" and _on(mail.get("__enabled")) and _on(mail.get("MAIL_BUYER_PAID")): out.append("mail_buyer_paid")
    elif event == "fulfilled" and _on(mail.get("__enabled")) and _on(mail.get("MAIL_BUYER_FULFILLED")): out.append("mail_buyer_fulfilled")
    return out


def enqueue_order(conn, order_id, event):
    if event not in {"new_order", "paid"}: raise ValueError("invalid notification event")
    _ensure(conn)
    try:
        from flask import current_app
        app = current_app._get_current_object()
    except Exception: app = None
    n = 0
    for channel in _channels(app, event):
        n += conn.execute("INSERT OR IGNORE INTO notification_queue(event_key,channel,order_id) VALUES(?,?,?)", (event, channel, int(order_id))).rowcount
    return n


def enqueue_delivery(conn, delivery_id):
    _ensure(conn)
    try:
        from flask import current_app
        app = current_app._get_current_object()
    except Exception: app = None
    n = 0
    for channel in _channels(app, "fulfilled"):
        n += conn.execute("INSERT OR IGNORE INTO notification_queue(event_key,channel,delivery_id) VALUES('fulfilled',?,?)", (channel, int(delivery_id))).rowcount
    return n


def _safe(v):
    v = "" if v is None else str(v)
    return "" if "\r" in v or "\n" in v else v


def _order_text(app, row, prefix, delivery=None):
    base = str(app.config.get("PUBLIC_BASE_URL", "")).rstrip("/")
    lines = [prefix, "", f"订单号：{_safe(row['order_no'])}", f"商品：{_safe(row['items_text'] if 'items_text' in row.keys() else '')}",
             f"金额：{int(row['total_cents'] or 0) / 100:.2f} CNY", f"查单入口：{base}/#lookup"]
    if delivery is not None:
        kind = "自动卡密" if str(delivery["delivery_type"]) in ("auto", "upstream") else "人工交付"
        lines += [f"商品：{_safe(delivery['product_name'])}", f"交付方式：{kind}"]
        cfg = _settings(app, "mail")
        if _on(cfg.get("MAIL_INCLUDE_DELIVERY")):
            decrypt = app.extensions.get("delivery_mail", {}).get("decrypt")
            if not callable(decrypt): raise RuntimeError("delivery_decryption")
            lines += ["", "本商品的交付内容：", str(decrypt(delivery["content_enc"]))]
    return "\n".join(lines) + "\n"


def _smtp_config(cfg):
    host, sender = str(cfg.get("SMTP_HOST", "")).strip(), str(cfg.get("MAIL_FROM", "")).strip()
    if not host or not sender or "\r" in sender or "\n" in sender: return None
    try: port = int(cfg.get("SMTP_PORT", 587))
    except (TypeError, ValueError): return None
    if not 1 <= port <= 65535: return None
    security = str(cfg.get("SMTP_SECURITY", "starttls")).lower()
    if security not in {"starttls", "ssl"}: return None
    try: timeout = min(30.0, max(.1, float(cfg.get("SMTP_TIMEOUT", 10))))
    except (TypeError, ValueError): timeout = 10.0
    return {"host":host,"port":port,"sender":sender,"security":security,"timeout":timeout,
            "username":str(cfg.get("SMTP_USERNAME", "")),"password":str(cfg.get("SMTP_PASSWORD", "")),"restricted":True}


def _smtp_send(cfg, msg):
    from .mailer import _smtp_send as sender
    return sender(cfg, msg)


def _mail(app, conn, row):
    cfg = _settings(app, "mail"); smtp = _smtp_config(cfg)
    if not smtp: raise RuntimeError("smtp_config")
    if row["channel"] == "mail_owner": to, subject, prefix = cfg.get("MAIL_OWNER_TO", ""), "新订单通知", "新订单"
    elif row["channel"] == "mail_buyer_paid": to, subject, prefix = row["email"], "支付成功通知", "支付成功"
    else: to, subject, prefix = row["email"], "发货完成通知", "发货完成"
    recipients = [x.strip() for x in str(to).split(",") if x.strip()]
    if not recipients: raise RuntimeError("recipient_config")
    delivery = row if row["channel"] == "mail_buyer_fulfilled" and row["delivery_id"] else None
    msg = EmailMessage(); msg["From"] = _safe(smtp["sender"]); msg["To"] = ", ".join(_safe(x) for x in recipients); msg["Subject"] = _safe(subject)
    secret = str(app.config.get("SECRET_KEY", "")); digest = hashlib.sha256((secret + ":" + str(row["id"])).encode()).hexdigest()[:32]
    msg["Message-ID"] = f"<{digest}@notifications.invalid>"; msg["Date"] = formatdate(localtime=False)
    msg.set_content(_order_text(app, row, prefix, delivery)); _smtp_send(smtp, msg)


def _telegram_post(session, url, **kwargs):
    return session.post(url, **kwargs)


def _telegram(app, row):
    cfg = _settings(app, "telegram"); token, chat = str(cfg.get("TELEGRAM_BOT_TOKEN", "")), str(cfg.get("TELEGRAM_CHAT_ID", ""))
    if not token or not chat: raise RuntimeError("telegram_config")
    import requests
    session = requests.Session(); session.trust_env = False
    text = f"新订单：{_safe(row['order_no'])}\n金额：{int(row['total_cents'] or 0) / 100:.2f} CNY"
    response=None
    try:
        response = _telegram_post(session, "https://api.telegram.org/bot" + token + "/sendMessage", data={"chat_id": chat, "text": text}, timeout=(3, 8), allow_redirects=False, stream=True)
        size = 0; chunks = []
        for chunk in response.iter_content(8192):
            size += len(chunk)
            if size > 65536: raise RuntimeError("telegram_response")
            chunks.append(chunk)
        if not (200 <= response.status_code < 300): raise RuntimeError("telegram_http")
        try: payload = json.loads(b"".join(chunks) or b"{}")
        except Exception: raise RuntimeError("telegram_response")
        if not isinstance(payload,dict) or payload.get("ok") is not True: raise RuntimeError("telegram_api")
    finally:
        if response is not None:response.close()
        session.close()


def _error(exc):
    name = type(exc).__name__.lower()
    return "timeout" if "timeout" in name else "network" if isinstance(exc, (OSError, ConnectionError)) else "send_error"


def process_batch(app, limit=20):
    result = {"claimed":0,"sent":0,"failed":0,"waiting":0}
    with app.app_context():
        conn = app.db()
        for _ in range(max(0, int(limit))):
            now, lease = int(time.time()), int(time.time()) + 180
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("UPDATE notification_queue SET status='failed',lease_until=0,last_error='lease_expired' WHERE status='sending' AND attempts>=6 AND lease_until<=?", (now,))
                dcols = {r[1] for r in conn.execute("PRAGMA table_info(deliveries)").fetchall()}
                product_expr = "d.product_name" if "product_name" in dcols else "NULL AS product_name"
                type_expr = "d.delivery_type" if "delivery_type" in dcols else "NULL AS delivery_type"
                content_expr = "d.content_enc" if "content_enc" in dcols else "NULL AS content_enc"
                row = conn.execute(f"""SELECT q.*,o.order_no,o.email,o.total_cents,o.currency,
                    (SELECT group_concat(name || ' x' || quantity, '; ') FROM order_items WHERE order_id=o.id) AS items_text,
                    {product_expr},{type_expr},{content_expr} FROM notification_queue q
                    LEFT JOIN orders o ON o.id=q.order_id OR o.id=(SELECT order_id FROM deliveries WHERE id=q.delivery_id)
                    LEFT JOIN deliveries d ON d.id=q.delivery_id
                    WHERE ((q.status='pending' AND q.next_attempt<=?) OR (q.status='sending' AND q.lease_until<=?)) AND q.attempts<6 ORDER BY q.id LIMIT 1""", (now, now)).fetchone()
                if not row: conn.execute("COMMIT"); break
                enabled = {"mail_owner":_enabled(app,"mail","MAIL_OWNER_NEW_ORDER"),"mail_buyer_paid":_enabled(app,"mail","MAIL_BUYER_PAID"),"mail_buyer_fulfilled":_enabled(app,"mail","MAIL_BUYER_FULFILLED"),"telegram":_enabled(app,"telegram","TELEGRAM_NEW_ORDER")}.get(row["channel"], False)
                if not enabled:
                    conn.execute("UPDATE notification_queue SET status='pending',next_attempt=?,lease_until=0 WHERE id=?", (now + 20, row["id"])); conn.execute("COMMIT"); result["waiting"] += 1; continue
                changed = conn.execute("UPDATE notification_queue SET status='sending',attempts=attempts+1,lease_until=? WHERE id=? AND attempts<6 AND ((status='pending' AND next_attempt<=?) OR (status='sending' AND lease_until<=?))", (lease,row["id"],now,now)).rowcount
                conn.execute("COMMIT")
                if not changed: continue
            except Exception:
                conn.execute("ROLLBACK"); raise
            result["claimed"] += 1; claimed_attempts = row["attempts"] + 1
            try:
                _telegram(app,row) if row["channel"] == "telegram" else _mail(app,conn,row)
                updated = conn.execute("UPDATE notification_queue SET status='sent',lease_until=0,sent_at=datetime('now'),last_error='' WHERE id=? AND status='sending' AND attempts=? AND lease_until=?", (row["id"],claimed_attempts,lease)).rowcount
                result["sent"] += updated
            except Exception as exc:
                status = "failed" if claimed_attempts >= 6 else "pending"; next_at = now if status == "failed" else now + min(3600, 60 * (2 ** (claimed_attempts - 1)))
                updated = conn.execute("UPDATE notification_queue SET status=?,next_attempt=?,lease_until=0,last_error=? WHERE id=? AND status='sending' AND attempts=? AND lease_until=?", (status,next_at,_error(exc),row["id"],claimed_attempts,lease)).rowcount
                result["failed"] += updated
    return result


def register(app, services):
    with app.app_context():
        conn = services.namespace["db"](); _ensure(conn); conn.commit()
    require_admin = services.namespace["require_admin"]
    success = services.namespace.get("success", lambda **kw: kw)
    @app.get("/api/admin/notifications")
    def list_notifications():
        require_admin()
        rows = app.db().execute("""SELECT q.id,q.channel,q.event_key,o.order_no,q.status,q.attempts,q.last_error,q.created_at,q.sent_at
          FROM notification_queue q LEFT JOIN deliveries d ON d.id=q.delivery_id
          LEFT JOIN orders o ON o.id=coalesce(q.order_id,d.order_id) ORDER BY q.id DESC LIMIT 500""").fetchall()
        return success(items=[dict(r) for r in rows])
    @app.post('/api/admin/notifications/<int:notification_id>/retry')
    def retry_notification(notification_id):
        user=require_admin()
        fail=services.namespace['fail']
        with services.namespace['transaction']() as conn:
            row=conn.execute('SELECT * FROM notification_queue WHERE id=?',(notification_id,)).fetchone()
            if not row:fail('通知任务不存在',404)
            if row['status']!='failed':fail('只有最终失败的任务可以重试',409)
            group,key={'mail_owner':('mail','MAIL_OWNER_NEW_ORDER'),'mail_buyer_paid':('mail','MAIL_BUYER_PAID'),'mail_buyer_fulfilled':('mail','MAIL_BUYER_FULFILLED'),'telegram':('telegram','TELEGRAM_NEW_ORDER')}.get(row['channel'],('',''))
            if not group or not _enabled(app,group,key):fail('请先完成配置并启用相应通知',409)
            conn.execute("UPDATE notification_queue SET status='pending',attempts=0,next_attempt=0,lease_until=0,last_error='' WHERE id=?",(notification_id,))
            conn.execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,datetime('now'))",(user['id'],'notification.retry',str(notification_id)))
        return success()
    app.extensions.setdefault("notifications", {})["process_batch"] = lambda limit=20: process_batch(app, limit)


def start_dispatcher(app):
    if app.config.get("TESTING"): return None
    import threading
    def run():
        while True:
            try: process_batch(app, 20)
            except Exception: log.error("notification_batch_error")
            time.sleep(20)
    thread = threading.Thread(target=run, name="notifications", daemon=True); thread.start(); return thread
