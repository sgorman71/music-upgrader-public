import tempfile
import unittest
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService, PlanningError
from music_upgrader.acquisition import AcquisitionService
from m4_fixtures import MetadataFixture

class AcquisitionTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.service=Service(Path(self.temp.name)/'workflow.sqlite')
  self.planning=PlanningService(self.service,MetadataFixture())
  self.plan=self.planning.create_plan([1])
  preview=self.planning.preview_edition(self.plan['id'],1,11)
  self.planning.confirm_edition(self.plan['id'],1,preview['snapshot_id'],preview['revision'],'same_edition')
 def test_known_lossy_legacy_confirmation_cannot_authorize_download(self):
  import json
  for quality in ('HIGH','LOW'):
   with self.subTest(quality=quality):
    with self.service.connect() as db:
     row=db.execute("SELECT * FROM review_snapshots WHERE source='tidal' ORDER BY rowid DESC LIMIT 1").fetchone()
     data=json.loads(row['canonical_json']);data['catalog_quality']=quality
     db.execute('UPDATE review_snapshots SET canonical_json=? WHERE id=?',(json.dumps(data),row['id']))
    a=AcquisitionService(self.service,self.planning)
    self.assertEqual(a.status(self.plan['id'])['summary']['ready'],0)
    self.assertEqual(self.planning.plan(self.plan['id'])['albums'][0]['lossless_availability'],'unavailable')
    with self.assertRaisesRegex(PlanningError,'Lossless unavailable'):a.start(self.plan['id'])
    with self.service.connect() as db:
     self.assertEqual(db.execute('SELECT count(*) FROM download_authorizations').fetchone()[0],0)
     self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0],0)

 def test_disabled_worker_cannot_authorize(self):
  a=AcquisitionService(self.service,self.planning)
  self.assertFalse(a.readiness()['ready'])
  with self.assertRaises(PlanningError):a.start(self.plan['id'])
  with self.service.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM download_authorizations').fetchone()[0],0)
 def test_ambiguous_submission_retains_claim_and_never_retries(self):
  class Worker:
   local_test_worker=True
   calls=0
   def readiness(self):return {'ready':True,'reasons':[]}
   def submit(self,payload):self.calls+=1;raise TimeoutError()
  worker=Worker();worker.workspace=Path(self.temp.name)/'worker';worker.workspace.mkdir();worker.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(worker.workspace)]};a=AcquisitionService(self.service,self.planning,worker)
  a.start(self.plan['id'],'start');a.start(self.plan['id'],'start');a.step();a.step()
  self.assertEqual(worker.calls,1)
  self.assertEqual(a.status(self.plan['id'])['state'],'needs_reconciliation')
  with self.service.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM workflow_claims').fetchone()[0],1)
 def test_restart_preserves_unknown_submission_hold(self):
  class Worker:
   local_test_worker=True
   def readiness(self):return {'ready':True}
   def submit(self,payload):return {'id':'worker-one'}
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir();w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]}
  a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id']);a.step()
  restarted=AcquisitionService(self.service,self.planning,Worker())
  self.assertEqual(restarted.status(self.plan['id'])['state'],'needs_reconciliation')
 def test_pause_does_not_start_worker(self):
  class Worker:
   local_test_worker=True
   calls=0
   def readiness(self):return {'ready':True}
   def submit(self,payload):self.calls+=1;return {'id':'worker-one'}
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir();w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]};a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id']);a.pause(self.plan['id']);a.step();self.assertEqual(w.calls,0)

 def test_complete_capture_and_verified_cleanup(self):
  import wave
  from unittest.mock import patch
  workspace=Path(self.temp.name)/'worker';workspace.mkdir()
  with wave.open(str(workspace/'one.wav'),'wb') as f:
   f.setnchannels(2);f.setsampwidth(2);f.setframerate(44100);f.writeframes(b'\0'*400)
  expected=self.planning.plan(self.plan['id'])['albums'][0]['confirmation']['tidal']['tracks'][0]['id']
  class Worker:
   local_test_worker=True
   def readiness(self):return {'ready':True}
   def submit(self,payload):return {'id':'job-one'}
   def observe(self,identity):return {'state':'complete','writer_complete':True,'workspace':str(workspace),'tracks':[{'relative_path':'one.wav','provider_track_id':expected}],'policy_evidence':{'stereo':True,'no_atmos':True}}
  worker=Worker();worker.workspace=workspace;worker.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(workspace)]}
  a=AcquisitionService(self.service,self.planning,worker);a.start(self.plan['id']);a.step();a.step()
  self.assertEqual(a.status(self.plan['id'])['state'],'complete')
  self.assertEqual(list(workspace.iterdir()),[])
  with self.service.connect() as db:
   self.assertEqual(db.execute('SELECT count(*) FROM artifacts').fetchone()[0],1)
   self.assertEqual(db.execute('SELECT count(*) FROM workflow_claims').fetchone()[0],0)
 def test_unbounded_worker_is_not_ready(self):
  class Worker:
   local_test_worker=True
   def readiness(self):return {'ready':True}
  self.assertFalse(AcquisitionService(self.service,self.planning,Worker()).readiness()['ready'])
 def test_changed_source_holds_without_submission_or_claim(self):
  class Worker:
   local_test_worker=True
   calls=0
   def submit(self,payload):self.calls+=1;return {'id':'job'}
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir()
  w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]}
  a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id'])
  self.planning.metadata.library_changed=True;a.step()
  self.assertEqual(w.calls,0)
  self.assertEqual(a.status(self.plan['id'])['jobs'][0]['state'],'held')
  with self.service.connect() as db:
   self.assertEqual(db.execute('SELECT count(*) FROM workflow_claims').fetchone()[0],0)
   self.assertEqual(db.execute("SELECT count(*) FROM storage_reservations WHERE state='reserved'").fetchone()[0],0)
 def test_quiesced_empty_failure_releases_claim(self):
  class Worker:
   local_test_worker=True
   def submit(self,payload):return {'id':'job'}
   def observe(self,identity):return {'state':'failed','writer_complete':True,'workspace':str(self.workspace),'tracks':[]}
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir()
  w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]}
  a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id']);a.step();a.step()
  self.assertEqual(a.status(self.plan['id'])['jobs'][0]['state'],'held')
  with self.service.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM workflow_claims').fetchone()[0],0)
 def test_storage_headroom_pauses_with_visible_reason(self):
  from unittest.mock import patch
  class Worker:
   local_test_worker=True
   def submit(self,payload):raise AssertionError('must not submit')
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir()
  w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]}
  a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id'])
  with patch('music_upgrader.acquisition.storage_usage',return_value=20*1024**3):a.step()
  status=a.status(self.plan['id']);self.assertEqual(status['state'],'paused');self.assertIn('headroom',status['jobs'][0]['reason'])
 def test_attempt_limit_retains_workspace_and_claim(self):
  class Worker:
   local_test_worker=True
   def submit(self,payload):return {'id':'job'}
   def observe(self,identity):return {'state':'complete','writer_complete':True,'workspace':str(self.workspace),'tracks':[]}
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir()
  w.readiness=lambda:{'ready':True,'max_attempt_bytes':10,'budget_roots':[str(w.workspace)]}
  a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id']);a.step()
  (w.workspace/'oversize').write_bytes(b'x'*11);a.step()
  self.assertEqual(a.status(self.plan['id'])['state'],'needs_reconciliation')
  self.assertTrue((w.workspace/'oversize').exists())
 def test_empty_failed_album_continues_next_album(self):
  p=self.planning.create_plan([1,2])
  for aid in (1,2):
   preview=self.planning.preview_edition(p['id'],aid,11)
   self.planning.confirm_edition(p['id'],aid,preview['snapshot_id'],preview['revision'],'same_edition')
  class Worker:
   local_test_worker=True
   calls=0
   def submit(self,payload):self.calls+=1;return {'id':'job'+str(self.calls)}
   def observe(self,identity):return {'state':'failed','writer_complete':True,'workspace':str(self.workspace),'tracks':[]}
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir()
  w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]}
  a=AcquisitionService(self.service,self.planning,w);a.start(p['id']);a.step();a.step()
  self.assertEqual(w.calls,2);self.assertEqual(a.status(p['id'])['jobs'][0]['state'],'held')
 def test_ack_failure_preserves_capture_workspace_and_claim(self):
  import wave
  workspace=Path(self.temp.name)/'worker';workspace.mkdir()
  with wave.open(str(workspace/'one.wav'),'wb') as f:
   f.setnchannels(2);f.setsampwidth(2);f.setframerate(44100);f.writeframes(b'\0'*400)
  expected=self.planning.plan(self.plan['id'])['albums'][0]['confirmation']['tidal']['tracks'][0]['id']
  class Worker:
   local_test_worker=True
   def submit(self,payload):return {'id':'job'}
   def observe(self,identity):return {'state':'complete','writer_complete':True,'workspace':str(workspace),'tracks':[{'relative_path':'one.wav','provider_track_id':expected}],'policy_evidence':{'stereo':True,'no_atmos':True}}
   def acknowledge(self,identity,artifact):raise TimeoutError()
  w=Worker();w.workspace=workspace;w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(workspace)],'external_used_bytes':100}
  a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id']);a.step();a.step()
  self.assertEqual(a.status(self.plan['id'])['state'],'needs_reconciliation');self.assertTrue((workspace/'one.wav').exists())
  with self.service.connect() as db:
   self.assertEqual(db.execute('SELECT count(*) FROM artifacts').fetchone()[0],1)
   self.assertEqual(db.execute('SELECT count(*) FROM workflow_claims').fetchone()[0],1)
 def test_active_failure_is_polled_when_worker_not_ready(self):
  class Worker:
   local_test_worker=True
   ready=True
   def submit(self,payload):self.ready=False;return {'id':'job'}
   def observe(self,identity):return {'state':'failed','writer_complete':True,'workspace':str(self.workspace),'tracks':[]}
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir()
  w.readiness=lambda:{'ready':w.ready,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]}
  a=AcquisitionService(self.service,self.planning,w);a.start(self.plan['id']);a.step();a.step()
  self.assertEqual(a.status(self.plan['id'])['jobs'][0]['state'],'held')
 def test_real_trial_gate_requires_explicit_single_album_test_scope(self):
  class Worker:
   local_test_worker=True
  w=Worker();w.workspace=Path(self.temp.name)/'worker';w.workspace.mkdir()
  w.readiness=lambda:{'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)],'single_album_only':True}
  a=AcquisitionService(self.service,self.planning,w)
  with self.assertRaisesRegex(PlanningError,'single-album Test run'):a.start(self.plan['id'])
  test=self.planning.create_plan([1],test_run=True)
  preview=self.planning.preview_edition(test['id'],1,11)
  self.planning.confirm_edition(test['id'],1,preview['snapshot_id'],preview['revision'],'same_edition')
  self.assertEqual(a.start(test['id'])['state'],'queued')


 def test_shared_staging_restart_resumes_known_job_without_submit(self):
  class Worker:
   shared_staging=True
   calls=0
   def readiness(self):return {'ready':True,'budget_roots':[str(self.workspace)]}
   def submit(self,payload):self.calls+=1;return {'id':'tidarr-one'}
   def observe(self,identity):return {'state':'running'}
  worker=Worker();worker.workspace=Path(self.temp.name)/'staging';worker.workspace.mkdir()
  a=AcquisitionService(self.service,self.planning,worker);a.start(self.plan['id']);a.step()
  restarted=AcquisitionService(self.service,self.planning,worker);restarted.step()
  self.assertEqual(worker.calls,1)
  self.assertEqual(restarted.status(self.plan['id'])['jobs'][0]['state'],'downloading')

 def test_shared_staging_budget_excludes_unrelated_files(self):
  class Worker:
   shared_staging=True
   def readiness(self):return {'ready':True,'budget_roots':[str(self.workspace)]}
  worker=Worker();worker.workspace=Path(self.temp.name)/'staging';worker.workspace.mkdir()
  (worker.workspace/'unrelated.flac').write_bytes(b'not ours')
  a=AcquisitionService(self.service,self.planning,worker)
  self.assertEqual(a._candidate_usage([worker.workspace]),0)

 def test_shared_temp_files_count_and_uncertain_submission_can_be_found(self):
  class Worker:
   shared_staging=True
   calls=0
   def readiness(self):return {'ready':True,'budget_roots':[str(self.workspace)]}
   def submit(self,payload):
    self.calls+=1;self.identity=payload['attempt_id'];raise TimeoutError()
   def observe(self,identity):
    assert identity==self.identity
    return {'state':'running','progress':{'current':1,'total':7}}
   def tracked_usage_bytes(self,identifiers):return 123 if getattr(self,'identity',None) in identifiers else 0
  worker=Worker();worker.workspace=Path(self.temp.name)/'staging';worker.workspace.mkdir()
  a=AcquisitionService(self.service,self.planning,worker);a.start(self.plan['id']);a.step()
  self.assertEqual(a.status(self.plan['id'])['state'],'needs_reconciliation')
  self.assertEqual(a._candidate_usage([worker.workspace]),123)
  a.reconcile(self.plan['id']);a.step()
  state=a.status(self.plan['id'])
  self.assertEqual(state['state'],'running')
  self.assertEqual(state['jobs'][0]['progress'],{'current':1,'total':7})
  self.assertEqual(worker.calls,1)

 def test_completed_plan_can_start_new_unattempted_album_only(self):
  class Worker:
   shared_staging=True
   calls=0
   def readiness(self):return {'ready':True,'budget_roots':[str(self.workspace)]}
   def submit(self,payload):self.calls+=1;return {'id':'tidarr-'+str(self.calls)}
   def observe(self,identifier):return {'state':'running'}
  worker=Worker();worker.workspace=Path(self.temp.name)/'staging';worker.workspace.mkdir()
  acquisition=AcquisitionService(self.service,self.planning,worker);acquisition.start(self.plan['id']);acquisition.step()
  with self.service.connect() as db:
   db.execute("UPDATE download_jobs SET state='held'")
   db.execute("UPDATE download_authorizations SET state='complete'")
   db.execute('DELETE FROM workflow_claims')
   db.execute("UPDATE run_albums SET state='review_required' WHERE album_id=1")
  plan=self.planning.plan(self.plan['id']);self.planning.edit_plan(plan['id'],plan['revision'],add_ids=[2])
  preview=self.planning.preview_edition(plan['id'],2,12)
  self.planning.confirm_edition(plan['id'],2,preview['snapshot_id'],preview['revision'],'same_edition')
  acquisition.start(plan['id']);acquisition.step()
  self.assertEqual(worker.calls,2)
  self.assertEqual([j['album_id'] for j in acquisition.status(plan['id'])['jobs']],[1,2])
