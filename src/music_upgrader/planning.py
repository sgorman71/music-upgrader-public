"""Durable metadata-only selection and edition review. Never acquire audio."""
import hashlib
import json
import time
import uuid
from .adapters import positive_id, metadata_action


def lossless_availability(tidal):
    """Catalog evidence only; delivered files still require measurement."""
    qualities = [tidal.get('catalog_quality')] + [t.get('catalog_quality') for t in tidal.get('tracks', [])]
    if any(str(q or '').upper() in ('HIGH', 'LOW') for q in qualities):
        return 'unavailable'
    if str(tidal.get('catalog_quality') or '').upper() in ('LOSSLESS', 'HI_RES_LOSSLESS'):
        return 'available'
    return 'unknown'


def now():
    return int(time.time() * 1000)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def content_hash(value):
    data = {k: v for k, v in value.items() if k != 'observed_at'}
    return hashlib.sha256(encode(data).encode()).hexdigest()


class PlanningError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def revision_number(value):
    if type(value) is not int or value < 0:
        raise PlanningError('Invalid review revision')
    return value


def idempotency(value):
    if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 200 or any(ord(c) < 32 for c in value)):
        raise PlanningError('Invalid request identifier')
    return value


def album_ids(values, *, empty=False):
    if not isinstance(values, list) or len(values) > 20 or (not values and not empty):
        raise PlanningError('Select between one and twenty albums')
    for value in values:
        positive_id(value)
    if len(values) != len(set(values)):
        raise PlanningError('An album was selected more than once')
    return values


class PlanningService:
    def __init__(self, service, metadata=None):
        self.service = service
        self.metadata = metadata

    @property
    def available(self):
        return self.metadata is not None

    @property
    def country(self):
        return self.metadata.country if self.available else 'US'

    def _source(self):
        if not self.available:
            raise PlanningError('Library connection is not configured. Saved history is still available.', 503)
        return self.metadata

    def artists(self, query='', refresh=False):
        return self._source().artists(query, refresh=refresh)

    def albums(self, artist_id, query='', refresh=False):
        return self._source().albums(positive_id(artist_id), query, refresh=refresh)

    def new_draft(self):
        self._source()
        identifier = str(uuid.uuid4())
        stamp = now()
        with self.service.connect() as db:
            db.execute('INSERT INTO selection_drafts(id,selection_json,created_at,updated_at) VALUES(?,?,?,?)', (identifier, '[]', stamp, stamp))
        return self.draft(identifier)

    @staticmethod
    def _draft(row):
        if row is None:
            raise PlanningError('Selection not found', 404)
        return {'id': row['id'], 'revision': row['revision'], 'test_run': bool(row['test_run']),
                'selection': json.loads(row['selection_json']), 'created_run_id': row['created_run_id'], 'abandoned_at': row['abandoned_at']}

    def draft(self, identifier):
        with self.service.connect() as db:
            return self._draft(db.execute('SELECT * FROM selection_drafts WHERE id=?', (identifier,)).fetchone())

    def list_drafts(self):
        with self.service.connect() as db:
            return [self._draft(row) for row in db.execute('SELECT * FROM selection_drafts ORDER BY updated_at DESC,id')]

    def update_draft(self, identifier, revision, add_ids=None, remove_ids=None, test_run=None):
        revision_number(revision)
        add_ids = album_ids([] if add_ids is None else add_ids, empty=True)
        remove_ids = album_ids([] if remove_ids is None else remove_ids, empty=True)
        if set(add_ids) & set(remove_ids):
            raise PlanningError('An album cannot be added and removed in the same action')
        if test_run is not None and type(test_run) is not bool:
            raise PlanningError('Invalid test-run switch')
        draft = self.draft(identifier)
        if draft['created_run_id'] or draft['abandoned_at']:
            raise PlanningError('This selection already has a plan or was abandoned', 409)
        if draft['revision'] != revision:
            raise PlanningError('This selection changed in another tab. Reload it and try again.', 409)
        selected = [a for a in draft['selection'] if a['id'] not in remove_ids]
        with metadata_action():
            for aid in add_ids:
                if any(a['id'] == aid for a in selected):
                    continue
                item = self._source().album_summary(aid)
                if item.get('id') != aid or not item.get('has_files'):
                    raise PlanningError('Only albums with library files can be selected')
                selected.append(item)
        if len(selected) > 20:
            raise PlanningError('A plan can contain at most twenty albums')
        effective_test = draft['test_run'] if test_run is None else test_run
        if not selected and test_run is None and remove_ids:
            effective_test = False
        if effective_test and len(selected) != 1:
            raise PlanningError('Test run requires exactly one selected album')
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            result = db.execute('UPDATE selection_drafts SET revision=revision+1,selection_json=?,test_run=?,updated_at=? WHERE id=? AND revision=? AND created_run_id IS NULL',
                                (encode(selected), int(effective_test), now(), identifier, revision))
            if result.rowcount != 1:
                raise PlanningError('This selection changed in another tab. Reload it and try again.', 409)
        return self.draft(identifier)

    @staticmethod
    def _request_result(db, key, payload):
        if key is None:
            return None
        row = db.execute('SELECT * FROM requests WHERE idempotency_key=?', (key,)).fetchone()
        if row:
            if row['payload_json'] != payload:
                raise PlanningError('This request identifier was used for a different selection', 409)
            return row['run_id']
        return None

    def _insert_plan(self, db, selected, test_run, key, payload):
        identifier = str(uuid.uuid4())
        db.execute('INSERT INTO runs(id,test_run,state,created_at,mode) VALUES(?,?,?,?,?)', (identifier, int(test_run), 'planned', now(), 'metadata_only'))
        for position, item in enumerate(selected):
            db.execute('INSERT INTO run_albums(run_id,album_id,position,state,candidate_json) VALUES(?,?,?,?,?)', (identifier, item['id'], position, 'awaiting_confirmation', encode(item)))
            db.execute('INSERT INTO edition_matches(run_id,album_id) VALUES(?,?)',(identifier,item['id']))
        if key:
            db.execute('INSERT INTO requests(idempotency_key,payload_json,run_id) VALUES(?,?,?)', (key, payload, identifier))
        self.service.event(db, identifier, 'library_plan_created', {'album_count': len(selected), 'mode': 'metadata_only'})
        return identifier

    def finalize_draft(self, identifier, revision, idempotency_key=None):
        revision_number(revision)
        key = idempotency(idempotency_key)
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            draft = self._draft(db.execute('SELECT * FROM selection_drafts WHERE id=?', (identifier,)).fetchone())
            if draft['abandoned_at']:
                raise PlanningError('This selection was abandoned', 409)
            ids = album_ids([a['id'] for a in draft['selection']])
            payload = encode({'kind': 'metadata_selection', 'draft_id': identifier, 'album_ids': ids, 'test_run': draft['test_run']})
            replay = self._request_result(db, key, payload)
            if draft['created_run_id']:
                result = draft['created_run_id']
                if replay and replay != result:
                    raise PlanningError('This request belongs to another plan', 409)
                if key and not replay:
                    db.execute('INSERT INTO requests(idempotency_key,payload_json,run_id) VALUES(?,?,?)', (key, payload, result))
            else:
                if draft['revision'] != revision:
                    raise PlanningError('This selection changed. Reload it before creating a plan.', 409)
                if draft['test_run'] and len(ids) != 1:
                    raise PlanningError('Test run requires exactly one selected album')
                result = replay or self._insert_plan(db, draft['selection'], draft['test_run'], key, payload)
                db.execute('UPDATE selection_drafts SET created_run_id=?,revision=revision+1,updated_at=? WHERE id=?', (result, now(), identifier))
        return self.plan(result)

    def create_plan(self, ids, test_run=False, idempotency_key=None):
        ids = album_ids(ids)
        if type(test_run) is not bool or (test_run and len(ids) != 1):
            raise PlanningError('Test run requires exactly one selected album')
        key = idempotency(idempotency_key)
        payload = encode({'kind': 'metadata_plan', 'album_ids': ids, 'test_run': test_run})
        with self.service.connect() as db:
            existing = self._request_result(db, key, payload)
        if existing:
            return self.plan(existing)
        with metadata_action():
            selected = [self._source().album_summary(aid) for aid in ids]
        if any(item.get('id') != aid or not item.get('has_files') for item, aid in zip(selected, ids)):
            raise PlanningError('Only albums with library files can be selected')
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            result = self._request_result(db, key, payload) or self._insert_plan(db, selected, test_run, key, payload)
        return self.plan(result)

    @staticmethod
    def _snapshot(db, identifier, run_id, aid, source):
        row = db.execute('SELECT * FROM review_snapshots WHERE id=? AND run_id=? AND album_id=? AND source=?', (identifier, run_id, aid, source)).fetchone()
        if not row:
            raise PlanningError('Edition evidence does not belong to this album', 404)
        return row

    def _confirmation(self, db, identifier, run_id, aid):
        row = db.execute('SELECT * FROM edition_confirmations WHERE id=? AND run_id=? AND album_id=?', (identifier, run_id, aid)).fetchone()
        if not row:
            raise PlanningError('Confirmation not found', 404)
        library = json.loads(self._snapshot(db, row['library_snapshot_id'], run_id, aid, 'lidarr')['canonical_json'])
        tidal = json.loads(self._snapshot(db, row['tidal_snapshot_id'], run_id, aid, 'tidal')['canonical_json'])
        return {k: row[k] for k in ('id', 'revision', 'edition_intent', 'decision', 'reason', 'created_at', 'source')} | {'library': library, 'tidal': tidal, 'issues': self.compare(library, tidal)['issues']}

    def plan(self, identifier):
        with self.service.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=? AND mode='metadata_only'", (identifier,)).fetchone()
            if not row:
                raise PlanningError('Library plan not found', 404)
            result = {'id': row['id'], 'mode': row['mode'], 'state': row['state'], 'test_run': bool(row['test_run']),
                      'title_override': row['title'], 'lifecycle': row['lifecycle'], 'revision': row['revision'], 'created_at': row['created_at'], 'country': self.country, 'acquisition_enabled': False, 'albums': []}
            for album in db.execute('SELECT * FROM run_albums WHERE run_id=? AND excluded=0 ORDER BY position', (identifier,)):
                summary = json.loads(album['candidate_json'])
                confirmation = self._confirmation(db, album['confirmation_id'], identifier, album['album_id']) if album['confirmation_id'] else None
                rev = db.execute('SELECT coalesce(max(revision),0) FROM edition_confirmations WHERE run_id=? AND album_id=?', (identifier, album['album_id'])).fetchone()[0]
                stale = bool(confirmation and (album['state'] == 'awaiting_confirmation' or confirmation['tidal']['country'] != self.country))
                has_attempt = bool(db.execute('SELECT 1 FROM download_jobs WHERE run_id=? AND album_id=? AND attempt_id IS NOT NULL', (identifier, album['album_id'])).fetchone())
                match_row=db.execute('SELECT state,result_json FROM edition_matches WHERE run_id=? AND album_id=?',(identifier,album['album_id'])).fetchone()
                match={'state':match_row['state'],**json.loads(match_row['result_json'])} if match_row else None
                request_rows = db.execute('SELECT * FROM tidal_add_requests WHERE run_id=? AND album_id=? ORDER BY requested_at,id', (identifier, album['album_id'])).fetchall()
                requests = [{'id': r['id'], 'fields': json.loads(r['fields_json']), 'source': json.loads(r['source_json']), 'requested_at': r['requested_at'], 'resolved_at': r['resolved_at']} for r in request_rows]
                result['albums'].append({'tidal_request': next((r for r in requests if r['resolved_at'] is None), None), 'tidal_request_history': requests, 'match':match,'album_id': album['album_id'], 'has_attempt': has_attempt, 'position': album['position'], 'artist': summary['artist'], 'title': summary['title'], 'release_date': summary.get('release_date'), 'summary': summary, 'state': 'awaiting_confirmation' if stale else album['state'], 'confirmation': confirmation, 'confirmation_revision': rev, 'confirmation_stale': stale})
        with self.service.connect() as db:
            jobs = [dict(r) for r in db.execute("SELECT j.state,d.decision,d.state AS import_state,a.created_at FROM download_jobs j LEFT JOIN import_decisions d ON d.job_id=j.id LEFT JOIN acquisition_attempts a ON a.id=j.attempt_id WHERE j.run_id=?", (identifier,))]
        result['matching_pending'] = any(not a.get('confirmation') and a.get('match', {}).get('state') == 'pending' for a in result['albums'] if a.get('match'))
        result['latest_attempt_at'] = max((j['created_at'] or 0 for j in jobs),default=0)
        if result['lifecycle'] != 'active':
            result['display_state'] = result['lifecycle']
        elif any(j['import_state'] in ('pending','importing') for j in jobs):
            result['display_state'] = 'importing'
        elif any(j['state'] in ('queued','submitting','downloading','verifying') for j in jobs):
            result['display_state'] = 'downloading'
        elif any(j['state'] == 'needs_reconciliation' or j['import_state'] in ('failed','unknown') for j in jobs):
            result['display_state'] = 'needs_attention'
        elif any(j['state'] in ('complete','held') and not j['decision'] for j in jobs):
            result['display_state'] = 'awaiting_decision'
        elif jobs and all(j['import_state'] == 'imported' for j in jobs):
            result['display_state'] = 'imported'
        elif jobs and all(j['decision'] == 'rejected' for j in jobs):
            result['display_state'] = 'rejected'
        elif jobs:
            result['display_state'] = 'reviewed'
        else:
            result['display_state'] = 'ready' if result['albums'] and all(a['state']=='confirmed' for a in result['albums']) else 'draft'
        for album in result['albums']:
            album['lossless_availability'] = lossless_availability((album['confirmation'] or {}).get('tidal', {}))
        if result['display_state'] == 'ready' and any(a['lossless_availability'] == 'unavailable' for a in result['albums']):
            result['display_state'] = 'needs_attention'
        result['pending_tidal_requests'] = sum(bool(a['tidal_request']) for a in result['albums'])
        first = result['albums'][0] if result['albums'] else None
        result['title'] = (first['artist'] + ' — ' + first['title'] + (f" + {len(result['albums'])-1} more" if len(result['albums']) > 1 else '')) if first else 'Library plan'
        result['title'] = result['title_override'] or result['title']
        for key, state in (('confirmed_count', 'confirmed'), ('review_required_count', 'review_required'), ('remaining_count', 'awaiting_confirmation')):
            result[key] = sum(a['state'] == state for a in result['albums'])
        return result

    def list_plans(self):
        with self.service.connect() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM runs WHERE mode='metadata_only' ORDER BY created_at DESC,id")]
        return [self.plan(identifier) for identifier in ids]

    def _target(self, identifier, aid):
        positive_id(aid)
        plan = self.plan(identifier)
        target = next((a for a in plan['albums'] if a['album_id'] == aid), None)
        if target is None:
            raise PlanningError('Album is not selected in this plan', 404)
        return target

    def tidal_request_preview(self, identifier, aid):
        self._target(identifier, aid)
        data = self._source().tidal_request_metadata(aid)
        data['fields']['country'] = {'US': 'United States of America'}.get(self.country, '')
        return data

    def confirm_tidal_request(self, identifier, aid, fields, source=None):
        target = self._target(identifier, aid)
        if target['state'] == 'confirmed' or target['has_attempt']:
            raise PlanningError('Only unresolved albums can request a Tidal add', 409)
        names = ('artist', 'album', 'country', 'label', 'year', 'distributor')
        if not isinstance(fields, dict) or set(fields) != set(names) or any(not isinstance(fields[k], str) or len(fields[k]) > 500 or any(ord(c) < 32 for c in fields[k]) for k in names):
            raise PlanningError('Invalid Tidal request metadata')
        fields = {k: fields[k].strip() for k in names}
        if not fields['artist'] or not fields['album']:
            raise PlanningError('Artist and album are required')
        if target['tidal_request']:
            return self.plan(identifier)
        if source is None:
            source = self.tidal_request_preview(identifier, aid)['source']
        source_names = {'album_id', 'musicbrainz_album_id', 'musicbrainz_release_id'}
        if not isinstance(source, dict) or set(source) != source_names or type(source['album_id']) is not int or source['album_id'] != aid or any(not isinstance(source[k], str) or len(source[k]) > 100 or any(ord(c) < 32 for c in source[k]) for k in source_names - {'album_id'}):
            raise PlanningError('Invalid Tidal request source')
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            run = db.execute('SELECT lifecycle FROM runs WHERE id=?', (identifier,)).fetchone()
            album = db.execute('SELECT confirmation_id,state FROM run_albums WHERE run_id=? AND album_id=? AND excluded=0', (identifier, aid)).fetchone()
            has_attempt = db.execute('SELECT 1 FROM download_jobs WHERE run_id=? AND album_id=? AND attempt_id IS NOT NULL', (identifier, aid)).fetchone()
            if not run or run['lifecycle'] != 'active' or not album or album['state'] == 'confirmed' or has_attempt:
                raise PlanningError('Plan album is no longer unresolved', 409)
            pending = db.execute('SELECT id FROM tidal_add_requests WHERE run_id=? AND album_id=? AND resolved_at IS NULL', (identifier, aid)).fetchone()
            if not pending:
                db.execute('INSERT INTO tidal_add_requests(id,run_id,album_id,fields_json,source_json,requested_at) VALUES(?,?,?,?,?,?)', (str(uuid.uuid4()),identifier,aid,encode(fields),encode(source),now()))
                self.service.event(db, identifier, 'tidal_add_requested', {'album_id': aid})
        return self.plan(identifier)

    def search_editions(self, identifier, aid, query=None, offset=0, refresh=False):
        target = self._target(identifier, aid)
        query = target['artist'] + ' ' + target['title'] if query is None else query
        return self._source().search_editions(query, offset=offset, refresh=refresh)

    @staticmethod
    def compare(library, tidal):
        issues = list(library.get('issues', [])) + list(tidal.get('issues', []))
        if lossless_availability(tidal) == 'unavailable':
            issues.append('Lossless unavailable for this edition')
        if not all(data.get('artist') and data.get('title') for data in (library, tidal)):
            issues.append('Some artist or album identity labels are unknown.')
        if library.get('artist', '').casefold() != tidal.get('artist', '').casefold():
            issues.append('Library and Tidal artist labels differ.')
        library_version = (library.get('tracked_release') or {}).get('disambiguation') or library.get('version', '')
        if library_version.casefold().strip() != tidal.get('version', '').casefold().strip():
            issues.append('Library and Tidal release/version labels differ.')
        if not library.get('complete') or not tidal.get('complete'):
            issues.append('Complete metadata could not be established.')
        if library.get('release_ambiguous') or not library.get('tracked_release'):
            issues.append('The tracked library release is ambiguous.')
        left = {(t['disc'], t['number']): t for t in library['tracks']}
        right = {(t['disc'], t['number']): t for t in tidal['tracks']}
        if len(left) != len(library['tracks']) or len(right) != len(tidal['tracks']):
            issues.append('Track positions are duplicated.')
        if set(left) != set(right):
            issues.append('Library and Tidal track/disc positions differ.')
        if any(not t.get('has_file') for t in library['tracks']):
            issues.append('Some library tracks do not have a reconciled file.')
        modes = [tidal.get('audio_modes', [])] + [t.get('audio_modes', []) for t in tidal['tracks']]
        if any(not mode or 'STEREO' not in mode or any('ATMOS' in str(m).upper() for m in mode) for mode in modes):
            issues.append('Stereo-only catalog evidence is not established; Atmos or unknown modes require review.')
        if tidal.get('available') is not True or any(t.get('available') is not True for t in tidal['tracks']):
            issues.append('Catalog availability is not established for every track.')
        for position in set(left) & set(right):
            lflag, rflag = left[position].get('explicit'), right[position].get('explicit')
            if type(lflag) is bool and type(rflag) is bool and lflag != rflag:
                issues.append('Library and Tidal explicit/clean track labels differ.')
        issues = list(dict.fromkeys(issues))
        rows = []
        for disc, number in sorted(set(left) | set(right)):
            l, r = left.get((disc, number)), right.get((disc, number))
            delta = r['duration_ms'] - l['duration_ms'] if l and r and l.get('duration_ms') is not None and r.get('duration_ms') is not None else None
            rows.append({'disc': disc, 'number': number, 'library': l, 'tidal': r, 'delta_ms': delta})
        return {'rows': rows, 'issues': issues, 'requires_review': bool(issues), 'policy': {'quality': 'MAX', 'channels': 2, 'allow_atmos': False}}

    def _read_pair(self, aid, tidal_id, refresh):
        source = self._source()
        with metadata_action():
            library = source.library_snapshot(aid, refresh=refresh)
            tidal = source.tidal_snapshot(positive_id(tidal_id), refresh=refresh)
        if library.get('id') != aid or tidal.get('id') != tidal_id or tidal.get('country') != self.country:
            raise PlanningError('Source identity or catalog country changed', 409)
        if not library.get('complete') or not tidal.get('complete'):
            raise PlanningError('Complete edition metadata is required before confirmation', 503)
        return library, tidal

    @staticmethod
    def _save_snapshot(db, identifier, aid, source, data, paired=None):
        sid = str(uuid.uuid4())
        db.execute('INSERT INTO review_snapshots(id,run_id,album_id,source,source_entity_id,country,schema_version,canonical_json,content_hash,observed_at,paired_library_snapshot_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (sid, identifier, aid, source, data['id'], data.get('country', ''), 1, encode(data), content_hash(data), data['observed_at'], paired))
        return sid

    def preview_edition(self, identifier, aid, tidal_id, refresh=False, lookup_origin="manual_plan"):
        self._target(identifier, aid)
        library, tidal = self._read_pair(aid, tidal_id, refresh)
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            album = db.execute('SELECT * FROM run_albums WHERE run_id=? AND album_id=?', (identifier, aid)).fetchone()
            revision = db.execute('SELECT coalesce(max(revision),0) FROM edition_confirmations WHERE run_id=? AND album_id=?', (identifier, aid)).fetchone()[0]
            if album['confirmation_id']:
                confirmed = db.execute('SELECT * FROM edition_confirmations WHERE id=?', (album['confirmation_id'],)).fetchone()
                old_library = self._snapshot(db, confirmed['library_snapshot_id'], identifier, aid, 'lidarr')
                old_tidal = self._snapshot(db, confirmed['tidal_snapshot_id'], identifier, aid, 'tidal')
                changed = old_library['content_hash'] != content_hash(library) or old_tidal['country'] != self.country or (old_tidal['source_entity_id'] == tidal_id and old_tidal['content_hash'] != content_hash(tidal))
                if changed:
                    db.execute("UPDATE run_albums SET state='awaiting_confirmation' WHERE run_id=? AND album_id=?", (identifier, aid))
            libid = self._save_snapshot(db, identifier, aid, 'lidarr', library)
            sid = self._save_snapshot(db, identifier, aid, 'tidal', tidal, libid)
            from .lookup_reconciliation import record_lookup
            record_lookup(db, aid, library, tidal, libid, sid, lookup_origin)
        return {'snapshot_id': sid, 'library_snapshot_id': libid, 'revision': revision, 'library': library, 'tidal': tidal, 'comparison': self.compare(library, tidal)}

    def confirm_edition(self, identifier, aid, snapshot_id, revision, intent, reason='', decision='confirmed', idempotency_key=None):
        revision_number(revision)
        if not isinstance(snapshot_id, str) or not 1 <= len(snapshot_id) <= 100:
            raise PlanningError('Invalid edition evidence reference')
        key = idempotency(idempotency_key)
        if intent not in ('same_edition', 'different_release', 'uncertain') or decision not in ('confirmed', 'review_required'):
            raise PlanningError('Choose an edition intent and review decision')
        if not isinstance(reason, str) or len(reason) > 1000 or (intent == 'different_release' and not reason.strip()):
            raise PlanningError('Explain the intentional release change (maximum 1000 characters)')
        self._target(identifier, aid)
        request = encode({'run_id': identifier, 'album_id': aid, 'snapshot_id': snapshot_id, 'revision': revision, 'intent': intent, 'reason': reason, 'decision': decision})
        with self.service.connect() as db:
            previous = db.execute('SELECT request_json FROM edition_confirmations WHERE idempotency_key=?', (key,)).fetchone() if key else None
            if previous:
                if previous['request_json'] != request:
                    raise PlanningError('This request identifier was used for a different confirmation', 409)
            else:
                snapshot = dict(self._snapshot(db, snapshot_id, identifier, aid, 'tidal'))
                library_snapshot = dict(self._snapshot(db, snapshot['paired_library_snapshot_id'], identifier, aid, 'lidarr'))
        if previous:
            return self.plan(identifier)
        library, tidal = self._read_pair(aid, snapshot['source_entity_id'], True)
        stale = snapshot['content_hash'] != content_hash(tidal) or library_snapshot['content_hash'] != content_hash(library) or snapshot['country'] != self.country
        comparison = self.compare(library, tidal)
        if intent != 'same_edition' or comparison['requires_review']:
            decision = 'review_required'
        duplicate = False
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current_revision = db.execute('SELECT coalesce(max(revision),0) FROM edition_confirmations WHERE run_id=? AND album_id=?', (identifier, aid)).fetchone()[0]
            existing = db.execute('SELECT request_json FROM edition_confirmations WHERE idempotency_key=?', (key,)).fetchone() if key else None
            if existing:
                if existing['request_json'] != request:
                    raise PlanningError('This request identifier was used for a different confirmation', 409)
                duplicate = True
            elif current_revision != revision:
                raise PlanningError('This album was reviewed in another tab. Reload the comparison.', 409)
            elif stale:
                db.execute("UPDATE run_albums SET state='awaiting_confirmation' WHERE run_id=? AND album_id=?", (identifier, aid))
                self.service.event(db, identifier, 'edition_evidence_changed', {'album_id': aid})
            else:
                libid = self._save_snapshot(db, identifier, aid, 'lidarr', library)
                tidalid = self._save_snapshot(db, identifier, aid, 'tidal', tidal, libid)
                cid = str(uuid.uuid4())
                db.execute('INSERT INTO edition_confirmations(id,run_id,album_id,revision,library_snapshot_id,tidal_snapshot_id,edition_intent,decision,reason,idempotency_key,request_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                           (cid, identifier, aid, revision + 1, libid, tidalid, intent, decision, reason.strip(), key, request, now()))
                db.execute('UPDATE run_albums SET confirmation_id=?,state=? WHERE run_id=? AND album_id=?', (cid, 'confirmed' if decision == 'confirmed' else 'review_required', identifier, aid))
                if decision == 'confirmed':
                    db.execute('UPDATE tidal_add_requests SET resolved_at=? WHERE run_id=? AND album_id=? AND resolved_at IS NULL', (now(), identifier, aid))
                self.service.event(db, identifier, 'catalog_edition_reviewed', {'album_id': aid, 'decision': decision, 'revision': revision + 1, 'acquisition_enabled': False})
        if stale and not duplicate:
            raise PlanningError('Library or Tidal metadata changed. Open a fresh comparison before confirming.', 409)
        return self.plan(identifier)

    def abandon_draft(self, identifier):
        with self.service.connect() as db:
            db.execute('UPDATE selection_drafts SET abandoned_at=? WHERE id=? AND created_run_id IS NULL', (now(), identifier))

    def set_lifecycle(self, identifier, action):
        if action not in ('abandon', 'archive'):
            raise PlanningError('Unknown plan action')
        self.plan(identifier)
        target = 'abandoned' if action == 'abandon' else 'archived'
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT lifecycle FROM runs WHERE id=?', (identifier,)).fetchone()
            busy = db.execute("SELECT 1 FROM download_jobs WHERE run_id=? AND (state IN ('submitting','downloading','verifying','needs_reconciliation') OR (state='queued' AND (attempt_id IS NOT NULL OR worker_job_id IS NOT NULL))) LIMIT 1", (identifier,)).fetchone()
            importing = db.execute("SELECT 1 FROM import_decisions d JOIN download_jobs j ON j.id=d.job_id WHERE j.run_id=? AND d.state IN ('pending','importing','unknown') LIMIT 1", (identifier,)).fetchone()
            if busy or importing:
                raise PlanningError('Finish or reconcile active downloads and imports before changing this plan.', 409)
            if current['lifecycle'] == target:
                return self.plan(identifier)
            db.execute('UPDATE runs SET lifecycle=?,revision=revision+1 WHERE id=?', (target, identifier))
            db.execute("UPDATE download_authorizations SET state='paused' WHERE run_id=? AND state IN('queued','running')", (identifier,))
            db.execute("UPDATE download_jobs SET state='held',reason=? WHERE run_id=? AND state='queued' AND attempt_id IS NULL", ('Plan ' + action + 'd before download', identifier))
            db.execute("UPDATE download_authorizations SET state='complete' WHERE run_id=? AND NOT EXISTS(SELECT 1 FROM download_jobs j WHERE j.authorization_id=download_authorizations.id AND j.state NOT IN('complete','held'))", (identifier,))
            self.service.event(db, identifier, 'plan_' + action, {})
        return self.plan(identifier)

    def edit_plan(self, identifier, revision, title='', add_ids=None, remove_ids=None, test_run=None):
        revision_number(revision)
        plan = self.plan(identifier)
        if plan['revision'] != revision or plan['lifecycle'] != 'active':
            raise PlanningError('Plan changed or is inactive; reload before editing', 409)
        if not isinstance(title, str) or len(title.strip()) > 200:
            raise PlanningError('Plan name must be at most 200 characters')
        adds = album_ids(add_ids or [], empty=True)
        removes = album_ids(remove_ids or [], empty=True)
        if set(adds) & set(removes):
            raise PlanningError('An album cannot be added and removed together')
        selected = {a['album_id'] for a in plan['albums']}
        summaries = {aid: self._source().album_summary(aid) for aid in adds if aid not in selected}
        if any(not s.get('has_files') for s in summaries.values()):
            raise PlanningError('Only albums with library files can be selected')
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT revision FROM runs WHERE id=?', (identifier,)).fetchone()
            if current['revision'] != revision:
                raise PlanningError('Plan changed; reload before editing', 409)
            attempted = {r[0] for r in db.execute('SELECT album_id FROM download_jobs WHERE run_id=? AND attempt_id IS NOT NULL', (identifier,))}
            if attempted & set(removes):
                raise PlanningError('Completed or started work stays in the plan history', 409)
            for aid in removes:
                db.execute('UPDATE run_albums SET excluded=1 WHERE run_id=? AND album_id=?', (identifier, aid))
                db.execute("UPDATE download_jobs SET state='held',reason='Removed before download' WHERE run_id=? AND album_id=? AND state='queued' AND attempt_id IS NULL", (identifier, aid))
            position = db.execute('SELECT COALESCE(MAX(position),-1)+1 FROM run_albums WHERE run_id=?', (identifier,)).fetchone()[0]
            for aid, summary in summaries.items():
                row = db.execute('SELECT album_id FROM run_albums WHERE run_id=? AND album_id=?', (identifier, aid)).fetchone()
                if row:
                    db.execute('UPDATE run_albums SET excluded=0 WHERE run_id=? AND album_id=?', (identifier, aid))
                else:
                    db.execute("INSERT INTO run_albums(run_id,album_id,position,state,candidate_json) VALUES(?,?,?,'awaiting_confirmation',?)", (identifier, aid, position, encode(summary)))
                    position += 1
            db.execute("UPDATE download_authorizations SET state='complete' WHERE run_id=? AND NOT EXISTS(SELECT 1 FROM download_jobs j WHERE j.authorization_id=download_authorizations.id AND j.state NOT IN('complete','held'))", (identifier,))
            count = db.execute('SELECT COUNT(*) FROM run_albums WHERE run_id=? AND excluded=0', (identifier,)).fetchone()[0]
            flag = plan['test_run'] if test_run is None else test_run
            if type(flag) is not bool or not 1 <= count <= 20 or (flag and count != 1):
                raise PlanningError('Select 1–20 albums; test run requires exactly one')
            if attempted and flag != plan['test_run']:
                raise PlanningError('Test-run scope cannot change after work starts', 409)
            db.execute('UPDATE runs SET title=?,test_run=?,revision=revision+1 WHERE id=?', (title.strip(), int(flag), identifier))
            db.execute('INSERT OR IGNORE INTO edition_matches(run_id,album_id) SELECT run_id,album_id FROM run_albums WHERE run_id=? AND excluded=0 AND confirmation_id IS NULL',(identifier,))
        return self.plan(identifier)

    def attempt_history(self, album_id=None):
        with self.service.connect() as db:
            query = '''SELECT j.id AS job_id,j.run_id,j.album_id,j.state AS job_state,j.evidence_json,
                       ra.candidate_json,a.created_at AS attempted_at,d.decision,d.state AS import_state,
                       d.decided_at,d.reason FROM download_jobs j JOIN run_albums ra
                       ON ra.run_id=j.run_id AND ra.album_id=j.album_id
                       LEFT JOIN acquisition_attempts a ON a.id=j.attempt_id
                       LEFT JOIN import_decisions d ON d.job_id=j.id'''
            rows = db.execute(query + (' WHERE j.album_id=?' if album_id is not None else '') + ' ORDER BY a.created_at DESC,j.rowid DESC', () if album_id is None else (album_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            summary = json.loads(item.pop('candidate_json'))
            report = json.loads(item.pop('evidence_json') or '{}')
            item.update(artist=summary['artist'],title=summary['title'],report_outcome=report.get('outcome'),reason=item['reason'] or '')
            result.append(item)
        return result

    def visible_history(self):
        from .history import visible_history
        return visible_history(self.service)

    def delete_history(self, history_id):
        if not isinstance(history_id,str) or len(history_id)>200:
            raise PlanningError('Invalid history row')
        with self.service.connect() as db:
            if db.execute('SELECT 1 FROM history_deletions WHERE history_id=?',(history_id,)).fetchone():
                return
        if not any(row['history_id']==history_id for row in self.visible_history()):
            raise PlanningError('Completed history row not found',404)
        with self.service.connect() as db:
            db.execute('INSERT OR IGNORE INTO history_deletions VALUES(?,?)',(history_id,now()))
