"""Browser sign-in failures stay usable; machine clients retain JSON responses."""
import tempfile
import unittest
from pathlib import Path
from werkzeug.security import generate_password_hash
from music_upgrader.workflow import Service
from music_upgrader.web import create_app


class LoginUiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        service = Service(Path(temporary.name) / 'db.sqlite')
        self.client = create_app(service, 'session-secret', generate_password_hash('fixture'), 'token').test_client()

    def test_browser_invalid_password_shows_retry_form_without_changing_auth(self):
        self.client.get('/login')
        csrf = self.client.get_cookie('mu_login').value
        response = self.client.post('/login', data={'csrf': csrf, 'password': 'wrong'}, headers={'Accept': 'text/html'})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.mimetype, 'text/html')
        self.assertIn('Invalid credentials', response.text)
        self.assertIn('name="password"', response.text)
        self.assertNotIn('wrong', response.text)
        csrf = self.client.get_cookie('mu_login').value
        self.assertEqual(self.client.post('/login', data={'csrf': csrf, 'password': 'fixture'}).status_code, 302)

    def test_expired_browser_form_gets_new_csrf_and_can_retry(self):
        response = self.client.post('/login', data={'csrf': 'expired', 'password': 'fixture'}, headers={'Accept': 'text/html'})
        self.assertEqual(response.status_code, 403)
        self.assertIn('sign-in form expired', response.text)
        self.assertIsNotNone(self.client.get_cookie('mu_login'))

    def test_json_clients_keep_status_and_message(self):
        self.client.get('/login')
        csrf = self.client.get_cookie('mu_login').value
        response = self.client.post('/login', data={'csrf': csrf, 'password': 'wrong'}, headers={'Accept': 'application/json'})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json, {'error': 'Invalid credentials'})

    def test_json_expired_form_keeps_original_error(self):
        response = self.client.post('/login', data={'password': 'fixture'}, headers={'Accept': 'application/json'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json, {'error': 'Invalid CSRF token'})

    def test_favicon_alias_serves_local_svg_without_login(self):
        response = self.client.get('/favicon.ico')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'image/svg+xml')
        self.assertIn(b'<svg', response.data)
        self.assertIn("default-src 'self'", response.headers['Content-Security-Policy'])
        response.close()
