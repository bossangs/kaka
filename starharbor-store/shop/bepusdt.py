"""BEpusdt USDT-TRC20 HTTP adapter.

This is an original, small protocol adapter.  It does not contain the GPL
 gateway implementation, a blockchain client, private keys, or chain calls.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping
from urllib.parse import urlsplit

import requests

_ID = "bepusdt"
_TRADE = "usdt.trc20"
_TIMEOUT = 10
_ACTUAL_RE = re.compile(r"^(?:0|[1-9]\d*)(?:\.\d{1,6})?$")


def _post(url, **kwargs):
    from flask import has_app_context
    if has_app_context():
        from .payment_transport import post
        return post(url, **kwargs)
    return requests.post(url, **kwargs)


def _env(name: str, default: str = "") -> str:
    from flask import has_app_context
    if has_app_context():
        try:
            from .payment_config import runtime_value
            return str(runtime_value(name, default)).strip()
        except Exception:
            return default
    return os.getenv(name, default).strip()
def _enabled() -> bool:
    try:
        from .payment_config import status
        from flask import has_app_context
        if has_app_context():
            return next((row['enabled'] for row in status() if row['id'] == _ID), False)
    except Exception:
        return False
    return _env("BEPUSDT_ENABLED", "false").lower() == "true"


def _configured() -> tuple[bool, list[str]]:
    missing = [k for k in ("BEPUSDT_API_URL", "BEPUSDT_API_TOKEN") if not _env(k)]
    return not missing, missing


def payment_status() -> dict[str, Any]:
    configured, missing = _configured()
    return {"id": _ID, "name": "USDT · TRC20", "enabled": _enabled() and configured,
            "configured": configured, "missing": missing}


def quote(total_cents: int) -> tuple[int, str]:
    try:
        cents = int(total_cents)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid total") from exc
    if cents <= 0:
        raise ValueError("BEpusdt total must be positive")
    return cents, "CNY"


def _api_url() -> str:
    raw = _env("BEPUSDT_API_URL")
    from flask import has_app_context
    if has_app_context():
        from .payment_config import _endpoint
        return _endpoint(raw, 'BEPUSDT_API_URL')
    try:
        p = urlsplit(raw)
    except ValueError as exc:
        raise ValueError("invalid BEpusdt API URL") from exc
    local_http = _env("BEPUSDT_ALLOW_LOCAL_HTTP", "false").lower() == "true"
    host = (p.hostname or "").lower()
    local = host in {"localhost", "127.0.0.1", "::1"}
    if p.scheme.lower() != "https" and not (local_http and local and p.scheme.lower() == "http"):
        raise ValueError("BEPusdt API URL must use HTTPS")
    try:
        p.port
    except ValueError as exc:
        raise ValueError("invalid BEpusdt API URL") from exc
    if not host or p.username or p.password or p.query or p.fragment:
        raise ValueError("invalid BEpusdt API URL")
    return raw.rstrip("/")


def _https_callback(base_url: str) -> str:
    p = urlsplit(str(base_url))
    try:
        p.port
    except ValueError as exc:
        raise ValueError("invalid callback base_url") from exc
    if p.scheme.lower() != "https" or not p.netloc or p.username or p.password:
        raise ValueError("callback base_url must use HTTPS")
    return str(base_url).rstrip("/")


def _wire_amount(cents: int) -> str:
    # Equivalent to Go fmt.Sprint on the decimal-valued amount used by BEpusdt.
    d = Decimal(cents) / Decimal(100)
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _wire_number(cents: int) -> int | float:
    text = _wire_amount(cents)
    return int(text) if "." not in text else float(text)


def _canonical(params: Mapping[str, Any]) -> str:
    def value(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        return str(v)
    pairs = [(str(k), value(v)) for k, v in params.items()
             if str(k) != "signature" and v is not None and v != ""]
    return "&".join(f"{k}={v}" for k, v in sorted(pairs))


def _sign(params: Mapping[str, Any]) -> str:
    token = _env("BEPUSDT_API_TOKEN")
    if not token:
        raise ValueError("BEPUSDT_API_TOKEN is required")
    return hashlib.md5((_canonical(params) + token).encode()).hexdigest()


def _positive_actual(value: Any) -> str:
    try:
        d = Decimal(str(value))
        if not d.is_finite() or d <= 0 or d.as_tuple().exponent < -6:
            raise ValueError("actual_amount must be positive")
        if isinstance(value, str) and _ACTUAL_RE.fullmatch(value):
            return value
        s = format(d, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        if not _ACTUAL_RE.fullmatch(s):
            raise ValueError("invalid actual_amount")
        return s
    except InvalidOperation as exc:
        raise ValueError("invalid actual_amount") from exc


def _same_origin(url: str, api: str) -> bool:
    a, b = urlsplit(url), urlsplit(api)
    if any((a.username, a.password, b.username, b.password)):
        return False
    try:
        a_port = a.port or (443 if a.scheme.lower() == "https" else 80)
        b_port = b.port or (443 if b.scheme.lower() == "https" else 80)
    except ValueError:
        return False
    return (a.scheme.lower(), (a.hostname or "").lower(), a_port) == \
           (b.scheme.lower(), (b.hostname or "").lower(), b_port)


def _remaining(order: Mapping[str, Any]) -> int | None:
    now = time.time()
    for key in ("expires_at", "expiration_at", "expires"): 
        if key in order:
            value = order[key]
            if hasattr(value, "timestamp"):
                return int(value.timestamp() - now)
            try:
                if isinstance(value, str) and ("T" in value or value.endswith("Z")):
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    return int(parsed.timestamp() - now)
                return int(float(value) - now) if float(value) > 1000000000 else int(float(value))
            except (TypeError, ValueError):
                raise ValueError("invalid order expiry")
    return None


def create_checkout(payment: Mapping[str, Any], order: Mapping[str, Any], base_url: str) -> dict[str, Any]:
    if not _enabled():
        raise ValueError("bepusdt payment is disabled")
    configured, missing = _configured()
    if not configured:
        raise ValueError("BEPusdt configuration incomplete: " + ", ".join(missing))
    api = _api_url()
    callback = _https_callback(base_url)
    try:
        cents = int(payment["amount_cents"])
        payment_no = str(payment["payment_no"])
        currency = str(payment["currency"]).upper()
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid payment/order") from exc
    if cents <= 0 or currency != "CNY" or not payment_no or "order_no" not in order:
        raise ValueError("BEpusdt requires a positive CNY amount")
    remaining = _remaining(order)
    if remaining is not None and remaining < 120:
        raise ValueError("local order has less than 120 seconds remaining")
    timeout = min(600, remaining) if remaining is not None else 600
    if timeout < 120:
        raise ValueError("order timeout is below BEpusdt minimum")
    body: dict[str, Any] = {"order_id": payment_no, "amount": _wire_number(cents),
        "fiat": "CNY", "trade_type": _TRADE,
        "notify_url": callback + "/api/payments/notify/bepusdt",
        "redirect_url": callback + "/?payment_no=" + payment_no,
        "timeout": int(timeout), "name": str(order["order_no"])}
    body["signature"] = _sign(body)
    try:
        response = _post(api + "/api/v1/order/create-transaction", json=body,
                                 headers={"Content-Type": "application/json"},
                                 timeout=_TIMEOUT, allow_redirects=False)
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("BEpusdt order creation failed") from exc
    if not isinstance(data, dict) or data.get("status_code") != 200 or not isinstance(data.get("data"), dict):
        raise ValueError("BEpusdt order creation failed")
    d = data["data"]
    if str(d.get("order_id")) != payment_no or str(d.get("fiat", "")).upper() != "CNY":
        raise ValueError("BEpusdt response identity mismatch")
    try:
        if Decimal(str(d.get("amount"))) != Decimal(cents) / 100:
            raise ValueError("BEpusdt response amount mismatch")
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("BEpusdt response amount mismatch") from exc
    if not d.get("trade_id") or not d.get("payment_url") or not d.get("token"):
        raise ValueError("BEpusdt response is incomplete")
    if not _same_origin(str(d["payment_url"]), api):
        raise ValueError("BEpusdt payment URL origin mismatch")
    actual = _positive_actual(d.get("actual_amount"))
    return {"kind": "redirect", "url": str(d["payment_url"]), "provider_order_id": str(d["trade_id"]),
            "actual_amount": actual, "address": str(d["token"]), "trade_type": _TRADE}


def verify_notification(raw_body: bytes, headers: Mapping[str, Any], form: Mapping[str, Any]) -> dict[str, Any]:
    if not _enabled():
        raise ValueError("bepusdt payment is disabled")
    configured, missing = _configured()
    if not configured:
        raise ValueError("BEPusdt configuration incomplete: " + ", ".join(missing))
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("notification must be JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("notification must be a JSON object")
    if form:
        payload = dict(form)
    signature = payload.get("signature")
    if not isinstance(signature, str) or not hmac.compare_digest(signature.lower(), _sign(payload)):
        raise ValueError("invalid BEpusdt signature")
    for key in ("trade_id", "order_id"):
        if not isinstance(payload.get(key), str) or not payload[key]:
            raise ValueError("notification identity is incomplete")
    if not isinstance(payload.get("block_transaction_id", ""), str):
        raise ValueError("invalid block transaction id")
    if str(payload.get("trade_type", _TRADE)) != _TRADE:
        raise ValueError("unsupported trade_type")
    if str(payload.get("fiat", "CNY")).upper() != "CNY":
        raise ValueError("unsupported fiat")
    try:
        amount = Decimal(str(payload["amount"]))
        if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2 or amount * 100 != (amount * 100).to_integral_value():
            raise ValueError
        raw_status = payload["status"]
        if isinstance(raw_status, bool) or raw_status not in (1, 2, 3, "1", "2", "3"):
            raise ValueError
        status = int(raw_status)
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError("invalid notification amount/status") from exc
    actual = _positive_actual(payload.get("actual_amount"))
    txid = payload.get("block_transaction_id", "")
    event_id = f"bepusdt:{payload['trade_id']}:{status}:{txid}"
    event = {"event_id": event_id, "payment_no": payload["order_id"],
             "provider_transaction_id": payload["block_transaction_id"], "provider_order_id": payload["trade_id"],
             "amount_cents": int(amount * 100), "currency": "CNY", "status": "succeeded" if status == 2 else "ignored",
             "actual_amount": actual, "address": payload.get("token")}
    if "trade_type" in payload: event["trade_type"] = payload["trade_type"]
    if "token" in payload: event["token"] = payload["token"]
    return event
