import tempfile
import unittest
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService, PlanningError
from m4_fixtures import MetadataFixture

class PlanManagementTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.service=Service(Path(self.temporary.name)/'workflow.sqlite')
        self.planning=PlanningService(self.service,MetadataFixture())
        self.plan=self.planning.create_plan([1])
    def test_edit_preserves_confirmation_and_rejects_stale_form(self):
        preview=self.planning.preview_edition(self.plan['id'],1,11)
        before=self.planning.confirm_edition(self.plan['id'],1,preview['snapshot_id'],preview['revision'],'same_edition')
        updated=self.planning.edit_plan(self.plan['id'],0,'My upgrades',add_ids=[2])
        self.assertEqual(updated['title'],'My upgrades')
        self.assertEqual(updated['albums'][0]['confirmation']['id'],before['albums'][0]['confirmation']['id'])
        self.assertEqual(updated['albums'][1]['state'],'awaiting_confirmation')
        with self.assertRaises(PlanningError):self.planning.edit_plan(self.plan['id'],0,'stale')
    def test_remove_and_readd_keeps_evidence_history(self):
        updated=self.planning.edit_plan(self.plan['id'],0,add_ids=[2])
        updated=self.planning.edit_plan(self.plan['id'],updated['revision'],remove_ids=[1])
        self.assertEqual([x['album_id'] for x in updated['albums']],[2])
        updated=self.planning.edit_plan(self.plan['id'],updated['revision'],add_ids=[1])
        self.assertEqual({x['album_id'] for x in updated['albums']},{1,2})
    def test_test_scope_and_abandonment(self):
        with self.assertRaises(PlanningError):self.planning.edit_plan(self.plan['id'],0,add_ids=[2],test_run=True)
        abandoned=self.planning.set_lifecycle(self.plan['id'],'abandon')
        self.assertEqual(abandoned['lifecycle'],'abandoned')
        with self.assertRaises(PlanningError):self.planning.edit_plan(self.plan['id'],abandoned['revision'],'inactive')
        draft=self.planning.new_draft();self.planning.abandon_draft(draft['id'])
        self.assertIsNotNone(self.planning.draft(draft['id'])['abandoned_at'])
        with self.assertRaises(PlanningError):self.planning.update_draft(draft['id'],0,add_ids=[1])
        with self.assertRaises(PlanningError):self.planning.finalize_draft(draft['id'],0)

    def queued_plan(self):
        from music_upgrader.acquisition import AcquisitionService
        staging=Path(self.temporary.name)/'staging';staging.mkdir(exist_ok=True)
        class Worker:
            shared_staging=True
            workspace=staging
            def readiness(self):return {'ready':True,'budget_roots':[str(self.workspace)]}
        plan=self.planning.create_plan([1,2])
        for aid in (1,2):
            preview=self.planning.preview_edition(plan['id'],aid,11)
            self.planning.confirm_edition(plan['id'],aid,preview['snapshot_id'],preview['revision'],'same_edition')
        acquisition=AcquisitionService(self.service,self.planning,Worker())
        acquisition.start(plan['id'])
        return self.planning.plan(plan['id']),acquisition

    def test_abandon_releases_unstarted_work_for_another_plan(self):
        plan,acquisition=self.queued_plan()
        self.planning.set_lifecycle(plan['id'],'abandon')
        state=acquisition.status(plan['id'])
        self.assertEqual(state['state'],'complete')
        self.assertTrue(all(j['state']=='held' and not j['attempt_id'] for j in state['jobs']))
        next_plan=self.planning.create_plan([1])
        preview=self.planning.preview_edition(next_plan['id'],1,11)
        self.planning.confirm_edition(next_plan['id'],1,preview['snapshot_id'],preview['revision'],'same_edition')
        self.assertEqual(acquisition.start(next_plan['id'])['state'],'queued')

    def test_removing_queued_album_keeps_history_without_blocking_work(self):
        plan,acquisition=self.queued_plan()
        self.assertFalse(plan['albums'][0]['has_attempt'])
        edited=self.planning.edit_plan(plan['id'],plan['revision'],remove_ids=[1])
        self.assertEqual([a['album_id'] for a in edited['albums']],[2])
        jobs=acquisition.status(plan['id'])['jobs']
        self.assertEqual(next(j for j in jobs if j['album_id']==1)['state'],'held')
        self.assertEqual(next(j for j in jobs if j['album_id']==2)['state'],'queued')

    def test_lifecycle_blocks_external_work_without_partial_changes(self):
        plan,_=self.queued_plan()
        with self.service.connect() as db:
            job=db.execute('SELECT id FROM download_jobs WHERE run_id=? LIMIT 1',(plan['id'],)).fetchone()[0]
        for state in ('submitting','downloading','verifying','needs_reconciliation'):
            with self.subTest(state=state):
                with self.service.connect() as db:db.execute('UPDATE download_jobs SET state=? WHERE id=?',(state,job))
                for action in ('abandon','archive'):
                    with self.assertRaises(PlanningError):self.planning.set_lifecycle(plan['id'],action)
                self.assertEqual(self.planning.plan(plan['id'])['lifecycle'],'active')
        with self.service.connect() as db:
            db.execute("UPDATE download_jobs SET state='complete' WHERE id=?",(job,))
            db.execute("INSERT INTO import_decisions(job_id,decision,reason,decided_at,state,cleanup_state,details_json) VALUES(?,'accepted','',1,'unknown','retained','{}')",(job,))
        with self.assertRaises(PlanningError):self.planning.set_lifecycle(plan['id'],'abandon')
        self.assertEqual(self.planning.plan(plan['id'])['lifecycle'],'active')

    def test_same_lifecycle_action_is_idempotent(self):
        first=self.planning.set_lifecycle(self.plan['id'],'archive')
        second=self.planning.set_lifecycle(self.plan['id'],'archive')
        self.assertEqual(first['revision'],second['revision'])

    def test_canceled_unstarted_jobs_are_never_claimed_or_submitted(self):
        from unittest.mock import Mock
        plan,acquisition=self.queued_plan()
        acquisition.worker.submit=Mock(side_effect=AssertionError('Canceled work must never submit'))
        self.planning.set_lifecycle(plan['id'],'abandon')
        acquisition.step()
        acquisition.worker.submit.assert_not_called()
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM acquisition_attempts WHERE run_id=?',(plan['id'],)).fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM workflow_claims').fetchone()[0],0)
