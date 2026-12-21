import unittest
from unittest.mock import Mock
import test_planning
from music_upgrader.planning import PlanningError


class TidalRequestTests(unittest.TestCase):
    plan = test_planning.PlanningTests.plan
    preview = test_planning.PlanningTests.preview
    confirm = test_planning.PlanningTests.confirm

    def setUp(self):
        test_planning.PlanningTests.setUp(self)
        self.metadata.tidal_request_metadata = Mock(return_value={
            'fields': dict(artist='Artist', album='Album', country='', label='', year='2017', distributor=''),
            'source': dict(album_id=1, musicbrainz_album_id='group', musicbrainz_release_id='release')})

    def test_confirmation_is_durable_idempotent_and_does_not_enable_download(self):
        plan = self.plan()
        fields = self.planning.tidal_request_preview(plan['id'], 1)['fields']
        result = self.planning.confirm_tidal_request(plan['id'], 1, fields)
        again = self.planning.confirm_tidal_request(plan['id'], 1, fields)
        self.assertEqual(result, again)
        self.assertEqual(result['pending_tidal_requests'], 1)
        self.assertEqual(len(result['albums'][0]['tidal_request_history']), 1)
        self.assertIsNone(result['albums'][0]['confirmation'])
        self.assertEqual(result['albums'][0]['state'], plan['albums'][0]['state'])
        self.assertEqual(self.planning.plan(plan['id']), result)
        preview = self.preview(plan)
        resolved = self.confirm(plan, preview)
        self.assertEqual(resolved['pending_tidal_requests'], 0)
        self.assertIsNotNone(resolved['albums'][0]['tidal_request_history'][0]['resolved_at'])

    def test_snapshot_source_survives_changed_metadata_and_network_outage(self):
        plan = self.plan()
        prepared = self.planning.tidal_request_preview(plan['id'], 1)
        self.metadata.tidal_request_metadata.side_effect = RuntimeError('offline')
        saved = self.planning.confirm_tidal_request(plan['id'], 1, prepared['fields'], prepared['source'])
        self.assertEqual(saved['albums'][0]['tidal_request']['source'], prepared['source'])
        self.assertEqual(self.planning.confirm_tidal_request(plan['id'], 1, prepared['fields']), saved)

    def test_review_required_confirmation_can_request_and_remains_pending(self):
        plan = self.plan()
        reviewed = self.confirm(plan, self.preview(plan), intent='uncertain', decision='review_required')
        prepared = self.planning.tidal_request_preview(plan['id'], 1)
        saved = self.planning.confirm_tidal_request(plan['id'], 1, prepared['fields'], prepared['source'])
        self.assertEqual(saved['pending_tidal_requests'], 1)
        self.assertEqual(saved['albums'][0]['state'], reviewed['albums'][0]['state'])
        again = self.confirm(plan, self.preview(plan), intent='uncertain', decision='review_required')
        self.assertEqual(again['pending_tidal_requests'], 1)

    def test_invalid_or_confirmed_target_cannot_record_request(self):
        plan = self.plan()
        with self.assertRaises(PlanningError): self.planning.confirm_tidal_request(plan['id'], 1, {})
        fields = self.planning.tidal_request_preview(plan['id'], 1)['fields']
        self.confirm(plan, self.preview(plan))
        with self.assertRaises(PlanningError): self.planning.confirm_tidal_request(plan['id'], 1, fields)


class RequestMetadataTests(unittest.TestCase):
    def test_labels_year_and_missing_distributor(self):
        from test_metadata import Library, Catalog
        from music_upgrader.metadata import MetadataService
        library = Library()
        album = library.album(2)
        album.update(releaseDate='2017-04-27T00:00:00Z', foreignAlbumId='group')
        album['releases'][0].update(label=['Label & Co', 'Label & Co'], foreignReleaseId='release')
        library.album = lambda aid: album
        metadata = MetadataService(library, Catalog())
        result = metadata.tidal_request_metadata(2)
        self.assertEqual(result['fields']['label'], 'Label & Co')
        self.assertEqual(result['fields']['year'], '2017')
        self.assertEqual(result['fields']['distributor'], '')
        album['releases'].append(dict(album['releases'][0]))
        self.assertEqual(metadata.tidal_request_metadata(2)['fields']['label'], '')
        self.assertEqual(metadata.tidal_request_metadata(2)['source']['musicbrainz_release_id'], '')


if __name__ == '__main__': unittest.main()
