"""Project complete plan lookup observations into current discovery evidence."""
import json
from .workflow import now


def record_lookup(db, album_id, library, tidal, library_id, tidal_id, origin="manual_plan"):
    if library.get('complete') is not True or tidal.get('complete') is not True:
        return
    stamp = tidal.get('observed_at')
    if type(stamp) is not int or stamp <= 0 or stamp > now() or library.get('id') != album_id:
        return
    db.execute('INSERT OR IGNORE INTO plan_lookup_evidence(album_id,country,tidal_id,observed_at,recorded_at,origin,library_snapshot_id,tidal_snapshot_id) VALUES(?,?,?,?,?,?,?,?)',
               (album_id,tidal['country'],tidal['id'],stamp,now(),origin,library_id,tidal_id))
    reconcile(db, tidal['country'])


def reconcile(db, country):
    scan = db.execute("SELECT id FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1").fetchone()
    if not scan:
        return
    sid = scan[0]
    for evidence in db.execute("SELECT e.* FROM plan_lookup_evidence e JOIN review_snapshots l ON l.id=e.library_snapshot_id JOIN review_snapshots t ON t.id=e.tidal_snapshot_id WHERE e.country=? AND e.observed_at<=? AND json_extract(l.canonical_json,'$.complete')=1 AND json_extract(t.canonical_json,'$.complete')=1 ORDER BY e.observed_at,e.id", (country,now())).fetchall():
        # Positional rows also support migration connections without a row factory.
        eid,aid,region,tid,stamp,recorded,origin,libid,tidid = tuple(evidence)
        row = db.execute('SELECT state,result_json FROM discovery_items WHERE scan_id=? AND album_id=?',(sid,aid)).fetchone()
        if not row or row[0] == 'unavailable':
            continue
        key = f'plan-lookup:{sid}:{eid}'
        # One event per album observation, independent of page views and confirmation.
        if not db.execute('SELECT 1 FROM check_events WHERE scan_id=? AND album_id=? AND checked_at=? AND outcome=\'success\'',(sid,aid,stamp)).fetchone():
            db.execute('INSERT OR IGNORE INTO check_events(event_key,scan_id,album_id,checked_at,recorded_at,outcome,provenance,origin,source) VALUES(?,?,?,?,?,?,?,?,?)',
                       (key,sid,aid,stamp,recorded,'success','actual',origin,'legacy' if origin=='saved_plan' else 'verified_tidal'))
        details=json.loads(row[1])
        failure=db.execute('SELECT last_success_at,error_source,error_at FROM discovery_failures WHERE scan_id=? AND album_id=?',(sid,aid)).fetchone()
        latest=max(details.get('last_checked_at') or 0,(failure[0] or 0) if failure else 0)
        db.execute('INSERT OR IGNORE INTO discovery_failures(scan_id,album_id) VALUES(?,?)',(sid,aid))
        db.execute('UPDATE discovery_failures SET last_success_at=max(coalesce(last_success_at,0),?) WHERE scan_id=? AND album_id=?',(stamp,sid,aid))
        if stamp < latest:
            continue
        unresolved=bool(failure and failure[1] and (failure[1]!='tidal' or (failure[2] or 0)>stamp))
        if not unresolved:
            db.execute("UPDATE discovery_failures SET error_source=NULL,error_stage=NULL,error_category=NULL,error_at=NULL,consecutive_failures=0,next_retry_at=NULL,held=0 WHERE scan_id=? AND album_id=?",(sid,aid))
            details['check_status']='checked'
        details.update(last_checked_at=stamp,last_checked_at_estimated=False,lookup_source='tidal',plan_lookup_id=eid)
        db.execute('UPDATE discovery_items SET result_json=? WHERE scan_id=? AND album_id=?',(json.dumps(details),sid,aid))
