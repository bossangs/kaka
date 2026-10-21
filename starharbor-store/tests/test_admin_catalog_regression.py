from test_payment_config import app,client,admin

def test_admin_category_list_is_json_and_supports_product_creation(client):
    token=admin(client);h={'X-CSRF-Token':token}
    r=client.get('/api/admin/categories');assert r.status_code==200 and r.is_json and r.json['items']==[]
    cat=client.post('/api/admin/categories',json={'name':'隔离测试分类','slug':'isolated-test'},headers=h)
    assert cat.status_code==200;cid=cat.json['category']['id']
    categories=client.get('/api/admin/categories');assert categories.status_code==200
    assert categories.json['items'][0]['id']==cid
    r=client.post('/api/admin/products',json={'name':'临时测试商品','description':'仅用于本地回归','price_cents':1234,'delivery_type':'manual','category_id':cid,'stock':3,'badge':'推荐','active':True},headers=h)
    assert r.status_code==200;rj=r.json['product'];pid=rj['id'];original_accent=rj['accent']
    assert client.get('/api/admin/products').json['items'][0]['id']==pid
    assert client.get('/api/products?category='+str(cid)).json['items'][0]['badge']=='推荐'
    r=client.put('/api/admin/products/'+str(pid),json={'name':'修改后临时商品','active':False},headers=h)
    assert r.status_code==200 and r.json['product']['accent']==original_accent
    assert client.get('/api/products').json['items']==[]
    assert len(client.get('/api/admin/products').json['items'])==1

def test_empty_store_is_not_a_service_error(client):
    assert client.get('/api/categories').status_code==200
    assert client.get('/api/categories').json['items']==[]
    assert client.get('/api/products').status_code==200
    assert client.get('/api/products').json['items']==[]
    html=client.get('/').get_data(as_text=True)
    assert 'productGrid' in html and 'categoryPills' in html

def test_catalog_admin_endpoints_keep_permission_guard(client):
    assert client.get('/api/admin/categories').status_code==401
    assert client.get('/api/admin/products').status_code==401


def test_category_crud_protects_referenced_active_and_inactive_products(client):
    token=admin(client);h={'X-CSRF-Token':token}
    r=client.post('/api/admin/categories',json={'name':'分类A','slug':'category-a'},headers=h);assert r.status_code==200
    cid=r.json['category']['id']
    r=client.put('/api/admin/categories/'+str(cid),json={'name':'编辑后的分类','slug':'category-edited'},headers=h)
    assert r.status_code==200 and r.json['category']['name']=='编辑后的分类'
    assert client.get('/api/categories').json['items'][0]['slug']=='category-edited'
    assert client.post('/api/admin/categories',json={'name':'重复标识','slug':'category-edited'},headers=h).status_code==409
    assert client.post('/api/admin/categories',json={'name':'非法标识','slug':'INVALID/slug'},headers=h).status_code==400
    p=client.post('/api/admin/products',json={'name':'分类保护测试商品','price_cents':100,'delivery_type':'manual','category_id':cid,'stock':1,'active':True},headers=h).json['product']
    assert client.delete('/api/admin/categories/'+str(cid),json={},headers=h).status_code==409
    assert client.delete('/api/admin/products/'+str(p['id']),json={},headers=h).status_code==200
    assert client.delete('/api/admin/categories/'+str(cid),json={},headers=h).status_code==409
    assert client.put('/api/admin/products/'+str(p['id']),json={'category_id':None},headers=h).status_code==200
    assert client.delete('/api/admin/categories/'+str(cid),json={},headers=h).status_code==200
    assert client.get('/api/admin/categories').json['items']==[]
    assert client.delete('/api/admin/categories/'+str(cid),json={},headers=h).status_code==404
    assert client.put('/api/admin/categories/999999',json={'name':'不存在','slug':'absent'},headers=h).status_code==404


def test_category_write_auth_and_csrf(client):
    token=client.get('/api/bootstrap').json['csrf_token'];h={'X-CSRF-Token':token}
    assert client.post('/api/admin/categories',json={'name':'分类','slug':'guest'},headers=h).status_code==401
    assert client.post('/api/auth/register',json={'email':'category-user@example.test','password':'LocalTestOnly123!'},headers=h).status_code==200
    assert client.get('/api/admin/categories').status_code==403
    assert client.post('/api/admin/categories',json={'name':'分类','slug':'user'},headers=h).status_code==403
    assert client.delete('/api/admin/categories/1',json={},headers=h).status_code==403
    client.post('/api/auth/logout',json={},headers=h)
    token=admin(client)
    assert client.post('/api/admin/categories',json={'name':'分类','slug':'no-csrf'}).status_code==403
