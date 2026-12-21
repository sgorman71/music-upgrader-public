import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from test_ui import BrowserFlowTests, Planning


class TidalRequestUITests(unittest.TestCase):
    setUp = BrowserFlowTests.setUp

    def test_prepare_prefills_without_recording_submission(self):
        fields = dict(artist='Artist & name', album='Album', country='United States of America', label='Label & Co', year='2017', distributor='')
        source = dict(album_id=7, musicbrainz_album_id='group', musicbrainz_release_id='release')
        with patch.object(Planning, 'tidal_request_preview', return_value={'fields': fields, 'source': source}, create=True) as preview, patch.object(Planning, 'confirm_tidal_request', create=True) as confirm:
            self.assertIn('Request a Tidal add', self.client.get('/plans/plan/albums/7/tidal-request').text)
            result = self.client.post('/plans/plan/albums/7/tidal-request', data=dict(fields, csrf=self.csrf, action='prepare'))
            self.assertEqual(result.status_code, 200)
            import html, re
            link = html.unescape(re.search(r'href="(https://airtable.com/[^\"]+)"', result.text).group(1))
            values = parse_qs(urlsplit(link).query)
            self.assertEqual(values['prefill_Do you happen to know who is record label is?'], ['Label & Co'])
            self.assertEqual(values['prefill_...or the release year?'], ['2017'])
            self.assertNotIn('prefill_...or the distributor?', values)
            self.assertIn('I submitted the request', result.text)
            confirm.assert_not_called()
            preview.side_effect = AssertionError('Confirmation must work without Lidarr')
            result = self.client.post('/plans/plan/albums/7/tidal-request', data=dict(fields, csrf=self.csrf, action='confirm', prepared_token=html.unescape(re.search(r'name="prepared_token" value="([^"]+)"', result.text).group(1))))
            self.assertEqual(result.location, '/plans/plan')
            confirm.assert_called_once_with('plan', 7, fields, source=source)

    def test_submission_requires_csrf(self):
        response = self.client.post('/plans/plan/albums/7/tidal-request', data={'action': 'confirm'})
        self.assertEqual(response.status_code, 403)
