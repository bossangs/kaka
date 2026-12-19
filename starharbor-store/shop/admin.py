"""Feature route registration."""
from flask import request, session, g, render_template, jsonify, Response
from werkzeug.security import check_password_hash, generate_password_hash
import csv, io, json, hashlib, hmac, os, re, secrets, sqlite3, time
from datetime import datetime, timezone
from urllib.parse import urlsplit
from .common import APIError, digest, email, number, password, text, truth, utc
from . import payments

def register(app, services):
    db = services.namespace["db"]
    transaction = services.namespace["transaction"]
    fail = services.namespace["fail"]
    body = services.namespace["body"]
    success = services.namespace["success"]
    current = services.namespace["current"]
    require_user = services.namespace["require_user"]
    require_admin = services.namespace["require_admin"]
    user_view = services.namespace["user_view"]
    shop_info = services.namespace["shop_info"]
    product_view = services.namespace["product_view"]
    order_view = services.namespace["order_view"]
    order_by_no = services.namespace["order_by_no"]
    authorize_order = services.namespace["authorize_order"]
    rate_limit = services.namespace["rate_limit"]
    release_inventory = services.namespace["release_inventory"]
    expire_orders = services.namespace["expire_orders"]
    authenticate_api = services.namespace["authenticate_api"]
    encrypt = services.namespace["encrypt"]
    decrypt = services.namespace["decrypt"]
    payments = __import__("shop.payments", fromlist=["*"])
    def audit(action, target):
        user = current()
        db().execute('INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)', (user['id'] if user else None, action, str(target)[:120], utc()))

    @app.get('/api/admin/dashboard')
    def dashboard():
        require_admin()
        conn = db()
        stats = {
            'revenue_cents': conn.execute("SELECT coalesce(sum(total_cents),0) FROM orders WHERE status IN ('paid','fulfilled')").fetchone()[0],
            'paid_orders': conn.execute("SELECT count(*) FROM orders WHERE status IN ('paid','fulfilled')").fetchone()[0],
            'pending_orders': conn.execute("SELECT count(*) FROM orders WHERE status='pending'").fetchone()[0],
            'products': conn.execute('SELECT count(*) FROM products WHERE active=1').fetchone()[0],
            'available_cards': conn.execute("SELECT count(*) FROM cards WHERE status='available'").fetchone()[0],
        }
        all_products = services.namespace['product_views'](conn.execute('SELECT * FROM products WHERE active=1'))
        return success(stats=stats, recent_orders=services.namespace['order_views'](conn.execute('SELECT * FROM orders ORDER BY id DESC LIMIT 8'), internal=True), low_stock=[p for p in all_products if p['stock'] < 5])

    @app.route('/api/admin/categories', methods=['GET', 'POST'])
    @app.route('/api/admin/categories/<int:category_id>', methods=['PUT', 'DELETE'])
    def admin_categories(category_id=None):
        require_admin()
        if request.method == 'GET': return success(items=[dict(row) for row in db().execute('SELECT id,name,slug FROM categories ORDER BY id')])
        if request.method == 'DELETE':
            with transaction() as conn:
                if not conn.execute('SELECT 1 FROM categories WHERE id=?',(category_id,)).fetchone(): fail('分类不存在',404)
                if conn.execute('SELECT 1 FROM products WHERE category_id=?', (category_id,)).fetchone(): fail('分类仍有商品，请先调整分类', 409)
                conn.execute('DELETE FROM categories WHERE id=?', (category_id,)); audit('category.delete', category_id)
            return success()
        data = body(); name = text(data.get('name', ''), 80)
        if not name: fail('分类名称必填')
        from . import slugs
        keep = request.method == 'PUT' and 'slug' not in data
        requested = '' if keep else slugs.clean_input(data.get('slug', ''))
        with transaction() as conn:
            if category_id:
                current_row = conn.execute('SELECT slug FROM categories WHERE id=?', (category_id,)).fetchone()
                if not current_row: fail('分类不存在', 404)
                conn.execute('UPDATE categories SET name=? WHERE id=?', (name, category_id))
                if not keep: slugs.assign(conn, 'category', category_id, requested, name)
            else:
                category_id = conn.execute('INSERT INTO categories(name,slug,created_at) VALUES(?,?,?)', (name, slugs.placeholder(), utc())).lastrowid
                slugs.assign(conn, 'category', category_id, requested, name)
                conn.execute('DELETE FROM slug_redirects WHERE entity=? AND target_id=?', ('category', category_id))
            audit('category.save', category_id)
        return success(category=dict(db().execute('SELECT * FROM categories WHERE id=?', (category_id,)).fetchone()))

    @app.route('/api/admin/products', methods=['GET', 'POST'])
    @app.route('/api/admin/products/<int:product_id>', methods=['PUT', 'DELETE'])
    def admin_products(product_id=None):
        require_admin()
        if request.method == 'GET':
            items = services.namespace['product_views'](db().execute('SELECT * FROM products ORDER BY id DESC'))
            try: sources = {r['product_id']: r['site_name'] for r in db().execute('SELECT u.product_id,s.name site_name FROM upstream_products u JOIN upstream_sites s ON s.id=u.site_id')}
            except sqlite3.OperationalError: sources = {}
            raw = {r['id']: r['description'] for r in db().execute('SELECT id,description FROM products')}
            for item in items:  # admin only: which products are bought from an upstream site
                item['upstream_site'] = sources.get(item['id'])
                item['description_source'] = raw.get(item['id'], '')  # stored (cleaned) form, for the edit box
            return success(items=items)
        prepared_description = None
        if request.method in ('POST', 'PUT'):
            incoming = request.get_json(silent=True)
            if isinstance(incoming, dict) and 'description' in incoming:
                # cleaned before the write transaction: remote pictures are downloaded to /uploads (SSRF-guarded)
                from . import richtext, images
                raw_description = text(incoming['description'], 200000)
                own = (urlsplit(app.config['PUBLIC_BASE_URL']).hostname or '').lower()
                def keep_image(src):
                    src = src.strip()
                    if images.NAME_RE.fullmatch(src[len('/uploads/'):]) and src.startswith('/uploads/'): return src  # already ours
                    if src.startswith('//'): src = 'https:' + src
                    parts = urlsplit(src)
                    if (parts.hostname or '').lower() == own and parts.path.startswith('/uploads/') and images.NAME_RE.fullmatch(parts.path[len('/uploads/'):]): return parts.path
                    if not src.lower().startswith(('http://', 'https://')): return ''  # relative non-upload path: nothing to fetch
                    url = images.resolve(app.config['PUBLIC_BASE_URL'], src)
                    if not url or (urlsplit(url).hostname or '').lower() == own: return ''
                    name = images.fetch_and_store(app, url)
                    return images.public_path(name) if name else ''
                prepared_description = richtext.sanitize(raw_description, image_hook=keep_image)
        with transaction() as conn:
            old = conn.execute('SELECT * FROM products WHERE id=?', (product_id,)).fetchone() if product_id else None
            if product_id and not old: fail('商品不存在', 404)
            if request.method == 'DELETE':
                conn.execute('UPDATE products SET active=0 WHERE id=?', (product_id,)); audit('product.deactivate', product_id)
                return success()
            data = body(); previous = dict(old) if old else {}
            def val(key, default): return data.get(key, previous.get(key, default))
            name = text(val('name', ''), 120)
            description = prepared_description if prepared_description is not None else (previous.get('description') or '')
            price = number(val('price_cents', 0)); kind = val('delivery_type', 'auto')
            stock = number(val('stock', 0), 0, 1000000)
            category_id = val('category_id', None) or None
            if category_id is not None:
                number(category_id, 1)
                if not conn.execute('SELECT 1 FROM categories WHERE id=?', (category_id,)).fetchone(): fail('分类不存在')
            accent = text(val('accent', '#dcebe6'), 16); badge = text(val('badge', ''), 40)
            active = val('active', True)
            if not isinstance(active, (bool, int)) or active not in (0, 1): fail('上架状态不合法')
            if not name or kind not in ('auto', 'manual') or not re.fullmatch(r'#[a-fA-F0-9]{6}', accent): fail('名称、交付类型或颜色不合法')
            if old and kind != old['delivery_type'] and (conn.execute('SELECT 1 FROM order_items WHERE product_id=?', (product_id,)).fetchone() or conn.execute('SELECT 1 FROM cards WHERE product_id=?', (product_id,)).fetchone()): fail('已有卡密或订单的商品不能改变交付类型', 409)
            from . import slugs
            keep_slug = bool(old) and 'slug' not in data
            requested_slug = '' if keep_slug else slugs.clean_input(data.get('slug', ''))
            values = (name, description, price, kind, category_id, stock if kind == 'manual' else 0, accent, badge, int(active))
            if product_id:
                conn.execute('UPDATE products SET name=?,description=?,price_cents=?,delivery_type=?,category_id=?,stock=?,accent=?,badge=?,active=? WHERE id=?', values + (product_id,))
                from . import richtext, images
                for gone in set(richtext.local_images(old['description'])) - set(richtext.local_images(description)): images.delete_if_unused(app, conn, gone)
                if not keep_slug: slugs.assign(conn, 'product', product_id, requested_slug, name)
            else:
                product_id = conn.execute('INSERT INTO products(name,description,price_cents,delivery_type,category_id,stock,accent,badge,active,slug,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)', values + (slugs.placeholder(), utc())).lastrowid
                slugs.assign(conn, 'product', product_id, requested_slug, name)
                conn.execute('DELETE FROM slug_redirects WHERE entity=? AND target_id=?', ('product', product_id))
            audit('product.save', product_id)
        return success(product=product_view(db().execute('SELECT * FROM products WHERE id=?', (product_id,)).fetchone()))

    @app.route('/api/admin/products/<int:product_id>/cards', methods=['GET', 'POST'])
    def admin_cards(product_id):
        require_admin()
        product = db().execute('SELECT * FROM products WHERE id=?', (product_id,)).fetchone()
        if not product or product['delivery_type'] != 'auto': fail('只有自动商品可导入卡密')
        if request.method == 'GET': return success(counts={r['status']: r['n'] for r in db().execute('SELECT status,count(*) n FROM cards WHERE product_id=? GROUP BY status', (product_id,))})
        codes = body().get('codes')
        if not isinstance(codes, list) or not 1 <= len(codes) <= 1000: fail('每次导入1至1000条卡密')
        cleaned = [text(code, 4096) for code in codes]
        if any(not code for code in cleaned) or len(set(cleaned)) != len(cleaned): fail('卡密为空或本批有重复')
        with transaction() as conn:
            for code in cleaned:
                conn.execute('INSERT INTO cards(product_id,code_enc,code_hash,created_at) VALUES(?,?,?,?)', (product_id, encrypt(code), digest(code), utc()))
            audit('cards.import', f'{product_id}:{len(cleaned)}')
        return success(imported=len(cleaned))

    @app.get('/api/admin/orders')
    def admin_orders():
        require_admin(); status = request.args.get('status', '')
        sql, args = 'SELECT * FROM orders', []
        if status: sql += ' WHERE status=?'; args.append(status)
        return success(items=services.namespace['order_views'](db().execute(sql + ' ORDER BY id DESC LIMIT 500', args), True, True))

    @app.post('/api/admin/orders/<no>/fulfill')
    def manual_fulfill(no):
        require_admin(); content = text(body().get('content', ''), 20000)
        if not content: fail('交付内容不能为空')
        with transaction() as conn:
            row = order_by_no(no)
            if row['status'] != 'paid': fail('只有已支付待发货订单可手工交付', 409)
            # Lines already delivered (e.g. by an upstream supplier) are skipped; the rest get this content.
            lines = conn.execute("SELECT * FROM order_items i WHERE i.order_id=? AND i.delivery_type='manual' AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.order_id=i.order_id AND d.product_id=i.product_id)", (row['id'],)).fetchall()
            if not lines: fail('没有待手工交付商品', 409)
            for line in lines:
                delivery_id = conn.execute('INSERT INTO deliveries(order_id,product_id,product_name,content_enc,delivery_type,created_at) VALUES(?,?,?,?,?,?)', (row['id'], line['product_id'], line['name'], encrypt(content), 'manual', utc())).lastrowid
                from .mailer import enqueue
                enqueue(conn, delivery_id)
                from .notifications import enqueue_delivery
                enqueue_delivery(conn, delivery_id)
            try: conn.execute("UPDATE upstream_jobs SET status='done',note='管理员人工交付',updated_at=? WHERE order_id=? AND status IN ('pending','failed','waiting')", (utc(), row['id']))
            except sqlite3.OperationalError: pass
            conn.execute("UPDATE orders SET status='fulfilled' WHERE id=?", (row['id'],)); audit('order.fulfill', no)
        return success(order=order_view(order_by_no(no), True, True))

    @app.get('/api/admin/orders.csv')
    def export_orders():
        require_admin(); output = io.StringIO(); writer = csv.writer(output)
        writer.writerow(['order_no', 'email', 'status', 'total_cents', 'currency', 'created_at'])
        for row in db().execute('SELECT order_no,email,status,total_cents,currency,created_at FROM orders ORDER BY id DESC LIMIT 10000'):
            writer.writerow([("'" + str(x)) if str(x).startswith(('=', '+', '-', '@', '\t', '\r')) else x for x in row])
        response = Response('\ufeff' + output.getvalue(), mimetype='text/csv')
        response.headers['Content-Disposition'] = 'attachment; filename=starharbor-orders.csv'
        audit('orders.export', 'csv')
        return response

    @app.get('/api/admin/users')
    def admin_users():
        require_admin(); return success(items=[user_view(row) for row in db().execute('SELECT * FROM users ORDER BY id DESC LIMIT 500')])

    @app.get('/api/admin/audit')
    def audit_records():
        require_admin(); return success(items=[dict(row) for row in db().execute('SELECT * FROM audit_log ORDER BY id DESC LIMIT 200')])

    @app.get('/api/admin/delivery-emails')
    def delivery_emails():
        require_admin()
        from .mailer import mail_status
        rows = db().execute('SELECT e.id,e.delivery_id,e.status,e.attempts,e.next_attempt,e.last_error,e.created_at,e.sent_at,o.order_no,o.email,d.product_name,d.delivery_type FROM delivery_emails e JOIN deliveries d ON d.id=e.delivery_id JOIN orders o ON o.id=d.order_id ORDER BY e.id DESC LIMIT 200').fetchall()
        counts = {r['status']: r['n'] for r in db().execute('SELECT status,count(*) n FROM delivery_emails GROUP BY status')}
        return success(items=[dict(r) for r in rows], counts=counts, mail=mail_status())

    @app.post('/api/admin/delivery-emails/<int:mail_id>/retry')
    def retry_delivery_email(mail_id):
        require_admin(); rate_limit('delivery-email-retry', 30)
        if 'business_config' in app.extensions:
            fail('旧版邮件队列仅保留历史记录，请在全部通知记录中处理新任务',409)
        from .mailer import mail_status
        config = mail_status()
        if not config['enabled'] or not config['configured']: fail('请先完成SMTP配置并启用邮件通知', 503)
        with transaction() as conn:
            row = conn.execute('SELECT status FROM delivery_emails WHERE id=?', (mail_id,)).fetchone()
            if not row: fail('邮件任务不存在', 404)
            if row['status'] != 'failed': fail('只有最终失败的邮件可以手动重试', 409)
            conn.execute("UPDATE delivery_emails SET status='pending',attempts=0,next_attempt=0,lease_until=0,last_error='' WHERE id=?", (mail_id,))
            audit('delivery-email.retry', mail_id)
        return success()

    @app.route('/api/admin/settings', methods=['GET', 'PUT'])
    def settings():
        require_admin()
        if request.method == 'PUT':
            data = body(); name, tagline = text(data.get('name', ''), 100), text(data.get('tagline', ''), 500)
            if not name: fail('商店名称不能为空')
            with transaction() as conn:
                for key, value in [('name', name), ('tagline', tagline)]: conn.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, value))
                audit('settings.save', 'shop')
        from .mailer import mail_status
        return success(shop=shop_info(), payments=payments.payment_status(), mail=mail_status())

    @app.route('/api/admin/api-keys', methods=['GET', 'POST'])
    @app.delete('/api/admin/api-keys/<int:key_id>')
    def api_keys(key_id=None):
        require_admin()
        if request.method == 'GET': return success(items=[dict(row) for row in db().execute('SELECT id,name,prefix,active,created_at FROM api_keys ORDER BY id DESC')])
        if request.method == 'DELETE':
            db().execute('UPDATE api_keys SET active=0 WHERE id=?', (key_id,)); audit('api-key.revoke', key_id)
            return success()
        name = text(body().get('name', ''), 100)
        if not name: fail('密钥名称必填')
        api_key, secret = 'sk_' + secrets.token_urlsafe(24), secrets.token_urlsafe(40)
        key_id = db().execute('INSERT INTO api_keys(name,key_hash,secret_enc,prefix,created_at) VALUES(?,?,?,?,?)', (name, digest(api_key), encrypt(secret), api_key[:11], utc())).lastrowid
        audit('api-key.create', key_id)
        return success(key_id=key_id, api_key=api_key, api_secret=secret)

    @app.cli.command('reset-admin-password')
    def reset_admin_password():
        """Interactively reset only this site's configured bootstrap administrator."""
        import click
        import getpass
        import sys
        import warnings
        try: admin_email = email(app.config.get('ADMIN_EMAIL', ''))
        except APIError as exc: raise click.ClickException(exc.message)
        if not sys.stdin.isatty():
            raise click.ClickException('请在交互式终端运行，禁止通过管道提供密码。')
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                new_password = getpass.getpass('新管理员密码: ')
                confirmation = getpass.getpass('再次输入新管理员密码: ')
        except (getpass.GetPassWarning, EOFError):
            raise click.ClickException('无法安全隐藏输入，未修改密码。')
        if new_password != confirmation:
            raise click.ClickException('两次密码不一致，未修改密码。')
        if new_password != new_password.strip():
            raise click.ClickException('密码首尾不能包含空白，未修改密码。')
        try: new_password = password(new_password)
        except APIError as exc: raise click.ClickException(exc.message)
        new_hash = generate_password_hash(new_password)
        with transaction() as conn:
            target = conn.execute('SELECT id FROM users WHERE email=? AND role=?', (admin_email, 'admin')).fetchone()
            if target is None:
                raise click.ClickException('本站管理员不存在，未修改密码。')
            changed = conn.execute('UPDATE users SET password_hash=? WHERE id=? AND email=? AND role=?', (new_hash, target['id'], admin_email, 'admin'))
            if changed.rowcount != 1:
                raise click.ClickException('更新数量异常，已回滚。')
        click.echo('已配置的管理员密码已重置。')
