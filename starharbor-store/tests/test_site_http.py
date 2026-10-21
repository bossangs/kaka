import ipaddress
from types import SimpleNamespace

import pytest

from shop.common import APIError
from shop import site_http


def app(**config):
    return SimpleNamespace(config={"TESTING": False, "EXTERNAL_SITES_NETWORK_ENABLED": False, **config})


def site(protocol="dujiao_next", origin="https://example.com"):
    return {"protocol": protocol, "origin": origin}


def test_network_disabled_and_testing_does_not_bypass():
    with pytest.raises(APIError) as exc:
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {}, app(TESTING=True))
    assert exc.value.status == 503


def test_explicit_mock_only_testing_and_dict_result():
    calls = []
    def transport(*args):
        calls.append(args)
        return {"ok": True}
    a = app(TESTING=True, EXTERNAL_SITES_TEST_TRANSPORT=transport)
    assert site_http.send(site(), "POST", "/api/v1/upstream/ping", {"x": 1}, b"", {"X": "y"}, a) == {"ok": True}
    assert calls[0][1:] == ("POST", "/api/v1/upstream/ping", {"x": 1}, b"", {"X": "y"})
    with pytest.raises(APIError) as exc:
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {}, app(EXTERNAL_SITES_TEST_TRANSPORT=transport))
    assert exc.value.status == 503


def test_allowlist_rejects_write_and_binds_method():
    a = app(EXTERNAL_SITES_NETWORK_ENABLED=True)
    with pytest.raises(APIError):
        site_http.send(site(), "POST", "/api/v1/upstream/products", {}, b"", {}, a)
    with pytest.raises(APIError):
        site_http.send(site(), "GET", "/api/v1/upstream/products/abc", {}, b"", {}, a)
    with pytest.raises(APIError):
        site_http.send(site("acg_faka"), "GET", "/shared/commodity/item", {}, b"", {}, a)


def test_ssrf_dns_rejects_loopback_and_mixed_dns(monkeypatch):
    a = app(EXTERNAL_SITES_NETWORK_ENABLED=True)
    monkeypatch.setattr(site_http.socket, "getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(APIError):
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {}, a)
    monkeypatch.setattr(site_http.socket, "getaddrinfo", lambda *args, **kwargs: [
        (2, 1, 6, "", ("93.184.216.34", 443)), (2, 1, 6, "", ("10.0.0.1", 443))])
    with pytest.raises(APIError):
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {}, a)


def test_transport_pins_ip_tls_host_and_exact_body(monkeypatch):
    captured = {}
    monkeypatch.setattr(site_http.socket, "getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))])
    class Response:
        status = 200
        sent = False
        def read(self, n):
            if self.sent:
                return b""
            self.sent = True
            return b'{"ok":true}'
    class Pool:
        def __init__(self, *args, **kwargs): captured["pool"] = (args, kwargs)
        def request(self, *args, **kwargs): captured["request"] = (args, kwargs); return Response()
    monkeypatch.setattr(site_http.urllib3, "HTTPSConnectionPool", Pool)
    result = site_http.send(site("acg_faka"), "POST", "/shared/commodity/item", {"a": "b"}, b"\x00raw", {"X-Signature": "s"}, app(EXTERNAL_SITES_NETWORK_ENABLED=True))
    assert result == {"ok": True}
    args, kwargs = captured["pool"]
    assert args == ("93.184.216.34",)
    assert kwargs["assert_hostname"] == "example.com" and kwargs["server_hostname"] == "example.com"
    assert kwargs["cert_reqs"] == "CERT_REQUIRED"
    reqargs, reqkwargs = captured["request"]
    assert reqargs[:2] == ("POST", "/shared/commodity/item?a=b")
    assert reqkwargs["body"] == b"\x00raw" and reqkwargs["headers"]["Host"] == "example.com"
    assert reqkwargs["redirect"] is False and reqkwargs["retries"] is False


def test_redirect_invalid_json_and_oversize_are_fixed_errors(monkeypatch):
    monkeypatch.setattr(site_http.socket, "getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))])
    class Pool:
        payload = b"{}"
        status = 302
        def __init__(self, *a, **k): pass
        def request(self, *a, **k):
            return SimpleNamespace(status=self.status, data=self.payload)
    monkeypatch.setattr(site_http.urllib3, "HTTPSConnectionPool", Pool)
    a = app(EXTERNAL_SITES_NETWORK_ENABLED=True)
    with pytest.raises(APIError) as e1:
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {}, a)
    assert e1.value.status == 502 and "example.com" not in e1.value.message
    Pool.status, Pool.payload = 200, b"[]"
    with pytest.raises(APIError):
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {}, a)
    Pool.payload = b"x" * (2 * 1024 * 1024 + 1)
    with pytest.raises(APIError):
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {}, a)


def test_origin_validation_and_product_numeric(monkeypatch):
    a = app(EXTERNAL_SITES_NETWORK_ENABLED=True)
    for origin in ("http://example.com", "https://user:pass@example.com", "https://example.com/a", "https://127.0.0.1"):
        with pytest.raises(APIError):
            site_http.send(site(origin=origin), "GET", "/api/v1/upstream/categories", {}, b"", {}, a)
    monkeypatch.setattr(site_http.socket, "getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))])
    class Pool:
        def __init__(self, *a, **k): pass
        def request(self, *a, **k): return SimpleNamespace(status=200, data=b'{"id":1}')
    monkeypatch.setattr(site_http.urllib3, "HTTPSConnectionPool", Pool)
    assert site_http.send(site(), "GET", "/api/v1/upstream/products/42", {}, b"", {}, a) == {"id": 1}


def test_testing_mock_still_rejects_order_trade_query_and_draft_paths():
    calls = []

    def transport(*args):
        calls.append(args)
        return {"ok": True}

    a = app(TESTING=True, EXTERNAL_SITES_TEST_TRANSPORT=transport)
    for path in ("/orders", "/trade", "/query", "/draft",
                 "/api/orders", "/api/trade", "/api/query", "/api/draft"):
        with pytest.raises(APIError) as exc:
            site_http.send(site(), "POST", path, {}, b"", {}, a)
        assert exc.value.status == 403
    assert calls == []


@pytest.mark.parametrize("address", [
    "224.0.0.1", "0.0.0.0", "240.0.0.1", "fe80::1%eth0",
])
def test_dns_rejects_multicast_unspecified_reserved_and_scoped(monkeypatch, address):
    monkeypatch.setattr(site_http.socket, "getaddrinfo",
                        lambda *args, **kwargs: [(2, 1, 6, "", (address, 443))])
    with pytest.raises(APIError):
        site_http.send(site(), "GET", "/api/v1/upstream/categories", {}, b"", {},
                       app(EXTERNAL_SITES_NETWORK_ENABLED=True))
