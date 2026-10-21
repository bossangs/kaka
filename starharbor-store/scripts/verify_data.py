#!/usr/bin/env python3
"""Verify a STOPPED store data directory via a writable temporary copy.

Usage: python scripts/verify_data.py /data > report.json
Never run against an actively written database. Reports are private metadata.
"""
import base64
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path


def encoded(value):
    if isinstance(value, bytes):
        return {"blob_base64": base64.b64encode(value).decode("ascii")}
    return value


def verify(source):
    source = Path(source)
    if not (source / "store.db").is_file():
        raise RuntimeError("store.db missing; refusing to create a new database")
    with tempfile.TemporaryDirectory(prefix="starharbor-verify-") as tmp:
        target = Path(tmp)
        for name in ("store.db", "store.db-wal", "store.db-shm"):
            if (source / name).exists():
                shutil.copyfile(source / name, target / name)
        conn = sqlite3.connect(target / "store.db")
        try:
            integrity = [row[0] for row in conn.execute("PRAGMA integrity_check")]
            foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
            if integrity != ["ok"] or foreign_keys:
                raise RuntimeError("SQLite integrity or foreign key check failed")
            schema = conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
            report = {"format": 1, "integrity_check": "ok", "foreign_key_check": "ok", "schema_sha256": hashlib.sha256(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(), "tables": {}}
            tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                # Sort row digests, preserving multiplicity, without emitting personal data.
                hashes = []
                for row in conn.execute("SELECT * FROM " + quoted):
                    payload = json.dumps([encoded(v) for v in row], ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
                    hashes.append(hashlib.sha256(payload).digest())
                report["tables"][table] = {"count": len(hashes), "rows_sha256": hashlib.sha256(b"".join(sorted(hashes))).hexdigest()}
            summary = {}
            checks = {"products": ("product_stock", "SELECT COALESCE(SUM(stock),0) FROM products"), "orders": ("paid_total_cents", "SELECT COALESCE(SUM(total_cents),0) FROM orders WHERE status IN ('paid','fulfilled')"), "cards": ("available_cards", "SELECT COUNT(*) FROM cards WHERE status='available'"), "wallet_accounts": ("wallet_balance_cents", "SELECT COALESCE(SUM(balance_cents),0) FROM wallet_accounts"), "wallet_ledger": ("wallet_ledger_net_cents", "SELECT COALESCE(SUM(amount_cents),0) FROM wallet_ledger")}
            for table, (key, sql) in checks.items():
                if table in tables:
                    summary[key] = conn.execute(sql).fetchone()[0]
            report["summary"] = summary
            return report
        finally:
            conn.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python scripts/verify_data.py STOPPED_DATA_DIRECTORY")
    try:
        print(json.dumps(verify(sys.argv[1]), ensure_ascii=False, indent=2, sort_keys=True))
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        raise SystemExit("Verification failed: " + type(exc).__name__) from None
