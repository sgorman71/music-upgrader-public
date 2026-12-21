"""Three-album plans keep matching and batch progress distinct."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from werkzeug.security import generate_password_hash
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService, PlanningError
from music_upgrader.acquisition import AcquisitionService
from music_upgrader.web import create_app
from m4_fixtures import MetadataFixture


class PlanProgressTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = Service(Path(temp.name) / 'state.sqlite')
        self.planning = PlanningService(self.service, MetadataFixture())
        self.plan = self.planning.create_plan([1, 2, 3])
        class Worker:
            shared_staging = True
            calls = 0
            def readiness(worker): return {'ready': True, 'budget_roots': [str(worker.workspace)]}
            def submit(worker, payload): worker.calls += 1; return {'id': 'unused'}
        self.worker = Worker()
        self.worker.workspace = Path(temp.name) / 'staging'
        self.worker.workspace.mkdir()
        self.acquisition = AcquisitionService(self.service, self.planning, self.worker)
        self.client = create_app(self.service, 'secret', generate_password_hash('fixture'), 'token',
            self.planning.metadata, acquisition=self.acquisition).test_client()
        self.auth = {'Authorization': 'Bearer token'}
        self.path = '/plans/' + self.plan['id']

    def confirm(self, aid):
        preview = self.planning.preview_edition(self.plan['id'], aid, aid + 10)
        self.planning.confirm_edition(self.plan['id'], aid, preview['snapshot_id'], preview['revision'], 'same_edition')

    def test_start_waits_for_third_match_and_then_includes_all_three(self):
        self.confirm(1); self.confirm(2)
        with self.assertRaisesRegex(PlanningError, 'matching is still running'):
            self.acquisition.start(self.plan['id'])
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0], 0)
        page = self.client.get(self.path, headers=self.auth).text
        self.assertIn('Waiting for edition matching', page)
        self.confirm(3)
        status = self.acquisition.start(self.plan['id'], 'all-three')
        self.assertEqual([job['album_id'] for job in status['jobs']], [1, 2, 3])
        self.assertEqual(self.worker.calls, 0)
        # Replaying a submitted authorization remains idempotent.
        self.assertEqual(len(self.acquisition.start(self.plan['id'], 'all-three')['jobs']), 3)

    def test_legacy_partial_batch_shows_missing_album_and_only_starts_remaining(self):
        for aid in (1, 2, 3): self.confirm(aid)
        self.acquisition.start(self.plan['id'])
        with self.service.connect() as db:
            db.execute('DELETE FROM download_jobs WHERE album_id=3')
            for aid in (1, 2):
                attempt = str(uuid.uuid4())
                db.execute('INSERT INTO acquisition_attempts VALUES(?,?,?,?,?,?)',
                    (attempt, self.plan['id'], aid, 'captured', 'MAX', 1000))
                db.execute("UPDATE download_jobs SET state='complete',attempt_id=?,evidence_json=? WHERE album_id=?",
                    (attempt, json.dumps({'outcome': 'eligible', 'tracks': []}), aid))
                db.execute("UPDATE run_albums SET state='review_required' WHERE album_id=?", (aid,))
            db.execute("UPDATE download_authorizations SET state='complete'")
        status = self.acquisition.status(self.plan['id'])
        self.assertEqual(status['summary'], {'total': 3, 'verified': 2, 'ready': 1, 'matching': 0, 'needs_choice': 0, 'no_upgrade': 0})
        page = self.client.get(self.path, headers=self.auth).text
        self.assertIn('2 of 3 verified · 1 ready', page)
        self.assertIn('data-album-id="3"', page)
        self.assertIn('Not started', page)
        self.assertIn('Awaiting import decision', page)
        self.assertIn('Start remaining 1 album', page)
        self.acquisition.start(self.plan['id'], 'remaining-only')
        with self.service.connect() as db:
            self.assertEqual(db.execute("SELECT album_id FROM download_jobs WHERE state='queued'").fetchall()[0][0], 3)
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0], 3)
        self.assertEqual(self.worker.calls, 0)
