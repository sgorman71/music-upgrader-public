"""Review actions use fake Lidarr and temporary files; no production requests."""
import json
import unittest
from werkzeug.security import generate_password_hash
from music_upgrader.web import create_app, quality_summary
from music_upgrader.acquisition import AcquisitionService

class ImportUiTests(unittest.TestCase):
    def setUp(self):
        from test_imports import WorkflowTests as Fixture
        f=self.f=Fixture();f.setUp();self.addCleanup(f.doCleanups)
        with f.service.connect() as db:
            report=json.loads(db.execute('SELECT evidence_json FROM download_jobs WHERE id=?',(f.job,)).fetchone()[0])
            report['tracks'][0].update(disc=1,number=1,title='Track')
            db.execute('UPDATE download_jobs SET evidence_json=? WHERE id=?',(json.dumps(report),f.job))
        self.acquisition=AcquisitionService(f.service,f.planning);self.acquisition.imports=f.imports
        self.client=create_app(f.service,'secret',generate_password_hash('fixture'),'token',f.planning.metadata,self.acquisition,f.imports).test_client()
        self.auth={'Authorization':'Bearer token'};self.path='/plans/'+f.plan['id'];self.api='/api/v1'+self.path+'/downloads/'+f.job
    def test_quality_and_get_do_not_make_decisions(self):
        page=self.client.get(self.path,headers=self.auth).get_data(as_text=True)
        for text in ('16-bit','24-bit','44.1 kHz','Accept import','Reject import &amp; delete staged files'):self.assertIn(text,page)
        self.assertIn('/static/plan-actions.js', page)
        self.assertIn('data-import-action', page)
        self.assertIn('data-import-feedback', page)
        self.assertEqual(self.client.get(self.api+'/accept',headers=self.auth).status_code,405)
        self.assertIsNone(self.f.imports.status(self.f.job));self.assertEqual(self.f.client.calls,0)
    def test_explicit_accept_once_and_import_progress(self):
        self.assertEqual(self.client.post(self.api+'/accept',json={},headers=self.auth).json['state'],'importing')
        self.client.post(self.api+'/accept',json={},headers=self.auth);self.assertEqual(self.f.client.calls,1)
        self.assertNotIn('http-equiv="refresh"',self.client.get(self.path,headers=self.auth).get_data(as_text=True))
        self.acquisition.step();self.assertEqual(self.f.imports.status(self.f.job)['state'],'imported')
        self.assertFalse(self.f.audio.exists());self.assertTrue(self.f.preserved.exists())
    def test_reject_csrf_and_durable_result(self):
        self.client.get('/login');csrf=self.client.get_cookie('mu_login').value
        self.client.post('/login',data={'password':'fixture','csrf':csrf})
        action=self.path+'/downloads/'+self.f.job+'/reject'
        self.assertEqual(self.client.post(action,data={}).status_code,403)
        csrf=self.client.get('/api/v1/session').json['csrf']
        self.assertEqual(self.client.post(action,data={'csrf':csrf,'reason':'No thanks'}).status_code,302)
        result=self.f.imports.status(self.f.job);self.assertEqual(result['reason'],'No thanks');self.assertGreater(result['decided_at'],0)
        self.assertFalse(self.f.audio.exists());self.assertTrue(self.f.preserved.exists());self.assertEqual(self.f.client.calls,0)
    def test_wrong_plan_cannot_reject(self):
        self.assertEqual(self.client.post('/api/v1/plans/wrong/downloads/'+self.f.job+'/reject',json={},headers=self.auth).status_code,404)
        self.assertTrue(self.f.audio.exists())
    def test_edit_and_abandon_forms(self):
        plan=self.f.planning.create_plan([2]);path='/plans/'+plan['id']
        self.assertEqual(self.client.get(path+'/edit',headers=self.auth).status_code,200)
        response=self.client.post(path+'/edit',headers=self.auth,data={'revision':0,'title':'My plan','set_test_run':'1','test_run':'on'})
        self.assertEqual(response.status_code,302);self.assertTrue(self.f.planning.plan(plan['id'])['test_run'])
        draft=self.f.planning.new_draft();self.client.post('/selection/'+draft['id']+'/abandon',data={},headers=self.auth)
        self.assertTrue(self.f.planning.draft(draft['id'])['abandoned_at'])
    def test_mixed_summary(self):
        self.assertIn('Mixed',quality_summary([{'delivered':{'bits':24}},{'delivered':{'bits':16}}],'delivered'))
