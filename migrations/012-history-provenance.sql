ALTER TABLE check_events ADD COLUMN source TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE progress_snapshots ADD COLUMN definition_version INTEGER NOT NULL DEFAULT 0;
CREATE TABLE progress_metric_transitions(id INTEGER PRIMARY KEY CHECK(id=1), changed_at INTEGER, precision TEXT NOT NULL, evidence TEXT NOT NULL, source_started_at INTEGER NOT NULL);
INSERT INTO progress_metric_transitions VALUES(1,NULL,'unknown','The original backlog definition transition was not recorded.',CAST(strftime('%s','now') AS INTEGER)*1000);
PRAGMA user_version=12;
