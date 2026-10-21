#!/usr/bin/env python3
"""Generate cURL config on stdout; keep API Secret only in process environment.
Use signed-request.sh which saves this output in a mode-0600 temporary file.
"""
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

if len(sys.argv) not in (3,4):
    raise SystemExit('用法：make_curl_config.py METHOD /api/v1/path [请求体JSON文件]')
method,path=sys.argv[1].upper(),sys.argv[2]
base=os.getenv('STORE_BASE_URL','').rstrip('/')
key,secret=os.getenv('STORE_API_KEY',''),os.getenv('STORE_API_SECRET','')
if not all((base,key,secret)):raise SystemExit('先设置 STORE_BASE_URL、STORE_API_KEY、STORE_API_SECRET')
p=urlsplit(base)
if not p.hostname or p.username or p.password or p.path not in ('','/') or p.query or p.fragment or (p.scheme!='https' and not (p.scheme=='http' and p.hostname in ('localhost','127.0.0.1','::1'))):
    raise SystemExit('商城地址必须是可信HTTPS origin；仅loopback允许HTTP')
if method not in ('GET','POST') or not path.startswith('/api/v1/') or any(c in path+key for c in '\r\n'):
    raise SystemExit('仅允许GET/POST商城v1接口，不允许换行')
parts=urlsplit(path)
if parts.scheme or parts.netloc or parts.fragment:raise SystemExit('路径格式不合法')
bodyfile=Path(sys.argv[3]).resolve() if len(sys.argv)==4 else None
body=bodyfile.read_bytes() if bodyfile else b''
if method=='GET' and body:raise SystemExit('GET不传请求体')
if method=='POST':
    if bodyfile is None:raise SystemExit('POST需提供JSON文件，内容不重排')
    if not isinstance(json.loads(body),dict):raise SystemExit('请求体需为JSON对象')
ts=str(int(time.time()));nonce=secrets.token_hex(16)
canonical='\n'.join((method,parts.path,ts,nonce,hashlib.sha256(body).hexdigest()))
signature=hmac.new(secret.encode(),canonical.encode(),hashlib.sha256).hexdigest()
def emit(k,v):
    if any(c in str(v) for c in '\r\n'):raise SystemExit('配置不允许换行')
    # JSON quoting is a valid cURL config quoted-string for these ASCII values.
    print(k+' = '+json.dumps(str(v),ensure_ascii=False))
emit('url',base+path);emit('request',method)
for h in ['Content-Type: application/json','X-Api-Key: '+key,'X-Timestamp: '+ts,'X-Nonce: '+nonce,'X-Signature: '+signature]:emit('header',h)
print('connect-timeout = 5\nmax-time = 15\nfail-with-body\nsilent\nshow-error')
if bodyfile:emit('data-binary','@'+str(bodyfile))
