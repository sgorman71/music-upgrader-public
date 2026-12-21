import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from music_upgrader.workflow import Service
from music_upgrader.lidarr_sync import LidarrSync


class LidarrSyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = Service(Path(temp.name) / 'state.sqlite')
        self.files = {1: [{'codec': 'flac', 'bits': 24, 'sample_rate_hz': 96000, 'channels': 2}]}
        self.source = SimpleNamespace(library_inventory=lambda: {'albums': [{'id': 1, 'artist_id': 2, 'title': 'Album'}]}, library_qualities=lambda aid, refresh: self.files)
        self.sync = LidarrSync(self.service, self.source)

    def test_restart_retains_successful_baseline(self):
        self.sync.tick()
        restored = LidarrSync(self.service, None)
        self.assertEqual(restored.album(1)['files'][0]['bits'], 24)
        self.assertEqual(restored.status_snapshot()['fresh'], 1)

    def test_failure_retains_baseline_without_advancing_success(self):
        self.sync.tick()
        stamp = self.sync.album(1)['observed_at']
        with self.service.connect() as db:
            db.execute('UPDATE lidarr_albums SET attempted_at=0')
        def fail(*args, **kwargs):
            raise RuntimeError('private upstream diagnostic')
        self.source.library_qualities = fail
        self.sync.tick()
        self.assertEqual(self.sync.album(1)['observed_at'], stamp)
        self.assertIsNone(self.sync.current(1))
        self.assertEqual(self.sync.status_snapshot()['failed'], 1)

    def test_incomplete_quality_is_successful_read(self):
        self.files[1] = []
        self.sync.tick()
        status = self.sync.status_snapshot()
        self.assertEqual((status['fresh'], status['incomplete'], status['failed']), (1, 1, 0))

    def test_removal_retains_history_outside_available_inventory(self):
        self.sync.tick()
        self.source.library_inventory = lambda: {'albums': []}
        with self.service.connect() as db:
            db.execute('UPDATE lidarr_sync_state SET inventory_attempt_at=0')
        self.sync.tick()
        self.assertIsNone(self.sync.album(1))
        self.assertEqual(self.sync.status_snapshot()['total'], 0)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM lidarr_albums').fetchone()[0], 1)

    def test_file_order_does_not_change_hash(self):
        self.files[1].append(dict(codec='mp3', bits=None, sample_rate_hz=44100, channels=2))
        self.sync.tick()
        digest = self.sync.album(1)['content_hash']
        self.files[1].reverse()
        with self.service.connect() as db:
            db.execute('UPDATE lidarr_albums SET attempted_at=0')
        self.sync.tick()
        self.assertEqual(self.sync.album(1)['content_hash'], digest)

    def test_identity_change_invalidates_until_success(self):
        self.sync.tick()
        digest = self.sync.album(1)['content_hash']
        self.source.library_inventory = lambda: {'albums': [{'id': 1, 'artist_id': 3, 'title': 'Changed'}]}
        def fail(*args, **kwargs):
            raise RuntimeError('Unavailable')
        self.source.library_qualities = fail
        with self.service.connect() as db:
            db.execute('UPDATE lidarr_sync_state SET inventory_attempt_at=0')
        self.sync.tick()
        self.assertIsNone(self.sync.current(1))
        self.source.library_qualities = lambda aid, refresh: self.files
        with self.service.connect() as db:
            db.execute('UPDATE lidarr_albums SET attempted_at=0')
        self.sync.tick()
        self.assertNotEqual(self.sync.album(1)['content_hash'], digest)

    def test_inventory_yield_keeps_attempt_and_prior_error(self):
        from music_upgrader.adapters import MetadataBackgroundYield
        self.sync.tick()
        with self.service.connect() as db:
            db.execute("UPDATE lidarr_sync_state SET inventory_attempt_at=0,error='Prior error'")
        def yield_inventory():
            raise MetadataBackgroundYield('Interactive work')
        self.source.library_inventory = yield_inventory
        self.sync.tick()
        with self.service.connect() as db:
            state = db.execute('SELECT * FROM lidarr_sync_state').fetchone()
        self.assertEqual(state['inventory_attempt_at'], 0)
        self.assertEqual(state['error'], 'Prior error')
        self.assertEqual(self.sync.status_snapshot()['failed'], 0)

    def test_artist_yield_preserves_success_and_stops_tick(self):
        from music_upgrader.adapters import MetadataBackgroundYield
        self.sync.tick()
        observed = self.sync.album(1)['observed_at']
        with self.service.connect() as db:
            db.execute('UPDATE lidarr_albums SET attempted_at=0')
        calls = []
        def yield_artist(*args, **kwargs):
            calls.append(args)
            raise MetadataBackgroundYield('Interactive work')
        self.source.library_qualities = yield_artist
        self.sync.tick()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.sync.album(1)['observed_at'], observed)
        self.assertEqual(self.sync.status_snapshot()['failed'], 0)
        with self.service.connect() as db:
            row = db.execute('SELECT * FROM lidarr_albums').fetchone()
        self.assertEqual(row['attempted_at'], 0)
        self.assertIsNone(row['error'])
