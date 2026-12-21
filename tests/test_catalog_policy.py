"""Persistent source safeguards and request accounting."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from music_upgrader.workflow import Service
from music_upgrader.scheduling import CatalogPolicy
from music_upgrader.adapters import metadata_background, MetadataRateLimited, MetadataBackgroundYield

class CatalogPolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.service = Service(Path(temp.name) / 'state.sqlite')
        self.policy = CatalogPolicy(self.service)
        self.instant = 100 * 86400000
        clock = patch('music_upgrader.scheduling.now', side_effect=lambda: self.instant)
        clock.start(); self.addCleanup(clock.stop)
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_batches(id,state,created_at) VALUES('batch','running',?)", (self.instant,))
            db.execute('INSERT INTO discovery_schedule VALUES(1,0)')

    def request(self, status=200, retry=None):
        started = self.policy.before_request('album')
        self.policy.after_request('album', started, status, retry)
        return started

    def test_restart_blocks_interactive_outbound(self):
        self.request(429, '23')
        self.policy = CatalogPolicy(self.service)
        self.assertEqual(self.policy.cooldown_seconds(), 90 * 60)
        with self.assertRaises(MetadataRateLimited): self.policy.before_request('search')
        self.instant += 90 * 60000
        self.assertTrue(self.policy.can_run())
        self.request()
        self.assertEqual(self.policy.status_snapshot()['backoff_level'], 1)

    def test_backoff_increases_and_caps(self):
        for minutes in (90, 180, 360, 720, 1440, 1440):
            self.request(429, '1')
            self.assertEqual(self.policy.cooldown_seconds(), minutes * 60)
            self.instant += minutes * 60000

    def test_honor_upstream_delay_longer_than_24_hours(self):
        self.request(429, '172800')
        self.assertEqual(self.policy.cooldown_seconds(), 172800)
        self.assertEqual(self.policy.status_snapshot()['last_retry_after'], 172800)

    def test_http_date_delay(self):
        from datetime import datetime, timezone
        from email.utils import format_datetime
        date = format_datetime(datetime.fromtimestamp(self.instant/1000 + 200000, timezone.utc), usegmt=True)
        self.request(429, date)
        self.assertEqual(self.policy.cooldown_seconds(), 200000)

    def test_persistent_five_second_spacing(self):
        with metadata_background(), self.policy.batch_context('batch', 7):
            self.request()
            self.policy = CatalogPolicy(self.service)
            with self.assertRaises(MetadataBackgroundYield): self.policy.before_request('tracks')
            self.instant += 4999
            with self.assertRaises(MetadataBackgroundYield): self.policy.before_request('tracks')
            self.instant += 1
            self.request()
        self.assertEqual(self.policy.status_snapshot()['activity']['hour']['requests'], 2)

    def test_sixty_request_budget_includes_failures(self):
        with metadata_background(), self.policy.batch_context('batch', 7):
            for index in range(60):
                self.request(None if index % 2 else 200)
                self.instant += 5000
            with self.assertRaises(MetadataBackgroundYield): self.policy.before_request('album')
        with self.service.connect() as db:
            batch = db.execute('SELECT * FROM discovery_batches').fetchone()
            self.assertEqual(batch['requests'], 60)
            self.assertEqual(batch['state'], 'budget_exhausted')
            wake = db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0]
        self.assertTrue(self.instant + 45*60000 <= wake <= self.instant + 90*60000)

    def test_cache_deferrals_and_audit_privacy(self):
        self.policy.record_local('search', 'cache_hit')
        self.policy.record_local('tracks', 'deferred')
        self.request(429, '23')
        activity = self.policy.status_snapshot()['activity']['hour']
        self.assertEqual(activity, {'requests': 1, 'rate_limits': 1, 'cache_hits': 1, 'deferred': 1})
        with self.service.connect() as db:
            audit = json.dumps([dict(row) for row in db.execute('SELECT * FROM catalog_requests')])
        for forbidden in ('authorization', 'Bearer', 'query', 'password', 'token'):
            self.assertNotIn(forbidden, audit)

    def test_request_history_pruned_after_thirty_days(self):
        self.request()
        self.instant += 31 * 86400000
        self.request()
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM catalog_requests').fetchone()[0], 1)

    def test_completed_steps_resume_and_expire(self):
        key = ('/proxy/tidal/v2/search', {'query': 'Private album title'})
        with self.policy.batch_context('batch', 7):
            self.policy.save_step(key, {'albums': []})
            self.assertEqual(CatalogPolicy(self.service).cached_step(key), {'albums': []})
            with self.service.connect() as db:
                stored = db.execute('SELECT step_key FROM catalog_steps').fetchone()[0]
            self.assertNotIn('Private', stored)
            self.instant += 86400000
            self.assertIsNone(self.policy.cached_step(key))

    def test_penalty_decays_only_on_clean_completed_batch(self):
        self.request(429, '1')
        self.instant += 90 * 60000
        self.request()
        self.assertEqual(self.policy.status_snapshot()['backoff_level'], 1)
        with self.service.connect() as db:
            db.execute("UPDATE discovery_batches SET state='complete'")
        self.policy.finish_batch('batch')
        self.assertEqual(self.policy.status_snapshot()['backoff_level'], 0)


    def test_dirty_batch_does_not_decay_and_clean_decay_is_idempotent(self):
        with self.service.connect() as db:
            db.execute('UPDATE catalog_control SET backoff_level=3')
            db.execute("UPDATE discovery_batches SET state='complete',rate_limited=1")
        self.policy.finish_batch('batch')
        self.assertEqual(self.policy.status_snapshot()['backoff_level'], 3)
        with self.service.connect() as db:
            db.execute('UPDATE discovery_batches SET rate_limited=0')
        self.policy.finish_batch('batch')
        self.policy.finish_batch('batch')
        self.assertEqual(self.policy.status_snapshot()['backoff_level'], 2)


    def test_idle_maintenance_expires_history_and_lookup_steps(self):
        self.request()
        with self.policy.batch_context('batch',7):
            self.policy.save_step(('album',7), {'title':'Album'})
        self.instant += 31*86400000
        self.policy.maintenance()
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM catalog_requests').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM catalog_steps').fetchone()[0],0)

    def test_batch_snapshot_preserves_spacing_budget_and_wait_after_settings_change(self):
        from music_upgrader.settings import SettingsStore, DEFAULTS
        original=dict(DEFAULTS,request_spacing_seconds=9,requests_per_batch=1,wait_min_minutes=7,wait_max_minutes=7)
        with self.service.connect() as db:
            db.execute("UPDATE discovery_batches SET settings_json=? WHERE id='batch'",(json.dumps(original),))
        store=SettingsStore(self.service)
        store.save_discovery(dict(DEFAULTS,request_spacing_seconds=1,requests_per_batch=99,wait_min_minutes=1,wait_max_minutes=1))
        with metadata_background(),self.policy.batch_context('batch',1):
            self.request()
            with self.service.connect() as db:
                self.assertEqual(db.execute('SELECT next_request_at FROM catalog_control').fetchone()[0],self.instant+9000)
            self.instant+=9000
            with self.assertRaises(MetadataBackgroundYield):self.policy.before_request('album')
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0],self.instant+7*60000)
            self.assertEqual(db.execute("SELECT requests FROM discovery_batches WHERE id='batch'").fetchone()[0],1)

    def test_saving_preferences_never_resets_cooldown_or_schedule(self):
        from music_upgrader.settings import SettingsStore, DEFAULTS
        self.request(429,'120')
        with self.service.connect() as db:
            before=tuple(db.execute('SELECT blocked_until,next_request_at,backoff_level FROM catalog_control').fetchone())
        SettingsStore(self.service).save_discovery(dict(DEFAULTS,albums_per_batch=100))
        with self.service.connect() as db:
            self.assertEqual(tuple(db.execute('SELECT blocked_until,next_request_at,backoff_level FROM catalog_control').fetchone()),before)
            self.assertEqual(db.execute('SELECT next_check_at FROM discovery_schedule').fetchone()[0],0)
