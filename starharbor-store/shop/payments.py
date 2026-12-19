"""Original STARHARBOR payment adapters.

No provider is simulated: disabled or incomplete credentials always fail closed.
The module deliberately keeps provider-specific wire formats here; callers only
consume the normalized events documented in SPEC.md.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import uuid
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlencode, urlsplit

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_TIMEOUT = (3.05, 12)
_WINDOW = 300


def _env(name: str, default: str = "") -> str:
    from flask import has_app_context
    if has_app_context():
        try:
            from .payment_config import runtime_value
            return str(runtime_value(name, default)).strip()
        except Exception:
            return default
    value = os.getenv(name, default).strip()
    if name.endswith(("PRIVATE_KEY", "PUBLIC_KEY")) and "-----BEGIN" in value:
        value = value.replace("\\n", "\n")
    return value


def _enabled(provider: str) -> bool:
    try:
        from .payment_config import status
        from flask import has_app_context
        if has_app_context():
            return next((row['enabled'] for row in status() if row['id'] == provider), False)
    except Exception:
        return False
    return _env(f"{provider.upper()}_ENABLED", "false").lower() == "true"


def _require(provider: str) -> None:
    if not _enabled(provider):
        raise ValueError(f"{provider} payment is disabled")


def _https(url: str, *, provider: str = "", paypal_sandbox: bool = False) -> str:
    try:
        parsed = urlsplit(str(url)); host = (parsed.hostname or "").lower(); port = parsed.port
    except ValueError as exc: raise ValueError("invalid payment endpoint") from exc
    if parsed.scheme.lower() != "https" or parsed.username or parsed.password or port not in (None, 443):
        raise ValueError("payment endpoint must use an allowlisted HTTPS origin")
    allowed = {"alipay": {"openapi.alipay.com", "openapi-sandbox.dl.alipaydev.com"}, "wechat": {"api.mch.weixin.qq.com", "api2.mch.weixin.qq.com"}, "paypal": {"api-m.paypal.com"} if not paypal_sandbox else {"api-m.sandbox.paypal.com"}}.get(provider)
    if allowed is not None and host not in allowed: raise ValueError("payment endpoint is not allowlisted")
    return str(url)


def _post(url: str, **kwargs: Any) -> requests.Response:
    kwargs.setdefault("timeout", _TIMEOUT)
    kwargs.setdefault("allow_redirects", False)
    try:
        response = requests.post(url, **kwargs)
        response.raise_for_status()
        return response
    except requests.RequestException as exc:
        raise ValueError("payment provider request failed") from exc


def _json(response: requests.Response) -> dict[str, Any]:
    try:
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError("payment provider returned invalid JSON") from exc


def _amount(payment: Mapping[str, Any]) -> tuple[int, str]:
    try:
        cents = int(payment["amount_cents"])
        currency = str(payment["currency"]).upper()
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid payment amount") from exc
    if cents < 0 or not currency:
        raise ValueError("invalid payment amount")
    return cents, currency


def payment_status() -> list[dict[str, Any]]:
    """Return configured/enabled status without exposing secret values."""
    from flask import has_app_context
    if has_app_context():
        from .payment_config import status, SPECS
        try:
            return status()
        except Exception:
            return [{'id':key,'name':spec['name'],'enabled':False,'configured':False,'missing':['CONFIG_UNAVAILABLE']} for key,spec in SPECS.items()]
    rows = []
    specs = {
        "alipay": ["ALIPAY_APP_ID", "ALIPAY_PRIVATE_KEY", "ALIPAY_PUBLIC_KEY", "ALIPAY_ENDPOINT"],
        "wechat": ["WECHAT_APPID", "WECHAT_MCHID", "WECHAT_SERIAL_NO", "WECHAT_PRIVATE_KEY", "WECHAT_API_V3_KEY", "WECHAT_PLATFORM_PUBLIC_KEY", "WECHAT_ENDPOINT"],
        "paypal": ["PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_WEBHOOK_ID", "PAYPAL_API_BASE", "PAYPAL_CNY_PER_USD"],
    }
    names = {"alipay": "支付宝", "wechat": "微信支付", "paypal": "PayPal"}
    for provider, required in specs.items():
        missing = [key for key in required if not _env(key)]
        rows.append({"id": provider, "name": names[provider], "enabled": _enabled(provider) and not missing,
                     "configured": not missing, "missing": missing})
    from . import bepusdt
    rows.append(bepusdt.payment_status())
    return rows


def _alipay_private() -> Any:
    try:
        return serialization.load_pem_private_key(_env("ALIPAY_PRIVATE_KEY").encode(), None)
    except Exception as exc:
        raise ValueError("invalid Alipay private key") from exc


def _alipay_public() -> Any:
    try:
        return serialization.load_pem_public_key(_env("ALIPAY_PUBLIC_KEY").encode())
    except Exception as exc:
        raise ValueError("invalid Alipay public key") from exc


def _alipay_sign(params: Mapping[str, Any]) -> str:
    text = "&".join(f"{k}={params[k]}" for k in sorted(params) if k != "sign" and params[k] is not None and params[k] != "")
    return base64.b64encode(_alipay_private().sign(text.encode(), padding.PKCS1v15(), hashes.SHA256())).decode()


def _alipay_verify(params: Mapping[str, Any], *, notification: bool = True) -> bool:
    sign = params.get("sign")
    if not sign:
        return False
    text = "&".join(f"{k}={params[k]}" for k in sorted(params) if k not in ({"sign", "sign_type"} if notification else {"sign"}) and params[k] is not None and params[k] != "")
    try:
        _alipay_public().verify(base64.b64decode(str(sign)), text.encode(), padding.PKCS1v15(), hashes.SHA256())
        return True
    except Exception:
        return False


def _checkout_alipay(payment: Mapping[str, Any], order: Mapping[str, Any], base_url: str) -> dict[str, Any]:
    cents, currency = _amount(payment)
    if currency != "CNY":
        raise ValueError("Alipay requires CNY")
    from .payment_config import alipay_gateway
    endpoint = _https(alipay_gateway(_env("ALIPAY_ENDPOINT"), _env("ALIPAY_SANDBOX", "false").lower() == "true"), provider="alipay")
    out_trade_no = str(payment["payment_no"])
    biz = {"out_trade_no": out_trade_no, "total_amount": f"{Decimal(cents) / 100:.2f}", "subject": f"STARHARBOR {order['order_no']}"}
    params = {"app_id": _env("ALIPAY_APP_ID"), "method": "alipay.trade.precreate", "format": "JSON", "charset": "utf-8", "sign_type": "RSA2", "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"), "version": "1.0", "notify_url": base_url.rstrip("/") + "/api/payments/notify/alipay", "biz_content": json.dumps(biz, ensure_ascii=False, separators=(",", ":"))}
    params["sign"] = _alipay_sign(params)
    response = _post(endpoint, data=params)
    data = _json(response)
    result = data.get("alipay_trade_precreate_response", {})
    if result.get("code") != "10000" or not result.get("qr_code"):
        raise ValueError("Alipay order creation failed")
    # RSA2 covers the exact response fragment, not re-serialized JSON.
    try:
        raw = response.content.decode("utf-8")
        match = re.search(r'"alipay_trade_precreate_response"\s*:\s*', raw)
        if not match or not data.get("sign"):
            raise ValueError("missing Alipay response signature")
        _, length = json.JSONDecoder().raw_decode(raw[match.end():])
        fragment = raw[match.end():match.end() + length]
        _alipay_public().verify(base64.b64decode(str(data["sign"])), fragment.encode(), padding.PKCS1v15(), hashes.SHA256())
    except Exception as exc:
        raise ValueError("invalid Alipay response signature") from exc
    return {"kind": "qr", "qr_text": result["qr_code"], "provider_order_id": str(result.get("out_trade_no", out_trade_no))}


def _load_pem(value: str, label: str) -> Any:
    if value and "-----BEGIN" not in value and len(value) < 240 and Path(value).is_file():
        value = Path(value).read_text()
    try:
        return serialization.load_pem_public_key(value.encode())
    except Exception as exc:
        raise ValueError(f"invalid {label}") from exc


def _wechat_private() -> Any:
    try:
        return serialization.load_pem_private_key(_env("WECHAT_PRIVATE_KEY").encode(), None)
    except Exception as exc:
        raise ValueError("invalid WeChat private key") from exc


def _wechat_sign(method: str, path: str, body: bytes, ts: str, nonce: str) -> str:
    message = f"{method}\n{path}\n{ts}\n{nonce}\n".encode() + body + b"\n"
    sig = _wechat_private().sign(message, padding.PKCS1v15(), hashes.SHA256())
    return "WECHATPAY2-SHA256-RSA2048 " + ",".join([f'mchid="{_env("WECHAT_MCHID")}"', f'nonce_str="{nonce}"', f'timestamp="{ts}"', f'serial_no="{_env("WECHAT_SERIAL_NO")}"', f'signature="{base64.b64encode(sig).decode()}"'])


def _checkout_wechat(payment: Mapping[str, Any], order: Mapping[str, Any], base_url: str) -> dict[str, Any]:
    cents, currency = _amount(payment)
    if currency != "CNY":
        raise ValueError("WeChat requires CNY")
    from .payment_config import wechat_native_url
    endpoint = _https(wechat_native_url(_env("WECHAT_ENDPOINT")), provider="wechat")
    body = json.dumps({"appid": _env("WECHAT_APPID"), "mchid": _env("WECHAT_MCHID"), "description": f"STARHARBOR {order['order_no']}", "out_trade_no": str(payment["payment_no"]), "notify_url": base_url.rstrip("/") + "/api/payments/notify/wechat", "amount": {"total": cents, "currency": currency}}, separators=(",", ":")).encode()
    ts, nonce = str(int(time.time())), uuid.uuid4().hex
    data = _json(_post(endpoint, data=body, headers={"Authorization": _wechat_sign("POST", "/v3/pay/transactions/native", body, ts, nonce), "Content-Type": "application/json"}))
    if not data.get("code_url"):
        raise ValueError("WeChat order creation failed")
    return {"kind": "qr", "qr_text": data["code_url"], "provider_order_id": str(payment["payment_no"])}


def quote(provider: str, total_cny_cents: int) -> tuple[int, str]:
    if provider == "bepusdt":
        from . import bepusdt
        return bepusdt.quote(total_cny_cents)
    if provider != "paypal":
        return int(total_cny_cents), "CNY"
    if int(total_cny_cents) <= 0:
        raise ValueError("PayPal total must be positive")
    try:
        rate = Decimal(_env("PAYPAL_CNY_PER_USD")) if _env("PAYPAL_CNY_PER_USD") else Decimal("0")
    except Exception as exc: raise ValueError("PAYPAL_CNY_PER_USD is invalid") from exc
    if not rate.is_finite() or rate <= 0:
        raise ValueError("PAYPAL_CNY_PER_USD is required")
    usd = (Decimal(int(total_cny_cents)) / 100 / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    cents = int((usd * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if cents < 1:
        raise ValueError("PayPal amount is less than one cent")
    return cents, "USD"


def _paypal_token() -> tuple[str, str]:
    sandbox = _env("PAYPAL_SANDBOX", "false").lower() == "true"
    from .payment_config import paypal_api
    base = _https(paypal_api(_env("PAYPAL_API_BASE"), sandbox), provider="paypal", paypal_sandbox=sandbox)
    r = _post(base.rstrip("/") + "/v1/oauth2/token", auth=(_env("PAYPAL_CLIENT_ID"), _env("PAYPAL_CLIENT_SECRET")), data={"grant_type": "client_credentials"}, headers={"Accept": "application/json"})
    d = _json(r)
    if not d.get("access_token"):
        raise ValueError("PayPal OAuth failed")
    return base, str(d["access_token"])


def _checkout_paypal(payment: Mapping[str, Any], order: Mapping[str, Any], base_url: str) -> dict[str, Any]:
    cents, currency = _amount(payment)
    if currency != "USD":
        raise ValueError("PayPal checkout requires quoted USD")
    base, token = _paypal_token()
    ret = base_url.rstrip("/") + "/?" + urlencode({"payment_no": str(payment["payment_no"])})
    body = {"intent": "CAPTURE", "purchase_units": [{"invoice_id": str(payment["payment_no"]), "amount": {"currency_code": "USD", "value": f"{Decimal(cents)/100:.2f}"}}], "application_context": {"return_url": ret, "cancel_url": base_url.rstrip("/") + "/?payment_cancelled=1"}}
    d = _json(_post(base.rstrip("/") + "/v2/checkout/orders", json=body, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "PayPal-Request-Id": str(payment["payment_no"])}))
    approval = next((x.get("href") for x in d.get("links", []) if x.get("rel") == "approve"), None)
    if not d.get("id") or not approval:
        raise ValueError("PayPal order creation failed")
    return {"kind": "redirect", "url": approval, "provider_order_id": d["id"]}


def create_checkout(provider: str, payment: dict, order: dict, base_url: str) -> dict[str, Any]:
    if provider.startswith("epay_"):
        from . import epay
        from flask import has_request_context, request
        return epay.create_checkout(provider, payment, order, base_url, request.remote_addr if has_request_context() else "")
    if provider == "bepusdt":
        from . import bepusdt
        return bepusdt.create_checkout(payment, order, base_url)
    _require(provider)
    if not base_url.startswith("https://"):
        raise ValueError("base_url must use HTTPS")
    required = {"payment_no", "amount_cents", "currency"} - payment.keys()
    if required or "order_no" not in order:
        raise ValueError("invalid payment/order")
    if provider == "alipay":
        for k in ("ALIPAY_APP_ID", "ALIPAY_PRIVATE_KEY", "ALIPAY_PUBLIC_KEY"): 
            if not _env(k): raise ValueError("Alipay credentials incomplete")
        return _checkout_alipay(payment, order, base_url)
    if provider == "wechat":
        for k in ("WECHAT_APPID", "WECHAT_MCHID", "WECHAT_SERIAL_NO", "WECHAT_PRIVATE_KEY"): 
            if not _env(k): raise ValueError("WeChat credentials incomplete")
        return _checkout_wechat(payment, order, base_url)
    if provider == "paypal":
        for k in ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_API_BASE"): 
            if not _env(k): raise ValueError("PayPal credentials incomplete")
        return _checkout_paypal(payment, order, base_url)
    raise ValueError("unsupported payment provider")


def _strict_cents(value: Any) -> int:
    try: dec = Decimal(str(value))
    except Exception as exc: raise ValueError("invalid payment amount") from exc
    if not dec.is_finite() or dec < 0 or dec.as_tuple().exponent < -2 or dec * 100 != (dec * 100).to_integral_value(): raise ValueError("invalid payment amount")
    return int(dec * 100)


def _event(provider: str, event_id: str, payment_no: str, txn: str, cents: int, currency: str, status: str) -> dict[str, Any]:
    if status == "succeeded" and not all((event_id, payment_no, txn, currency)):
        raise ValueError("payment event identity is incomplete")
    return {"event_id": event_id, "payment_no": payment_no, "provider_transaction_id": txn, "amount_cents": int(cents), "currency": currency.upper(), "status": status}


def _header(headers: Mapping[str, Any], name: str, default: Any = "") -> Any:
    return next((v for k,v in headers.items() if str(k).lower()==name.lower()), default)

def _verify_wechat_headers(raw: bytes, headers: Mapping[str, Any]) -> bool:
    ts = str(_header(headers, "Wechatpay-Timestamp")); nonce = str(_header(headers, "Wechatpay-Nonce")); sig = _header(headers, "Wechatpay-Signature")
    try:
        if abs(int(time.time()) - int(ts)) > _WINDOW: return False
        key = _load_pem(_env("WECHAT_PLATFORM_PUBLIC_KEY"), "WeChat platform public key")
        key.verify(base64.b64decode(str(sig)), f"{ts}\n{nonce}\n".encode() + raw + b"\n", padding.PKCS1v15(), hashes.SHA256())
        return True
    except Exception: return False


def _verify_paypal_webhook(raw: bytes, headers: Mapping[str, Any]) -> bool:
    base, token = _paypal_token()
    payload = {"auth_algo": _header(headers, "PAYPAL-AUTH-ALGO"), "cert_url": _header(headers, "PAYPAL-CERT-URL"), "transmission_id": _header(headers, "PAYPAL-TRANSMISSION-ID"), "transmission_sig": _header(headers, "PAYPAL-TRANSMISSION-SIG"), "transmission_time": _header(headers, "PAYPAL-TRANSMISSION-TIME"), "webhook_id": _env("PAYPAL_WEBHOOK_ID"), "webhook_event": json.loads(raw)}
    d = _json(_post(base.rstrip("/") + "/v1/notifications/verify-webhook-signature", json=payload, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"}))
    return d.get("verification_status") == "SUCCESS"


def verify_notification(provider: str, raw_body: bytes, headers: dict, form: dict) -> dict[str, Any]:
    if provider == "bepusdt":
        from . import bepusdt
        return bepusdt.verify_notification(raw_body, headers, form)
    _require(provider)
    if provider == "alipay":
        if not _alipay_verify(form, notification=True): raise ValueError("invalid Alipay signature")
        if form.get("app_id") != _env("ALIPAY_APP_ID"): raise ValueError("Alipay app_id mismatch")
        trade = form.get("trade_status")
        if trade not in {"TRADE_SUCCESS", "TRADE_FINISHED"}: return _event("alipay", str(form.get("notify_id", "")), str(form.get("out_trade_no", "")), str(form.get("trade_no", "")), _strict_cents(form.get("total_amount", "0")), "CNY", "ignored")
        return _event("alipay", str(form["notify_id"]), str(form["out_trade_no"]), str(form["trade_no"]), _strict_cents(form["total_amount"]), "CNY", "succeeded")
    if provider == "wechat":
        if not _verify_wechat_headers(raw_body, headers): raise ValueError("invalid WeChat signature")
        try:
            obj = json.loads(raw_body); r = obj["resource"]; key = _env("WECHAT_API_V3_KEY").encode(); plain = AESGCM(key).decrypt(str(r["nonce"]).encode(), base64.b64decode(r["ciphertext"]), r["associated_data"].encode()); d = json.loads(plain)
        except Exception as exc: raise ValueError("invalid WeChat notification") from exc
        if d.get("appid") != _env("WECHAT_APPID") or d.get("mchid") != _env("WECHAT_MCHID"): raise ValueError("WeChat account mismatch")
        amount = d.get("amount", {}); status = "succeeded" if d.get("trade_state") == "SUCCESS" else "ignored"
        # WeChat v3 total is already integer fen, unlike Alipay/PayPal decimal units.
        total = amount.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise ValueError("invalid WeChat amount")
        return _event("wechat", str(obj.get("id", "")), str(d.get("out_trade_no", "")), str(d.get("transaction_id", "")), total, str(amount.get("currency", "")), status)
    if provider == "paypal":
        if not _verify_paypal_webhook(raw_body, headers): raise ValueError("invalid PayPal webhook")
        d = json.loads(raw_body); res = d.get("resource", {}); amount = res.get("amount", {})
        status = "succeeded" if d.get("event_type") == "PAYMENT.CAPTURE.COMPLETED" and res.get("status") == "COMPLETED" else "ignored"
        return _event("paypal", str(d.get("id", "")), str(res.get("invoice_id", "") or res.get("custom_id", "")), str(res.get("id", "")), _strict_cents(amount.get("value", "0")), str(amount.get("currency_code", "")), status)
    raise ValueError("unsupported payment provider")


def capture_paypal(payment: dict, provider_order_id: str) -> dict[str, Any]:
    _require("paypal")
    if not provider_order_id: raise ValueError("provider_order_id required")
    cents, currency = _amount(payment)
    if currency != "USD": raise ValueError("PayPal capture requires USD")
    base, token = _paypal_token()
    d = _json(_post(base.rstrip("/") + "/v2/checkout/orders/" + provider_order_id + "/capture", headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "PayPal-Request-Id": str(payment["payment_no"]) + "-capture"}))
    pu = (d.get("purchase_units") or [{}])[0]; cap = (pu.get("payments", {}).get("captures") or [{}])[0]; amount = cap.get("amount", {})
    if d.get("id") != provider_order_id or d.get("status") != "COMPLETED" or cap.get("status") != "COMPLETED" or not cap.get("id") or pu.get("invoice_id") not in {str(payment.get("payment_no")), str(payment.get("custom_payment_no", ""))}:
        raise ValueError("PayPal capture does not match payment")
    got = _strict_cents(amount.get("value", "0"))
    if got != cents or str(amount.get("currency_code", "")).upper() != currency: raise ValueError("PayPal capture amount mismatch")
    return _event("paypal", str(cap.get("id", d.get("id", ""))), str(payment["payment_no"]), str(cap.get("id", "")), got, currency, "succeeded")
