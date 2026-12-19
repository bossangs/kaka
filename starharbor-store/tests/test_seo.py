import os, sqlite3
from unittest.mock import patch
import pytest
from flask import Flask
from shop import seo

@pytest.fixture
def app(tmp_path, monkeypatch):
    dbpath=tmp_path/'seo.db'; conn=sqlite3.connect(dbpath); conn.row_factory=sqlite3.Row
    conn.executescript('CREATE TABLE products(id INTEGER PRIMARY KEY,name TEXT,description TEXT,price_cents INTEGER,stock INTEGER,active INTEGER,category_id INTEGER); CREATE TABLE categories(id INTEGER PRIMARY KEY,name TEXT,slug TEXT); INSERT INTO categories VALUES(1,"分类","cat"); INSERT INTO products VALUES(1,"<商品>","<b>说明</b>",1234,2,1,1); INSERT INTO products VALUES(2,"下架","",1,1,0,1);'); conn.commit()
    app=Flask(__name__,template_folder='../templates'); app.config.update(SECRET_KEY='x'*40,PUBLIC_BASE_URL='https://shop.example')
    def db(): return conn
    def admin(): return {'id':1,'role':'admin'}
    seo.register(app,db,admin,lambda r: dict(r))
    return app

def test_ssr_escaped_and_jsonld(app):
    html=app.test_client().get('/products/1').get_data(as_text=True)
    assert '&lt;商品&gt;' in html and '<b>说明</b>' not in html
    assert 'application/ld+json' in html and 'Product' in html

def test_sitemap_only_public_and_robots(app, monkeypatch):
    c=app.test_client(); xml=c.get('/sitemap.xml').get_data(as_text=True); assert '/products/1' in xml and '/products/2' not in xml and '/categories/cat' in xml
    assert 'Disallow: /' in c.get('/robots.txt').get_data(as_text=True)
    monkeypatch.setenv('SEO_INDEXING_ENABLED','true'); assert 'Disallow: /api' in c.get('/robots.txt').get_data(as_text=True)

def test_indexnow_dryrun_and_no_network(app, monkeypatch):
    monkeypatch.setenv('INDEXNOW_ENABLED','true'); monkeypatch.setenv('INDEXNOW_KEY','a'*32)
    with patch.object(seo.requests,'post') as post:
        r=app.test_client().post('/api/admin/seo/indexnow',json={'dry_run':True}); assert r.status_code==200 and r.json['preview']['count'] == 3; post.assert_not_called()

def test_key_file(app, monkeypatch):
    monkeypatch.setenv('INDEXNOW_ENABLED','true'); monkeypatch.setenv('INDEXNOW_KEY','a'*32)
    r=app.test_client().get('/'+'a'*32+'.txt'); assert r.status_code==200 and r.data.strip()==b'a'*32

def test_canonical_rejects_cross_origin_forms(app):
    c=app.test_client()
    for value in ('//evil.example/x', '/https://evil.example/x', 'https://evil.example/x',
                  '/products/1#fragment', r'/products\\1', 'javascript:alert(1)'):
        r=c.put('/api/admin/seo/product/1', json={'canonical': value})
        assert r.status_code == 400, value
    r=c.put('/api/admin/seo', json={'site_canonical':'/https://evil.example'})
    assert r.status_code == 400

def test_site_canonical_home_meta_and_two_gate_indexing(app, monkeypatch):
    monkeypatch.setenv('SEO_INDEXING_ENABLED','true')
    c=app.test_client()
    assert c.get('/robots.txt').status_code == 200
    assert 'Disallow: /api' in c.get('/robots.txt').get_data(as_text=True)
    c.put('/api/admin/seo', json={'enabled':False, 'site_canonical':'/store'})
    assert 'Disallow: /\n' in c.get('/robots.txt').get_data(as_text=True)
    meta=seo.home_meta(app, lambda: c.connection if False else app.extensions['seo_db']())
    assert meta['canonical'] == 'https://shop.example/store' and meta['robots'] == 'noindex,nofollow'

def test_indexnow_non2xx_and_timeout_are_controlled(app, monkeypatch):
    monkeypatch.setenv('SEO_INDEXING_ENABLED','true'); monkeypatch.setenv('INDEXNOW_ENABLED','true'); monkeypatch.setenv('INDEXNOW_KEY','a'*32)
    c=app.test_client(); c.put('/api/admin/seo', json={'enabled':True, 'indexnow':True})
    with patch.object(seo.requests, 'post', side_effect=seo.requests.Timeout()):
        r=c.post('/api/admin/seo/indexnow', json={'dry_run':False,'confirm':'SUBMIT'})
        assert r.status_code == 502 and r.json['ok'] is False
    response=type('Response', (), {'status_code': 429})()
    with patch.object(seo.requests, 'post', return_value=response) as post:
        r=c.post('/api/admin/seo/indexnow', json={'dry_run':False,'confirm':'SUBMIT'})
        assert r.status_code == 502 and r.json['ok'] is False
        assert post.call_args.kwargs['allow_redirects'] is False
    assert c.post('/api/admin/seo/indexnow', json={'urls':[]}).status_code == 400
