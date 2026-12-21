CREATE TABLE tidal_add_requests(
 id TEXT PRIMARY KEY,run_id TEXT NOT NULL,album_id INTEGER NOT NULL,
 fields_json TEXT NOT NULL CHECK(json_valid(fields_json)),
 source_json TEXT NOT NULL CHECK(json_valid(source_json)),
 requested_at INTEGER NOT NULL,resolved_at INTEGER,
 FOREIGN KEY(run_id,album_id) REFERENCES run_albums(run_id,album_id)
);
CREATE UNIQUE INDEX tidal_add_pending ON tidal_add_requests(run_id,album_id) WHERE resolved_at IS NULL;
PRAGMA user_version=14;
