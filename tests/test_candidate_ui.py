"""Candidate presentation uses explicit forms and escapes source labels."""
import unittest
from flask import Flask, render_template
from pathlib import Path
from music_upgrader.web import candidate_quality_summary

class CandidateTemplateTests(unittest.TestCase):
    def test_candidates_are_selectable_and_source_labels_escaped(self):
        app=Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'src/music_upgrader/templates'))
        item={'album_id':7,'state':'candidate','artist':'<artist>','title':'Album','reason':'Potential upgrade','library':{'files':[{'codec':'FLAC','bits':16,'sample_rate_hz':44100}]},'tidal':{'title':'Album','catalog_quality':'HI_RES_LOSSLESS'}}
        app.add_template_filter(candidate_quality_summary, 'candidate_quality_summary')
        with app.test_request_context():
            html=render_template('candidates.html',csrf='fixture',scan={'id':'scan','state':'complete','completed':1,'total':1,'items':[item]})
        self.assertIn('name="album_ids" value="7"',html)
        self.assertIn('/candidates/scan/plans',html)
        self.assertLess(html.index('Create plan from selected albums'),html.index('<table'))
        self.assertNotIn('View processing status',html)
        self.assertNotIn('Queue Tidal recheck',html)
        self.assertIn('&lt;artist&gt;',html)
        self.assertIn('16-bit',html)
        self.assertNotIn('Accept import',html)
        self.assertIn('Last Tidal check',html)
        self.assertIn('Not recorded',html)
        header=html[html.index('<thead>'):html.index('</thead>')]
        for field in ('quality','codec','bits','rate','show','check_status','checked_from','checked_to'):
            self.assertIn('name="'+field+'"',header)
        self.assertIn('form="candidate-filters"',header)
        self.assertNotIn('class="filter-controls"',html)
        self.assertIn('sort=last_checked',header)

    def test_sort_links_preserve_date_and_quality_filters(self):
        from html import unescape
        app=Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'src/music_upgrader/templates'))
        app.add_template_filter(candidate_quality_summary, 'candidate_quality_summary')
        with app.test_request_context('/candidates?scan_id=scan&show=all&bits=16&checked_from=2026-12-20&sort=last_checked&direction=desc'):
            html=unescape(render_template('candidates.html',csrf='fixture',scan={'id':'scan','state':'complete','completed':0,'total':0,'items':[]}))
        self.assertIn('bits=16&checked_from=2026-12-20&sort=artist',html)
        self.assertIn('name="sort" value="last_checked"',html)
        self.assertIn('name="direction" value="desc"',html)


    def test_progress_moves_out_of_appearance_to_status(self):
        app=Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'src/music_upgrader/templates'))
        app.jinja_env.filters['utc_time']=lambda value:'2026-12-21 00:00:00 UTC'
        progress={'total':1780,'discovered':1780,'checked':302,'queued':1434,'excluded':44,'unavailable':2,'failed':3,'observed_at':1,'stale':False}
        app.add_template_filter(candidate_quality_summary, 'candidate_quality_summary')
        with app.test_request_context('/candidates'):
            html=render_template('candidates.html',csrf='fixture',scan={'id':'scan','state':'running','completed':346,'total':1782,'progress':progress,'items':[]},inventory_progress=progress)
        header=html[:html.index('</header>')]
        self.assertNotIn('class="inventory-progress"', header)
        self.assertIn('href="/status"', header)
        self.assertNotIn('3 failed', html)
        for removed in ('Recheck previously imported', 'Resume scan', 'checks finished', 'scan-controls'):
            self.assertNotIn(removed, html)
        self.assertNotIn('Queue Tidal recheck', html)
        self.assertNotIn('View processing status', html)

    def test_unresolved_error_and_retry_hold_are_visible(self):
        app=Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'src/music_upgrader/templates'))
        app.add_template_filter(candidate_quality_summary,'candidate_quality_summary')
        app.jinja_env.filters['utc_time']=lambda value:'UTC failure time'
        item=dict(album_id=7,state='needs_review',artist='Artist',title='Album',check_status='queued',error_active=True,error_at=123,error_source='lidarr',error_stage='library',error_category='invalid_metadata',held=True)
        with app.test_request_context('/candidates?show=all'):
            html=render_template('candidates.html',csrf='fixture',scan={'id':'scan','state':'running','items':[item],'total':1})
        for text in ('Lidarr','library','invalid metadata','UTC failure time','Automatic retries paused after three failures'):
            self.assertIn(text,html)
        self.assertNotIn('Queue Tidal recheck',html)

    def test_pending_tidal_request_replaces_stale_matching_explanation(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1]/'src/music_upgrader/templates'))
        app.add_template_filter(candidate_quality_summary, 'candidate_quality_summary')
        app.add_template_filter(lambda value: 'request date', 'utc_time')
        item = dict(album_id=7, state='planned', artist='Artist', title='Album',
                    reason='No unique complete edition match; choose a Tidal edition.',
                    plan_id='plan', tidal_request={'requested_at':1234})
        with app.test_request_context('/candidates?show=all'):
            html = render_template('candidates.html', csrf='fixture', scan={'id':'scan','state':'complete','total':1,'items':[item]})
        self.assertIn('Missing from Tidal — requested', html)
        self.assertIn('request date', html)
        self.assertIn('/plans/plan', html)
        self.assertNotIn('No unique complete edition match', html)
        self.assertNotIn('>Planned', html)
