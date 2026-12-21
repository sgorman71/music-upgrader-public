import io
import json
import tempfile
import unittest
from music_upgrader.worker import TidarrWorker

class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()

class TidarrWorkerTests(unittest.TestCase):
    def test_submit_ordinary_max_without_global_changes(self):
        calls=[]
        def transport(request,timeout):
            calls.append(request)
            return Response(b'Created')
        with tempfile.TemporaryDirectory() as root:
            worker=TidarrWorker('http://nas:8484',root,transport=transport)
            self.assertEqual(worker.submit({'attempt_id':'app-job','tidal_album_id':123,'confirmation':{'tidal':{'artist':'Artist','title':'Album'}}}),{'id':'app-job'})
        item=json.loads(calls[0].data)['item']
        self.assertEqual(item['quality'],'max')
        self.assertEqual(item['atmosFilter'],'none')
        self.assertNotIn('source',item)
        self.assertEqual(calls[0].full_url,'http://nas:8484/api/save')

    def test_running_and_missing_jobs(self):
        with tempfile.TemporaryDirectory() as root:
            worker=TidarrWorker('http://nas:8484',root,transport=lambda r,timeout:Response(json.dumps({'total':1,'queue':[{'id':'job','status':'download'}]}).encode()))
            self.assertEqual(worker.observe('job')['state'],'running')
            with self.assertRaisesRegex(ValueError,'missing'):
                worker.observe('other')

    def test_finished_without_files_requires_review(self):
        with tempfile.TemporaryDirectory() as root:
            worker=TidarrWorker('http://nas:8484',root,transport=lambda r,timeout:Response(json.dumps({'total':1,'queue':[{'id':'job','status':'finished','artist':'Artist','title':'Album'}]}).encode()))
            with self.assertRaisesRegex(ValueError,'missing or ambiguous'):
                worker.observe('job')

    def test_reject_credentials_in_origin(self):
        with self.assertRaises(ValueError):TidarrWorker('http://secret@nas','/tmp')

    def test_restart_discovers_finished_output(self):
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root:
            album=Path(root)/'Artist'/'2021 - Album'
            album.mkdir(parents=True)
            (album/'01. Song.flac').write_bytes(b'audio')
            transport=lambda r,timeout:Response(json.dumps({'total':1,'queue':[{'id':'persisted','status':'finished','artist':'Artist','title':'Album'}]}).encode())
            tags={'album':['Album'],'albumartist':['Artist'],'discnumber':['1'],'tracknumber':['1/7'],'title':['Song']}
            with patch('mutagen.File',return_value=SimpleNamespace(tags=tags)):
                result=TidarrWorker('http://nas:8484',root,transport=transport).observe('persisted')
            self.assertEqual(result['workspace'],str(album))
            self.assertEqual(result['tracks'][0]['track_number'],1)
            self.assertTrue((album/'01. Song.flac').exists())

    def test_temporary_usage_excludes_other_jobs(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            for name in ('ours','other'):
                directory=Path(root)/name
                directory.mkdir()
                (directory/'track.flac').write_bytes(b'123')
            worker=TidarrWorker('http://nas:8484',root,processing_root=root)
            self.assertEqual(worker.tracked_usage_bytes(['ours']),3)

    def test_terminal_failure_is_not_an_uncertain_submission(self):
        with tempfile.TemporaryDirectory() as root:
            worker=TidarrWorker('http://nas:8484',root,transport=lambda r,timeout:Response(json.dumps({'total':1,'queue':[{'id':'job','status':'error','loading':False}]}).encode()))
            self.assertEqual(worker.observe('job'),{'state':'failed','writer_complete':True})
