"""商品图片：存储、校验、对外提供，以及从远端地址下载到本地。

* 图片一律保存在数据目录 uploads/products/<随机名>.<扩展名>（数据卷内，系统备份已包含 uploads/）；
  数据库 products.image 只记相对路径 products/<随机名>.<扩展名>，对外地址为 /uploads/products/...；
* 只接受 jpg / png / webp / gif（按文件头魔数判定，不信任扩展名与 Content-Type），≤5MB；
  未引入 Pillow，图片原样保存，不做缩放转码；
* 远端下载（上游导入、后台填图片 URL）复用 netguard 的出站防护（仅 http/https、公网地址、无重定向、超时、
  响应体上限），并额外校验状态码、Content-Type 与魔数；本站从不热链远端图片地址。
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urljoin

from flask import abort, request, send_file

from . import netguard
from .common import utc

log = logging.getLogger(__name__)

MAX_IMAGE = 5 * 1024 * 1024
TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}
NAME_RE = re.compile(r"products/[a-f0-9]{32}\.(jpg|png|webp|gif)")
DOWNLOAD_TIMEOUT = (5, 15)


def sniff(data):
    """Return the image extension from magic bytes, or None."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12: return None
    if data[:3] == b"\xff\xd8\xff": return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n": return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"): return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP": return "webp"
    return None


def ensure_schema(conn):
    """Idempotent migration: products.image column; drop the old buyer-visible 「上游货源」 badge."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    if "image" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN image TEXT NOT NULL DEFAULT ''")
    conn.execute("UPDATE products SET badge='' WHERE badge='上游货源'")


def upload_root(app):
    return Path(app.config["DATABASE"]).resolve().parent / "uploads"


def public_path(name):
    return "/uploads/" + name if name and NAME_RE.fullmatch(name) else ""


def absolute_url(app, name):
    path = public_path(name)
    return (str(app.config.get("PUBLIC_BASE_URL") or "").rstrip("/") + path) if path else ""


def save_bytes(app, data):
    """Validate and store image bytes. Returns the relative name or raises ValueError."""
    if not data: raise ValueError("图片为空")
    if len(data) > MAX_IMAGE: raise ValueError("图片不能超过 5MB")
    ext = sniff(data)
    if ext is None: raise ValueError("只支持 jpg / png / webp / gif 图片")
    folder = upload_root(app) / "products"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"products/{secrets.token_hex(16)}.{ext}"
    target = upload_root(app) / name
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(bytes(data)); os.replace(tmp, target)
    return name


def delete_if_unused(app, conn, name):
    if not name or not NAME_RE.fullmatch(name): return
    if conn.execute("SELECT 1 FROM products WHERE image=? LIMIT 1", (name,)).fetchone(): return
    if conn.execute("SELECT 1 FROM products WHERE instr(description, ?) > 0 LIMIT 1", ("/uploads/" + name,)).fetchone(): return  # used in a rich-text description
    try: (upload_root(app) / name).unlink()
    except OSError: pass


def resolve(base, src):
    """Absolute http(s) URL for an image field that may be relative to the remote site root."""
    if not isinstance(src, str): return ""
    src = src.strip()
    if not src or len(src) > 2048 or src.startswith("data:") or any(c in src for c in "\r\n\t\\ "): return ""
    if src.startswith("//"): src = "https:" + src
    url = urljoin(base.rstrip("/") + "/", src)
    return url if url.startswith(("http://", "https://")) else ""


def download(url, http=None):
    """Fetch one remote image through the SSRF guard. Returns bytes or raises ValueError."""
    http = http or netguard.request
    try:
        netguard.check_url(url)
        response = http("GET", url, timeout=DOWNLOAD_TIMEOUT, headers={"Accept": "image/webp,image/png,image/jpeg,image/gif"})
    except netguard.BlockedDestination as exc:
        raise ValueError(str(exc))
    except Exception as exc:
        raise ValueError(f"下载失败：{type(exc).__name__}")
    if getattr(response, "status_code", 0) != 200: raise ValueError(f"下载失败：HTTP {getattr(response, 'status_code', '?')}")
    ctype = str((getattr(response, "headers", None) or {}).get("Content-Type", "")).split(";")[0].strip().lower()
    if ctype not in TYPES.values() and ctype != "image/jpg": raise ValueError("远端不是图片")
    data = getattr(response, "content", b"") or b""
    if len(data) > MAX_IMAGE: raise ValueError("图片不能超过 5MB")
    if sniff(data) is None: raise ValueError("远端文件不是有效图片")
    return data


def fetch_and_store(app, url, http=None):
    """Download + store; returns relative name, or '' on any failure (never raises)."""
    if not url: return ""
    try:
        return save_bytes(app, download(url, http))
    except ValueError as exc:
        log.info("image_download_failed %s", exc)
        return ""
    except OSError:
        log.exception("image_store_failed")
        return ""


def register(app, services):
    ns = services.namespace
    db, transaction, fail, success, require_admin = ns["db"], ns["transaction"], ns["fail"], ns["success"], ns["require_admin"]

    @app.get("/uploads/<path:name>")
    def uploaded(name):
        if not NAME_RE.fullmatch(name or ""): abort(404)
        root = upload_root(app).resolve()
        path = (root / name).resolve()
        if root not in path.parents or not path.is_file(): abort(404)
        response = send_file(path, mimetype=TYPES[name.rsplit(".", 1)[1]], conditional=True, max_age=31536000)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response

    def audit(action, target):
        user = ns["current"]()
        db().execute("INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)", (user["id"] if user else None, action, str(target)[:120], utc()))

    def set_image(product_id, name):
        with transaction() as conn:
            row = conn.execute("SELECT image FROM products WHERE id=?", (product_id,)).fetchone()
            if not row:
                delete_if_unused(app, conn, name); fail("商品不存在", 404)
            old = row["image"]
            conn.execute("UPDATE products SET image=? WHERE id=?", (name, product_id))
            if old and old != name: delete_if_unused(app, conn, old)

    @app.route("/api/admin/products/<int:product_id>/image", methods=["POST", "DELETE"])
    def admin_product_image(product_id):
        require_admin()
        if not db().execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone(): fail("商品不存在", 404)
        if request.method == "DELETE":
            set_image(product_id, ""); audit("product.image.delete", product_id)
            return success(product=ns["product_view"](db().execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()))
        if request.mimetype == "application/json":
            data = request.get_json(silent=True)
            url = data.get("url") if isinstance(data, dict) else None
            if not isinstance(url, str) or not url.strip(): fail("请填写图片地址")
            ns["rate_limit"]("product-image-url", 60, 300)
            try: name = save_bytes(app, download(url.strip()))
            except ValueError as exc: fail("图片下载失败：" + str(exc))
        else:
            request.max_content_length = MAX_IMAGE + 64 * 1024
            if request.files:
                upload = next(iter(request.files.values()))
                raw = upload.read(MAX_IMAGE + 1)
            else:
                raw = request.get_data(cache=False)
            try: name = save_bytes(app, raw)
            except ValueError as exc: fail(str(exc))
        set_image(product_id, name); audit("product.image.save", product_id)
        return success(product=ns["product_view"](db().execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()))
