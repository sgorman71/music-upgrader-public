import io
import unittest
from music_upgrader.adapters import LidarrClient, TidarrCatalogClient, AdapterError, duration_ms


class AdapterTests(unittest.TestCase):
    def test_read_only_inventory(self):
        seen = []
        def transport(request, timeout):
            seen.append(request)
            return io.BytesIO(b'[]')
        client = LidarrClient('http://nas:8686', 'secret', transport)
        self.assertEqual(client.tracks(42), [])
        request = seen[0]
        self.assertEqual(request.method, 'GET')
        self.assertTrue(request.full_url.endswith('/api/v1/track?albumId=42'))
        self.assertNotIn('secret', request.full_url)
        self.assertEqual(request.get_header('X-api-key'), 'secret')
        with self.assertRaises(AdapterError):
            client.tracks('../download')

    def test_catalog_and_units(self):
        seen = []
        def transport(request, timeout):
            seen.append(request.full_url)
            return io.BytesIO(b'{}')
        client = TidarrCatalogClient('http://nas:8484', 'US', transport=transport)
        client.album(7)
        self.assertIn('/albums/7?countryCode=US', seen[0])
        self.assertEqual(duration_ms(315, 'tidal')['duration_ms'], 315000)
        self.assertEqual(duration_ms(314000, 'lidarr')['duration_ms'], 314000)

    def test_errors_are_sanitized(self):
        def transport(request, timeout):
            raise RuntimeError('secret response body')
        with self.assertRaisesRegex(AdapterError, '^Metadata request failed$'):
            LidarrClient('http://nas', 'secret', transport).artists()
        with self.assertRaises(AdapterError):
            LidarrClient('http://user:secret@nas', 'secret')

class TransportBoundaryTests(unittest.TestCase):
    def test_oversized_response_denied(self):
        client = LidarrClient('http://nas', 'credential', lambda *a, **k: io.BytesIO(b' ' * (8 * 1024 ** 2 + 1)))
        with self.assertRaises(AdapterError):
            client.artists()

    def test_redirect_auth_and_rate_errors_are_sanitized(self):
        from urllib.error import HTTPError
        for status in (302, 401, 429):
            def transport(request, timeout):
                raise HTTPError(request.full_url, status, 'private response', {}, None)
            expected = '^Metadata source is rate-limited' if status == 429 else '^Metadata request failed$'
            with self.subTest(status=status), self.assertRaisesRegex(AdapterError, expected):
                LidarrClient('http://nas', 'credential', transport).artists()

    def test_rate_limit_retry_after_is_bounded_and_body_is_not_disclosed(self):
        from urllib.error import HTTPError
        def transport(request, timeout):
            raise HTTPError(request.full_url, 429, 'private response', {'Retry-After': '999999'}, None)
        with self.assertRaisesRegex(AdapterError, 'Retry after 3600 seconds'):
            LidarrClient('http://nas', 'credential', transport).artists()

    def test_action_deadline_and_concurrency_release(self):
        from unittest.mock import patch
        from music_upgrader import adapters
        client = LidarrClient('http://nas', 'credential', lambda *a, **k: io.BytesIO(b'[]'))
        token = adapters._DEADLINE.set(0.1)
        try:
            with self.assertRaises(AdapterError):
                client.artists()
        finally:
            adapters._DEADLINE.reset(token)
        # Failed transports do not leak semaphore permits.
        for _ in range(4):
            self.assertEqual(client.artists(), [])
        with patch.object(adapters, '_SLOTS') as slots:
            slots.acquire.return_value = False
            with self.assertRaises(AdapterError):
                client.artists()
            slots.release.assert_not_called()

class TrickleDeadlineTests(unittest.TestCase):
    def test_shared_deadline_checked_after_each_read1_chunk(self):
        from unittest.mock import patch
        from music_upgrader import adapters
        clock = [0.0]
        class Trickle(io.BytesIO):
            def read1(self, size):
                clock[0] += 4
                return b' '
        client = LidarrClient('http://nas', 'credential', lambda *a, **k: Trickle())
        with patch.object(adapters.time, 'monotonic', side_effect=lambda: clock[0]):
            with adapters.metadata_action():
                original = adapters._DEADLINE.get()
                clock[0] = 10
                with adapters.metadata_action():
                    self.assertEqual(adapters._DEADLINE.get(), original)
                    with self.assertRaises(AdapterError):
                        client.artists()
                self.assertLessEqual(clock[0], 22)
