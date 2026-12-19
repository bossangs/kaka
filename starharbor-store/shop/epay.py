"""易支付 (EPay / 彩虹易支付 compatible) payment channel.

Protocol (V1, MD5):
* sign = md5( "k1=v1&k2=v2..." over all params except sign/sign_type and empty values,
  keys sorted ascending, raw (not URL-encoded) values + merchant key ), lowercase hex;
* page jump: GET/POST {gateway}/submit.php with pid,type,out_trade_no,notify_url,return_url,
  name,money,sign,sign_type=MD5;
* API: POST {gateway}/mapi.php with the same fields + clientip/device, answers JSON
  {code:1, trade_no, payurl|qrcode|urlscheme};
* async notify: GET (or POST) to notify_url with pid,trade_no,out_trade_no,type,name,money,
  trade_status=TRADE_SUCCESS,sign,sign_type; the merchant must answer the plain text "success".

Each enabled sub-type (alipay / wxpay / qqpay ...) is exposed as its own checkout channel
with id "epay_<type>" so the storefront can show them separately.
"""
from __future__ import annotations

import hashlib
import hmac
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlsplit

TYPES = {"alipay": "支付宝", "wxpay": "微信支付", "qqpay": "QQ 钱包", "bank": "云闪付/网银", "jdpay": "京东支付", "usdt": "USDT"}
FIELDS = ("EPAY_PID", "EPAY_KEY", "EPAY_GATEWAY", "EPAY_TYPES", "EPAY_MODE")


def _cfg(name, default=""):
    from .payment_config import runtime_value
    return str(runtime_value(name, default) or default).strip()


def enabled_types():
    raw = _cfg("EPAY_TYPES", "alipay,wxpay")
    return [t for t in (x.strip() for x in raw.split(",")) if t in TYPES]


def sign(params, key):
    text = "&".join(f"{k}={params[k]}" for k in sorted(params) if k not in ("sign", "sign_type") and params[k] is not None and str(params[k]) != "")
    return hashlib.md5((text + key).encode("utf-8")).hexdigest()


def verify(params, key):
    given = str(params.get("sign", "")).lower()
    return bool(given) and bool(key) and hmac.compare_digest(given, sign(params, key))


def money(cents):
    return f"{Decimal(int(cents)) / 100:.2f}"


def cents(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("invalid EPay money")
    if not d.is_finite() or d < 0 or d.as_tuple().exponent < -2:
        raise ValueError("invalid EPay money")
    return int(d * 100)


def gateway_base(raw):
    from . import netguard
    url = netguard.check_url(raw)
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    for suffix in ("/submit.php", "/mapi.php"):
        if path.endswith(suffix): path = path[: -len(suffix)]
    return f"{parts.scheme}://{parts.netloc}{path}"


def configured():
    missing = [k for k in ("EPAY_PID", "EPAY_KEY", "EPAY_GATEWAY") if not _cfg(k)]
    if not enabled_types(): missing.append("EPAY_TYPES")
    return not missing, missing


def create_checkout(provider, payment, order, base_url, client_ip=""):
    pay_type = provider.split("_", 1)[1] if provider.startswith("epay_") else ""
    if pay_type not in enabled_types():
        raise ValueError("EPay sub-type disabled")
    if str(payment["currency"]).upper() != "CNY" or int(payment["amount_cents"]) <= 0:
        raise ValueError("EPay requires a positive CNY amount")
    pid, key, gateway = _cfg("EPAY_PID"), _cfg("EPAY_KEY"), gateway_base(_cfg("EPAY_GATEWAY"))
    base = base_url.rstrip("/")
    params = {"pid": pid, "type": pay_type, "out_trade_no": str(payment["payment_no"]),
              "notify_url": base + "/api/payments/notify/epay", "return_url": base + "/?payment_no=" + str(payment["payment_no"]),
              "name": f"STARHARBOR {order['order_no']}", "money": money(payment["amount_cents"])}
    if _cfg("EPAY_MODE", "submit") == "mapi":
        from . import netguard
        body = dict(params, clientip=client_ip or "127.0.0.1", device="mobile")
        body["sign"] = sign(body, key); body["sign_type"] = "MD5"
        try:
            data = netguard.request("POST", gateway + "/mapi.php", data=body).json()
        except Exception as exc:
            raise ValueError("EPay mapi request failed") from exc
        if not isinstance(data, dict) or str(data.get("code")) != "1":
            raise ValueError("EPay mapi refused the order")
        if data.get("qrcode"):
            return {"kind": "qr", "qr_text": str(data["qrcode"]), "provider_order_id": str(data.get("trade_no") or "")}
        target = data.get("payurl") or data.get("urlscheme")
        if not target:
            raise ValueError("EPay mapi returned no payment target")
        return {"kind": "redirect", "url": str(target), "provider_order_id": str(data.get("trade_no") or "")}
    params["sign"] = sign(params, key); params["sign_type"] = "MD5"
    return {"kind": "redirect", "url": gateway + "/submit.php?" + urlencode(params), "provider_order_id": ""}


def verify_notification(params):
    """Validate an async notification and return a normalized event (status succeeded|ignored)."""
    key, pid = _cfg("EPAY_KEY"), _cfg("EPAY_PID")
    if not verify(params, key):
        raise ValueError("invalid EPay signature")
    if str(params.get("pid", "")) != pid:
        raise ValueError("EPay pid mismatch")
    pay_type = str(params.get("type", ""))
    status = "succeeded" if params.get("trade_status") == "TRADE_SUCCESS" else "ignored"
    trade_no = str(params.get("trade_no", ""))
    return {"event_id": "epay:" + trade_no, "payment_no": str(params.get("out_trade_no", "")),
            "provider_transaction_id": trade_no, "amount_cents": cents(params.get("money", "")),
            "currency": "CNY", "status": status, "epay_type": pay_type}
