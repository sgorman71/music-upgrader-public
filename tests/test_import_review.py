"""Import mapping corrections use fake Lidarr and temporary staged files."""
import unittest
import test_imports as fixtures
import test_import_ui as ui_fixtures
from music_upgrader.imports import ImportReviewRequired
from music_upgrader.planning import PlanningError


class ImportReviewTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp

    def missing_mapping(self):
        original = self.client.discover
        def discover(folder):
            result = original(folder)
            result[0]['tracks'] = []
            return result
        self.client.discover = discover

    def test_review_is_read_only_and_corrected_mapping_uses_current_release(self):
        self.missing_mapping()
        with self.assertRaises(ImportReviewRequired):
            self.imports.accept(self.job)
        review = self.imports.review(self.job)
        self.assertTrue(review['can_review'])
        self.assertIsNone(self.imports.status(self.job))
        self.assertEqual(self.client.calls, 0)
        self.assertTrue(self.audio.exists())
        row = review['rows'][0]
        self.assertNotIn('import_file', row)
        mapping = [dict(path=row['path'], track_id=100)]
        self.assertEqual(self.imports.accept(self.job, mapping, review['token'])['state'], 'importing')
        self.assertEqual(self.client.submitted[0]['trackIds'], [100])
        self.assertEqual(self.client.submitted[0]['albumReleaseId'], 10)
        self.assertTrue(self.client.submitted[0]['disableReleaseSwitching'])
        self.imports.accept(self.job, mapping, review['token'])
        self.assertEqual(self.client.calls, 1)
        self.assertTrue(self.audio.exists())

    def test_wrong_release_track_ids_require_explicit_correction(self):
        original = self.client.discover
        def discover(folder):
            result = original(folder)
            result[0]['tracks'] = [{'id': 999}]
            result[0]['albumReleaseId'] = 999
            return result
        self.client.discover = discover
        with self.assertRaises(ImportReviewRequired): self.imports.accept(self.job)
        review = self.imports.review(self.job)
        self.assertIsNone(review['rows'][0]['selected'])
        self.imports.accept(self.job, [dict(path=review['rows'][0]['path'], track_id=100)], review['token'])
        self.assertEqual(self.client.submitted[0]['albumReleaseId'], 10)

    def test_incomplete_foreign_duplicate_and_stale_reviews_do_not_submit(self):
        review = self.imports.review(self.job)
        path = review['rows'][0]['path']
        for mapping, token in [([], review['token']),
                               ([dict(path=path, track_id=999)], review['token']),
                               ([dict(path='/data/Music/existing.flac', track_id=100)], review['token']),
                               ([dict(path=path, track_id=100)] * 2, review['token']),
                               ([dict(path=path, track_id=100)], 'stale')]:
            with self.subTest(mapping=mapping, token=token), self.assertRaises(PlanningError):
                self.imports.accept(self.job, mapping, token)
        self.assertEqual(self.client.calls, 0)
        self.assertIsNone(self.imports.status(self.job))
        self.assertTrue(self.audio.exists())

    def test_changed_files_block_reviewed_acceptance(self):
        review = self.imports.review(self.job)
        self.audio.write_bytes(b'changed')
        self.assertFalse(self.imports.review(self.job)['can_review'])
        with self.assertRaises(PlanningError):
            self.imports.accept(self.job, [dict(path=review['rows'][0]['path'], track_id=100)], review['token'])
        self.assertEqual(self.client.calls, 0)


class ImportReviewUiTests(unittest.TestCase):
    setUp = ui_fixtures.ImportUiTests.setUp

    def test_accept_mapping_failure_links_to_read_only_review(self):
        original = self.f.client.discover
        def discover(folder):
            rows = original(folder); rows[0]['tracks'] = []; return rows
        self.f.client.discover = discover
        result = self.client.post(self.api+'/accept', json={}, headers=self.auth)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json['review_url'], self.api+'/review')
        path = self.path+'/downloads/'+self.f.job+'/accept'
        result = self.client.post(path, data={}, headers=self.auth)
        self.assertEqual(result.location, self.path+'/downloads/'+self.f.job+'/review')
        page = self.client.get(result.location, headers=self.auth)
        self.assertEqual(page.status_code, 200)
        self.assertIn('Accept reviewed import', page.text)
        self.assertIn('Choose track', page.text)
        self.assertEqual(self.f.client.calls, 0)
        self.assertTrue(self.f.audio.exists())
        review = self.client.get(self.api+'/review', headers=self.auth).json
        result = self.client.post(self.api+'/accept-reviewed', json={'mapping':[{'path':review['rows'][0]['path'],'track_id':100}], 'review_token':review['token']}, headers=self.auth)
        self.assertEqual(result.json['state'], 'importing')
        self.assertEqual(self.f.client.calls, 1)

    def test_review_wrong_plan_and_cookie_csrf(self):
        self.assertEqual(self.client.get('/api/v1/plans/wrong/downloads/'+self.f.job+'/review', headers=self.auth).status_code, 404)
        self.client.get('/login'); token = self.client.get_cookie('mu_login').value
        self.client.post('/login', data={'csrf':token, 'password':'fixture'})
        self.assertEqual(self.client.post(self.path+'/downloads/'+self.f.job+'/accept-reviewed', data={}).status_code, 403)
        self.assertEqual(self.f.client.calls, 0)
