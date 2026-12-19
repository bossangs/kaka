"""Application runtime and stable service boundaries for the modular shop."""
import base64, csv, hashlib, hmac, io, json, os, re, secrets, sqlite3, time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.fernet import Fernet
from flask import Response, g, jsonify, render_template, request, session
from werkzeug.security import generate_password_hash, check_password_hash
from .common import APIError, digest, email, password, text, truth, utc, number
from . import payments

class Runtime:
    def __init__(self, app, root, admin_email, admin_password):
        self.app, self.root = app, root
        self.admin_email, self.admin_password = admin_email, admin_password
        cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(app.config['SECRET_KEY'].encode()).digest()))
        self.encrypt = lambda value: cipher.encrypt(value.encode()).decode()
        self.decrypt = lambda value: cipher.decrypt(value.encode()).decode()
        self.namespace = {}
        self._build_services()

    def _build_services(self):
        app = self.app
        def db():
            if 'db' not in g:
                g.db = sqlite3.connect(app.config['DATABASE'], timeout=20, isolation_level=None)
                g.db.row_factory = sqlite3.Row
                g.db.execute('PRAGMA foreign_keys=ON'); g.db.execute('PRAGMA busy_timeout=20000')
            return g.db
        @app.teardown_appcontext
        def close_db(_error):
            connection = g.pop('db', None)
            if connection is not None: connection.close()
        @contextmanager
        def transaction():
            conn = db(); conn.execute('BEGIN IMMEDIATE')
            try: yield conn; conn.execute('COMMIT')
            except Exception: conn.execute('ROLLBACK'); raise
        def fail(message, status=400): raise APIError(message, status)
        dummy_hash = generate_password_hash(secrets.token_urlsafe(24))
        def check_secret(stored, supplied):
            """Constant-shape password check: always runs one hash so misses are not faster than hits."""
            if not isinstance(supplied, str) or len(supplied) > 256: supplied = ''
            ok = check_password_hash(stored or dummy_hash, supplied)
            return bool(stored) and ok
        def body():
            value = request.get_json(silent=True)
            if not isinstance(value, dict): fail('需要JSON对象')
            return value
        def success(**values): return jsonify(ok=True, **values)
        def session_signature(user):
            return hmac.new(app.config['SECRET_KEY'].encode(), ('auth-session:'+user['password_hash']).encode(), hashlib.sha256).hexdigest()
        def sign_in(user):
            csrf = session.get('csrf') or secrets.token_urlsafe(32)
            session.clear()
            session['csrf'], session['uid'] = csrf, user['id']
            session['auth_version'] = session_signature(user)
            session.permanent = True
        def current():
            user = db().execute('SELECT * FROM users WHERE id=?', (session.get('uid', -1),)).fetchone()
            version = session.get('auth_version')
            if user is None or not isinstance(version, str) or not hmac.compare_digest(version, session_signature(user)):
                session.pop('uid', None)
                session.pop('auth_version', None)
                return None
            return user
        def require_user():
            user = current()
            if user is None: fail('需要登录', 401)
            return user
        def require_admin():
            user = require_user()
            if user['role'] != 'admin': fail('需要管理员权限', 403)
            return user
        def user_view(row): return {key: row[key] for key in ('id','email','role','created_at')}
        def shop_info():
            settings = dict(db().execute('SELECT key,value FROM settings').fetchall())
            return {'name': settings.get('name','星屿 STARHARBOR'), 'tagline': settings.get('tagline','让好用的数字服务，即刻抵达。'), 'currency':'CNY'}
        def _chunks(values, size=400):
            values = list(values)
            for start in range(0, len(values), size): yield values[start:start+size]
        def card_stock(ids):
            """Available auto-delivery card counts for many products in one query per chunk."""
            counts = {}
            for part in _chunks(sorted(set(ids))):
                marks = ','.join('?' * len(part))
                counts.update({r[0]: r[1] for r in db().execute(f"SELECT product_id,count(*) FROM cards WHERE status='available' AND product_id IN ({marks}) GROUP BY product_id", part)})
            return counts
        def upstream_ids(ids):
            """Products sourced from an upstream site (bought automatically after payment)."""
            found = set()
            try:
                for part in _chunks(sorted(set(ids))):
                    marks = ','.join('?' * len(part))
                    found.update(r[0] for r in db().execute(f'SELECT product_id FROM upstream_products WHERE product_id IN ({marks})', part))
            except sqlite3.OperationalError:
                pass  # table not created yet (very first start)
            return found
        def product_views(rows):
            from . import images, richtext
            rows = list(rows)
            counts = card_stock(row['id'] for row in rows if row['delivery_type'] == 'auto')
            sourced = upstream_ids(row['id'] for row in rows if row['delivery_type'] == 'manual')
            out = []
            for row in rows:
                value = dict(row)
                if row['delivery_type'] == 'auto': value['stock'] = counts.get(row['id'], 0)
                value['active'] = bool(value['active'])
                # Buyer-facing: upstream-sourced items are delivered automatically. delivery_type itself stays
                # unchanged because order/stock logic depends on it.
                value['auto_delivery'] = row['delivery_type'] == 'auto' or row['id'] in sourced
                name = value.get('image') or ''
                value['image'] = images.public_path(name)
                value['image_url'] = images.absolute_url(app, name)
                # description: stored form is cleaned HTML (or legacy plain text). Public fields:
                # description = plain text (line breaks kept), description_html = cleaned HTML, summary = one-liner.
                stored = value.get('description') or ''
                value['description_html'] = richtext.to_html(stored)
                value['description'] = richtext.to_text(stored)
                value['summary'] = richtext.summary(stored)
                out.append(value)
            return out
        def product_view(row): return product_views([row])[0]
        def order_views(rows, reveal=False, internal=False):
            """Serialize orders with batched item/delivery/API-key lookups (no per-order N+1 queries)."""
            rows = list(rows)
            if not rows: return []
            ids = [row['id'] for row in rows]
            items, deliveries, keys = {}, {}, {}
            for part in _chunks(ids):
                marks = ','.join('?' * len(part))
                for item in db().execute(f'SELECT order_id,product_id,name,quantity,unit_cents,delivery_type FROM order_items WHERE order_id IN ({marks}) ORDER BY id', part):
                    value = dict(item); items.setdefault(value.pop('order_id'), []).append(value)
            revealed = [row['id'] for row in rows if reveal and row['status'] in ('paid','fulfilled')]
            for part in _chunks(revealed):
                marks = ','.join('?' * len(part))
                for item in db().execute(f'SELECT order_id,product_id,product_name,content_enc,delivery_type,created_at FROM deliveries WHERE order_id IN ({marks}) ORDER BY id', part):
                    value = dict(item); value['content'] = self.decrypt(value.pop('content_enc'))
                    deliveries.setdefault(value.pop('order_id'), []).append(value)
            if not internal:
                # Buyers never see how an item was sourced: upstream deliveries read as automatic.
                sourced = upstream_ids(i['product_id'] for lines in items.values() for i in lines if i['delivery_type'] == 'manual')
                for lines in items.values():
                    for i in lines:
                        if i['product_id'] in sourced: i['delivery_type'] = 'auto'
                for lines in deliveries.values():
                    for d in lines:
                        if d['delivery_type'] == 'upstream': d['delivery_type'] = 'auto'
            key_ids = sorted({row['api_key_id'] for row in rows if row['api_key_id']})
            for part in _chunks(key_ids):
                marks = ','.join('?' * len(part))
                keys.update({r['id']: r['name'] for r in db().execute(f'SELECT id,name FROM api_keys WHERE id IN ({marks})', part)})
            out = []
            for row in rows:
                value = {key: row[key] for key in ('order_no','email','status','total_cents','currency','notes','created_at','expires_at','paid_at')}
                value['items'] = items.get(row['id'], [])
                value['deliveries'] = deliveries.get(row['id'], [])
                name = keys.get(row['api_key_id']) if row['api_key_id'] else None
                value['source'] = {'type': 'api', 'name': name} if name is not None else {'type': 'web', 'name': '商城前台'}
                out.append(value)
            return out
        def order_view(row, reveal=False, internal=False): return order_views([row], reveal, internal)[0]
        def order_by_no(no):
            row = db().execute('SELECT * FROM orders WHERE order_no=?', (no,)).fetchone()
            if not row: fail('订单不存在', 404)
            return row
        def authorize_order(row):
            key = getattr(g,'api_key',None)
            if key is not None:
                if row['api_key_id'] == key['id']: return
                fail('无权访问该订单',403)
            user, token = current(), request.headers.get('X-Order-Token','')
            if user and (row['user_id']==user['id'] or user['role']=='admin'): return
            if token and hmac.compare_digest(row['order_token_hash'],digest(token)): return
            fail('无权访问该订单',403)
        def rate_limit(name, maximum=12, seconds=300):
            stamp=int(time.time()); bucket=digest(name+':'+str(request.remote_addr))
            with transaction() as conn:
                row=conn.execute('SELECT * FROM rate_limits WHERE bucket=?',(bucket,)).fetchone()
                if row and row['reset_epoch']>stamp:
                    if row['count']>=maximum: fail('操作过于频繁，请稍后再试',429)
                    conn.execute('UPDATE rate_limits SET count=count+1 WHERE bucket=?',(bucket,))
                else: conn.execute('INSERT OR REPLACE INTO rate_limits VALUES(?,?,?)',(bucket,1,stamp+seconds))
                conn.execute('DELETE FROM rate_limits WHERE reset_epoch<?',(stamp-600,))
        def release_inventory(conn,row,state):
            conn.execute("UPDATE cards SET status='available',order_id=NULL WHERE order_id=? AND status='reserved'",(row['id'],))
            for item in conn.execute("SELECT product_id,quantity FROM order_items WHERE order_id=? AND delivery_type='manual'",(row['id'],)).fetchall(): conn.execute('UPDATE products SET stock=stock+? WHERE id=?',(item['quantity'],item['product_id']))
            conn.execute('UPDATE orders SET status=? WHERE id=?',(state,row['id']))
        def expire_orders():
            if not db().execute("SELECT 1 FROM orders WHERE status='pending' AND expires_at<=? LIMIT 1",(utc(),)).fetchone(): return
            with transaction() as conn:
                for row in conn.execute("SELECT * FROM orders WHERE status='pending' AND expires_at<=?",(utc(),)).fetchall(): release_inventory(conn,row,'expired')
        def authenticate_api():
            key_text=request.headers.get('X-Api-Key',''); timestamp=request.headers.get('X-Timestamp',''); nonce=request.headers.get('X-Nonce',''); signature=request.headers.get('X-Signature','')
            if not timestamp.isdigit() or abs(int(time.time())-int(timestamp))>300 or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}',nonce): security_note('api_signature'); fail('API签名时间窗或nonce不合法',401)
            key=db().execute('SELECT * FROM api_keys WHERE key_hash=? AND active=1',(digest(key_text),)).fetchone()
            if key is None: security_note('api_signature'); fail('API凭据无效',401)
            canonical='\n'.join((request.method,request.path,timestamp,nonce,hashlib.sha256(request.get_data(cache=True)).hexdigest()))
            expected=hmac.new(self.decrypt(key['secret_enc']).encode(),canonical.encode(),hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected,signature): security_note('api_signature'); fail('API签名无效',401)
            with transaction() as conn:
                try: conn.execute('INSERT INTO api_nonces VALUES(?,?,?)',(key['id'],nonce,int(time.time())))
                except sqlite3.IntegrityError: security_note('api_nonce'); fail('API请求重复，nonce已使用',409)
                conn.execute('DELETE FROM api_nonces WHERE created_epoch<?',(int(time.time())-900,))
            g.api_key=key
        @app.errorhandler(APIError)
        def api_error(error): return jsonify(ok=False,error=error.message),error.status
        @app.errorhandler(413)
        def oversized(_error): return jsonify(ok=False,error='请求体超过限制'),413
        @app.errorhandler(sqlite3.IntegrityError)
        def integrity(_error): return jsonify(ok=False,error='数据重复或关联记录不合法'),409
        def security_note(kind):
            hook = self.namespace.get('security_note')
            if hook: hook(kind)
        @app.before_request
        def guard():
            if request.path.startswith('/api/v1/upstream/'): pass  # Dujiao-Next compatible routes verify their own 3-header HMAC
            elif request.path.startswith('/api/v1/'): authenticate_api()
            elif request.method in ('POST','PUT','PATCH','DELETE') and request.path.startswith('/api/') and not request.path.startswith('/api/payments/notify/'):
                sent,stored=request.headers.get('X-CSRF-Token',''),session.get('csrf','')
                if not sent or not stored or not hmac.compare_digest(sent,stored): security_note('csrf'); fail('CSRF令牌无效，请刷新页面',403)
            if request.path.startswith('/api/') or request.path=='/': expire_orders()
        gzip_cache = {}
        def static_cache(response):
            # Versioned assets (?v=<content hash>) are immutable; bare URLs must revalidate.
            if response.status_code not in (200, 304): return response
            if request.args.get('v'): response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
            else: response.headers['Cache-Control'] = 'no-cache'
            if response.status_code != 200 or response.mimetype not in ('text/css','text/javascript','application/javascript','image/svg+xml'): return response
            response.vary.add('Accept-Encoding')
            if 'gzip' not in request.headers.get('Accept-Encoding','').lower() or 'Content-Encoding' in response.headers or 'Range' in request.headers: return response
            response.direct_passthrough = False
            raw = response.get_data()
            if len(raw) < 1024 or len(raw) > 2*1024*1024: return response
            key = hashlib.sha256(raw).hexdigest()
            packed = gzip_cache.get(key)
            if packed is None:
                import gzip as _gzip
                packed = _gzip.compress(raw, compresslevel=6, mtime=0)
                if len(gzip_cache) > 64: gzip_cache.clear()
                gzip_cache[key] = packed
            response.set_data(packed)
            response.headers['Content-Encoding'] = 'gzip'
            if response.headers.get('ETag'): response.headers['ETag'] = response.headers['ETag'].rstrip('"') + '-gz"'
            return response
        @app.after_request
        def security_headers(response):
            response.headers.update({'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY','Referrer-Policy':'strict-origin-when-cross-origin','Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"})
            if request.path.startswith('/api/'): response.headers['Cache-Control']='no-store'
            elif request.path.startswith('/static/'): response = static_cache(response)
            return response
        asset_versions = {}
        def asset_url(name):
            """Return /static/<name>?v=<content hash> so browsers can cache assets for a year safely."""
            path = self.root/'static'/name
            try: stamp = path.stat().st_mtime_ns
            except OSError: return '/static/' + name
            cached = asset_versions.get(name)
            if not cached or cached[0] != stamp:
                cached = (stamp, hashlib.sha256(path.read_bytes()).hexdigest()[:16]); asset_versions[name] = cached
            return f'/static/{name}?v={cached[1]}'
        app.jinja_env.globals['asset_url'] = asset_url
        self.namespace.update(globals())
        self.namespace.update(locals())
        self.namespace.update(encrypt=self.encrypt, decrypt=self.decrypt, datetime=datetime)

    def init_database(self):
        with self.app.app_context():
            self.db().execute('PRAGMA journal_mode=WAL'); self.db().executescript((self.root/'shop/schema.sql').read_text())
            from . import slugs
            with self.namespace['transaction']() as conn: slugs.ensure_schema(conn)
            from . import images
            with self.namespace['transaction']() as conn: images.ensure_schema(conn)
            with self.namespace['transaction']() as conn:
                configured = conn.execute('SELECT role FROM users WHERE email=?', (self.admin_email,)).fetchone()
                if configured is not None:
                    if configured['role'] != 'admin':
                        raise RuntimeError('配置的管理员邮箱属于普通用户，拒绝自动提权。')
                elif conn.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
                    raise RuntimeError('ADMIN_EMAIL与现有管理员不匹配，未更改账号或密码。')
                else:
                    conn.execute('INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,?,?)', (self.admin_email,generate_password_hash(self.admin_password),'admin',utc()))
            if self.app.config['DEMO_SEED'] and not self.db().execute('SELECT 1 FROM products').fetchone(): self.seed_demo()
    def db(self): return self.namespace['db']()
    def seed_demo(self):
        with self.namespace['transaction']() as conn:
            c1=conn.execute('INSERT INTO categories(name,slug,created_at) VALUES(?,?,?)',('数字工具','digital-tools',utc())).lastrowid; c2=conn.execute('INSERT INTO categories(name,slug,created_at) VALUES(?,?,?)',('人工服务','services',utc())).lastrowid
            samples=[('星屿体验通行证','零元体验：完成结账后即时获取 TEST 卡密，完整体验自动交付流程。',0,'auto',c1,0,'#c4e8d8','免费体验','starharbor-pass'),('创作工具授权','演示商品：展示数字授权的购买与自动交付，不含真实软件授权。',2900,'auto',c1,0,'#d9e1ef','自动交付','creator-license'),('云端配置协助','演示商品：付款后由管理员记录配置结果，体验人工服务订单。',6900,'manual',c2,25,'#ecdcc7','人工服务','cloud-setup'),('站点启航咨询','零元体验：人工服务示例，结账后由后台填写交付内容。',0,'manual',c2,20,'#d6ddef','人工体验','site-launch-consult')]
            for sample in samples:
                pid=conn.execute('INSERT INTO products(name,description,price_cents,delivery_type,category_id,stock,accent,badge,slug,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',sample+(utc(),)).lastrowid
                if sample[3]=='auto':
                    for index in range(12):
                        code=f'TEST-STARHARBOR-{pid}-{index+1:03d}'; conn.execute('INSERT INTO cards(product_id,code_enc,code_hash,created_at) VALUES(?,?,?,?)',(pid,self.encrypt(code),digest(code),utc()))
    def register_core(self):
        db=self.namespace['db']; success=self.namespace['success']
        @self.app.get('/health')
        def health(): db().execute('SELECT 1'); return success(service='starharbor')
        @self.app.get('/')
        def home(): return render_template('index.html')
        @self.app.get('/admin')
        @self.app.get('/admin/')
        def admin_page(): return render_template('admin.html')
