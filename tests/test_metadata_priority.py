"""Interactive reads outrank saved scan work without bypassing source cooldowns."""
import io
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from music_upgrader import adapters
from music_upgrader.adapters import (MetadataPriority, MetadataBackgroundYield, MetadataRateLimited,
                                     TidarrCatalogClient, metadata_action, metadata_background)
import test_metadata_throttle as fixtures


class PriorityTests(unittest.TestCase):
    def setUp(self):
        self.clock=fixtures.Clock()
        self.priority=MetadataPriority()
        self.patch=patch.object(adapters,'_PRIORITY',self.priority);self.patch.start();self.addCleanup(self.patch.stop)
        self.time=patch.object(adapters.time,'monotonic',self.clock.monotonic);self.time.start();self.addCleanup(self.time.stop)

    def test_ui_overtakes_background_waiting_for_pacing(self):
        calls=[]
        client=TidarrCatalogClient('http://fixture','US',transport=lambda request,timeout:(calls.append(request.full_url) or io.BytesIO(b'{}')))
        client.pacer._next_request=101
        def sleep(seconds):
            self.clock.sleep(seconds)
            # A UI request arrives while the background reader is waiting.
            with metadata_action(interactive=True):client.album(2)
        with patch.object(adapters.time,'sleep',sleep),metadata_background():
            with self.assertRaises(MetadataBackgroundYield):client.album(1)
        self.assertEqual(len(calls),1);self.assertTrue(calls[0].endswith('/2?countryCode=US'))
        self.clock.current=117
        with metadata_background():client.album(1)
        self.assertEqual(len(calls),2)

    def test_ui_does_not_wait_for_an_already_running_background_read(self):
        started,release=threading.Event(),threading.Event()
        calls,errors=[],[]
        def transport(request,timeout):
            calls.append(request.full_url)
            if '/albums/1?' in request.full_url:
                started.set()
                if not release.wait(timeout=2):raise AssertionError('Background read not released')
            return io.BytesIO(b'{}')
        client=TidarrCatalogClient('http://fixture','US',transport=transport);client.pacer.interval=0
        def background():
            try:
                with metadata_background():client.album(1)
            except Exception as error:errors.append(error)
        thread=threading.Thread(target=background);thread.start()
        try:
            self.assertTrue(started.wait(timeout=2))
            client.album(2)
            self.assertEqual(len(calls),2)
            self.assertTrue(thread.is_alive())
        finally:
            release.set();thread.join(timeout=2)
        self.assertFalse(thread.is_alive());self.assertEqual(errors,[])

    def test_ui_cooldown_is_respected_and_background_yields_after_expiry(self):
        calls=[]
        def transport(request,timeout):
            calls.append(self.clock.current)
            if len(calls)==1:raise HTTPError(request.full_url,429,'synthetic',{'Retry-After':'7'},None)
            return io.BytesIO(b'{}')
        client=TidarrCatalogClient('http://fixture','US',transport=transport)
        with self.assertRaises(MetadataRateLimited):client.album(1)
        with self.assertRaises(MetadataRateLimited):client.album(2)
        self.assertEqual(calls,[100])
        self.clock.current=107
        with metadata_background():
            with self.assertRaises(MetadataBackgroundYield):client.album(1)
        client.album(2)
        self.assertEqual(calls,[100,107])
        self.clock.current=123
        with metadata_background():client.album(1)
        self.assertEqual(calls,[100,107,123])

    def test_tidal_cooldown_and_grace_do_not_block_lidarr_background(self):
        def limited(request, timeout):
            raise HTTPError(request.full_url, 429, 'synthetic', {'Retry-After':'3600'}, None)
        tidal = TidarrCatalogClient('http://fixture', 'US', transport=limited)
        calls = []
        lidarr = adapters.LidarrClient('http://lidarr', 'synthetic', transport=lambda request, timeout: (calls.append(request.full_url) or io.BytesIO(b'[]')))
        with self.assertRaises(MetadataRateLimited):
            tidal.album(1)
        with metadata_background():
            self.assertEqual(lidarr.all_albums(), [])
            with self.assertRaises(MetadataBackgroundYield):
                tidal.album(1)
        self.assertEqual(len(calls), 1)
        self.clock.current += 3601
        with metadata_background():
            self.assertEqual(lidarr.all_albums(), [])
            with self.assertRaises(MetadataBackgroundYield):
                tidal.album(1)
        self.assertEqual(len(calls), 2)

    def test_lidarr_interactive_grace_does_not_block_tidal_background(self):
        lidarr = adapters.LidarrClient('http://lidarr', 'synthetic', transport=lambda request, timeout: io.BytesIO(b'[]'))
        tidal = TidarrCatalogClient('http://fixture', 'US', transport=lambda request, timeout: io.BytesIO(b'{}'))
        lidarr.all_albums()
        with metadata_background():
            with self.assertRaises(MetadataBackgroundYield):
                lidarr.all_albums()
            self.assertEqual(tidal.album(1), {})

    def test_priority_context_restored_after_exceptions(self):
        client=TidarrCatalogClient('http://fixture','US',transport=lambda *args,**kw:io.BytesIO(b'{}'))
        with metadata_background():
            self.assertTrue(adapters._BACKGROUND.get())
            with metadata_action(interactive=True):
                self.assertFalse(adapters._BACKGROUND.get());client.album(1)
            self.assertTrue(adapters._BACKGROUND.get())
            with self.assertRaises(MetadataBackgroundYield):client.album(2)
        self.assertFalse(adapters._BACKGROUND.get())
        self.assertEqual(self.priority._interactive,0)

    def test_metadata_runner_marks_only_its_thread_as_background(self):
        from music_upgrader.worker import MetadataRunner
        seen=[]
        def tick():seen.append(adapters._BACKGROUND.get());runner._stop.set()
        runner=MetadataRunner(SimpleNamespace(tick=tick))
        runner._run()
        self.assertEqual(seen,[True]);self.assertFalse(adapters._BACKGROUND.get())


class YieldRecoveryTests(unittest.TestCase):
    setUp=fixtures.ScanDeferralTests.setUp

    def test_candidate_yield_stays_pending_and_resumes(self):
        scan=self.auto.start_scan();self.auto.tick();self.auto.tick()
        self.auto.match=lambda aid:(_ for _ in ()).throw(MetadataBackgroundYield())
        self.auto.tick();item=self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(item['state'],'pending');self.assertEqual(item['check_status'],'queued')
        self.assertIsNone(item['last_checked_at'])
        self.auto.match=lambda aid:self.fixture.result;self.auto.tick()
        self.assertEqual(self.auto.scan(scan['id'])['items'][0]['state'],'candidate')

    def test_expansion_and_plan_matching_do_not_fail_on_yield(self):
        scan=self.auto.start_scan()
        self.fixture.metadata.artists=lambda:(_ for _ in ()).throw(MetadataBackgroundYield())
        self.auto.tick();self.assertEqual(self.auto.scan(scan['id'])['state'],'running')
        self.fixture.metadata.artists=lambda:[{'id':1}];self.auto.tick()
        self.fixture.metadata.albums=lambda aid:(_ for _ in ()).throw(MetadataBackgroundYield())
        self.auto.tick()
        with self.fixture.service.connect() as db:self.assertEqual(db.execute('SELECT state FROM discovery_artists').fetchone()[0],'pending')
        plan=self.fixture.planning.create_plan([1])
        self.auto.match=lambda aid:(_ for _ in ()).throw(MetadataBackgroundYield())
        self.auto.tick();self.assertEqual(self.fixture.planning.plan(plan['id'])['albums'][0]['match']['state'],'pending')


class EditionWaitTests(unittest.TestCase):
    setUp=fixtures.ScanDeferralTests.setUp

    def test_browser_waits_and_retries_get_while_api_keeps_429_contract(self):
        from music_upgrader.web import create_app
        from werkzeug.security import generate_password_hash
        plan=self.fixture.planning.create_plan([1])
        client=create_app(self.fixture.service,'session',generate_password_hash('fixture'),'token',self.fixture.metadata).test_client()
        auth={'Authorization':'Bearer token'}
        def limited(*args,**kwargs):raise MetadataRateLimited(26)
        self.fixture.metadata.search_editions=limited
        path='/plans/'+plan['id']+'/albums/1/editions'
        response=client.get(path+'?query=A%26B&offset=20',headers=auth)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['Retry-After'],'26')
        self.assertNotIn('http-equiv="refresh"',response.text)
        self.assertIn('Retry comparison',response.text)
        self.assertIn('query=A%26B&amp;offset=20',response.text)
        self.assertIn('Your request takes priority',response.text)
        self.assertNotIn('role="alert"',response.text)
        api=client.get('/api/v1'+path,headers=auth)
        self.assertEqual(api.status_code,429);self.assertEqual(api.headers['Retry-After'],'26')
        self.fixture.metadata.search_editions=lambda *args,**kwargs:{'items':[],'query':'A&B','offset':20,'limit':20,'total':20,'country':'US','observed_at':1}
        self.assertIn('No editions found',client.get(path,headers=auth).text)
        self.fixture.metadata.tidal_snapshot=limited
        self.assertIn('Waiting for the metadata source',client.get(path+'/11',headers=auth).text)
        with self.fixture.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM import_decisions').fetchone()[0],0)
