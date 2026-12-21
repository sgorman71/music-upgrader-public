"""History deletion is authenticated, CSRF protected and presentation-only."""
import unittest
from werkzeug.security import generate_password_hash
from music_upgrader.web import create_app
import test_imports as fixtures

class HistoryRouteTests(unittest.TestCase):
    setUp=fixtures.WorkflowTests.setUp

    def test_delete_row_preserves_evidence_and_requires_csrf(self):
        with self.service.connect() as db:
            db.execute("INSERT INTO import_decisions(job_id,decision,state,decided_at) VALUES(?,'accepted','imported',999)",(self.job,))
        client=create_app(self.service,'session',generate_password_hash('fixture-password'),'fixture-token').test_client()
        url='/history/job:'+self.job+'/delete'
        self.assertEqual(client.post(url).status_code,302)
        self.assertIn('Imported',client.get('/history',headers={'Authorization':'Bearer fixture-token'}).text)
        client.get('/login')
        client.post('/login',data={'csrf':client.get_cookie('mu_login').value,'password':'fixture-password'})
        self.assertEqual(client.post(url).status_code,403)
        csrf=client.get('/api/v1/session').json['csrf']
        self.assertEqual(client.post(url,data={'csrf':csrf}).location,'/history')
        self.assertNotIn('Imported',client.get('/history').text)
        self.assertEqual(client.post(url,data={'csrf':csrf}).location,'/history')
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM import_decisions').fetchone()[0],'imported')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM download_jobs').fetchone()[0],1)
        self.assertEqual(len(self.planning.attempt_history()),1)

    def test_legacy_plans_history_link_redirects(self):
        client=create_app(self.service,'session','unused-hash','fixture-token').test_client()
        response=client.get('/plans?view=history',headers={'Authorization':'Bearer fixture-token'})
        self.assertEqual(response.location,'/history')
