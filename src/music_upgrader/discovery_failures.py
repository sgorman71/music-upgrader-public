"""Durable sanitized failures, independent of candidate presentation."""
import socket
from urllib.error import HTTPError, URLError
from .workflow import now


class DiscoveryFailures:
    def __init__(self, service):
        self.service = service

    @staticmethod
    def _ensure(db, scan_id, album_id):
        db.execute('INSERT OR IGNORE INTO discovery_failures(scan_id,album_id) VALUES(?,?)',(scan_id,album_id))

    def start(self, db, scan_id, album_id):
        self._ensure(db,scan_id,album_id)
        db.execute('UPDATE discovery_failures SET last_attempt_at=? WHERE scan_id=? AND album_id=?',(now(),scan_id,album_id))

    def success(self, db, scan_id, album_id):
        self._ensure(db,scan_id,album_id)
        db.execute('UPDATE discovery_failures SET last_success_at=?,error_source=NULL,error_stage=NULL,error_category=NULL,error_at=NULL,consecutive_failures=0,next_retry_at=NULL,held=0 WHERE scan_id=? AND album_id=?',(now(),scan_id,album_id))

    def fail(self, db, scan_id, album_id, error, stage, source='metadata'):
        from .adapters import MetadataBackgroundYield, MetadataRateLimited
        if isinstance(error,(MetadataBackgroundYield,MetadataRateLimited)):
            return
        self._ensure(db,scan_id,album_id)
        category = ('timeout' if isinstance(error,(TimeoutError,socket.timeout)) else 'http_error' if isinstance(error,HTTPError) else 'transport' if isinstance(error,(URLError,ConnectionError,OSError)) else 'invalid_metadata' if isinstance(error,(ValueError,KeyError,TypeError)) else 'unexpected_error')
        typed = getattr(error, 'category', None)
        if typed in ('timeout','http_error','transport','invalid_metadata'):
            category = typed
        stage = stage if stage in ('library','search','edition','matching','confirmation','lookup') else 'lookup'
        source = source if source in ('lidarr','tidal','metadata') else 'metadata'
        stamp = now()
        count = db.execute('SELECT consecutive_failures FROM discovery_failures WHERE scan_id=? AND album_id=?',(scan_id,album_id)).fetchone()[0]+1
        db.execute('UPDATE discovery_failures SET last_attempt_at=?,error_source=?,error_stage=?,error_category=?,error_at=?,consecutive_failures=?,next_retry_at=?,held=? WHERE scan_id=? AND album_id=?',(stamp,source,stage,category,stamp,count,stamp+min(60,15*2**min(count-1,2))*60000,int(count>=3),scan_id,album_id))
        db.execute('INSERT INTO discovery_failure_events(scan_id,album_id,attempted_at,source,stage,category) VALUES(?,?,?,?,?,?)',(scan_id,album_id,stamp,source,stage,category))

    def retry(self, db, scan_id, album_id):
        self._ensure(db,scan_id,album_id)
        db.execute('UPDATE discovery_failures SET held=0,consecutive_failures=0,next_retry_at=NULL WHERE scan_id=? AND album_id=?',(scan_id,album_id))

    @staticmethod
    def project(details, row):
        result = dict(details)
        if row is not None:
            result.update(dict(row))
            result['error_active'] = row['error_category'] is not None
        else:
            result['error_active'] = details.get('check_status')=='failed' or str(details.get('reason','')).startswith('Metadata unavailable')
        return result
