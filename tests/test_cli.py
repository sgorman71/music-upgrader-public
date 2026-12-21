import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from music_upgrader.cli import main, NoRedirect


class Response(io.BytesIO):
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.close()


class CliTests(unittest.TestCase):
    def test_thin_authenticated_client(self):
        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / 'token'
            token.write_text('test-credential')
            token.chmod(0o600)
            requests = []
            class Opener:
                def open(self, request, timeout):
                    requests.append(request)
                    return Response(b'{"simulation":true}')
            with patch('music_upgrader.cli.build_opener', return_value=Opener()), contextlib.redirect_stdout(io.StringIO()):
                result = main(['--url', 'http://127.0.0.1:8787', '--token-file', str(token), 'create', '1', '--test-run', '--idempotency-key', 'fixture'])
            self.assertEqual(result, 0)
            self.assertEqual(requests[0].get_header('Authorization'), 'Bearer test-credential')
            self.assertEqual(json.loads(requests[0].data), {'album_ids': [1], 'test_run': True})
            self.assertEqual(requests[0].get_header('Idempotency-key'), 'fixture')

    def test_redirects_never_forward_credentials(self):
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.com'))

class PlanningCliTests(unittest.TestCase):
    def invoke(self, arguments):
        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / 'token'
            token.write_text('fixture-token')
            token.chmod(0o600)
            requests = []
            class Opener:
                def open(self, request, timeout):
                    requests.append(request)
                    return Response(b'{}')
            with patch('music_upgrader.cli.build_opener', return_value=Opener()) as build, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--url', 'http://nas:8788', '--token-file', str(token), *arguments]), 0)
            self.assertEqual(requests[0].get_header('Authorization'), 'Bearer fixture-token')
            self.assertIsInstance(build.call_args.args[0], __import__('urllib.request', fromlist=['ProxyHandler']).ProxyHandler)
            self.assertEqual(build.call_args.args[0].proxies, {})
            self.assertIs(build.call_args.args[1], NoRedirect)
            return requests[0]

    def test_library_queries(self):
        from urllib.parse import urlsplit, parse_qs
        request = self.invoke(['library-artists', '--query', 'A & B', '--refresh'])
        self.assertEqual(urlsplit(request.full_url).path, '/api/v1/library/artists')
        self.assertEqual(parse_qs(urlsplit(request.full_url).query), {'query':['A & B'], 'refresh':['true']})
        request = self.invoke(['library-albums', '--artist-id', '3', '--query', 'Album'])
        self.assertIn('artist_id=3', request.full_url)
        self.assertEqual(request.get_method(), 'GET')

    def test_plan_commands(self):
        request = self.invoke(['plan-create', '3', '--test-run', '--idempotency-key', 'create-once'])
        self.assertEqual(request.full_url, 'http://nas:8788/api/v1/plans')
        self.assertEqual(json.loads(request.data), {'album_ids':[3], 'test_run':True})
        self.assertEqual(request.get_header('Idempotency-key'), 'create-once')
        self.assertEqual(self.invoke(['plan-list']).full_url, 'http://nas:8788/api/v1/plans')
        self.assertEqual(self.invoke(['plan-show', 'plan/id']).full_url, 'http://nas:8788/api/v1/plans/plan%2Fid')

    def test_edition_commands_use_shared_contract(self):
        request = self.invoke(['edition-search', 'plan', '3', '--query', 'Edition', '--offset', '20'])
        self.assertIn('/api/v1/plans/plan/albums/3/editions?', request.full_url)
        self.assertIn('offset=20', request.full_url)
        self.assertIn('query=Edition', request.full_url)
        request = self.invoke(['edition-preview', 'plan', '3', '8', '--refresh'])
        self.assertIn('/editions/8?refresh=true', request.full_url)
        request = self.invoke(['edition-confirm', 'plan', '3', '--snapshot-id', 'snapshot', '--revision', '2', '--intent', 'different_release', '--reason', 'Chosen release', '--decision', 'review_required', '--idempotency-key', 'confirm-once'])
        self.assertTrue(request.full_url.endswith('/api/v1/plans/plan/albums/3/confirm'))
        self.assertEqual(json.loads(request.data), {'snapshot_id':'snapshot','revision':2,'intent':'different_release','reason':'Chosen release','decision':'review_required'})
        self.assertEqual(request.get_header('Idempotency-key'), 'confirm-once')

    def test_url_and_token_protections_apply_to_new_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            token=Path(directory)/'token';token.write_text('fixture');token.chmod(0o644)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(['--url','http://nas','--token-file',str(token),'plan-list'])
            token.chmod(0o600)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(['--url','http://user:secret@nas','--token-file',str(token),'plan-list'])

class ReviewCliTests(unittest.TestCase):
    invoke = PlanningCliTests.invoke
    def test_import_decisions_use_authenticated_api(self):
        request=self.invoke(['import-accept','plan','job'])
        self.assertTrue(request.full_url.endswith('/plans/plan/downloads/job/accept'))
        self.assertEqual(json.loads(request.data),{})
        request=self.invoke(['import-reject','plan','job','--reason','Same quality'])
        self.assertEqual(json.loads(request.data),{'reason':'Same quality'})
        self.assertEqual(self.invoke(['import-status','plan','job']).get_method(),'GET')
    def test_plan_edit_and_lifecycle(self):
        request=self.invoke(['plan-edit','plan','--revision','2','--name','My plan','--add-album','7','--normal-run'])
        self.assertEqual(json.loads(request.data),{'revision':2,'title':'My plan','add_ids':[7],'remove_ids':[],'test_run':False})
        self.assertTrue(self.invoke(['plan-abandon','plan']).full_url.endswith('/plans/plan/abandon'))
    def test_explicit_rejected_retry(self):
        request=self.invoke(['downloads-start','plan','--retry-rejected'])
        self.assertEqual(json.loads(request.data),{'retry_rejected':True})


class CandidateCliTests(unittest.TestCase):
    invoke = PlanningCliTests.invoke
    def test_saved_candidate_workflows_use_same_api(self):
        request = self.invoke(['candidates-find', '--include-previous'])
        self.assertEqual(json.loads(request.data), {'include_previous': True})
        self.assertTrue(request.full_url.endswith('/api/v1/candidates/scans'))
        self.assertEqual(self.invoke(['candidates-show']).get_method(), 'GET')
        self.assertTrue(self.invoke(['candidates-resume', 'scan']).full_url.endswith('/scan/resume'))
        self.assertEqual(json.loads(self.invoke(['candidates-plan', 'scan', '7', '8']).data), {'album_ids': [7, 8]})


class CandidateDateCliTests(unittest.TestCase):
    invoke = PlanningCliTests.invoke
    def test_candidate_date_options_use_shared_query(self):
        from urllib.parse import urlsplit, parse_qs
        request=self.invoke(['candidates-show','scan','--checked-from','2026-12-20','--checked-to','2026-12-21','--check-status','failed','--sort','last_checked','--direction','desc'])
        self.assertEqual(parse_qs(urlsplit(request.full_url).query), {'checked_from':['2026-12-20'],'checked_to':['2026-12-21'],'check_status':['failed'],'sort':['last_checked'],'direction':['desc']})
