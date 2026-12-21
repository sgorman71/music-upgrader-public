"""Ordinary Tidarr HTTP queue to staged-file report, without touching a library."""
import json
import tempfile
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import mutagen
from music_upgrader.acquisition import AcquisitionService
from music_upgrader.planning import PlanningService
from music_upgrader.worker import TidarrWorker
from music_upgrader.workflow import Service
from m4_fixtures import MetadataFixture

class AcquisitionIntegrationTests(unittest.TestCase):
    def test_http_submission_restart_and_verification_in_place(self):
        queue, calls = [], []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def send(self, code, payload):
                self.send_response(code); self.end_headers(); self.wfile.write(payload)
            def do_GET(self):
                payload = {'total': len(queue), 'queue': queue} if self.path.startswith('/api/queue/list') else {'isPaused':False}
                self.send(200, json.dumps(payload).encode())
            def do_POST(self):
                calls.append(self.path)
                item = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['item']
                queue.append(dict(item, status='download'))
                self.send(201, b'Created')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); staging = root/'staging'
                album = staging/'Fixture artist'/'2000 - Edition'; album.mkdir(parents=True)
                service = Service(root/'workflow.sqlite'); planning = PlanningService(service, MetadataFixture())
                plan = planning.create_plan([1], test_run=True)
                preview = planning.preview_edition(plan['id'], 1, 11)
                planning.confirm_edition(plan['id'], 1, preview['snapshot_id'], preview['revision'], 'same_edition')
                origin = 'http://127.0.0.1:' + str(server.server_port)
                acquisition = AcquisitionService(service, planning, TidarrWorker(origin, staging))
                acquisition.start(plan['id'], 'one-explicit-start'); acquisition.step()
                self.assertEqual(calls, ['/api/save'])
                self.assertEqual(queue[0]['quality'], 'max'); self.assertEqual(queue[0]['atmosFilter'], 'none')
                self.assertNotIn('source', queue[0])
                acquisition = AcquisitionService(service, planning, TidarrWorker(origin, staging))
                acquisition.step(); self.assertEqual(len(calls), 1)
                audio = album/'01. Track.wav'
                with wave.open(str(audio), 'wb') as output:
                    output.setnchannels(2); output.setsampwidth(2); output.setframerate(44100); output.writeframes(b'\0'*400)
                (album/'cover.jpg').write_bytes(b'cover'); queue[0]['status'] = 'finished'
                real_file = mutagen.File
                tags = {'album':['Edition'],'albumartist':['Fixture artist'],'discnumber':['1'],'tracknumber':['1'],'title':['Track']}
                def tagged_file(path, *args, **kwargs):
                    return SimpleNamespace(tags=tags) if kwargs.get('easy') else real_file(path, *args, **kwargs)
                with patch('mutagen.File', side_effect=tagged_file): acquisition.step()
                status = acquisition.status(plan['id'])
                self.assertEqual(status['state'], 'complete'); self.assertEqual(status['jobs'][0]['state'], 'complete')
                report = status['jobs'][0]['report']; self.assertEqual(len(report['tracks']), 1)
                self.assertEqual(report['tracks'][0]['delivered']['codec'], 'wav')
                self.assertEqual(report['tracks'][0]['delivered']['sample_rate_hz'], 44100)
                self.assertEqual(len(calls), 1); self.assertTrue(audio.exists()); self.assertTrue((album/'cover.jpg').exists())
                self.assertFalse(any(service.artifact_root.rglob('*.wav')))
                self.assertEqual(len(list(service.artifact_root.glob('*/manifest.json'))), 1)
                with self.assertRaises(ValueError): acquisition.start(plan['id'], 'different-key')
        finally:
            server.shutdown(); server.server_close(); thread.join()
