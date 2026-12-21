"""A UI redesign must preserve real form actions and workflow status."""
import tempfile
import unittest
from pathlib import Path
from werkzeug.security import generate_password_hash
from music_upgrader.workflow import Service
from music_upgrader.planning import PlanningService
from music_upgrader.web import create_app
from m4_fixtures import MetadataFixture


class DesignWorkflowTests(unittest.TestCase):
    def test_reviewed_uncertain_edition_is_not_labelled_as_matching(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = Service(Path(temporary) / 'db.sqlite')
            metadata = MetadataFixture()
            planning = PlanningService(service, metadata)
            plan = planning.create_plan([1])
            preview = planning.preview_edition(plan['id'], 1, 11)
            planning.confirm_edition(plan['id'], 1, preview['snapshot_id'], preview['revision'],
                'different_release', reason='Intentional alternate edition')
            client = create_app(service, 'session', generate_password_hash('fixture'), 'token', metadata).test_client()
            response = client.get('/plans/' + plan['id'], headers={'Authorization': 'Bearer token'})
            self.assertEqual(response.status_code, 200)
            self.assertIn('Edition selected — review blocked readiness', response.text)
            self.assertIn('Confirm the same edition or choose another release.', response.text)
            self.assertNotIn('Matching…', response.text)
            self.assertIn('name="csrf"', response.text)
            self.assertIn('/static/plan-actions.js', response.text)
