"""Read-only operator metrics from album evidence and measured history."""
import json
from datetime import datetime, timezone
from .workflow import now
from .progress import progress_counts
from .display_time import local_label

_HOUR = 3600000
_GRACE = 120000
_SNAPSHOT_GAP = 600000


def _distinct(events):
    latest = {}
    for event in sorted(events, key=lambda e: (e['checked_at'], e['id'])):
        if event.get('source') != 'lidarr':
            latest[event['album_id']] = event
    values = list(latest.values())
    return {'actual': sum(e['provenance'] == 'actual' for e in values),
            'estimated': sum(e['provenance'] == 'estimated' for e in values),
            'successful': sum(e['outcome'] == 'success' for e in values),
            'failed': sum(e['outcome'] == 'failed' for e in values)}


class StatusMetrics:
    def __init__(self, automation):
        self.auto = automation
        self.service = automation.service

    def snapshot(self, window='24h'):
        if window not in ('24h', '7d'):
            raise ValueError('Choose a 24h or 7d Status range')
        instant = now()
        hours = 24 if window == '24h' else 168
        start = instant - hours * _HOUR
        with self.service.connect() as db:
            db.execute('BEGIN')
            scan = db.execute("SELECT * FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1").fetchone()
            sid = scan['id'] if scan else None
            rows = db.execute('SELECT * FROM discovery_items WHERE scan_id=?', (sid,)).fetchall()
            counts = progress_counts(db, sid, rows, instant) if scan else dict(total=0, unchecked=0, stale=0, eligible=0, failed=0, queued=0)
            evidence = [dict(r) for r in db.execute('SELECT * FROM check_events WHERE scan_id=? AND checked_at<=? ORDER BY checked_at,id', (sid, instant))]
            snapshots = [dict(r) for r in db.execute('SELECT * FROM progress_snapshots WHERE scan_id=? AND observed_at>=? AND observed_at<=? ORDER BY observed_at,id', (sid, start - _SNAPSHOT_GAP, instant))]
            tracking = db.execute('SELECT started_at FROM progress_tracking WHERE scan_id=?', (sid,)).fetchone()
            batches = [dict(r) for r in db.execute('SELECT * FROM discovery_batches ORDER BY created_at,id')]
            rate_limits = [r[0] for r in db.execute("SELECT started_at FROM catalog_requests WHERE outcome='request' AND status=429 AND started_at>=? AND started_at<=?", (start, instant))]
            schedule = db.execute('SELECT next_check_at FROM discovery_schedule WHERE id=1').fetchone()
            control = db.execute('SELECT blocked_until FROM catalog_control WHERE id=1').fetchone()
            transition = dict(db.execute('SELECT * FROM progress_metric_transitions WHERE id=1').fetchone())
        # GET can show saved evidence before worker seeding; it never writes.
        represented = {(e['album_id'], e['checked_at']) for e in evidence}
        for row in rows:
            value = json.loads(row['result_json'])
            stamp = value.get('last_checked_at')
            if type(stamp) is not int or stamp > instant or (row['album_id'], stamp) in represented:
                continue
            failed = value.get('check_status') == 'failed' or str(value.get('reason', '')).startswith('Metadata unavailable')
            successful = value.get('check_status') == 'checked' or value.get('state') == 'matched' or value.get('reason') == 'Artist, album, version and complete track listing match.'
            if failed or successful:
                evidence.append(dict(id=-1, album_id=row['album_id'], checked_at=stamp,
                                     outcome='failed' if failed else 'success', provenance='estimated' if value.get('last_checked_at_estimated') else 'actual', origin='seed'))
        day = _distinct([e for e in evidence if instant - 24 * _HOUR <= e['checked_at'] <= instant])
        current_dates = []
        for row in rows:
            value = json.loads(row['result_json'])
            stamp = value.get('last_checked_at')
            if row['state'] != 'unavailable' and type(stamp) is int and stamp <= instant:
                current_dates.append({'checked_at': stamp, 'provenance': 'estimated' if value.get('last_checked_at_estimated') else 'actual'})
        current_dates.sort(key=lambda value: value['checked_at'])
        oldest, newest = (current_dates[0], current_dates[-1]) if current_dates else (None, None)
        last_actual = max((e['checked_at'] for e in evidence if e['provenance'] == 'actual' and e.get('source') != 'lidarr'), default=None)
        albums = {'last_day_total': day['actual'] + day['estimated'], 'last_day_actual': day['actual'],
                  'last_day_estimated': day['estimated'], 'successful': day['successful'], 'failed': day['failed'],
                  'oldest_at': oldest['checked_at'] if oldest else None, 'oldest_estimated': oldest['provenance'] == 'estimated' if oldest else False,
                  'newest_at': newest['checked_at'] if newest else None, 'newest_estimated': newest['provenance'] == 'estimated' if newest else False,
                  'unchecked': counts['unchecked'], 'stale': counts['stale'], 'eligible': counts['eligible']}
        tracked_at = tracking[0] if tracking else None
        history = self._history(start, hours, instant, evidence, snapshots, batches, rate_limits, tracked_at, transition['source_started_at'])
        transition['fraction'] = ((transition['changed_at']-start)/(instant-start)) if transition['changed_at'] is not None and start <= transition['changed_at'] <= instant else None
        backlog_transition = dict(fraction=transition['fraction'], label=('Definition changed approximately ' + local_label(transition['changed_at'])) if transition['changed_at'] else 'Backlog definition changed; original transition time is unknown', approximate=transition['precision'] != 'exact')
        return {'backlog_transition': backlog_transition, 'transition': transition, 'window': window, 'observed_at': instant, 'tracking_started_at': tracked_at, 'source_started_at': transition['source_started_at'], 'albums': albums,
                'health': self._health(instant, counts, batches, schedule[0] if schedule else None, control[0] if control else 0, last_actual),
                'history': history, 'chart_history': self._chart_history(history, window)}

    @staticmethod
    def _health(instant, counts, batches, deadline, blocked_until, last_actual):
        current = next((b for b in reversed(batches) if b['state'] == 'running'), None)
        finished = [b for b in batches if b['finished_at'] is not None]
        last = max(finished, key=lambda b: b['finished_at']) if finished else None
        effective = max(deadline or 0, blocked_until)
        result = {'state': 'on_schedule', 'reason': 'Waiting for the next saved schedule deadline.',
                  'overdue_seconds': 0, 'next_wake_at': effective or None,
                  'last_batch_at': last['finished_at'] if last else None,
                  'last_batch_duration_seconds': max(0, (last['finished_at'] - last['created_at']) // 1000) if last else None,
                  'last_progress_at': last_actual,
                  'last_progress_age_seconds': max(0, (instant - last_actual) // 1000) if last_actual else None}
        if blocked_until > instant:
            result.update(state='cooling_down', reason='The saved upstream cooldown is still active; this is an expected delay, not a missed window.')
        elif current:
            progress = max(current['created_at'], last_actual or 0)
            if instant - progress > 15 * 60000:
                result.update(state='overdue', reason='A batch is active but no actual check has finished for over 15 minutes. Check worker activity and interactive requests.', overdue_seconds=(instant - progress) // 1000)
            else:
                result.update(state='working', reason='The scheduled batch is active. Its next window is chosen after completion.')
        elif counts['eligible'] == 0:
            result.update(state='no_eligible_work', reason='No eligible unchecked, explicitly queued, or stale albums are currently recorded.')
        elif deadline is None:
            result.update(state='overdue', reason='Eligible work exists but no saved wake time is recorded. The worker may not have initialized scheduling.')
        elif instant > effective + _GRACE:
            result.update(state='overdue', reason='Eligible work remains and the saved deadline has passed by more than the two-minute scheduling tolerance.', overdue_seconds=(instant - effective) // 1000)
        return result

    @staticmethod
    def _history(start, hours, instant, events, snapshots, batches, rate_limits, tracked_at, source_started_at=None):
        history = []
        previous = None
        previous_version = None
        for index in range(hours):
            left = start + index * _HOUR
            right = instant + 1 if index == hours - 1 else start + (index + 1) * _HOUR
            bucket = [e for e in events if left <= e['checked_at'] < right and e.get('source') != 'lidarr']
            counts = _distinct(bucket)
            counts.update(verified=sum(e.get('source') == 'verified_tidal' and e.get('origin') != 'manual_plan' and e['provenance'] == 'actual' for e in bucket), manual=sum(e.get('origin') == 'manual_plan' and e['provenance'] == 'actual' for e in bucket), legacy=sum(e.get('source') != 'verified_tidal' and e['provenance'] == 'actual' for e in bucket), estimated=sum(e['provenance'] == 'estimated' for e in bucket))
            samples = [s for s in snapshots if left <= s['observed_at'] < right]
            last = samples[-1] if samples else None
            backlog = last['unchecked'] if last and right - last['observed_at'] <= _SNAPSHOT_GAP else None
            versions = {s.get('definition_version', 0) for s in samples}
            version = last.get('definition_version', 0) if last else 0
            if len(versions) > 1:
                backlog = None
            # A full bucket requires tracking plus frequent snapshots throughout.
            before = [s for s in snapshots if s['observed_at'] <= left]
            coverage = ([before[-1]] if before else []) + samples
            observed = bool(tracked_at is not None and left >= tracked_at and coverage
                            and coverage[0]['observed_at'] <= left + _SNAPSHOT_GAP
                            and right - coverage[-1]['observed_at'] <= _SNAPSHOT_GAP
                            and all(b['observed_at'] - a['observed_at'] <= _SNAPSHOT_GAP for a, b in zip(coverage, coverage[1:])))
            complete = [b for b in batches if b['finished_at'] is not None and left <= b['finished_at'] < right]
            started = [b for b in batches if left <= b['created_at'] < right]
            change = backlog - previous if backlog is not None and previous is not None and version == previous_version and version != 0 else None
            history.append({'start': left, 'end': right,
                            'label': local_label(left),
                            **counts, 'backlog_version':version, 'backlog': backlog, 'backlog_change': change,
                            'batches': sum(b['state'] == 'complete' for b in complete),
                            'exhausted_batches': sum(b['state'] == 'budget_exhausted' for b in complete),
                            'late_batches': sum(b['scheduled_for'] is not None and b['created_at'] > b['scheduled_for'] + _GRACE for b in started),
                            'rate_limits': sum(left <= t < right for t in rate_limits), 'observed': observed, 'source_observed':bool(observed and source_started_at is not None and left >= source_started_at)})
            previous = backlog
            previous_version = version
        return history

    @staticmethod
    def _chart_history(history, window):
        if window == '24h':
            return history
        result = []
        for index in range(0, len(history), 6):
            group = history[index:index + 6]
            row = dict(group[-1])
            row['label'] = group[0]['label']
            row['start'] = group[0]['start']
            if len({item.get('backlog_version',0) for item in group if item['backlog'] is not None}) > 1:
                row['backlog'] = None
                row['backlog_change'] = None
            for key in ('verified', 'legacy', 'actual', 'estimated', 'successful', 'failed', 'batches', 'exhausted_batches', 'late_batches', 'rate_limits'):
                row[key] = sum(item[key] for item in group)
            row['manual'] = sum(item.get('manual',0) for item in group)
            row['observed'] = all(item['observed'] for item in group)
            row['source_observed'] = all(item.get('source_observed',False) for item in group)
            result.append(row)
        return result
