#!/usr/bin/env python3
"""Starharbor signed API client; Python standard library only."""
import argparse
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request


def call(method, path, payload=None):
    base = os.environ.get('SHOP_API_BASE', '').rstrip('/')
    key = os.environ.get('SHOP_API_KEY', '')
    secret = os.environ.get('SHOP_API_SECRET', '')
    if not all((base, key, secret)):
        raise SystemExit('请设置 SHOP_API_BASE、SHOP_API_KEY、SHOP_API_SECRET 环境变量')
    if urllib.parse.urlsplit(base).scheme not in ('https', 'http'):
        raise SystemExit('API 地址必须为 http(s)')
    body = b'' if payload is None else json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)
    signed_path = path.split('?', 1)[0]
    canonical = '\n'.join((method, signed_path, timestamp, nonce, hashlib.sha256(body).hexdigest()))
    signature = hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()
    headers = {'Accept':'application/json', 'X-Api-Key':key, 'X-Timestamp':timestamp,
               'X-Nonce':nonce, 'X-Signature':signature}
    if payload is not None: headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(base + path, data=None if payload is None else body,
                                     headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as r:
            result = json.load(r)
    except urllib.error.HTTPError as e:
        # 不打印请求头和商户密钥。
        raise SystemExit(f'HTTP {e.code}: {e.read().decode("utf-8", "replace")[:1000]}')
    if not result.get('ok'):
        raise SystemExit('接口业务失败：' + str(result.get('error', 'unknown')))
    return result


def main():
    p = argparse.ArgumentParser(description='星屿商城外部网站 API 示例')
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('products'); sub.add_parser('categories')
    c = sub.add_parser('create'); c.add_argument('json_file', help='订单JSON文件；含idempotency_key')
    c = sub.add_parser('order'); c.add_argument('order_no')
    c = sub.add_parser('checkout'); c.add_argument('order_no'); c.add_argument('provider', choices=['alipay','wechat','paypal','free'])
    a = p.parse_args()
    if a.cmd in ('products', 'categories'): result = call('GET', '/api/v1/' + a.cmd)
    elif a.cmd == 'create':
        with open(a.json_file, encoding='utf-8') as f: payload = json.load(f)
        result = call('POST', '/api/v1/orders', payload)
    elif a.cmd == 'order': result = call('GET', '/api/v1/orders/' + urllib.parse.quote(a.order_no, safe=''))
    else: result = call('POST', '/api/v1/orders/' + urllib.parse.quote(a.order_no, safe='') + '/checkout', {'provider':a.provider})
    # 订单响应可能含已发货卡密，仅在可信本机终端查看，勿写公共CI日志。
    print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == '__main__': main()
