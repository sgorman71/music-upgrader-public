"""Visible completed history; operational evidence is never deleted."""
import json


def visible_history(service):
    with service.connect() as db:
        hidden = {r[0] for r in db.execute('SELECT history_id FROM history_deletions')}
        archive_dates = {r[0]:r[1] for r in db.execute("SELECT entity_id,MAX(created_at) FROM workflow_events WHERE event_type='plan_archive' GROUP BY entity_id")}
        albums = db.execute("SELECT r.id AS run_id,r.lifecycle,r.created_at,ra.album_id,ra.candidate_json,ra.excluded FROM runs r JOIN run_albums ra ON ra.run_id=r.id WHERE r.mode='metadata_only'").fetchall()
        jobs = db.execute('''SELECT j.*,a.created_at AS attempted_at,a.state AS attempt_state,
            d.decision,d.state AS import_state,d.decided_at,d.reason AS decision_reason
            FROM download_jobs j LEFT JOIN acquisition_attempts a ON a.id=j.attempt_id
            LEFT JOIN import_decisions d ON d.job_id=j.id ORDER BY j.rowid''').fetchall()
    by_album = {}
    for job in jobs:
        by_album.setdefault((job['run_id'],job['album_id']),[]).append(job)
    result = []
    for album in albums:
        summary=json.loads(album['candidate_json'])
        base=dict(run_id=album['run_id'],album_id=album['album_id'],artist=summary.get('artist','Unknown artist'),title=summary.get('title','Unknown album'))
        entries=by_album.get((album['run_id'],album['album_id']),[])
        terminal=[]
        unresolved=False
        idle_no_action = not entries
        for job in entries:
            state=job['import_state']
            if (job['state']=='queued' and (job['attempt_id'] or job['worker_job_id'])) or state in ('pending','importing','unknown') or job['state'] in ('submitting','downloading','verifying','needs_reconciliation'):
                unresolved=True
                continue
            outcome = 'Imported' if state=='imported' else 'Rejected' if state=='rejected' else 'Failed' if state=='failed' or (job['state']=='held' and job['attempt_id'] is not None) else None
            if outcome is None:
                idle_no_action=True
                continue
            # Abandoning unfinished work hides failed attempts too; completed decisions remain.
            if album['lifecycle']=='abandoned' and outcome not in ('Imported','Rejected'):
                continue
            report=json.loads(job['evidence_json'] or '{}')
            terminal.append(dict(base,history_id='job:'+job['id'],outcome=outcome,occurred_at=job['decided_at'] or job['attempted_at'] or album['created_at'],verification=report.get('outcome') or job['attempt_state'] or '',reason=job['decision_reason'] or job['reason'] or ''))
        if terminal:
            result.extend(terminal)
        if album['lifecycle']=='archived' and idle_no_action and not unresolved and not album['excluded']:
            result.append(dict(base,history_id=f"album:{album['run_id']}:{album['album_id']}",outcome='Archived with no action',occurred_at=archive_dates.get(album['run_id']),verification='',reason=''))
    return sorted((row for row in result if row['history_id'] not in hidden),key=lambda row:(row['occurred_at'] is not None,row['occurred_at'] or 0,row['history_id']),reverse=True)
