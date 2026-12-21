"""Terminal history and consistently visible plan actions."""
import unittest
from pathlib import Path
from flask import Flask,render_template
class HistoryPlansUiTests(unittest.TestCase):
 def setUp(self):
  self.app=Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'src/music_upgrader/templates'))
  self.app.jinja_env.filters['utc_time']=lambda v:'Eastern date'
 def test_history_outcome_once_and_deletion(self):
  row=dict(history_id='job:1',run_id='run',artist='Artist',title='Album',outcome='Imported',occurred_at=1,verification='eligible',reason='')
  with self.app.test_request_context('/history'):
   html=render_template('history.html',attempts=[row],runs=[{'state':'simulation'}],csrf='token')
  self.assertEqual(html.count('Imported'),1)
  self.assertIn('/history/job%3A1/delete',html)
  self.assertIn('name="csrf" value="token"',html)
  for text in ('Awaiting decision','Simulation history','Accepted'):
   self.assertNotIn(text,html)
 def test_plans_actions_order_and_active_only(self):
  plan=dict(id='active',title='Active plan',lifecycle='active',confirmed_count=0,review_required_count=0,remaining_count=1,created_at=1)
  archived=dict(plan,id='archived',title='Archived plan',lifecycle='archived')
  with self.app.test_request_context('/plans?view=history'):
   html=render_template('plans.html',plans=[plan,archived],drafts=[],csrf='token')
  self.assertIn('Active plan',html);self.assertNotIn('Archived plan',html)
  for text in ('More actions','<details>','Archived and abandoned'):
   self.assertNotIn(text,html)
  actions=html[html.index('class="plan-row-actions"'):]
  labels=['Open plan','Edit','Abandon plan','Archive plan']
  self.assertEqual(sorted(labels,key=actions.index),labels)
  self.assertEqual(actions.count('class="plan-action"'),4)
  nav=html[html.index('<nav aria-label="Main navigation">'):html.index('</nav>')]
  labels=['Status','Candidates','Plans','History','Library','Settings']
  self.assertEqual(sorted(labels,key=nav.index),labels)

 def test_plan_views_separate_pending_only_and_keep_mixed_active(self):
  base=dict(lifecycle='active',confirmed_count=0,review_required_count=0,remaining_count=1,created_at=1)
  plans=[dict(base,id='active',title='Ordinary work',pending_tidal_requests=0,albums=[{}]),dict(base,id='pending',title='Waiting request',pending_tidal_requests=1,albums=[{}]),dict(base,id='mixed',title='Mixed work',pending_tidal_requests=1,albums=[{},{}])]
  for url,present,absent in [('/plans',['Ordinary work','Mixed work'],['Waiting request']),('/plans?tidal_requests=pending',['Waiting request','Mixed work'],['Ordinary work'])]:
   with self.app.test_request_context(url):
    html=render_template('plans.html',plans=plans,drafts=[],csrf='token')
   for title in present:self.assertIn(title,html)
   for title in absent:self.assertNotIn(title,html)
   self.assertNotIn('All plans',html)
   self.assertIn('aria-current="page"',html)

 def test_only_status_template_contains_automatic_refresh(self):
  root=Path(__file__).resolve().parents[1]/'src/music_upgrader'
  for path in (root/'templates').glob('*.html'):
   with self.subTest(template=path.name):
    self.assertEqual('http-equiv="refresh"' in path.read_text(),path.name=='status.html')
  for name in ('candidates.js','plan-actions.js'):
   script=(root/'static'/name).read_text()
   self.assertNotIn('location.reload',script)
   self.assertNotIn('setTimeout',script)
