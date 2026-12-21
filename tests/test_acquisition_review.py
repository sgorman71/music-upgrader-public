"""Independent regressions for failed-writer and workspace-root boundaries."""
import tempfile
import unittest
import wave
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService, PlanningError
from music_upgrader.acquisition import AcquisitionService
from m4_fixtures import MetadataFixture

class AcquisitionReviewTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.root=Path(self.temp.name);self.service=Service(self.root/'workflow.sqlite')
  self.planning=PlanningService(self.service,MetadataFixture());self.plan=self.planning.create_plan([1])
  p=self.planning.preview_edition(self.plan['id'],1,11)
  self.planning.confirm_edition(self.plan['id'],1,p['snapshot_id'],p['revision'],'same_edition')
 def worker(self,workspace,state):
  expected=self.planning.plan(self.plan['id'])['albums'][0]['confirmation']['tidal']['tracks'][0]['id']
  class Worker:
   def readiness(self):return {'ready':True,'max_attempt_bytes':1000000,'budget_roots':[str(workspace)]}
   def submit(self,payload):return {'id':'independent-job'}
   def observe(self,identity):return {'state':state,'writer_complete':True,'workspace':str(workspace),'tracks':[{'relative_path':'one.wav','provider_track_id':expected}],'policy_evidence':{'stereo':True,'no_atmos':True}}
  w=Worker();w.workspace=workspace;return w
 def audio(self,directory):
  directory.mkdir()
  with wave.open(str(directory/'one.wav'),'wb') as f:
   f.setnchannels(2);f.setsampwidth(2);f.setframerate(44100);f.writeframes(b'\0'*400)
 def test_failed_worker_is_never_successful_download(self):
  workspace=self.root/'worker';self.audio(workspace)
  a=AcquisitionService(self.service,self.planning,self.worker(workspace,'failed'))
  a.start(self.plan['id']);a.step();a.step()
  status=a.status(self.plan['id']);job=status['jobs'][0]
  self.assertNotEqual(job['state'],'complete','A failed acquisition must remain visibly held/review-required')
 def test_symlink_workspace_root_is_held_without_cleanup(self):
  actual=self.root/'actual';self.audio(actual);link=self.root/'worker';link.symlink_to(actual,target_is_directory=True)
  a=AcquisitionService(self.service,self.planning,self.worker(link,'complete'))
  with self.assertRaises(PlanningError):a.start(self.plan['id'])
  self.assertTrue((actual/'one.wav').exists(),'A symlink-root workspace must not be captured/cleaned')
  self.assertEqual(a.status(self.plan['id'])['state'],'not_started')
