"""安全防护：事件记录、自动封禁、豁免路径、白名单、管理员 IP 保护、真实 IP（ProxyFix）、后台接口。"""
import time

import pytest

from shop import create_app

ADMIN_EMAIL, ADMIN_PASSWORD = "admin@example.test", "StrongAdminPass9"
ATTACKER, OTHER, ADMIN_IP = "45.33.12.7", "45.33.12.8", "81.2.69.160"


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "SECRET_KEY": "Z" * 48, "DATABASE": str(tmp_path / "store.db"), "PUBLIC_BASE_URL": "https://shop.example.com",
                       "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True})


def client(app, ip):
    c = app.test_client(); c.environ_base["REMOTE_ADDR"] = ip
    return c


def csrf(c): return c.get("/api/bootstrap").json["csrf_token"]


def admin(app, ip=ADMIN_IP):
    c = client(app, ip)
    assert c.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": csrf(c)}).status_code == 200
    return c, {"X-CSRF-Token": csrf(c)}


def events(app, ip=None):
    with app.app_context():
        sql, args = "SELECT kind FROM security_events", []
        if ip: sql += " WHERE ip=?"; args.append(ip)
        return [r[0] for r in app.db().execute(sql, args)]


def test_events_are_recorded_by_kind(app):
    c = client(app, ATTACKER); t = csrf(c)
    assert c.post("/api/auth/login", json={"email": "x@example.test", "password": "WrongPassword9"}, headers={"X-CSRF-Token": t}).status_code == 401
    assert c.post("/api/orders/lookup", json={"email": "x@example.test", "lookup_password": "nope-nope-1"}, headers={"X-CSRF-Token": t}).status_code in (400, 403, 404)
    assert c.post("/api/orders", json={}, headers={"X-CSRF-Token": "bad"}).status_code == 403
    assert c.get("/api/v1/products", headers={"X-Api-Key": "x", "X-Timestamp": str(int(time.time())), "X-Nonce": "n" * 20, "X-Signature": "y"}).status_code == 401
    assert c.post("/api/payments/notify/alipay", data={"sign": "forged"}).status_code == 400
    assert c.get("/wp-login.php").status_code == 404
    assert c.get("/no-such-page").status_code == 404
    assert c.get("/favicon.ico").status_code == 404  # benign 404: not an event
    kinds = events(app, ATTACKER)
    for kind in ("login_failed", "lookup_failed", "csrf", "api_signature", "payment_signature", "scan", "not_found"):
        assert kind in kinds, (kind, kinds)
    assert kinds.count("not_found") == 1
    with app.app_context():
        row = app.db().execute("SELECT * FROM security_events WHERE kind='scan'").fetchone()
        assert row["path"] == "/wp-login.php" and row["ip"] == ATTACKER
    # an ordinary visitor produces no events at all
    v = client(app, OTHER); v.get("/"); v.get("/api/products"); v.get("/api/bootstrap")
    assert events(app, OTHER) == []


def test_rate_limit_event(app):
    c = client(app, ATTACKER); t = csrf(c)
    for _ in range(14):
        r = c.post("/api/orders/lookup", json={"email": "x@example.test", "lookup_password": "nope-nope-1"}, headers={"X-CSRF-Token": t})
    assert r.status_code == 429 and "rate_limit" in events(app, ATTACKER)


@pytest.mark.parametrize("path", ["/.env", "/.git/config", "/wp-admin/", "/phpmyadmin/index.php", "/shell.php", "/backup.sql"])
def test_scanner_paths_are_flagged(app, path):
    c = client(app, ATTACKER)
    assert c.get(path).status_code == 404
    assert events(app, ATTACKER) == ["scan"]


def test_scanner_is_auto_banned_but_exempt_paths_stay_open(app):
    c = client(app, ATTACKER)
    for p in ("/.env", "/wp-login.php", "/.git/HEAD", "/xmlrpc.php", "/phpmyadmin/"):
        c.get(p)
    blocked = c.get("/api/products")
    assert blocked.status_code == 403 and blocked.json["ok"] is False
    page = c.get("/", headers={"Accept": "text/html"})
    assert page.status_code == 403 and "403" in page.get_data(as_text=True)
    assert c.get("/health").status_code == 200
    assert c.post("/api/payments/notify/alipay", data={}).status_code == 400  # reaches the handler (and is not 403)
    assert client(app, OTHER).get("/api/products").status_code == 200
    n = len(events(app, ATTACKER)); c.get("/api/products")
    assert len(events(app, ATTACKER)) == n  # banned traffic is not logged over and over
    ac, h = admin(app)
    ov = ac.get("/api/admin/security/overview").json
    top = next(x for x in ov["top"] if x["ip"] == ATTACKER)
    assert top["banned"] is True and top["count"] >= 5 and "scan" in top["kinds"]
    assert ov["stats"]["active_bans"] == 1 and ov["stats"]["today_events"] >= 5
    assert ov["bans"][0]["auto"] is True and "扫描" in ov["bans"][0]["reason"]
    assert ac.delete(f"/api/admin/security/bans/{ATTACKER}", headers=h).status_code == 200
    assert c.get("/api/products").status_code == 200


def test_event_threshold_and_expiry(app):
    ac, h = admin(app)
    assert ac.put("/api/admin/security/config", json={"event_threshold": 4, "ban_minutes": 1}, headers=h).json["config"]["event_threshold"] == 4
    c = client(app, ATTACKER); t = csrf(c)
    for i in range(4):
        c.post("/api/auth/login", json={"email": f"x{i}@example.test", "password": "WrongPassword9"}, headers={"X-CSRF-Token": t})
    assert c.get("/api/products").status_code == 403
    with app.app_context():
        app.db().execute("UPDATE security_bans SET until_epoch=?", (int(time.time()) - 1,))
    assert c.get("/api/products").status_code == 200  # ban expired


def test_whitelist_private_and_admin_ips_are_never_auto_banned(app):
    ac, h = admin(app)
    ac.put("/api/admin/security/config", json={"scan_threshold": 1}, headers=h)
    # admin's own IP
    ac.get("/.env"); ac.get("/.env")
    assert ac.get("/api/admin/security/overview").status_code == 200
    # loopback / private (a mis-set reverse proxy would make everyone look like this)
    for ip in ("127.0.0.1", "172.17.0.1", "10.1.2.3"):
        c = client(app, ip); c.get("/.env"); c.get("/.env")
        assert c.get("/api/products").status_code == 200, ip
    # whitelisted network
    assert ac.post("/api/admin/security/whitelist", json={"cidr": "45.33.12.0/24", "note": "office"}, headers=h).json["cidr"] == "45.33.12.0/24"
    c = client(app, ATTACKER); c.get("/.env"); c.get("/.env")
    assert c.get("/api/products").status_code == 200
    assert ac.post("/api/admin/security/bans", json={"ip": ATTACKER}, headers=h).status_code == 400  # whitelisted
    assert ac.post("/api/admin/security/whitelist/remove", json={"cidr": "45.33.12.0/24"}, headers=h).status_code == 200
    c.get("/.env")
    assert c.get("/api/products").status_code == 403
    # whitelisting lifts an existing ban
    ac.post("/api/admin/security/whitelist", json={"cidr": ATTACKER}, headers=h)
    assert c.get("/api/products").status_code == 200


def test_manual_ban_permanent_unban_and_self_protection(app):
    ac, h = admin(app)
    assert ac.post("/api/admin/security/bans", json={"ip": ADMIN_IP}, headers=h).status_code == 400
    assert ac.post("/api/admin/security/bans", json={"ip": "not-an-ip"}, headers=h).status_code == 400
    assert ac.post("/api/admin/security/bans", json={"ip": OTHER, "minutes": 0, "reason": "刷单"}, headers=h).status_code == 200
    assert client(app, OTHER).get("/api/products").status_code == 403
    ban = next(b for b in ac.get("/api/admin/security/overview").json["bans"] if b["ip"] == OTHER)
    assert ban["permanent"] is True and ban["auto"] is False and ban["reason"] == "刷单"
    assert ac.delete(f"/api/admin/security/bans/{OTHER}", headers=h).status_code == 200
    assert client(app, OTHER).get("/api/products").status_code == 200
    # non-admins cannot use the API
    c = client(app, OTHER)
    assert c.get("/api/admin/security/overview").status_code == 401


def test_events_filter_purge_and_retention(app):
    c = client(app, ATTACKER); c.get("/.env"); client(app, OTHER).get("/wp-login.php"); c.get("/nothing-here")
    ac, h = admin(app)
    items = ac.get(f"/api/admin/security/events?ip={ATTACKER}").json["items"]
    assert {i["kind"] for i in items} == {"scan", "not_found"} and all(i["ip"] == ATTACKER for i in items)
    assert [i["ip"] for i in ac.get("/api/admin/security/events?kind=scan").json["items"]] == [OTHER, ATTACKER]
    assert items[0]["kind_name"] and items[0]["created_at"]
    with app.app_context():
        app.db().execute("UPDATE security_events SET created_epoch=created_epoch-40*86400 WHERE ip=?", (OTHER,))
    assert ac.post("/api/admin/security/purge", json={"older_than_days": 30}, headers=h).json["removed"] == 1
    assert ac.post("/api/admin/security/purge", json={"older_than_days": 0}, headers=h).json["removed"] >= 2
    assert ac.put("/api/admin/security/config", json={"retention_days": 0}, headers=h).status_code == 400
    assert ac.put("/api/admin/security/config", json={"enabled": "yes"}, headers=h).status_code == 400


def test_disabled_protection_still_logs_but_never_bans(app):
    ac, h = admin(app)
    ac.put("/api/admin/security/config", json={"enabled": False, "scan_threshold": 1}, headers=h)
    c = client(app, ATTACKER)
    for _ in range(3): c.get("/.env")
    assert c.get("/api/products").status_code == 200 and events(app, ATTACKER).count("scan") == 3


def test_real_ip_comes_from_trusted_proxy_header(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "Z" * 48, "DATABASE": str(tmp_path / "p.db"), "PUBLIC_BASE_URL": "https://shop.example.com",
                      "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "TRUSTED_PROXY_HOPS": "1"})
    c = client(app, "172.18.0.1")
    for _ in range(5): c.get("/.env", headers={"X-Forwarded-For": ATTACKER})
    assert events(app) == ["scan"] * 5 and events(app, ATTACKER) == ["scan"] * 5
    assert c.get("/api/products", headers={"X-Forwarded-For": ATTACKER}).status_code == 403
    assert c.get("/api/products", headers={"X-Forwarded-For": OTHER}).status_code == 200


def test_request_flood_is_flagged(app):
    ac, h = admin(app)
    ac.put("/api/admin/security/config", json={"requests_per_minute": 30}, headers=h)
    c = client(app, ATTACKER)
    for _ in range(35): c.get("/api/categories")
    assert events(app, ATTACKER).count("request_flood") == 1
