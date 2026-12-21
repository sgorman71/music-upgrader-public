"""Settings authorization, validation and credential presentation."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext
from werkzeug.security import generate_password_hash
from music_upgrader.workflow import Service
from music_upgrader.web import create_app
from music_upgrader.settings import SettingsStore, DEFAULTS
from music_upgrader.authentication import PasswordStore

class SettingsUiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.service = Service(root/'workflow.sqlite')
        self.store = SettingsStore(self.service, root/'connections.json', dict(lidarr_url='http://lidarr:8686', tidarr_url='http://tidarr:8484', lidarr_api_key='private-lidarr-key', tidarr_api_key='private-tidarr-key'))
        password_hash = generate_password_hash('fixture-password')
        self.calls = []
        configuration = SimpleNamespace(register_planning=lambda p: None, read=nullcontext, save=lambda v: self.calls.append(('save',v)), test=lambda s,v: self.calls.append((s,v)))
        self.client = create_app(self.service,'session',password_hash,'cli-token',password_store=PasswordStore(root/'password',password_hash),settings_store=self.store,configuration=configuration).test_client()
        self.client.get('/login')
        self.client.post('/login',data={'csrf':self.client.get_cookie('mu_login').value,'password':'fixture-password'})
        self.csrf = self.client.get('/api/v1/session').json['csrf']

    def test_page_and_key_redaction(self):
        page = self.client.get('/settings')
        self.assertEqual(page.status_code,200)
        self.assertEqual(page.text.count('<h2>Settings</h2>'),1)
        self.assertNotIn('>Settings</h3>',page.text)
        for text in ('Tidal Discovery','Configuration','Accounts','Stay logged in for','30 days','Test Lidarr connection','Test Tidarr connection'):
            self.assertIn(text,page.text)
        for text in ('private-lidarr-key','private-tidarr-key','Return to library','>Account</a>'):
            self.assertNotIn(text,page.text)
        self.assertEqual(self.client.get('/account/password').location,'/settings#account')

    def test_csrf_required_even_with_bearer(self):
        response=self.client.post('/settings/session',headers={'Authorization':'Bearer cli-token'},data={'login_duration':604800})
        self.assertEqual(response.status_code,403)
        self.assertEqual(self.store.login_duration(),3600)
        self.client.post('/logout',data={'csrf':self.csrf})
        self.assertEqual(self.client.get('/settings',headers={'Authorization':'Bearer cli-token'}).status_code,403)

    def test_preferences_validation_and_cooldown_preservation(self):
        with self.service.connect() as db:
            db.execute('UPDATE catalog_control SET blocked_until=9999999999999')
        values=dict(DEFAULTS,albums_per_batch=20,csrf=self.csrf)
        self.assertEqual(self.client.post('/settings/discovery',data=values).status_code,200)
        self.assertEqual(self.store.discovery()['albums_per_batch'],20)
        values.update(wait_min_minutes=100,wait_max_minutes=2)
        self.assertEqual(self.client.post('/settings/discovery',data=values).status_code,400)
        self.assertEqual(self.store.discovery()['wait_min_minutes'],45)
        self.assertEqual(self.client.post('/settings/session',data={'csrf':self.csrf,'login_duration':604800}).status_code,200)
        self.assertEqual(self.store.login_duration(),604800)
        self.assertEqual(self.client.post('/settings/session',data={'csrf':self.csrf,'login_duration':0}).status_code,400)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT blocked_until FROM catalog_control').fetchone()[0],9999999999999)

    def test_config_and_test_actions(self):
        values=dict(csrf=self.csrf,lidarr_url='http://lidarr:8686',tidarr_url='http://tidarr:8484',clear_tidarr_api_key='on')
        self.assertEqual(self.client.post('/settings/config',data=values).status_code,200)
        self.assertTrue(self.calls[0][1]['clear_tidarr_api_key'])
        self.assertEqual(self.calls[0][1]['lidarr_api_key'],'')
        self.assertEqual(self.client.post('/settings/test-tidarr',data=values).status_code,200)
        self.assertEqual(self.calls[-1][0],'tidarr')
