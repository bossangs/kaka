"""Encrypted mail and Telegram notification settings."""
from __future__ import annotations
import ipaddress, re, socket
from urllib.parse import urlsplit
from flask import current_app, g

SPECS = {
    "mail": {"name": "邮件通知", "fields": [
        ("SMTP_HOST", "SMTP 主机", False, True, "hostname", "仅允许公网主机名或 IP"),
        ("SMTP_PORT", "SMTP 端口", False, True, "port", "仅允许 465、587 或 2525"),
        ("SMTP_USERNAME", "SMTP 用户名", True, True, "string", "SMTP 认证用户名"),
        ("SMTP_PASSWORD", "SMTP 密码", True, True, "string", "SMTP 认证密码"),
        ("SMTP_SECURITY", "SMTP 安全", False, True, "select", "仅支持 starttls 或 ssl"),
        ("MAIL_FROM", "发件人邮箱", False, True, "email", "发件人地址"),
        ("MAIL_OWNER_TO", "管理员收件邮箱", False, True, "email", "新订单管理员通知收件地址"),
        ("MAIL_OWNER_NEW_ORDER", "管理员新订单提醒", False, False, "boolean", "发送新订单管理员提醒"),
        ("MAIL_BUYER_PAID", "买家支付成功提醒", False, False, "boolean", "发送买家支付成功提醒"),
        ("MAIL_BUYER_FULFILLED", "买家交付完成提醒", False, False, "boolean", "发送买家交付完成提醒"),
        ("MAIL_INCLUDE_DELIVERY", "邮件包含交付内容", False, False, "boolean", "默认不在邮件中包含敏感交付内容"),
        ("SMTP_TIMEOUT", "SMTP 超时", False, True, "timeout", "连接超时秒数，1-30"),
    ]},
    "telegram": {"name": "Telegram 通知", "fields": [
        ("TELEGRAM_BOT_TOKEN", "Bot Token", True, True, "telegram_token", "Telegram Bot Token"),
        ("TELEGRAM_CHAT_ID", "Chat ID", True, True, "telegram_chat", "数字 Chat ID 或 @username"),
        ("TELEGRAM_NEW_ORDER", "新订单提醒", False, False, "boolean", "发送新订单提醒"),
    ]},
}


def _db():
    try:
        getter = current_app.extensions.get("business_config", {}).get("db")
        return getter() if callable(getter) else None
    except Exception:
        return None


def _decrypt_snapshot():
    if not hasattr(g, "business_config_snapshot"):
        g.business_config_snapshot, g.business_config_invalid = {}, set()
        db = _db()
        if db is None:
            return g.business_config_snapshot
        try:
            decrypt = current_app.extensions["business_config"]["decrypt"]
            for row in db.execute("SELECT group_id,key,value_enc FROM business_configs").fetchall():
                try:
                    g.business_config_snapshot[(row["group_id"], row["key"])] = decrypt(row["value_enc"])
                except Exception:
                    g.business_config_invalid.add(row["group_id"])
        except Exception:
            g.business_config_invalid.update(SPECS)
    return g.business_config_snapshot


def _values(group):
    snapshot = _decrypt_snapshot()
    values = {key: value for (gid, key), value in snapshot.items() if gid == group}
    if group in getattr(g,'business_config_invalid',set()): values['__enabled']='false'
    return values


def runtime_value(group, key, default=""):
    """Return a decrypted setting in an app context; never falls back to env."""
    try:
        return _values(group).get(key, default)
    except Exception:
        return default


def _validate_email(value, key):
    if "\r" in value or "\n" in value or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", value):
        raise ValueError(f"{key} 邮箱格式不合法")
    return value


def _validate_host(value):
    if "\r" in value or "\n" in value or not value or len(value) > 253:
        raise ValueError("SMTP_HOST 格式不合法")
    host = value.strip().lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified or ip.is_multicast:
            raise ValueError("SMTP_HOST 必须是公网地址")
        return host
    except ValueError:
        pass
    if not re.fullmatch(r"(?=.{1,253}$)(?:(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.)+[a-z]{2,63}", host, re.I):
        raise ValueError("SMTP_HOST 必须是公网 hostname 或 IP")
    return host


def validate(key, value):
    if not isinstance(value, str) or len(value) > 2000 or "\r" in value or "\n" in value:
        raise ValueError(f"{key} 格式不合法")
    if key=='SMTP_PASSWORD': return value
    value = value.strip()
    typ = next((field[4] for spec in SPECS.values() for field in spec["fields"] if field[0] == key), None)
    if typ is None:
        raise ValueError("未知配置字段")
    if typ == "hostname": return _validate_host(value)
    if typ == "port":
        if value not in {"465", "587", "2525"}: raise ValueError("SMTP_PORT 仅支持 465、587 或 2525")
    elif typ == "select":
        if value not in {"starttls", "ssl"}: raise ValueError("SMTP_SECURITY 仅支持 starttls 或 ssl")
    elif typ == "email": return _validate_email(value, key)
    elif typ == "boolean":
        if value.lower() not in {"true", "false"}: raise ValueError(f"{key} 必须是 true 或 false")
    elif typ == "timeout":
        if not value.isdigit() or not 1 <= int(value) <= 30: raise ValueError("SMTP_TIMEOUT 必须为 1-30")
    elif typ == "telegram_token":
        if not re.fullmatch(r"\d{5,15}:[A-Za-z0-9_-]{20,100}", value): raise ValueError("TELEGRAM_BOT_TOKEN 格式不合法")
    elif typ == "telegram_chat":
        if not re.fullmatch(r"-?\d{5,20}|@[A-Za-z0-9_]{5,64}", value): raise ValueError("TELEGRAM_CHAT_ID 格式不合法")
    return value


def _status(group, values=None):
    values = _values(group) if values is None else values
    spec = SPECS[group]
    missing = [field[0] for field in spec["fields"] if field[3] and not values.get(field[0], "")]
    invalid = group in getattr(g, "business_config_invalid", set())
    if invalid: missing.append("DECRYPTION_ERROR")
    configured = not missing
    enabled = values.get("__enabled", "false").lower() == "true" and configured
    return enabled, configured, missing


def status():
    return [{"id": group, "name": spec["name"], "enabled": _status(group)[0], "configured": _status(group)[1], "missing": _status(group)[2]} for group, spec in SPECS.items()]


def _field_payload(group, values):
    result = []
    for key, label, secret, required, typ, help_text in SPECS[group]["fields"]:
        present = bool(values.get(key, ""))
        result.append({"key": key, "label": label, "type": typ, "secret": secret, "required": required,
                       "configured": present, "value": None if secret else values.get(key, ("false" if typ == "boolean" else "")), "help": help_text})
    return result


def register(app, services):
    namespace = services.namespace
    app.extensions["business_config"] = {"get": lambda group: dict(_values(group)), "status": status,
        "db": namespace["db"], "decrypt": namespace["decrypt"]}
    transaction, fail, body, success = (namespace[k] for k in ("transaction", "fail", "body", "success"))
    require_admin, current, encrypt = namespace["require_admin"], namespace["current"], namespace["encrypt"]

    @app.get("/api/admin/notification-settings")
    def get_notification_settings():
        require_admin()
        groups = []
        for group, spec in SPECS.items():
            values = _values(group); enabled, configured, missing = _status(group, values)
            groups.append({"id": group, "name": spec["name"], "fields": _field_payload(group, values),
                           "enabled": enabled, "configured": configured, "missing": missing})
        return success(groups=groups)

    @app.put("/api/admin/notification-settings/<group>")
    def put_notification_settings(group):
        require_admin()
        if group not in SPECS: fail("未知通知组", 404)
        data = body(); enabled = data.get("enabled")
        updates, clear_list = data.get("values",{}), data.get("clear_secrets", [])
        if not isinstance(enabled, bool) or not isinstance(updates, dict) or not isinstance(clear_list, list): fail("配置请求格式不合法")
        fields = {field[0]: field for field in SPECS[group]["fields"]}
        if any(not isinstance(k, str) or k not in fields for k in updates) or any(not isinstance(k,str) or k not in fields or not fields[k][2] for k in clear_list): fail("未知或不可清除的字段")
        try:
            with transaction() as conn:
                old, damaged = {}, set()
                for row in conn.execute("SELECT key,value_enc FROM business_configs WHERE group_id=?", (group,)).fetchall():
                    if row["key"] == "__enabled": continue
                    try: old[row["key"]] = namespace["decrypt"](row["value_enc"])
                    except Exception: damaged.add(row['key'])
                if enabled and any(k not in updates or not isinstance(updates[k],str) or not updates[k].strip() for k in damaged):
                    fail("已保存配置损坏，请保持关闭并重新填写配置", 409)
                new = dict(old)
                for key, value in updates.items():
                    if not isinstance(value, str): fail("配置值必须为字符串")
                    if value.strip() == "":
                        if not fields[key][2]: new.pop(key, None)
                    else: new[key] = validate(key, value)
                for key in set(clear_list): new.pop(key, None)
                missing = [field[0] for field in SPECS[group]["fields"] if field[3] and not new.get(field[0], "")]
                if enabled and missing: fail("配置未完整，不能启用：" + ", ".join(missing), 409)
                conn.execute("DELETE FROM business_configs WHERE group_id=?", (group,))
                for key, value in new.items(): conn.execute("INSERT INTO business_configs(group_id,key,value_enc,updated_at) VALUES(?,?,?,datetime('now'))", (group, key, encrypt(value)))
                conn.execute("INSERT INTO business_configs(group_id,key,value_enc,updated_at) VALUES(?,?,?,datetime('now'))", (group, "__enabled", encrypt("true" if enabled else "false")))
                user = current(); conn.execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,datetime('now'))", (user["id"], "notification-settings.save", group))
        except ValueError as exc:
            fail(str(exc), 400)
        g.pop("business_config_snapshot", None); g.pop("business_config_invalid", None)
        return get_notification_settings()
