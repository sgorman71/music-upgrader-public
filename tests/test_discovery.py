import unittest
from music_upgrader.discovery import AutomationService
from types import SimpleNamespace

class DiscoveryTests(unittest.TestCase):
    def match(self, count=1, delta=0, title='Song'):
        lib={'artist':'Artist','title':'Album','files':[{'codec':'mp3'}]}
        tidal={'id':1,'artist':'Artist','title':'Album','catalog_quality':'LOSSLESS'}
        source=SimpleNamespace(library_snapshot=lambda aid:lib, search_editions=lambda q:{'items':[dict(tidal,id=i+1) for i in range(count)],'total':count}, tidal_snapshot=lambda aid:tidal)
        planning=SimpleNamespace(service=None,_source=lambda:source,compare=lambda l,t:{'requires_review':False,'rows':[{'library':{'title':'Song'},'tidal':{'title':title},'delta_ms':delta}]})
        return AutomationService(planning).match(1)
    def test_unique_match(self):self.assertEqual(self.match()['state'],'matched')
    def test_ambiguous(self):self.assertEqual(self.match(2)['state'],'needs_review')
    def test_track_title_mismatch(self):self.assertEqual(self.match(title='Other')['state'],'needs_review')
    def test_duration_is_informational(self):
        for delta in (None,0,3000,600000):
            self.assertEqual(self.match(delta=delta)['state'],'matched')

class PipelineTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from music_upgrader.workflow import Service
        from music_upgrader.planning import PlanningService
        from m4_fixtures import MetadataFixture
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.service=Service(Path(temp.name)/'db.sqlite')
        self.metadata=MetadataFixture();self.planning=PlanningService(self.service,self.metadata)
        self.metadata.artists=lambda:[{'id':1,'name':'Artist'}]
        self.metadata.albums=lambda aid:[{'id':1,'file_count':1}]
        self.auto=AutomationService(self.planning)
        with self.service.connect() as db:
            db.execute('INSERT OR REPLACE INTO discovery_schedule VALUES(1,0)')
        self.result={'state':'matched','reason':'Matched','library':{'artist':'Artist','title':'Album','files':[{'codec':'flac','bits':16,'sample_rate_hz':44100}]},'tidal':{'id':11,'catalog_quality':'HI_RES_LOSSLESS'}}
        self.auto.match=lambda aid:self.result
    def run_scan(self):
        scan=self.auto.start_scan()
        for _ in range(5):self.auto.tick()
        return self.auto.scan(scan['id'])
    def test_no_upgrade_gate_is_saved_as_skipped_with_its_reason(self):
        self.result.update(state='no_upgrade',upgrade_potential='none',reason='No potential upgrade among plausible Tidal editions.')
        self.result.pop('tidal')
        scan=self.run_scan()
        self.assertEqual(scan['items'][0]['state'],'skipped')
        self.assertEqual(scan['items'][0]['reason'],'No potential upgrade among plausible Tidal editions.')

    def test_candidate_state_preserved_and_plan_creation(self):
        scan=self.run_scan();self.assertEqual(scan['state'],'complete');self.assertEqual(scan['items'][0]['state'],'candidate')
        self.assertEqual(len(self.auto.candidates(scan['id'])),1)
        self.assertEqual(len(self.auto.create_candidate_plan(scan['id'],[1])['albums']),1)
    def test_pending_tidal_request_projects_existing_and_future_candidate_rows(self):
        scan = self.run_scan()
        plan = self.auto.create_candidate_plan(scan['id'], [1])
        with self.service.connect() as db:
            db.execute("INSERT INTO tidal_add_requests VALUES(?,?,?,?,?,?,NULL)", ('request', plan['id'], 1, '{}', '{}', 1234))
        item = self.auto.scan(scan['id'])['items'][0]
        self.assertEqual(item['state'], 'planned')
        self.assertEqual(item['tidal_request']['requested_at'], 1234)
        self.assertEqual(item['plan_id'], plan['id'])
        # A newer discovery row need not carry the old plan reference.
        with self.service.connect() as db:
            db.execute("UPDATE discovery_items SET state='skipped',result_json='{}' WHERE scan_id=?", (scan['id'],))
        self.assertEqual(self.auto.scan(scan['id'])['items'][0]['plan_id'], plan['id'])
        with self.service.connect() as db:
            db.execute("UPDATE tidal_add_requests SET resolved_at=2345")
        self.assertIsNone(self.auto.scan(scan['id'])['items'][0]['tidal_request'])
        with self.service.connect() as db:
            db.execute("UPDATE tidal_add_requests SET resolved_at=NULL")
            db.execute("UPDATE runs SET lifecycle='abandoned' WHERE id=?", (plan['id'],))
        self.assertIsNone(self.auto.scan(scan['id'])['items'][0]['tidal_request'])

    def test_active_plan_skipped(self):
        self.planning.create_plan([1])
        with self.service.connect() as db:db.execute("UPDATE edition_matches SET state='skipped'")
        scan=self.run_scan();self.assertEqual(scan['items'][0]['state'],'skipped');self.assertIn('active plan',scan['items'][0]['reason'])
    def test_failed_last_item_completes(self):
        self.auto.match=lambda aid:(_ for _ in ()).throw(RuntimeError())
        scan=self.run_scan();self.assertEqual(scan['state'],'complete');self.assertEqual(scan['items'][0]['state'],'needs_review')
    def test_restart_expansion(self):
        scan=self.auto.start_scan();self.auto.tick()
        self.auto=AutomationService(self.planning);self.auto.match=lambda aid:self.result
        for _ in range(4):self.auto.tick()
        self.assertEqual(self.auto.scan(scan['id'])['items'][0]['state'],'candidate')
    def test_ambiguous_needs_review(self):
        self.result['state']='needs_review'
        scan=self.run_scan();self.assertEqual(scan['items'][0]['state'],'needs_review')
    def test_artist_source_failure_can_resume(self):
        self.metadata.artists=lambda:(_ for _ in ()).throw(RuntimeError())
        scan=self.auto.start_scan();self.auto.tick()
        self.assertEqual(self.auto.scan(scan['id'])['state'],'failed')
        self.metadata.artists=lambda:[]
        self.auto.resume_scan(scan['id']);self.auto.tick()
        self.assertEqual(self.auto.scan(scan['id'])['state'],'complete')
    def test_only_one_resumed_scan(self):
        from music_upgrader.planning import PlanningError
        first=self.run_scan();self.auto.start_scan()
        with self.assertRaises(PlanningError):self.auto.resume_scan(first['id'])
    def test_unknown_quality_requires_review(self):
        self.result['library']['files'][0]['bits']=None
        scan=self.run_scan();self.assertEqual(scan['items'][0]['state'],'needs_review')
    def test_candidate_compact_evidence(self):
        self.result['library']['tracks']=[{'id':1}]
        scan=self.run_scan();self.assertNotIn('tracks',scan['items'][0]['library'])
