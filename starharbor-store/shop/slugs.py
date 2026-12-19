"""Editable URL slugs for products and categories, with 301 history for renamed links.

Rules: 1-80 chars of lowercase a-z, 0-9 and single hyphens (no leading/trailing hyphen),
and never purely digits, because a bare number in /products/<x> means a legacy id link.
"""
import re
import secrets
import sqlite3
import unicodedata

from .common import APIError, utc

SLUG_RE = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
MAX_LEN = 80
ENTITIES = {'product': ('products', 'product'), 'category': ('categories', 'category')}
SLUG_RULE = '链接地址只允许小写字母、数字和连字符（不能以连字符开头或结尾，不能是纯数字，最长80位）'


def valid(value):
    return isinstance(value, str) and 0 < len(value) <= MAX_LEN and bool(SLUG_RE.fullmatch(value)) and not value.isdigit()


def clean_input(value):
    """Return '' for "auto-generate", or a validated slug; raise APIError(400) otherwise."""
    if value is None: return ''
    if not isinstance(value, str): raise APIError(SLUG_RULE)
    value = value.strip()
    if not value: return ''
    if not valid(value): raise APIError(SLUG_RULE)
    return value


def _base_from_name(name):
    ascii_text = unicodedata.normalize('NFKD', str(name or '')).encode('ascii', 'ignore').decode().lower()
    base = re.sub(r'[^a-z0-9]+', '-', ascii_text).strip('-')[:60].strip('-')
    return base if base and not base.isdigit() else ''


def _taken(conn, table, slug, own_id):
    row = conn.execute(f'SELECT id,name FROM {table} WHERE slug=? AND id IS NOT ?', (slug, own_id)).fetchone()
    return row


def generate(conn, entity, name, own_id):
    table, prefix = ENTITIES[entity]
    base = _base_from_name(name) or f'{prefix}-{own_id}'
    candidate, n = base, 2
    while _taken(conn, table, candidate, own_id):
        candidate = f'{base}-{n}'[:MAX_LEN]; n += 1
    return candidate


def ensure_schema(conn):
    """Idempotent, data-preserving migration: add products.slug, backfill, index, redirect table."""
    columns = {row[1] for row in conn.execute('PRAGMA table_info(products)')}
    if 'slug' not in columns:
        conn.execute('ALTER TABLE products ADD COLUMN slug TEXT')
    conn.execute('CREATE TABLE IF NOT EXISTS slug_redirects(entity TEXT NOT NULL CHECK(entity IN (\'product\',\'category\')),old_slug TEXT NOT NULL,target_id INTEGER NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(entity,old_slug))')
    missing = conn.execute("SELECT id,name FROM products WHERE slug IS NULL OR slug=''").fetchall()
    for row in missing:
        conn.execute('UPDATE products SET slug=? WHERE id=?', (generate(conn, 'product', row[1], row[0]), row[0]))
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS uq_products_slug ON products(slug)')


def assign(conn, entity, own_id, requested, name):
    """Set the slug for one row. requested='' auto-generates. Records the old slug for 301s."""
    table, _ = ENTITIES[entity]
    row = conn.execute(f'SELECT slug FROM {table} WHERE id=?', (own_id,)).fetchone()
    old = row[0] if row else None
    slug = requested or generate(conn, entity, name, own_id)
    other = _taken(conn, table, slug, own_id)
    if other:
        label = '商品' if entity == 'product' else '分类'
        raise APIError(f'链接地址「{slug}」已被{label}「{other[1]}」使用，请换一个', 409)
    if slug == old: return slug
    conn.execute(f'UPDATE {table} SET slug=? WHERE id=?', (slug, own_id))
    # The live slug always wins over history; keep the previous one as a permanent redirect.
    conn.execute('DELETE FROM slug_redirects WHERE entity=? AND old_slug=?', (entity, slug))
    if old:
        conn.execute('INSERT OR REPLACE INTO slug_redirects(entity,old_slug,target_id,created_at) VALUES(?,?,?,?)', (entity, old, own_id, utc()))
    return slug


def placeholder():
    return 'tmp-' + secrets.token_hex(8)


def public_slug(row):
    """Slug for a row, tolerating legacy schemas without the column (falls back to the id)."""
    try:
        value = row['slug']
    except (IndexError, KeyError):
        value = None
    return value or str(row['id'])


def resolve(conn, entity, segment, where='1'):
    """Return (row, canonical_slug_or_None). canonical is set when the caller must 301."""
    table, _ = ENTITIES[entity]
    has_slug = 'slug' in {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
    if has_slug:
        row = conn.execute(f'SELECT * FROM {table} WHERE slug=? AND {where}', (segment,)).fetchone()
        if row: return row, None
    if segment.isdigit():
        row = conn.execute(f'SELECT * FROM {table} WHERE id=? AND {where}', (int(segment),)).fetchone()
        if row:
            target = public_slug(row)
            return row, (target if target != segment else None)
    if has_slug:
        try:
            hit = conn.execute('SELECT target_id FROM slug_redirects WHERE entity=? AND old_slug=?', (entity, segment)).fetchone()
        except sqlite3.OperationalError:
            hit = None
        if hit:
            row = conn.execute(f'SELECT * FROM {table} WHERE id=? AND {where}', (hit[0],)).fetchone()
            if row: return row, public_slug(row)
    return None, None
