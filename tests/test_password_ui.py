import tempfile
import unittest
from pathlib import Path
from werkzeug.security import generate_password_hash
from music_upgrader.authentication import PasswordStore
from music_upgrader.workflow import Service
from music_upgrader.web import create_app

class PasswordUiTests(unittest.TestCase):
 def setUp(self):
  temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
  self.root=Path(temporary.name);self.initial=generate_password_hash('old-password')
  self.store=PasswordStore(self.root/'admin-password-hash',self.initial)
  self.service=Service(self.root/'db.sqlite')
  self.app=create_app(self.service,'session',self.initial,'token',password_store=self.store)
  self.client=self.app.test_client()
 def login(self,client,password):
  client.get('/login');csrf=client.get_cookie('mu_login').value
  return client.post('/login',data={'csrf':csrf,'password':password})
 def test_change_invalidates_all_sessions_and_survives_restart(self):
  other=self.app.test_client();self.login(other,'old-password');self.login(self.client,'old-password')
  csrf=self.client.get('/api/v1/session').json['csrf']
  response=self.client.post('/account/password',data={'csrf':csrf,'current_password':'old-password','new_password':'new-password','confirm_password':'new-password'})
  self.assertEqual(response.location,'/login?password_changed=1')
  self.assertEqual(other.get('/account/password').location,'/login')
  self.assertEqual(self.login(self.client,'old-password').status_code,401)
  self.assertEqual(self.login(self.client,'new-password').status_code,302)
  restarted=create_app(self.service,'session',self.initial,'token',password_store=PasswordStore(self.root/'admin-password-hash',self.initial)).test_client()
  self.assertEqual(self.login(restarted,'new-password').status_code,302)
 def test_requires_browser_session_csrf_and_current_password(self):
  self.assertEqual(self.client.get('/account/password',headers={'Authorization':'Bearer token'}).status_code,403)
  self.login(self.client,'old-password')
  self.assertEqual(self.client.post('/account/password',data={}).status_code,403)
  csrf=self.client.get('/api/v1/session').json['csrf']
  result=self.client.post('/account/password',data={'csrf':csrf,'current_password':'wrong','new_password':'new-password','confirm_password':'new-password'})
  self.assertEqual(result.status_code,400);self.assertIn('Current password is incorrect',result.text)
  self.assertFalse((self.root/'admin-password-hash').exists())

 def test_bearer_does_not_bypass_password_csrf(self):
  self.login(self.client,'old-password')
  result=self.client.post('/account/password',headers={'Authorization':'Bearer token'},data={'current_password':'old-password','new_password':'new-password','confirm_password':'new-password'})
  self.assertEqual(result.status_code,403)
  self.assertFalse((self.root/'admin-password-hash').exists())
 def test_wrong_current_password_uses_login_attempt_budget(self):
  self.login(self.client,'old-password');csrf=self.client.get('/api/v1/session').json['csrf']
  for _ in range(5):
   result=self.client.post('/account/password',data={'csrf':csrf,'current_password':'wrong','new_password':'new-password','confirm_password':'new-password'})
   self.assertEqual(result.status_code,400)
  result=self.client.post('/account/password',data={'csrf':csrf,'current_password':'old-password','new_password':'new-password','confirm_password':'new-password'})
  self.assertEqual(result.status_code,429)
  self.assertEqual(self.login(self.client,'old-password').status_code,429)
 def test_mismatched_new_passwords_do_not_consume_budget(self):
  self.login(self.client,'old-password');csrf=self.client.get('/api/v1/session').json['csrf']
  for _ in range(6):
   result=self.client.post('/account/password',data={'csrf':csrf,'current_password':'old-password','new_password':'new-password','confirm_password':'mismatch'})
   self.assertEqual(result.status_code,400)
  result=self.client.post('/account/password',data={'csrf':csrf,'current_password':'old-password','new_password':'new-password','confirm_password':'new-password'})
  self.assertEqual(result.status_code,302)
