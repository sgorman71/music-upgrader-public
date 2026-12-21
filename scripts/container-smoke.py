"""Container-only contract checks and disposable HTTP restart test."""
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import Request, ProxyHandler, build_opener


def check_contract(root=Path('/app'), state=Path('/state')):
    if os.getuid() == 0 or os.getgid() == 0:
        raise RuntimeError('Unexpected runtime identity')
    for path in (root, root / 'src', root / 'migrations'):
        if os.access(path, os.W_OK):
            raise RuntimeError('Application paths must not be writable')
    if not os.access(state, os.W_OK):
        raise RuntimeError('State directory must be writable')
    with sqlite3.connect(':memory:') as db:
        if db.execute("SELECT json_valid('{}')").fetchone()[0] != 1:
            raise RuntimeError('SQLite JSON support unavailable')
        db.execute('PRAGMA foreign_keys=ON')
        if db.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
            raise RuntimeError('SQLite foreign keys unavailable')


def smoke():
    from werkzeug.security import generate_password_hash
    from music_upgrader.__main__ import read_secret
    check_contract()
    with tempfile.TemporaryDirectory(prefix='container-check-', dir='/state') as temporary:
        runtime = Path(temporary)
        values = {'admin-password-hash': generate_password_hash(secrets.token_urlsafe(32)),
                  'cli-token': secrets.token_urlsafe(48), 'session-secret': secrets.token_urlsafe(48)}
        for name, value in values.items():
            path = runtime / name
            path.write_text(value)
            path.chmod(0o400)
            if read_secret(path) != value:
                raise RuntimeError('Protected-file read failed')
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        url = f'http://127.0.0.1:{port}/api/v1/runs'
        opener = build_opener(ProxyHandler({}))
        command = [sys.executable, '-m', 'music_upgrader', '--database', str(runtime / 'workflow.sqlite'), '--port', str(port)]
        for name in values:
            command += ['--' + name + '-file', str(runtime / name)]

        def api(data=None):
            request = Request(url, headers={'Authorization': 'Bearer ' + values['cli-token'], 'Content-Type': 'application/json'},
                              data=json.dumps(data).encode() if data is not None else None)
            with opener.open(request, timeout=2) as response:
                return json.load(response)

        saved = None
        for cycle in range(2):
            server = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    try:
                        runs = api()
                        break
                    except URLError:
                        if server.poll() is not None:
                            raise RuntimeError('Container server stopped before readiness') from None
                        time.sleep(0.1)
                else:
                    raise RuntimeError('Container server readiness timed out')
                with opener.open(f'http://127.0.0.1:{port}/login', timeout=2) as response:
                    if b'Log in' not in response.read():
                        raise RuntimeError('Runtime login template was not rendered')
                if cycle == 0:
                    saved = api({'album_ids': [1], 'test_run': True})['id']
                elif not any(run['id'] == saved for run in runs):
                    raise RuntimeError('SQLite state did not survive server restart')
            finally:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
        print('Passed: non-root identity, immutable app, writable state, protected files, SQLite and HTTP restart.')


if __name__ == '__main__':
    smoke()
