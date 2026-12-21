import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from music_upgrader.authentication import SessionStore
from music_upgrader.workflow import Service
from music_upgrader.web import create_app
from music_upgrader.settings import SettingsStore
from werkzeug.security import generate_password_hash


class PersistentSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.service = Service(Path(temp.name)/'state.sqlite')
        self.settings = SettingsStore(self.service)

    def test_store_hashes_tokens_and_never_resurrects_revoked_session(self):
        store = SessionStore(self.service)
        store['private-token'] = dict(csrf='csrf', expires=time.time()+100)
        with self.service.connect() as db:
            row=db.execute('SELECT * FROM browser_sessions').fetchone()
        self.assertNotIn('private-token', str(tuple(row)))
        item=store.get('private-token');store.clear();store.save_existing('private-token',item)
        self.assertIsNone(store.get('private-token'))

    def test_duration_restart_absolute_expiry_and_logout(self):
        self.settings.save_login_duration(604800)
        password=generate_password_hash('fixture-password')
        def app():return create_app(self.service,'secret',password,'token',settings_store=self.settings)
        client=app().test_client();client.get('/login')
        csrf=client.get_cookie('mu_login').value
        response=client.post('/login',data={'csrf':csrf,'password':'fixture-password'})
        self.assertIn('Max-Age=604800',response.headers.get('Set-Cookie'))
        token=client.get_cookie('mu_session').value
        item=SessionStore(self.service).get(token);expires=item['expires']
        restarted=app().test_client();restarted.set_cookie('mu_session',token)
        self.assertEqual(restarted.get('/api/v1/session').status_code,200)
        self.assertEqual(SessionStore(self.service).get(token)['expires'],expires)
        restarted.post('/logout',data={'csrf':item['csrf']})
        self.assertIsNone(SessionStore(self.service).get(token))
        SessionStore(self.service)[token]=item
        with patch('music_upgrader.web.time.time',return_value=expires+1):
            self.assertEqual(restarted.get('/api/v1/session').status_code,401)

    def test_capacity_prunes_expired_sessions_before_login(self):
        store=SessionStore(self.service)
        for index in range(256):
            store[str(index)]=dict(csrf='csrf',expires=time.time()-1)
        client=create_app(self.service,'secret',generate_password_hash('fixture-password'),'token',settings_store=self.settings).test_client()
        client.get('/login');csrf=client.get_cookie('mu_login').value
        self.assertEqual(client.post('/login',data={'csrf':csrf,'password':'fixture-password'}).status_code,302)
        self.assertEqual(len(store),1)
        for index in range(255):
            store[str(index)]=dict(csrf='csrf',expires=time.time()+100)
        client.get('/login');csrf=client.get_cookie('mu_login').value
        self.assertEqual(client.post('/login',data={'csrf':csrf,'password':'fixture-password'}).status_code,429)

    def test_password_change_revokes_sessions_from_other_app_instances(self):
        from music_upgrader.authentication import PasswordStore
        from werkzeug.security import generate_password_hash
        password=generate_password_hash('fixture-password')
        with tempfile.TemporaryDirectory() as root:
            store=PasswordStore(Path(root)/'admin-hash',password)
            self._check_password_revocation(store,password)

    def _check_password_revocation(self,store,password):
        def app():return create_app(self.service,'secret',password,'token',settings_store=self.settings,password_store=store)
        first,second=app().test_client(),app().test_client()
        for client in (first,second):
            client.get('/login');csrf=client.get_cookie('mu_login').value
            self.assertEqual(client.post('/login',data={'csrf':csrf,'password':'fixture-password'}).status_code,302)
        csrf=first.get('/api/v1/session').json['csrf']
        response=first.post('/account/password',data={'csrf':csrf,'current_password':'fixture-password','new_password':'new-password','confirm_password':'new-password'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(second.get('/api/v1/session').status_code,401)
        self.assertEqual(len(SessionStore(self.service)),0)
