CREATE TABLE preferences (name TEXT PRIMARY KEY, value_json TEXT NOT NULL);
ALTER TABLE discovery_batches ADD COLUMN settings_json TEXT;
UPDATE discovery_batches SET settings_json='{"albums_per_batch":10,"wait_min_minutes":45,"wait_max_minutes":90,"request_spacing_seconds":5,"requests_per_batch":60,"recheck_days":30}' WHERE state='running';
CREATE TABLE browser_sessions (token_hash TEXT PRIMARY KEY, data_json TEXT NOT NULL, expires_at REAL NOT NULL);
PRAGMA user_version = 10;
