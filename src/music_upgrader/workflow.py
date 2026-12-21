"""Durable, single-coordinator simulation workflow. No network acquisitions."""
import json
import sqlite3
import uuid
from pathlib import Path
import wave
from .capture import capture_workspace, cleanup_workspace, inventory, reserve_capture, verify_artifact
from .policy import measure_file, evaluate_track, evaluate_album
from .database import migrate
from contextlib import contextmanager
from datetime import datetime, timezone


def now():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


class WorkflowError(ValueError):
    pass


class Service:
    def __init__(self, database):
        self.database = str(database)
        self.storage = Path(database).resolve().parent / (Path(database).name + '-candidate-storage')
        self.workspace = self.storage / 'workspace'
        self.artifact_root = self.storage / 'artifacts'
        for directory in (self.workspace, self.artifact_root):
            directory.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            migrate(db)
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Database integrity check failed')
            interrupted = db.execute("SELECT id,run_id,album_id FROM acquisition_attempts WHERE state='verifying'").fetchall()
            for attempt in interrupted:
                db.execute("UPDATE acquisition_attempts SET state='needs_reconciliation' WHERE id=?", (attempt['id'],))
                db.execute("UPDATE run_albums SET state='needs_reconciliation' WHERE run_id=? AND album_id=?", (attempt['run_id'], attempt['album_id']))
                db.execute("UPDATE runs SET state='paused' WHERE id=?", (attempt['run_id'],))
                self.event(db, attempt['run_id'], 'recovery_hold', {'attempt_id': attempt['id']})
            held = db.execute("SELECT DISTINCT a.run_id FROM acquisition_attempts a JOIN workflow_claims c ON c.attempt_id=a.id").fetchall()
            for run in held:
                db.execute("UPDATE runs SET state='paused' WHERE id=?", (run['run_id'],))
            self.integrity_hold = False
            referenced = set()
            for artifact in db.execute('SELECT * FROM artifacts').fetchall():
                referenced.add(artifact['relative_path'])
                try:
                    manifest = verify_artifact({'path': str(self.artifact_root / artifact['relative_path']),
                                                'manifest_hash': artifact['manifest_hash']}, attempt_id=artifact['attempt_id'])
                    stored = {(r['relative_path'], r['size_bytes'], r['file_hash']) for r in db.execute('SELECT * FROM artifact_files WHERE artifact_id=?', (artifact['id'],))}
                    actual = {(r['path'], r['size_bytes'], r['sha256']) for r in manifest['files']}
                    if actual != stored:
                        raise ValueError('database artifact manifest mismatch')
                except (ValueError, OSError, KeyError, TypeError):
                    self.integrity_hold = True
                    db.execute("UPDATE artifacts SET state='corrupt' WHERE id=?", (artifact['id'],))
                    self.event(db, artifact['id'], 'artifact_integrity_hold', {})
            if any(path.name not in referenced for path in self.artifact_root.iterdir()):
                self.integrity_hold = True
            if self.integrity_hold:
                db.execute("UPDATE runs SET state='paused' WHERE state='planned' AND mode='simulation'")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        try:
            with db:
                yield db
        finally:
            db.close()

    def event(self, db, entity, kind, details):
        db.execute('INSERT INTO workflow_events(entity_id,event_type,details_json,created_at) VALUES(?,?,?,?)',
                   (entity, kind, json.dumps(details, sort_keys=True), now()))

    def create_run(self, album_ids, test_run=False, idempotency_key=None):
        if not isinstance(album_ids, list) or not album_ids or any(type(a) is not int or a < 1 for a in album_ids):
            raise WorkflowError('Select positive integer album IDs')
        if len(set(album_ids)) != len(album_ids):
            raise WorkflowError('Duplicate album selection')
        if type(test_run) is not bool or (test_run and len(album_ids) != 1):
            raise WorkflowError('Test runs require exactly one album')
        payload = json.dumps({'album_ids': album_ids, 'test_run': test_run}, sort_keys=True)
        if idempotency_key is not None and (not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 200):
            raise WorkflowError('Invalid idempotency key')
        rid = str(uuid.uuid4())
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if idempotency_key is not None:
                existing = db.execute('SELECT * FROM requests WHERE idempotency_key=?', (idempotency_key,)).fetchone()
                if existing:
                    if existing['payload_json'] != payload:
                        raise WorkflowError('Idempotency key belongs to a different request')
                    return self.get_run(existing['run_id'])
            db.execute('INSERT INTO runs(id,test_run,state,created_at) VALUES(?,?,?,?)', (rid, int(test_run), 'planned', now()))
            for position, album in enumerate(album_ids):
                db.execute('INSERT INTO run_albums(run_id,album_id,position,state) VALUES(?,?,?,?)',
                           (rid, album, position, 'awaiting_confirmation'))
            if idempotency_key is not None:
                db.execute('INSERT INTO requests VALUES(?,?,?)', (idempotency_key, payload, rid))
            self.event(db, rid, 'run_created' , {'album_ids': album_ids, 'simulation': True})
        return self.get_run(rid)

    def confirm_edition(self, run_id, album_id, candidate):
        # Explicit synthetic evidence only. Production catalog identities are not accepted.
        if not isinstance(candidate, dict) or candidate.get('simulation') is not True:
            raise WorkflowError('Prototype accepts simulated edition evidence only')
        required = ('provider_album_id', 'region', 'tracks', 'baseline')
        if any(not candidate.get(k) for k in required):
            raise WorkflowError('Edition requires provider_album_id, region, tracks and baseline')
        if not isinstance(candidate['tracks'], list) or not 1 <= len(candidate['tracks']) <= 100:
            raise WorkflowError('Simulated edition requires between 1 and 100 tracks')
        if not isinstance(candidate['baseline'], dict):
            raise WorkflowError('Baseline evidence must be an object')
        # Only allow matching evidence; credentials and arbitrary raw API dumps are never persisted.
        if set(candidate) - {'simulation', 'provider_album_id', 'region', 'tracks', 'baseline'}:
            raise WorkflowError('Unsupported edition fields')
        for field in ('provider_album_id', 'region'):
            if not isinstance(candidate[field], str) or not 1 <= len(candidate[field]) <= 100:
                raise WorkflowError('Invalid edition identity')
        if any(type(track) not in (str, int) or len(str(track)) > 100 for track in candidate['tracks']):
            raise WorkflowError('Invalid track identifiers')
        if len(set(map(str, candidate['tracks']))) != len(candidate['tracks']):
            raise WorkflowError('Duplicate edition track identifiers')
        if set(candidate['baseline']) - {'fixture', 'demo', 'codec', 'bits', 'sample_rate_hz'}:
            raise WorkflowError('Unsupported baseline fields')
        for field, value in candidate['baseline'].items():
            if field in ('fixture', 'demo') and type(value) is not bool:
                raise WorkflowError('Fixture flags must be booleans')
            if field == 'codec' and (not isinstance(value, str) or len(value) > 32):
                raise WorkflowError('Invalid baseline codec')
            if field in ('bits', 'sample_rate_hz') and (type(value) is not int or value <= 0):
                raise WorkflowError('Invalid baseline measurement')
        encoded = json.dumps(candidate, sort_keys=True, allow_nan=False)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT a.state,r.mode FROM run_albums a JOIN runs r ON r.id=a.run_id WHERE a.run_id=? AND a.album_id=?', (run_id, album_id)).fetchone()
            if row and row['mode'] != 'simulation':
                raise WorkflowError('Library plans cannot accept simulated edition evidence')
            if not row or row['state'] != 'awaiting_confirmation':
                raise WorkflowError('Album is absent or already confirmed')
            db.execute('UPDATE run_albums SET state=?,candidate_json=? WHERE run_id=? AND album_id=?',
                       ('confirmed', encoded, run_id, album_id))
            self.event(db, run_id, 'edition_confirmed', {'album_id': album_id, 'simulation': True})
        return self.get_run(run_id)

    def pause(self, run_id):
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM runs WHERE id=?', (run_id,)).fetchone():
                raise WorkflowError('Unknown run')
            db.execute("UPDATE runs SET state='paused' WHERE id=?", (run_id,))
            self.event(db, run_id, 'operator_paused', {})
        return self.get_run(run_id)

    def execute_next(self, run_id):
        if self.integrity_hold:
            raise WorkflowError('Artifact integrity hold; reconciliation required')
        attempt_id = str(uuid.uuid4())
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            if run and run['mode'] != 'simulation':
                raise WorkflowError('Acquisition is not enabled for library plans')
            if not run or run['state'] != 'planned':
                raise WorkflowError('Run is absent, paused or complete')
            if db.execute('SELECT 1 FROM workflow_claims').fetchone():
                raise WorkflowError('Workspace held; reconcile before continuing')
            row = db.execute("SELECT * FROM run_albums WHERE run_id=? AND state IN ('confirmed','awaiting_confirmation','needs_reconciliation') ORDER BY position LIMIT 1", (run_id,)).fetchone()
            if not row or row['state'] != 'confirmed':
                raise WorkflowError('Next album requires confirmation or reconciliation')
            if inventory(self.workspace):
                raise WorkflowError('Workspace is not empty; reconciliation required')
            candidate = json.loads(row['candidate_json'])
            db.execute('INSERT INTO acquisition_attempts VALUES(?,?,?,?,?,?)', (attempt_id, run_id, row['album_id'], 'verifying', 'MAX', now()))
            db.execute('INSERT INTO workflow_claims VALUES(?,?)', ('worker-workspace:simulation', attempt_id))
            db.execute('INSERT INTO external_operations VALUES(?,?,?,?,?)', (str(uuid.uuid4()), attempt_id, 'simulate', 'prepared', now()))
            db.execute("UPDATE run_albums SET state='verifying' WHERE run_id=? AND album_id=?", (run_id, row['album_id']))
            self.event(db, run_id, 'simulation_started', {'attempt_id': attempt_id})
        try:
            # Generate tiny local PCM fixtures. This adapter has no external service or download code.
            reserve_capture([self.workspace, self.artifact_root], len(candidate['tracks']) * 20000 + 65536)
            for index, track in enumerate(candidate['tracks']):
                with wave.open(str(self.workspace / f'{index + 1:03}.wav'), 'wb') as audio:
                    audio.setnchannels(2)
                    audio.setsampwidth(2)
                    audio.setframerate(44100)
                    audio.writeframes(b'\0' * 4 * 2205)
            artifact = capture_workspace(self.workspace, self.artifact_root, attempt_id, writer_complete=True,
                                         budget_roots=[self.workspace, self.artifact_root])
            measurements = []
            for entry in artifact['manifest']['files']:
                delivered = measure_file(Path(artifact['path']) / 'audio' / entry['path'])
                delivered.update(atmos=False, fallback='simulated_not_provider_delivery')
                measurements.append(evaluate_track(candidate['baseline'], delivered, edition_confirmed=True))
            report = evaluate_album(measurements, complete=len(measurements) == len(candidate['tracks']))
            report.update(simulation=True, outcome='review_required', requested_quality='MAX', requested_channels=2,
                          reason_codes=['SIMULATED_AUDIO_NOT_ACQUIRED'], artifact_id=artifact['manifest']['artifact_id'])
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                aid = artifact['manifest']['artifact_id']
                db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?)', (aid, attempt_id, aid, artifact['manifest_hash'], 'sealed', now()))
                for entry in artifact['manifest']['files']:
                    db.execute('INSERT INTO artifact_files VALUES(?,?,?,?)', (aid, entry['path'], entry['size_bytes'], entry['sha256']))
                db.execute('INSERT INTO verification_runs VALUES(?,?,?,?,?,?)', (str(uuid.uuid4()), aid, json.dumps(candidate['baseline']), 'prototype-1', json.dumps(report), now()))
                db.execute("UPDATE acquisition_attempts SET state='captured' WHERE id=?", (attempt_id,))
                db.execute("UPDATE external_operations SET state='succeeded' WHERE attempt_id=? AND kind='simulate'", (attempt_id,))
                db.execute('INSERT INTO external_operations VALUES(?,?,?,?,?)', (str(uuid.uuid4()), attempt_id, 'cleanup_workspace', 'prepared', now()))
                self.event(db, run_id, 'artifact_sealed', {'artifact_id': aid, 'attempt_id': attempt_id})
            cleanup_workspace(self.workspace, artifact, writer_complete=True, durable_recorded=True)
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("UPDATE external_operations SET state='succeeded' WHERE attempt_id=? AND kind='cleanup_workspace'", (attempt_id,))
                db.execute('DELETE FROM workflow_claims WHERE attempt_id=?', (attempt_id,))
                db.execute('UPDATE run_albums SET state=?,report_json=? WHERE run_id=? AND album_id=?',
                           ('review_required', json.dumps(report), run_id, row['album_id']))
                self.event(db, run_id, 'simulation_reported', {'album_id': row['album_id']})
                remaining = db.execute("SELECT count(*) FROM run_albums WHERE run_id=? AND state IN ('confirmed','awaiting_confirmation','needs_reconciliation')", (run_id,)).fetchone()[0]
                # An operator pause during verification remains effective.
                db.execute("UPDATE runs SET state=? WHERE id=? AND state!='paused'", ('planned' if remaining else 'complete', run_id))
        except Exception:
            with self.connect() as db:
                db.execute("UPDATE acquisition_attempts SET state='needs_reconciliation' WHERE id=?", (attempt_id,))
                db.execute("UPDATE run_albums SET state='needs_reconciliation' WHERE run_id=? AND album_id=?", (run_id, row['album_id']))
                db.execute("UPDATE runs SET state='paused' WHERE id=?", (run_id,))
                self.event(db, run_id, 'recovery_hold', {'attempt_id': attempt_id, 'reason': 'simulation_or_integrity_failure'})
            raise WorkflowError('Simulation held; inspect integrity and reconciliation state') from None
        return self.get_run(run_id)

    def get_run(self, run_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            if not row:
                raise WorkflowError('Unknown run')
            result = dict(row)
            result['test_run'] = bool(result['test_run'])
            result['simulation'] = result['mode'] == 'simulation'
            result['albums'] = []
            for album in db.execute('SELECT * FROM run_albums WHERE run_id=? ORDER BY position', (run_id,)):
                item = dict(album)
                for field in ('candidate_json', 'report_json'):
                    item[field.removesuffix('_json')] = json.loads(item.pop(field)) if item[field] else None
                result['albums'].append(item)
            return result

    def list_runs(self):
        with self.connect() as db:
            ids = [r[0] for r in db.execute('SELECT id FROM runs ORDER BY created_at DESC')]
        return [self.get_run(rid) for rid in ids]
