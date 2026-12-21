CREATE TABLE lidarr_albums (album_id INTEGER PRIMARY KEY, artist_id INTEGER NOT NULL, summary_json TEXT NOT NULL, files_json TEXT, content_hash TEXT, available INTEGER NOT NULL DEFAULT 1, attempted_at INTEGER, succeeded_at INTEGER, error TEXT);
CREATE TABLE lidarr_sync_state (id INTEGER PRIMARY KEY CHECK(id=1), inventory_at INTEGER, inventory_attempt_at INTEGER, error TEXT);
INSERT INTO lidarr_sync_state(id) VALUES(1);
PRAGMA user_version = 9;
