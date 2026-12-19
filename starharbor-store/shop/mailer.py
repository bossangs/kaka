"""Buyer delivery email queue and SMTP sender.

The queue deliberately stores only a delivery foreign key. SMTP is at-least-once:
a timeout after server acceptance may result in a duplicate on retry.
"""
import hashlib
import os
import re
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate

_TRUE = {"1", "true", "yes", "on"}
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _env(name, default=""):
    from flask import has_app_context,current_app
    if has_app_context() and 'business_config' in current_app.extensions:
        if name=='APP_SECRET_KEY':return current_app.config['SECRET_KEY']
        if name=='SMTP_ALLOW_LOCAL_PLAINTEXT':return 'false'
        from .business_config import runtime_value
        return str(runtime_value('mail','__enabled' if name=='MAIL_ENABLED' else name,default))
    return os.environ.get(name, default)


def _enabled():
    return _env("MAIL_ENABLED", "false").strip().lower() in _TRUE


def _config():
    missing = []
    host = _env("SMTP_HOST").strip()
    sender = _env("MAIL_FROM").strip()
    username = _env("SMTP_USERNAME").strip()
    password = _env("SMTP_PASSWORD")
    security = _env("SMTP_SECURITY", "starttls").strip().lower()
    if not host: missing.append("SMTP_HOST")
    if not sender: missing.append("MAIL_FROM")
    if bool(username) != bool(password): missing.append("SMTP_USERNAME/SMTP_PASSWORD")
    try:
        port = int(_env("SMTP_PORT", "587"))
        if not 1 <= port <= 65535: raise ValueError
    except ValueError:
        return None, ["SMTP_PORT"]
    if security not in {"starttls", "ssl", "plain"}: missing.append("SMTP_SECURITY")
    if security == "plain" and (host.lower() not in _LOOPBACK or _env("SMTP_ALLOW_LOCAL_PLAINTEXT").lower() not in _TRUE):
        missing.append("SMTP_ALLOW_LOCAL_PLAINTEXT")
    try:
        timeout = min(30.0, max(0.1, float(_env("SMTP_TIMEOUT", "10"))))
    except ValueError:
        timeout = 10.0
        missing.append("SMTP_TIMEOUT")
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", sender): missing.append("MAIL_FROM")
    return {"host": host, "port": port, "sender": sender, "username": username,
            "password": password, "security": security, "timeout": timeout}, missing


def mail_status():
    from flask import has_app_context,current_app
    if has_app_context() and 'business_config' in current_app.extensions:
        try:
            state=next(row for row in current_app.extensions['business_config']['status']() if row['id']=='mail')
            return {'enabled':state['enabled'],'configured':state['configured'],'missing':state['missing'],
                    'include_delivery':_env('MAIL_INCLUDE_DELIVERY','false').lower() in _TRUE,
                    'SMTPsecurity':_env('SMTP_SECURITY','starttls'),'smtp_security':_env('SMTP_SECURITY','starttls')}
        except Exception:
            return {'enabled':False,'configured':False,'missing':['CONFIG_UNAVAILABLE'],'include_delivery':False,'smtp_security':''}
    cfg, missing = _config()
    enabled = _enabled()
    security = (cfg or {}).get("security", _env("SMTP_SECURITY", "starttls").lower())
    return {"enabled": enabled, "configured": bool(cfg and not missing),
            "missing": missing,
            "include_delivery": _env("MAIL_INCLUDE_DELIVERY", "false").lower() in _TRUE,
            "SMTPsecurity": security, "smtp_security": security}


def _message_id(delivery_id):
    secret = _env("APP_SECRET_KEY", "")
    prefix = hashlib.sha256(secret.encode()).hexdigest()[:20]
    return f"<{prefix}-{int(delivery_id)}@starharbor.invalid>"


def enqueue(conn, delivery_id):
    """Queue a delivery in the caller's transaction when mail is enabled."""
    from flask import has_app_context,current_app
    # Complete applications use the unified notification queue; retain legacy
    # standalone behavior only for compatibility and isolated protocol tests.
    if has_app_context() and 'business_config' in current_app.extensions:
        return False
    if not _enabled():
        return False
    conn.execute("""INSERT OR IGNORE INTO delivery_emails
        (delivery_id, message_id, created_at) VALUES (?, ?, datetime('now'))""",
        (int(delivery_id), _message_id(delivery_id)))
    return True


def _safe(value, field):
    value = "" if value is None else str(value)
    if "\r" in value or "\n" in value:
        raise ValueError(f"invalid {field}")
    return value


def _body(app, row, delivery, order, decrypt, shop_info):
    info = shop_info() if callable(shop_info) else {}
    name = ' '.join(str(info.get("name", "STARHARBOR")).splitlines())
    order_no = _safe(order["order_no"], "order number")
    product = ' '.join(str(delivery["product_name"]).splitlines())
    base = str(app.config.get("PUBLIC_BASE_URL", _env("PUBLIC_BASE_URL", "http://127.0.0.1:8080"))).rstrip("/")
    kind = '自动卡密' if delivery['delivery_type'] in ('auto', 'upstream') else '人工交付'
    lines = [f"{name} · 发货通知", "", "你购买的以下商品已完成交付：", f"订单号：{order_no}", f"商品：{product}", f"交付方式：{kind}",
             f"查单入口：{base}/#lookup", "请使用原订单号、下单邮箱和查单密码查看交付内容。", "同一订单的其他人工商品如未交付，仍需等待管理员处理。"]
    if _env("MAIL_INCLUDE_DELIVERY", "false").lower() in _TRUE:
        if not callable(decrypt): raise RuntimeError('delivery decryption unavailable')
        content = decrypt(delivery["content_enc"])
        lines += ["", "本商品的交付内容：", str(content)]
    return "\n".join(lines) + "\n"


def _smtp_send(cfg, message):
    klass = smtplib.SMTP_SSL if cfg["security"] == "ssl" else smtplib.SMTP
    if cfg.get('restricted'):
        from .notification_transport import PublicSMTP,PublicSMTPSSL
        klass=PublicSMTPSSL if cfg['security']=='ssl' else PublicSMTP
    kwargs = {"timeout": cfg["timeout"]}
    if cfg["security"] == "ssl":
        kwargs["context"] = ssl.create_default_context()
    with klass(cfg["host"], cfg["port"], **kwargs) as smtp:
        if cfg["security"] == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if cfg["username"]:
            smtp.login(cfg["username"], cfg["password"])
        smtp.send_message(message)


def _error_kind(exc):
    if isinstance(exc, (socket.timeout, TimeoutError)): return "timeout"
    if isinstance(exc, ssl.SSLError): return "tls"
    if isinstance(exc, smtplib.SMTPAuthenticationError): return "authentication"
    if isinstance(exc, smtplib.SMTPRecipientsRefused): return "recipient"
    if isinstance(exc, (smtplib.SMTPConnectError, ConnectionError, OSError)): return "connection"
    if isinstance(exc, smtplib.SMTPException): return "smtp"
    return "internal"


def process_batch(app, limit=20):
    """Claim and send up to *limit* queued messages, without holding DB locks over SMTP."""
    result = {"claimed": 0, "sent": 0, "failed": 0, "waiting": 0}
    if 'business_config' in getattr(app,'extensions',{}):
        result['waiting']=1
        return result
    if not _enabled():
        result["waiting"] = 1
        return result
    cfg, missing = _config()
    if not cfg or missing:
        result["waiting"] = 1
        return result
    decrypt = app.extensions.get("delivery_mail", {}).get("decrypt") if hasattr(app, "extensions") else None
    shop_info = app.extensions.get("delivery_mail", {}).get("shop_info") if hasattr(app, "extensions") else None
    with app.app_context():
        conn = app.db()
        for _ in range(max(0, int(limit))):
            now = int(time.time())
            lease = now + 180
            row = None
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("UPDATE delivery_emails SET status='failed',lease_until=0,last_error='lease_expired' WHERE status='sending' AND attempts>=6 AND lease_until<=?", (now,))
                row = conn.execute("""SELECT de.*, d.order_id, d.product_name, d.content_enc, d.delivery_type,
                    o.order_no, o.email FROM delivery_emails de JOIN deliveries d ON d.id=de.delivery_id
                    JOIN orders o ON o.id=d.order_id WHERE ((de.status='pending' AND de.next_attempt<=?)
                    OR (de.status='sending' AND de.lease_until<=?)) AND de.attempts < 6 ORDER BY de.id LIMIT 1""", (now, now)).fetchone()
                if row:
                    updated = conn.execute("""UPDATE delivery_emails SET status='sending', attempts=attempts+1,
                        lease_until=? WHERE id=? AND attempts < 6 AND ((status='pending' AND next_attempt<=?) OR
                        (status='sending' AND lease_until<=?))""", (lease, row["id"], now, now)).rowcount
                    if not updated: row = None
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            if not row: break
            result["claimed"] += 1
            try:
                msg = EmailMessage()
                msg["From"] = _safe(cfg["sender"], "sender")
                msg["To"] = _safe(row["email"], "recipient")
                msg["Subject"] = _safe(f"订单 {row['order_no']} 已发货", "subject")
                msg["Message-ID"] = _safe(row["message_id"], "message id")
                msg["Date"] = formatdate(localtime=False)
                msg.set_content(_body(app, row, row, row, decrypt, shop_info))
                _smtp_send(cfg, msg)
                updated = conn.execute("UPDATE delivery_emails SET status='sent', lease_until=0, sent_at=datetime('now'), last_error='' WHERE id=? AND status='sending' AND attempts=? AND lease_until=?", (row["id"], row["attempts"] + 1, lease)).rowcount
                result["sent"] += updated
            except Exception as exc:
                attempts = row["attempts"] + 1
                failed_at = int(time.time())
                if attempts >= 6:
                    status, next_attempt = "failed", failed_at
                else:
                    status, next_attempt = "pending", failed_at + min(3600, 60 * (2 ** (attempts - 1)))
                updated = conn.execute("UPDATE delivery_emails SET status=?, next_attempt=?, lease_until=0, last_error=? WHERE id=? AND status='sending' AND attempts=? AND lease_until=?", (status, next_attempt, _error_kind(exc), row["id"], attempts, lease)).rowcount
                result["failed"] += updated
    return result
