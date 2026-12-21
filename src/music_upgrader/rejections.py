"""Edition-specific rejection evidence, independent of observation timestamps."""
import json
from hashlib import sha256


def fingerprint(tidal):
    if not tidal or not tidal.get('id') or not tidal.get('tracks') or not tidal.get('catalog_quality'):
        return None
    evidence = {k: tidal.get(k) for k in ('id','country','catalog_quality','audio_modes','title','version','explicit')}
    evidence['audio_modes'] = sorted(tidal.get('audio_modes') or [])
    evidence['tracks'] = [{k: track.get(k) for k in ('id','disc','number','title','version','duration_ms','explicit','bits','sample_rate_hz')} for track in tidal['tracks']]
    evidence['tracks'].sort(key=lambda track: (track.get('disc') or 0,track.get('number') or 0,str(track.get('id') or '')))
    return sha256(json.dumps(evidence,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def suppression(db, album_id, tidal):
    current = fingerprint(tidal)
    incomplete = False
    rows = db.execute("SELECT d.details_json,s.canonical_json FROM import_decisions d JOIN download_jobs j ON j.id=d.job_id LEFT JOIN edition_confirmations c ON c.id=j.confirmation_id LEFT JOIN review_snapshots s ON s.id=c.tidal_snapshot_id WHERE j.album_id=? AND d.state='rejected'", (album_id,)).fetchall()
    for row in rows:
        details = json.loads(row['details_json'])
        previous = details.get('rejection_fingerprint')
        if not previous and row['canonical_json']:
            previous = fingerprint(json.loads(row['canonical_json']))
        if current and previous == current:
            return 'suppressed'
        if not previous or not current:
            incomplete = True
    return 'review' if incomplete else None
