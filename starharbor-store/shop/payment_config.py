"""Database-backed payment settings and validation.

The adapter modules use this service in an application context; outside Flask it
is intentionally possible to use their legacy environment-based unit fixtures.
"""
from __future__ import annotations
import ipaddress, math, re, socket
from decimal import Decimal, InvalidOperation
from flask import g, request
from cryptography.hazmat.primitives import serialization

SPECS = {
    "alipay": {"name":"支付宝", "fields":[
        ("ALIPAY_APP_ID","应用 ID",False,True,"string","支付宝开放平台应用 ID"),
        ("ALIPAY_PRIVATE_KEY","应用私钥",True,True,"pem_private","RSA 私钥，至少 2048 位"),
        ("ALIPAY_PUBLIC_KEY","支付宝公钥",True,True,"pem_public","RSA 公钥，至少 2048 位"),
        ("ALIPAY_SANDBOX","沙箱模式",False,False,"boolean","开启后自动使用支付宝新版沙箱网关"),
        ("ALIPAY_ENDPOINT","网关地址（可选覆盖）",False,False,"url","留空自动使用官方网关：正式 https://openapi.alipay.com/gateway.do，沙箱 https://openapi-sandbox.dl.alipaydev.com/gateway.do"),]},
    "wechat": {"name":"微信支付", "fields":[
        ("WECHAT_APPID","AppID",False,True,"string","微信公众平台或开放平台 AppID"),
        ("WECHAT_MCHID","商户号",False,True,"string","微信支付商户号"),
        ("WECHAT_SERIAL_NO","商户证书序列号",True,True,"string","API v3 商户证书序列号"),
        ("WECHAT_PRIVATE_KEY","商户私钥",True,True,"pem_private","RSA 私钥，至少 2048 位"),
        ("WECHAT_API_V3_KEY","API v3 密钥",True,True,"v3_key","必须恰好 32 字节"),
        ("WECHAT_PLATFORM_PUBLIC_KEY","平台公钥",True,True,"pem_public","RSA 公钥，至少 2048 位"),
        ("WECHAT_ENDPOINT","API 地址（可选覆盖）",False,False,"url","留空自动使用官方地址 https://api.mch.weixin.qq.com（备用域名 api2.mch.weixin.qq.com）"),]},
    "paypal": {"name":"PayPal", "fields":[
        ("PAYPAL_CLIENT_ID","Client ID",True,True,"string","PayPal 应用 Client ID"),
        ("PAYPAL_CLIENT_SECRET","Client Secret",True,True,"string","PayPal 应用密钥"),
        ("PAYPAL_WEBHOOK_ID","Webhook ID",True,True,"string","PayPal Webhook ID"),
        ("PAYPAL_CNY_PER_USD","人民币兑美元汇率",False,True,"rate","必须为正的有限十进制数"),
        ("PAYPAL_SANDBOX","沙盒模式",False,False,"boolean","开启后自动使用 PayPal 沙盒 API"),
        ("PAYPAL_API_BASE","API 地址（可选覆盖）",False,False,"url","留空按沙盒开关自动选择：正式 https://api-m.paypal.com，沙盒 https://api-m.sandbox.paypal.com"),]},
    "bepusdt": {"name":"USDT · TRC20", "fields":[
        ("BEPUSDT_API_URL","API 地址",False,True,"url","各家部署地址不同，无法预填：填写你自己部署或服务商提供的 BEpusdt 地址（HTTPS，拒绝私网、本机和重定向）"),
        ("BEPUSDT_API_TOKEN","API Token",True,True,"string","BEpusdt API Token"),]},
    "epay": {"name":"易支付 EPay", "fields":[
        ("EPAY_GATEWAY","网关地址",False,True,"epay_url","各家易支付地址不同，无法预填：填写服务商提供的站点根地址，如 https://pay.example.com（自动拼接 submit.php / mapi.php）"),
        ("EPAY_PID","商户 ID",False,True,"string","易支付商户号 pid"),
        ("EPAY_KEY","商户密钥",True,True,"string","易支付商户密钥（MD5 签名用）"),
        ("EPAY_TYPES","启用的子方式",False,True,"multi","勾选要在结账页展示的支付方式"),
        ("EPAY_MODE","下单方式",False,False,"choice","submit=跳转收银台（默认）；mapi=服务端下单并展示二维码"),]},
}
# Official fixed endpoints (verified against the vendors' docs, 2026-12):
#   Alipay  https://opendocs.alipay.com/support/01rawv  (正式 / 新版沙箱网关)
#   WeChat  https://pay.weixin.qq.com/doc/v3/merchant/4012791877  (Native 下单 POST /v3/pay/transactions/native，主/备域名)
#   PayPal  https://developer.paypal.com/api/rest/requests  (live / sandbox base URL)
ALIPAY_GATEWAY = "https://openapi.alipay.com/gateway.do"
ALIPAY_SANDBOX_GATEWAY = "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
WECHAT_API = "https://api.mch.weixin.qq.com"
WECHAT_NATIVE_PATH = "/v3/pay/transactions/native"
PAYPAL_API = "https://api-m.paypal.com"
PAYPAL_SANDBOX_API = "https://api-m.sandbox.paypal.com"
PLACEHOLDERS = {"BEPUSDT_API_URL": "https://usdt.example.com", "EPAY_GATEWAY": "https://pay.example.com"}


def _truthy(value): return str(value or "").strip().lower() == "true"


def default_endpoint(key, values=None, provider=None):
    """Official default for an endpoint field, given the provider's other values ({(provider,key): value})."""
    values = values or {}
    if key == "ALIPAY_ENDPOINT": return ALIPAY_SANDBOX_GATEWAY if _truthy(values.get(("alipay", "ALIPAY_SANDBOX"))) else ALIPAY_GATEWAY
    if key == "WECHAT_ENDPOINT": return WECHAT_API
    if key == "PAYPAL_API_BASE": return PAYPAL_SANDBOX_API if _truthy(values.get(("paypal", "PAYPAL_SANDBOX"))) else PAYPAL_API
    return ""


def alipay_gateway(override, sandbox):
    """Effective Alipay gateway: the override (a bare host gets /gateway.do), else the official one for the mode."""
    from urllib.parse import urlsplit
    url = (override or "").strip().rstrip("/")
    if not url: return ALIPAY_SANDBOX_GATEWAY if sandbox else ALIPAY_GATEWAY
    return url + "/gateway.do" if urlsplit(url).path in ("", "/") else url


def wechat_native_url(override):
    """Effective WeChat Pay Native URL: origin of the override (or the official API) + /v3/pay/transactions/native."""
    from urllib.parse import urlsplit
    url = (override or "").strip() or WECHAT_API
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}{WECHAT_NATIVE_PATH}"


def paypal_api(override, sandbox):
    url = (override or "").strip().rstrip("/")
    return url or (PAYPAL_SANDBOX_API if sandbox else PAYPAL_API)


def callbacks(provider, base):
    """Notify / return / webhook addresses generated from the public site address (read-only in the admin)."""
    base = str(base or "").rstrip("/")
    ret = base + "/?payment_no={支付单号}"
    return {
        "alipay": [{"label": "异步通知地址 notify_url", "url": base + "/api/payments/notify/alipay", "help": "下单时自动携带，无需在支付宝后台填写"}],
        "wechat": [{"label": "支付结果通知 notify_url", "url": base + "/api/payments/notify/wechat", "help": "下单时自动携带，无需在商户平台填写"}],
        "paypal": [{"label": "Webhook URL", "url": base + "/api/payments/notify/paypal", "help": "在 PayPal 开发者后台为应用添加 Webhook 时填写此地址（事件选 PAYMENT.CAPTURE.COMPLETED），再把生成的 Webhook ID 填到上方"},
                   {"label": "返回地址 return_url", "url": ret, "help": "下单时自动携带"},
                   {"label": "取消地址 cancel_url", "url": base + "/?payment_cancelled=1", "help": "下单时自动携带"}],
        "bepusdt": [{"label": "异步通知 notify_url", "url": base + "/api/payments/notify/bepusdt", "help": "下单时自动携带"},
                    {"label": "跳转地址 redirect_url", "url": ret, "help": "下单时自动携带"}],
        "epay": [{"label": "异步通知 notify_url", "url": base + "/api/payments/notify/epay", "help": "下单时自动携带"},
                 {"label": "同步跳转 return_url", "url": ret, "help": "下单时自动携带"}],
    }.get(provider, [])


FIELD_OPTIONS = {
    "EPAY_TYPES": [["alipay","支付宝"],["wxpay","微信支付"],["qqpay","QQ 钱包"],["bank","云闪付/网银"],["jdpay","京东支付"],["usdt","USDT"]],
    "EPAY_MODE": [["submit","跳转收银台 submit.php"],["mapi","接口下单 mapi.php"]],
}


def _in_app():
    try:
        from flask import has_app_context
        return has_app_context()
    except Exception: return False


def _raw_values():
    if not _in_app(): return {}
    if hasattr(g, "payment_config_snapshot"): return g.payment_config_snapshot
    # Runtime injects db/encrypt/decrypt on the app object through services.
    from flask import current_app
    getter = getattr(current_app, "payment_config_db", None)
    db = getter() if getter else g.get("db")
    if db is None:
        return {}
    rows = db.execute("SELECT provider,key,value_enc FROM payment_configs").fetchall()
    decrypt = getattr(__import__("flask").current_app, "payment_config_decrypt", None)
    values = {}
    invalid = set()
    for row in rows:
        try: values[(row["provider"], row["key"])] = decrypt(row["value_enc"]) if decrypt else ""
        except Exception:
            invalid.add(row["provider"])
    g.payment_config_invalid = invalid
    g.payment_config_snapshot = values
    return values


def runtime_value(key, default=""):
    if _in_app():
        provider = next((p for p,s in SPECS.items() if any(f[0] == key for f in s["fields"])), None)
        return _raw_values().get((provider,key), default) if provider else default
    import os
    value = os.getenv(key, default).strip()
    if key.endswith(("PRIVATE_KEY","PUBLIC_KEY")) and "-----BEGIN" in value: value=value.replace("\\n","\n")
    return value


def _endpoint(value, kind):
    from urllib.parse import urlsplit
    try: p=urlsplit(value); host=(p.hostname or "").lower(); port=p.port
    except ValueError as exc: raise ValueError("端点格式不合法") from exc
    if p.scheme.lower() != "https" or not host or p.username or p.password or p.query or p.fragment or port not in (None,443): raise ValueError("端点必须为无凭据的 HTTPS 地址")
    try:
        ip=ipaddress.ip_address(host)
    except ValueError:
        ip=None
    if ip is not None and (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified):
        raise ValueError("端点禁止指向私网或本机")
    if ip is None and "." not in host: raise ValueError("端点主机名不合法")
    allowed={"ALIPAY_ENDPOINT":{"openapi.alipay.com","openapi-sandbox.dl.alipaydev.com"},"WECHAT_ENDPOINT":{"api.mch.weixin.qq.com","api2.mch.weixin.qq.com"},"PAYPAL_API_BASE":{"api-m.paypal.com","api-m.sandbox.paypal.com"}}
    if kind in allowed and host not in allowed[kind]: raise ValueError("端点不在供应商 allowlist")
    return value.rstrip("/")


def validate(key, value):
    if not isinstance(value,str) or len(value)>20000 or not value.strip(): raise ValueError(f"{key} 格式不合法")
    value = value.strip() if not key.endswith(("PRIVATE_KEY", "PUBLIC_KEY")) else value.strip()
    spec=next((f for s in SPECS.values() for f in s["fields"] if f[0]==key),None)
    if not spec: raise ValueError("未知配置字段")
    typ=spec[4]
    if typ=="url": return _endpoint(value,key)
    if typ=="epay_url":
        from .netguard import check_url, BlockedDestination
        try: return check_url(value).rstrip("/")
        except BlockedDestination as exc: raise ValueError(f"{key}：{exc}") from None
    if typ in ("multi","choice"):
        allowed={o[0] for o in FIELD_OPTIONS.get(key,[])}
        parts=[x.strip() for x in value.split(",") if x.strip()]
        if not parts or any(x not in allowed for x in parts) or (typ=="choice" and len(parts)!=1): raise ValueError(f"{key} 选项不合法")
        return ",".join(dict.fromkeys(parts))
    if typ=="v3_key" and len(value.encode()) != 32: raise ValueError("WECHAT_API_V3_KEY 必须为 32 字节")
    if typ in ("pem_private","pem_public"):
        try:
            obj = serialization.load_pem_private_key(value.encode(),None) if typ=="pem_private" else serialization.load_pem_public_key(value.encode())
            from cryptography.hazmat.primitives.asymmetric import rsa
            if not isinstance(obj, (rsa.RSAPrivateKey, rsa.RSAPublicKey)) or obj.key_size < 2048: raise ValueError
        except Exception as exc: raise ValueError(f"{key} 必须是至少 2048 位 RSA PEM") from exc
    if typ=="rate":
        try: d=Decimal(value)
        except InvalidOperation as exc: raise ValueError("汇率格式不合法") from exc
        if not d.is_finite() or d<=0: raise ValueError("汇率必须为正的有限数")
    if typ=="boolean" and value.lower() not in ("true","false"): raise ValueError("布尔值不合法")
    return value


def configured(provider, values=None):
    values=values if values is not None else {(p,k):runtime_value(k) for p,s in SPECS.items() for k,*_ in s["fields"]}
    missing=[f[0] for f in SPECS[provider]["fields"] if f[3] and not values.get((provider,f[0]),"")]
    invalid = getattr(g, "payment_config_invalid", set()) if _in_app() else set()
    return not missing and provider not in invalid, missing + (["DECRYPTION_ERROR"] if provider in invalid else [])


def status():
    vals=_raw_values() if _in_app() else None
    result=[]
    for provider,spec in SPECS.items():
        if vals is None: vals={(p,k):runtime_value(k) for p,x in SPECS.items() for k,*_ in x["fields"]}
        ok,missing=configured(provider,vals)
        enabled=vals.get((provider,"__enabled"),"false").lower()=="true"
        if provider=="epay" and ok:
            # Each enabled EPay sub-type is its own storefront channel (epay_alipay, epay_wxpay ...).
            labels=dict(FIELD_OPTIONS["EPAY_TYPES"])
            for sub in [x for x in vals.get((provider,"EPAY_TYPES"),"").split(",") if x in labels]:
                result.append({"id":"epay_"+sub,"name":"易支付 · "+labels[sub],"enabled":enabled,"configured":True,"missing":[],"group":"epay","method":sub})
            continue
        result.append({"id":provider,"name":spec["name"],"enabled":enabled and ok,"configured":ok,"missing":missing})
    return result


def register(app, services):
    db, transaction, fail, body, success = (services.namespace[k] for k in ("db","transaction","fail","body","success"))
    require_admin, current, encrypt = services.namespace["require_admin"], services.namespace["current"], services.namespace["encrypt"]
    app.payment_config_decrypt=services.namespace["decrypt"]
    @app.get('/api/admin/payment-settings')
    def get_settings():
        require_admin(); vals=_raw_values(); channels=[]
        base=str(app.config.get('PUBLIC_BASE_URL') or '').rstrip('/')
        for provider,spec in SPECS.items():
            ok,missing=configured(provider,vals); enabled=vals.get((provider,"__enabled"),"false").lower()=="true"
            fields=[]
            for key,label,secret,required,typ,help_text in spec["fields"]:
                present=bool(vals.get((provider,key),"")); item={"key":key,"label":label,"secret":secret,"value":None if secret else vals.get((provider,key),""),"configured":present,"required":required,"type":typ,"help":help_text}
                if key in FIELD_OPTIONS: item["options"]=FIELD_OPTIONS[key]
                default=default_endpoint(key,vals)
                if default: item["default"]=default; item["effective"]=item["value"] or default
                if key in PLACEHOLDERS: item["placeholder"]=PLACEHOLDERS[key]
                fields.append(item)
            channels.append({"id":provider,"name":spec["name"],"enabled":enabled and ok,"configured":ok,"fields":fields,"callbacks":callbacks(provider,base)})
        warning='' if base.startswith('https://') else '站点公开地址（PUBLIC_BASE_URL）不是 HTTPS，支付平台通常拒绝向其发送回调；上线前请改为 HTTPS 域名。'
        return success(channels=channels, public_base_url=base, callback_warning=warning)
    @app.put('/api/admin/payment-settings/<provider>')
    def put_settings(provider):
        require_admin()
        if provider not in SPECS: fail('未知支付渠道',404)
        data=body(); enabled=data.get("enabled")
        if not isinstance(enabled,bool) or not isinstance(data.get("values",{}),dict) or not isinstance(data.get("clear_secrets",[]),list): fail('配置请求格式不合法')
        updates=data.get("values",{}); clear_list=data.get("clear_secrets",[])
        if any(not isinstance(k,str) for k in clear_list): fail('清空字段必须是字符串')
        clears=set(clear_list)
        allowed={f[0]:f for f in SPECS[provider]["fields"]}
        if any(k not in allowed for k in updates) or any(k not in allowed or not allowed[k][2] for k in clears): fail('未知或不可清除的字段')
        try:
            with transaction() as conn:
                old={}; damaged=set()
                for row in conn.execute('SELECT key,value_enc FROM payment_configs WHERE provider=?',(provider,)).fetchall():
                    if row['key'] == '__enabled': continue
                    try: old[(provider,row['key'])] = services.namespace['decrypt'](row['value_enc'])
                    except Exception: damaged.add(row['key'])
                # An explicit disable may discard unreadable rows; never re-enable an unreplaced damaged field.
                if enabled and any(k not in updates or not isinstance(updates[k],str) or not updates[k].strip() for k in damaged):
                    fail('已保存配置损坏，请保持关闭并重新填写相应字段',409)
                new=dict(old)
                for k,v in updates.items():
                    if not isinstance(v,str): fail('配置值必须为字符串')
                    if v.strip()=="":
                        if not allowed[k][2]: new.pop((provider,k),None)
                        continue
                    new[(provider,k)]=validate(k,v)
                for k in clears: new.pop((provider,k),None)
                if provider == "alipay" and new.get((provider,"ALIPAY_ENDPOINT")):
                    from urllib.parse import urlsplit
                    sandbox = new.get((provider,"ALIPAY_SANDBOX"),"false").lower()=="true"
                    is_sandbox = "alipaydev" in (urlsplit(new[(provider,"ALIPAY_ENDPOINT")]).hostname or "")
                    if sandbox != is_sandbox: fail('支付宝网关地址与沙箱模式不匹配（留空即可按开关自动选择）')
                if provider == "paypal" and new.get((provider,"PAYPAL_API_BASE")):
                    from urllib.parse import urlsplit
                    sandbox = new.get((provider,"PAYPAL_SANDBOX"),"false").lower()=="true"
                    is_sandbox = "sandbox" in (urlsplit(new[(provider,"PAYPAL_API_BASE")]).hostname or "")
                    if sandbox != is_sandbox: fail('PayPal API 地址与沙盒模式不匹配')
                missing=[f[0] for f in SPECS[provider]["fields"] if f[3] and not new.get((provider,f[0]),"")]
                if enabled and missing: fail('配置未完整，不能启用：'+', '.join(missing),409)
                conn.execute('DELETE FROM payment_configs WHERE provider=?',(provider,))
                for (p,k),v in new.items(): conn.execute('INSERT INTO payment_configs(provider,key,value_enc,updated_at) VALUES(?,?,?,datetime(\'now\'))',(p,k,encrypt(v)))
                conn.execute('INSERT INTO payment_configs(provider,key,value_enc,updated_at) VALUES(?,?,?,datetime(\'now\'))',(provider,'__enabled',encrypt('true' if enabled else 'false')))
                user=current(); conn.execute('INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,datetime(\'now\'))',(user['id'],'payment-settings.save',provider))
        except ValueError as exc:
            fail(str(exc), 400)
        g.pop('payment_config_snapshot',None); g.pop('payment_config_invalid',None)
        return get_settings()
