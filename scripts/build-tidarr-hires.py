"""Build the approved upstream Tidarr authentication fix through Portainer."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
from urllib.request import urlopen, Request, build_opener, ProxyHandler, HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


BASE = '92ca49ef19b6af7fc40ee616bd563c14d8902cac'
PATCH = 'd8a9e7703ccc4cbae35cf848075192e17ed3a363'
ROOT = Path(__file__).resolve().parents[1]


def prepare_source(destination, source_bytes, patch_bytes):
    with tarfile.open(fileobj=io.BytesIO(source_bytes), mode='r:gz') as archive:
        archive.extractall(destination, filter='data')
    source = destination / ('tidarr-' + BASE)
    # Keep upstream auth/UI/tests only; preserve current source outside those paths.
    sections = patch_bytes.decode().split('diff --git ')[1:]
    selected = []
    downloader = None
    for section in sections:
        name = section.splitlines()[0].split(' b/', 1)[1]
        if name == 'api/src/services/tiddl.ts':
            downloader = 'diff --git ' + section
        elif name.startswith(('api/', 'app/')) and name != 'api/package.json':
            selected.append('diff --git ' + section)
    subprocess.run(['git', 'apply', '-'], input=''.join(selected).encode(), cwd=source, check=True, capture_output=True)
    # Only the two context hunks reviewed in the preflight need rebasing.
    result = subprocess.run(['git', 'apply', '--reject', '-'], input=downloader.encode(), cwd=source, capture_output=True)
    rejected = source / 'api/src/services/tiddl.ts.rej'
    if result.returncode != 1 or not rejected.exists():
        raise ValueError('Unexpected upstream patch compatibility; review required')
    rejects = rejected.read_text()
    if len([line for line in rejects.splitlines() if line.startswith('@@ ')]) != 2 or 'classifyTiddlLine' in rejects:
        raise ValueError('Unexpected rejected hunks; review required')
    path = source / 'api/src/services/tiddl.ts'
    text = path.read_text()
    imports = '''import {
  ATMOS_TIDDL_PATH,
  getAtmosAuth,
  getTiddlEnvironment,
  hasAtmosAuth,
  isPkceAuth,
  needsTokenRefresh,
  prepareAtmosProfile,
  refreshPkceAuth,
  selectTidalProfile,
  TidalProfile,
} from "./tidal-pkce";

'''
    anchor = '// Constants\n'
    assert text.count(anchor) == 1
    text = text.replace(anchor, imports + anchor, 1)
    anchor = '  const child = spawn(TIDDL_BINARY, args, {'
    assert text.count(anchor) == 1
    text = text.replace(anchor, '  const profile = selectTidalProfile(item.atmosFilter);\n  const auth = profile === "atmos" ? getAtmosAuth() : config.auth;\n\n' + anchor, 1)
    assert text.count('      ...process.env,') == 1
    text = text.replace('      ...process.env,', '      ...getTiddlEnvironment(auth, profile),', 1)
    assert 'classifyTiddlLine' in text and 'LANG: "C.UTF-8"' in text and 'LC_ALL: "C.UTF-8"' in text
    path.write_text(text)
    rejected.unlink()
    package = source / 'api/package.json'
    data = json.loads(package.read_text())
    data['scripts']['test'] = 'tsc --project ./tsconfig.test.json && node dist-test/src/services/tidal-pkce.test.js'
    package.write_text(json.dumps(data, indent=2) + '\n')
    (source / 'Dockerfile').write_bytes((ROOT / 'docker/tidarr-hires.Dockerfile').read_bytes())
    return source



def build_context(source):
    context = io.BytesIO()
    with tarfile.open(fileobj=context, mode='w') as archive:
        for path in sorted(source.iterdir()):
            if path.name in ('api','app','Dockerfile','package.json','pnpm-lock.yaml','pnpm-workspace.yaml'):
                archive.add(path, arcname=path.name)
    return context.getvalue()



def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--portainer-url', help='Portainer HTTP(S) origin, without /api')
    parser.add_argument('--endpoint-id', type=int)
    parser.add_argument('--endpoint-name', help='Expected endpoint name')
    credentials = parser.add_mutually_exclusive_group()
    credentials.add_argument('--api-key-file', type=Path)
    credentials.add_argument('--keychain-service', help='macOS Keychain service containing the API key')
    args = parser.parse_args(argv)
    if not args.prepare_only:
        from urllib.parse import urlsplit
        url = urlsplit(args.portainer_url or '')
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment:
            parser.error('--portainer-url must be an HTTP(S) origin without credentials or a path')
        args.portainer_url = args.portainer_url.rstrip('/')
        if not args.endpoint_id or args.endpoint_id < 1 or not args.endpoint_name or not args.endpoint_name.strip():
            parser.error('a positive --endpoint-id and nonempty --endpoint-name are required')
        if not args.api_key_file and not args.keychain_service:
            parser.error('--api-key-file or --keychain-service is required')

    return args


def read_api_key(args):
    if args.api_key_file:
        info = args.api_key_file.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError('API-key files must be regular files accessible only to their owner')
        key = args.api_key_file.read_text().strip()
    else:
        key = subprocess.check_output(['security', 'find-generic-password', '-s', args.keychain_service, '-w'], text=True).strip()
    if not key or any(c.isspace() for c in key):
        raise SystemExit('API key must be nonempty and contain no whitespace')
    return key


def main():
    args = parse_args()
    with urlopen('https://codeload.github.com/cstaelen/tidarr/tar.gz/' + BASE, timeout=60) as response:
        source_bytes = response.read()
    with urlopen('https://github.com/cstaelen/tidarr/commit/' + PATCH + '.patch', timeout=30) as response:
        patch_bytes = response.read()
    with tempfile.TemporaryDirectory(prefix='tidarr-hires-') as directory:
        source = prepare_source(Path(directory), source_bytes, patch_bytes)
        print('Pinned source and adapted upstream patch prepared', flush=True)
        if args.prepare_only:
            return
        tag = 'tidarr-local:hires-' + PATCH[:12]
        key = read_api_key(args)
        opener = build_opener(ProxyHandler({}), NoRedirect())
        origin = args.portainer_url + '/api'
        def request(path, data=None):
            return opener.open(Request(origin + path, data=data, headers={'X-API-Key':key,'Content-Type':'application/x-tar'}), timeout=1200)
        with request('/endpoints') as response:
            if not any(e['Id'] == args.endpoint_id and e['Name'] == args.endpoint_name for e in json.load(response)):
                raise SystemExit('Portainer endpoint identity does not match')
        context = build_context(source)
        with request(f'/endpoints/{args.endpoint_id}/docker/build?t='+tag+'&rm=1', context) as response:
            for line in response:
                event = json.loads(line)
                if event.get('error') or event.get('errorDetail'):
                    print(json.dumps({'build_error':event.get('error') or event['errorDetail'].get('message')}), flush=True)
                    raise SystemExit('Tidarr build failed; no deployment performed')
                stream = event.get('stream','')
                if stream.startswith('Step ') or any(x in stream for x in ('# tests ', '# pass ', '# fail ', 'built in', 'error TS', 'ERR_PNPM')):
                    print(stream.strip(), flush=True)
        with request(f'/endpoints/{args.endpoint_id}/docker/images/'+tag+'/json') as response:
            image = json.load(response)
        print(json.dumps({'tag':tag,'image_id':image['Id'],'base_commit':BASE,'patch_commit':PATCH,'source_sha256':hashlib.sha256(source_bytes).hexdigest()}))

if __name__ == '__main__':
    main()
