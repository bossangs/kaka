"""Read-only upstream protocol adapters. No procurement, payments, or callbacks."""
import hashlib
import hmac
import time
from urllib.parse import urlencode, unquote_plus
from .common import APIError
from .site_http import send

DUJIAO_PREFIX = '/api/v1/upstream'
MAX_PAGES = 20
MAX_PRODUCTS = 20000


def dujiao_sign(secret, method, path, timestamp, body=b''):
    canonical = '\n'.join((method.upper(), path.split('?',1)[0], str(timestamp), hashlib.md5(body).hexdigest()))
    return hmac.new(secret.encode('utf-8'), canonical.encode('utf-8'), hashlib.sha256).hexdigest()


def _dujiao(site, endpoint, key, secret, app, query=None):
    if endpoint not in ('/ping','/categories','/products'):
        raise APIError('不支持该上游操作',400)
    path=DUJIAO_PREFIX+endpoint
    method='POST' if endpoint=='/ping' else 'GET'
    stamp=str(int(time.time())); body=b''
    headers={'Accept':'application/json','Dujiao-Next-Api-Key':key,'Dujiao-Next-Timestamp':stamp,
             'Dujiao-Next-Signature':dujiao_sign(secret,method,path,stamp,body)}
    result=send(site,method,path,query or {},body,headers,app)
    if result.get('ok') is not True:
        raise APIError('独角 Next 拒绝请求，请核对凭据审批和接口权限',502)
    return result


def _string(value, limit=1000):
    return value[:limit] if isinstance(value,str) else ''


def _identity(value):
    if isinstance(value,bool) or not isinstance(value,(int,str)) or not str(value) or len(str(value))>256:
        raise APIError('上游商品标识格式异常',502)
    return str(value)


def _name(value):
    if isinstance(value,str): return value[:500]
    if isinstance(value,dict):
        for key in ('zh-CN','zh-cn','zh','en','en-US','zh-TW'):
            if isinstance(value.get(key),str) and value[key]: return value[key][:500]
        for text in value.values():
            if isinstance(text,str) and text:return text[:500]
    return ''


def _dujiao_products(items):
    if not isinstance(items,list):raise APIError('独角 Next 商品列表格式异常',502)
    products=[]
    for p in items:
        if not isinstance(p,dict):raise APIError('上游商品格式异常',502)
        pid=_identity(p.get('id')); skus=p.get('skus') or []
        if not isinstance(skus,list) or len(skus)>1000:raise APIError('上游 SKU 格式异常',502)
        variants=[]
        for s in skus:
            if not isinstance(s,dict):raise APIError('上游 SKU 格式异常',502)
            variants.append({'id':_identity(s.get('id')),'sku_code':_string(s.get('sku_code')),
                'price_amount':_string(s.get('price_amount',s.get('price',''))),
                'stock_quantity':s.get('stock_quantity') if type(s.get('stock_quantity')) is int else None,
                'stock_status':_string(s.get('stock_status')),'is_active':s.get('is_active') is not False})
        products.append({'id':pid,'name':_name(p.get('title') or p.get('name')) or ('商品 '+pid),
            'price_amount':_string(p.get('price_amount')),'currency':_string(p.get('currency','CNY'),16),
            'category_id':str(p.get('category_id','')),'is_active':p.get('is_active') is not False,
            'fulfillment_type':_string(p.get('fulfillment_type'),32),'skus':variants})
    return products


def _dujiao_catalog(site,key,secret,app):
    raw=_dujiao(site,'/categories',key,secret,app)
    cats=raw.get('categories')
    if not isinstance(cats,list) or len(cats)>5000:raise APIError('上游分类格式或数量异常',502)
    categories=[]
    for c in cats:
        if not isinstance(c,dict):raise APIError('上游分类格式异常',502)
        categories.append({'id':_identity(c.get('id')),'name':_name(c.get('name')),'parent_id':str(c.get('parent_id','0'))})
    products=[]; seen=set(); expected_total=None
    for page in range(1,MAX_PAGES+1):
        raw=_dujiao(site,'/products',key,secret,app,{'page':page,'page_size':50})
        batch=_dujiao_products(raw.get('items'))
        total=raw.get('total')
        if type(total) is not int or not 0<=total<=MAX_PRODUCTS:
            raise APIError('上游分页总数异常，未覆盖原缓存',502)
        if expected_total is None:expected_total=total
        elif total!=expected_total:raise APIError('同步期间上游商品数量变化，请重试',502)
        if raw.get('page',page)!=page:raise APIError('上游分页页码异常',502)
        for p in batch:
            if p['id'] in seen:raise APIError('上游分页出现重复商品，未覆盖原缓存',502)
            seen.add(p['id']);products.append(p)
        if len(products)==total:return {'categories':categories,'products':products}
        if len(products)>total or not batch:raise APIError('上游分页不完整，未覆盖原缓存',502)
    raise APIError('上游商品超过本次同步20页上限，未覆盖原缓存',502)


def test_connection(site,api_key,api_secret,app):
    protocol=site.get('protocol','dujiao_next')
    if protocol=='dujiao_next':
        data=_dujiao(site,'/ping',api_key,api_secret,app)
        return {k:data[k] for k in ('site_name','protocol_version','currency','balance') if isinstance(data.get(k),(str,int,float)) and not isinstance(data.get(k),bool)}
    if protocol=='acg_faka':return _acg_test(site,api_key,api_secret,app)
    raise APIError('不支持的外部站点协议',400)


def fetch_catalog(site,api_key,api_secret,app):
    protocol=site.get('protocol','dujiao_next')
    if protocol=='dujiao_next':return _dujiao_catalog(site,api_key,api_secret,app)
    if protocol=='acg_faka':return _acg_catalog(site,api_key,api_secret,app)
    raise APIError('不支持的外部站点协议',400)


def _php_scalar(value):
    if value is None:return None
    if isinstance(value,bool):return '1' if value else '0'
    if isinstance(value,(str,int,float)):return str(value)
    raise APIError('当前适配仅支持标量表单参数，不支持SKU组合参数',400)


def acg_sign(params,secret):
    """PHP ksort -> http_build_query -> urldecode(query+'&key='+secret) -> md5.

    Array/SKU serialization is deliberately unsupported, not approximated.
    """
    from urllib.parse import unquote_to_bytes
    pairs=[]
    for k in sorted(params):
        if k=='sign' or params[k]=='':continue
        value=_php_scalar(params[k])
        if value is not None:pairs.append((k,value))
    raw=(urlencode(pairs)+'&key='+secret).replace('+',' ')
    return hashlib.md5(unquote_to_bytes(raw)).hexdigest()


def _acg(site,endpoint,key,secret,app,params=None):
    # First release reads the catalog only; no hidden procurement endpoints.
    if endpoint not in ('items',):raise APIError('当前版本未实现该 ACG 操作',400)
    payload=dict(params or {});payload['app_id']=key
    payload['sign']=acg_sign(payload,secret)
    body=urlencode([(k,_php_scalar(v)) for k,v in payload.items() if v is not None]).encode('ascii')
    data=send(site,'POST','/shared/commodity/'+endpoint,{},body,
              {'Accept':'application/json','Content-Type':'application/x-www-form-urlencoded'},app)
    if type(data.get('code')) is not int or data.get('code')!=200:
        raise APIError('ACG-Faka 拒绝请求，请核对应用凭据和共享权限',502)
    return data.get('data')


def _acg_normalize(data):
    if not isinstance(data,list) or len(data)>5000:raise APIError('ACG 分类列表格式或数量异常',502)
    categories=[];products=[];seen=set();category_ids=set()
    for cat in data:
        if not isinstance(cat,dict):raise APIError('ACG 分类格式异常',502)
        cid=_identity(cat.get('id'))
        if cid in category_ids:raise APIError('ACG 分类标识重复',502)
        category_ids.add(cid)
        categories.append({'id':cid,'name':_name(cat.get('name')) or ('分类 '+cid)})
        children=cat.get('children',[])
        if not isinstance(children,list):raise APIError('ACG 分类商品格式异常',502)
        for p in children:
            if not isinstance(p,dict):raise APIError('ACG 商品格式异常',502)
            code=_identity(p.get('code'))
            if code in seen:raise APIError('ACG 商品对接码重复，未覆盖原缓存',502)
            seen.add(code)
            price=p.get('user_price',p.get('price',''))
            stock=p.get('stock')
            if isinstance(stock,str) and stock.lstrip('-').isdigit():stock=int(stock)
            products.append({'id':code,'code':code,'remote_id':str(p.get('id','')),
                'name':_name(p.get('name')) or ('商品 '+code),'category_id':cid,
                'price_amount':str(price)[:64] if isinstance(price,(str,int,float)) and not isinstance(price,bool) else '',
                'currency':_string(p.get('currency_code',''),16),'stock_quantity':stock if type(stock) is int else None,
                'is_active':p.get('status',1) in (1,'1',True),'fulfillment_type':str(p.get('delivery_way',''))[:32],
                'skus':[], 'variants_supported':False,'stock_is_snapshot':True})
            if len(products)>MAX_PRODUCTS:raise APIError('ACG 商品数量超过限制',502)
    return {'categories':categories,'products':products}


def _acg_test(site,key,secret,app):
    _acg_normalize(_acg(site,'items',key,secret,app))
    return {'site_name':site.get('name','ACG-Faka'),'protocol_version':'ACG shared/items'}


def _acg_catalog(site,key,secret,app):
    return _acg_normalize(_acg(site,'items',key,secret,app))
