"""Shared discovery eligibility and deterministic quality-first queue ordering."""
from .policy import LOSSY, LOSSLESS


def active_album_ids(db):
    return {row[0] for row in db.execute("SELECT DISTINCT a.album_id FROM run_albums a JOIN runs r ON r.id=a.run_id WHERE a.excluded=0 AND r.lifecycle='active' AND NOT EXISTS(SELECT 1 FROM download_jobs j JOIN import_decisions d ON d.job_id=j.id WHERE j.run_id=a.run_id AND j.album_id=a.album_id AND d.state IN ('imported','rejected'))")}


def quality_rank(files):
    if any(str(f.get('codec') or '').lower() in LOSSY for f in files):
        return 0
    if not files or any(str(f.get('codec') or '').lower() not in LOSSLESS or not f.get('bits') for f in files):
        return 1
    return 2 if min(f['bits'] for f in files) <= 16 else 3


def queue_key(details, album_id, instant, recheck_days, attempt=None, created_at=0):
    """None means fresh or held; lower tuple values are processed first."""
    explicit = bool(details.get('refresh_requested'))
    record = attempt or details
    if (record.get('held') or record.get('consecutive_failures', 0) >= 3 or (record.get('next_retry_at') or 0) > instant):
        return None
    stamp = record.get('last_success_at')
    if stamp is None and not record.get('error_category') and not record.get('current_error') and details.get('check_status') != 'failed':
        stamp = details.get('last_checked_at')
    quality = quality_rank((details.get('library') or {}).get('files', []))
    waiting = record.get('last_attempt_at') or created_at or 0
    if stamp is None:
        return (0, quality, waiting, album_id)
    if explicit:
        return (1, quality, waiting, album_id)
    if record.get('error_category') or record.get('current_error'):
        return (2, record.get('next_retry_at') or waiting, quality, album_id)
    if stamp < instant - recheck_days * 86400000:
        return (3, stamp, quality, album_id)
    return None
