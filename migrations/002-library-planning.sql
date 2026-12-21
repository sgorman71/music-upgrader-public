ALTER TABLE runs ADD COLUMN mode TEXT NOT NULL DEFAULT 'simulation' CHECK(mode IN('simulation','metadata_only'));
CREATE TABLE selection_drafts(
 id TEXT PRIMARY KEY,revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
 test_run INTEGER NOT NULL DEFAULT 0 CHECK(test_run IN(0,1)),
 selection_json TEXT NOT NULL CHECK(json_valid(selection_json)),
 created_run_id TEXT REFERENCES runs(id),created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL
);
CREATE TABLE review_snapshots(
 id TEXT PRIMARY KEY,run_id TEXT NOT NULL,album_id INTEGER NOT NULL,
 source TEXT NOT NULL CHECK(source IN('lidarr','tidal')),
 source_entity_id INTEGER NOT NULL CHECK(source_entity_id>0),country TEXT NOT NULL,
 schema_version INTEGER NOT NULL CHECK(schema_version=1),
 canonical_json TEXT NOT NULL CHECK(json_valid(canonical_json)),content_hash TEXT NOT NULL,
 observed_at INTEGER NOT NULL,paired_library_snapshot_id TEXT REFERENCES review_snapshots(id),
 UNIQUE(id,run_id,album_id),FOREIGN KEY(run_id,album_id) REFERENCES run_albums(run_id,album_id)
);
CREATE INDEX snapshots_target ON review_snapshots(run_id,album_id,source,observed_at);
CREATE TABLE edition_confirmations(
 id TEXT PRIMARY KEY,run_id TEXT NOT NULL,album_id INTEGER NOT NULL,
 revision INTEGER NOT NULL CHECK(revision>0),library_snapshot_id TEXT NOT NULL,tidal_snapshot_id TEXT NOT NULL,
 edition_intent TEXT NOT NULL CHECK(edition_intent IN('same_edition','different_release','uncertain')),
 decision TEXT NOT NULL CHECK(decision IN('confirmed','review_required')),reason TEXT NOT NULL,
 idempotency_key TEXT UNIQUE,request_json TEXT NOT NULL CHECK(json_valid(request_json)),created_at INTEGER NOT NULL,
 UNIQUE(run_id,album_id,revision),
 FOREIGN KEY(run_id,album_id) REFERENCES run_albums(run_id,album_id),
 FOREIGN KEY(library_snapshot_id,run_id,album_id) REFERENCES review_snapshots(id,run_id,album_id),
 FOREIGN KEY(tidal_snapshot_id,run_id,album_id) REFERENCES review_snapshots(id,run_id,album_id)
);
ALTER TABLE run_albums ADD COLUMN confirmation_id TEXT REFERENCES edition_confirmations(id);
PRAGMA user_version=2;
