"""Browser forms carry references internally; no production sources are contacted."""
import re
import tempfile
from pathlib import Path
from music_upgrader.workflow import Service
import sys
import types
import unittest
from unittest.mock import patch
from werkzeug.security import generate_password_hash
from music_upgrader.web import create_app
from music_upgrader.acquisition import AcquisitionService


class Planning:
    available = True
    country = 'US'
    def __init__(self, service, metadata):
        self.metadata = metadata
        self.selection = []
        self.revision = 0
    def artists(self, *args, **kwargs): return [{'id': 1, 'name': '<Artist>'}]
    def albums(self, *args, **kwargs): return [{'id': 7, 'artist': '<Artist>', 'title': 'Album', 'release_date': '2000', 'file_count': 2}]
    def new_draft(self): return self.draft('draft')
    def draft(self, identifier): return {'id': 'draft', 'revision': self.revision, 'test_run': False, 'selection': self.selection, 'created_run_id': None}
    def update_draft(self, identifier, revision, add_ids=None, remove_ids=None, test_run=None):
        if add_ids: self.selection = self.albums(1)
        self.revision += 1
        return self.draft(identifier)
    def finalize_draft(self, *args): return self.plan('plan')
    def list_drafts(self): return [self.draft('draft')]
    def list_plans(self): return [self.plan('plan')]
    def plan(self, identifier): return {'id':'plan','title':'Album plan','country':'US','albums':[{'album_id':7,'artist':'<Artist>','title':'Album','state':'awaiting_confirmation','confirmation':None,'confirmation_stale':False}], 'confirmed_count':0,'review_required_count':0,'remaining_count':1}


class BrowserFlowTests(unittest.TestCase):
    def setUp(self):
        module = types.SimpleNamespace(PlanningService=Planning, PlanningError=type('PlanningError',(ValueError,),{}))
        self.patch = patch.dict(sys.modules, {'music_upgrader.planning':module})
        self.patch.start(); self.addCleanup(self.patch.stop)
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        service=Service(Path(temporary.name)/'state.sqlite')
        self.client=create_app(service,'session',generate_password_hash('fixture-pass'),'cli-token',metadata=object(), acquisition=types.SimpleNamespace(status=lambda _: {'readiness':{'ready':False,'reasons':['Worker not configured']},'jobs':[],'state':'not_started'})).test_client()
        self.client.get('/login')
        csrf=self.client.get_cookie('mu_login').value
        self.client.post('/login',data={'password':'fixture-pass','csrf':csrf})
        self.csrf=self.client.get('/api/v1/session').json['csrf']
    def test_click_selection_flow_without_manual_ids_or_json(self):
        self.assertEqual(self.client.get('/').location,'/library')
        response=self.client.post('/selection',data={'csrf':self.csrf})
        self.assertIn('draft_id=draft',response.location)
        page=self.client.get('/library?draft_id=draft&artist_id=1').get_data(as_text=True)
        self.assertIn('&lt;Artist&gt;',page)
        self.assertNotIn('<Artist>',page)
        self.assertNotIn('placeholder="Run ID"',page)
        self.assertNotIn('Candidate evidence JSON',page)
        response=self.client.post('/selection/draft',data={'csrf':self.csrf,'revision':'0','add_ids':'7'})
        self.assertEqual(response.status_code,302)
        page=self.client.get('/selection/draft').get_data(as_text=True)
        self.assertIn('Create plan',page)
        response=self.client.post('/selection/draft/finalize',data={'csrf':self.csrf,'revision':'1'})
        self.assertEqual(response.location,'/plans/plan')
        page=self.client.get(response.location).get_data(as_text=True)
        self.assertIn('Choose Tidal edition',page)
        self.assertIn('Downloads unavailable',page)
    def test_library_picker_has_ordered_panes_and_album_table(self):
        page=self.client.get("/library?artist_id=1&draft_id=draft").get_data(as_text=True)
        self.assertLess(page.index("1. Choose artist"),page.index("2. Select albums"))
        self.assertLess(page.index("2. Select albums"),page.index("3. Review selection"))
        self.assertIn("<th>Previous result</th>",page)
        self.assertIn('name="add_ids"',page)

    def test_selected_edition_shows_actual_blockers_and_direct_review_link(self):
        plan=Planning(None,None).plan('plan')
        plan['albums'][0].update(state='review_required', confirmation={'tidal':{'id':11,'title':'Album'}, 'issues':['Some library file properties are unknown'], 'edition_intent':'same_edition'}, match={'state':'needs_review','reason':'Old automatic matching explanation'})
        with patch.object(Planning,'plan',return_value=plan):
            html=self.client.get('/plans/plan').text
        self.assertIn('Edition selected — review blocked readiness',html)
        self.assertIn('Some library file properties are unknown',html)
        self.assertIn('/plans/plan/albums/7/editions/11',html)
        self.assertIn('Review blocking details',html)
        self.assertNotIn('Old automatic matching explanation',html)

    def test_known_lossy_plan_offers_another_edition_not_readiness(self):
        plan=Planning(None,None).plan('plan')
        plan['albums'][0].update(state='confirmed',lossless_availability='unavailable',confirmation={'tidal':{'id':11,'title':'Album'},'issues':[]})
        with patch.object(Planning,'plan',return_value=plan):
            html=self.client.get('/plans/plan').text
        self.assertIn('Lossless unavailable for this edition',html)
        self.assertIn('Choose another edition',html)
        self.assertNotIn('Ready to download.',html)

    def test_api_unknown_fields_and_csrf(self):
        self.assertEqual(self.client.post('/selection').status_code,403)
        response=self.client.post('/api/v1/plans',json={'album_ids':[7],'execute':True},headers={'Authorization':'Bearer cli-token'})
        self.assertEqual(response.status_code,400)
    def test_signed_out_pages_redirect_but_api_does_not(self):
        self.client.post('/logout',data={'csrf':self.csrf})
        self.assertEqual(self.client.get('/library').location,'/login')
        self.assertEqual(self.client.get('/api/v1/plans').status_code,401)


class LibrarySortingTests(unittest.TestCase):
    setUp = BrowserFlowTests.setUp

    def test_artists_are_alphabetical_ignoring_case(self):
        with patch.object(Planning, 'artists', return_value=[
                {'id': 3, 'name': 'zebra'}, {'id': 2, 'name': 'Bravo'}, {'id': 1, 'name': 'alpha'}]):
            page = self.client.get('/library').text
        self.assertLess(page.index('>alpha</a>'), page.index('>Bravo</a>'))
        self.assertLess(page.index('>Bravo</a>'), page.index('>zebra</a>'))

    def test_albums_sort_by_year_then_title_with_unknown_years_last(self):
        albums = [dict(id=aid, title=title, release_date=date, file_count=1)
                  for aid, title, date in [(1, 'Newest', '2024-01-01'), (2, 'Unknown', None),
                       (3, 'bravo', '1990-01-01'), (4, 'Alpha', '1990-12-31'),
                       (5, 'Oldest', '1980'), (6, 'Invalid', 'not-known')]]
        with patch.object(Planning, 'albums', return_value=albums):
            page = self.client.get('/library?artist_id=1').text
        self.assertEqual(re.findall(r'name="add_ids" value="(\d+)"', page), ['5', '4', '3', '1', '6', '2'])

    def test_year_sort_happens_before_pagination(self):
        albums = [dict(id=aid, title=str(aid), release_date=str(2000+aid), file_count=1)
                  for aid in range(30, 0, -1)]
        with patch.object(Planning, 'albums', return_value=albums):
            first = self.client.get('/library?artist_id=1').text
            second = self.client.get('/library?artist_id=1&page=2').text
        self.assertEqual(re.findall(r'name="add_ids" value="(\d+)"', first), [str(aid) for aid in range(1,26)])
        self.assertEqual(re.findall(r'name="add_ids" value="(\d+)"', second), [str(aid) for aid in range(26,31)])


class IntegratedMetadata:
    country = 'US'
    def __init__(self): self.changed=False; self.refreshes=[]
    def artists(self, query='', refresh=False): return [{'id':1,'name':'Artist'}] if not query or query in 'Artist' else []
    def album_summary(self, aid, refresh=False): return {'id':aid,'artist_id':1,'artist':'Artist','title':f'Album {aid}','release_date':'2000','file_count':1,'track_count':1,'has_files':True,'any_release_ok':True}
    def albums(self, artist_id, query='', refresh=False):
        self.refreshes.append(refresh)
        return [self.album_summary(a) for a in range(1,31) if not query or query in f'Album {a}']
    def library_snapshot(self, aid, refresh=False):
        return {'kind':'library','id':aid,'artist':'Artist','title':f'Album {aid}','release_date':'2000','tracked_release':{'title':'Original'},'complete':True,'release_ambiguous':False,'issues':[],'observed_at':1,'files':[{'id':1,'codec':'FLAC','bits':24,'sample_rate_hz':44100,'channels':2}], 'tracks':[{'id':1,'disc':1,'number':1,'title':'Track','duration_ms':1000,'version':'','has_file':True}]}
    def tidal_snapshot(self, tid, refresh=False):
        return {'kind':'tidal','id':tid,'country':'US','artist':'Artist','title':'Changed' if self.changed else 'Edition','version':'','release_date':'2000','complete':True,'issues':[],'observed_at':2,'catalog_quality':'LOSSLESS','audio_modes':['STEREO'],'available':True,'tracks':[{'id':2,'disc':1,'number':1,'title':'Track','duration_ms':1000,'version':'','isrc':'TEST','audio_modes':['STEREO'],'available':True}]}
    def search_editions(self, query, offset=0, refresh=False): return {'query':query,'items':[dict(self.tidal_snapshot(9),track_count=1,disc_count=1)],'country':'US','observed_at':2,'offset':offset,'limit':20,'total':1}


class IntegratedBrowserFlowTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from music_upgrader.workflow import Service
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.service=Service(Path(self.temporary.name)/'state.sqlite')
        self.metadata=IntegratedMetadata()
        self.client=create_app(self.service,'session',generate_password_hash('fixture-pass'),'token',metadata=self.metadata).test_client()
        self.client.get('/login');csrf=self.client.get_cookie('mu_login').value
        self.client.post('/login',data={'password':'fixture-pass','csrf':csrf})
        self.csrf=self.client.get('/api/v1/session').json['csrf']
    def fields(self, page):
        from html import unescape
        return {name:unescape(value) for name,value in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"',page)}
    def test_real_domain_full_form_review_and_no_acquisition(self):
        response=self.client.post('/selection',data={'csrf':self.csrf});draft=response.location.split('draft_id=')[1]
        page=self.client.get(response.location+'&artist_id=1').get_data(as_text=True)
        self.assertIn('Next albums',page);self.assertNotIn('value="9"',page)
        second=self.client.get(f'/library?draft_id={draft}&artist_id=1&page=2&refresh=true').get_data(as_text=True)
        self.assertIn('value="9"',second);self.assertTrue(self.metadata.refreshes[-1])
        self.client.post('/selection/'+draft,data={'csrf':self.csrf,'revision':'0','add_ids':['1','26']})
        selection=self.client.get('/selection/'+draft).get_data(as_text=True)
        fields=self.fields(selection)
        response=self.client.post('/selection/'+draft+'/finalize',data=fields)
        plan_url=response.location
        self.assertEqual(self.client.get(plan_url).status_code,200)
        search=self.client.get(plan_url+'/albums/1/editions').get_data(as_text=True)
        self.assertIn('Compare',search)
        preview_url=plan_url+'/albums/1/editions/9'
        preview=self.client.get(preview_url).get_data(as_text=True)
        self.assertIn('44100',preview);self.assertIn('ISRC TEST',preview)
        self.assertIn('1969-12-31 19:00:00 EST (-0500)',preview)
        self.assertIn('0:01',preview);self.assertIn('+0.0 s',preview)
        self.assertRegex(preview,r'Tracked library release:\s+Original')
        self.assertNotIn("{'title':",preview)
        fields=self.fields(preview);fields.update(intent='same_edition',decision='confirmed')
        result=self.client.post(plan_url+'/albums/1/confirm',data=fields)
        self.assertEqual(result.location,plan_url+'/albums/26/editions')
        self.assertIn('confirmed',self.client.get(plan_url).get_data(as_text=True))
        with self.service.connect() as db:
            for table in ('acquisition_attempts','external_operations','workflow_claims','artifacts'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
    def test_real_domain_stale_confirmation_is_409_and_not_generic_400(self):
        headers={'Authorization':'Bearer token'}
        plan=self.client.post('/api/v1/plans',json={'album_ids':[1]},headers=headers).json
        url='/plans/'+plan['id']+'/albums/1'
        fields=self.fields(self.client.get(url+'/editions/9').get_data(as_text=True))
        self.metadata.changed=True;fields.update(intent='same_edition',decision='confirmed')
        response=self.client.post(url+'/confirm',data=fields)
        self.assertEqual(response.status_code,409)
        self.assertIn('fresh comparison',response.get_data(as_text=True))


    def test_unconfigured_source_is_503_and_saved_selection_is_discoverable(self):
        response=self.client.post('/selection',data={'csrf':self.csrf})
        self.assertIn('Resume selection',self.client.get('/plans').get_data(as_text=True))
        from music_upgrader.planning import PlanningError
        with patch.object(self.metadata,'artists',side_effect=PlanningError('Source unavailable',503)):
            self.assertEqual(self.client.get('/library').status_code,503)
            self.assertEqual(self.client.get('/api/v1/library/artists').status_code,503)
