"""SSRF-safe outbound HTTP for supplier sites and payment gateways.

* only http/https, no userinfo, explicit timeouts, no redirects, environment proxies ignored;
* the host is resolved at connect time and the socket connects only to an address that is
  public (127/8, 10/8, 172.16/12, 192.168/16, 169.254/16, 100.64/10, ::1, fc00::/7, fe80::/10,
  multicast, reserved ... are all refused), so DNS rebinding cannot pivot into the LAN;
* TLS still verifies the original hostname; response bodies are capped.
"""
import ipaddress
import socket
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError
from urllib3.util.connection import create_connection

DEFAULT_TIMEOUT = (5, 20)
MAX_BODY = 8 * 1024 * 1024


class BlockedDestination(ValueError):
    pass


def is_public_ip(value):
    ip = ipaddress.ip_address(value)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_loopback and not ip.is_link_local and not ip.is_private


def public_addresses(host, port):
    try:
        rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise BlockedDestination('无法解析目标主机') from None
    addresses = list(dict.fromkeys(row[4][0] for row in rows))
    if not addresses or not all(is_public_ip(a) for a in addresses):
        raise BlockedDestination('目标地址指向内网、本机或保留地址，已拒绝')
    return addresses


def check_url(url):
    """Static validation (scheme, userinfo, literal private IPs). Returns the normalized URL."""
    if not isinstance(url, str) or len(url) > 2048:
        raise BlockedDestination('地址不合法')
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise BlockedDestination('地址不合法') from None
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise BlockedDestination('只允许不含账号信息的 http/https 地址')
    host = parts.hostname.lower()
    if host in ('localhost',) or host.endswith(('.localhost', '.local', '.internal')):
        raise BlockedDestination('目标地址指向内网、本机或保留地址，已拒绝')
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not is_public_ip(literal):
        raise BlockedDestination('目标地址指向内网、本机或保留地址，已拒绝')
    if port is not None and not 1 <= port <= 65535:
        raise BlockedDestination('端口不合法')
    return url.strip()


def _pinned(conn):
    port = conn.port or (443 if isinstance(conn, HTTPSConnection) else 80)
    for address in public_addresses(conn.host, port)[:4]:
        try:
            return create_connection((address, port), conn.timeout, source_address=conn.source_address, socket_options=conn.socket_options)
        except OSError:
            continue
    raise NewConnectionError(conn, 'restricted outbound connection failed')


class _HTTP(HTTPConnection):
    def _new_conn(self):
        try:
            return _pinned(self)
        except BlockedDestination as exc:
            raise NewConnectionError(self, str(exc)) from None


class _HTTPS(HTTPSConnection):
    def _new_conn(self):
        try:
            return _pinned(self)
        except BlockedDestination as exc:
            raise NewConnectionError(self, str(exc)) from None


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _HTTP


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _HTTPS


class _Adapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = dict(self.poolmanager.pool_classes_by_scheme)
        self.poolmanager.pool_classes_by_scheme['http'] = _HTTPPool
        self.poolmanager.pool_classes_by_scheme['https'] = _HTTPSPool


def request(method, url, *, timeout=DEFAULT_TIMEOUT, **kwargs):
    """Perform one guarded request. Never retries; raises BlockedDestination or requests errors."""
    check_url(url)
    kwargs['allow_redirects'] = False
    kwargs['stream'] = True
    with requests.Session() as session:
        session.trust_env = False
        adapter = _Adapter(max_retries=0)
        session.mount('http://', adapter); session.mount('https://', adapter)
        response = session.request(method, url, timeout=timeout, **kwargs)
        try:
            body = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                body.extend(chunk)
                if len(body) > MAX_BODY:
                    raise ValueError('响应过大')
            response._content = bytes(body)
            response._content_consumed = True
            return response
        finally:
            response.close()
