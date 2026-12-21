import unittest
from types import SimpleNamespace
from music_upgrader.upgrade_potential import upgrade_potential
from music_upgrader.edition_matching import match_editions


class UpgradePotentialTests(unittest.TestCase):
    def test_classification_never_assumes_lossless_resolution(self):
        mp3=[{'codec':'mp3'}];flac=[{'codec':'flac','bits':16,'sample_rate_hz':44100}]
        for files,quality,expected in [(mp3,'HIGH','none'),(flac,'HIGH','none'),(mp3,'LOSSLESS','potential'),(flac,'LOSSLESS','unknown'),(flac,'HI_RES_LOSSLESS','potential'),([], 'LOSSLESS','unknown'),([{'codec':'flac','bits':24,'sample_rate_hz':96000}],'HI_RES_LOSSLESS','unknown'),(mp3,None,'unknown')]:
            with self.subTest(files=files,quality=quality):self.assertEqual(upgrade_potential(files,quality),expected)

    def test_gate_skips_track_fetches_and_retains_quality_evidence(self):
        for quality,expected in [('HIGH','no_upgrade'),('LOSSLESS','needs_review')]:
            item={'id':1,'artist':'Artist','title':'Album','catalog_quality':quality}
            source=SimpleNamespace(search_editions=lambda q:{'items':[item],'total':1},tidal_snapshot=lambda tid:self.fail('Unnecessary full track fetch'))
            result=match_editions(SimpleNamespace(),source,{'artist':'Artist','title':'Album','files':[{'codec':'flac','bits':16,'sample_rate_hz':44100}]})
            self.assertEqual(result['state'],expected)
            self.assertEqual(result['matching_diagnostics']['quality_evidence'][0]['catalog_quality'],quality)

    def test_incomplete_search_cannot_claim_no_upgrade(self):
        item={'id':1,'artist':'Artist','title':'Album','catalog_quality':'HIGH'}
        source=SimpleNamespace(search_editions=lambda q,offset=0:{'items':[item],'total':100},tidal_snapshot=lambda tid:self.fail('Lossy edition tracks unnecessary'))
        result=match_editions(SimpleNamespace(),source,{'artist':'Artist','title':'Album','files':[{'codec':'mp3'}]})
        self.assertEqual(result['state'],'needs_review')
        self.assertIn('Search incomplete',result['reason'])

    def test_unrelated_lossless_hit_does_not_establish_potential(self):
        items=[dict(id=1,artist='Artist',title='Album',catalog_quality='HIGH'),dict(id=2,artist='Other',title='Other',catalog_quality='HI_RES_LOSSLESS')]
        source=SimpleNamespace(search_editions=lambda q:{'items':items,'total':2},tidal_snapshot=lambda tid:self.fail('No plausible upgrade'))
        result=match_editions(SimpleNamespace(),source,{'artist':'Artist','title':'Album','files':[{'codec':'mp3'}]})
        self.assertEqual(result['state'],'no_upgrade')

    def test_plan_without_upgrade_is_not_counted_as_needing_choice(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from music_upgrader.workflow import Service
        from music_upgrader.planning import PlanningService
        from music_upgrader.acquisition import AcquisitionService
        from m4_fixtures import MetadataFixture
        with TemporaryDirectory() as directory:
            service=Service(Path(directory)/'db.sqlite');planning=PlanningService(service,MetadataFixture());plan=planning.create_plan([1])
            with service.connect() as db:
                db.execute("INSERT OR REPLACE INTO edition_matches(run_id,album_id,state,result_json) VALUES(?,1,'no_upgrade','{}')",(plan['id'],))
            summary=AcquisitionService(service,planning).status(plan['id'])['summary']
            self.assertEqual(summary['no_upgrade'],1)
            self.assertEqual(summary['needs_choice'],0)

    def test_edition_variants_are_considered_before_claiming_no_upgrade(self):
        from music_upgrader.upgrade_potential import plausible_album
        library={'artist':'Artist','title':'Album'}
        self.assertTrue(plausible_album(library,dict(artist='Artist',title='Album (Remastered)')))
        self.assertTrue(plausible_album(library,dict(artist='Artist, Guest',title='Album')))
        self.assertFalse(plausible_album(library,dict(artist='Other',title='Album')))
