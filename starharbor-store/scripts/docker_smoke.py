#!/usr/bin/env python3
"""Live zero-value smoke test. Requires explicit --write-demo and local .env.
Creates test products/orders; never performs a real payment or search submission.
"""
import argparse
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit
import requests

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--base',default='http://127.0.0.1:8080')
p.add_argument('--write-demo',action='store_true')
a=p.parse_args()
if not a.write_demo or urlsplit(a.base).hostname not in ('127.0.0.1','localhost'):
    raise SystemExit('仅允许本机测试，必须显式加 --write-demo；会新增零元测试商品和订单')
env={}
for line in (Path(__file__).resolve().parents[1]/'.env').read_text().splitlines():
    if line and not line.lstrip().startswith('#') and '=' in line:
        k,v=line.split('=',1);env[k]=v.strip().strip('"').strip("'")
if env.get('DEMO_SEED','').lower()!='true':
    raise SystemExit('仅允许 DEMO_SEED=true 的本地演示实例')
s=requests.Session();base=a.base.rstrip('/');checks=[]
def check(condition,name):
    if not condition:raise AssertionError(name)
    checks.append(name);print('PASS '+name)
def get(path):
    r=s.get(base+path,timeout=10);r.raise_for_status();return r.json()
csrf=get('/api/bootstrap')['csrf_token']
def write(path,data,token=None,method='POST'):
    headers={'X-CSRF-Token':csrf}
    if token:headers['X-Order-Token']=token
    r=s.request(method,base+path,json=data,headers=headers,timeout=15)
    if not r.ok:raise AssertionError(f'{path} HTTP {r.status_code}')
    j=r.json();assert j.get('ok');return j
check(get('/health')['ok'],'Docker health')
write('/api/auth/login',{'email':env['ADMIN_EMAIL'],'password':env['ADMIN_PASSWORD']})
check(get('/api/admin/dashboard')['ok'],'administrator login and dashboard')
tag=secrets.token_hex(4)
cat=write('/api/admin/categories',{'name':'验收分类 '+tag,'slug':'smoke-'+tag})['category']
products=[]
for kind in ('auto','manual'):
    pr=write('/api/admin/products',{'name':'零元验收 '+kind+' '+tag,'price_cents':0,'description':'TEST ONLY','category_id':cat['id'],'delivery_type':kind,'stock':5 if kind=='manual' else 0,'accent':'#c4e8d8','active':True})['product']
    products.append(pr)
    if kind=='auto':write('/api/admin/products/'+str(pr['id'])+'/cards',{'codes':['TEST-SMOKE-'+tag+'-1','TEST-SMOKE-'+tag+'-2']})
check(get('/api/products/'+str(products[0]['id']))['product']['stock']==2,'encrypted card import and stock')
guest=requests.Session();gc=guest.get(base+'/api/bootstrap',timeout=10).json()['csrf_token']
def guest_write(path,data,token=None):
    h={'X-CSRF-Token':gc}
    if token:h['X-Order-Token']=token
    r=guest.post(base+path,json=data,headers=h,timeout=15);assert r.ok,(path,r.status_code);return r.json()
created=guest_write('/api/orders',{'email':'smoke@example.test','lookup_password':'SmokeLookupPass9','items':[{'product_id':pr['id'],'quantity':1} for pr in products]})
no=created['order']['order_no'];ot=created['order_token']
paid=guest_write('/api/orders/'+no+'/checkout',{'provider':'free'},ot)['order']
check(paid['status']=='paid' and len(paid['deliveries'])==1,'mixed order auto delivery and manual pending')
again=guest_write('/api/orders/'+no+'/checkout',{'provider':'free'},ot)['order']
check(len(again['deliveries'])==1,'duplicate checkout does not redeliver')
fulfilled=write('/api/admin/orders/'+no+'/fulfill',{'content':'TEST 手工交付已完成'})['order']
check(fulfilled['status']=='fulfilled' and len(fulfilled['deliveries'])==2,'manual fulfillment')
lookup=guest_write('/api/orders/lookup',{'order_no':no,'email':'smoke@example.test','lookup_password':'SmokeLookupPass9'})
check(len(lookup['order']['deliveries'])==2,'guest lookup reveals only authorized delivery')
check(guest.get(base+'/api/orders/'+no,timeout=10).status_code==403,'order token required')
key=write('/api/admin/api-keys',{'name':'自有网站验收 '+tag})
def external(method,path,data=None,nonce=None):
    raw=b'' if data is None else json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
    ts=str(int(time.time()));nn=nonce or secrets.token_hex(16)
    canonical='\n'.join([method,path,ts,nn,hashlib.sha256(raw).hexdigest()])
    sig=hmac.new(key['api_secret'].encode(),canonical.encode(),hashlib.sha256).hexdigest()
    headers={'X-Api-Key':key['api_key'],'X-Timestamp':ts,'X-Nonce':nn,'X-Signature':sig,'Content-Type':'application/json'}
    return s.request(method,base+path,data=raw if data else None,headers=headers,timeout=15)
check(external('GET','/api/v1/products').status_code==200,'self-owned site signed catalog API')
nonce=secrets.token_hex(16)
check(external('GET','/api/v1/categories',nonce=nonce).status_code==200 and external('GET','/api/v1/categories',nonce=nonce).status_code==409,'API nonce replay protection')
payload={'idempotency_key':'smoke-'+tag,'email':'api@example.test','lookup_password':'SmokeLookupPass9','items':[{'product_id':products[1]['id'],'quantity':1}]}
x=external('POST','/api/v1/orders',payload).json();y=external('POST','/api/v1/orders',payload).json()
check(x['ok'] and y['ok'] and x['order']['order_no']==y['order']['order_no'],'external create and idempotency')
check(x['order'].get('source',{}).get('type')=='api','order source website recorded')
write('/api/admin/api-keys/'+str(key['key_id']),{},method='DELETE')
check(external('GET','/api/v1/products').status_code==401,'revoked key rejected')
check(s.get(base+'/sitemap.xml',timeout=10).status_code==200 and 'Disallow: /' in s.get(base+'/robots.txt',timeout=10).text,'SEO sitemap and safe default robots')
preview=write('/api/admin/seo/indexnow',{'dry_run':True})
check(preview['preview']['dry_run'] is True,'IndexNow preview only; no external submission')
check(s.get(base+'/api/admin/orders.csv',timeout=10).headers.get('Content-Type','').startswith('text/csv'),'order CSV export')
for pr in products:write('/api/admin/products/'+str(pr['id']),{},method='DELETE')
print(f'ALL {len(checks)} LIVE DOCKER CHECKS PASSED. Only zero-value demo orders; no external payment/submission.')
