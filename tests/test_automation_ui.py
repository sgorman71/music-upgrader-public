"""Exercise metadata automation through the authenticated UI and API."""
import tempfile
import unittest
from pathlib import Path
from werkzeug.security import generate_password_hash
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService
from music_upgrader.discovery import AutomationService
from music_upgrader.web import create_app
from m4_fixtures import MetadataFixture


class Catalog(MetadataFixture):
    def artists(self, query='', refresh=False):
        return [{'id': 1, 'name': 'Fixture artist'}]

    def albums(self, artist_id, query='', refresh=False):
        return [self.album_summary(1)]

    def tidal_snapshot(self, tid, refresh=False):
        value = super().tidal_snapshot(tid, refresh)
        return dict(value, title='Album 1', catalog_quality='HI_RES_LOSSLESS')

    def search_editions(self, query, offset=0, refresh=False):
        return {'items': [self.tidal_snapshot(11)], 'total': 1}

    def library_qualities(self, artist_id, refresh=False):
        return {1: self.library_snapshot(1)['files']}


class AutomationUiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = Service(Path(temp.name) / 'db.sqlite')
        self.metadata = Catalog()
        self.planning = PlanningService(self.service, self.metadata)
        self.automation = AutomationService(self.planning)
        self.client = create_app(self.service, 'session-secret', generate_password_hash('fixture'), 'token', self.metadata, automation=self.automation).test_client()
        self.auth = {'Authorization': 'Bearer token'}

    def test_scan_to_plan_matches_without_downloading(self):
        response = self.client.post('/api/v1/candidates/scans', json={}, headers=self.auth)
        self.assertEqual(response.status_code, 201)
        scan_id = response.json['id']
        with self.service.connect() as db:
            db.execute('INSERT OR REPLACE INTO discovery_schedule VALUES(1,0)')
        for _ in range(4):
            self.automation.tick()
        scan = self.client.get('/api/v1/candidates/scans/' + scan_id, headers=self.auth).json
        self.assertEqual(scan['items'][0]['state'], 'candidate')
        page = self.client.get('/candidates?scan_id=' + scan_id, headers=self.auth).text
        self.assertIn('Select Fixture artist', page)
        response = self.client.post('/api/v1/candidates/scans/' + scan_id + '/plans', json={'album_ids': [1]}, headers=self.auth)
        self.assertEqual(response.status_code, 201)
        plan_id = response.json['id']
        self.metadata.search_editions = lambda *args, **kwargs: self.fail('Saved candidate should not repeat search')
        self.automation.tick()
        plan = self.planning.plan(plan_id)
        self.assertEqual(plan['albums'][0]['state'], 'confirmed')
        self.assertEqual(plan['albums'][0]['confirmation']['source'], 'automatic')
        self.assertFalse(plan['matching_pending'])
        self.assertIn('Matched automatically', self.client.get('/plans/' + plan_id, headers=self.auth).text)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM import_decisions').fetchone()[0], 0)

    def test_new_manual_plan_is_automatically_matched(self):
        response = self.client.post('/api/v1/plans', json={'album_ids': [1]}, headers=self.auth)
        self.assertTrue(response.json['matching_pending'])
        self.automation.tick()
        self.assertEqual(self.planning.plan(response.json['id'])['albums'][0]['confirmation']['source'], 'automatic')

    def test_auth_validation_and_browser_picker(self):
        self.assertEqual(self.client.get('/api/v1/candidates/scans').status_code, 401)
        self.assertEqual(self.client.post('/candidates/scan').location, '/login')
        self.assertEqual(self.client.post('/api/v1/candidates/scans', json={'execute': True}, headers=self.auth).status_code, 400)
        self.assertEqual(self.client.get('/api/v1/candidates/scans/missing', headers=self.auth).status_code, 404)
        html = self.client.get('/library?artist_id=1', headers=self.auth).text
        self.assertIn('16-bit', html)
        self.assertIn('Select albums', html)
        self.assertIn('name="add_ids"', html)
        self.assertIn('<table', self.client.get('/plans', headers=self.auth).text)
        self.assertIn('<table', self.client.get('/history', headers=self.auth).text)

    def test_track_version_difference_requires_intervention(self):
        original = self.metadata.tidal_snapshot
        def other_version(tid, refresh=False):
            value = original(tid, refresh)
            value['tracks'][0]['version'] = 'Live'
            return value
        self.metadata.tidal_snapshot = other_version
        plan = self.planning.create_plan([1])
        self.automation.tick()
        album = self.planning.plan(plan['id'])['albums'][0]
        self.assertIsNone(album['confirmation'])
        self.assertEqual(album['match']['state'], 'needs_review')

    def test_candidate_default_excludes_review_rows(self):
        import json
        scan = self.automation.start_scan()
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,2,'needs_review',?)", (scan['id'], json.dumps({'artist':'Review artist','title':'Ambiguous album'})))
        path='/candidates?scan_id='+scan['id']
        self.assertNotIn('Ambiguous album', self.client.get(path, headers=self.auth).text)
        self.assertIn('Ambiguous album', self.client.get(path+'&show=review', headers=self.auth).text)
        self.assertIn('Needs review (1)', self.client.get(path, headers=self.auth).text)


class CandidateCheckApiTests(unittest.TestCase):
    setUp=AutomationUiTests.setUp
    def test_latest_and_saved_scan_share_date_filters(self):
        import json
        scan=self.automation.start_scan()
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,2,'needs_review',?)",(scan['id'],json.dumps({'check_status':'failed','last_checked_at':1000})))
        for path in ['/api/v1/candidates/scans','/api/v1/candidates/scans/'+scan['id']]:
            self.assertEqual(self.client.get(path+'?check_status=failed',headers=self.auth).json['items'][0]['album_id'],2)
            self.assertEqual(self.client.get(path+'?checked_from=2026-12-20',headers=self.auth).json['items'],[])
            self.assertEqual(self.client.get(path+'?checked_from=bad',headers=self.auth).status_code,400)
