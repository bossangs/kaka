"""Catalog and public bootstrap routes."""
import secrets
from flask import request, session
from . import payments

def register(app, services):
    db=services.namespace['db']; fail=services.namespace['fail']; success=services.namespace['success']; current=services.namespace['current']; user_view=services.namespace['user_view']; shop_info=services.namespace['shop_info']; product_view=services.namespace['product_view']
    @app.get('/api/bootstrap')
    def bootstrap():
        if not session.get('csrf'): session['csrf']=secrets.token_urlsafe(32)
        user=current(); return success(shop=shop_info(), csrf_token=session['csrf'], user=user_view(user) if user else None, payments=payments.payment_status())
    def list_categories(): return success(items=[dict(row) for row in db().execute('SELECT id,name,slug FROM categories ORDER BY id')])
    app.add_url_rule('/api/categories','categories',list_categories); app.add_url_rule('/api/v1/categories','external_categories',list_categories)
    def list_products():
        sql,args='SELECT * FROM products WHERE active=1',[]; category,query=request.args.get('category'),request.args.get('q','')
        if category:
            if not category.isdigit(): fail('分类ID不合法')
            sql+=' AND category_id=?'; args.append(int(category))
        if query: sql+=' AND (name LIKE ? OR description LIKE ?)'; args += ['%'+query[:100]+'%']*2
        return success(items=[product_view(row) for row in db().execute(sql+' ORDER BY id DESC LIMIT 500',args)])
    app.add_url_rule('/api/products','products',list_products); app.add_url_rule('/api/v1/products','external_products',list_products)
    @app.get('/api/products/<int:product_id>')
    def public_product(product_id):
        row=db().execute('SELECT * FROM products WHERE id=? AND active=1',(product_id,)).fetchone()
        if not row: fail('商品不存在',404)
        return success(product=product_view(row))
