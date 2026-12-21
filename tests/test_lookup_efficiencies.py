import threading
import unittest
from types import SimpleNamespace
from music_upgrader.metadata import MetadataService


class LookupEfficiencyTests(unittest.TestCase):
    def test_identical_concurrent_refresh_shares_one_fetch(self):
        service = MetadataService(None, SimpleNamespace(region='US'))
        entered, release = threading.Event(), threading.Event()
        calls, results = [], []
        def fetch():
            calls.append(1)
            entered.set()
            release.wait(2)
            return {'value': 1}
        def load():
            results.append(service._load('key', 60, True, fetch))
        first = threading.Thread(target=load)
        first.start()
        self.assertTrue(entered.wait(1))
        second = threading.Thread(target=load)
        second.start()
        release.set()
        first.join(2)
        second.join(2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(results, [{'value': 1}, {'value': 1}])

    def test_completed_page_survives_retry_without_second_request(self):
        import io
        from music_upgrader.adapters import TidarrCatalogClient
        class Policy:
            def __init__(self):
                self.steps, self.events = {}, []
            def before_request(self, category):
                self.events.append(('request', category))
                return 1
            def after_request(self, category, started, status, retry_after=None):
                self.events.append(('response', status))
            def cached_step(self, key):
                return self.steps.get(key)
            def save_step(self, key, value):
                self.steps[key] = value
            def record_local(self, category, outcome):
                self.events.append((outcome, category))
        calls = []
        client = TidarrCatalogClient('http://fixture', 'US', transport=lambda *a, **kw: (calls.append(1) or io.BytesIO(b'{}')))
        client.policy = Policy()
        self.assertEqual(client.album(1), {})
        self.assertEqual(client.album(1), {})
        self.assertEqual(len(calls), 1)
        self.assertEqual(client.policy.events, [('request', 'album'), ('response', 200), ('cache_hit', 'album')])


class PolicyHookTests(unittest.TestCase):
    def make_client(self, transport):
        from music_upgrader.adapters import TidarrCatalogClient
        from unittest.mock import Mock
        client = TidarrCatalogClient('http://fixture', 'US', transport=transport)
        policy = client.policy = Mock()
        policy.cached_step.return_value = None
        policy.before_request.return_value = 123
        return client, policy

    def test_success_is_logged_once_and_saved(self):
        import io
        client, policy = self.make_client(lambda *a, **kw: io.BytesIO(b'{}'))
        client.search('Private search text')
        policy.before_request.assert_called_once_with('search')
        policy.after_request.assert_called_once_with('search', 123, 200)
        policy.save_step.assert_called_once()
        self.assertNotIn('Private search text', str(policy.after_request.call_args))

    def test_upstream_retry_header_reaches_policy_without_truncation(self):
        from urllib.error import HTTPError
        from music_upgrader.adapters import MetadataRateLimited
        def transport(request, timeout):
            raise HTTPError(request.full_url, 429, 'private body', {'Retry-After': '172800'}, None)
        client, policy = self.make_client(transport)
        with self.assertRaises(MetadataRateLimited):
            client.album(1)
        policy.after_request.assert_called_once_with('album', 123, 429, '172800')
        policy.save_step.assert_not_called()

    def test_transport_failure_is_logged_without_response_body(self):
        from music_upgrader.adapters import AdapterError
        def transport(request, timeout):
            raise RuntimeError('private credentials')
        client, policy = self.make_client(transport)
        with self.assertRaisesRegex(AdapterError, '^Metadata request failed$'):
            client.tracks(1)
        policy.after_request.assert_called_once_with('tracks', 123, None)
        policy.save_step.assert_not_called()

    def test_budget_or_pacing_deferral_does_not_call_transport(self):
        from unittest.mock import Mock
        from music_upgrader.adapters import MetadataBackgroundYield
        transport = Mock()
        client, policy = self.make_client(transport)
        policy.before_request.side_effect = MetadataBackgroundYield('Later batch')
        with self.assertRaises(MetadataBackgroundYield):
            client.album(1)
        transport.assert_not_called()
        policy.after_request.assert_not_called()

    def test_cache_hit_has_no_network_reservation(self):
        from unittest.mock import Mock
        transport = Mock()
        client, policy = self.make_client(transport)
        policy.cached_step.return_value = {'id': 1}
        self.assertEqual(client.album(1), {'id': 1})
        transport.assert_not_called()
        policy.before_request.assert_not_called()
        policy.after_request.assert_not_called()
        policy.record_local.assert_called_once_with('album', 'cache_hit')


class CatalogResumeIntegrationTests(unittest.TestCase):
    def test_partial_lookup_resumes_and_budget_prevents_network(self):
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from music_upgrader.adapters import TidarrCatalogClient, MetadataBackgroundYield, metadata_background
        from music_upgrader.scheduling import CatalogPolicy
        from music_upgrader.workflow import Service
        with tempfile.TemporaryDirectory() as folder:
            service = Service(Path(folder) / 'test.sqlite')
            policy = CatalogPolicy(service)
            with service.connect() as db:
                db.execute("INSERT INTO discovery_batches(id,state,created_at) VALUES('batch','running',1)")
                db.execute('INSERT OR REPLACE INTO discovery_schedule VALUES(1,9999999)')
            requests = []
            def transport(request, timeout):
                requests.append(request.full_url)
                return io.BytesIO(b'{}')
            tidal = TidarrCatalogClient('http://fixture', 'US', transport=transport)
            tidal.pacer.interval = 0  # Persistent policy is the clock under test.
            metadata = MetadataService(None, tidal)
            metadata.set_catalog_policy(policy)
            def lookup():
                return metadata._load(('tidal', 1), 60, True,
                                      lambda: {'album': tidal.album(1), 'tracks': tidal.tracks(1)})
            clock = [100000]
            from music_upgrader import adapters
            with patch.object(adapters, '_PRIORITY', adapters.MetadataPriority()), patch('music_upgrader.scheduling.now', side_effect=lambda: clock[0]), metadata_background(), policy.batch_context('batch', 1):
                with self.assertRaises(MetadataBackgroundYield):
                    lookup()
                self.assertEqual(len(requests), 1)
                # A reconstructed metadata service emulates process restart: only
                # the persisted completed album page can avoid a second request.
                metadata = MetadataService(None, tidal)
                metadata.set_catalog_policy(CatalogPolicy(service))
                clock[0] += 5000
                self.assertEqual(lookup(), {'album': {}, 'tracks': {}})
                self.assertEqual(len(requests), 2)
                with service.connect() as db:
                    self.assertEqual(db.execute('SELECT requests FROM discovery_batches').fetchone()[0], 2)
                    db.execute('UPDATE discovery_batches SET requests=60')
                clock[0] += 5000
                with self.assertRaises(MetadataBackgroundYield):
                    tidal.album(2)
                self.assertEqual(len(requests), 2)
                with service.connect() as db:
                    self.assertEqual(db.execute('SELECT requests FROM discovery_batches').fetchone()[0], 60)
                    self.assertEqual(db.execute('SELECT state FROM discovery_batches').fetchone()[0], 'budget_exhausted')

    def test_interactive_cooldown_survives_client_restart_and_exceeds_one_hour(self):
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.error import HTTPError
        from music_upgrader.adapters import TidarrCatalogClient, MetadataRateLimited
        from music_upgrader.scheduling import CatalogPolicy
        from music_upgrader.workflow import Service
        with tempfile.TemporaryDirectory() as folder:
            service = Service(Path(folder) / 'test.sqlite')
            calls = []
            def limited(request, timeout):
                calls.append(1)
                raise HTTPError(request.full_url, 429, 'private', {'Retry-After': '172800'}, None)
            clock = [100000]
            first = TidarrCatalogClient('http://fixture', 'US', transport=limited)
            first.policy = CatalogPolicy(service)
            with patch('music_upgrader.scheduling.now', side_effect=lambda: clock[0]):
                with self.assertRaises(MetadataRateLimited):
                    first.album(1)
                restarted = TidarrCatalogClient('http://fixture', 'US', transport=lambda *a, **kw: (calls.append(1) or io.BytesIO(b'{}')))
                restarted.policy = CatalogPolicy(service)
                clock[0] += 3601000
                with self.assertRaises(MetadataRateLimited) as error:
                    restarted.album(1)
                self.assertGreater(error.exception.retry_after, 86400)
                self.assertEqual(len(calls), 1)
                clock[0] = 100000 + 172800000
                self.assertEqual(restarted.album(1), {})
                self.assertEqual(len(calls), 2)
