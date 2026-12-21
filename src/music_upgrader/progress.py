"""Append-only album check evidence and measured backlog snapshots."""
import json
from .workflow import now
from .settings import discovery_settings
from .discovery_rules import active_album_ids, queue_key


class ProgressHistory:
    def __init__(self, service):
        self.service = service
        self._next_snapshot = 0

    def record_check(self, db, scan_id, album_id, result, batch_id=None, origin='live', source='legacy'):
        stamp = result.get('last_checked_at')
        if type(stamp) is not int:
            return
        failed = result.get('check_status') == 'failed' or str(result.get('reason', '')).startswith('Metadata unavailable')
        success = result.get('check_status') == 'checked' or result.get('state') == 'matched' or result.get('reason') == 'Artist, album, version and complete track listing match.'
        if not failed and not success:
            return
        provenance = 'estimated' if result.get('last_checked_at_estimated') else 'actual'
        key = f'{scan_id}:{album_id}:{stamp}:{origin}'
        db.execute('INSERT OR IGNORE INTO check_events(event_key,scan_id,album_id,checked_at,recorded_at,outcome,provenance,origin,batch_id,source) VALUES(?,?,?,?,?,?,?,?,?,?)',
                   (key, scan_id, album_id, stamp, now(), 'failed' if failed else 'success', provenance, origin, batch_id, source if source in ('verified_tidal','lidarr') and origin == 'live' else 'legacy'))

    def maintain(self, automation):
        instant = now()
        with self.service.connect() as db:
            from .lookup_reconciliation import reconcile
            reconcile(db, automation.planning.country)
        if instant < self._next_snapshot:
            return
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            scan = db.execute("SELECT id FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1").fetchone()
            if not scan:
                return
            sid = scan['id']
            rows = db.execute('SELECT * FROM discovery_items WHERE scan_id=?', (sid,)).fetchall()
            tracking = db.execute('SELECT 1 FROM progress_tracking WHERE scan_id=?', (sid,)).fetchone()
            if not tracking:
                for row in rows:
                    result = json.loads(row['result_json'])
                    # A live event recorded before initial seeding is already evidence.
                    if not db.execute('SELECT 1 FROM check_events WHERE scan_id=? AND album_id=? AND checked_at=?', (sid,row['album_id'],result.get('last_checked_at'))).fetchone():
                        self.record_check(db,sid,row['album_id'],result,origin='seed')
                db.execute('INSERT INTO progress_tracking VALUES(?,?)',(sid,instant))
            last = db.execute('SELECT MAX(observed_at) FROM progress_snapshots WHERE scan_id=?',(sid,)).fetchone()[0]
            if last is not None and instant-last < 300000:
                self._next_snapshot = last+300000
                return
            schedule = db.execute('SELECT next_check_at FROM discovery_schedule WHERE id=1').fetchone()
            control = db.execute('SELECT blocked_until FROM catalog_control WHERE id=1').fetchone()
        with self.service.connect() as db:
            counts=progress_counts(db,sid,rows,instant)
        total,unchecked,stale,eligible,failed,queued=(counts[k] for k in ('total','unchecked','stale','eligible','failed','queued'))
        with self.service.connect() as db:
            db.execute('INSERT INTO progress_snapshots(scan_id,observed_at,total,unchecked,stale,eligible,failed,queued,next_wake_at,blocked_until,definition_version) VALUES(?,?,?,?,?,?,?,?,?,?,2)',
                       (sid,instant,total,unchecked,stale,eligible,failed,queued,schedule[0] if schedule else None,control[0] if control else None))
            db.execute('DELETE FROM progress_snapshots WHERE observed_at<?',(instant-30*86400000,))
        self._next_snapshot=instant+300000


def progress_counts(db, scan_id, rows, instant):
    """Bulk saved-state eligibility, matching discovery's exclusion rules."""
    scan=db.execute('SELECT include_previous FROM discovery_scans WHERE id=?',(scan_id,)).fetchone()
    active = active_album_ids(db)
    counts=dict.fromkeys(('total','unchecked','stale','eligible','failed','queued'),0)
    sync_active = db.execute('SELECT inventory_at FROM lidarr_sync_state WHERE id=1').fetchone()
    baselines = {r['album_id']: r for r in db.execute('SELECT album_id,succeeded_at,error FROM lidarr_albums WHERE available=1')}
    settings = discovery_settings(db)
    failures = {r['album_id']: dict(r) for r in db.execute('SELECT * FROM discovery_failures WHERE scan_id=?', (scan_id,))}
    for row in rows:
        if row['state']=='unavailable':
            continue
        result=json.loads(row['result_json'])
        attempt = failures.get(row['album_id'])
        stamp = attempt['last_success_at'] if attempt is not None else (None if result.get('check_status') == 'failed' else result.get('last_checked_at'))
        old=type(stamp) is int and stamp < instant-settings['recheck_days']*86400000
        counts['total']+=1
        counts['unchecked']+=stamp is None
        counts['stale']+=old
        counts['failed'] += bool(attempt['error_category']) if attempt is not None else result.get('check_status') == 'failed'
        counts['queued']+=row['state']=='pending'
        baseline = baselines.get(row['album_id'])
        ready = not sync_active or sync_active[0] is None or (baseline and baseline['succeeded_at'] is not None and not baseline['error'] and instant-baseline['succeeded_at'] < 300000)
        if ready and row['state']!='planned' and row['album_id'] not in active:
            counts['eligible'] += queue_key(result, row['album_id'], instant, settings['recheck_days'], attempt=failures.get(row['album_id'])) is not None
    return counts
