import tempfile
import unittest
from pathlib import Path
from werkzeug.security import generate_password_hash
from music_upgrader.web import create_app
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService
from m4_fixtures import MetadataFixture

class DownloadUiTests(unittest.TestCase):
    def test_disabled_status_auth_and_theme(self):
        with tempfile.TemporaryDirectory() as directory:
            service=Service(Path(directory)/'workflow.sqlite')
            metadata=MetadataFixture()
            plan=PlanningService(service,metadata).create_plan([1])
            client=create_app(service,'secret',generate_password_hash('fixture'),'token',metadata).test_client()
            path='/api/v1/plans/'+plan['id']+'/downloads'
            self.assertEqual(client.get(path).status_code,401)
            auth={'Authorization':'Bearer token'}
            self.assertFalse(client.get(path,headers=auth).json['readiness']['ready'])
            self.assertEqual(client.post(path+'/start',json={'unknown':True},headers=auth).status_code,400)
            self.assertNotEqual(client.post(path+'/start',json={},headers=auth).status_code,200)
            login=client.get('/login').get_data(as_text=True)
            self.assertIn('theme-choice',login)
            self.assertIn('/static/theme.js',login)
            with client.get('/static/theme.js') as response:
                script=response.get_data(as_text=True)
            self.assertIn('localStorage',script)
            with client.get('/static/app.css') as response:
                css=response.get_data(as_text=True)
            self.assertIn('prefers-color-scheme:dark',css)

    def test_report_and_bounded_refresh_are_readable(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            service=Service(Path(directory)/'workflow.sqlite');metadata=MetadataFixture()
            plan=PlanningService(service,metadata).create_plan([1])
            status={'readiness':{'ready':False,'reasons':['Held']},'state':'verifying','jobs':[{'album_id':1,'state':'complete','reason':'','report':{'requested_quality':'MAX','catalog_quality':'HI_RES_LOSSLESS','outcome':'review_required','tracks':[{'title':'A <track>','disc':1,'number':2,'outcome':'review_required','reasons':['no_comparable_increase'],'delivered':{'codec':'flac','bits':24,'sample_rate_hz':96000,'channels':2,'decode_status':'complete','fallback':'unknown'}},{}]}}]}
            app=create_app(service,'secret',generate_password_hash('fixture'),'token',metadata,acquisition=SimpleNamespace(status=lambda _:status))
            client=app.test_client();headers={'Authorization':'Bearer token'}
            page=client.get('/plans/'+plan['id'],headers=headers).get_data(as_text=True)
            for text in ('A &lt;track&gt;','96000','24 bit','MAX','HI_RES_LOSSLESS','no comparable increase','Track title unavailable','Refresh progress'):
                self.assertIn(text,page)
            status['state']='paused'
            with service.connect() as db:
                db.execute("UPDATE edition_matches SET state='needs_review' WHERE run_id=?", (plan['id'],))
            page=client.get('/plans/'+plan['id'],headers=headers).get_data(as_text=True)
            self.assertNotIn('http-equiv="refresh"',page)
