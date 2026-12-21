CREATE TABLE discovery_batches(id TEXT PRIMARY KEY,state TEXT NOT NULL,created_at INTEGER NOT NULL,finished_at INTEGER,requests INTEGER NOT NULL DEFAULT 0,rate_limited INTEGER NOT NULL DEFAULT 0,recovery_applied INTEGER NOT NULL DEFAULT 0);
CREATE TABLE discovery_batch_items(batch_id TEXT NOT NULL REFERENCES discovery_batches(id),scan_id TEXT NOT NULL REFERENCES discovery_scans(id),album_id INTEGER NOT NULL,position INTEGER NOT NULL,state TEXT NOT NULL,PRIMARY KEY(batch_id,scan_id,album_id));
CREATE TABLE catalog_control(id INTEGER PRIMARY KEY CHECK(id=1),blocked_until INTEGER NOT NULL DEFAULT 0,backoff_level INTEGER NOT NULL DEFAULT 0,next_request_at INTEGER NOT NULL DEFAULT 0,last_retry_after INTEGER,last_429_at INTEGER);
INSERT INTO catalog_control(id) VALUES(1);
CREATE TABLE catalog_requests(id INTEGER PRIMARY KEY,started_at INTEGER NOT NULL,category TEXT NOT NULL,album_id INTEGER,batch_id TEXT,origin TEXT NOT NULL,outcome TEXT NOT NULL,status INTEGER,duration_ms INTEGER,retry_after INTEGER);
CREATE INDEX catalog_requests_started_at ON catalog_requests(started_at);
CREATE TABLE catalog_steps(batch_id TEXT,album_id INTEGER,step_key TEXT,value_json TEXT,PRIMARY KEY(batch_id,album_id,step_key));
PRAGMA user_version=7;
