"""Deleting visible rows leaves plans and underlying evidence intact."""
import unittest
import tempfile
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService

class VisibleHistoryTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.service=Service(Path(folder.name)/'state.sqlite')
        self.planning=PlanningService(self.service,None)
        with self.service.connect() as db:
            db.execute("INSERT INTO runs(id,test_run,state,created_at,mode,lifecycle) VALUES('archived',0,'planned',123,'metadata_only','archived'),('abandoned',0,'planned',124,'metadata_only','abandoned'),('active',0,'planned',125,'metadata_only','active')")
            for run in ('archived','abandoned','active'):
                db.execute("INSERT INTO run_albums(run_id,album_id,position,state,candidate_json) VALUES(?,1,0,'awaiting_confirmation',?)",(run,'{"artist":"Artist","title":"Album"}'))
    def test_archived_no_action_and_persisted_row_deletion(self):
        rows=self.planning.visible_history()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['outcome'],'Archived with no action')
        self.planning.delete_history(rows[0]['history_id'])
        self.planning.delete_history(rows[0]['history_id'])
        self.assertEqual(PlanningService(self.service,None).visible_history(),[])
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM runs').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM run_albums').fetchone()[0],3)
    def test_archive_date_uses_recorded_event_not_plan_creation(self):
        self.assertIsNone(self.planning.visible_history()[0]['occurred_at'])
        with self.service.connect() as db:
            db.execute("INSERT INTO workflow_events(entity_id,event_type,details_json,created_at) VALUES('archived','plan_archive','{}',456)")
        self.assertEqual(self.planning.visible_history()[0]['occurred_at'],456)

    def test_removed_album_does_not_create_archived_no_action_row(self):
        with self.service.connect() as db:
            db.execute("UPDATE run_albums SET excluded=1 WHERE run_id='archived'")
        self.assertEqual(self.planning.visible_history(),[])

    def test_pending_and_abandoned_do_not_appear(self):
        self.assertEqual([row['run_id'] for row in self.planning.visible_history()],['archived'])
        with self.assertRaises(Exception):self.planning.delete_history('album:active:1')


class OperationalHistoryTests(unittest.TestCase):
    from test_imports import WorkflowTests
    setUp=WorkflowTests.setUp

    def decision(self,state):
        with self.service.connect() as db:
            db.execute('INSERT INTO import_decisions(job_id,decision,state,decided_at) VALUES(?,?,?,?)',(self.job,'rejected' if state=='rejected' else 'accepted',state,999))

    def test_imported_outcome_is_single_and_deletion_preserves_decision(self):
        self.decision('imported')
        rows=self.planning.visible_history()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['outcome'],'Imported')
        self.planning.delete_history(rows[0]['history_id'])
        self.assertEqual(self.planning.visible_history(),[])
        self.assertEqual(len(self.planning.attempt_history()),1)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM import_decisions').fetchone()[0],'imported')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM download_jobs').fetchone()[0],1)

    def test_pending_decision_stays_out_of_history(self):
        self.assertEqual(self.planning.visible_history(),[])
        self.decision('importing')
        self.assertEqual(self.planning.visible_history(),[])

    def test_abandoned_completed_rejection_retained_but_failed_attempt_hidden(self):
        self.decision('rejected')
        with self.service.connect() as db:
            db.execute("UPDATE runs SET lifecycle='abandoned'")
        self.assertEqual(self.planning.visible_history()[0]['outcome'],'Rejected')
        with self.service.connect() as db:
            db.execute('DELETE FROM import_decisions')
            db.execute("UPDATE download_jobs SET state='held'")
        self.assertEqual(self.planning.visible_history(),[])

    def test_archived_mixed_attempts_preserve_outcome_and_no_action(self):
        self.decision('rejected')
        with self.service.connect() as db:
            db.execute("UPDATE runs SET lifecycle='archived'")
            db.execute("INSERT INTO download_jobs(id,authorization_id,run_id,album_id,confirmation_id,attempt_id,state,evidence_json) SELECT 'retry-job',authorization_id,run_id,album_id,confirmation_id,attempt_id,'complete',evidence_json FROM download_jobs WHERE id=?",(self.job,))
        rows=self.planning.visible_history()
        self.assertEqual({row['outcome'] for row in rows},{'Rejected','Archived with no action'})
        no_action=next(row for row in rows if row['outcome']=='Archived with no action')
        self.planning.delete_history(no_action['history_id'])
        self.assertEqual([row['outcome'] for row in self.planning.visible_history()],['Rejected'])
        self.assertEqual(len(self.planning.attempt_history()),2)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM import_decisions').fetchone()[0],1)
