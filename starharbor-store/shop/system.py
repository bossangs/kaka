"""系统管理 / 搬家：一键备份与恢复、换域名、迁移向导。仅超级管理员（.env 中 ADMIN_EMAIL 对应的管理员）可用。

备份包格式（version 1）：
* 未加密：ZIP（.zip），内含 manifest.json、store.db（SQLite backup API 一致性快照）、uploads/（如存在）；
* 加密：  b"SHBK1" + 16 字节 salt + Fernet(scrypt(password, salt)) 加密的上述 ZIP（.shbk）。
manifest 记录格式、版本、创建时间、每个文件的 sha256 以及 APP_SECRET_KEY 指纹（不含密钥本身）。
后台加密保存的配置（支付、通知、SEO 密钥、上游凭据）都在数据库里，用 APP_SECRET_KEY 加密：
恢复到新服务器时必须沿用同一个 APP_SECRET_KEY，否则这些配置无法解密。
备份文件存放在数据目录 backups/（不在 static 目录下），下载需要管理员会话 + 5 分钟一次性令牌。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from flask import Response, g, request, session

from .common import APIError, number, text, utc

APP_VERSION = "2.0.0"
FORMAT = "starharbor-backup"
MAGIC = b"SHBK1"
CHUNK_MAX = 768 * 1024
UPLOAD_MAX = 2 * 1024 * 1024 * 1024
NAME_RE = re.compile(r"starharbor-\d{8}-\d{6}-[a-f0-9]{6}\.(zip|shbk)")
log = logging.getLogger(__name__)


def _key(password, salt):
    return base64.urlsafe_b64encode(Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(password.encode()))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def register(app, services):
    ns = services.namespace
    db, transaction, fail, body, success = ns["db"], ns["transaction"], ns["fail"], ns["body"], ns["success"]
    data_dir = Path(app.config["DATABASE"]).resolve().parent
    backup_dir = Path(app.config.get("BACKUP_DIR") or (data_dir / "backups")).resolve()
    upload_dir = data_dir / "uploads"
    staging = data_dir / ".restore"
    secret_fp = _sha(("fp:" + app.config["SECRET_KEY"]).encode())[:16]

    with app.app_context():
        db().execute("CREATE TABLE IF NOT EXISTS download_tokens(token_hash TEXT PRIMARY KEY,name TEXT NOT NULL,admin_id INTEGER NOT NULL,expires_epoch INTEGER NOT NULL)")
        row = db().execute("SELECT value FROM settings WHERE key='public_base_url'").fetchone()
        if row and row["value"]: app.config["PUBLIC_BASE_URL"] = row["value"]

    def require_super():
        user = ns["require_admin"]()
        if user["email"] != app.config.get("ADMIN_EMAIL", "").strip().lower():
            fail("仅超级管理员可使用系统管理", 403)
        return user

    def confirm(data, phrase=None):
        if data.get("confirmed") is not True: fail("该操作需要二次确认")
        if phrase and data.get("confirm_text") != phrase: fail(f"请输入“{phrase}”确认")

    def audit(user, action, target):
        db().execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (user["id"] if user else None, action, str(target)[:120], utc()))

    # ---------- backup ----------
    def snapshot_db(target):
        src = sqlite3.connect(app.config["DATABASE"], timeout=30)
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close(); src.close()

    def build_backup(password="", reason="manual"):
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        name = f"starharbor-{stamp}-{secrets.token_hex(3)}.{'shbk' if password else 'zip'}"
        with tempfile.TemporaryDirectory(dir=str(data_dir)) as tmp:
            dbfile = Path(tmp) / "store.db"; snapshot_db(dbfile)
            files = {"store.db": dbfile.read_bytes()}
            if upload_dir.is_dir():
                for path in sorted(upload_dir.rglob("*")):
                    if path.is_file(): files["uploads/" + path.relative_to(upload_dir).as_posix()] = path.read_bytes()
            manifest = {"format": FORMAT, "version": 1, "app_version": APP_VERSION, "created_at": utc(), "reason": reason,
                        "secret_fingerprint": secret_fp, "files": {k: _sha(v) for k, v in files.items()}}
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
                for k, v in files.items(): zf.writestr(k, v)
            payload = buf.getvalue()
        if password:
            salt = os.urandom(16)
            payload = MAGIC + salt + Fernet(_key(password, salt)).encrypt(payload)
        out = backup_dir / name
        tmp_out = out.with_suffix(out.suffix + ".part")
        tmp_out.write_bytes(payload); os.chmod(tmp_out, 0o600); tmp_out.replace(out)
        return name

    def backups():
        if not backup_dir.is_dir(): return []
        items = []
        for p in sorted(backup_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file() and NAME_RE.fullmatch(p.name):
                items.append({"name": p.name, "size": p.stat().st_size, "created_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).replace(microsecond=0).isoformat(), "encrypted": p.suffix == ".shbk"})
        return items

    def backup_path(name):
        if not isinstance(name, str) or not NAME_RE.fullmatch(name): fail("备份不存在", 404)
        path = backup_dir / name
        if not path.is_file(): fail("备份不存在", 404)
        return path

    def setting(key, default=""):
        row = db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def prune(keep):
        for item in backups()[keep:]:
            try: (backup_dir / item["name"]).unlink()
            except OSError: pass

    @app.get("/api/admin/system/backups")
    def sys_backups():
        require_super()
        return success(items=backups(), schedule={"interval_hours": int(setting("backup_interval_hours", "0") or 0), "keep": int(setting("backup_keep", "7") or 7)}, directory_hint="数据卷 backups/（不对外公开）")

    @app.post("/api/admin/system/backups")
    def sys_backup_create():
        user = require_super(); data = body(); confirm(data); ns["rate_limit"]("system-backup", 10, 300)
        password = data.get("password") or ""
        if password and (not isinstance(password, str) or not 8 <= len(password) <= 200): fail("备份密码长度需为 8 至 200 位")
        name = build_backup(password)
        audit(user, "system.backup.create", name)
        return success(name=name, items=backups())

    @app.delete("/api/admin/system/backups/<name>")
    def sys_backup_delete(name):
        user = require_super(); confirm(body())
        backup_path(name).unlink(); audit(user, "system.backup.delete", name)
        return success(items=backups())

    @app.put("/api/admin/system/backups/schedule")
    def sys_backup_schedule():
        user = require_super(); data = body(); confirm(data)
        hours = number(data.get("interval_hours"), 0, 24 * 30); keep = number(data.get("keep"), 1, 200)
        with transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO settings VALUES('backup_interval_hours',?)", (str(hours),))
            conn.execute("INSERT OR REPLACE INTO settings VALUES('backup_keep',?)", (str(keep),))
        audit(user, "system.backup.schedule", f"{hours}h/{keep}")
        return success(schedule={"interval_hours": hours, "keep": keep})

    @app.post("/api/admin/system/backups/<name>/token")
    def sys_backup_token(name):
        user = require_super(); confirm(body()); backup_path(name)
        token = secrets.token_urlsafe(32)
        with transaction() as conn:
            conn.execute("DELETE FROM download_tokens WHERE expires_epoch<?", (int(time.time()),))
            conn.execute("INSERT INTO download_tokens VALUES(?,?,?,?)", (_sha(token.encode()), name, user["id"], int(time.time()) + 300))
        audit(user, "system.backup.download-token", name)
        return success(url="/api/admin/system/download/" + token, expires_in=300)

    @app.get("/api/admin/system/download/<token>")
    def sys_backup_download(token):
        user = require_super()
        with transaction() as conn:
            row = conn.execute("SELECT * FROM download_tokens WHERE token_hash=?", (_sha(token.encode()),)).fetchone()
            conn.execute("DELETE FROM download_tokens WHERE token_hash=?", (_sha(token.encode()),))
        if not row or row["expires_epoch"] < time.time() or row["admin_id"] != user["id"]: fail("下载链接无效或已过期", 404)
        path = backup_path(row["name"])
        from flask import send_file
        response = send_file(path, as_attachment=True, download_name=path.name, mimetype="application/octet-stream", max_age=0)
        response.headers["Cache-Control"] = "no-store"
        return response

    # ---------- restore (chunked upload) ----------
    def upload_dir_for(uid):
        if not re.fullmatch(r"[a-f0-9]{32}", uid or ""): fail("上传会话不存在", 404)
        path = staging / uid
        if not (path / "meta.json").is_file(): fail("上传会话不存在", 404)
        return path

    @app.post("/api/admin/system/restore/init")
    def sys_restore_init():
        user = require_super(); data = body()
        size = number(data.get("size"), 1, UPLOAD_MAX)
        digest_hex = text(data.get("sha256", ""), 64).lower()
        if not re.fullmatch(r"[a-f0-9]{64}", digest_hex): fail("缺少文件 sha256")
        if staging.is_dir():
            for old in staging.iterdir():  # drop abandoned sessions older than a day
                if old.is_dir() and time.time() - old.stat().st_mtime > 86400: shutil.rmtree(old, ignore_errors=True)
        uid = secrets.token_hex(16); path = staging / uid; path.mkdir(parents=True, mode=0o700)
        (path / "meta.json").write_text(json.dumps({"size": size, "sha256": digest_hex, "admin": user["id"], "received": 0}))
        (path / "upload.bin").write_bytes(b"")
        audit(user, "system.restore.init", uid)
        return success(upload_id=uid, chunk_size=512 * 1024)

    @app.put("/api/admin/system/restore/<uid>/chunk")
    def sys_restore_chunk(uid):
        user = require_super(); path = upload_dir_for(uid)
        meta = json.loads((path / "meta.json").read_text())
        if meta["admin"] != user["id"]: fail("上传会话不存在", 404)
        try: offset = int(request.args.get("offset", "-1"))
        except ValueError: fail("偏移量不合法")
        chunk = request.get_data(cache=False)
        if not chunk or len(chunk) > CHUNK_MAX: fail("分块大小不合法")
        if offset != meta["received"]: return success(received=meta["received"], resend_from=meta["received"])  # resumable
        if meta["received"] + len(chunk) > meta["size"]: fail("上传数据超过声明大小")
        with open(path / "upload.bin", "ab") as fh: fh.write(chunk)
        meta["received"] += len(chunk); (path / "meta.json").write_text(json.dumps(meta))
        return success(received=meta["received"])

    def open_package(raw, password):
        if raw.startswith(MAGIC):
            if not password: fail("该备份已加密，请输入备份密码")
            salt, token = raw[5:21], raw[21:]
            try: raw = Fernet(_key(password, salt)).decrypt(token)
            except InvalidToken: fail("备份密码错误或文件已损坏")
        try: zf = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile: fail("不是有效的星屿备份包")
        names = set(zf.namelist())
        if "manifest.json" not in names or "store.db" not in names: fail("备份包缺少 manifest 或数据库")
        try: manifest = json.loads(zf.read("manifest.json"))
        except ValueError: fail("备份清单损坏")
        if manifest.get("format") != FORMAT or manifest.get("version") != 1: fail("不支持的备份格式或版本")
        files = manifest.get("files") or {}
        for name, expected in files.items():
            if name not in names or ".." in name or name.startswith("/"): fail("备份清单与内容不一致")
            if _sha(zf.read(name)) != expected: fail(f"文件校验失败：{name}")
        if set(files) != names - {"manifest.json"}: fail("备份包含清单外文件")
        return manifest, zf

    @app.post("/api/admin/system/restore/<uid>/finish")
    def sys_restore_finish(uid):
        user = require_super(); data = body(); confirm(data, "恢复备份")
        path = upload_dir_for(uid); meta = json.loads((path / "meta.json").read_text())
        if meta["admin"] != user["id"]: fail("上传会话不存在", 404)
        raw = (path / "upload.bin").read_bytes()
        if len(raw) != meta["size"] or _sha(raw) != meta["sha256"]: fail("上传文件不完整或 sha256 不一致，请重新上传")
        manifest, zf = open_package(raw, data.get("password") or "")
        restored = path / "restore.db"; restored.write_bytes(zf.read("store.db"))
        check = sqlite3.connect(restored)
        try:
            ok = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not ok or not {"users", "orders", "products"} <= tables: fail("备份数据库校验失败")
            has_admin = check.execute("SELECT 1 FROM users WHERE email=? AND role='admin'", (app.config["ADMIN_EMAIL"].strip().lower(),)).fetchone()
        finally:
            check.close()
        if not has_admin: fail("备份中没有当前 ADMIN_EMAIL 对应的管理员；请先在 .env 中改成备份里的管理员邮箱再恢复，否则重启后无法登录")
        warning = "" if manifest.get("secret_fingerprint") == secret_fp else "备份来自不同的 APP_SECRET_KEY：支付/通知/上游等加密配置将无法解密，需要重新填写。"
        safety = build_backup("", reason="pre-restore")
        # Copy the verified snapshot into the live database through the backup API (atomic page copy, WAL-safe).
        live = g.pop("db", None)
        if live is not None: live.close()
        src = sqlite3.connect(restored); dst = sqlite3.connect(app.config["DATABASE"], timeout=30)
        try: src.backup(dst)
        finally: dst.close(); src.close()
        for name in manifest["files"]:
            if name.startswith("uploads/"):
                target = (upload_dir / name[len("uploads/"):]).resolve()
                if upload_dir.resolve() not in target.parents: continue
                target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(zf.read(name))
        shutil.rmtree(path, ignore_errors=True)
        migrate()
        audit(user, "system.restore.finish", f"{manifest.get('created_at')} safety={safety}")
        session.clear()
        return success(relogin=True, safety_backup=safety, warning=warning, backup_created_at=manifest.get("created_at"))

    def migrate():
        """Bring a restored (possibly older) database up to the current schema."""
        conn = sqlite3.connect(app.config["DATABASE"], timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript((services.root / "shop/schema.sql").read_text())
            conn.executescript((services.root / "shop/wallet_schema.sql").read_text())
            from . import slugs, supply, upstream
            conn.executescript(supply.SCHEMA); conn.executescript(upstream.SCHEMA)
            conn.execute("BEGIN IMMEDIATE"); slugs.ensure_schema(conn); conn.execute("COMMIT")
            from . import images
            conn.execute("BEGIN IMMEDIATE"); images.ensure_schema(conn); upstream.ensure_columns(conn); conn.execute("COMMIT")
            from . import security
            security.ensure_schema(conn)
            row = conn.execute("SELECT value FROM settings WHERE key='public_base_url'").fetchone()
            if row and row["value"]: app.config["PUBLIC_BASE_URL"] = row["value"]
        finally:
            conn.close()

    # ---------- domain ----------
    def normalize_base(value):
        value = text(value or "", 300).rstrip("/")
        p = urlsplit(value)
        if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ("", "/"):
            fail("站点地址必须是不含路径的 http(s) 地址，如 https://shop.example.com")
        return f"{p.scheme}://{p.netloc}"

    def checklist(base):
        status = {r["id"]: r for r in ns["payments"].payment_status()} if "payments" in ns else {}
        rows = []
        for pid, label in (("alipay", "支付宝开放平台"), ("wechat", "微信支付商户平台"), ("paypal", "PayPal Webhook"), ("bepusdt", "BEpusdt 网关"), ("epay", "易支付商户后台")):
            on = any(k == pid or k.startswith(pid + "_") for k, v in status.items() if v.get("enabled"))
            rows.append({"item": label, "url": f"{base}/api/payments/notify/{pid}", "enabled": on,
                         "action": "异步通知地址随订单自动下发；仍需在商户后台更新授权域名/回调白名单" if pid in ("alipay", "wechat", "epay", "bepusdt") else "在 PayPal 开发者后台把 Webhook 改为新地址并更新 PAYPAL_WEBHOOK_ID"})
        resellers = db().execute("SELECT count(*) FROM reseller_accounts").fetchone()[0]
        upstreams = db().execute("SELECT count(*) FROM upstream_sites WHERE active=1").fetchone()[0]
        rows.append({"item": f"下游对接商户（{resellers} 个）", "url": base, "enabled": resellers > 0, "action": "通知对接方把货源地址改为新域名（API 根地址）"})
        rows.append({"item": f"上游站点（{upstreams} 个）", "url": "", "enabled": upstreams > 0, "action": "若上游登记了本站 IP 白名单，服务器换 IP 后需让上游更新"})
        rows.append({"item": "SEO / 搜索引擎", "url": f"{base}/sitemap.xml", "enabled": True, "action": "在站长平台提交新站点与 sitemap；canonical 与 sitemap 已自动使用新地址"})
        rows.append({"item": "反向代理与证书", "url": base, "enabled": True, "action": "Caddy/Nginx 站点块改为新域名并签发证书；DNS A/AAAA 指向本服务器"})
        return rows

    @app.get("/api/admin/system/domain")
    def sys_domain():
        require_super()
        base = app.config["PUBLIC_BASE_URL"]
        return success(current=base, override=setting("public_base_url", ""), env_value=os.environ.get("PUBLIC_BASE_URL", ""), checklist=checklist(base))

    def self_check(base):
        from . import netguard
        try:
            r = netguard.request("GET", base + "/health", timeout=(5, 8))
            ok = r.status_code == 200 and r.json().get("service") == "starharbor"
            return {"ok": ok, "detail": "健康检查通过" if ok else f"返回状态 {r.status_code}，不是本站健康检查"}
        except Exception as exc:
            return {"ok": False, "detail": f"无法访问 {base}/health：{exc}"[:300]}
    app.extensions["system_self_check"] = self_check

    @app.post("/api/admin/system/domain/check")
    def sys_domain_check():
        require_super(); ns["rate_limit"]("system-domain-check", 20, 300)
        base = normalize_base(body().get("url"))
        return success(url=base, check=app.extensions["system_self_check"](base), checklist=checklist(base))

    @app.put("/api/admin/system/domain")
    def sys_domain_save():
        user = require_super(); data = body(); confirm(data)
        if data.get("reset") is True:
            with transaction() as conn: conn.execute("DELETE FROM settings WHERE key='public_base_url'")
            app.config["PUBLIC_BASE_URL"] = os.environ.get("PUBLIC_BASE_URL", app.config["PUBLIC_BASE_URL"]).rstrip("/") or app.config["PUBLIC_BASE_URL"]
            audit(user, "system.domain.reset", app.config["PUBLIC_BASE_URL"])
            return sys_domain()
        base = normalize_base(data.get("url"))
        result = app.extensions["system_self_check"](base)
        if not result["ok"] and data.get("force") is not True:
            fail("连通性自检未通过：" + result["detail"] + "。确认 DNS 与反向代理已就绪后再保存，或勾选强制保存。", 409)
        with transaction() as conn: conn.execute("INSERT OR REPLACE INTO settings VALUES('public_base_url',?)", (base,))
        app.config["PUBLIC_BASE_URL"] = base
        if base.startswith("https://"): app.config["SESSION_COOKIE_SECURE"] = True
        audit(user, "system.domain.save", base)
        return success(current=base, check=result, checklist=checklist(base))

    # ---------- migration wizard ----------
    @app.get("/api/admin/system/overview")
    def sys_overview():
        require_super()
        dbpath = Path(app.config["DATABASE"])
        sizes = {s: (dbpath.parent / (dbpath.name + s)).stat().st_size for s in ("", "-wal", "-shm") if (dbpath.parent / (dbpath.name + s)).exists()}
        tables = []
        for (name,) in db().execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            tables.append({"name": name, "rows": db().execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]})
        disk = shutil.disk_usage(str(data_dir))
        backup_bytes = sum(b["size"] for b in backups())
        quick = db().execute("PRAGMA quick_check").fetchone()[0]
        journal = db().execute("PRAGMA journal_mode").fetchone()[0]
        base = app.config["PUBLIC_BASE_URL"]
        health = [
            {"name": "数据库完整性", "ok": quick == "ok", "detail": quick},
            {"name": "WAL 日志模式", "ok": journal == "wal", "detail": journal},
            {"name": "HTTPS 公开地址", "ok": base.startswith("https://"), "detail": base},
            {"name": "根密钥长度", "ok": len(app.config["SECRET_KEY"]) >= 32, "detail": "≥32 位" if len(app.config["SECRET_KEY"]) >= 32 else "过短"},
            {"name": "磁盘剩余空间", "ok": disk.free > 1024 ** 3, "detail": f"{disk.free // 1024 ** 2} MB 可用"},
            {"name": "最近备份", "ok": bool(backups()), "detail": backups()[0]["created_at"] if backups() else "还没有备份"},
        ]
        install = ["# 1. 新服务器安装 Docker 与 Compose 插件（Debian/Ubuntu）", "curl -fsSL https://get.docker.com | sh",
                   "# 2. 上传源码包并解压到 /opt/starharbor-store，进入目录", "cd /opt/starharbor-store",
                   "# 3. 复制旧服务器的 .env（必须保留相同 APP_SECRET_KEY 与 ADMIN_EMAIL）", "chmod 600 .env",
                   "# 4. 启动", "docker compose up -d --build", "curl -fsS http://127.0.0.1:8080/health"]
        steps = ["在旧站「一键备份」生成备份（建议设置备份密码）并下载到本地。", "按上方命令在新服务器安装并启动，沿用旧的 .env。",
                 "用 ADMIN_EMAIL 登录新站后台 → 系统管理 → 一键恢复，上传备份包并输入密码。", "恢复完成后重新登录，检查订单、商品、支付配置。",
                 "把 DNS 指向新服务器，配置 Caddy/Nginx 证书，然后在「换域名」中自检并保存新地址。", "按清单去各支付商户后台与上下游对接方更新回调/地址。"]
        return success(version=APP_VERSION, database={"path_hint": "数据卷 store.db", "bytes": sizes, "total_bytes": sum(sizes.values())}, tables=tables,
                       disk={"total": disk.total, "used": disk.used, "free": disk.free, "backups_bytes": backup_bytes}, health=health, install_commands=install, import_steps=steps,
                       public_base_url=base, secret_fingerprint=secret_fp)

    ns.update(system_build_backup=build_backup, system_prune=prune, system_setting=setting)
    app.extensions["system_backup_tick"] = lambda: backup_tick()

    def backup_tick():
        hours = int(setting("backup_interval_hours", "0") or 0)
        if hours <= 0: return
        latest = next((b for b in backups()), None)
        if latest and time.time() - datetime.fromisoformat(latest["created_at"]).timestamp() < hours * 3600: return
        build_backup("", reason="scheduled"); prune(int(setting("backup_keep", "7") or 7))


def start_scheduler(app):
    if app.config.get("TESTING"): return None
    import threading

    def run():
        while True:
            time.sleep(600)
            try:
                with app.app_context(): app.extensions["system_backup_tick"]()
            except Exception:
                log.error("backup_tick_error")
    thread = threading.Thread(target=run, name="backups", daemon=True); thread.start(); return thread
