import unittest
import tempfile
from pathlib import Path
from music_upgrader.workflow import Service as Workflow
from types import SimpleNamespace
from werkzeug.security import generate_password_hash
from music_upgrader.web import create_app


class Service(Workflow):
    def list_runs(self):
        return []
    def create_run(self, album_ids, test_run):
        if test_run and len(album_ids) != 1:
            raise ValueError('Exactly one album required')
        return {'album_ids': album_ids, 'test_run': test_run}


class WebTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.client = create_app(Service(Path(temporary.name) / 'workflow.sqlite'), 'secret', generate_password_hash('password'), 'token', acquisition=SimpleNamespace()).test_client()

    def test_bearer_html(self):
        self.assertEqual(self.client.get('/', headers={'Authorization': 'Bearer token'}).status_code, 302)

    def test_auth_required(self):
        self.assertEqual(self.client.get('/api/v1/runs').status_code, 401)

    def test_bearer_and_validation(self):
        headers = {'Authorization': 'Bearer token'}
        self.assertEqual(self.client.get('/api/v1/runs', headers=headers).json, [])
        response = self.client.post('/api/v1/runs', headers=headers, json={'album_ids': ['1', '2'], 'test_run': True})
        self.assertEqual(response.status_code, 400)

    def test_login_csrf(self):
        self.assertEqual(self.client.post('/login', data={'password': 'password'}).status_code, 403)
        self.client.get('/login')
        csrf = self.client.get_cookie('mu_login').value
        self.assertEqual(self.client.post('/login', data={'password': 'password', 'csrf': csrf}).status_code, 302)
        self.assertEqual(self.client.post('/api/v1/runs', json={'album_ids': ['1']}).status_code, 403)
        csrf = self.client.get('/api/v1/session').json['csrf']
        self.assertEqual(self.client.post('/api/v1/runs', headers={'X-CSRF-Token': csrf}, json={'album_ids': ['1']}).status_code, 201)

    def test_nonobject_json(self):
        for data in ([], 'bad', 42, None):
            response = self.client.post('/api/v1/runs', headers={'Authorization': 'Bearer token'}, json=data)
            self.assertIn(response.status_code, (400, 415))

    def test_real_workflow(self):
        import tempfile
        from pathlib import Path
        from music_upgrader.workflow import Service as Workflow
        with tempfile.TemporaryDirectory() as directory:
            client = create_app(Workflow(Path(directory) / 'workflow.sqlite'), 'secret', generate_password_hash('password'), 'token', acquisition=SimpleNamespace()).test_client()
            headers = {'Authorization': 'Bearer token'}
            created = client.post('/api/v1/runs', headers=headers, json={'album_ids': [1], 'test_run': True})
            self.assertEqual(created.status_code, 201)
            run_id = created.json['id']
            self.assertEqual(client.post(f'/api/v1/runs/{run_id}/execute-next', headers=headers, json={}).status_code, 400)
            candidate = {'simulation': True, 'provider_album_id': 'demo', 'region': 'US', 'tracks': [1], 'baseline': {'demo': True}}
            self.assertEqual(client.post(f'/api/v1/runs/{run_id}/albums/1/confirm', headers=headers, json=candidate).status_code, 200)
            report = client.post(f'/api/v1/runs/{run_id}/execute-next', headers=headers, json={})
            self.assertEqual(report.status_code, 200)
            self.assertEqual(report.json['albums'][0]['report']['outcome'], 'review_required')
