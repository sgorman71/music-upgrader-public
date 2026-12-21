ALTER TABLE runs ADD COLUMN title TEXT NOT NULL DEFAULT '';
ALTER TABLE runs ADD COLUMN lifecycle TEXT NOT NULL DEFAULT 'active' CHECK(lifecycle IN('active','abandoned','archived'));
ALTER TABLE runs ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE selection_drafts ADD COLUMN abandoned_at INTEGER;
ALTER TABLE run_albums ADD COLUMN excluded INTEGER NOT NULL DEFAULT 0 CHECK(excluded IN(0,1));
CREATE TABLE import_decisions(job_id TEXT PRIMARY KEY REFERENCES download_jobs(id),decision TEXT NOT NULL CHECK(decision IN('accepted','rejected')),reason TEXT NOT NULL DEFAULT '',decided_at INTEGER NOT NULL,state TEXT NOT NULL CHECK(state IN('pending','importing','imported','rejected','failed','unknown')),command_id INTEGER,cleanup_state TEXT NOT NULL DEFAULT 'retained' CHECK(cleanup_state IN('retained','pending','complete','needs_attention')),details_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(details_json)));
PRAGMA user_version=4;
