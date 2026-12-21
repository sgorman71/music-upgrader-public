"""Persistent catalog safeguards and sanitized request accounting."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import math
import random
from .workflow import now
from .settings import discovery_settings
from .adapters import MetadataBackgroundYield, MetadataRateLimited, _BACKGROUND

_BATCH = ContextVar('catalog_batch', default=None)
_ALBUM = ContextVar('catalog_album', default=None)
_BACKOFF = (90, 180, 360, 720, 1440)
_CATEGORIES = ('search', 'album', 'tracks')


class CatalogPolicy:
    def __init__(self, service):
        self.service = service
        self._maintenance_at = 0

    @contextmanager
    def batch_context(self, batch_id, album_id):
        batch, album = _BATCH.set(batch_id), _ALBUM.set(album_id)
        try:
            yield
        finally:
            _ALBUM.reset(album)
            _BATCH.reset(batch)

    def cooldown_seconds(self):
        if self.service is None:
            return 0
        with self.service.connect() as db:
            row = db.execute('SELECT blocked_until FROM catalog_control WHERE id=1').fetchone()
        return max(0, math.ceil((row[0] - now()) / 1000))

    def can_run(self):
        return self.cooldown_seconds() == 0

    def _prune(self, db, instant):
        db.execute('DELETE FROM catalog_requests WHERE started_at<?', (instant - 30 * 86400000,))
        db.execute('DELETE FROM catalog_steps WHERE batch_id IN (SELECT id FROM discovery_batches WHERE finished_at<?)', (instant - 30 * 86400000,))

    def maintenance(self):
        """Expire telemetry while idle too; Status itself remains read-only."""
        instant = now()
        if instant < self._maintenance_at:
            return
        with self.service.connect() as db:
            self._prune(db, instant)
            db.execute("DELETE FROM catalog_steps WHERE json_extract(value_json,'$.saved_at')<=?", (instant - 86400000,))
        self._maintenance_at = instant + 3600000

    def before_request(self, category):
        if category not in _CATEGORIES:
            raise ValueError('Unknown catalog request category')
        instant, background = now(), _BACKGROUND.get()
        batch_id = _BATCH.get() if background else None
        rejection, started = None, None
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._prune(db, instant)
            settings = discovery_settings(db)
            control = db.execute('SELECT * FROM catalog_control WHERE id=1').fetchone()
            if control['blocked_until'] > instant:
                rejection = MetadataRateLimited((control['blocked_until'] - instant) / 1000)
            elif background and control['next_request_at'] > instant:
                rejection = MetadataBackgroundYield('Background catalog pacing')
            elif batch_id:
                batch = db.execute('SELECT * FROM discovery_batches WHERE id=?', (batch_id,)).fetchone()
                settings = discovery_settings(db, batch)
                if not batch or batch['state'] != 'running':
                    rejection = MetadataBackgroundYield('Background batch is not active')
                elif batch['requests'] >= settings['requests_per_batch']:
                    db.execute("UPDATE discovery_batches SET state='budget_exhausted',finished_at=? WHERE id=?", (instant, batch_id))
                    db.execute('UPDATE discovery_schedule SET next_check_at=? WHERE id=1', (instant + random.randint(settings['wait_min_minutes'] * 60000, settings['wait_max_minutes'] * 60000),))
                    rejection = MetadataBackgroundYield('Background catalog request budget reached')
                else:
                    db.execute('UPDATE discovery_batches SET requests=requests+1 WHERE id=?', (batch_id,))
            if rejection is None:
                if background:
                    db.execute('UPDATE catalog_control SET next_request_at=? WHERE id=1', (instant + settings['request_spacing_seconds'] * 1000,))
                cursor = db.execute('INSERT INTO catalog_requests(started_at,category,album_id,batch_id,origin,outcome) VALUES(?,?,?,?,?,?)', (instant, category, _ALBUM.get(), batch_id, 'background' if background else 'interactive', 'request'))
                started = (cursor.lastrowid, instant)
            else:
                db.execute('INSERT INTO catalog_requests(started_at,category,album_id,batch_id,origin,outcome) VALUES(?,?,?,?,?,?)', (instant, category, _ALBUM.get(), batch_id, 'background' if background else 'interactive', 'deferred'))
        if rejection is not None:
            raise rejection
        return started

    def after_request(self, category, started, status, retry_after=None):
        if category not in _CATEGORIES or started is None:
            raise ValueError('Invalid catalog audit completion')
        request_id, instant = started
        completed = now()
        delay = self._retry_seconds(retry_after) if status == 429 else None
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE catalog_requests SET status=?,duration_ms=?,retry_after=? WHERE id=?', (status, max(0, completed - instant), delay, request_id))
            if status == 429:
                control = db.execute('SELECT * FROM catalog_control WHERE id=1').fetchone()
                level = min(control['backoff_level'] + 1, len(_BACKOFF))
                until = completed + max(delay, _BACKOFF[level - 1] * 60) * 1000
                db.execute('UPDATE catalog_control SET blocked_until=MAX(blocked_until,?),backoff_level=?,last_retry_after=?,last_429_at=? WHERE id=1', (until, level, delay, completed))
                if _BATCH.get():
                    db.execute('UPDATE discovery_batches SET rate_limited=1 WHERE id=?', (_BATCH.get(),))

    @staticmethod
    def _retry_seconds(value):
        from email.utils import parsedate_to_datetime
        value = str(value or '').strip()
        if value.isascii() and value.isdecimal() and len(value) <= 12:
            return max(1, int(value))
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is not None:
                return max(1, math.ceil(date.timestamp() - now() / 1000))
        except (TypeError, ValueError, OverflowError):
            pass
        return 30

    def record_local(self, category, outcome):
        if category not in _CATEGORIES or outcome not in ('cache_hit', 'deferred'):
            return
        instant = now()
        with self.service.connect() as db:
            self._prune(db, instant)
            db.execute('INSERT INTO catalog_requests(started_at,category,album_id,batch_id,origin,outcome) VALUES(?,?,?,?,?,?)', (instant, category, _ALBUM.get(), _BATCH.get(), 'background' if _BACKGROUND.get() else 'interactive', outcome))

    @staticmethod
    def _step_key(key):
        return sha256(json.dumps(key, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def cached_step(self, key):
        if _BATCH.get() is None or _ALBUM.get() is None:
            return None
        with self.service.connect() as db:
            row = db.execute('SELECT value_json FROM catalog_steps WHERE album_id=? AND step_key=? ORDER BY rowid DESC LIMIT 1', (_ALBUM.get(), self._step_key(key))).fetchone()
        if row:
            saved = json.loads(row[0])
            if saved['saved_at'] > now() - 86400000:
                return saved['value']
        return None

    def save_step(self, key, value):
        if _BATCH.get() is None or _ALBUM.get() is None:
            return
        serialized = json.dumps({'saved_at': now(), 'value': value})
        if len(serialized.encode()) > 8 * 1024 * 1024:
            return
        with self.service.connect() as db:
            db.execute('INSERT OR REPLACE INTO catalog_steps VALUES(?,?,?,?)', (_BATCH.get(), _ALBUM.get(), self._step_key(key), serialized))

    def finish_batch(self, batch_id, outcome='complete'):
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            batch = db.execute('SELECT * FROM discovery_batches WHERE id=?', (batch_id,)).fetchone()
            if (batch and outcome == 'complete' and batch['state'] == 'complete'
                    and not batch['rate_limited'] and not batch['recovery_applied']):
                db.execute('UPDATE catalog_control SET backoff_level=MAX(0,backoff_level-1) WHERE id=1')
                db.execute('UPDATE discovery_batches SET recovery_applied=1 WHERE id=?', (batch_id,))
            if outcome == 'complete':
                db.execute('DELETE FROM catalog_steps WHERE batch_id=?', (batch_id,))

    def status_snapshot(self):
        instant = now()
        with self.service.connect() as db:
            control = dict(db.execute('SELECT * FROM catalog_control WHERE id=1').fetchone())
            schedule = db.execute('SELECT next_check_at FROM discovery_schedule WHERE id=1').fetchone()
            batches = [dict(row) for row in db.execute("SELECT b.*,COUNT(i.album_id) AS selected,SUM(CASE WHEN i.state='complete' THEN 1 ELSE 0 END) AS completed FROM discovery_batches b LEFT JOIN discovery_batch_items i ON i.batch_id=b.id GROUP BY b.id ORDER BY b.created_at DESC,b.rowid DESC LIMIT 10")]
            activity = {}
            for label, age in (('hour', 3600000), ('day', 86400000)):
                row = db.execute("SELECT SUM(outcome='request') AS requests,SUM(outcome='request' AND status=429) AS rate_limits,SUM(outcome='cache_hit') AS cache_hits,SUM(outcome='deferred') AS deferred FROM catalog_requests WHERE started_at>?", (instant - age,)).fetchone()
                activity[label] = {k: row[k] or 0 for k in row.keys()}
            last_requests = [dict(row) for row in db.execute('SELECT * FROM catalog_requests ORDER BY id DESC LIMIT 20')]
        with self.service.connect() as db:
            effective = discovery_settings(db, next((row for row in batches if row['state'] == 'running'), None))
        current = next((row for row in batches if row['state'] == 'running'), None)
        level = control['backoff_level']
        next_wake = schedule[0] if schedule else None
        return {'settings': effective, 'state': 'cooling_down' if control['blocked_until'] > instant else 'working' if current else 'waiting', 'next_wake_at': max(next_wake or 0, control['blocked_until']) or None, 'blocked_until': control['blocked_until'], 'backoff_level': level, 'backoff_minutes': _BACKOFF[level - 1] if level else 0, 'last_retry_after': control['last_retry_after'], 'last_429_at': control['last_429_at'], 'current_batch': current, 'recent_batches': batches, 'activity': activity, 'last_requests': last_requests}
