"""Status renders saved state without performing source lookups."""
import tempfile
import unittest
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.web import create_app


class StatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = Service(Path(temp.name) / 'workflow.sqlite')
        self.client = create_app(service, 'fixture-session-secret', 'hash', 'fixture-token').test_client()

    def test_status_requires_authentication(self):
        self.assertIn(self.client.get('/status').status_code, (302, 401))

    def test_empty_status_is_read_only_and_explains_counts(self):
        response = self.client.get('/status', headers={'Authorization': 'Bearer fixture-token'})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for text in ('Status', 'Lidarr metadata freshness', 'Fresh albums', 'Legacy history', 'Library coverage', 'Tidal lookup scheduling', 'Tidal catalog activity', 'Recent Tidal lookup batches', 'these counts overlap', 'Not available yet'):
            self.assertIn(text, html)
        self.assertIn('content="30"', html)
        self.assertIn('Not cooling down', html)
        self.assertNotIn('1970-', html)
        self.assertIn('href="/status" aria-current="page"', html)
        self.assertNotIn('class="inventory-progress"', html)

    def test_template_shows_saved_activity_and_escapes_outcomes(self):
        from flask import Flask, render_template
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'src/music_upgrader/templates'))
        app.jinja_env.filters['utc_time'] = lambda value: 'UTC timestamp' if value else 'Not recorded'
        activity = {'state': 'cooling_down', 'next_wake_at': 1, 'blocked_until': 2, 'backoff_level': 2, 'last_retry_after': 23, 'activity': {'hour': {'requests': 12, 'rate_limits': 1}}, 'current_batch': {'completed': 2, 'selected': 10, 'requests': 12}, 'recent_batches': [{'created_at': 1, 'completed': 2, 'selected': 10, 'requests': 12, 'state': '<unsafe>'}]}
        with app.test_request_context('/status'):
            html = render_template('status.html', coverage={'total': 1780, 'checked': 302, 'failed': 3}, activity=activity)
        for text in ('1,780', '302', 'Cooling Down', '23 seconds', '2 / 10 albums', '&lt;Unsafe&gt;'):
            self.assertIn(text, html)

    def test_active_batch_explains_when_next_window_is_chosen(self):
        from flask import Flask, render_template
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'src/music_upgrader/templates'))
        app.jinja_env.filters['utc_time'] = lambda value: 'UTC timestamp'
        with app.test_request_context('/status'):
            html = render_template('status.html', coverage={}, activity={'state': 'working', 'next_wake_at': 1, 'blocked_until': 0})
        self.assertIn('45–90 minutes after this batch finishes', html)
        self.assertIn('Not cooling down', html)

    def test_graphs_and_provenance_keep_requests_separate(self):
        from flask import Flask, render_template
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'src/music_upgrader/templates'))
        app.jinja_env.filters['utc_time'] = lambda value: 'UTC timestamp' if value else 'Not recorded'
        row = dict(label='12:00',actual=6,estimated=31,failed=1,backlog=400,backlog_change=-9,batches=1,exhausted_batches=0,late_batches=0,rate_limits=0,observed=True)
        metrics = {'albums': {'last_day_total':37,'last_day_actual':6,'last_day_estimated':31,'oldest_at':1,'oldest_estimated':True}, 'health':{'state':'on_schedule','reason':'Next window is scheduled.'}, 'history':[row]}
        with app.test_request_context('/status'):
            html = render_template('status.html', coverage={}, activity={'activity':{'day':{'requests':23}}}, metrics=metrics)
        for text in ('Albums checked · last day (all recorded history)','Recorded timestamps · last day','Estimated timestamps · last day','Oldest check','Newest check','37','31','23','On Schedule','role="img"','Measured snapshots only'):
            self.assertIn(text,html)
        self.assertEqual(html.count('<svg '),2)
        self.assertIn('UTC timestamp · estimated',html)
        self.assertIn('href="/status?range=7d"',html)

    def test_incomplete_history_is_blank_without_coverage_indicators(self):
        from flask import Flask, render_template
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'src/music_upgrader/templates'))
        app.jinja_env.filters['utc_time'] = lambda value: 'Not recorded'
        row = dict(label='12:00',actual=0,estimated=0,failed=0,backlog=None,backlog_change=None,batches=0,exhausted_batches=0,late_batches=0,rate_limits=0,observed=False)
        with app.test_request_context('/status?range=7d'):
            html = render_template('status.html', coverage={}, activity={}, metrics={'window':'7d','history':[row],'health':{'last_progress_age_seconds':7200}})
        for text in ('Six-hour chart buckets','2.0 hours','class="chart-plot"'):
            self.assertIn(text,html)
        self.assertNotIn('chart-gap',html)
        self.assertNotIn('incomplete tracking coverage',html)
        self.assertNotIn('<circle',html)


    def test_sections_are_ordered_table_removed_and_graphs_stay_chronological(self):
        from flask import Flask, render_template
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'src/music_upgrader/templates'))
        app.jinja_env.filters['utc_time'] = lambda value: 'UTC timestamp'
        rows = [dict(label=label,actual=1,estimated=0,failed=0,backlog=10-index,backlog_version=2,backlog_change=-1,batches=1,exhausted_batches=0,late_batches=0,rate_limits=0,observed=True) for index,label in enumerate(('Earlier period','Middle period','Latest period'))]
        for window in ('24h','7d'):
            with self.subTest(window=window), app.test_request_context('/status?range='+window):
                html = render_template('status.html', coverage={}, activity={}, metrics={'window':window,'history':rows,'chart_history':rows})
                self.assertNotIn('Tidal lookup statistics over time', html)
                self.assertNotIn('Newest periods first', html)
                self.assertNotIn('Budget exhausted', html)
                self.assertLess(html.index('id="general-status"'), html.index('id="tidal-status"'))
                self.assertLess(html.index('id="tidal-status"'), html.index('id="lidarr-status"'))
                self.assertLess(html.index('Library coverage'), html.index('id="tidal-status"'))
                self.assertLess(html.index('Recent Tidal lookup batches'), html.index('id="lidarr-status"'))
                charts = html.split('<svg ')[1:]
                self.assertEqual(len(charts),2)
                for chart in charts:
                    chart = chart.split('</svg>',1)[0]
                    self.assertLess(chart.index('Earlier period'),chart.index('Middle period'))
                    self.assertLess(chart.index('Middle period'),chart.index('Latest period'))
                self.assertEqual([row['label'] for row in rows],['Earlier period','Middle period','Latest period'])

    def test_verified_legacy_and_definition_marker_remain_distinct(self):
        from flask import Flask, render_template
        app=Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'src/music_upgrader/templates'))
        app.jinja_env.filters['utc_time']=lambda value:'Eastern timestamp'
        rows=[dict(label='Legacy period',verified=0,legacy=12,estimated=2,actual=12,backlog=40,backlog_version=1,observed=True),dict(label='Current period',verified=3,legacy=0,estimated=0,actual=3,backlog=45,backlog_version=2,observed=True)]
        for window in ('24h','7d'):
            with self.subTest(window=window),app.test_request_context('/status?range='+window):
                html=render_template('status.html',coverage={},activity={},metrics={'window':window,'chart_history':rows,'backlog_transition':{'fraction':.5,'label':'Definition changed approximately 8:27 AM EST'}})
                for text in ('Tidal checks completed','Verified Tidal','Legacy / saved evidence','Estimated historical','Albums without a recorded discovery check','chart-definition-marker','approximately 8:27 AM EST','legacy no recorded attempt','awaiting first success'):
                    self.assertIn(text,html)
                self.assertNotIn('Actual dates',html)
                self.assertEqual(html.count('class="status-card chart-card"'),2)
                self.assertNotIn('<polyline',html)
                import xml.etree.ElementTree as ET
                import re
                plots=[ET.fromstring(svg) for svg in re.findall(r'<svg .*?</svg>',html,re.S)]
                self.assertEqual(len(plots),2)
                centers=[]
                for plot in plots:
                    frame=next(r for r in plot.findall('rect') if r.get('class')=='chart-plot')
                    self.assertEqual([frame.get(k) for k in ('x','y','width','height')],['0','20','800','180'])
                    self.assertFalse(any(r.get('class')=='chart-gap' for r in plot.findall('rect')))
                bars=[r for r in plots[0].findall('rect') if r.get('class')=='chart-verified']
                dots=plots[1].findall('circle')
                self.assertEqual(len(bars),len(dots))
                for bar,dot in zip(bars,dots):
                    self.assertAlmostEqual(float(bar.get('x'))+float(bar.get('width'))/2,float(dot.get('cx')))
