"""Persisted, bounded discovery batches shared by backlog and stale results."""
import json
import random
import uuid
from .workflow import now
from .settings import discovery_settings
from .discovery_rules import queue_key


class DiscoveryScheduler:
    def __init__(self, service):
        self.service = service

    def select_item(self, automation):
        instant = now()
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            batch = db.execute("SELECT * FROM discovery_batches WHERE state='running' ORDER BY created_at LIMIT 1").fetchone()
            settings = discovery_settings(db, batch)
            if batch:
                item = db.execute("SELECT i.* FROM discovery_batch_items b JOIN discovery_items i ON i.scan_id=b.scan_id AND i.album_id=b.album_id WHERE b.batch_id=? AND b.state='pending' ORDER BY b.position LIMIT 1", (batch['id'],)).fetchone()
                if item:
                    if batch['requests'] >= settings['requests_per_batch']:
                        db.execute("UPDATE discovery_batches SET state='budget_exhausted',finished_at=? WHERE id=?",(instant,batch['id']))
                        db.execute('UPDATE discovery_schedule SET next_check_at=? WHERE id=1',(instant+random.randint(settings['wait_min_minutes']*60000,settings['wait_max_minutes']*60000),))
                        return None
                    return {**dict(item), 'batch_id':batch['id']}
                db.execute("UPDATE discovery_batches SET state='complete',finished_at=? WHERE id=?", (instant,batch['id']))
                db.execute('UPDATE discovery_schedule SET next_check_at=? WHERE id=1',(instant+random.randint(settings['wait_min_minutes']*60000,settings['wait_max_minutes']*60000),))
                db.commit()
                automation.policy.finish_batch(batch['id'], 'complete')
                return None
            schedule = db.execute('SELECT next_check_at FROM discovery_schedule WHERE id=1').fetchone()
            control = db.execute('SELECT blocked_until FROM catalog_control WHERE id=1').fetchone()
            if not schedule:
                db.execute('INSERT INTO discovery_schedule VALUES(1,?)',(instant + random.randint(settings['wait_min_minutes']*60000,settings['wait_max_minutes']*60000),))
                return None
            if instant < schedule[0]:
                return None
            scan = db.execute("SELECT * FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1").fetchone()
            if not scan:
                return None
            rows = db.execute("SELECT rowid,* FROM discovery_items WHERE scan_id=? AND state NOT IN ('planned','unavailable') ORDER BY rowid",(scan['id'],)).fetchall()
            failures = {r['album_id']: dict(r) for r in db.execute('SELECT * FROM discovery_failures WHERE scan_id=?', (scan['id'],))}
        ranked = []
        for row in rows:
            if hasattr(automation, 'library_ready') and not automation.library_ready(row['album_id']):
                continue
            skip=automation._skip_reason(row['album_id'],scan['id'])
            if skip:
                if row['state']=='pending':
                    details=json.loads(row['result_json'])
                    details.update(reason=skip,check_status='not_required')
                    with self.service.connect() as db:
                        db.execute("UPDATE discovery_items SET state='skipped',result_json=? WHERE scan_id=? AND album_id=?",(json.dumps(details),scan['id'],row['album_id']))
                continue
            details = json.loads(row['result_json'])
            key = queue_key(details, row['album_id'], instant, settings['recheck_days'], attempt=failures.get(row['album_id']), created_at=scan['created_at'])
            if key is not None:
                ranked.append((key, dict(row)))
        selected = [row for _, row in sorted(ranked, key=lambda pair: pair[0])[:settings['albums_per_batch']]]
        if not selected:
            with self.service.connect() as db:
                expanding = not scan['expanded'] or db.execute("SELECT 1 FROM discovery_artists WHERE scan_id=? AND state='pending' LIMIT 1",(scan['id'],)).fetchone()
                if not expanding:
                    db.execute('UPDATE discovery_schedule SET next_check_at=? WHERE id=1',(instant+random.randint(settings['wait_min_minutes']*60000,settings['wait_max_minutes']*60000),))
            return None
        identifier = str(uuid.uuid4())
        with self.service.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE discovery_schedule SET next_check_at=? WHERE id=1',(instant + random.randint(settings['wait_min_minutes']*60000,settings['wait_max_minutes']*60000),))
            db.execute("INSERT INTO discovery_batches(id,state,created_at,scheduled_for) VALUES(?,'running',?,?)",(identifier,instant,max(schedule[0],control[0] if control else 0)))
            db.execute('UPDATE discovery_batches SET settings_json=? WHERE id=?',(json.dumps(settings),identifier))
            for position,row in enumerate(selected):
                details=json.loads(row['result_json'])
                details['previous_catalog_quality']=(details.get('tidal') or {}).get('catalog_quality')
                if details.get('last_checked_at') is not None:
                    details['refresh_requested']=True
                details['check_status']='queued'
                db.execute("UPDATE discovery_items SET state='pending',result_json=? WHERE scan_id=? AND album_id=?",(json.dumps(details),row['scan_id'],row['album_id']))
                db.execute("INSERT INTO discovery_batch_items(batch_id,scan_id,album_id,position,state) VALUES(?,?,?,?,'pending')",(identifier,row['scan_id'],row['album_id'],position))
            db.execute("UPDATE discovery_scans SET state='running' WHERE id=?",(scan['id'],))
        row=selected[0]
        with self.service.connect() as db:
            return {**dict(db.execute('SELECT * FROM discovery_items WHERE scan_id=? AND album_id=?',(row['scan_id'],row['album_id'])).fetchone()), 'batch_id':identifier}

    def complete_item(self, scan_id, album_id):
        with self.service.connect() as db:
            db.execute("UPDATE discovery_batch_items SET state='complete',completed_at=?,outcome=(SELECT CASE WHEN json_extract(result_json,'$.check_status')='failed' THEN 'failed' WHEN json_extract(result_json,'$.check_status')='checked' THEN 'success' ELSE 'skipped' END FROM discovery_items WHERE scan_id=? AND album_id=?) WHERE scan_id=? AND album_id=? AND batch_id IN (SELECT id FROM discovery_batches WHERE state='running')",(now(),scan_id,album_id,scan_id,album_id))

    def status_snapshot(self):
        with self.service.connect() as db:
            schedule=db.execute('SELECT next_check_at FROM discovery_schedule WHERE id=1').fetchone()
            batches=[dict(row) for row in db.execute('SELECT * FROM discovery_batches ORDER BY created_at DESC LIMIT 10')]
        return {'next_check_at':schedule[0] if schedule else None,'batches':batches}
