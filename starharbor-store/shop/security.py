"""安全防护：记录攻击事件、自动封禁、白名单、后台查看攻击 IP。

* 真实 IP 取 request.remote_addr（TRUSTED_PROXY_HOPS>0 时已由 ProxyFix 从 X-Forwarded-For 还原）；
* 事件在请求中只追加到 g（不受业务事务回滚影响），after_request 用独立短连接一次性写入，正常请求零写入；
* 自动封禁：时间窗内安全事件数或扫描探测数超过阈值即封禁（默认 10 分钟 30 次 / 扫描 5 次，封 60 分钟，0=永久）；
  白名单 IP/网段、最近登录过后台的管理员 IP、本机/内网地址（反代配置错误时所有请求都会显示为内网地址，
  封它等于封全站）永不自动封禁；
* /health 与支付回调 /api/payments/notify/* 不受封禁影响；
* 事件只保留最近 N 天（默认 30），每小时清理一次。
"""
from __future__ import annotations

import ipaddress
import json
import re
import sqlite3
import threading
import time
from datetime import datetime

from flask import Response, g, jsonify, request

from .common import number, text, utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS security_events(id INTEGER PRIMARY KEY,ip TEXT NOT NULL,kind TEXT NOT NULL,path TEXT NOT NULL DEFAULT '',ua TEXT NOT NULL DEFAULT '',created_epoch INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_security_events_ip ON security_events(ip,created_epoch);
CREATE INDEX IF NOT EXISTS idx_security_events_time ON security_events(created_epoch);
CREATE TABLE IF NOT EXISTS security_bans(ip TEXT PRIMARY KEY,reason TEXT NOT NULL DEFAULT '',until_epoch INTEGER NOT NULL DEFAULT 0,auto INTEGER NOT NULL DEFAULT 0,created_epoch INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS security_whitelist(cidr TEXT PRIMARY KEY,note TEXT NOT NULL DEFAULT '',created_epoch INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS security_admin_ips(ip TEXT PRIMARY KEY,last_seen_epoch INTEGER NOT NULL);
"""

KINDS = {"rate_limit": "触发限流", "login_failed": "登录失败", "lookup_failed": "查单失败", "csrf": "CSRF 校验失败", "api_signature": "API 签名失败",
         "api_nonce": "nonce 重放", "payment_signature": "支付回调验签失败", "scan": "扫描探测", "not_found": "访问不存在页面", "request_flood": "请求过于频繁",
         "manual": "手动封禁"}
DEFAULTS = {"enabled": True, "window_minutes": 10, "event_threshold": 30, "scan_threshold": 5, "ban_minutes": 60, "retention_days": 30, "requests_per_minute": 600}
LIMITS = {"window_minutes": (1, 1440), "event_threshold": (3, 100000), "scan_threshold": (1, 100000), "ban_minutes": (0, 525600), "retention_days": (1, 365), "requests_per_minute": (30, 100000)}
EXEMPT = ("/health", "/api/payments/notify/")
SCAN_RE = re.compile(r"(?i)(^/\.(env|git|svn|hg|aws|ssh|docker|htaccess|htpasswd|ds_store|vscode|idea)(/|$|\.)|"
                     r"^/(wp-admin|wp-login|wp-content|wp-includes|wordpress|phpmyadmin|pma|myadmin|mysqladmin|adminer|cgi-bin|vendor/phpunit|"
                     r"xmlrpc|server-status|actuator|solr|boaform|hnap1|console|manager/html|owa|ecp|autodiscover|config\.json|\.well-known/security\.txt\.php)|"
                     r"\.(php\d?|phtml|asp|aspx|jsp|cgi|sql|bak|old|swp|tar|tar\.gz|tgz|rar|7z|zip)$|/etc/passwd|\.\./)")
ADMIN_IP_DAYS = 30
# 404s that ordinary browsers and crawlers produce (icons, stale product links, API lookups) are not attack signals
BENIGN_404 = ("/api/", "/favicon", "/apple-touch-icon", "/robots.txt", "/sitemap", "/.well-known/", "/products/", "/categories/", "/uploads/", "/static/", "/ads.txt", "/manifest")


def ensure_schema(conn):
    conn.executescript(SCHEMA)


def _ip(value):
    try: return ipaddress.ip_address(str(value or "").strip())
    except ValueError: return None


def is_exempt_path(path):
    return path == "/health" or path.startswith("/api/payments/notify/")


def protected_address(value):
    """Loopback / private / link-local addresses are never auto-banned (a mis-set proxy would make every visitor look like one)."""
    ip = _ip(value)
    if ip is None: return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped: ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified or ip.is_reserved


def register(app, services):
    ns = services.namespace
    db, transaction, fail, body, success = ns["db"], ns["transaction"], ns["fail"], ns["body"], ns["success"]
    with app.app_context():
        ensure_schema(db())
    state = {"pruned": 0.0, "cfg": None, "cfg_at": 0.0, "wl": None, "wl_at": 0.0, "minute": 0, "hits": {}}
    lock = threading.Lock()

    def connect():
        conn = sqlite3.connect(app.config["DATABASE"], timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    # ---------- config / whitelist (cached briefly in memory) ----------
    def config(fresh=False):
        now = time.monotonic()
        if fresh or state["cfg"] is None or now - state["cfg_at"] > 10:
            row = db().execute("SELECT value FROM settings WHERE key='security_config'").fetchone()
            cfg = dict(DEFAULTS)
            if row:
                try: cfg.update({k: v for k, v in json.loads(row["value"]).items() if k in DEFAULTS})
                except ValueError: pass
            state["cfg"], state["cfg_at"] = cfg, now
        return state["cfg"]

    def whitelist(fresh=False):
        now = time.monotonic()
        if fresh or state["wl"] is None or now - state["wl_at"] > 10:
            nets = []
            for row in db().execute("SELECT cidr FROM security_whitelist"):
                try: nets.append(ipaddress.ip_network(row["cidr"], strict=False))
                except ValueError: pass
            state["wl"], state["wl_at"] = nets, now
        return state["wl"]

    def whitelisted(value):
        ip = _ip(value)
        return ip is not None and any(ip.version == n.version and ip in n for n in whitelist())

    # ---------- event recording ----------
    def note(kind, path=None):
        """Remember a security event for this request; written after the response (survives rollbacks)."""
        try:
            events = g.setdefault("security_events", [])
        except RuntimeError:
            return
        if kind not in [k for k, _ in events]: events.append((kind, path))
    ns["security_note"] = note

    def classify(response):
        path, status, method = request.path, response.status_code, request.method
        if status == 429: return "rate_limit"
        if path == "/api/auth/login" and method == "POST" and status in (400, 401): return "login_failed"
        if path == "/api/orders/lookup" and method == "POST" and status in (400, 401, 403, 404): return "lookup_failed"
        if path.startswith("/api/payments/notify/") and status == 400: return "payment_signature"
        if path.startswith("/api/v1/") and status in (401, 403): return "api_signature"
        if status == 404 and not path.startswith(BENIGN_404): return "not_found"
        return None

    def evaluate(conn, ip, now, cfg):
        if protected_address(ip) or whitelisted(ip): return
        if conn.execute("SELECT 1 FROM security_admin_ips WHERE ip=? AND last_seen_epoch>?", (ip, now - ADMIN_IP_DAYS * 86400)).fetchone(): return
        ban = conn.execute("SELECT until_epoch FROM security_bans WHERE ip=?", (ip,)).fetchone()
        if ban and (ban["until_epoch"] == 0 or ban["until_epoch"] > now): return
        since = now - int(cfg["window_minutes"]) * 60
        row = conn.execute("SELECT count(*) total, sum(kind='scan') scans FROM security_events WHERE ip=? AND created_epoch>=?", (ip, since)).fetchone()
        total, scans = row["total"] or 0, row["scans"] or 0
        reason = ""
        if scans >= int(cfg["scan_threshold"]): reason = f"{cfg['window_minutes']} 分钟内扫描探测 {scans} 次"
        elif total >= int(cfg["event_threshold"]): reason = f"{cfg['window_minutes']} 分钟内安全事件 {total} 次"
        if reason:
            minutes = int(cfg["ban_minutes"])
            conn.execute("INSERT OR REPLACE INTO security_bans(ip,reason,until_epoch,auto,created_epoch) VALUES(?,?,?,1,?)", (ip, reason, 0 if minutes == 0 else now + minutes * 60, now))

    def flush(events, ip, path, ua, admin_seen):
        now = int(time.time())
        cfg = config()
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if admin_seen:
                conn.execute("INSERT OR REPLACE INTO security_admin_ips(ip,last_seen_epoch) VALUES(?,?)", (ip, now))
            for kind, own_path in events:
                conn.execute("INSERT INTO security_events(ip,kind,path,ua,created_epoch) VALUES(?,?,?,?,?)", (ip, kind, (own_path or path)[:200], ua[:160], now))
            if events and cfg["enabled"]: evaluate(conn, ip, now, cfg)
            if now - state["pruned"] > 3600:
                state["pruned"] = now
                conn.execute("DELETE FROM security_events WHERE created_epoch<?", (now - int(cfg["retention_days"]) * 86400,))
                conn.execute("DELETE FROM security_bans WHERE until_epoch>0 AND until_epoch<?", (now - 86400,))
            conn.execute("COMMIT")
        except sqlite3.Error:
            try: conn.execute("ROLLBACK")
            except sqlite3.Error: pass
        finally:
            conn.close()

    # ---------- request hooks ----------
    def banned_response(until):
        msg = "你的访问因异常行为已被暂时限制，请稍后再试。" if until else "你的访问因异常行为已被限制。"
        if request.path.startswith("/api/") or "application/json" in request.headers.get("Accept", ""):
            return jsonify(ok=False, error=msg), 403
        page = f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>403</title><body style='font-family:system-ui;max-width:520px;margin:20vh auto;padding:0 20px;color:#0b2545'><h1>403</h1><p>{msg}</p></body>"
        return Response(page, status=403, mimetype="text/html")

    def gate():
        path = request.path
        if is_exempt_path(path): return None
        ip = request.remote_addr or ""
        cfg = config()
        if cfg["enabled"]:
            ban = db().execute("SELECT until_epoch FROM security_bans WHERE ip=?", (ip,)).fetchone()
            if ban and (ban["until_epoch"] == 0 or ban["until_epoch"] > time.time()) and not whitelisted(ip):
                g.security_skip = True
                return banned_response(ban["until_epoch"])
        if SCAN_RE.search(path):
            note("scan")
            return Response("Not Found", status=404, mimetype="text/plain")
        minute = int(time.time() // 60)
        with lock:
            if state["minute"] != minute: state["minute"], state["hits"] = minute, {}
            count = state["hits"].get(ip, 0) + 1; state["hits"][ip] = count
        if count == int(cfg["requests_per_minute"]) + 1: note("request_flood")
        return None
    # must run before the CSRF/API-signature guard so banned clients are turned away first
    app.before_request_funcs.setdefault(None, []).insert(0, gate)

    @app.after_request
    def record(response):
        if g.get("security_skip"): return response
        events = list(g.get("security_events") or [])
        if not events:
            kind = classify(response)
            if kind: events.append((kind, None))
        admin_seen = bool(g.get("security_admin"))
        if events or admin_seen:
            try: flush(events, request.remote_addr or "", request.path, request.headers.get("User-Agent", ""), admin_seen)
            except Exception: pass
        return response

    # Remember the IPs administrators work from so they can never be auto-banned.
    original_require_admin = ns["require_admin"]
    def require_admin():
        user = original_require_admin()
        g.security_admin = True
        return user
    ns["require_admin"] = require_admin

    # ---------- admin API ----------
    def audit(action, target):
        user = ns["current"]()
        db().execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (user["id"] if user else None, action, str(target)[:120], utc()))

    def stamp(epoch):
        return datetime.fromtimestamp(int(epoch)).isoformat(timespec="seconds") if epoch else None

    def ban_view(row, now):
        return {"ip": row["ip"], "reason": row["reason"], "auto": bool(row["auto"]), "permanent": row["until_epoch"] == 0,
                "until": stamp(row["until_epoch"]) if row["until_epoch"] else None, "created_at": stamp(row["created_epoch"]),
                "active": row["until_epoch"] == 0 or row["until_epoch"] > now}

    def parse_ip(value):
        ip = _ip(text(value, 64))
        if ip is None: fail("IP 地址不合法")
        return str(ip)

    @app.get("/api/admin/security/overview")
    def sec_overview():
        require_admin(); now = int(time.time())
        local = time.localtime(now); midnight = int(time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1)))
        try: days = max(1, min(365, int(request.args.get("days", "7"))))
        except ValueError: days = 7
        since = now - days * 86400
        bans = {r["ip"]: ban_view(r, now) for r in db().execute("SELECT * FROM security_bans")}
        top = []
        for r in db().execute("SELECT ip,count(*) n,group_concat(DISTINCT kind) kinds,min(created_epoch) first,max(created_epoch) last FROM security_events WHERE created_epoch>=? GROUP BY ip ORDER BY n DESC LIMIT 50", (since,)):
            ban = bans.get(r["ip"])
            top.append({"ip": r["ip"], "count": r["n"], "kinds": sorted((r["kinds"] or "").split(",")), "first_at": stamp(r["first"]), "last_at": stamp(r["last"]),
                        "banned": bool(ban and ban["active"]), "whitelisted": whitelisted(r["ip"])})
        today = db().execute("SELECT count(*) FROM security_events WHERE created_epoch>=?", (midnight,)).fetchone()[0]
        today_ips = db().execute("SELECT count(DISTINCT ip) FROM security_events WHERE created_epoch>=?", (midnight,)).fetchone()[0]
        bans_today = db().execute("SELECT count(*) FROM security_bans WHERE created_epoch>=?", (midnight,)).fetchone()[0]
        active = [b for b in bans.values() if b["active"]]
        by_kind = {r["kind"]: r["n"] for r in db().execute("SELECT kind,count(*) n FROM security_events WHERE created_epoch>=? GROUP BY kind", (midnight,))}
        return success(stats={"today_events": today, "today_ips": today_ips, "bans_today": bans_today, "active_bans": len(active),
                              "total_events": db().execute("SELECT count(*) FROM security_events").fetchone()[0]},
                       today_by_kind=by_kind, top=top, days=days, bans=sorted(active, key=lambda b: b["created_at"] or "", reverse=True),
                       whitelist=[dict(cidr=r["cidr"], note=r["note"], created_at=stamp(r["created_epoch"])) for r in db().execute("SELECT * FROM security_whitelist ORDER BY created_epoch DESC")],
                       config=config(fresh=True), kinds=KINDS, your_ip=request.remote_addr)

    @app.get("/api/admin/security/events")
    def sec_events():
        require_admin()
        sql, args = "SELECT * FROM security_events WHERE 1=1", []
        ip, kind = request.args.get("ip", "").strip(), request.args.get("kind", "").strip()
        if ip: sql += " AND ip=?"; args.append(ip[:64])
        if kind: sql += " AND kind=?"; args.append(kind[:40])
        try: limit = max(1, min(500, int(request.args.get("limit", "200"))))
        except ValueError: limit = 200
        rows = db().execute(sql + " ORDER BY id DESC LIMIT ?", args + [limit]).fetchall()
        return success(items=[{"id": r["id"], "ip": r["ip"], "kind": r["kind"], "kind_name": KINDS.get(r["kind"], r["kind"]), "path": r["path"], "ua": r["ua"], "created_at": stamp(r["created_epoch"])} for r in rows])

    @app.post("/api/admin/security/bans")
    def sec_ban():
        require_admin(); data = body(); ip = parse_ip(data.get("ip"))
        if ip == request.remote_addr: fail("不能封禁你当前使用的 IP")
        if whitelisted(ip): fail("该 IP 在白名单内，请先移出白名单")
        minutes = int(config()["ban_minutes"]) if data.get("minutes") is None else number(data.get("minutes"), 0, 525600)
        now = int(time.time())
        with transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO security_bans(ip,reason,until_epoch,auto,created_epoch) VALUES(?,?,?,0,?)", (ip, text(data.get("reason", "") or "管理员手动封禁", 200), 0 if minutes == 0 else now + minutes * 60, now))
        audit("security.ban", ip)
        return success()

    @app.delete("/api/admin/security/bans/<ip>")
    def sec_unban(ip):
        require_admin(); ip = parse_ip(ip)
        with transaction() as conn: conn.execute("DELETE FROM security_bans WHERE ip=?", (ip,))
        audit("security.unban", ip)
        return success()

    @app.post("/api/admin/security/whitelist")
    def sec_whitelist_add():
        require_admin(); data = body()
        try: net = ipaddress.ip_network(text(data.get("cidr", ""), 64), strict=False)
        except ValueError: fail("IP 或网段不合法（如 1.2.3.4 或 1.2.3.0/24）")
        with transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO security_whitelist(cidr,note,created_epoch) VALUES(?,?,?)", (str(net), text(data.get("note", ""), 100), int(time.time())))
            for row in conn.execute("SELECT ip FROM security_bans").fetchall():  # whitelisting lifts matching bans
                ip = _ip(row["ip"])
                if ip is not None and ip.version == net.version and ip in net: conn.execute("DELETE FROM security_bans WHERE ip=?", (row["ip"],))
        whitelist(fresh=True); audit("security.whitelist.add", str(net))
        return success(cidr=str(net))

    @app.post("/api/admin/security/whitelist/remove")
    def sec_whitelist_remove():
        require_admin(); cidr = text(body().get("cidr", ""), 64)
        with transaction() as conn: conn.execute("DELETE FROM security_whitelist WHERE cidr=?", (cidr,))
        whitelist(fresh=True); audit("security.whitelist.remove", cidr)
        return success()

    @app.put("/api/admin/security/config")
    def sec_config():
        require_admin(); data = body(); cfg = dict(config(fresh=True))
        if "enabled" in data:
            if not isinstance(data["enabled"], bool): fail("开关不合法")
            cfg["enabled"] = data["enabled"]
        for key, (low, high) in LIMITS.items():
            if key in data: cfg[key] = number(data[key], low, high)
        with transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO settings VALUES('security_config',?)", (json.dumps(cfg),))
        config(fresh=True); audit("security.config", json.dumps(cfg)[:120])
        return success(config=cfg)

    @app.post("/api/admin/security/purge")
    def sec_purge():
        require_admin(); data = body()
        days = number(data.get("older_than_days", 7), 0, 3650)
        with transaction() as conn:
            removed = conn.execute("DELETE FROM security_events WHERE created_epoch<?", (int(time.time()) - days * 86400 + (1 if days == 0 else 0),)).rowcount
        audit("security.purge", f"{days}d:{removed}")
        return success(removed=removed)
