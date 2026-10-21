import hashlib
import hmac
import json
from urllib.parse import parse_qs
from flask import Flask
import pytest
from shop.common import APIError
from shop.site_protocols import dujiao_sign, acg_sign, test_connection as check_connection, fetch_catalog, _acg


def make_app(transport):
    app=Flask(__name__);app.config.update(TESTING=True,EXTERNAL_SITES_NETWORK_ENABLED=False,EXTERNAL_SITES_TEST_TRANSPORT=transport)
    return app


def test_dujiao_fixed_vector_and_query_exclusion():
    assert dujiao_sign('test-secret','post','/api/v1/upstream/ping',1709625600)== '03419b88950f9799b0f46f91ae128bdf4d39fa7f134563b28e0406ccb4d54c7c'
    assert dujiao_sign('test-secret','GET','/api/v1/upstream/products?p=2',123)==dujiao_sign('test-secret','GET','/api/v1/upstream/products',123)
    assert dujiao_sign('a','POST','/x',123,b'{"n":1}')!=dujiao_sign('a','POST','/x',123,b'{ "n":1}')


def test_acg_php_native_signature_vectors():
    # Generated independently with PHP ksort/http_build_query/urldecode/md5.
    assert acg_sign({'app_id':'123','code':'黑 色+A%2B','empty':'','zero':'0'},'key+percent%2B尾')=='71944a6eb198f5ccf203fc3668d65914'
    assert acg_sign({'app_id':'demo-app'},'demo-secret')=='8173ec2f2be5afd0d2b9e9f7c2cdf085'
    assert acg_sign({'app_id':'123','sign':'ignored'},'key')==acg_sign({'app_id':'123'},'key')
    assert acg_sign({'app_id':'123','zero':'0'},'key')!=acg_sign({'app_id':'123'},'key')
    with pytest.raises(APIError):acg_sign({'app_id':'123','sku':{'颜色':'红'}},'key')


def test_dujiao_wire_signature_and_pagination():
    calls=[]
    def upstream(site,method,path,query,body,headers):
        calls.append((method,path,query))
        canonical=f'{method}\n{path}\n{headers["Dujiao-Next-Timestamp"]}\n{hashlib.md5(body).hexdigest()}'
        assert headers['Dujiao-Next-Signature']==hmac.new(b'secret',canonical.encode(),hashlib.sha256).hexdigest()
        assert headers['Dujiao-Next-Api-Key']=='key';assert body==b''
        if path.endswith('/ping'):
            assert method=='POST';return {'ok':True,'site_name':'模拟站','balance':'10.00','currency':'CNY','protocol_version':'1.0','api_secret':'must-not-leak'}
        assert method=='GET'
        if path.endswith('/categories'):return {'ok':True,'categories':[{'id':1,'name':{'zh-CN':'分类'}}]}
        page=query['page'];assert query['page_size']==50
        return {'ok':True,'items':[{'id':page,'title':{'zh-CN':'商品'+str(page)},'price_amount':'1.00','skus':[{'id':page*10,'sku_code':'A'}]}], 'total':2,'page':page,'page_size':1}
    app=make_app(upstream);site={'protocol':'dujiao_next','base_url':'https://dujiao.example.test'}
    result=check_connection(site,'key','secret',app)
    assert 'api_secret' not in result
    catalog=fetch_catalog(site,'key','secret',app)
    assert [p['id'] for p in catalog['products']]==['1','2']
    assert catalog['products'][0]['skus'][0]['id']=='10'
    assert len(calls)==4


def test_dujiao_rejects_partial_duplicate_changed_total_and_error():
    state={'mode':'partial'}
    def upstream(site,method,path,query,body,headers):
        if path.endswith('/categories'):return {'ok':True,'categories':[]}
        if state['mode']=='error':return {'ok':False,'error_message':'secret'}
        page=query['page'];total=2 if state['mode']!='changed' or page==1 else 3
        items=[] if state['mode']=='partial' and page==2 else [{'id':1,'title':{'en':'A'}}]
        return {'ok':True,'total':total,'items':items,'page':page}
    app=make_app(upstream);site={'protocol':'dujiao_next','base_url':'https://dujiao.example.test'}
    for mode in ('partial','duplicate','changed','error'):
        state['mode']=mode
        with pytest.raises(APIError) as e:fetch_catalog(site,'key','secret',app)
        assert 'secret' not in str(e.value)


def test_acg_form_catalog_identity_and_whitelisted_data():
    calls=[]
    def upstream(site,method,path,query,body,headers):
        assert method=='POST' and path=='/shared/commodity/items' and query=={}
        assert headers['Content-Type']=='application/x-www-form-urlencoded'
        p=parse_qs(body.decode());assert p['app_id']==['demo-app'];assert p['sign']==['8173ec2f2be5afd0d2b9e9f7c2cdf085'];assert 'app_key' not in p
        calls.append(path)
        return {'code':200,'data':[{'id':3,'name':'分类','children':[{'id':7,'code':'ACG-CODE','name':'模拟商品','price':'2.00','user_price':'1.80','stock':'9','status':1,'config':{'secret':'must-not-cache'},'secret':'must-not-cache'}]}]}
    app=make_app(upstream);site={'protocol':'acg_faka','name':'模拟ACG','base_url':'https://acg.example.test'}
    assert check_connection(site,'demo-app','demo-secret',app)['site_name']=='模拟ACG'
    data=fetch_catalog(site,'demo-app','demo-secret',app)
    assert len(data['categories'])==1 and len(data['products'])==1
    p=data['products'][0];assert p['id']=='ACG-CODE' and p['remote_id']=='7' and p['price_amount']=='1.80'
    assert p['stock_quantity']==9 and p['stock_is_snapshot'] is True
    assert p['skus']==[] and p['variants_supported'] is False
    assert 'secret' not in json.dumps(data) and len(calls)==2


def test_acg_error_envelopes_and_non_catalog_operations_rejected():
    app=make_app(lambda *args:{'code':0,'msg':'secret'})
    site={'protocol':'acg_faka','base_url':'https://acg.example.test'}
    with pytest.raises(APIError):fetch_catalog(site,'k','s',app)
    for operation in ('trade','draft','draftCard','query','stock','item','valuation'):
        with pytest.raises(APIError):_acg(site,operation,'k','s',app)
    app.config['EXTERNAL_SITES_TEST_TRANSPORT']=lambda *args:{'code':200,'data':{'items':[]}}
    with pytest.raises(APIError):fetch_catalog(site,'k','s',app)
    app.config['EXTERNAL_SITES_TEST_TRANSPORT']=lambda *args:{'code':200,'data':[{'id':1,'name':'分类','children':[{'code':'dup','name':'A'},{'code':'dup','name':'B'}]}]}
    with pytest.raises(APIError):fetch_catalog(site,'k','s',app)
