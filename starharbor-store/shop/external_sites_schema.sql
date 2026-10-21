PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS external_sites(
 id INTEGER PRIMARY KEY,
 name TEXT NOT NULL,
 protocol TEXT NOT NULL DEFAULT 'dujiao_next',
 base_url TEXT NOT NULL,
 api_key_enc TEXT NOT NULL DEFAULT '',
 api_secret_enc TEXT NOT NULL DEFAULT '',
 enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
 status TEXT NOT NULL DEFAULT 'disabled',
 last_test_at TEXT,
 last_sync_at TEXT,
 last_error TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_external_sites_base_url ON external_sites(base_url);
CREATE TABLE IF NOT EXISTS external_site_cache(
 site_id INTEGER PRIMARY KEY REFERENCES external_sites(id) ON DELETE CASCADE,
 categories_json TEXT NOT NULL DEFAULT '[]',
 products_json TEXT NOT NULL DEFAULT '[]',
 updated_at TEXT NOT NULL,
 CHECK(length(categories_json)<=2097152 AND length(products_json)<=8388608)
);
CREATE TABLE IF NOT EXISTS external_site_mappings(
 id INTEGER PRIMARY KEY,
 site_id INTEGER NOT NULL REFERENCES external_sites(id) ON DELETE CASCADE,
 product_id INTEGER NOT NULL REFERENCES products(id),
 upstream_product_id TEXT NOT NULL,
 upstream_sku_id TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 UNIQUE(site_id,product_id),
 UNIQUE(site_id,upstream_product_id,upstream_sku_id)
);
CREATE INDEX IF NOT EXISTS idx_external_site_mappings_product ON external_site_mappings(product_id);
