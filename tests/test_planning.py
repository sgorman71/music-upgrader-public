import copy
from pathlib import Path
import tempfile
import unittest

from m4_fixtures import MetadataFixture
from music_upgrader.planning import PlanningService, PlanningError
from music_upgrader.adapters import AdapterError
from music_upgrader.workflow import Service, WorkflowError


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'workflow.sqlite'
        self.service = Service(self.path); self.metadata = MetadataFixture()
        self.planning = PlanningService(self.service, self.metadata)

    def plan(self, ids=None):
        return self.planning.create_plan(ids or [1])

    def preview(self, plan, aid=1, tid=11):
        return self.planning.preview_edition(plan['id'], aid, tid)

    def confirm(self, plan, preview, **kwargs):
        return self.planning.confirm_edition(plan['id'], 1, preview['snapshot_id'], preview['revision'], kwargs.pop('intent', 'same_edition'), **kwargs)

    def test_lossy_catalog_blocks_confirmation_and_unknown_is_separate(self):
        from music_upgrader.planning import lossless_availability
        self.assertEqual(lossless_availability({'catalog_quality':'HIGH'}),'unavailable')
        self.assertEqual(lossless_availability({'catalog_quality':'LOSSLESS','tracks':[{'catalog_quality':'LOW'}]}),'unavailable')
        self.assertEqual(lossless_availability({'catalog_quality':'LOSSLESS'}),'available')
        self.assertEqual(lossless_availability({'catalog_quality':'unexpected'}),'unknown')
        plan=self.plan()
        original=self.metadata.tidal_snapshot
        def lossy(*args,**kwargs):
            result=original(*args,**kwargs);result['catalog_quality']='HIGH';return result
        self.metadata.tidal_snapshot=lossy
        preview=self.preview(plan)
        self.assertIn('Lossless unavailable for this edition',preview['comparison']['issues'])
        result=self.confirm(plan,preview)
        self.assertEqual(result['albums'][0]['state'],'review_required')

    def test_persistent_selection_scope_and_cas(self):
        d = self.planning.new_draft()
        d = self.planning.update_draft(d['id'], 0, add_ids=[1], test_run=True)
        with self.assertRaises(PlanningError): self.planning.update_draft(d['id'], d['revision'], add_ids=[2])
        with self.assertRaises(PlanningError): self.planning.update_draft(d['id'], 0, remove_ids=[1])
        other = PlanningService(Service(self.path), self.metadata)
        self.assertEqual(other.draft(d['id']), d)
        d = other.update_draft(d['id'], d['revision'], add_ids=[2], test_run=False)
        self.assertEqual([a['id'] for a in d['selection']], [1, 2])
        with self.assertRaises(PlanningError): other.update_draft(d['id'], d['revision'], test_run=True)
        p = other.finalize_draft(d['id'], d['revision'], 'finalize')
        self.assertEqual(other.finalize_draft(d['id'], d['revision'], 'finalize')['id'], p['id'])
        with self.assertRaises(PlanningError): other.update_draft(d['id'], other.draft(d['id'])['revision'], remove_ids=[1])

    def test_finalized_draft_cannot_replay_another_payload_key(self):
        d = self.planning.new_draft(); d = self.planning.update_draft(d['id'], 0, add_ids=[1])
        self.planning.finalize_draft(d['id'], d['revision'], 'first')
        self.planning.create_plan([2], idempotency_key='second')
        with self.assertRaises(PlanningError): self.planning.finalize_draft(d['id'], d['revision'], 'second')

    def test_plan_idempotency_is_payload_bound(self):
        p = self.planning.create_plan([1], True, 'create')
        self.assertEqual(self.planning.create_plan([1], True, 'create')['id'], p['id'])
        with self.assertRaises(PlanningError): self.planning.create_plan([2], True, 'create')
        with self.assertRaises(PlanningError): self.planning.create_plan([1, 2], True)

    def test_confirmation_is_durable_and_immutable(self):
        p = self.plan(); preview = self.preview(p)
        confirmed = self.confirm(p, preview, idempotency_key='confirm')
        self.assertEqual(confirmed['confirmed_count'], 1)
        self.assertEqual(self.confirm(p, preview, idempotency_key='confirm'), confirmed)
        with self.assertRaises(PlanningError): self.confirm(p, preview, idempotency_key='confirm', reason='changed')
        next_preview = self.preview(p, tid=12)
        reviewed = self.confirm(p, next_preview, intent='different_release', reason='Intentional alternate', idempotency_key='review')
        self.assertEqual(reviewed['review_required_count'], 1)
        self.assertEqual(reviewed['albums'][0]['confirmation_revision'], 2)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM edition_confirmations').fetchone()[0], 2)
        restarted = PlanningService(Service(self.path), self.metadata)
        self.assertEqual(restarted.plan(p['id']), reviewed)

    def test_snapshot_target_source_and_revision_binding(self):
        p = self.plan(); other = self.plan(); preview = self.preview(p)
        for invalid in (None, {}, [], 1, '', 'x' * 101):
            with self.assertRaises(PlanningError):
                self.planning.confirm_edition(p['id'], 1, invalid, 0, 'same_edition')
        with self.assertRaises(PlanningError): self.confirm(other, preview)
        wrong_source = dict(preview, snapshot_id=preview['library_snapshot_id'])
        with self.assertRaises(PlanningError): self.confirm(p, wrong_source)
        self.confirm(p, preview)
        with self.assertRaises(PlanningError): self.confirm(p, preview)
        with self.assertRaises(PlanningError): self.planning.preview_edition(p['id'], 999, 11)

    def test_explicit_and_release_differences_require_review(self):
        library = self.metadata.library_snapshot(1)
        tidal = self.metadata.tidal_snapshot(11)
        tidal['version'] = 'Remastered'
        tidal['tracks'][0]['explicit'] = True
        library['tracks'][0]['explicit'] = False
        comparison = self.planning.compare(library, tidal)
        self.assertTrue(comparison['requires_review'])
        self.assertTrue(any('release/version' in issue for issue in comparison['issues']))
        self.assertTrue(any('explicit/clean' in issue for issue in comparison['issues']))

    def test_changed_source_marks_stale_without_overwriting_history(self):
        p = self.plan(); preview = self.preview(p); self.confirm(p, preview)
        preview = self.preview(p); self.metadata.library_changed = True
        with self.assertRaises(PlanningError): self.confirm(p, preview)
        state = self.planning.plan(p['id'])['albums'][0]
        self.assertTrue(state['confirmation_stale']); self.assertIsNotNone(state['confirmation'])
        with self.service.connect() as db: self.assertEqual(db.execute('SELECT count(*) FROM edition_confirmations').fetchone()[0], 1)

    def test_source_failure_and_country_change_preserve_evidence(self):
        p = self.plan(); preview = self.preview(p); self.confirm(p, preview)
        preview = self.preview(p); self.metadata.unavailable = True
        with self.assertRaises(AdapterError): self.confirm(p, preview)
        self.assertEqual(self.planning.plan(p['id'])['confirmed_count'], 1)
        self.metadata.unavailable = False; self.metadata.country = 'GB'
        self.assertTrue(self.planning.plan(p['id'])['albums'][0]['confirmation_stale'])
        with self.assertRaises(PlanningError): self.confirm(p, preview)

    def test_source_refresh_does_not_hold_sql_writer(self):
        p = self.plan(); preview = self.preview(p)
        def write():
            with self.service.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("INSERT INTO workflow_events(entity_id,event_type,details_json,created_at) VALUES('test','source_probe','{}',1)")
        self.metadata.on_refresh = write
        self.confirm(p, preview)

    def test_legacy_calls_have_zero_metadata_plan_acquisition_side_effects(self):
        p = self.plan(); self.confirm(p, self.preview(p))
        before = sorted(str(x) for x in self.service.storage.rglob('*'))
        with self.assertRaises(WorkflowError): self.service.execute_next(p['id'])
        fixture = dict(simulation=True, provider_album_id='fake', region='US', tracks=[1], baseline={'fixture': True})
        with self.assertRaises(WorkflowError): self.service.confirm_edition(p['id'], 1, fixture)
        for table in ('acquisition_attempts', 'external_operations', 'workflow_claims', 'artifacts', 'verification_runs'):
            with self.service.connect() as db: self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0], 0)
        self.assertEqual(before, sorted(str(x) for x in self.service.storage.rglob('*')))

    def test_artifact_hold_does_not_pause_metadata_plan(self):
        p = self.plan(); (self.service.artifact_root / 'unknown.partial').mkdir()
        restarted = Service(self.path); self.assertTrue(restarted.integrity_hold)
        self.assertEqual(PlanningService(restarted, self.metadata).plan(p['id'])['state'], 'planned')
