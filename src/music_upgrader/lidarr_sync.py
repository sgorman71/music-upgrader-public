"""Independent, restart-safe Lidarr inventory and bulk file metadata refresh."""
import hashlib
import json
from .workflow import now
from .adapters import MetadataBackgroundYield

INTERVAL = 300000


class LidarrSync:
    def __init__(self, service, source):
        self.service, self.source = service, source

    def inventory(self):
        with self.service.connect() as db:
            return {'albums': [json.loads(r['summary_json']) for r in db.execute('SELECT summary_json FROM lidarr_albums WHERE available=1')],
                    'observed_at': db.execute('SELECT inventory_at FROM lidarr_sync_state WHERE id=1').fetchone()[0]}

    def album(self, album_id):
        with self.service.connect() as db:
            row = db.execute('SELECT * FROM lidarr_albums WHERE album_id=? AND available=1', (album_id,)).fetchone()
        if row is None or row['succeeded_at'] is None:
            return None
        return dict(json.loads(row['summary_json']), files=json.loads(row['files_json']), observed_at=row['succeeded_at'], content_hash=row['content_hash'], stale=bool(row['error']) or now()-row['succeeded_at']>=INTERVAL)

    def current(self, album_id, require_fresh=True):
        value = self.album(album_id)
        return None if value and require_fresh and value['stale'] else value

    def tick(self):
        if self.source is None:
            return
        instant = now()
        with self.service.connect() as db:
            state = db.execute('SELECT * FROM lidarr_sync_state WHERE id=1').fetchone()
        if state['inventory_attempt_at'] is None or instant-state['inventory_attempt_at'] >= INTERVAL:
            with self.service.connect() as db:
                db.execute('UPDATE lidarr_sync_state SET inventory_attempt_at=? WHERE id=1', (instant,))
            try:
                inventory = self.source.library_inventory()
                with self.service.connect() as db:
                    db.execute('UPDATE lidarr_albums SET available=0')
                    for album in inventory['albums']:
                        prior = db.execute('SELECT summary_json FROM lidarr_albums WHERE album_id=?', (album['id'],)).fetchone()
                        if prior and json.loads(prior['summary_json']) != album:
                            db.execute("UPDATE lidarr_albums SET attempted_at=NULL,error='Library inventory changed; awaiting file refresh' WHERE album_id=?", (album['id'],))
                        db.execute('INSERT INTO lidarr_albums(album_id,artist_id,summary_json) VALUES(?,?,?) ON CONFLICT(album_id) DO UPDATE SET artist_id=excluded.artist_id,summary_json=excluded.summary_json,available=1', (album['id'],album['artist_id'],json.dumps(album,sort_keys=True)))
                    db.execute('UPDATE lidarr_sync_state SET inventory_at=?,error=NULL WHERE id=1',(instant,))
            except MetadataBackgroundYield:
                with self.service.connect() as db:
                    db.execute('UPDATE lidarr_sync_state SET inventory_attempt_at=? WHERE id=1 AND inventory_attempt_at=?',
                               (state['inventory_attempt_at'], instant))
                return
            except Exception:
                with self.service.connect() as db:
                    db.execute("UPDATE lidarr_sync_state SET error='Lidarr inventory unavailable' WHERE id=1")
        # Drain a bounded ten artists per tick.
        for _ in range(10):
            with self.service.connect() as db:
                row = db.execute('SELECT artist_id FROM lidarr_albums WHERE available=1 GROUP BY artist_id HAVING MIN(COALESCE(attempted_at,0))<=? ORDER BY MIN(COALESCE(attempted_at,0)),artist_id LIMIT 1',(instant-INTERVAL,)).fetchone()
            if row is None:
                return
            artist_id = row['artist_id']
            with self.service.connect() as db:
                previous = db.execute('SELECT album_id,attempted_at FROM lidarr_albums WHERE artist_id=? AND available=1', (artist_id,)).fetchall()
                db.execute('UPDATE lidarr_albums SET attempted_at=? WHERE artist_id=? AND available=1',(instant,artist_id))
            try:
                qualities = self.source.library_qualities(artist_id, refresh=True)
                with self.service.connect() as db:
                    for album in db.execute('SELECT album_id FROM lidarr_albums WHERE artist_id=? AND available=1',(artist_id,)).fetchall():
                        ordered = sorted(qualities.get(album['album_id'], []), key=lambda value: json.dumps(value, sort_keys=True))
                        files = json.dumps(ordered, sort_keys=True)
                        summary = db.execute('SELECT summary_json FROM lidarr_albums WHERE album_id=?', (album['album_id'],)).fetchone()[0]
                        digest = hashlib.sha256((summary + files).encode()).hexdigest()
                        db.execute('UPDATE lidarr_albums SET files_json=?,content_hash=?,succeeded_at=?,error=NULL WHERE album_id=?',(files,digest,instant,album['album_id']))
            except MetadataBackgroundYield:
                with self.service.connect() as db:
                    for saved in previous:
                        db.execute('UPDATE lidarr_albums SET attempted_at=? WHERE album_id=? AND attempted_at=?',
                                   (saved['attempted_at'], saved['album_id'], instant))
                return
            except Exception:
                with self.service.connect() as db:
                    db.execute("UPDATE lidarr_albums SET error='Lidarr file metadata unavailable' WHERE artist_id=? AND available=1",(artist_id,))

    def status_snapshot(self):
        instant = now()
        with self.service.connect() as db:
            rows = db.execute('SELECT * FROM lidarr_albums WHERE available=1').fetchall()
            state = db.execute('SELECT * FROM lidarr_sync_state WHERE id=1').fetchone()
        dates = [r['succeeded_at'] for r in rows if r['succeeded_at'] is not None]
        fresh = sum(r['succeeded_at'] is not None and instant-r['succeeded_at']<INTERVAL and not r['error'] for r in rows)
        incomplete = sum(not json.loads(r['files_json'] or '[]') or any(not f.get('codec') or not f.get('sample_rate_hz') or not f.get('channels') or (f.get('codec','').lower() not in ('mp3','aac','opus','vorbis','ogg') and not f.get('bits')) for f in json.loads(r['files_json'] or '[]')) for r in rows if r['succeeded_at'] is not None)
        never = sum(r['succeeded_at'] is None for r in rows)
        return dict(state='error' if state['error'] else ('refreshing' if fresh<len(rows) else 'current'), next_refresh_at=(state['inventory_attempt_at']+INTERVAL if state['inventory_attempt_at'] else None), last_inventory_at=state['inventory_at'],last_success_at=max(dates,default=None),oldest_success_at=min(dates,default=None), fresh=fresh,stale=len(rows)-fresh-never,never_refreshed=never,incomplete=incomplete,failed=sum(bool(r['error']) for r in rows),completed=fresh,total=len(rows))
