CREATE TABLE plan_lookup_evidence(
 id INTEGER PRIMARY KEY,album_id INTEGER NOT NULL,country TEXT NOT NULL,tidal_id INTEGER NOT NULL,
 observed_at INTEGER NOT NULL,recorded_at INTEGER NOT NULL,origin TEXT NOT NULL,
 library_snapshot_id TEXT NOT NULL REFERENCES review_snapshots(id),
 tidal_snapshot_id TEXT NOT NULL REFERENCES review_snapshots(id),
 UNIQUE(album_id,country,tidal_id,observed_at)
);
INSERT OR IGNORE INTO plan_lookup_evidence(album_id,country,tidal_id,observed_at,recorded_at,origin,library_snapshot_id,tidal_snapshot_id)
 SELECT t.album_id,t.country,t.source_entity_id,t.observed_at,CAST(strftime('%s','now') AS INTEGER)*1000,'saved_plan',l.id,t.id
 FROM review_snapshots t JOIN review_snapshots l ON l.id=t.paired_library_snapshot_id
 WHERE t.source='tidal' AND l.source='lidarr' AND t.run_id=l.run_id AND t.album_id=l.album_id
 AND json_extract(t.canonical_json,'$.complete')=1 AND json_extract(l.canonical_json,'$.complete')=1
 AND json_extract(t.canonical_json,'$.id')=t.source_entity_id AND json_extract(l.canonical_json,'$.id')=t.album_id
 AND json_extract(t.canonical_json,'$.country')=t.country AND t.observed_at>0
 ORDER BY t.rowid;
PRAGMA user_version=15;
