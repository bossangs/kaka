"""Restricted HTTPS transport for read-only external site protocols."""
import ipaddress
import json
import re
import socket
import time
from urllib.parse import quote, urlencode, urlsplit

import certifi
import urllib3
from urllib3.util import Timeout

from .common import APIError

MAX_BYTES = 2 * 1024 * 1024
RESPONSE_BUDGET_SECONDS = 15

_ALLOWLIST = {
    "dujiao_next": {
        "POST": {"/api/v1/upstream/ping"},
        "GET": {"/api/v1/upstream/categories", "/api/v1/upstream/products"},
    },
    "acg_faka": {
        "POST": {"/shared/commodity/items", "/shared/commodity/item",
                 "/shared/commodity/inventoryState", "/shared/commodity/inventory",
                 "/shared/commodity/stock", "/shared/commodity/valuation"},
    },
}


def _fail(message, status=502):
    raise APIError(message, status)


def _origin(site):
    if not isinstance(site, dict):
        _fail("外部站点配置无效", 400)
    value = site.get("origin", site.get("base_url"))
    if not isinstance(value, str) or not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        _fail("外部站点 origin 无效", 400)
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (ValueError, UnicodeError):
        _fail("外部站点 origin 无效", 400)
    if (parsed.scheme.lower() != "https" or not parsed.hostname or port not in (None, 443)
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        _fail("外部站点 origin 必须是 HTTPS origin", 400)
    raw_host = parsed.hostname.rstrip(".").lower()
    if not raw_host or any(ord(c) < 32 or ord(c) == 127 for c in raw_host):
        _fail("外部站点 hostname 无效", 400)
    try:
        host = raw_host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        _fail("外部站点 hostname 无效", 400)
    if not host or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-:" for c in host):
        _fail("外部站点 hostname 无效", 400)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (not ip.is_global or ip.is_multicast or ip.is_unspecified
                           or ip.is_reserved):
        _fail("外部站点地址不允许", 400)
    return host


def _check_dns(host):
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, socket.gaierror):
        _fail("外部站点地址解析失败")
    addresses = []
    for info in infos:
        address = info[4][0]
        if "%" in address:
            _fail("外部站点地址不允许")
        try:
            ip = ipaddress.ip_address(address)
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
        except ValueError:
            _fail("外部站点地址解析失败")
        if (not ip.is_global or ip.is_multicast or ip.is_unspecified
                or ip.is_reserved):
            _fail("外部站点地址不允许")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        _fail("外部站点地址解析失败")
    return addresses[0]


def _allowed(protocol, method, path):
    if not isinstance(method, str):
        _fail("外部站点请求参数无效", 400)
    method = method.upper()
    if not isinstance(path, str) or "?" in path or "#" in path or not path.startswith("/"):
        _fail("外部站点路径不允许", 400)
    paths = _ALLOWLIST.get(protocol, {}).get(method, set())
    if protocol == "dujiao_next" and method == "GET" and path.startswith("/api/v1/upstream/products/"):
        suffix = path.rsplit("/", 1)[-1]
        if re.fullmatch(r"[0-9]+", suffix):
            paths = paths | {path}
    if path not in paths:
        _fail("外部站点操作不允许", 403)
    return method


def _read_response(response, deadline=None):
    try:
        if hasattr(response, "read"):
            chunks, total = [], 0
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    _fail("外部站点响应超时")
                chunk = response.read(min(65536, MAX_BYTES + 1 - total))
                if deadline is not None and time.monotonic() > deadline:
                    _fail("外部站点响应超时")
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode()
                total += len(chunk)
                if total > MAX_BYTES:
                    _fail("外部站点响应过大")
                chunks.append(chunk)
            raw = b"".join(chunks)
        else:
            raw = response.data
            if isinstance(raw, str):
                raw = raw.encode()
            if len(raw) > MAX_BYTES:
                _fail("外部站点响应过大")
        status = int(response.status)
    except APIError:
        raise
    except Exception:
        _fail("外部站点响应无效")
    if status < 200 or status >= 300:
        _fail("外部站点请求失败")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        _fail("外部站点返回无效")
    if not isinstance(value, dict):
        _fail("外部站点返回无效")
    return value


def send(site: dict, method: str, path: str, query: dict, body: bytes, headers: dict, app) -> dict:
    """Send one strictly allowlisted request, or use an explicitly injected test transport."""
    testing = bool(app.config.get("TESTING", False))
    callback = app.config.get("EXTERNAL_SITES_TEST_TRANSPORT")
    protocol = site.get("protocol") if isinstance(site, dict) else None
    if protocol not in _ALLOWLIST:
        _fail("外部站点协议不允许", 400)
    method = _allowed(protocol, method, path)
    if not isinstance(query, dict) or not isinstance(body, bytes) or not isinstance(headers, dict):
        _fail("外部站点请求参数无效", 400)
    if protocol == "dujiao_next" and method == "POST" and path == "/api/v1/upstream/ping" and body:
        _fail("外部站点请求体不允许", 400)
    if len(body) > MAX_BYTES:
        _fail("外部站点请求过大", 400)
    host = _origin(site)
    target = path
    if query:
        try:
            target += "?" + urlencode(query, doseq=True)
        except (TypeError, ValueError):
            _fail("外部站点查询参数无效", 400)
    if len(target.encode("utf-8")) > MAX_BYTES:
        _fail("外部站点请求过大", 400)
    if testing and callable(callback):
        result = callback(site, method, path, query, body, headers)
        if not isinstance(result, dict):
            _fail("外部站点返回无效")
        return result
    if callback is not None and not testing:
        _fail("外部站点测试传输仅限测试环境", 503)
    if not app.config.get("EXTERNAL_SITES_NETWORK_ENABLED", False):
        _fail("外部站点网络功能未启用", 503)
    ip = _check_dns(host)
    outbound = dict(headers)
    outbound["Host"] = host
    try:
        pool = urllib3.HTTPSConnectionPool(
            ip, port=443, cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(),
            assert_hostname=host, server_hostname=host, retries=False,
        )
        response = pool.request(
            method, target, body=body, headers=outbound,
            timeout=Timeout(connect=3, read=8), retries=False, redirect=False,
            preload_content=False,
        )
        try:
            return _read_response(response, time.monotonic() + RESPONSE_BUDGET_SECONDS)
        finally:
            for closer in (getattr(response, "close", None), getattr(response, "release_conn", None)):
                if callable(closer):
                    try:
                        closer()
                    except Exception:
                        pass
    except APIError:
        raise
    except Exception:
        _fail("外部站点请求失败")
    finally:
        closer = getattr(locals().get("pool"), "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass
