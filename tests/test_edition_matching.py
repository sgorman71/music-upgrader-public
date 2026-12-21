import unittest
from types import SimpleNamespace
from music_upgrader.edition_matching import match_editions,track_title


class EditionMatchingTests(unittest.TestCase):
    def run_match(self,pages,*,issues=None,title='Song',delta=0):
        self.offsets=[]
        def search(query,offset=0):
            self.offsets.append(offset);return pages[offset]
        self.auto=SimpleNamespace(planning=SimpleNamespace(compare=lambda l,t:{'requires_review':bool(issues),'issues':issues or [],'rows':[{'disc':1,'number':1,'library':{'title':'Song'},'tidal':{'title':title},'delta_ms':delta}]}))
        source=SimpleNamespace(search_editions=search,tidal_snapshot=lambda tid:{'id':tid,'catalog_quality':'LOSSLESS'})
        return match_editions(self.auto,source,{'artist':'Artist','title':'Album','files':[{'codec':'mp3'}]})

    def item(self,tid=1,title='Album'):
        return dict(id=tid,title=title,artist='Artist',catalog_quality='LOSSLESS')

    def test_pagination_finds_later_candidate_and_preserves_uniqueness(self):
        pages={0:{'items':[self.item(title='Other')],'total':2},1:{'items':[self.item(2)],'total':2}}
        result=self.run_match(pages)
        self.assertEqual(result['state'],'matched');self.assertEqual(self.offsets,[0,1])
        pages[0]['items'][0]['title']='Album'
        result=self.run_match(pages)
        self.assertEqual(result['state'],'needs_review');self.assertIn('Multiple editions',result['reason'])

    def test_empty_or_changing_page_and_cap_stay_review_required(self):
        for next_page in ({'items':[],'total':2},{'items':[self.item(2)],'total':3},{'items':[self.item()],'total':2}):
            result=self.run_match({0:{'items':[self.item()],'total':2},1:next_page})
            self.assertFalse(result['matching_diagnostics']['search_complete'])
            self.assertEqual(result['state'],'needs_review')
        pages={i:{'items':[self.item(i+1)],'total':11} for i in range(10)}
        result=self.run_match(pages)
        self.assertEqual(len(self.offsets),10);self.assertIn('Search incomplete',result['reason'])

    def test_normalization_is_narrow(self):
        for left,right in [('World’s Collide','Worlds Collide'),('L.I.B.E.R.','Liber'),('Song (feat. Artist)','Song'),('Song [ft. Artist]','Song')]:
            self.assertEqual(track_title(left),track_title(right))
        for suffix in ('Live','Remastered','Remix','Acoustic','Clean','Explicit'):
            self.assertNotEqual(track_title('Song ('+suffix+')'),track_title('Song'))

    def test_reasons_retain_duration_and_safeguards(self):
        result=self.run_match({0:{'items':[self.item()],'total':1}},issues=['Lossless unavailable for this edition'],title='Other',delta=2001)
        reasons=result['matching_diagnostics']['candidates'][0]['reasons']
        self.assertIn('Lossless unavailable for this edition',reasons)
        self.assertTrue(any('Track title' in x for x in reasons));self.assertFalse(any('Duration' in x for x in reasons))
        self.assertEqual(result['state'],'needs_review')

    def test_missing_and_extreme_durations_do_not_block_title_match(self):
        for delta in (None,2001,900000,-900000):
            result=self.run_match({0:{'items':[self.item()],'total':1}},delta=delta)
            self.assertEqual(result['state'],'matched')
