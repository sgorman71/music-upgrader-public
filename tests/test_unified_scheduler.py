import json
import unittest
from unittest.mock import patch
import test_discovery
from music_upgrader.discovery_scheduler import DiscoveryScheduler


class UnifiedSchedulerTests(unittest.TestCase):
    setUp = test_discovery.PipelineTests.setUp
    def seed(self):
        scan=self.auto.start_scan()
        instant=100*86400000
        with self.service.connect() as db:
            db.execute('INSERT OR REPLACE INTO discovery_schedule VALUES(1,0)')
            for aid in range(1,21):
                details={} if aid<=10 else {'last_checked_at':instant-(aid+30)*86400000}
                db.execute('INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,?,?,?)',(scan['id'],aid,'pending' if aid<=10 else 'skipped',json.dumps(details)))
        return scan['id'],instant

    def test_unchecked_precedes_stale(self):
        sid,instant=self.seed()
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.auto.scheduler.select_item(self.auto)
        with self.service.connect() as db:
            ids=[r[0] for r in db.execute('SELECT album_id FROM discovery_batch_items ORDER BY position')]
        self.assertEqual(ids,list(range(1,11)))

    def test_custom_batch_size_and_snapshot_survive_preference_changes(self):
        from music_upgrader.settings import SettingsStore, DEFAULTS
        sid,instant=self.seed()
        store=SettingsStore(self.service)
        store.save_discovery(dict(DEFAULTS,albums_per_batch=3,requests_per_batch=12))
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.auto.scheduler.select_item(self.auto)
        store.save_discovery(dict(DEFAULTS,albums_per_batch=20,requests_per_batch=100))
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM discovery_batch_items').fetchone()[0],3)
        self.assertEqual(self.auto.policy.status_snapshot()['settings']['requests_per_batch'],12)

    def test_restart_resumes_batch_without_extra_slots(self):
        sid,instant=self.seed()
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            item=self.auto.scheduler.select_item(self.auto)
            self.auto.scheduler.complete_item(sid,item['album_id'])
            item=DiscoveryScheduler(self.service).select_item(self.auto)
        self.assertEqual(item['album_id'],2)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM discovery_batches').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM discovery_batch_items').fetchone()[0],10)

    def test_startup_waits(self):
        sid,instant=self.seed()
        with self.service.connect() as db:db.execute('DELETE FROM discovery_schedule')
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.assertIsNone(self.auto.scheduler.select_item(self.auto))
        with self.service.connect() as db:
            deadline=db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0]
        self.assertTrue(instant+45*60000<=deadline<=instant+90*60000)

    def test_manual_recheck_does_not_bypass_future_wake(self):
        sid,instant=self.seed()
        with self.service.connect() as db:
            db.execute('UPDATE discovery_schedule SET next_check_at=?',(instant+90*60000,))
        self.auto.retry_selected(sid,[11])
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.assertIsNone(self.auto.scheduler.select_item(self.auto))
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM discovery_batches').fetchone()[0],0)

    def test_unused_stale_slots_go_to_backlog(self):
        sid,instant=self.seed()
        with self.service.connect() as db:
            db.execute('DELETE FROM discovery_items WHERE album_id>10')
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.auto.scheduler.select_item(self.auto)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM discovery_batch_items').fetchone()[0],10)

    def test_budget_exhaustion_never_starts_eleventh_or_extra_attempt(self):
        sid,instant=self.seed()
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.auto.scheduler.select_item(self.auto)
            with self.service.connect() as db:db.execute('UPDATE discovery_batches SET requests=60')
            self.assertIsNone(self.auto.scheduler.select_item(self.auto))
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM discovery_batches').fetchone()[0],'budget_exhausted')
            self.assertEqual(db.execute('SELECT count(*) FROM discovery_batch_items').fetchone()[0],10)

    def test_empty_expanded_scan_rearms_instead_of_spinning(self):
        sid,instant=self.seed()
        with self.service.connect() as db:
            db.execute("UPDATE discovery_items SET state='planned'")
            db.execute('UPDATE discovery_scans SET expanded=1')
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.assertIsNone(self.auto.scheduler.select_item(self.auto))
        with self.service.connect() as db:
            deadline=db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0]
        self.assertTrue(instant+45*60000<=deadline<=instant+90*60000)

    def test_legacy_expansion_finishes_before_empty_scan_rearms(self):
        sid,instant=self.seed()
        with self.service.connect() as db:
            db.execute('DELETE FROM discovery_items')
            db.execute('UPDATE discovery_scans SET expanded=1')
            db.execute('INSERT INTO discovery_artists(scan_id,artist_id) VALUES(?,1)',(sid,))
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.assertIsNone(self.auto.scheduler.select_item(self.auto))
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0],0)


    def test_sixtieth_request_can_finish_clean_batch(self):
        sid,instant=self.seed()
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.auto.scheduler.select_item(self.auto)
            with self.service.connect() as db:
                db.execute('UPDATE discovery_batches SET requests=60')
                db.execute("UPDATE discovery_batch_items SET state='complete'")
            self.assertIsNone(self.auto.scheduler.select_item(self.auto))
        with self.service.connect() as db:
            batch=db.execute('SELECT * FROM discovery_batches').fetchone()
            self.assertEqual(batch['state'],'complete')
            self.assertEqual(batch['recovery_applied'],1)


    def test_explicit_resume_keeps_recent_failed_items_eligible(self):
        sid,instant=self.seed()
        with self.service.connect() as db:
            db.execute('DELETE FROM discovery_items WHERE album_id<>1')
            db.execute("UPDATE discovery_scans SET state='complete'")
            db.execute("UPDATE discovery_items SET state='needs_review',result_json=?",(json.dumps({'last_checked_at':instant,'check_status':'failed'}),))
        self.auto.resume_scan(sid)
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            item=self.auto.scheduler.select_item(self.auto)
        self.assertEqual(item['album_id'],1)

    def test_resumed_older_scan_takes_precedence_over_newer_history(self):
        sid,instant=self.seed()
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_scans(id,state,created_at,expanded) VALUES('newer','complete',?,1)",(instant,))
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            item=self.auto.scheduler.select_item(self.auto)
        self.assertEqual(item['scan_id'],sid)


    def test_batch_deadline_includes_source_cooldown(self):
        sid,instant=self.seed()
        with self.service.connect() as db:
            db.execute('UPDATE discovery_schedule SET next_check_at=?',(instant-900000,))
            db.execute('UPDATE catalog_control SET blocked_until=?',(instant-1000,))
        with patch('music_upgrader.discovery_scheduler.now',return_value=instant):
            self.auto.scheduler.select_item(self.auto)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT scheduled_for FROM discovery_batches').fetchone()[0],instant-1000)
