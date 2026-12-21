import tempfile
import unittest
from pathlib import Path
from music_upgrader.workflow import Service, WorkflowError


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = Service(Path(self.tmp.name) / 'workflow.sqlite')

    def candidate(self):
        return {'simulation': True, 'provider_album_id': 'fixture', 'region': 'US',
                'tracks': ['fixture-track'], 'baseline': {'fixture': True}}

    def test_test_scope_and_duplicates(self):
        for albums in ([], [1, 2], [1, 1], ['1'], [True]):
            with self.assertRaises(WorkflowError):
                self.service.create_run(albums, True)
        self.assertTrue(self.service.create_run([1], True)['test_run'])

    def test_confirm_per_album_and_continue(self):
        run = self.service.create_run([1, 2])
        with self.assertRaises(WorkflowError):
            self.service.execute_next(run['id'])
        self.service.confirm_edition(run['id'], 1, self.candidate())
        run = self.service.execute_next(run['id'])
        self.assertEqual(run['albums'][0]['state'], 'review_required')
        with self.assertRaises(WorkflowError):
            self.service.execute_next(run['id'])
        self.service.confirm_edition(run['id'], 2, self.candidate())
        run = self.service.execute_next(run['id'])
        self.assertEqual(run['state'], 'complete')
        self.assertTrue(run['albums'][1]['report']['simulation'])

    def test_restart_preserves_confirmation(self):
        run = self.service.create_run([1])
        self.service.confirm_edition(run['id'], 1, self.candidate())
        other = Service(self.service.database)
        self.assertEqual(other.get_run(run['id'])['albums'][0]['state'], 'confirmed')

    def test_real_evidence_is_rejected(self):
        run = self.service.create_run([1])
        candidate = self.candidate()
        candidate['simulation'] = False
        with self.assertRaises(WorkflowError):
            self.service.confirm_edition(run['id'], 1, candidate)

    def test_audit_is_atomic(self):
        self.service.create_run([1])
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM workflow_events').fetchone()[0], 1)

    def test_idempotency(self):
        first = self.service.create_run([1], idempotency_key='request-1')
        self.assertEqual(first['id'], self.service.create_run([1], idempotency_key='request-1')['id'])
        with self.assertRaises(WorkflowError):
            self.service.create_run([2], idempotency_key='request-1')

    def test_pause(self):
        run = self.service.create_run([1])
        self.service.confirm_edition(run['id'], 1, self.candidate())
        self.service.pause(run['id'])
        with self.assertRaises(WorkflowError):
            self.service.execute_next(run['id'])

    def test_sealed_artifact_integrity_on_restart(self):
        run = self.service.create_run([1])
        self.service.confirm_edition(run['id'], 1, self.candidate())
        run = self.service.execute_next(run['id'])
        aid = run['albums'][0]['report']['artifact_id']
        self.assertFalse(list(self.service.workspace.iterdir()))
        (self.service.artifact_root / aid / 'audio' / '001.wav').write_bytes(b'corrupt')
        restarted = Service(self.service.database)
        self.assertTrue(restarted.integrity_hold)
        new = restarted.create_run([2])
        restarted.confirm_edition(new['id'], 2, self.candidate())
        with self.assertRaises(WorkflowError):
            restarted.execute_next(new['id'])

    def test_interrupted_cleanup_holds_workspace(self):
        from unittest.mock import patch
        run = self.service.create_run([1])
        self.service.confirm_edition(run['id'], 1, self.candidate())
        with patch('music_upgrader.workflow.cleanup_workspace', side_effect=OSError('fixture')):
            with self.assertRaises(WorkflowError):
                self.service.execute_next(run['id'])
        restarted = Service(self.service.database)
        self.assertEqual(restarted.get_run(run['id'])['state'], 'paused')
        with restarted.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM workflow_claims').fetchone()[0], 1)

    def test_future_schema_refused(self):
        with self.service.connect() as db:
            db.execute('PRAGMA user_version=99')
        with self.assertRaises(RuntimeError):
            Service(self.service.database)

    def test_concurrent_idempotent_creation(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.service.create_run([1], idempotency_key='concurrent'), range(2)))
        self.assertEqual(results[0]['id'], results[1]['id'])
        self.assertEqual(len(self.service.list_runs()), 1)

    def test_orphan_artifact_pauses_acquisition(self):
        (self.service.artifact_root / 'orphan.partial').mkdir()
        restarted = Service(self.service.database)
        self.assertTrue(restarted.integrity_hold)
