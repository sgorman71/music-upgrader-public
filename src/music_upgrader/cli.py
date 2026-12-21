"""Thin API client; credentials are read from a protected file."""
import argparse
import json
from pathlib import Path
import sys
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import HTTPError, URLError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description='Music upgrader NAS API client')
    parser.add_argument('--url', required=True)
    parser.add_argument('--token-file', required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('list')
    create = commands.add_parser('create')
    create.add_argument('album_ids', nargs='+', type=int)
    create.add_argument('--test-run', action='store_true')
    create.add_argument('--idempotency-key')
    for name in ('show', 'execute-next', 'confirm', 'pause'):
        command = commands.add_parser(name)
        command.add_argument('run_id')
        if name == 'confirm':
            command.add_argument('album_id')
            command.add_argument('--candidate-file', required=True)
    artists = commands.add_parser('library-artists')
    artists.add_argument('--query', default='')
    artists.add_argument('--refresh', action='store_true')
    albums = commands.add_parser('library-albums')
    albums.add_argument('--artist-id', type=int, required=True)
    albums.add_argument('--query', default='')
    albums.add_argument('--refresh', action='store_true')
    plan = commands.add_parser('plan-create')
    plan.add_argument('album_ids', nargs='+', type=int)
    plan.add_argument('--test-run', action='store_true')
    plan.add_argument('--idempotency-key')
    commands.add_parser('plan-list')
    show = commands.add_parser('plan-show')
    show.add_argument('plan_id')
    for name in ('edition-search', 'edition-preview', 'edition-confirm'):
        command = commands.add_parser(name)
        command.add_argument('plan_id')
        command.add_argument('album_id', type=int)
        if name == 'edition-search':
            command.add_argument('--query')
            command.add_argument('--offset', type=int, default=0)
            command.add_argument('--refresh', action='store_true')
        elif name == 'edition-preview':
            command.add_argument('tidal_id', type=int)
            command.add_argument('--refresh', action='store_true')
        else:
            command.add_argument('--snapshot-id', required=True)
            command.add_argument('--revision', required=True, type=int)
            command.add_argument('--intent', required=True, choices=('same_edition', 'different_release', 'uncertain'))
            command.add_argument('--reason', default='')
            command.add_argument('--decision', default='confirmed', choices=('confirmed', 'review_required'))
            command.add_argument('--idempotency-key')
    for name in ('downloads-status', 'downloads-start', 'downloads-pause', 'downloads-resume', 'downloads-reconcile'):
        command = commands.add_parser(name)
        command.add_argument('plan_id')
        if name == 'downloads-start':
            command.add_argument('--idempotency-key')
            command.add_argument('--retry-rejected', action='store_true')
    for name in ('import-status', 'import-accept', 'import-reject', 'import-cleanup'):
        command = commands.add_parser(name)
        command.add_argument('plan_id')
        command.add_argument('job_id')
        if name == 'import-reject': command.add_argument('--reason', default='')
    for name in ('plan-edit', 'plan-abandon', 'plan-archive'):
        command = commands.add_parser(name)
        command.add_argument('plan_id')
        if name == 'plan-edit':
            command.add_argument('--revision', required=True, type=int)
            command.add_argument('--name')
            command.add_argument('--add-album', action='append', type=int, default=[])
            command.add_argument('--remove-album', action='append', type=int, default=[])
            scope = command.add_mutually_exclusive_group()
            scope.add_argument('--test-run', dest='edit_test_run', action='store_const', const=True)
            scope.add_argument('--normal-run', dest='edit_test_run', action='store_const', const=False)
            command.set_defaults(edit_test_run=None)
    find = commands.add_parser('candidates-find')
    find.add_argument('--include-previous', action='store_true')
    show_candidates = commands.add_parser('candidates-show')
    show_candidates.add_argument('scan_id', nargs='?')
    for field in ('quality','codec','bits','rate','sort','direction','check_status','checked','checked_from','checked_to'):
        show_candidates.add_argument('--' + field.replace('_', '-'))
    resume_candidates = commands.add_parser('candidates-resume')
    resume_candidates.add_argument('scan_id')
    candidate_plan = commands.add_parser('candidates-plan')
    candidate_plan.add_argument('scan_id')
    candidate_plan.add_argument('album_ids', type=int, nargs='+')
    retry_candidates = commands.add_parser('candidates-recheck')
    retry_candidates.add_argument('scan_id')
    retry_candidates.add_argument('album_ids', type=int, nargs='+')
    args = parser.parse_args(argv)
    from urllib.parse import urlsplit, quote, urlencode
    parsed = urlsplit(args.url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        parser.error('Use a plain HTTP(S) coordinator URL without credentials')
    path, data = '/api/v1/runs', None
    if args.command.startswith('candidates-'):
        path = '/api/v1/candidates/scans'
        if args.command == 'candidates-find':
            data = {'include_previous': args.include_previous}
        elif getattr(args, 'scan_id', None):
            path += '/' + quote(args.scan_id, safe='')
            if args.command == 'candidates-resume':
                path += '/resume'
                data = {}
            elif args.command == 'candidates-recheck':
                path += '/retry'
                data = {'album_ids': args.album_ids}
            elif args.command == 'candidates-plan':
                path += '/plans'
                data = {'album_ids': args.album_ids}
        if args.command == 'candidates-show':
            filters = {field: getattr(args, field) for field in ('quality','codec','bits','rate','sort','direction','check_status','checked','checked_from','checked_to') if getattr(args, field)}
            if filters: path += '?' + urlencode(filters)
    elif args.command.startswith('import-'):
        action = args.command.removeprefix('import-')
        path = '/api/v1/plans/' + quote(args.plan_id, safe='') + '/downloads/' + quote(args.job_id, safe='') + '/' + action
        if action != 'status':
            data = {'reason': args.reason} if action == 'reject' else {}
    elif args.command in ('plan-edit', 'plan-abandon', 'plan-archive'):
        path = '/api/v1/plans/' + quote(args.plan_id, safe='') + '/' + args.command.removeprefix('plan-')
        data = {}
        if args.command == 'plan-edit':
            data = {'revision': args.revision, 'add_ids': args.add_album, 'remove_ids': args.remove_album}
            if args.name is not None: data['title'] = args.name
            if args.edit_test_run is not None: data['test_run'] = args.edit_test_run
    elif args.command.startswith('downloads-'):
        path = '/api/v1/plans/' + quote(args.plan_id, safe='') + '/downloads'
        action = args.command.removeprefix('downloads-')
        if action != 'status':
            path += '/' + action
            data = {'retry_rejected': True} if getattr(args, 'retry_rejected', False) else {}
    elif args.command in ('library-artists', 'library-albums'):
        path = '/api/v1/library/' + ('artists' if args.command == 'library-artists' else 'albums')
        query = {'query': args.query, 'refresh': str(args.refresh).lower()}
        if args.command == 'library-albums':
            query['artist_id'] = args.artist_id
        path += '?' + urlencode(query)
    elif args.command in ('plan-create', 'plan-list', 'plan-show'):
        path = '/api/v1/plans'
        if args.command == 'plan-create':
            data = {'album_ids': args.album_ids, 'test_run': args.test_run}
        elif args.command == 'plan-show':
            path += '/' + quote(args.plan_id, safe='')
    elif args.command.startswith('edition-'):
        path = '/api/v1/plans/' + quote(args.plan_id, safe='') + '/albums/' + quote(str(args.album_id), safe='')
        if args.command == 'edition-confirm':
            path += '/confirm'
            data = {'snapshot_id': args.snapshot_id, 'revision': args.revision,
                    'intent': args.intent, 'reason': args.reason, 'decision': args.decision}
        else:
            path += '/editions'
            query = {'refresh': str(args.refresh).lower()}
            if args.command == 'edition-preview':
                path += '/' + quote(str(args.tidal_id), safe='')
            else:
                query['offset'] = args.offset
                if args.query is not None:
                    query['query'] = args.query
            path += '?' + urlencode(query)
    elif args.command == 'create':
        data = {'album_ids': args.album_ids, 'test_run': args.test_run}
    elif args.command != 'list':
        path += '/' + quote(args.run_id, safe='')
        if args.command in ('execute-next', 'pause'):
            path += '/' + args.command
            data = {}
        elif args.command == 'confirm':
            path += '/albums/' + quote(args.album_id, safe='') + '/confirm'
            data = json.loads(Path(args.candidate_file).read_text())
    token_path = Path(args.token_file)
    if token_path.stat().st_mode & 0o077:
        parser.error('Token file must be accessible only by its owner (chmod 600)')
    token = token_path.read_text().strip()
    if not token or '\n' in token or '\r' in token:
        parser.error('Token file must contain one nonempty credential')
    request = Request(args.url.rstrip('/') + path, data=None if data is None else json.dumps(data).encode(), headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    if getattr(args, 'idempotency_key', None):
        request.add_header('Idempotency-Key', args.idempotency_key)
    try:
        with build_opener(ProxyHandler({}), NoRedirect).open(request, timeout=30) as response:
            print(json.dumps(json.load(response), indent=2))
    except (HTTPError, URLError):
        print('Coordinator request failed; inspect service status.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
