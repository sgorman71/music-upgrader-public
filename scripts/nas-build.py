"""Build a committed source context through Portainer; optionally update stack.

Credentials come from a protected file or an explicitly selected macOS Keychain service. No registry publication or global pruning.
"""
import argparse
import json
import stat
import subprocess
from pathlib import Path
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


CONTEXT_PATHS = ("Dockerfile", "requirements.lock", "src", "migrations", ".dockerignore")

def image_tag(revision):
    import re
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected full Git commit")
    return "music-upgrader:" + revision[:12]

def source_context(revision, cwd=None):
    image_tag(revision)
    return subprocess.check_output(["git", "archive", "--format=tar", revision, *CONTEXT_PATHS], cwd=cwd)

def consume_build(response):
    steps = 0
    for line in response:
        event = json.loads(line)
        if "error" in event or "errorDetail" in event:
            raise SystemExit("NAS image build failed; inspect Portainer build output")
        # Report progress without echoing dependency/server output or credentials.
        if event.get("stream", "").startswith("Step "):
            steps += 1
            print("NAS build step " + str(steps), flush=True)
        elif event.get("status") in ("Pull complete", "Already exists"):
            print("NAS base layer ready", flush=True)



def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stack-file', type=Path, help='Complete reviewed stack manifest')
    parser.add_argument('--stack-id', type=int)
    parser.add_argument('--portainer-url', help='Portainer HTTP(S) origin, without /api')
    parser.add_argument('--endpoint-id', type=int)
    parser.add_argument('--endpoint-name', help='Expected endpoint name')
    credentials = parser.add_mutually_exclusive_group()
    credentials.add_argument('--api-key-file', type=Path)
    credentials.add_argument('--keychain-service', help='macOS Keychain service containing the API key')
    args = parser.parse_args(argv)
    from urllib.parse import urlsplit
    url = urlsplit(args.portainer_url or '')
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment:
        parser.error('--portainer-url must be an HTTP(S) origin without credentials or a path')
    args.portainer_url = args.portainer_url.rstrip('/')
    if not args.endpoint_id or args.endpoint_id < 1 or not args.endpoint_name or not args.endpoint_name.strip():
        parser.error('a positive --endpoint-id and nonempty --endpoint-name are required')
    if not args.api_key_file and not args.keychain_service:
        parser.error('--api-key-file or --keychain-service is required')
    if bool(args.stack_file) != (args.stack_id is not None) or (args.stack_id is not None and args.stack_id < 1):
        parser.error('--stack-file and a positive --stack-id must be supplied together')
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
    if subprocess.check_output(["git", "status", "--porcelain"]).strip():
        raise SystemExit("Commit relevant changes before building")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    tag = image_tag(revision)
    key = read_api_key(args)
    opener = build_opener(ProxyHandler({}), NoRedirect())
    def request(path, data=None, method="GET", content_type="application/json"):
        req = Request(args.portainer_url + "/api" + path, data=data, method=method,
                      headers={"X-API-Key": key, "Content-Type": content_type})
        return opener.open(req, timeout=1200)
    with request("/endpoints") as response:
        endpoints = json.load(response)
    if not any(e["Id"] == args.endpoint_id and e["Name"] == args.endpoint_name for e in endpoints):
        raise SystemExit("Portainer endpoint identity does not match")
    # Explicit tracked source allowlist: never archive runtime state or credentials.
    context = source_context(revision)
    with request(f"/endpoints/{args.endpoint_id}/docker/build?t=" + tag + "&rm=1", context, "POST", "application/x-tar") as response:
        consume_build(response)
    with request(f"/endpoints/{args.endpoint_id}/docker/images/" + tag + "/json") as response:
        image = json.load(response)
    print(json.dumps({"tag": tag, "image_id": image["Id"], "revision": revision}))
    if args.stack_file:
        from pathlib import Path
        manifest = Path(args.stack_file).read_text()
        if tag not in manifest:
            raise SystemExit("Reviewed stack must reference the exact local commit tag: " + tag)
        body = json.dumps({"StackFileContent": manifest, "Env": [], "Prune": False, "PullImage": False}).encode()
        with request("/stacks/" + str(args.stack_id) + f"?endpointId={args.endpoint_id}", body, "PUT") as response:
            response.read()
        print("Updated selected stack; image pulling disabled")

if __name__ == "__main__":
    main()
