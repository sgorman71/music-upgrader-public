from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from music_upgrader.database import migrate


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:'); self.addCleanup(self.db.close)
        self.db.execute('PRAGMA foreign_keys=ON')
        migration = Path(__file__).resolve().parents[1] / 'migrations/001-initial.sql'
        self.db.executescript(migration.read_text())
        self.db.execute("INSERT INTO runs VALUES('old',1,'complete',100)")
        self.db.execute("INSERT INTO run_albums(run_id,album_id,position,state,candidate_json,report_json) VALUES('old',1,0,'review_required','{}','{}')")
        self.db.execute("INSERT INTO acquisition_attempts VALUES('attempt','old',1,'captured','MAX',100)")
        self.db.execute("INSERT INTO artifacts VALUES('artifact','attempt','artifact','hash','sealed',100)")
        self.db.execute("INSERT INTO artifact_files VALUES('artifact','track.wav',10,'audiohash')")
        self.db.execute("INSERT INTO workflow_events(entity_id,event_type,details_json,created_at) VALUES('old','old_event','{}',100)")
        self.db.commit()

    def test_preserves_version_one_data_and_is_idempotent(self):
        before = {table:self.db.execute('SELECT * FROM '+table).fetchall() for table in ('artifacts','artifact_files','workflow_events','acquisition_attempts')}
        migrate(self.db); migrate(self.db)
        self.assertEqual(self.db.execute('PRAGMA user_version').fetchone()[0], 13)
        self.assertEqual(self.db.execute("SELECT mode FROM runs WHERE id='old'").fetchone()[0], 'simulation')
        self.assertIsNone(self.db.execute("SELECT confirmation_id FROM run_albums WHERE run_id='old'").fetchone()[0])
        for table, rows in before.items(): self.assertEqual(self.db.execute('SELECT * FROM '+table).fetchall(), rows)
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(self.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_failed_migration_rolls_back_ddl_and_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp)/'002-broken.sql'
            bad.write_text("ALTER TABLE runs ADD COLUMN transient TEXT;\nPRAGMA user_version=2;\nINSERT INTO nonexistent VALUES(1);\n")
            with patch('music_upgrader.database.Path.glob', return_value=[bad]):
                with self.assertRaises(sqlite3.OperationalError): migrate(self.db)
        self.assertEqual(self.db.execute('PRAGMA user_version').fetchone()[0], 1)
        self.assertNotIn('transient', [r[1] for r in self.db.execute('PRAGMA table_info(runs)')])
        self.assertEqual(self.db.execute('SELECT count(*) FROM artifacts').fetchone()[0], 1)

    def test_future_version_refused_without_mutation(self):
        self.db.execute('PRAGMA user_version=99'); self.db.commit()
        with self.assertRaises(RuntimeError): migrate(self.db)
        self.assertEqual(self.db.execute('PRAGMA user_version').fetchone()[0], 99)
        self.assertEqual(self.db.execute('SELECT count(*) FROM artifacts').fetchone()[0], 1)
