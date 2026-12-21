"""Pace metadata reads and defer throttled work without real source requests."""
import io
import json
import threading
import time
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from music_upgrader import adapters
from music_upgrader.adapters import TidarrCatalogClient, LidarrClient, MetadataRateLimited, retry_delay
from music_upgrader.metadata import MetadataService


class Clock:
    def __init__(self): self.current = 100.0
    def sleep(self, seconds): self.current += seconds
    def monotonic(self): return self.current


class PacingTests(unittest.TestCase):
    def test_catalog_reads_share_one_request_per_second(self):
        clock = Clock(); starts = []
        def transport(request, timeout):
            starts.append(clock.current)
            return io.BytesIO(b'{}')
        client = TidarrCatalogClient('http://fixture', 'US', transport=transport)
        with patch.object(adapters.time, 'monotonic', clock.monotonic), patch.object(adapters.time, 'sleep', clock.sleep):
            client.search('Album'); client.album(1); client.tracks(1)
        self.assertEqual(starts, [100, 101, 102])

    def test_concurrent_readers_do_not_burst(self):
        starts = []
        client = TidarrCatalogClient('http://fixture', 'US', transport=lambda *a, **k: (starts.append(time.monotonic()) or io.BytesIO(b'{}')))
        client.pacer.interval = .02
        threads = [threading.Thread(target=client.album, args=(1,)) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=2)
        self.assertEqual(len(starts), 2)
        self.assertGreaterEqual(starts[1] - starts[0], .019)

    def test_retry_after_blocks_transport_and_resumes(self):
        clock = Clock(); calls = []
        def transport(request, timeout):
            calls.append(clock.current)
            if len(calls) == 1:
                raise HTTPError(request.full_url, 429, 'private body', {'Retry-After': '7'}, None)
            return io.BytesIO(b'{}')
        client = TidarrCatalogClient('http://fixture', 'US', transport=transport)
        with patch.object(adapters.time, 'monotonic', clock.monotonic), patch.object(adapters.time, 'sleep', clock.sleep):
            with self.assertRaises(MetadataRateLimited) as error: client.album(1)
            self.assertEqual(error.exception.retry_after, 7)
            with self.assertRaises(MetadataRateLimited): client.search('Other album')
            self.assertEqual(calls, [100])
            clock.current = 107
            client.album(1)
        self.assertEqual(calls, [100, 107])

    def test_missing_header_and_http_date_have_a_cooldown(self):
        self.assertEqual(retry_delay(''), 30)
        self.assertEqual(retry_delay('invalid'), 30)
        with patch.object(adapters.time, 'time', return_value=1000):
            self.assertEqual(retry_delay(format_datetime(datetime.fromtimestamp(1007, timezone.utc), usegmt=True)), 7)

    def test_lidarr_has_no_catalog_pacing_but_respects_its_own_429(self):
        client = LidarrClient('http://library', 'fixture', lambda *a, **k: io.BytesIO(b'[]'))
        self.assertEqual(client.pacer.interval, 0)
        client.artists(); client.artists()

    def test_cached_metadata_is_immediate_during_cooldown(self):
        client = TidarrCatalogClient('http://fixture', 'US', transport=lambda *a, **k: io.BytesIO(b'{}'))
        service = MetadataService(SimpleNamespace(), client)
        expected = service._load('cached', 300, False, lambda: {'album': 'saved'})
        client.pacer.defer(7)
        result = service._load('cached', 300, False, lambda: self.fail('Cached read must not call the source'))
        self.assertEqual(result, expected)
        self.assertGreater(service.cooldown_seconds(), 0)


class ScanDeferralTests(unittest.TestCase):
    def setUp(self):
        import test_discovery as fixtures
        fixture = self.fixture = fixtures.PipelineTests()
        fixture.setUp(); self.addCleanup(fixture.doCleanups)
        self.auto = fixture.auto
        self.remaining = 0
        fixture.metadata.cooldown_seconds = lambda: self.remaining

    def test_scan_item_remains_pending_until_cooldown_expires(self):
        scan = self.auto.start_scan(); self.auto.tick(); self.auto.tick()
        calls = []
        def match(aid):
            calls.append(aid)
            if len(calls) == 1:
                self.remaining = 7
                raise MetadataRateLimited(7)
            return self.fixture.result
        self.auto.match = match
        self.auto.tick()
        current = self.auto.scan(scan['id'])
        self.assertEqual(current['items'][0]['state'], 'pending')
        self.assertEqual(current['cooldown_seconds'], 7)
        self.auto.tick(); self.assertEqual(calls, [1])
        self.remaining = 0; self.auto.tick()
        self.assertEqual(self.auto.scan(scan['id'])['items'][0]['state'], 'candidate')

    def test_automatic_matching_stays_pending_after_429(self):
        plan = self.fixture.planning.create_plan([1])
        def limited(aid):
            self.remaining = 7
            raise MetadataRateLimited(7)
        self.auto.match = limited; self.auto.tick()
        album = self.fixture.planning.plan(plan['id'])['albums'][0]
        self.assertEqual(album['match']['state'], 'pending')
        self.assertIsNone(album['confirmation'])
        with self.fixture.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0], 0)

    def test_artist_expansion_is_not_failed_by_429(self):
        scan = self.auto.start_scan()
        def limited():
            self.remaining = 7
            raise MetadataRateLimited(7)
        self.fixture.metadata.artists = limited
        self.auto.tick()
        self.assertEqual(self.auto.scan(scan['id'])['state'], 'running')
        self.remaining = 0
        self.fixture.metadata.artists = lambda: [{'id': 1}]
        self.auto.tick()
        def albums_limited(aid):
            self.remaining = 7
            raise MetadataRateLimited(7)
        self.fixture.metadata.albums = albums_limited
        self.auto.tick()
        with self.fixture.service.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM discovery_artists').fetchone()[0], 'pending')

    def test_api_reports_retry_header_and_scan_ui_explains_pause(self):
        from music_upgrader.web import create_app
        from werkzeug.security import generate_password_hash
        client = create_app(self.fixture.service, 'session', generate_password_hash('fixture'), 'token', self.fixture.metadata).test_client()
        auth = {'Authorization': 'Bearer token'}
        def limited(*args, **kwargs): raise MetadataRateLimited(7)
        self.fixture.metadata.artists = limited
        response = client.get('/api/v1/library/artists', headers=auth)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Retry-After'], '7')
        self.assertIn('Retry after 7 seconds', response.json['error'])
        scan = self.auto.start_scan(); self.remaining = 7
        page = client.get('/candidates?scan_id=' + scan['id'], headers=auth).text
        self.assertNotIn('paused for 7 seconds', page)
        self.assertNotIn('View processing status', page)
