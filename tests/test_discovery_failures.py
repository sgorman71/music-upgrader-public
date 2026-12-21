import tempfile
import unittest
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.discovery_failures import DiscoveryFailures
from music_upgrader.adapters import MetadataBackgroundYield,MetadataRateLimited
class FailureTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.service=Service(Path(folder.name)/'state.sqlite');self.failures=DiscoveryFailures(self.service)
        with self.service.connect() as db:db.execute("INSERT INTO discovery_scans(id,state,created_at) VALUES('scan','running',1)")
    def test_retries_hold_and_success_preserve_history(self):
        with self.service.connect() as db:
            for _ in range(3):self.failures.fail(db,'scan',1,ValueError('private diagnostic'),'search','tidal')
            row=db.execute('SELECT * FROM discovery_failures').fetchone()
            self.assertEqual(row['held'],1);self.assertEqual(row['consecutive_failures'],3)
            self.assertNotIn('private',str(dict(row)))
            self.failures.retry(db,'scan',1)
            row=db.execute('SELECT * FROM discovery_failures').fetchone()
            self.assertEqual(row['held'],0);self.assertIsNotNone(row['error_category'])
            self.assertTrue(self.failures.project({'reason':'quality changed'},row)['error_active'])
            self.failures.success(db,'scan',1)
            self.assertIsNone(db.execute('SELECT error_category FROM discovery_failures').fetchone()[0])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM discovery_failure_events').fetchone()[0],3)
    def test_deferrals_do_not_fail(self):
        with self.service.connect() as db:
            for error in (MetadataBackgroundYield(),MetadataRateLimited(60)):self.failures.fail(db,'scan',1,error,'lookup')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM discovery_failures').fetchone()[0],0)
    def test_migration_recovers_failure_from_immutable_event(self):
        import sqlite3
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        migrations=Path(__file__).resolve().parents[1]/'migrations'
        for path in sorted(migrations.glob('*.sql')):
            if int(path.name[:3])<11:db.executescript(path.read_text())
        db.execute("INSERT INTO discovery_scans(id,state,created_at) VALUES('legacy','complete',1)")
        db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES('legacy',1,'skipped',?)",('{"reason":"No catalog evidence of a quality increase.","last_checked_at":100}',))
        db.execute("INSERT INTO check_events(event_key,scan_id,album_id,checked_at,recorded_at,outcome,provenance,origin) VALUES('old','legacy',1,100,100,'failed','actual','live')")
        db.executescript((migrations/'011-discovery-failures.sql').read_text())
        row=db.execute('SELECT error_category,error_at,last_success_at FROM discovery_failures').fetchone()
        self.assertEqual(row,('cause_unavailable',100,None))
    def test_typed_adapter_diagnostics_remain_sanitized(self):
        from music_upgrader.adapters import AdapterError
        with self.service.connect() as db:
            self.failures.fail(db,'scan',1,AdapterError('private response',category='transport'),'search','tidal')
            row=db.execute('SELECT error_category,error_source,error_stage FROM discovery_failures').fetchone()
            self.assertEqual(tuple(row),('transport','tidal','search'))
