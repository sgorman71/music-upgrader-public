"""Saved, sequential metadata discovery. Never submits downloads or imports."""
import json
import uuid
import re
import random
from datetime import date, datetime, timezone, timedelta
from .display_time import EASTERN
from .workflow import now
from .adapters import AdapterError, MetadataRateLimited, MetadataBackgroundYield
from .planning import encode, PlanningError, content_hash

def label(value):
    return ' '.join(re.findall(r'\w+', (value or '').casefold()))

class AutomationService:
    def __init__(self, planning):
        self.planning = planning
        self.service = planning.service
        from .discovery_scheduler import DiscoveryScheduler
        from .scheduling import CatalogPolicy
        self.scheduler = DiscoveryScheduler(self.service)
        self.policy = CatalogPolicy(self.service)
        from .progress import ProgressHistory
        self.progress = ProgressHistory(self.service)
        metadata = getattr(planning, 'metadata', None)
        if hasattr(metadata, 'set_catalog_policy'):
            metadata.set_catalog_policy(self.policy)
        from .lidarr_sync import LidarrSync
        self.lidarr_sync = LidarrSync(self.service, metadata) if hasattr(metadata, 'library_inventory') and hasattr(metadata, 'library_qualities') else None
        self._inventory = None
        self._inventory_refresh_at = 0
        self._inventory_synced = None
        self._inventory_stale = False
        self._projected_baselines = {}

    def inventory_status(self):
        snapshot = self._inventory
        return {'total': len(snapshot['albums']) if snapshot else None,
                'observed_at': snapshot['observed_at'] if snapshot else None,
                'stale': self._inventory_stale}

    def refresh_inventory(self):
        source = getattr(self.planning, 'metadata', None)
        if not hasattr(source, 'library_inventory'):
            return
        if self.lidarr_sync:
            with self.service.connect() as db:
                state = db.execute('SELECT inventory_at,error FROM lidarr_sync_state WHERE id=1').fetchone()
            self._inventory_stale = bool(state['error'])
            if state['inventory_at'] != (self._inventory or {}).get('observed_at'):
                self._inventory_refresh_at = 0
        if now() >= self._inventory_refresh_at:
            try:
                snapshot = self.lidarr_sync.inventory() if self.lidarr_sync else source.library_inventory()
                if snapshot is None or snapshot.get('observed_at') is None:
                    return
            except MetadataBackgroundYield:
                return
            except Exception:
                self._inventory_stale = True
                self._inventory_refresh_at = now() + 30000
                return
            self._inventory = snapshot
            self._inventory_stale = bool(state['error']) if self.lidarr_sync else False
            self._inventory_refresh_at = now() + 300000
        if self._inventory is None:
            return
        with self.service.connect() as db:
            scan = db.execute("SELECT * FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1").fetchone()
            if not scan or self._inventory_synced == (scan['id'], self._inventory['observed_at']):
                return
            available = {album['id']: album for album in self._inventory['albums']}
            existing = {row['album_id']: dict(row) for row in db.execute('SELECT * FROM discovery_items WHERE scan_id=?', (scan['id'],))}
            for aid, album in available.items():
                if aid not in existing:
                    details = {key: album.get(key) for key in ('artist','title','artist_id')}
                    details.update(check_status='queued', inventory_available=True)
                    db.execute('INSERT INTO discovery_items(scan_id,album_id,result_json) VALUES(?,?,?)', (scan['id'],aid,encode(details)))
                elif existing[aid]['state'] == 'unavailable':
                    details = json.loads(existing[aid]['result_json'])
                    previous = details.pop('state_before_unavailable', 'pending')
                    details.pop('unavailable_reason', None)
                    details['inventory_available'] = True
                    state = 'planned' if previous == 'planned' else 'pending'
                    if state == 'pending':
                        details['check_status'] = 'queued'
                    db.execute('UPDATE discovery_items SET state=?,result_json=? WHERE scan_id=? AND album_id=?', (state,encode(details),scan['id'],aid))
            for aid, row in existing.items():
                if aid not in available and row['state'] != 'unavailable':
                    details = json.loads(row['result_json'])
                    details.update(inventory_available=False, state_before_unavailable=row['state'],
                                   unavailable_reason='Removed from Lidarr or no library files reported. History is retained.')
                    db.execute("UPDATE discovery_items SET state='unavailable',result_json=? WHERE scan_id=? AND album_id=?", (encode(details),scan['id'],aid))
            # Bulk enumeration replaces the old artist-by-artist expansion, including
            # for scans that were already partway through it before this release.
            db.execute("UPDATE discovery_artists SET state='complete' WHERE scan_id=?", (scan['id'],))
            db.execute('UPDATE discovery_scans SET expanded=1 WHERE id=?', (scan['id'],))
            pending = db.execute("SELECT 1 FROM discovery_items WHERE scan_id=? AND state='pending' LIMIT 1", (scan['id'],)).fetchone()
            if pending:
                db.execute("UPDATE discovery_scans SET state='running' WHERE id=?", (scan['id'],))
        self._inventory_synced = (scan['id'], self._inventory['observed_at'])
        self._finish()

    def library_ready(self, album_id):
        return not self.lidarr_sync or self.lidarr_sync.current(album_id) is not None

    def _recheck_days(self):
        from .settings import SettingsStore
        return SettingsStore(self.service).discovery()['recheck_days']

    def reevaluate_library(self):
        """Refresh quality projections without changing catalog timestamps or events."""
        if not self.lidarr_sync:
            return
        with self.service.connect() as db:
            rows = db.execute("SELECT * FROM discovery_items WHERE scan_id=(SELECT id FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1) AND state NOT IN ('planned','unavailable')").fetchall()
            saved = {r['album_id']: r for r in db.execute('SELECT * FROM lidarr_albums WHERE available=1')}
        for row in rows:
            baseline = saved.get(row['album_id'])
            if baseline is not None:
                if baseline['succeeded_at'] is None or baseline['error'] or now()-baseline['succeeded_at'] >= 300000:
                    continue
                token = (baseline['succeeded_at'], baseline['content_hash'], row['result_json'])
                key = (row['scan_id'], row['album_id'])
                if self._projected_baselines.get(key) == token:
                    continue
                library = dict(json.loads(baseline['summary_json']), files=json.loads(baseline['files_json']), observed_at=baseline['succeeded_at'])
            else:
                # Compatibility for adapters without a persisted synchronization source.
                library = self.lidarr_sync.current(row['album_id'])
                token, key = None, None
            if not library:
                continue
            details = json.loads(row['result_json'])
            previous = details.get('library') or {}
            files = library.get('files', [])
            current = {k: library.get(k) for k in ('id','artist','title')}
            current['files'] = files
            if previous == current:
                if key:
                    self._projected_baselines[key] = token
                continue
            identity_changed = any(previous.get(k) != current.get(k) for k in ('artist','title'))
            old_ids = {f.get('id') for f in (details.get('library_evidence') or previous).get('files', []) if f.get('id')}
            new_ids = {f.get('id') for f in files if f.get('id')}
            identity_changed = identity_changed or bool(old_ids and new_ids and old_ids != new_ids)
            details['library'] = current
            if details.get('library_evidence'):
                details['library_evidence']['files'] = files
            details['quality_checked_at'] = library.get('observed_at')
            state = row['state']
            if identity_changed and details.get('last_checked_at'):
                state = 'pending'
                details.update(refresh_requested=True, check_status='queued')
            elif details.get('matching_state', details.get('state')) == 'matched' and type(details.get('last_checked_at')) is int and now()-details['last_checked_at'] < self._recheck_days() * 86400000:
                quality = (details.get('tidal') or {}).get('catalog_quality', '')
                lossy = any(f.get('codec','').casefold() in ('mp3','aac','opus','vorbis','ogg') for f in files)
                standard = files and all(f.get('bits') and f['bits'] <= 16 and f.get('sample_rate_hz') and f['sample_rate_hz'] <= 48000 for f in files)
                unknown = not files or any(not f.get('codec') or not f.get('sample_rate_hz') or (f.get('codec','').casefold() not in ('mp3','aac','opus','vorbis','ogg') and not f.get('bits')) for f in files)
                skip = self._skip_reason(row['album_id'], row['scan_id'])
                state = 'skipped' if skip else 'needs_review' if unknown else 'candidate' if ((lossy and 'LOSSLESS' in quality) or (standard and quality == 'HI_RES_LOSSLESS')) else 'skipped'
                details['reason'] = skip or ('Library file quality is unknown; inspect file properties.' if unknown else 'Artist, album, version and complete track listing match.' if state == 'candidate' else 'No catalog evidence of a quality increase.')
            with self.service.connect() as db:
                from .rejections import suppression
                rejection = suppression(db,row['album_id'],details.get('catalog_evidence') or details.get('tidal'))
                if rejection and not self._skip_reason(row['album_id'],row['scan_id']):
                    state = 'skipped' if rejection == 'suppressed' else 'needs_review'
                    details['reason'] = 'Rejected edition suppressed; unchanged evidence.' if rejection == 'suppressed' else 'Previous rejection evidence is incomplete; review this edition.'
                db.execute('UPDATE discovery_items SET state=?,result_json=? WHERE scan_id=? AND album_id=?', (state,encode(details),row['scan_id'],row['album_id']))
            if key:
                self._projected_baselines[key] = (baseline['succeeded_at'], baseline['content_hash'], encode(details))

    def schedule_rechecks(self):
        return self.scheduler.select_item(self)

    def cooldown_seconds(self):
        metadata = getattr(self.planning, 'metadata', None)
        return metadata.cooldown_seconds() if hasattr(metadata, 'cooldown_seconds') else 0

    def enqueue_plan(self, plan_id):
        plan = self.planning.plan(plan_id)
        with self.service.connect() as db:
            for album in plan['albums']:
                if not album.get('confirmation'):
                    db.execute('INSERT OR IGNORE INTO edition_matches(run_id,album_id) VALUES(?,?)',(plan_id,album['album_id']))

    def match(self, album_id, suggested_tidal_id=None):
        source=self.planning._source()
        previous_id=getattr(self, '_previous_tidal_id', None)
        if previous_id and suggested_tidal_id is None:
            try:
                previous=self.match(album_id, previous_id)
                if previous['state']=='matched':
                    return previous
            except (MetadataRateLimited, MetadataBackgroundYield):
                raise
            except AdapterError:
                pass
        self._lookup_stage = 'library'
        library=source.library_snapshot(album_id)
        if self.lidarr_sync:
            baseline = self.lidarr_sync.current(album_id)
            if baseline is None:
                raise MetadataBackgroundYield('Waiting for fresh Lidarr metadata')
            library['files'] = baseline['files']
        if previous_id and suggested_tidal_id is None and getattr(self, '_refresh_match', False):
            source.search_editions(library['artist']+' '+library['title'], refresh=True)
        self._last_library = library
        self._lookup_stage = 'search'
        page = {'items': [source.tidal_snapshot(suggested_tidal_id)], 'total': 1} if suggested_tidal_id else source.search_editions(library['artist']+' '+library['title'])
        matches=[]
        for item in page['items']:
            if label(item['title']) != label(library['title']) or label(item['artist']) != label(library['artist']): continue
            self._lookup_stage = 'edition'
            tidal=source.tidal_snapshot(item['id'], refresh=True) if getattr(self, '_refresh_match', False) else source.tidal_snapshot(item['id'])
            self._lookup_stage = 'matching'
            comparison=self.planning.compare(library,tidal)
            if comparison['requires_review']: continue
            if any(label(row['library']['title']) != label(row['tidal']['title']) or label(row['library'].get('version')) != label(row['tidal'].get('version')) or row['delta_ms'] is None or abs(row['delta_ms'])>2000 for row in comparison['rows']): continue
            matches.append(tidal)
        if len(matches)!=1 or page['total']>len(page['items']):
            return {'state':'needs_review','reason':'No unique complete edition match; choose a Tidal edition.','library':library}
        return {'state':'matched','reason':'Artist, album, version and complete track listing match.','library':library,'tidal':matches[0]}

    def start_scan(self, include_previous=False):
        identifier=str(uuid.uuid4())
        with self.service.connect() as db:
            existing=db.execute("SELECT id FROM discovery_scans WHERE state='running' LIMIT 1").fetchone()
            if not existing:
                db.execute('INSERT INTO discovery_scans(id,state,created_at,include_previous) VALUES(?,?,?,?)',(identifier,'running',now(),int(include_previous)))
        return self.scan(existing[0] if existing else identifier)

    def latest_scan(self):
        with self.service.connect() as db:row=db.execute('SELECT id FROM discovery_scans ORDER BY rowid DESC LIMIT 1').fetchone()
        return self.scan(row[0]) if row else None

    def resume_scan(self, identifier):
        if not self.scan(identifier):raise PlanningError('Scan not found',404)
        with self.service.connect() as db:
            other=db.execute("SELECT 1 FROM discovery_scans WHERE state='running' AND id<>?",(identifier,)).fetchone()
            if other:raise PlanningError('Another discovery scan is running',409)
            db.execute("UPDATE discovery_scans SET state='running' WHERE id=?",(identifier,))
            for item in db.execute("SELECT album_id,result_json FROM discovery_items WHERE scan_id=? AND state='needs_review'", (identifier,)).fetchall():
                details = json.loads(item['result_json'])
                details.update(refresh_requested=True, check_status='queued')
                db.execute("UPDATE discovery_items SET state='pending',result_json=? WHERE scan_id=? AND album_id=?", (encode(details), identifier, item['album_id']))
            db.execute("UPDATE discovery_artists SET state='pending' WHERE scan_id=? AND state='failed'",(identifier,))
        return self.scan(identifier)

    def _expand(self):
        if hasattr(getattr(self.planning, 'metadata', None), 'library_inventory'):
            return False
        with self.service.connect() as db:scan=db.execute("SELECT * FROM discovery_scans WHERE state='running' ORDER BY rowid LIMIT 1").fetchone()
        if not scan:return False
        if not scan['expanded']:
            try:artists=self.planning._source().artists()
            except (MetadataRateLimited, MetadataBackgroundYield):
                return True
            except Exception:
                with self.service.connect() as db:db.execute("UPDATE discovery_scans SET state='failed' WHERE id=?",(scan['id'],))
                return True
            with self.service.connect() as db:
                for artist in artists:db.execute('INSERT OR IGNORE INTO discovery_artists(scan_id,artist_id) VALUES(?,?)',(scan['id'],artist['id']))
                db.execute('UPDATE discovery_scans SET expanded=1 WHERE id=?',(scan['id'],))
            return True
        with self.service.connect() as db:artist=db.execute("SELECT * FROM discovery_artists WHERE scan_id=? AND state='pending' LIMIT 1",(scan['id'],)).fetchone()
        if artist:
            try:
                albums=self.planning._source().albums(artist['artist_id'])
                with self.service.connect() as db:
                    for album in albums:
                        if album.get('has_files') or album.get('file_count'):
                            summary = {key: album.get(key) for key in ('artist', 'title', 'artist_id')}
                            db.execute('INSERT OR IGNORE INTO discovery_items(scan_id,album_id,result_json) VALUES(?,?,?)', (scan['id'],album['id'],encode(summary)))
                    db.execute("UPDATE discovery_artists SET state='complete' WHERE scan_id=? AND artist_id=?",(scan['id'],artist['artist_id']))
            except (MetadataRateLimited, MetadataBackgroundYield):
                return True
            except Exception:
                with self.service.connect() as db:db.execute("UPDATE discovery_artists SET state='failed' WHERE scan_id=? AND artist_id=?",(scan['id'],artist['artist_id']))
            return True
        return False

    def _finish(self):
        with self.service.connect() as db:
            db.execute("UPDATE discovery_scans SET state=CASE WHEN EXISTS(SELECT 1 FROM discovery_artists a WHERE a.scan_id=discovery_scans.id AND a.state='failed') THEN 'failed' ELSE 'complete' END WHERE state='running' AND expanded=1 AND NOT EXISTS(SELECT 1 FROM discovery_artists a WHERE a.scan_id=discovery_scans.id AND a.state='pending') AND NOT EXISTS(SELECT 1 FROM discovery_items i WHERE i.scan_id=discovery_scans.id AND i.state='pending')")

    def scan(self, identifier):
        with self.service.connect() as db:
            row=db.execute('SELECT * FROM discovery_scans WHERE id=?',(identifier,)).fetchone()
            if not row:return None
            result=dict(row)
            result['items']=[dict(x) for x in db.execute('SELECT * FROM discovery_items WHERE scan_id=?',(identifier,))]
            failures={r['album_id']:dict(r) for r in db.execute('SELECT * FROM discovery_failures WHERE scan_id=?',(identifier,))}
            requests = {r['album_id']: dict(r) for r in db.execute("SELECT t.album_id,t.run_id,t.requested_at FROM tidal_add_requests t JOIN runs r ON r.id=t.run_id JOIN run_albums a ON a.run_id=t.run_id AND a.album_id=t.album_id WHERE t.resolved_at IS NULL AND r.lifecycle='active' AND a.excluded=0 ORDER BY t.requested_at,t.id")}
        for item in result['items']:
            from .discovery_failures import DiscoveryFailures
            details=DiscoveryFailures.project(json.loads(item.pop('result_json')),failures.get(item['album_id']));details['matching_state']=details.pop('state',None);item.update(details)
            if item['state'] == 'pending':
                item['check_status'] = details.get('check_status') if details.get('check_status') in ('checking','rate_limited') else 'queued'
            else:
                item.setdefault('check_status', 'not_recorded')
            item.setdefault('last_checked_at', None)
            item['tidal_request'] = requests.get(item['album_id'])
            if item['tidal_request']:
                item['plan_id'] = item['tidal_request']['run_id']
        inventory = self.inventory_status()
        current = [item for item in result['items'] if item['state'] != 'unavailable']
        def checked(item):
            if item.get('last_checked_at') is not None:
                return True
            if item['check_status'] in ('checked','failed'):
                return True
            # Pre-timestamp results still represent completed attempts. Exclusions
            # from active plans/previous decisions did not perform a metadata check.
            return item['check_status'] == 'not_recorded' and (item['state'] in ('candidate','needs_review','planned') or item.get('reason') == 'No catalog evidence of a quality increase.')
        result['progress'] = {**inventory, 'discovered': len(current), 'checked': sum(checked(item) for item in current),
                              'queued': sum(item['state'] == 'pending' for item in current),
                              'excluded': sum(item.get('reason') == 'Already present in an active plan.' for item in current), 'suppressed': sum(item.get('reason') == 'Rejected edition suppressed; unchanged evidence.' for item in current),
                              'failed': sum(bool(item.get('error_active')) for item in current),
                              'unavailable': len(result['items']) - len(current)}
        result['cooldown_seconds'] = self.cooldown_seconds()
        result['total']=len(result['items']);result['completed']=sum(x['state']!='pending' for x in result['items'])
        result['review_count'] = sum(item['state'] == 'needs_review' for item in result['items'])
        result['candidate_count'] = sum(item['state'] == 'candidate' for item in result['items'])
        result['skipped_count'] = sum(item['state'] == 'skipped' for item in result['items'])
        with self.service.connect() as db:
            result['expanding'] = not result['expanded'] or bool(db.execute("SELECT 1 FROM discovery_artists WHERE scan_id=? AND state='pending'", (identifier,)).fetchone())
        return result

    def view_scan(self, identifier, quality='all', codec='all', bits='all', rate='all', sort='artist', direction='asc', check_status='all', checked='all', checked_from='', checked_to='', local_dates=False):
        scan = self.scan(identifier)
        if not scan:
            raise PlanningError('Scan not found', 404)
        def boundary(value, end=False):
            if not value:
                return None
            try:
                parsed = date.fromisoformat(value)
                if parsed.isoformat() != value:
                    raise ValueError()
                instant = datetime.combine(parsed, datetime.min.time(), EASTERN if local_dates else timezone.utc)
                if end:
                    instant += timedelta(days=1)
                return int(instant.timestamp() * 1000)
            except (ValueError, TypeError, OverflowError):
                raise PlanningError('Use a valid YYYY-MM-DD check date') from None
        since, until = boundary(checked_from), boundary(checked_to, end=True)
        if since is not None and until is not None and since >= until:
            raise PlanningError('Check date From must be on or before To')
        if checked not in ('all','recorded','unrecorded') or check_status not in ('all','queued','checking','checked','failed','rate_limited','not_required','not_recorded'):
            raise PlanningError('Invalid check filter')
        codecs, depths, rates = set(), set(), set()
        for item in scan['items']:
            files = (item.get('library') or {}).get('files', [])
            tuples = {(str(f.get('codec') or '').upper(), f.get('bits'), f.get('sample_rate_hz')) for f in files}
            item['quality_group'] = ('not_checked' if not files else 'mixed' if len(tuples) > 1 else
                'lossy' if next(iter(tuples))[0].lower() in ('mp3','aac','opus','vorbis','ogg','wma','mp2') else
                'unknown' if any(not value for value in next(iter(tuples))) else 'lossless')
            item['sort_bits'] = min((f['bits'] for f in files if f.get('bits')), default=0)
            item['sort_rate'] = min((f['sample_rate_hz'] for f in files if f.get('sample_rate_hz')), default=0)
            codecs.update(str(f['codec']).upper() for f in files if f.get('codec'))
            depths.update(f['bits'] for f in files if f.get('bits'))
            rates.update(f['sample_rate_hz'] for f in files if f.get('sample_rate_hz'))
        scan['filter_choices'] = {'codecs': sorted(codecs), 'bits': sorted(depths), 'rates': sorted(rates)}
        def matches(item):
            files = (item.get('library') or {}).get('files', [])
            stamp = item.get('last_checked_at')
            if check_status == 'failed':
                if not item.get('error_active'):
                    return False
            elif check_status != 'all' and item['check_status'] != check_status:
                return False
            if checked == 'recorded' and stamp is None or checked == 'unrecorded' and stamp is not None:
                return False
            if since is not None and (stamp is None or stamp < since) or until is not None and (stamp is None or stamp >= until):
                return False
            return (quality == 'all' or item['quality_group'] == quality) and (codec == 'all' or any(str(f.get('codec','')).upper() == codec.upper() for f in files)) and (bits == 'all' or any(str(f.get('bits')) == str(bits) for f in files)) and (rate == 'all' or any(str(f.get('sample_rate_hz')) == str(rate) for f in files))
        keys = {'artist': lambda x: (x.get('artist') or '').casefold(), 'album': lambda x: (x.get('title') or '').casefold(),
                'bits': lambda x: x['sort_bits'], 'rate': lambda x: x['sort_rate'], 'quality': lambda x: (x['sort_bits'], x['sort_rate']), 'status': lambda x: x['state'], 'check_status': lambda x: x['check_status'], 'last_checked': lambda x: x.get('last_checked_at') or 0}
        if sort not in keys or direction not in ('asc','desc'):
            raise PlanningError('Invalid candidate sort')
        scan['items'] = sorted((item for item in scan['items'] if matches(item)), key=lambda x: (keys[sort](x), x['album_id']), reverse=direction == 'desc')
        if sort == 'last_checked':
            scan['items'] = [item for item in scan['items'] if item.get('last_checked_at') is not None] + [item for item in scan['items'] if item.get('last_checked_at') is None]
        return scan

    def retry_selected(self, identifier, album_ids):
        scan = self.scan(identifier)
        if not scan:
            raise PlanningError('Scan not found', 404)
        if not isinstance(album_ids, list) or not album_ids or any(type(aid) is not int for aid in album_ids):
            raise PlanningError('Select albums to recheck')
        items = {item['album_id']: item for item in scan['items']}
        if any(aid not in items or items[aid]['state'] in ('planned','unavailable') for aid in album_ids):
            raise PlanningError('Select available, unplanned albums from this scan')
        with self.service.connect() as db:
            if db.execute("SELECT 1 FROM discovery_scans WHERE state='running' AND id<>?", (identifier,)).fetchone():
                raise PlanningError('Another scan is running', 409)
            for aid in set(album_ids):
                from .discovery_failures import DiscoveryFailures
                DiscoveryFailures(self.service).retry(db,identifier,aid)
                data = {k:v for k,v in items[aid].items() if k not in ('scan_id','album_id','state')}
                data['refresh_requested'] = True
                data['check_status'] = 'queued'
                db.execute("UPDATE discovery_items SET state='pending',result_json=? WHERE scan_id=? AND album_id=?", (encode(data), identifier, aid))
            db.execute("UPDATE discovery_scans SET state='running' WHERE id=?", (identifier,))
        return self.scan(identifier)

    def candidates(self, identifier):
        return [x for x in self.scan(identifier)['items'] if x['state']=='candidate']

    def create_candidate_plan(self, identifier, album_ids):
        if not isinstance(album_ids, list) or any(type(aid) is not int or aid <= 0 for aid in album_ids):
            raise PlanningError('Select valid album IDs')
        if not self.scan(identifier):
            raise PlanningError('Scan not found', 404)
        eligible = [item for item in self.scan(identifier)['items'] if item['state'] in ('candidate', 'needs_review')]
        allowed={x['album_id'] for x in eligible}
        if not album_ids or not set(album_ids)<=allowed:raise PlanningError('Select saved candidates')
        for aid in album_ids:
            if self._skip_reason(aid, identifier):
                raise PlanningError('An album is already planned or previously decided. Refresh candidates or explicitly recheck previous results.', 409)
        plan=self.planning.create_plan(album_ids)
        saved = {item['album_id']: item for item in eligible}
        with self.service.connect() as db:
            for aid in album_ids:
                tidal = saved[aid].get('tidal') or {}
                db.execute("UPDATE edition_matches SET result_json=? WHERE run_id=? AND album_id=? AND state='pending'",
                           (encode({'suggested_tidal_id': tidal.get('id')}), plan['id'], aid))
                details = {key: value for key, value in saved[aid].items() if key not in ('scan_id', 'album_id', 'state')}
                details['plan_id'] = plan['id']
                db.execute("UPDATE discovery_items SET state='planned',result_json=? WHERE scan_id=? AND album_id=?", (encode(details), identifier, aid))
        return plan

    def reopen_completed(self):
        """Release terminal-plan rows and legacy permanent exclusions in the current scan."""
        with self.service.connect() as db:
            rows = db.execute("SELECT * FROM discovery_items WHERE scan_id=(SELECT id FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1) AND state IN ('planned','skipped')").fetchall()
        for row in rows:
            details = json.loads(row['result_json'])
            old_exclusion = details.get('reason') in ('Previously imported or rejected.','Already present in an active plan.')
            if (row['state'] == 'planned' or old_exclusion) and not self._skip_reason(row['album_id'],row['scan_id']):
                details.pop('plan_id',None)
                details['reason']='Waiting for periodic catalog discovery.'
                details['check_status']='checked' if details.get('last_checked_at') else 'queued'
                with self.service.connect() as db:
                    db.execute("UPDATE discovery_items SET state=?,result_json=? WHERE scan_id=? AND album_id=?",('skipped' if details.get('last_checked_at') else 'pending',encode(details),row['scan_id'],row['album_id']))

    def _skip_reason(self, album_id, scan_id):
        with self.service.connect() as db:
            active = db.execute("SELECT 1 FROM run_albums a JOIN runs r ON r.id=a.run_id WHERE a.album_id=? AND a.excluded=0 AND r.lifecycle='active' AND NOT EXISTS(SELECT 1 FROM download_jobs j JOIN import_decisions d ON d.job_id=j.id WHERE j.run_id=a.run_id AND j.album_id=a.album_id AND d.state IN('imported','rejected'))", (album_id,)).fetchone()
        if active:
            return 'Already present in an active plan.'
        return None

    def tick(self):
        self.policy.maintenance()
        if self.lidarr_sync and not self.latest_scan():
            self.start_scan()
        self.refresh_inventory()
        self.reopen_completed()
        self.reevaluate_library()
        self.progress.maintain(self)
        if self.cooldown_seconds():
            return
        if not self.policy.can_run():
            return
        with self.service.connect() as db:
            task=db.execute("SELECT * FROM edition_matches WHERE state='pending' LIMIT 1").fetchone()
        item=None if task else self.scheduler.select_item(self)
        if not task and not item:
            try:self._expand()
            finally:self._finish()
            return
        aid=(task or item)['album_id']
        self._last_library = None
        self._lookup_stage = 'library'
        self._refresh_match = False
        self._previous_tidal_id = ((json.loads(item['result_json']).get('tidal') or {}).get('id') if item else None)
        context = self.policy.batch_context(item['batch_id'] if item else None, aid)
        context.__enter__()
        try:
            if task:
                plan=self.planning.plan(task['run_id'])
                album=next((a for a in plan['albums'] if a['album_id']==aid),None)
                if not album or album.get('confirmation') or plan.get('lifecycle','active')!='active':
                    with self.service.connect() as db:db.execute("UPDATE edition_matches SET state='skipped' WHERE run_id=? AND album_id=?",(task['run_id'],aid))
                    return
            if item and item['state'] in ('unavailable','planned'):
                return
            if item:
                skip = self._skip_reason(aid, item['scan_id'])
                if skip:
                    summary = json.loads(item['result_json'])
                    summary['reason'] = skip
                    summary['check_status'] = 'not_required'
                    with self.service.connect() as db:
                        db.execute("UPDATE discovery_items SET state='skipped',result_json=? WHERE scan_id=? AND album_id=?", (encode(summary), item['scan_id'], aid))
                    return
            if item:
                details = json.loads(item['result_json'])
                details['check_status'] = 'checking'
                with self.service.connect() as db:
                    from .discovery_failures import DiscoveryFailures
                    DiscoveryFailures(self.service).start(db,item['scan_id'],aid)
                    db.execute('UPDATE discovery_items SET result_json=? WHERE scan_id=? AND album_id=?', (encode(details), item['scan_id'], aid))
            if item and json.loads(item['result_json']).get('refresh_requested'):
                self._refresh_match = True
                source = self.planning._source()
                library = source.library_snapshot(aid, refresh=True)
                self._last_library = library
                if not self._previous_tidal_id:
                    self._lookup_stage = 'search'
                    source.search_editions(library['artist'] + ' ' + library['title'], refresh=True)
            suggestion = json.loads(task['result_json']).get('suggested_tidal_id') if task else None
            result = self.match(aid, suggestion) if suggestion else self.match(aid)
            if task:
                plan=self.planning.plan(task['run_id'])
                album=next(a for a in plan['albums'] if a['album_id']==aid)
                if result['state']=='matched' and not album.get('confirmation') and plan.get('lifecycle','active')=='active':
                    preview=self.planning.preview_edition(task['run_id'],aid,result['tidal']['id'],lookup_origin='automatic_plan')
                    if content_hash(preview['library'])!=content_hash(result['library']) or content_hash(preview['tidal'])!=content_hash(result['tidal']):raise PlanningError('Metadata changed; review edition')
                    self.planning.confirm_edition(task['run_id'],aid,preview['snapshot_id'],preview['revision'],'same_edition',reason='Automatically matched edition')
                    with self.service.connect() as db:db.execute("UPDATE edition_confirmations SET source='automatic' WHERE id=(SELECT confirmation_id FROM run_albums WHERE run_id=? AND album_id=?) AND revision=? AND reason='Automatically matched edition'",(task['run_id'],aid,preview['revision']+1))
                with self.service.connect() as db:db.execute('UPDATE edition_matches SET state=?,result_json=? WHERE run_id=? AND album_id=?',(result['state'],encode(result),task['run_id'],aid))
            else:
                previous_details = json.loads(item['result_json'])
                if 'previous_catalog_quality' in previous_details:
                    previous = previous_details['previous_catalog_quality']
                    current = (result.get('tidal') or {}).get('catalog_quality')
                    ranks = {'LOW': 0, 'HIGH': 1, 'LOSSLESS': 2, 'HI_RES_LOSSLESS': 3}
                    result['previous_catalog_quality'] = previous
                    result['catalog_quality_increased'] = (
                        ranks[current] > ranks[previous]
                        if current in ranks and previous in ranks else None)
                files=result['library'].get('files',[])
                lossy=any(f.get('codec','').casefold() in ('mp3','aac','opus','vorbis','ogg') for f in files)
                standard=files and all(f.get('bits') and f['bits']<=16 and f.get('sample_rate_hz') and f['sample_rate_hz']<=48000 for f in files)
                quality=result.get('tidal',{}).get('catalog_quality','')
                potential=result['state']=='matched' and ((lossy and 'LOSSLESS' in quality) or (standard and quality=='HI_RES_LOSSLESS'))
                with self.service.connect() as db:
                    active=db.execute("SELECT 1 FROM run_albums a JOIN runs r ON r.id=a.run_id WHERE a.album_id=? AND a.excluded=0 AND r.lifecycle='active' AND NOT EXISTS(SELECT 1 FROM download_jobs j JOIN import_decisions d ON d.job_id=j.id WHERE j.run_id=a.run_id AND j.album_id=a.album_id AND d.state IN('imported','rejected'))",(aid,)).fetchone()
                    previous = False
                    state='candidate' if potential and not previous and not active else ('needs_review' if result['state']=='needs_review' else 'skipped')
                    unknown=not files or any(not f.get('codec') or not f.get('sample_rate_hz') or (f.get('codec','').casefold() not in ('mp3','aac','opus','vorbis','ogg') and not f.get('bits')) for f in files)
                    if unknown and not previous and not active:
                        state='needs_review';result['reason']='Library file quality is unknown; inspect file properties.'
                    from .rejections import suppression
                    rejected = suppression(db, aid, result.get('tidal'))
                    if rejected == 'suppressed':
                        state='skipped'; result['reason']='Rejected edition suppressed; unchanged evidence.'
                    elif rejected == 'review':
                        state='needs_review'; result['reason']='Previous rejection evidence is incomplete; review this edition.'
                    elif active:result['reason']='Already present in an active plan.'
                    elif state=='skipped':result['reason']='No catalog evidence of a quality increase.'
                    result.update(artist=result['library']['artist'],title=result['library']['title'],quality_checked_at=now(),last_checked_at=now(),check_status='checked')
                    result['catalog_evidence'] = result.get('tidal')
                    result['library_evidence'] = result['library']
                    result['lookup_source'] = 'tidal'
                    from .discovery_failures import DiscoveryFailures
                    DiscoveryFailures(self.service).success(db,item['scan_id'],aid)
                    library=result['library']
                    qualities={encode({k:f.get(k) for k in ('codec','bits','sample_rate_hz','channels')}) for f in files}
                    result['library']={k:library.get(k) for k in ('id','artist','title')}
                    result['library']['files']=[json.loads(q) for q in sorted(qualities)]
                    if 'tidal' in result:result['tidal']={k:result['tidal'].get(k) for k in ('id','title','artist','catalog_quality','audio_modes')}
                    db.execute('UPDATE discovery_items SET state=?,result_json=? WHERE scan_id=? AND album_id=?',(state,encode(result),item['scan_id'],aid))
                    self.progress.record_check(db,item['scan_id'],aid,result,item['batch_id'], source='verified_tidal')

        except MetadataBackgroundYield:
            if item:
                details = json.loads(item['result_json'])
                details['check_status'] = 'queued'
                with self.service.connect() as db:
                    db.execute('UPDATE discovery_items SET result_json=? WHERE scan_id=? AND album_id=?', (encode(details), item['scan_id'], aid))
            return
        except MetadataRateLimited:
            if item:
                details = json.loads(item['result_json'])
                details['check_status'] = 'rate_limited'
                with self.service.connect() as db:
                    db.execute('UPDATE discovery_items SET result_json=? WHERE scan_id=? AND album_id=?', (encode(details), item['scan_id'], aid))
            # Keep the same pending item; the shared source cooldown gates later ticks.
            return
        except Exception as error:
            result = json.loads(item['result_json']) if item else {}
            if item and getattr(self, '_last_library', None):
                library = self._last_library
                result['library'] = {k:library.get(k) for k in ('id','artist','title')}
                result['library']['files'] = [{k:f.get(k) for k in ('codec','bits','sample_rate_hz','channels')} for f in library.get('files', [])]
                result['quality_checked_at'] = now()
            result.pop('refresh_requested', None)
            result.pop('last_checked_at_backfilled_at', None)
            result.update(last_checked_at=now(), check_status='failed', last_checked_at_estimated=False, last_checked_at_source='live_lookup')
            result['reason'] = 'Metadata unavailable; retry discovery or choose an edition manually.'
            with self.service.connect() as db:
                if task:db.execute("UPDATE edition_matches SET state='needs_review',result_json=? WHERE run_id=? AND album_id=?",(encode(result),task['run_id'],aid))
                else:db.execute("UPDATE discovery_items SET state='needs_review',result_json=? WHERE scan_id=? AND album_id=?",(encode(result),item['scan_id'],aid))
                if item:
                    from .discovery_failures import DiscoveryFailures
                    DiscoveryFailures(self.service).fail(db,item['scan_id'],aid,error,getattr(self,'_lookup_stage','matching'),source='lidarr' if getattr(self,'_lookup_stage','matching') == 'library' else 'tidal')
                    self.progress.record_check(db,item['scan_id'],aid,result,item['batch_id'], source='verified_tidal' if getattr(self,'_lookup_stage','library') in ('search','edition','matching') else 'lidarr')
        finally:
            context.__exit__(None, None, None)
            if item:
                with self.service.connect() as db:
                    current=db.execute('SELECT state FROM discovery_items WHERE scan_id=? AND album_id=?',(item['scan_id'],aid)).fetchone()
                if current and current[0] != 'pending':
                    self.scheduler.complete_item(item['scan_id'], aid)
            self._finish()

