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
