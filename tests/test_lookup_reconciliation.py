import json
import unittest
import test_planning
from music_upgrader.lookup_reconciliation import reconcile
from music_upgrader.progress import progress_counts
from music_upgrader.workflow import now


class LookupReconciliationTests(unittest.TestCase):
    setUp = test_planning.PlanningTests.setUp
    plan = test_planning.PlanningTests.plan
    preview = test_planning.PlanningTests.preview

    def scan(self):
        with self.service.connect() as db:
            db.execute("INSERT INTO discovery_scans(id,state,created_at,expanded) VALUES('scan','complete',1,1)")
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES('scan',1,'planned','{}')")

    def test_repeated_cached_comparison_records_once_and_preserves_plan(self):
        self.scan();plan=self.plan()
        import copy
        saved=self.metadata.tidal_snapshot(11)
        self.metadata.tidal_snapshot=lambda *args,**kwargs:copy.deepcopy(saved)
        self.preview(plan);self.preview(plan)
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM plan_lookup_evidence').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM check_events').fetchone()[0],1)
            row=db.execute("SELECT * FROM discovery_items WHERE scan_id='scan'").fetchone()
            self.assertEqual(row['state'],'planned')
            self.assertEqual(progress_counts(db,'scan',[row],now())['unchecked'],0)
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0],0)

    def test_country_isolation_and_new_scan_projection(self):
        plan=self.plan();self.preview(plan);self.scan()
        with self.service.connect() as db:
            reconcile(db,'GB')
            self.assertEqual(db.execute('SELECT count(*) FROM check_events').fetchone()[0],0)
            reconcile(db,'US')
            self.assertEqual(db.execute('SELECT count(*) FROM check_events').fetchone()[0],1)

    def test_backfill_uses_original_dates_without_rewriting_snapshots(self):
        plan=self.plan();self.preview(plan);self.scan()
        stamp=now()-40*86400000
        with self.service.connect() as db:
            db.execute('UPDATE plan_lookup_evidence SET observed_at=?,origin=\'saved_plan\'',(stamp,))
            reconcile(db,'US')
            event=db.execute('SELECT * FROM check_events').fetchone()
            self.assertEqual(event['checked_at'],stamp)
            self.assertEqual(event['origin'],'saved_plan')
            self.assertEqual(event['source'],'legacy')
            rows=db.execute('SELECT * FROM discovery_items').fetchall()
            counts=progress_counts(db,'scan',rows,now())
            self.assertEqual(counts['unchecked'],0);self.assertEqual(counts['stale'],1)
            self.assertEqual(db.execute('SELECT count(*) FROM progress_snapshots').fetchone()[0],0)

    def test_newer_or_lidarr_failure_survives_old_lookup(self):
        plan=self.plan();self.preview(plan);self.scan()
        with self.service.connect() as db:
            stamp=db.execute('SELECT observed_at FROM plan_lookup_evidence').fetchone()[0]
            db.execute("INSERT INTO discovery_failures(scan_id,album_id,error_source,error_category,error_at,held) VALUES('scan',1,'lidarr','timeout',?,1)",(stamp-1,))
            reconcile(db,'US')
            failure=db.execute('SELECT * FROM discovery_failures').fetchone()
            self.assertEqual(failure['error_source'],'lidarr');self.assertEqual(failure['held'],1)
            db.execute("UPDATE discovery_failures SET error_source='tidal',error_at=?",(stamp+1,))
            reconcile(db,'US')
            self.assertEqual(db.execute('SELECT held FROM discovery_failures').fetchone()[0],1)
            db.execute('UPDATE discovery_failures SET error_at=?',(stamp-1,))
            reconcile(db,'US')
            self.assertIsNone(db.execute('SELECT error_source FROM discovery_failures').fetchone()[0])

    def test_schema_backfill_from_actual_saved_pairs_is_idempotent(self):
        from music_upgrader.database import migrate
        plan=self.plan();preview=self.preview(plan)
        stamp=preview['tidal']['observed_at']
        with self.service.connect() as db:
            db.execute('DROP TABLE plan_lookup_evidence');db.execute('PRAGMA user_version=14');db.commit()
            migrate(db);migrate(db)
            row=db.execute('SELECT * FROM plan_lookup_evidence').fetchone()
            self.assertEqual(row['observed_at'],stamp)
            self.assertEqual(row['origin'],'saved_plan')
            self.assertEqual(db.execute('SELECT count(*) FROM plan_lookup_evidence').fetchone()[0],1)

    def test_incomplete_evidence_does_not_count(self):
        from music_upgrader.lookup_reconciliation import record_lookup
        self.scan();plan=self.plan();preview=self.preview(plan)
        with self.service.connect() as db:
            db.execute('DELETE FROM check_events');db.execute('DELETE FROM plan_lookup_evidence')
            tidal=dict(preview['tidal'],complete=False)
            record_lookup(db,1,preview['library'],tidal,preview['library_snapshot_id'],preview['snapshot_id'])
            self.assertEqual(db.execute('SELECT count(*) FROM plan_lookup_evidence').fetchone()[0],0)

    def test_seven_day_manual_series_sums_all_hourly_buckets(self):
        from music_upgrader.status_metrics import StatusMetrics
        rows=[dict(label=str(i),start=i,backlog=None,observed=True,manual=1,**dict.fromkeys(('verified','legacy','actual','estimated','successful','failed','batches','exhausted_batches','late_batches','rate_limits'),0)) for i in range(6)]
        self.assertEqual(StatusMetrics._chart_history(rows,'7d')[0]['manual'],6)
