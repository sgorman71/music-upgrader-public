"""Periodic scheduling uses saved timestamps, never downloads."""
from unittest.mock import patch
import test_discovery
from music_upgrader.discovery import AutomationService
from music_upgrader.planning import encode


class PeriodicTests(test_discovery.PipelineTests):
    instant = 100 * 86400000

    def seed(self, count=15):
        scan = self.run_scan()
        with self.service.connect() as db:
            db.execute('DELETE FROM discovery_batch_items')
            db.execute('DELETE FROM discovery_batches')
            db.execute('DELETE FROM discovery_items')
            db.execute('DELETE FROM discovery_failures')
            for aid in range(1, count + 1):
                details = {'last_checked_at': self.instant - (50 - aid) * 86400000,
                           'check_status': 'checked', 'tidal': {'catalog_quality': 'LOSSLESS'}}
                db.execute("INSERT INTO discovery_items VALUES(?,?,'skipped',?)", (scan['id'], aid, encode(details)))
                db.execute('INSERT INTO discovery_failures(scan_id,album_id,last_success_at) VALUES(?,?,?)', (scan['id'],aid,details['last_checked_at']))
            db.execute('INSERT OR REPLACE INTO discovery_schedule VALUES(1,?)', (self.instant,))
        return scan['id']

    def schedule(self):
        with patch('music_upgrader.discovery_scheduler.now', return_value=self.instant):
            self.auto.schedule_rechecks()

    def test_oldest_ten_and_no_duplicate_batch(self):
        sid = self.seed()
        self.schedule()
        items = self.auto.scan(sid)['items']
        self.assertEqual([i['album_id'] for i in items if i['state'] == 'pending'], list(range(1, 11)))
        self.schedule()
        self.assertEqual(self.auto.scan(sid)['progress']['queued'], 10)

    def test_recent_unchecked_unavailable_and_planned_excluded(self):
        sid = self.seed(5)
        with self.service.connect() as db:
            for aid, details in [(1, {'last_checked_at': self.instant - 30 * 86400000}), (2, {})]:
                db.execute('UPDATE discovery_items SET result_json=? WHERE album_id=?', (encode(details), aid))
                db.execute('UPDATE discovery_failures SET last_success_at=? WHERE album_id=?', (details.get('last_checked_at'),aid))
            db.execute("UPDATE discovery_items SET state='unavailable' WHERE album_id=3")
            db.execute("UPDATE discovery_items SET state='planned' WHERE album_id=4")
        self.schedule()
        self.assertEqual([i['album_id'] for i in self.auto.scan(sid)['items'] if i['state'] == 'pending'], [2, 5])

    def test_jitter_persisted_across_restart(self):
        with self.service.connect() as db:
            db.execute('DELETE FROM discovery_schedule')
        with patch('music_upgrader.discovery_scheduler.now', return_value=self.instant), patch('music_upgrader.discovery_scheduler.random.randint', return_value=45*60000) as jitter:
            self.auto.schedule_rechecks()
            jitter.assert_called_once_with(45*60000, 90*60000)
            self.auto = AutomationService(self.planning)
            self.auto.schedule_rechecks()
            self.assertEqual(jitter.call_count, 1)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0], self.instant + 45*60000)

    def test_running_scan_uses_same_bounded_schedule(self):
        sid = self.seed()
        with self.service.connect() as db:
            db.execute("UPDATE discovery_scans SET state='running' WHERE id=?", (sid,))
        self.schedule()
        self.assertEqual(self.auto.scan(sid)['progress']['queued'], 10)

    def test_active_plan_excluded(self):
        sid = self.seed(2)
        self.planning.create_plan([1])
        self.schedule()
        self.assertEqual([i['album_id'] for i in self.auto.scan(sid)['items'] if i['state'] == 'pending'], [2])

    def test_quality_increase_and_refresh(self):
        sid = self.seed(1)
        self.schedule()
        self.metadata.search_editions = lambda query, refresh=False: {'items': [], 'total': 0}
        with patch.object(self.metadata, 'library_snapshot', wraps=self.metadata.library_snapshot) as refresh:
            self.auto.tick()
            refresh.assert_called_with(1, refresh=True)
        item = self.auto.scan(sid)['items'][0]
        self.assertTrue(item['catalog_quality_increased'])
        self.assertEqual(item['previous_catalog_quality'], 'LOSSLESS')
        self.assertEqual(item['state'], 'candidate')

    def test_cooldown_retains_due_schedule(self):
        self.seed(1)
        self.auto.cooldown_seconds = lambda: 60
        self.auto.tick()
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0], self.instant)

    def test_unchanged_or_lower_quality_is_not_an_increase(self):
        sid = self.seed(1)
        self.result['tidal']['catalog_quality'] = 'LOSSLESS'
        self.schedule()
        self.metadata.search_editions = lambda query, refresh=False: {'items': [], 'total': 0}
        self.auto.tick()
        self.assertFalse(self.auto.scan(sid)['items'][0]['catalog_quality_increased'])
        self.assertEqual(self.auto.scan(sid)['items'][0]['state'], 'skipped')

    def test_unknown_previous_quality_does_not_claim_increase(self):
        sid = self.seed(1)
        with self.service.connect() as db:
            db.execute('UPDATE discovery_items SET result_json=?', (encode({'last_checked_at': 1}),))
            db.execute('UPDATE discovery_failures SET last_success_at=1')
        self.schedule()
        self.metadata.search_editions = lambda query, refresh=False: {'items': [], 'total': 0}
        self.auto.tick()
        self.assertIsNone(self.auto.scan(sid)['items'][0]['catalog_quality_increased'])

    def test_source_failure_advances_attempt_date(self):
        sid = self.seed(1)
        self.schedule()
        self.metadata.unavailable = True
        with patch('music_upgrader.discovery.now', return_value=self.instant):
            self.auto.tick()
        item = self.auto.scan(sid)['items'][0]
        self.assertEqual(item['check_status'], 'failed')
        self.assertEqual(item['last_checked_at'], self.instant)
        self.assertEqual(item['state'], 'needs_review')
