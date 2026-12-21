"""Lidarr quality projection never consumes catalog throughput."""
from types import SimpleNamespace
from unittest.mock import Mock
import test_discovery


class SeparationTests(test_discovery.PipelineTests):
    def test_quality_change_reclassifies_without_catalog_request(self):
        scan = self.run_scan()
        before = self.auto.scan(scan['id'])['items'][0]['last_checked_at']
        files = [{'id': 1, 'codec': 'flac', 'bits': 24, 'sample_rate_hz': 96000, 'channels': 2}]
        self.auto.lidarr_sync = SimpleNamespace(album=lambda aid: dict(id=aid, artist='Artist', title='Album', files=files, observed_at=123), current=lambda aid: dict(id=aid, artist='Artist', title='Album', files=files, observed_at=123))
        self.auto.match = Mock(side_effect=AssertionError('Unexpected Tidal lookup'))
        with self.service.connect() as db:
            events = db.execute('SELECT COUNT(*) FROM check_events').fetchone()[0]
        self.auto.reevaluate_library()
        item = self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(item['state'], 'skipped')
        self.assertEqual(item['last_checked_at'], before)
        self.assertEqual(item['library']['files'], files)
        self.auto.match.assert_not_called()
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM check_events').fetchone()[0], events)

    def test_missing_baseline_does_not_create_batch(self):
        scan = self.run_scan()
        with self.service.connect() as db:
            db.execute('DELETE FROM discovery_batch_items')
            db.execute('DELETE FROM discovery_batches')
            db.execute("UPDATE discovery_items SET state='pending',result_json='{}'")
            db.execute('UPDATE discovery_schedule SET next_check_at=0')
        self.auto.lidarr_sync = SimpleNamespace(current=lambda aid: None)
        self.assertIsNone(self.auto.scheduler.select_item(self.auto))
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM discovery_batches').fetchone()[0], 0)

    def test_ambiguous_catalog_never_promoted_by_quality_change(self):
        self.result['state'] = 'needs_review'
        scan = self.run_scan()
        baseline = dict(id=1, artist='Artist', title='Album', files=[{'codec':'mp3','bits':None,'sample_rate_hz':44100}], observed_at=123)
        self.auto.lidarr_sync = SimpleNamespace(current=lambda aid: baseline)
        self.auto.reevaluate_library()
        self.assertEqual(self.auto.scan(scan['id'])['items'][0]['state'], 'needs_review')

    def test_file_identity_change_queues_without_catalog_request(self):
        self.result['library']['files'][0]['id'] = 10
        scan = self.run_scan()
        baseline = dict(id=1, artist='Artist', title='Album', files=[dict(self.result['library']['files'][0], id=11)], observed_at=123)
        self.auto.lidarr_sync = SimpleNamespace(current=lambda aid: baseline)
        self.auto.reevaluate_library()
        item = self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(item['state'], 'pending')
        self.assertTrue(item['refresh_requested'])
