import unittest
from music_upgrader.rejections import fingerprint

class RejectionFingerprintTests(unittest.TestCase):
    def test_observation_dates_do_not_change_but_edition_evidence_does(self):
        edition=dict(id=3,catalog_quality='LOSSLESS',tracks=[dict(id=1,title='Song',disc=1,number=1,duration_ms=1000)],observed_at=1)
        original=fingerprint(edition)
        edition['observed_at']=2
        self.assertEqual(fingerprint(edition),original)
        edition['catalog_quality']='HI_RES_LOSSLESS'
        self.assertNotEqual(fingerprint(edition),original)
        self.assertIsNone(fingerprint(dict(id=3)))

    def test_reordering_is_not_a_new_edition(self):
        edition=dict(id=3,catalog_quality='LOSSLESS',audio_modes=['STEREO','OTHER'],tracks=[dict(id=2,disc=1,number=2),dict(id=1,disc=1,number=1)])
        original=fingerprint(edition)
        edition['tracks'].reverse();edition['audio_modes'].reverse()
        self.assertEqual(fingerprint(edition),original)
        edition['id']=4
        self.assertNotEqual(fingerprint(edition),original)


class ReentryTests(unittest.TestCase):
    def setUp(self):
        from test_imports import WorkflowTests
        self.fixture=WorkflowTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        from music_upgrader.discovery import AutomationService
        self.auto=AutomationService(self.fixture.planning)
        self.scan=self.auto.start_scan()
        with self.fixture.service.connect() as db:
            db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,1,'planned','{}')",(self.scan['id'],))

    def test_imported_terminal_plan_reenters(self):
        self.assertIsNotNone(self.auto._skip_reason(1,self.scan['id']))
        self.fixture.imports.accept(self.fixture.job)
        self.fixture.imports.poll()
        self.assertEqual(self.fixture.imports.status(self.fixture.job)['state'],'imported')
        self.auto.reopen_completed()
        self.assertIsNone(self.auto._skip_reason(1,self.scan['id']))
        self.assertEqual(self.auto.scan(self.scan['id'])['items'][0]['state'],'pending')

    def test_abandoned_plan_reenters(self):
        self.fixture.planning.set_lifecycle(self.fixture.plan['id'],'abandon')
        self.auto.reopen_completed()
        self.assertIsNone(self.auto._skip_reason(1,self.scan['id']))
        self.assertEqual(self.auto.scan(self.scan['id'])['items'][0]['state'],'pending')

    def test_incomplete_legacy_rejection_requires_review(self):
        from music_upgrader.rejections import suppression
        self.fixture.imports.reject(self.fixture.job)
        with self.fixture.service.connect() as db:
            db.execute("UPDATE import_decisions SET details_json='{}'")
            db.execute("UPDATE review_snapshots SET canonical_json='{}' WHERE source='tidal'")
            self.assertEqual(suppression(db,1,{'id':11}),'review')
