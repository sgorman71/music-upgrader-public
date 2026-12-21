"""Saved edition checks avoid searches and retain fallback safety."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from music_upgrader.discovery import AutomationService
from music_upgrader.adapters import MetadataRateLimited


class PreviousEditionTests(unittest.TestCase):
    def build(self):
        library={'artist':'Artist','title':'Album','files':[{'codec':'mp3'}]}
        edition={'id':11,'artist':'Artist','title':'Album','catalog_quality':'LOSSLESS'}
        source=SimpleNamespace(library_snapshot=Mock(return_value=library),tidal_snapshot=Mock(return_value=edition),search_editions=Mock(return_value={'items':[edition],'total':1}))
        planning=SimpleNamespace(service=None,_source=lambda:source,compare=lambda l,t:{'requires_review':False,'rows':[{'library':{'title':'Song'},'tidal':{'title':'Song'},'delta_ms':0}]})
        auto=AutomationService(planning)
        auto._previous_tidal_id=11
        auto._refresh_match=True
        return auto,source,edition

    def test_saved_valid_edition_needs_no_search(self):
        auto,source,edition=self.build()
        self.assertEqual(auto.match(1)['state'],'matched')
        source.search_editions.assert_not_called()
        source.tidal_snapshot.assert_any_call(11,refresh=True)

    def test_previous_mismatch_falls_back_to_search(self):
        auto,source,edition=self.build()
        source.tidal_snapshot.side_effect=[dict(edition,title='Different'),edition]
        self.assertEqual(auto.match(1)['state'],'matched')
        self.assertTrue(source.search_editions.called)

    def test_previous_rate_limit_does_not_trigger_search(self):
        auto,source,edition=self.build()
        source.tidal_snapshot.side_effect=MetadataRateLimited(60)
        with self.assertRaises(MetadataRateLimited):auto.match(1)
        source.search_editions.assert_not_called()
