"""Feature route registration."""
from flask import request, session, g, render_template, jsonify, Response
from werkzeug.security import check_password_hash, generate_password_hash
import csv, io, json, hashlib, hmac, os, re, secrets, sqlite3, time
from datetime import datetime, timezone
from .common import APIError, digest, email, number, password, text, truth, utc
from . import payments

def register(app, services):
    db = services.namespace["db"]
    transaction = services.namespace["transaction"]
    fail = services.namespace["fail"]
    body = services.namespace["body"]
    success = services.namespace["success"]
    current = services.namespace["current"]
    sign_in = services.namespace["sign_in"]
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
    @app.post('/api/auth/register')
    def register_user():
        rate_limit('register', 8)
        data = body()
        raw_password = data.get('password', '')
        if isinstance(raw_password, str) and raw_password != raw_password.strip():
            fail('密码首尾不能包含空白')
        address, pwd = email(data.get('email', '')), password(raw_password)
        with transaction() as conn:
            if conn.execute('SELECT 1 FROM users WHERE email=?', (address,)).fetchone():
                fail('邮箱已注册', 409)
            uid = conn.execute('INSERT INTO users(email,password_hash,created_at) VALUES(?,?,?)', (address, generate_password_hash(pwd), utc())).lastrowid
        sign_in(db().execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone())
        return success(user=user_view(current()))

    @app.post('/api/auth/login')
    def login():
        rate_limit('login', 10)
        data = body()
        row = db().execute('SELECT * FROM users WHERE email=?', (str(data.get('email', '')).strip().lower(),)).fetchone()
        pwd = data.get('password', '')
        if not isinstance(pwd, str) or len(pwd) > 256 or row is None or not check_password_hash(row['password_hash'], pwd):
            fail('邮箱或密码错误', 401)
        sign_in(row)
        return success(user=user_view(row))

    @app.post('/api/auth/logout')
    def logout():
        session.clear()
        session['csrf'] = secrets.token_urlsafe(32)
        return success()
