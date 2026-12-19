PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS wallet_accounts(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,balance_cents INTEGER NOT NULL DEFAULT 0 CHECK(balance_cents>=0 AND balance_cents<=100000000000),currency TEXT NOT NULL DEFAULT 'CNY',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wallet_ledger(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),kind TEXT NOT NULL CHECK(kind IN ('recharge','redeem','payment','adjustment')),amount_cents INTEGER NOT NULL,balance_after_cents INTEGER NOT NULL CHECK(balance_after_cents>=0),reference TEXT NOT NULL UNIQUE,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wallet_recharges(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),recharge_no TEXT NOT NULL UNIQUE,amount_cents INTEGER NOT NULL CHECK(amount_cents BETWEEN 1 AND 10000000),status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),note TEXT NOT NULL DEFAULT '',idempotency_key TEXT NOT NULL,request_hash TEXT NOT NULL,admin_note TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,processed_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_recharge_user_idem ON wallet_recharges(user_id,idempotency_key);
CREATE TABLE IF NOT EXISTS wallet_cards(id INTEGER PRIMARY KEY,batch_no TEXT NOT NULL,label TEXT NOT NULL DEFAULT '',amount_cents INTEGER NOT NULL CHECK(amount_cents BETWEEN 1 AND 10000000),code_hash TEXT NOT NULL UNIQUE,status TEXT NOT NULL DEFAULT 'available' CHECK(status IN ('available','redeemed','revoked')),expires_at TEXT,redeemed_by INTEGER REFERENCES users(id),redeemed_at TEXT,created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user ON wallet_ledger(user_id,id DESC);
CREATE INDEX IF NOT EXISTS idx_wallet_recharges_user ON wallet_recharges(user_id,id DESC);
CREATE INDEX IF NOT EXISTS idx_wallet_cards_status ON wallet_cards(status);
CREATE TRIGGER IF NOT EXISTS wallet_ledger_no_update BEFORE UPDATE ON wallet_ledger BEGIN SELECT RAISE(ABORT,'wallet ledger is immutable'); END;
CREATE TRIGGER IF NOT EXISTS wallet_ledger_no_delete BEFORE DELETE ON wallet_ledger BEGIN SELECT RAISE(ABORT,'wallet ledger is immutable'); END;

CREATE TABLE IF NOT EXISTS wallet_topups(order_id INTEGER PRIMARY KEY REFERENCES orders(id),user_id INTEGER NOT NULL REFERENCES users(id),amount_cents INTEGER NOT NULL CHECK(amount_cents BETWEEN 1 AND 10000000),created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_wallet_topups_user ON wallet_topups(user_id);
