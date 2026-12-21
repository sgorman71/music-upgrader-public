import tempfile
import unittest
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.history_provenance import record_backlog_transition
from music_upgrader.status_metrics import StatusMetrics

class HistoryProvenanceTests(unittest.TestCase):
    def test_boundary_preserves_values_and_versions_old_snapshots(self):
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder)/'state.sqlite')
            with service.connect() as db:
                db.execute("INSERT INTO progress_snapshots(scan_id,observed_at,total,unchecked,stale,eligible,failed,queued) VALUES('s',100,10,3,0,0,0,0),('s',200,10,5,0,0,0,0)")
                record_backlog_transition(db,150,'Verified deployment container start')
                rows=db.execute('SELECT unchecked,definition_version FROM progress_snapshots ORDER BY id').fetchall()
                self.assertEqual([tuple(r) for r in rows],[(3,1),(5,2)])
                with self.assertRaises(ValueError):record_backlog_transition(db,151,'Different')
    def test_attempt_counts_separate_source_from_timestamp(self):
        events=[dict(id=i,album_id=1,checked_at=100+i,outcome='success',provenance=prov,source=source) for i,(prov,source) in enumerate((('actual','verified_tidal'),('actual','verified_tidal'),('actual','legacy'),('estimated','legacy'),('actual','lidarr')))]
        history=StatusMetrics._history(0,1,1000,events,[],[],[],None)
        self.assertEqual((history[0]['verified'],history[0]['legacy'],history[0]['estimated']),(2,1,1))
    def test_mixed_definitions_omit_value_and_delta(self):
        samples=[dict(observed_at=100,unchecked=3,definition_version=1),dict(observed_at=200,unchecked=5,definition_version=2)]
        row=StatusMetrics._history(0,1,1000,[],samples,[],[],0)[0]
        self.assertIsNone(row['backlog']);self.assertIsNone(row['backlog_change'])

    def test_source_coverage_starts_at_recorded_boundary(self):
        hour=3600000
        samples=[dict(observed_at=stamp,unchecked=5,definition_version=2) for stamp in range(0,2*hour+1,300000)]
        rows=StatusMetrics._history(0,2,2*hour,[],samples,[],[],0,source_started_at=hour)
        self.assertTrue(rows[0]['observed'])
        self.assertFalse(rows[0]['source_observed'])
        self.assertTrue(rows[1]['source_observed'])
        group=StatusMetrics._chart_history(rows,'7d')[0]
        self.assertFalse(group['source_observed'])

    def test_migration_records_measurement_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder)/'state.sqlite')
            with service.connect() as db:
                self.assertGreater(db.execute('SELECT source_started_at FROM progress_metric_transitions').fetchone()[0],0)
