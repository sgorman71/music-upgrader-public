ALTER TABLE edition_confirmations ADD COLUMN source TEXT NOT NULL DEFAULT 'manual';
CREATE TABLE discovery_scans(id TEXT PRIMARY KEY,state TEXT NOT NULL,created_at INTEGER NOT NULL,expanded INTEGER NOT NULL DEFAULT 0,include_previous INTEGER NOT NULL DEFAULT 0);
CREATE TABLE discovery_artists(scan_id TEXT NOT NULL REFERENCES discovery_scans(id),artist_id INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'pending',PRIMARY KEY(scan_id,artist_id));
CREATE TABLE discovery_items(scan_id TEXT NOT NULL REFERENCES discovery_scans(id),album_id INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'pending',result_json TEXT NOT NULL DEFAULT '{}',PRIMARY KEY(scan_id,album_id));
CREATE TABLE edition_matches(run_id TEXT NOT NULL REFERENCES runs(id),album_id INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'pending',result_json TEXT NOT NULL DEFAULT '{}',PRIMARY KEY(run_id,album_id));
PRAGMA user_version=5;
