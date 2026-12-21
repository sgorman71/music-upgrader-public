"""Explicit retained decisions and manifest-scoped staging cleanup."""
import json
import threading
from pathlib import Path
from .capture import digest, audio_fingerprint
from .planning import PlanningError
from .workflow import now

class ImportReviewRequired(PlanningError):
    def __init__(self, message):
        super().__init__(message, 409)


class ImportService:

    def __init__(self, service, planning, client=None, staging='/staging', lidarr_staging='/data/staging'):
        self._lock = threading.RLock()
        self.service, self.planning, self.client = (service, planning, client)
        self.staging = Path(staging).resolve()
        self.lidarr_staging = Path(lidarr_staging)
        if self.service is not None:
            with self.service.connect() as db:
                db.execute("UPDATE import_decisions SET state='unknown' WHERE state='pending'")

    def status(self, job_id):
        with self.service.connect() as db:
            row = db.execute('SELECT * FROM import_decisions WHERE job_id=?', (job_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result['cleanup'] = json.loads(result['details_json']).get('cleanup', {})
        return result

    def evidence(self, job_id):
        with self.service.connect() as db:
            row = db.execute('SELECT * FROM download_jobs WHERE id=?', (job_id,)).fetchone()
            if not row:
                raise PlanningError('Download not found', 404)
            job = dict(row)
        report = json.loads(job['evidence_json'] or '{}')
        if job['state'] not in ('complete', 'held') or not report.get('artifact_id'):
            raise PlanningError('Verified download required', 409)
        manifest = json.loads((self.service.artifact_root / report['artifact_id'] / 'manifest.json').read_text())
        root = Path(manifest['source_root'])
        if root.is_symlink() or not root.resolve().is_relative_to(self.staging):
            raise PlanningError('Staging path unavailable', 409)
        entries = [e for e in manifest['files'] if Path(e['path']).suffix.lower() in ('.flac', '.wav', '.m4a', '.mp3', '.ogg', '.opus', '.aiff')]
        return (job, report, root, entries)

    def matches(self, root, entry):
        path = root / entry['path']
        return not path.is_symlink() and path.resolve().is_relative_to(self.staging) and path.is_file() and (path.stat().st_size == entry['size_bytes']) and (digest(path) == entry['sha256'])

    def reject(self, job_id, reason=''):
        if not isinstance(reason, str) or len(reason) > 1000:
            raise PlanningError('Invalid rejection reason')
        old = self.status(job_id)
        if old:
            if old['decision'] != 'rejected':
                raise PlanningError('Attempt already accepted', 409)
            return old
        job, report, root, entries = self.evidence(job_id)
        from .rejections import fingerprint
        with self.service.connect() as db:
            confirmation = self.planning._confirmation(db, job['confirmation_id'], job['run_id'], job['album_id'])
            rejection_details = json.dumps({'rejection_fingerprint': fingerprint(confirmation['tidal'])})
            db.execute('INSERT INTO import_decisions(job_id,decision,reason,decided_at,state,cleanup_state,details_json) VALUES(?,?,?,?,?,?,?)', (job_id, 'rejected', reason, now(), 'rejected', 'pending', rejection_details))
        return self.cleanup(job_id)

    def cleanup(self, job_id):
        decision = self.status(job_id)
        if not decision or decision['state'] not in ('rejected', 'imported'):
            raise PlanningError('Cleanup not authorized', 409)
        job, report, root, entries = self.evidence(job_id)
        details = json.loads(decision['details_json'])
        previous = details.get('cleanup', {})
        remaining = []
        fingerprints = details.get('audio_fingerprints', {})
        with self.service.connect() as db:
            busy = db.execute("SELECT 1 FROM import_decisions d JOIN download_jobs j ON j.id=d.job_id WHERE j.album_id=? AND d.state IN('pending','importing','unknown')", (job['album_id'],)).fetchone()
        if busy:
            remaining.append({'path': '', 'reason': 'Another import for this album is still active.', 'retryable': True})
        else:
            for entry in entries:
                path = root / entry['path']
                try:
                    if path.is_symlink() or not path.resolve().is_relative_to(self.staging):
                        remaining.append({'path': entry['path'], 'reason': 'Staged path was replaced by a link.', 'retryable': False})
                        continue
                    if not path.exists():
                        continue
                    expected_audio = entry.get('audio_sha256') or fingerprints.get(entry['path'])
                    same_audio = bool(expected_audio and path.suffix.lower() == '.flac' and audio_fingerprint(path) == expected_audio)
                    if self.matches(root, entry) or same_audio:
                        path.unlink()
                    else:
                        remaining.append({'path': entry['path'], 'reason': 'File changed; no matching original audio fingerprint.', 'retryable': False})
                except PermissionError:
                    remaining.append({'path': entry['path'], 'reason': 'Permission denied deleting staged file.', 'retryable': True})
                except OSError:
                    remaining.append({'path': entry['path'], 'reason': 'Staged file is temporarily unavailable.', 'retryable': True})
        attempts = previous.get('attempts', 0) + 1
        retry = bool(remaining and any(item['retryable'] for item in remaining) and attempts < 3)
        details['cleanup'] = {'attempts': attempts, 'remaining': remaining,
                              'next_retry_at': now() + 30000 * attempts if retry else None}
        with self.service.connect() as db:
            db.execute('UPDATE import_decisions SET cleanup_state=?,details_json=? WHERE job_id=?',
                       ('needs_attention' if remaining else 'complete', json.dumps(details), job_id))
        return self.status(job_id)

    def review(self, job_id):
        if self.client is None:
            raise PlanningError('Lidarr import connection is unavailable', 503)
        job, report, root, entries = self.evidence(job_id)
        from .planning import content_hash
        with self.service.connect() as db:
            confirmation = self.planning._confirmation(db, job['confirmation_id'], job['run_id'], job['album_id'])
        fresh = self.planning._source().library_snapshot(job['album_id'], refresh=True)
        result = self._mapping_review(job, report, root, entries, fresh)
        blockers = []
        if any(not row['import_file']['quality'] for row in result['rows']):
            blockers.append('Lidarr has not identified every staged file. Open Lidarr to correct its identification, then refresh this page.')
        if self.status(job_id):
            blockers.append('This attempt already has a decision. Return to the plan to see its status.')
        if content_hash(fresh) != content_hash(confirmation['library']):
            blockers.append('Library changed since verification. Review the edition and verify again before importing.')
        if report.get('outcome') != 'eligible' or not entries or not all(self.matches(root, entry) for entry in entries):
            blockers.append('The verified eligible staged files are no longer all available and unchanged.')
        if len(entries) != len(fresh['tracks']) or len(entries) != len(report['tracks']):
            blockers.append('File and library track counts differ. Correct the edition in Lidarr before continuing.')
        result.update(job_id=job_id, plan_id=job['run_id'], artist=fresh['artist'], title=fresh['title'],
                      blockers=blockers, lidarr_url=getattr(self.client, 'origin', None))
        result['can_review'] = result['can_review'] and not blockers
        # Internal submission data is regenerated on acceptance, never trusted from the browser.
        result.pop('automatic_files')
        for row in result['rows']:
            row.pop('import_file')
        return result

    def _mapping_review(self, job, report, root, entries, fresh):
        from .planning import content_hash
        folder = str(self.lidarr_staging / root.resolve().relative_to(self.staging))
        discovered = self.client.discover(folder)
        paths = sorted(str(self.lidarr_staging / (root / e['path']).resolve().relative_to(self.staging)) for e in entries)
        tracks = fresh['tracks']
        expected = {track['id'] for track in tracks}
        rows, automatic, issues = [], [], []
        for path in paths:
            matches = [item for item in discovered if item.get('path') == path]
            item = matches[0] if len(matches) == 1 else {}
            ids = [track.get('id') for track in item.get('tracks', [])]
            imported = dict(path=path, artistId=(item.get('artist') or {}).get('id'), albumId=job['album_id'],
                            albumReleaseId=item.get('albumReleaseId'), trackIds=ids, quality=item.get('quality'),
                            releaseGroup=item.get('releaseGroup', ''), indexerFlags=item.get('indexerFlags', 0),
                            disableReleaseSwitching=False)
            problems = []
            if not item or not item.get('quality'):
                problems.append('Lidarr did not identify this staged file.')
            if (item.get('album') or {}).get('id') != job['album_id']:
                problems.append('Album mapping differs or is missing.')
            if len(ids) != 1 or ids[0] not in expected:
                problems.append('No match to a track in the current library release.')
            rows.append(dict(path=path, filename=Path(path).name, selected=ids[0] if len(ids) == 1 and ids[0] in expected else None,
                             issues=problems, import_file=imported))
            automatic.append(imported)
        covered = [track for file in automatic for track in file['trackIds']]
        if any(row['issues'] for row in rows):
            issues.append('Lidarr album/track mapping requires review')
        if set(covered) != expected or len(covered) != len(expected) or len(covered) != len(report['tracks']):
            issues.append('Lidarr track coverage requires review')
        token = content_hash(dict(job_id=job['id'], library={k: v for k, v in fresh.items() if k != 'observed_at'}, entries=entries))
        return dict(rows=rows, tracks=tracks, issues=issues, token=token, automatic_files=automatic,
                    can_review=bool(rows and len(rows) == len(tracks) == len(report['tracks']) and (fresh.get('tracked_release') or {}).get('id') and
                                    all(row['import_file']['quality'] for row in rows)))

    def accept(self, job_id, mapping=None, review_token=None):
        if self.client is None:
            raise PlanningError('Lidarr import connection is unavailable', 503)
        old = self.status(job_id)
        if old:
            if old['decision'] != 'accepted':
                raise PlanningError('Attempt already rejected', 409)
            return old
        job, report, root, entries = self.evidence(job_id)
        with self.service.connect() as db:
            busy = db.execute("SELECT 1 FROM import_decisions d JOIN download_jobs j ON j.id=d.job_id WHERE j.album_id=? AND d.state IN('pending','importing','unknown')", (job['album_id'],)).fetchone()
        if busy:
            raise PlanningError('This album already has an active or uncertain import', 409)
        if report.get('outcome') != 'eligible' or not entries or (not all((self.matches(root, e) for e in entries))):
            raise PlanningError('Verified eligible files required', 409)
        from .planning import content_hash, encode
        with self.service.connect() as db:
            confirmation=self.planning._confirmation(db,job['confirmation_id'],job['run_id'],job['album_id'])
        fresh = self.planning._source().library_snapshot(job['album_id'], refresh=True)
        if content_hash(fresh) != content_hash(confirmation['library']):
            raise PlanningError('Library changed since verification', 409)
        review = self._mapping_review(job, report, root, entries, fresh)
        if mapping is None:
            if review['issues']:
                raise ImportReviewRequired('; '.join(review['issues']))
            files = review['automatic_files']
        else:
            if review_token != review['token']:
                raise PlanningError('Import review changed; refresh the review before accepting', 409)
            if not isinstance(mapping, list) or len(mapping) != len(review['rows']):
                raise PlanningError('Assign every staged file to one library track', 409)
            assignments = {}
            for item in mapping:
                if not isinstance(item, dict) or set(item) != {'path', 'track_id'} or not isinstance(item['path'], str) or type(item['track_id']) is not int:
                    raise PlanningError('Invalid import mapping')
                if item['path'] in assignments:
                    raise PlanningError('Each staged file must appear once', 409)
                assignments[item['path']] = item['track_id']
            expected = {track['id'] for track in fresh['tracks']}
            if set(assignments) != {row['path'] for row in review['rows']} or set(assignments.values()) != expected or len(assignments) != len(expected):
                raise PlanningError('Assign each library track exactly once; partial imports are not supported', 409)
            if not review['can_review']:
                raise PlanningError('Refresh Lidarr identification before importing these files', 409)
            release = fresh.get('tracked_release') or {}
            files = [dict(row['import_file'], artistId=fresh['artist_id'], albumId=job['album_id'],
                          albumReleaseId=release['id'], trackIds=[assignments[row['path']]],
                          disableReleaseSwitching=True) for row in review['rows']]
        with self.service.connect() as db:
            db.execute('INSERT INTO import_decisions(job_id,decision,reason,decided_at,state,cleanup_state,details_json) VALUES(?,?,?,?,?,?,?)', (job_id, 'accepted', '', now(), 'pending', 'retained', encode({'files': files, 'audio_fingerprints': {entry['path']: audio_fingerprint(root / entry['path']) for entry in entries if Path(entry['path']).suffix.lower() == '.flac'}})))
        try:
            command = self.client.submit(files)
            with self.service.connect() as db:
                db.execute("UPDATE import_decisions SET state='importing',command_id=? WHERE job_id=?", (command['id'], job_id))
        except Exception:
            with self.service.connect() as db:
                db.execute("UPDATE import_decisions SET state='unknown' WHERE job_id=?", (job_id,))
        return self.status(job_id)

    def poll(self):
        with self.service.connect() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM import_decisions WHERE state='importing'")]
        for row in rows:
            try:
                command = self.client.command(row['command_id'])
                if command['status'] not in ('completed', 'failed', 'aborted', 'cancelled'):
                    continue
                job, report, root, entries = self.evidence(row['job_id'])
                state = 'failed'
                if command['status'] == 'completed':
                    files = self.client.files(job['album_id'])
                    expected = sorted(((str(t['delivered']['bits']) + 'bit', str(t['delivered']['sample_rate_hz'] / 1000).rstrip('0').rstrip('.') + 'kHz', t['delivered']['channels'], str(t['delivered'].get('codec', '')).casefold()) for t in report['tracks']))
                    actual = sorted(((str((f.get('mediaInfo') or {}).get('audioBits') or ''), str((f.get('mediaInfo') or {}).get('audioSampleRate') or '').replace(' ', ''), (f.get('mediaInfo') or {}).get('audioChannels', 0), str((f.get('mediaInfo') or {}).get('audioCodec') or '').casefold()) for f in files))
                    imported_ids={f['id'] for f in files}
                    expected_tracks={t for f in json.loads(row['details_json'])['files'] for t in f['trackIds']}
                    matched_tracks={t['id'] for t in self.client.tracks(job['album_id']) if t.get('trackFileId') in imported_ids}
                    if matched_tracks == expected_tracks and actual == expected and all((not f['path'].startswith(str(self.lidarr_staging)) for f in files)):
                        state = 'imported'
                with self.service.connect() as db:
                    db.execute('UPDATE import_decisions SET state=?,cleanup_state=? WHERE job_id=?', (state, 'pending' if state == 'imported' else 'retained', row['job_id']))
                if state == 'imported':
                    self.cleanup(row['job_id'])
            except Exception:
                continue
        # Retry only terminal decisions, never submit an import from cleanup.
        with self.service.connect() as db:
            cleanup_rows = [dict(row) for row in db.execute("SELECT * FROM import_decisions WHERE state IN('imported','rejected') AND cleanup_state IN('pending','needs_attention')")]
        for row in cleanup_rows:
            info = json.loads(row['details_json']).get('cleanup')
            if info is not None and (not info.get('next_retry_at') or info['next_retry_at'] > now()):
                continue
            try:
                self.cleanup(row['job_id'])
            except (PlanningError, OSError):
                continue


class LidarrImportClient:

    def __init__(self, origin, key, transport=None):
        from urllib.request import build_opener, ProxyHandler
        from .adapters import NoRedirect
        self.origin = origin.rstrip('/')
        self.key = key
        self.transport = transport or build_opener(ProxyHandler({}), NoRedirect).open

    def request(self, path, body=None):
        from urllib.request import Request
        try:
            with self.transport(Request(self.origin + path, headers={'X-Api-Key': self.key, 'Content-Type': 'application/json'}, data=None if body is None else json.dumps(body).encode()), timeout=30) as r:
                return json.load(r)
        except Exception:
            raise PlanningError('Lidarr request failed; inspect import before retrying', 503) from None

    def discover(self, folder):
        from urllib.parse import urlencode
        return self.request('/api/v1/manualimport?' + urlencode({'folder': folder, 'filterExistingFiles': 'false', 'replaceExistingFiles': 'false'}))

    def submit(self, files):
        return self.request('/api/v1/command', {'name': 'ManualImport', 'files': files, 'importMode': 'copy', 'replaceExistingFiles': False})

    def command(self, identifier):
        return self.request('/api/v1/command/' + str(identifier))

    def tracks(self, identifier):
        return self.request('/api/v1/track?albumId=' + str(identifier))

    def files(self, identifier):
        return self.request('/api/v1/trackfile?albumId=' + str(identifier))

def serialized(method):
    from functools import wraps

    @wraps(method)
    def invoke(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return invoke
for method_name in ('accept', 'reject', 'cleanup', 'poll', 'review'):
    setattr(ImportService, method_name, serialized(getattr(ImportService, method_name)))
