"""Exercise Waitress and the Mac CLI on loopback, using disposable credentials."""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import Request, build_opener, ProxyHandler
from werkzeug.security import generate_password_hash

root = Path(__file__).resolve().parents[1]
environment = dict(os.environ, PYTHONPATH=str(root / 'src'))
with tempfile.TemporaryDirectory(prefix='music-upgrader-smoke-') as temporary:
    runtime = Path(temporary)
    values = {'admin-password-hash': generate_password_hash(secrets.token_urlsafe(32)),
              'cli-token': secrets.token_urlsafe(48), 'session-secret': secrets.token_urlsafe(48)}
    for name, value in values.items():
        path = runtime / name
        path.write_text(value)
        path.chmod(0o600)
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    server = subprocess.Popen([sys.executable, '-m', 'music_upgrader', '--database', str(runtime / 'workflow.sqlite'),
                               '--admin-password-hash-file', str(runtime / 'admin-password-hash'),
                               '--cli-token-file', str(runtime / 'cli-token'),
                               '--session-secret-file', str(runtime / 'session-secret'), '--port', str(port)],
                              env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        opener = build_opener(ProxyHandler({}))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                request = Request(url + '/api/v1/runs', headers={'Authorization': 'Bearer ' + values['cli-token']})
                with opener.open(request, timeout=1) as response:
                    assert response.status == 200
                break
            except URLError:
                if server.poll() is not None:
                    raise RuntimeError('Prototype server failed to start') from None
                time.sleep(0.1)
        else:
            raise RuntimeError('Prototype server readiness timed out')

        def cli(*arguments):
            result = subprocess.run([sys.executable, '-m', 'music_upgrader.cli', '--url', url,
                                     '--token-file', str(runtime / 'cli-token'), *arguments], env=environment,
                                    capture_output=True, timeout=30, check=True)
            return json.loads(result.stdout)

        run = cli('create', '1', '--test-run', '--idempotency-key', 'smoke-fixture')
        assert cli('create', '1', '--test-run', '--idempotency-key', 'smoke-fixture')['id'] == run['id']
        cli('confirm', run['id'], '1', '--candidate-file', str(root / 'docs' / 'example-candidate.json'))
        report = cli('execute-next', run['id'])
        assert report['state'] == 'complete'
        assert report['albums'][0]['report']['simulation'] is True
        assert report['albums'][0]['report']['outcome'] == 'review_required'
        print('Passed: live Waitress / authenticated CLI / SQLite / artifact / decode simulation.')
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
