"""Starharbor modular application factory."""
import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit
from flask import Flask, session
from .common import APIError, digest, email, number, password, text, truth, utc
from .runtime import Runtime
from . import payments

def create_app(test_config=None):
    root = Path(__file__).resolve().parent.parent
    app = Flask(__name__, template_folder=str(root/'templates'), static_folder=str(root/'static'))
    app.config.update(SECRET_KEY=os.environ.get('APP_SECRET_KEY',''), DATABASE=os.environ.get('DATABASE_PATH',str(root/'data/store.db')), PUBLIC_BASE_URL=os.environ.get('PUBLIC_BASE_URL','http://127.0.0.1:8080').rstrip('/'), ADMIN_EMAIL=os.environ.get('ADMIN_EMAIL',''), ADMIN_PASSWORD=os.environ.get('ADMIN_PASSWORD',''), DEMO_SEED=truth(os.environ.get('DEMO_SEED','false')), SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=truth(os.environ.get('SESSION_COOKIE_SECURE','false')), MAX_CONTENT_LENGTH=1024*1024, PERMANENT_SESSION_LIFETIME=timedelta(hours=12), ORDER_TTL=900, TESTING=False)
    app.config.update(TRUSTED_PROXY_HOPS=os.environ.get('TRUSTED_PROXY_HOPS','0'))
    app.config.update(test_config or {})
    try: hops = int(str(app.config['TRUSTED_PROXY_HOPS']).strip() or '0')
    except ValueError: raise RuntimeError('TRUSTED_PROXY_HOPS 必须是 0 到 3 之间的整数') from None
    if not 0 <= hops <= 3: raise RuntimeError('TRUSTED_PROXY_HOPS 必须是 0 到 3 之间的整数')
    if hops:
        # Behind Caddy/Nginx every request otherwise shares the proxy's IP, so per-IP
        # rate limits (login, order creation, lookup) would throttle all buyers together.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=0, x_port=0, x_prefix=0)
    if len(app.config['SECRET_KEY']) < 32: raise RuntimeError('APP_SECRET_KEY 必须至少32位随机字符串')
    try: admin_email, admin_password = email(app.config['ADMIN_EMAIL']), password(app.config['ADMIN_PASSWORD'])
    except APIError as exc: raise RuntimeError('首次管理员配置不合法：'+exc.message) from None
    base=urlsplit(app.config['PUBLIC_BASE_URL'])
    if base.scheme not in ('http','https') or not base.netloc or base.username or base.query or base.fragment or base.path not in ('','/'): raise RuntimeError('PUBLIC_BASE_URL 必须是不含路径的可信 http(s) 站点地址')
    Path(app.config['DATABASE']).parent.mkdir(parents=True,exist_ok=True)
    if base.scheme == 'https': app.config['SESSION_COOKIE_SECURE'] = True
    services=Runtime(app,root,admin_email,admin_password)
    services.init_database(); services.register_core()
    from . import security
    security.register(app,services)  # before other modules: wraps require_admin and gates banned IPs first
    from . import auth, catalog, orders, wallet, payment_routes, admin, payment_config, business_config
    from . import supply, upstream, system, images
    auth.register(app,services); catalog.register(app,services); orders.register(app,services); wallet.register(app,services); payment_routes.register(app,services); admin.register(app,services); payment_config.register(app,services); business_config.register(app,services)
    images.register(app,services); supply.register(app,services); upstream.register(app,services); system.register(app,services)
    app.db=services.db; app.payment_config_db=services.namespace['db']; app.require_admin=services.namespace['require_admin']; app.product_view=services.namespace['product_view']; app.apply_payment_event=getattr(services,'apply_payment_event',None)
    app.extensions['delivery_mail'] = {'decrypt': services.namespace['decrypt'], 'shop_info': services.namespace['shop_info']}
    app.extensions['seo_secrets'] = {'encrypt': services.namespace['encrypt'], 'decrypt': services.namespace['decrypt']}
    from . import seo, notifications
    notifications.register(app,services)
    with app.app_context(): seo.register(app,services.db,services.namespace['require_admin'],services.namespace['product_view'])
    @app.context_processor
    def homepage_seo(): return {'home_seo':seo.home_meta(app,services.db)}
    # The existing Docker command loads this factory inside each Gunicorn worker.
    # CLI password resets and the unchanged legacy mailer must not start senders.
    import sys
    if not app.config['TESTING'] and 'gunicorn' in Path(sys.argv[0]).name:
        notifications.start_dispatcher(app)
        upstream.start_worker(app)
        system.start_scheduler(app)
    return app

__all__=['APIError','create_app','utc','digest','truth','text','number','email','password']
