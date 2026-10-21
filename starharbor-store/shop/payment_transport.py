"""Restricted HTTPS transport for the administrator-selected BEpusdt host.
DNS is checked at connect time and the socket connects only to the checked public
IP. TLS still validates the original hostname; environment proxies are ignored.
"""
import ipaddress
import socket
import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError
from urllib3.util.connection import create_connection


def public_addresses(host, port=443):
    try:
        rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(row[4][0] for row in rows))
        if not addresses: raise ValueError('empty resolution')
        for value in addresses:
            ip = ipaddress.ip_address(value)
            if not ip.is_global or ip.is_multicast:
                raise ValueError('non-public destination')
        return addresses
    except (OSError, ValueError) as exc:
        raise ValueError('BEpusdt gateway must resolve exclusively to public IPs') from None


class PublicHTTPSConnection(HTTPSConnection):
    def _new_conn(self):
        try:
            addresses = public_addresses(self.host, self.port or 443)
            for address in addresses:
                try:
                    return create_connection((address, self.port or 443), self.timeout,
                        source_address=self.source_address, socket_options=self.socket_options)
                except OSError:
                    continue
        except ValueError:
            pass
        raise NewConnectionError(self, 'restricted payment gateway connection failed')


class PublicHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = PublicHTTPSConnection


class PublicHTTPSAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        # Do not mutate urllib3's process-global scheme mapping.
        self.poolmanager.pool_classes_by_scheme = dict(self.poolmanager.pool_classes_by_scheme)
        self.poolmanager.pool_classes_by_scheme['https'] = PublicHTTPSPool


def post(url, **kwargs):
    from urllib.parse import urlsplit
    p = urlsplit(url)
    if p.scheme != 'https' or p.port not in (None, 443) or not p.hostname or p.username or p.password:
        raise ValueError('BEpusdt requires an HTTPS gateway on port 443')
    kwargs['allow_redirects'] = False
    kwargs['stream'] = True
    with requests.Session() as session:
        session.trust_env = False
        session.mount('https://', PublicHTTPSAdapter(max_retries=0))
        response = session.post(url, **kwargs)
        try:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                body.extend(chunk)
                if len(body) > 1024 * 1024:
                    raise ValueError('payment gateway response too large')
            response._content = bytes(body)
            response._content_consumed = True
            return response
        finally:
            response.close()
