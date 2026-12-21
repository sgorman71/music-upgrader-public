"""Album evidence and request metrics stay distinct and read-only."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from music_upgrader.workflow import Service
from music_upgrader.status_metrics import StatusMetrics

HOUR=3600000

class StatusMetricsTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.service=Service(Path(temp.name)/'state.sqlite')
        self.metrics=StatusMetrics(SimpleNamespace(service=self.service))
        self.instant=100*24*HOUR+HOUR//2
        clock=patch('music_upgrader.status_metrics.now',return_value=self.instant)
        clock.start();self.addCleanup(clock.stop)
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_scans(id,state,created_at,expanded) VALUES('old','complete',0,1)")
            db.execute("INSERT INTO discovery_scans(id,state,created_at,expanded) VALUES('current','running',1,1)")

    def event(self,aid,stamp,provenance='actual',outcome='success',sid='current',origin='live'):
        with self.service.connect() as db:
            db.execute('INSERT INTO check_events(event_key,scan_id,album_id,checked_at,recorded_at,outcome,provenance,origin) VALUES(?,?,?,?,?,?,?,?)',(f'{sid}:{aid}:{stamp}:{origin}',sid,aid,stamp,self.instant,outcome,provenance,origin))

    def item(self,aid,value):
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES('current',?,'pending',?)",(aid,json.dumps(value)))

    def test_actual_estimated_failure_dedup_and_historical_exclusion(self):
        self.event(1,self.instant-HOUR,origin='seed')
        self.event(1,self.instant-HOUR//2)
        self.event(2,self.instant-HOUR,'estimated')
        self.event(3,self.instant-HOUR,outcome='failed')
        self.event(4,self.instant-HOUR,sid='old')
        values=self.metrics.snapshot()['albums']
        self.assertEqual(values['last_day_total'],3)
        self.assertEqual(values['last_day_actual'],2)
        self.assertEqual(values['last_day_estimated'],1)
        self.assertEqual(values['successful'],2)
        self.assertEqual(values['failed'],1)

    def test_exact_rolling_cutoff_and_future_exclusion(self):
        self.event(1,self.instant-24*HOUR)
        self.event(2,self.instant-24*HOUR-1)
        self.event(3,self.instant+1)
        self.assertEqual(self.metrics.snapshot()['albums']['last_day_total'],1)

    def test_saved_backfill_available_before_worker_seeding_and_extremes(self):
        self.item(1,{'state':'matched','last_checked_at':self.instant-2*HOUR,'last_checked_at_estimated':True})
        self.item(2,{'check_status':'checked','last_checked_at':self.instant-HOUR})
        result=self.metrics.snapshot()
        self.assertEqual(result['albums']['last_day_estimated'],1)
        self.assertTrue(result['albums']['oldest_estimated'])
        self.assertFalse(result['albums']['newest_estimated'])
        self.assertEqual(result['albums']['oldest_at'],self.instant-2*HOUR)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM check_events').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM progress_snapshots').fetchone()[0],0)

    def test_unknown_backlog_is_not_zero(self):
        result=self.metrics.snapshot()
        self.assertTrue(all(r['backlog'] is None for r in result['history']))
        self.assertTrue(all(not r['observed'] for r in result['history']))
        self.assertEqual(len(self.metrics.snapshot('7d')['history']),168)

    def test_health_respects_cooldown_work_and_deadline(self):
        self.item(1,{})
        with self.service.connect() as db:
            db.execute('INSERT INTO discovery_schedule VALUES(1,?)',(self.instant-3*60000,))
        self.assertEqual(self.metrics.snapshot()['health']['state'],'overdue')
        with self.service.connect() as db:
            db.execute('UPDATE catalog_control SET blocked_until=?',(self.instant+HOUR,))
        self.assertEqual(self.metrics.snapshot()['health']['state'],'cooling_down')
        with self.service.connect() as db:
            db.execute('UPDATE catalog_control SET blocked_until=0')
            db.execute('UPDATE discovery_schedule SET next_check_at=?',(self.instant+HOUR,))
        self.assertEqual(self.metrics.snapshot()['health']['state'],'on_schedule')
        with self.service.connect() as db:db.execute('DELETE FROM discovery_items')
        self.assertEqual(self.metrics.snapshot()['health']['state'],'no_eligible_work')

    def snapshot_row(self, stamp, backlog):
        with self.service.connect() as db:
            db.execute("INSERT INTO progress_snapshots(scan_id,observed_at,total,unchecked,stale,eligible,failed,queued,definition_version) VALUES('current',?,100,?,0,?,0,?,2)",(stamp,backlog,backlog,backlog))

    def test_rolling_history_contains_exact_day_cutoff_and_current_instant(self):
        self.event(1,self.instant-24*HOUR)
        self.event(2,self.instant)
        result=self.metrics.snapshot()
        self.assertEqual(result['history'][0]['start'],self.instant-24*HOUR)
        self.assertEqual(sum(row['actual'] for row in result['history']),2)

    def test_measured_backlog_change_and_gap_are_explicit(self):
        with self.service.connect() as db:
            db.execute("INSERT INTO progress_tracking VALUES('current',?)",(self.instant-24*HOUR,))
        for index in range(25):
            self.snapshot_row(self.instant-2*HOUR+index*300000,20 if index<12 else 10)
        history=self.metrics.snapshot()['history']
        self.assertEqual(history[-2]['backlog'],20)
        self.assertEqual(history[-1]['backlog'],10)
        self.assertEqual(history[-1]['backlog_change'],-10)
        self.assertTrue(history[-1]['observed'])
        self.assertIsNone(history[-3]['backlog'])

    def test_oldest_date_is_current_last_check_not_old_journal_event(self):
        self.event(1,self.instant-50*HOUR)
        self.item(1,{'last_checked_at':self.instant-HOUR,'check_status':'checked'})
        self.assertEqual(self.metrics.snapshot()['albums']['oldest_at'],self.instant-HOUR)

    def test_active_batch_stall_is_distinguished_from_cooldown(self):
        self.item(1,{})
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_batches(id,state,created_at) VALUES('batch','running',?)",(self.instant-HOUR,))
        self.assertEqual(self.metrics.snapshot()['health']['state'],'overdue')
        with self.service.connect() as db:
            db.execute('UPDATE catalog_control SET blocked_until=?',(self.instant+HOUR,))
        self.assertEqual(self.metrics.snapshot()['health']['state'],'cooling_down')
