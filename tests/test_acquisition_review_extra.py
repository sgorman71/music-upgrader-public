"""Independent adversarial checks of queue boundaries."""
import tempfile
import threading
import unittest
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService, PlanningError
from music_upgrader.acquisition import AcquisitionService
from m4_fixtures import MetadataFixture

class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.service=Service(Path(self.temp.name)/'workflow.sqlite')
        self.planning=PlanningService(self.service,MetadataFixture())
        class Worker:
            calls=0
            def readiness(w):return {'ready':True,'max_attempt_bytes':100000,'budget_roots':[str(w.workspace)]}
            def submit(w,payload):w.calls+=1;raise TimeoutError('uncertain')
        self.worker=Worker();self.worker.workspace=Path(self.temp.name)/'worker';self.worker.workspace.mkdir()
        self.a=AcquisitionService(self.service,self.planning,self.worker)
    def plan(self,album):
        plan=self.planning.create_plan([album]);p=self.planning.preview_edition(plan['id'],album,11)
        self.planning.confirm_edition(plan['id'],album,p['snapshot_id'],p['revision'],'same_edition')
        return plan['id']
    def test_same_target_in_second_plan_cannot_be_authorized(self):
        first=self.plan(1);second=self.plan(1)
        self.a.start(first,'first')
        with self.assertRaises(PlanningError):self.a.start(second,'second')
        self.assertEqual(self.worker.calls,0)
    def test_global_unknown_holds_even_if_claim_missing(self):
        first=self.plan(1);second=self.plan(2)
        self.a.start(first,'first');self.a.step()
        with self.service.connect() as db:db.execute('DELETE FROM workflow_claims')
        self.a.start(second,'second');self.a.step()
        self.assertEqual(self.worker.calls,1)
        self.assertEqual(self.a.status(second)['jobs'][0]['state'],'queued')
    def test_pause_does_not_wait_for_runner_lock(self):
        plan=self.plan(1);self.a.start(plan,'first')
        done=threading.Event()
        self.a._lock.acquire()
        try:
            thread=threading.Thread(target=lambda:(self.a.pause(plan),done.set()))
            thread.start();self.assertTrue(done.wait(1),'Pause blocked behind the download runner')
        finally:self.a._lock.release()
        thread.join(2)
        self.assertEqual(self.a.status(plan)['state'],'paused')
