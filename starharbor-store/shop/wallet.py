"""余额钱包、人工充值申请及充值卡功能。所有金额均为整数分。"""
import hashlib, secrets, re
from datetime import datetime, timezone
from flask import request
from .common import APIError, digest, utc, text, number

MAX_BALANCE = 100000000000
MAX_AMOUNT = 10000000

def register(app, services):
    ns = services.namespace
    db, transaction, body, success = ns['db'], ns['transaction'], ns['body'], ns['success']
    fail, current, require_user, require_admin, rate_limit = ns['fail'], ns['current'], ns['require_user'], ns['require_admin'], ns['rate_limit']
    fulfill_auto = ns.get('fulfill_auto')
    # 增量表在应用启动时创建，不触碰历史表。
    with app.app_context():
        db().executescript((services.root / 'shop/wallet_schema.sql').read_text())

    def amount(value): return number(value, 1, MAX_AMOUNT)
    def idem(value):
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 120: fail('幂等键必须是文本')
        return value.strip()
    def iso_date(value):
        if value is None or value == '': return None
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})', value): fail('UTC日期格式不合法')
        try: dt = datetime.fromisoformat(value.replace('Z','+00:00'))
        except ValueError: fail('UTC日期格式不合法')
        if dt.tzinfo is None or dt.utcoffset() is None or dt.utcoffset().total_seconds() != 0: fail('UTC日期格式不合法')
        return dt.astimezone(timezone.utc).replace(microsecond=dt.microsecond).isoformat()
    def ensure_account(conn, uid):
        now=utc(); conn.execute('INSERT OR IGNORE INTO wallet_accounts(user_id,created_at,updated_at) VALUES(?,?,?)',(uid,now,now))
        return conn.execute('SELECT * FROM wallet_accounts WHERE user_id=?',(uid,)).fetchone()
    def account_view(uid):
        row=db().execute('SELECT * FROM wallet_accounts WHERE user_id=?',(uid,)).fetchone()
        return row or {'balance_cents':0,'currency':'CNY'}
    def user_payload(uid):
        a=account_view(uid)
        return {'balance_cents':a['balance_cents'],'currency':a['currency'],
          'ledger':[dict(x) for x in db().execute('SELECT id,kind,amount_cents,balance_after_cents,reference,created_at FROM wallet_ledger WHERE user_id=? ORDER BY id DESC LIMIT 100',(uid,))],
          'recharges':[dict(x) for x in db().execute('SELECT id,recharge_no,amount_cents,status,note,created_at FROM wallet_recharges WHERE user_id=? ORDER BY id DESC LIMIT 100',(uid,))]}
    def card_code(): return 'KAKA-' + secrets.token_urlsafe(24).upper()

    def credit(conn, uid, amount_cents, kind, reference):
        """Idempotent ledger credit (reference is UNIQUE). Returns the new balance or None if already applied."""
        if conn.execute('SELECT 1 FROM wallet_ledger WHERE reference=?',(reference,)).fetchone(): return None
        acct=ensure_account(conn,uid); newbal=acct['balance_cents']+amount_cents
        if newbal>MAX_BALANCE or newbal<0: fail('余额超出允许范围',409)
        now=utc()
        conn.execute('UPDATE wallet_accounts SET balance_cents=?,updated_at=? WHERE user_id=?',(newbal,now,uid))
        conn.execute('INSERT INTO wallet_ledger(user_id,kind,amount_cents,balance_after_cents,reference,created_at) VALUES(?,?,?,?,?,?)',(uid,kind,amount_cents,newbal,reference,now))
        return newbal
    def debit(conn, uid, amount_cents, reference):
        if amount_cents<=0 or conn.execute('SELECT 1 FROM wallet_ledger WHERE reference=?',(reference,)).fetchone(): return None
        acct=ensure_account(conn,uid)
        if acct['balance_cents']<amount_cents: fail('余额不足',402)
        newbal=acct['balance_cents']-amount_cents; now=utc()
        conn.execute('UPDATE wallet_accounts SET balance_cents=?,updated_at=? WHERE user_id=?',(newbal,now,uid))
        conn.execute('INSERT INTO wallet_ledger(user_id,kind,amount_cents,balance_after_cents,reference,created_at) VALUES(?,?,?,?,?,?)',(uid,'payment',-amount_cents,newbal,reference,now))
        return newbal
    def create_topup(uid, email_address, amount_cents, api_key_id=None):
        """A top-up is an item-less order paid through any enabled channel; on payment it credits the wallet."""
        token=secrets.token_urlsafe(32); no='SH'+datetime.now(timezone.utc).strftime('%Y%m%d')+secrets.token_hex(6).upper()
        with transaction() as conn:
            oid=conn.execute("INSERT INTO orders(order_no,user_id,api_key_id,email,lookup_hash,order_token_hash,status,total_cents,notes,created_at,expires_at) VALUES(?,?,?,?,?,?,'pending',?,?,?,?)",(no,uid,api_key_id,email_address,None,digest(token),amount_cents,'钱包充值',utc(),utc(app.config['ORDER_TTL']))).lastrowid
            conn.execute('INSERT INTO wallet_topups(order_id,user_id,amount_cents,created_at) VALUES(?,?,?,?)',(oid,uid,amount_cents,utc()))
        return no, token
    def settle_topup(conn, row):
        top=conn.execute('SELECT * FROM wallet_topups WHERE order_id=?',(row['id'],)).fetchone()
        if not top: return False
        credit(conn, top['user_id'], top['amount_cents'], 'recharge', 'topup:'+str(row['id']))
        conn.execute("UPDATE orders SET status='fulfilled',paid_at=? WHERE id=?",(utc(),row['id']))
        return True
    ns.update(wallet_credit=credit, wallet_debit=debit, wallet_create_topup=create_topup, wallet_settle_topup=settle_topup, wallet_ensure_account=ensure_account)

    @app.post('/api/wallet/topups')
    def topup_create():
        rate_limit('wallet-topup', 20); user=require_user(); data=body()
        a=amount(data.get('amount_cents'))
        no,token=create_topup(user['id'], user['email'], a)
        return success(order=ns['order_view'](ns['order_by_no'](no)), order_token=token)

    @app.get('/api/wallet')
    def wallet_get():
        user=require_user()
        with transaction() as conn: ensure_account(conn,user['id'])
        return success(**user_payload(user['id']))

    @app.post('/api/wallet/recharges')
    def recharge_request():
        rate_limit('wallet-recharge', 12); user=require_user(); data=body()
        a=amount(data.get('amount_cents')); note=text(data.get('note',''),1000); key=idem(data.get('idempotency_key'))
        fingerprint=digest(f'{a}|{note}')
        with transaction() as conn:
            old=conn.execute('SELECT * FROM wallet_recharges WHERE user_id=? AND idempotency_key=?',(user['id'],key)).fetchone()
            if old:
                if old['request_hash'] != fingerprint: fail('相同幂等键不能用于不同充值申请',409)
                return success(recharge={k:old[k] for k in ('id','recharge_no','amount_cents','status','note','created_at')},idempotent=True)
            no='WR'+datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')+secrets.token_hex(4).upper()
            rid=conn.execute('INSERT INTO wallet_recharges(user_id,recharge_no,amount_cents,note,idempotency_key,request_hash,created_at) VALUES(?,?,?,?,?,?,?)',(user['id'],no,a,note,key,fingerprint,utc())).lastrowid
            row=conn.execute('SELECT id,recharge_no,amount_cents,status,note,created_at FROM wallet_recharges WHERE id=?',(rid,)).fetchone()
        return success(recharge=dict(row))

    @app.post('/api/wallet/redeem')
    def redeem():
        rate_limit('wallet-redeem',12); user=require_user(); data=body(); code=data.get('code')
        if not isinstance(code,str) or not 8 <= len(code.strip()) <= 200: fail('卡密格式不合法')
        code=code.strip(); now=utc()
        with transaction() as conn:
            acct=ensure_account(conn,user['id']); card=conn.execute('SELECT * FROM wallet_cards WHERE code_hash=?',(digest(code),)).fetchone()
            if not card or card['status']!='available' or (card['expires_at'] and datetime.fromisoformat(card['expires_at'])<=datetime.now(timezone.utc)): fail('卡密无效、已兑换、已吊销或已过期',409)
            newbal=acct['balance_cents']+card['amount_cents']
            if newbal>MAX_BALANCE: fail('余额超过上限',409)
            changed=conn.execute("UPDATE wallet_cards SET status='redeemed',redeemed_by=?,redeemed_at=? WHERE id=? AND status='available'",(user['id'],now,card['id'])).rowcount
            if changed != 1: fail('卡密已被兑换',409)
            conn.execute('UPDATE wallet_accounts SET balance_cents=?,updated_at=? WHERE user_id=?',(newbal,now,user['id']))
            conn.execute('INSERT INTO wallet_ledger(user_id,kind,amount_cents,balance_after_cents,reference,created_at) VALUES(?,?,?,?,?,?)',(user['id'],'redeem',card['amount_cents'],newbal,'card:'+str(card['id']),now))
        return success(**user_payload(user['id']))

    @app.post('/api/orders/<no>/wallet-pay')
    def wallet_pay(no):
        rate_limit('wallet-pay',30); user=require_user(); row=ns['order_by_no'](no)
        if row['user_id'] != user['id'] or row['api_key_id'] is not None: fail('仅本人网页订单可以使用余额',403)
        with transaction() as conn:
            row=conn.execute('SELECT * FROM orders WHERE id=?',(row['id'],)).fetchone()
            if row['total_cents'] <= 0: fail('零元订单无需使用余额支付',409)
            if conn.execute('SELECT 1 FROM wallet_topups WHERE order_id=?',(row['id'],)).fetchone(): fail('充值订单不能用余额支付',409)
            if conn.execute("SELECT 1 FROM payments WHERE order_id=? AND provider!='wallet' AND status NOT IN ('failed','cancelled','expired')",(row['id'],)).fetchone(): fail('订单存在外部支付记录，不能改用余额',409)
            if row['status'] in ('paid','fulfilled'): return success(order=ns['order_view'](row,True),idempotent=True)
            if row['status'] != 'pending' or row['expires_at']<=utc(): fail('订单已过期或不可支付',409)
            acct=ensure_account(conn,user['id'])
            if acct['balance_cents'] < row['total_cents']: fail('余额不足',409)
            newbal=acct['balance_cents']-row['total_cents']; ref='order:'+str(row['id'])
            if not conn.execute('SELECT 1 FROM wallet_ledger WHERE reference=?',(ref,)).fetchone():
                conn.execute('UPDATE wallet_accounts SET balance_cents=?,updated_at=? WHERE user_id=?',(newbal,utc(),user['id']))
                conn.execute('INSERT INTO wallet_ledger(user_id,kind,amount_cents,balance_after_cents,reference,created_at) VALUES(?,?,?,?,?,?)',(user['id'],'payment',-row['total_cents'],newbal,ref,utc()))
                conn.execute("INSERT INTO payments(order_id,provider,payment_no,amount_cents,currency,status,created_at) VALUES(?,?,?,?,?,'succeeded',?)",(row['id'],'wallet','WP'+secrets.token_hex(8).upper(),row['total_cents'],row['currency'],utc()))
                fulfill_auto(conn,row)
            row=conn.execute('SELECT * FROM orders WHERE id=?',(row['id'],)).fetchone()
        return success(order=ns['order_view'](row,True))

    @app.get('/api/admin/wallet')
    def admin_wallet():
        require_admin()
        return success(users=[dict(x) for x in db().execute('SELECT u.id,u.email,COALESCE(a.balance_cents,0) balance_cents FROM users u LEFT JOIN wallet_accounts a ON a.user_id=u.id ORDER BY u.id')],
          ledger=[dict(x) for x in db().execute('SELECT l.id,l.user_id,u.email,l.kind,l.amount_cents,l.balance_after_cents,l.reference,l.created_at FROM wallet_ledger l JOIN users u ON u.id=l.user_id ORDER BY l.id DESC')],
          recharges=[dict(x) for x in db().execute('SELECT r.id,r.user_id,u.email,r.recharge_no,r.amount_cents,r.status,r.note,r.admin_note,r.created_at,r.processed_at FROM wallet_recharges r JOIN users u ON u.id=r.user_id ORDER BY r.id DESC')],
          cards=[dict(x) for x in db().execute('SELECT id,batch_no,label,amount_cents,status,expires_at,redeemed_by,redeemed_at,created_at FROM wallet_cards ORDER BY id DESC')])

    def process_recharge(rid, approve):
        admin=require_admin(); data=body(); confirmed=data.get('confirmed')
        rate_limit('wallet-recharge-review',60)
        if approve and confirmed is not True: fail('批准充值必须确认已核款',400)
        note=text(data.get('note',''),1000)
        with transaction() as conn:
            r=conn.execute('SELECT * FROM wallet_recharges WHERE id=?',(rid,)).fetchone()
            if not r: fail('充值申请不存在',404)
            if r['status']!='pending':
                if r['status'] != ('approved' if approve else 'rejected'): fail('申请已处理，不能改变审核结果',409)
                return success(recharge=dict(r),idempotent=True)
            now=utc()
            if approve:
                acct=ensure_account(conn,r['user_id']); newbal=acct['balance_cents']+r['amount_cents']
                if newbal>MAX_BALANCE: fail('余额超过上限',409)
                conn.execute('UPDATE wallet_accounts SET balance_cents=?,updated_at=? WHERE user_id=?',(newbal,now,r['user_id']))
                conn.execute('INSERT INTO wallet_ledger(user_id,kind,amount_cents,balance_after_cents,reference,created_at) VALUES(?,?,?,?,?,?)',(r['user_id'],'recharge',r['amount_cents'],newbal,'recharge:'+str(rid),now))
                status='approved'
            else: status='rejected'
            conn.execute('UPDATE wallet_recharges SET status=?,admin_note=?,processed_at=? WHERE id=? AND status=\'pending\'',(status,note,now,rid))
            conn.execute('INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)',(admin['id'],'wallet.recharge.'+status,str(rid),now))
            r=conn.execute('SELECT * FROM wallet_recharges WHERE id=?',(rid,)).fetchone()
        return success(recharge=dict(r))
    def approve_recharge(rid): return process_recharge(rid,True)
    def reject_recharge(rid): return process_recharge(rid,False)
    app.add_url_rule('/api/admin/wallet/recharges/<int:rid>/approve','approve_wallet_recharge',approve_recharge,methods=['POST'])
    app.add_url_rule('/api/admin/wallet/recharges/<int:rid>/reject','reject_wallet_recharge',reject_recharge,methods=['POST'])

    @app.post('/api/admin/wallet/cards')
    def create_cards():
        admin=require_admin(); rate_limit('wallet-card-create',10); data=body(); a=amount(data.get('amount_cents')); count=number(data.get('count'),1,500); label=text(data.get('label',''),200); expires=iso_date(data.get('expires_at'))
        batch='WB'+datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')+secrets.token_hex(4).upper(); codes=[]
        with transaction() as conn:
            for _ in range(count):
                code=card_code(); codes.append(code)
                conn.execute('INSERT INTO wallet_cards(batch_no,label,amount_cents,code_hash,expires_at,created_at) VALUES(?,?,?,?,?,?)',(batch,label,a,digest(code),expires,utc()))
            conn.execute('INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)',(admin['id'],'wallet.cards.create',batch,utc()))
        return success(batch_no=batch,codes=codes)

    @app.post('/api/admin/wallet/cards/<int:cid>/revoke')
    def revoke_card(cid):
        admin=require_admin()
        rate_limit('wallet-card-revoke',60)
        with transaction() as conn:
            changed=conn.execute("UPDATE wallet_cards SET status='revoked' WHERE id=? AND status='available'",(cid,)).rowcount
            if not changed: fail('卡密不存在或不可吊销',409)
            conn.execute('INSERT INTO audit_log(admin_id,action,target,created_at) VALUES(?,?,?,?)',(admin['id'],'wallet.card.revoke',str(cid),utc()))
        return success()
