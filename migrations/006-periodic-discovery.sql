CREATE TABLE discovery_schedule(id INTEGER PRIMARY KEY CHECK(id=1),next_check_at INTEGER NOT NULL);
PRAGMA user_version=6;
