"""History is measured, provenance-aware and separate from requests."""
import json
import unittest
from unittest.mock import patch
import test_discovery


class ProgressTests(unittest.TestCase):
    setUp = test_discovery.PipelineTests.setUp
    run_scan = test_discovery.PipelineTests.run_scan

    def test_seed_once_preserves_provenance_and_historical_rows(self):
        scan=self.auto.start_scan()
        with self.service.connect() as db:
            for aid,estimated in [(1,False),(2,True)]:
                result={'last_checked_at':1000,'last_checked_at_estimated':estimated,'state':'matched','library':{'id':aid},'tidal':{'id':aid}}
                db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,?,'skipped',?)",(scan['id'],aid,json.dumps(result)))
        self.auto.progress.maintain(self.auto)
        self.auto.progress._next_snapshot=0
        self.auto.progress.maintain(self.auto)
        with self.service.connect() as db:
            events=db.execute('SELECT provenance,origin FROM check_events ORDER BY album_id').fetchall()
            self.assertEqual([tuple(r) for r in events],[('actual','seed'),('estimated','seed')])
            self.assertEqual(db.execute('SELECT count(*) FROM progress_snapshots').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM catalog_requests').fetchone()[0],0)

    def test_repeated_live_checks_are_append_only(self):
        with self.service.connect() as db:
            for stamp in (1000,2000):
                self.auto.progress.record_check(db,'scan',1,{'last_checked_at':stamp,'check_status':'checked'},'batch')
            self.auto.progress.record_check(db,'scan',1,{'last_checked_at':2000,'check_status':'checked'},'batch')
            self.auto.progress.record_check(db,'scan',2,{'last_checked_at':3000,'check_status':'failed'},'batch')
            self.auto.progress.record_check(db,'scan',3,{'check_status':'rate_limited'},'batch')
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM check_events').fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM check_events WHERE outcome='failed'").fetchone()[0],1)

    def test_tick_records_completed_lookup_in_same_transaction(self):
        scan=self.run_scan()
        with self.service.connect() as db:
            events=db.execute("SELECT * FROM check_events WHERE scan_id=? AND origin='live'",(scan['id'],)).fetchall()
            self.assertEqual(len(events),1)
            self.assertEqual(events[0]['outcome'],'success')
            self.assertEqual(events[0]['provenance'],'actual')

    def test_snapshot_interval_survives_restart(self):
        from music_upgrader.progress import ProgressHistory
        self.auto.start_scan()
        with patch('music_upgrader.progress.now',return_value=1000000):
            self.auto.progress.maintain(self.auto)
            ProgressHistory(self.service).maintain(self.auto)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM progress_snapshots').fetchone()[0],1)
        with patch('music_upgrader.progress.now',return_value=1300000):
            ProgressHistory(self.service).maintain(self.auto)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM progress_snapshots').fetchone()[0],2)


    def test_failed_live_recheck_replaces_backfill_provenance(self):
        scan=self.auto.start_scan()
        original={'state':'matched','library':{'id':1},'tidal':{'id':11},'last_checked_at':1,'last_checked_at_estimated':True,'last_checked_at_source':'owner_approved_backfill','last_checked_at_backfilled_at':2,'refresh_requested':True}
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,1,'pending',?)",(scan['id'],json.dumps(original)))
        self.auto.match=lambda aid:(_ for _ in ()).throw(RuntimeError('synthetic lookup failure'))
        self.auto.tick()
        with self.service.connect() as db:
            value=json.loads(db.execute('SELECT result_json FROM discovery_items').fetchone()[0])
            event=db.execute("SELECT * FROM check_events WHERE origin='live'").fetchone()
        self.assertFalse(value['last_checked_at_estimated'])
        self.assertEqual(value['last_checked_at_source'],'live_lookup')
        self.assertNotIn('last_checked_at_backfilled_at',value)
        self.assertEqual((event['outcome'],event['provenance']),('failed','actual'))
