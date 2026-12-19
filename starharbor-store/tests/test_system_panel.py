"""系统管理/搬家面板：备份、下载令牌、恢复、换域名、迁移向导、权限。"""
import hashlib

import pytest

from shop import create_app

ADMIN_EMAIL, ADMIN_PASSWORD = "admin@example.test", "StrongAdminPass9"


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "SECRET_KEY": "Y" * 48, "DATABASE": str(tmp_path / "data" / "store.db"), "PUBLIC_BASE_URL": "https://old.example.com",
                       "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "DEMO_SEED": True})


def h(c): return {"X-CSRF-Token": c.get("/api/bootstrap").json["csrf_token"]}


def login(c, email=ADMIN_EMAIL, password=ADMIN_PASSWORD):
    assert c.post("/api/auth/login", json={"email": email, "password": password}, headers=h(c)).status_code == 200
    return h(c)


def upload(c, hd, raw, chunk=200 * 1024):
    init = c.post("/api/admin/system/restore/init", json={"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}, headers=hd)
    assert init.status_code == 200
    uid = init.json["upload_id"]
    for off in range(0, len(raw), chunk):
        r = c.put(f"/api/admin/system/restore/{uid}/chunk?offset={off}", data=raw[off:off + chunk], headers={**hd, "Content-Type": "application/octet-stream"})
        assert r.status_code == 200 and r.json["received"] == min(len(raw), off + chunk)
    return uid


def test_backup_download_once_restore_roundtrip(app, tmp_path):
    c = app.test_client(); hd = login(c)
    assert c.post("/api/admin/system/backups", json={}, headers=hd).status_code == 400  # needs confirmation
    r = c.post("/api/admin/system/backups", json={"confirmed": True, "password": "backup-pass-1"}, headers=hd)
    assert r.status_code == 200 and r.json["name"].endswith(".shbk")
    name = r.json["name"]
    assert (tmp_path / "data" / "backups" / name).is_file()
    assert c.get(f"/static/../data/backups/{name}").status_code == 404
    url = c.post(f"/api/admin/system/backups/{name}/token", json={"confirmed": True}, headers=hd).json["url"]
    first = c.get(url); assert first.status_code == 200 and first.data.startswith(b"SHBK1") and first.headers["Cache-Control"] == "no-store"
    assert c.get(url).status_code == 404  # one-time token
    raw = first.data
    # change data after the backup, then restore
    created = c.post("/api/admin/categories", json={"name": "Post Backup"}, headers=hd)
    assert created.status_code == 200
    uid = upload(c, hd, raw)
    wrong = c.post(f"/api/admin/system/restore/{uid}/finish", json={"confirmed": True, "confirm_text": "恢复备份", "password": "nope-nope"}, headers=hd)
    assert wrong.status_code == 400 and "密码" in wrong.json["error"]
    assert c.post(f"/api/admin/system/restore/{uid}/finish", json={"confirmed": True, "password": "backup-pass-1"}, headers=hd).status_code == 400
    done = c.post(f"/api/admin/system/restore/{uid}/finish", json={"confirmed": True, "confirm_text": "恢复备份", "password": "backup-pass-1"}, headers=hd)
    assert done.status_code == 200 and done.json["relogin"] is True and done.json["warning"] == ""
    assert c.get("/api/admin/system/backups").status_code == 401  # session cleared
    hd = login(c)
    assert not any(x["name"] == "Post Backup" for x in c.get("/api/admin/categories").json["items"])
    names = [b["name"] for b in c.get("/api/admin/system/backups").json["items"]]
    assert name in names and len(names) == 2  # automatic pre-restore safety backup
    assert c.delete(f"/api/admin/system/backups/{name}", json={"confirmed": True}, headers=hd).status_code == 200
    audit = [a["action"] for a in c.get("/api/admin/audit").json["items"]]
    assert "system.backup.delete" in audit


def test_restore_rejects_tampered_or_foreign_packages(app):
    c = app.test_client(); hd = login(c)
    name = c.post("/api/admin/system/backups", json={"confirmed": True}, headers=hd).json["name"]
    raw = c.get(c.post(f"/api/admin/system/backups/{name}/token", json={"confirmed": True}, headers=hd).json["url"]).data
    uid = upload(c, hd, b"not a zip at all")
    assert c.post(f"/api/admin/system/restore/{uid}/finish", json={"confirmed": True, "confirm_text": "恢复备份"}, headers=hd).status_code == 400
    import io, zipfile
    src = zipfile.ZipFile(io.BytesIO(raw)); buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out:
        for n in src.namelist(): out.writestr(n, src.read(n) + (b"x" if n == "store.db" else b""))
    uid = upload(c, hd, buf.getvalue())
    bad = c.post(f"/api/admin/system/restore/{uid}/finish", json={"confirmed": True, "confirm_text": "恢复备份"}, headers=hd)
    assert bad.status_code == 400 and "校验失败" in bad.json["error"]
    # declared sha256 mismatch
    init = c.post("/api/admin/system/restore/init", json={"size": 3, "sha256": "0" * 64}, headers=hd).json["upload_id"]
    c.put(f"/api/admin/system/restore/{init}/chunk?offset=0", data=b"abc", headers={**hd, "Content-Type": "application/octet-stream"})
    assert "sha256" in c.post(f"/api/admin/system/restore/{init}/finish", json={"confirmed": True, "confirm_text": "恢复备份"}, headers=hd).json["error"]


def test_domain_change_self_check_and_overview(app):
    c = app.test_client(); hd = login(c)
    app.extensions["system_self_check"] = lambda base: {"ok": base == "https://new.example.com", "detail": "mock"}
    assert c.post("/api/admin/system/domain/check", json={"url": "https://new.example.com/path"}, headers=hd).status_code == 400
    chk = c.post("/api/admin/system/domain/check", json={"url": "https://new.example.com"}, headers=hd).json
    assert chk["check"]["ok"] and any("notify/epay" in r["url"] for r in chk["checklist"])
    assert c.put("/api/admin/system/domain", json={"confirmed": True, "url": "https://down.example.com"}, headers=hd).status_code == 409
    assert c.put("/api/admin/system/domain", json={"confirmed": True, "url": "https://new.example.com"}, headers=hd).status_code == 200
    assert "https://new.example.com/products/" in c.get("/sitemap.xml").get_data(as_text=True)
    assert 'href="https://new.example.com/"' in c.get("/").get_data(as_text=True)
    ov = c.get("/api/admin/system/overview").json
    assert ov["version"] and any(t["name"] == "orders" for t in ov["tables"]) and ov["install_commands"]
    assert c.put("/api/admin/system/backups/schedule", json={"confirmed": True, "interval_hours": 24, "keep": 3}, headers=hd).json["schedule"] == {"interval_hours": 24, "keep": 3}


def test_only_super_admin(app):
    c = app.test_client()
    assert c.get("/api/admin/system/overview").status_code == 401
    hd = login(c)
    with app.app_context():
        from werkzeug.security import generate_password_hash
        app.db().execute("INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,?,datetime('now'))", ("ops@example.test", generate_password_hash("OpsPassword99"), "admin"))
    c.post("/api/auth/logout", json={}, headers=hd)
    login(c, "ops@example.test", "OpsPassword99")
    assert c.get("/api/admin/orders").status_code == 200
    assert c.get("/api/admin/system/overview").status_code == 403
    assert c.post("/api/admin/system/backups", json={"confirmed": True}, headers=h(c)).status_code == 403
