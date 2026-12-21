"""Allowlisted metadata observations, never audio or acquisition operations."""
import copy
import json
import re
import threading
import time
from collections import OrderedDict
from .adapters import AdapterError, MetadataRateLimited, MetadataBackgroundYield, duration_ms, positive_id, metadata_action

def number(value):
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isdecimal() and (int(value) > 0):
        return int(value)
    raise AdapterError('Invalid track position')

def text(value):
    return value[:1000] if isinstance(value, str) else ''

def rows(value):
    if not isinstance(value, list) or any((not isinstance(x, dict) for x in value)):
        raise AdapterError('Invalid metadata records')
    return value

def optional_bool(value):
    return value if type(value) is bool else None

def count(value, optional=True):
    if value is None and optional:
        return None
    if type(value) is not int or value < 0:
        raise AdapterError('Invalid metadata count')
    return value

def modes(value):
    if value is None:
        return []
    if not isinstance(value, list) or any((not isinstance(x, str) for x in value)):
        raise AdapterError('Invalid audio modes')
    return sorted(set(value))

def check_parent(record, album_id, tidal=False):
    parent = (record.get('album') or {}).get('id') if tidal else record.get('albumId')
    if parent is not None and positive_id(parent) != album_id:
        raise AdapterError('Record belongs to another album')

def summary(a):
    stats = a.get('statistics') or {}
    artist = a.get('artist') or {}
    return dict(id=positive_id(a.get('id')), artist_id=positive_id(a.get('artistId') or artist.get('id')), artist=text(artist.get('artistName')), title=text(a.get('title')), release_date=text(a.get('releaseDate')), track_count=count(stats.get('trackCount')), file_count=count(stats.get('trackFileCount', 0)), has_files=bool(count(stats.get('trackFileCount', 0))), any_release_ok=a.get('anyReleaseOk') is True, explicit=optional_bool(a.get('explicit')), disc_count=count(a.get('mediumCount')))

def tidal_summary(a, country):
    artists = a.get('artists') or [a.get('artist') or {}]
    return dict(id=positive_id(a.get('id')), artist=', '.join((text(x.get('name')) for x in rows(artists))), title=text(a.get('title')), version=text(a.get('version')), release_date=text(a.get('releaseDate')), country=country, explicit=optional_bool(a.get('explicit')), track_count=count(a.get('numberOfTracks')), disc_count=count(a.get('numberOfVolumes')), catalog_quality=text(a.get('audioQuality')), audio_modes=modes(a.get('audioModes')), available=a.get('allowStreaming') if type(a.get('allowStreaming')) is bool else None)

def track(t, source):
    value = t.get('duration')
    original_position = t.get('trackNumber')
    side_position = source == 'lidarr' and isinstance(original_position, str) and re.fullmatch(r'[A-Za-z]+[0-9]+', original_position) is not None
    position = number(t.get('absoluteTrackNumber')) if side_position else number(original_position)
    result = dict(id=positive_id(t.get('id')), title=text(t.get('title')), disc=number(t.get('mediumNumber') if source == 'lidarr' else t.get('volumeNumber')), number=position, duration_ms=duration_ms(value, source)['duration_ms'] if value is not None else None, version=text(t.get('version')), explicit=optional_bool(t.get('explicit')), isrc=text(t.get('isrc')) or None)
    if side_position:
        result.update(track_number_original_value=original_position, track_number_source='absoluteTrackNumber')
    result['duration_original_value'] = value
    result['duration_original_unit'] = 'milliseconds' if source == 'lidarr' else 'seconds'
    if source == 'lidarr':
        result.update(file_id=t.get('trackFileId'), has_file=t.get('hasFile') is True)
    else:
        result.update(catalog_quality=text(t.get('audioQuality')), audio_modes=modes(t.get('audioModes')), available=t.get('allowStreaming') if type(t.get('allowStreaming')) is bool else None)
    return result

def unique_tracks(tracks):
    if len({t['id'] for t in tracks}) != len(tracks) or len({(t['disc'], t['number']) for t in tracks}) != len(tracks):
        raise AdapterError('Duplicate track identity or position')
    return sorted(tracks, key=lambda t: (t['disc'], t['number']))

def contiguous(tracks, declared_discs):
    if not tracks:
        return False
    discs = sorted({t['disc'] for t in tracks})
    if discs != list(range(1, len(discs) + 1)):
        return False
    if declared_discs is not None and declared_discs != len(discs):
        return False
    return all(sorted(t['number'] for t in tracks if t['disc'] == disc) ==
               list(range(1, 1 + sum(t['disc'] == disc for t in tracks)))
               for disc in discs)

def reported(value, pattern, multiplier=1):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(pattern, value.strip(), re.I)
    return round(float(match[1]) * multiplier) if match else None

class MetadataService:

    def __init__(self, lidarr_client, tidal_client):
        self.lidarr = lidarr_client
        self.tidal = tidal_client
        self.country = tidal_client.region
        self._cache = OrderedDict()
        self._lock = threading.Lock()
        self._inflight = {}

    def cooldown_seconds(self):
        policy = getattr(self.tidal, 'policy', None)
        persistent = policy.cooldown_seconds() if hasattr(policy, 'cooldown_seconds') else 0
        return max([persistent] + [client.pacer.cooldown_seconds() for client in (self.lidarr, self.tidal)
                                   if hasattr(client, 'pacer')])

    def set_catalog_policy(self, policy):
        self.tidal.policy = policy

    def _load(self, key, ttl, refresh, fetch):
        with self._lock:
            flight = self._inflight.get(key)
            if flight is None:
                flight = self._inflight[key] = threading.Event()
                owner = True
            else:
                owner = False
        if not owner:
            if not flight.wait(20):
                raise AdapterError('Metadata lookup busy')
            failure = getattr(flight, 'failure', None)
            if isinstance(failure, MetadataRateLimited):
                raise MetadataRateLimited(failure.retry_after)
            if isinstance(failure, MetadataBackgroundYield):
                raise MetadataBackgroundYield('Shared metadata lookup deferred')
            if failure is None:
                with self._lock:
                    item = self._cache.get(key)
                    if item and item[0] > time.monotonic():
                        result = copy.deepcopy(item[1])
                    else:
                        result = None
                if result is not None:
                    self._note_cache(key)
                    return result
            raise AdapterError('Shared metadata lookup unavailable; retry later')
        try:
            return self._load_owned(key, ttl, refresh, fetch)
        except Exception as error:
            flight.failure = error
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
                flight.set()

    def _note_cache(self, key):
        policy = getattr(self.tidal, 'policy', None)
        if policy and isinstance(key, tuple) and key[0] in ('search', 'tidal'):
            policy.record_local('search' if key[0] == 'search' else 'album', 'cache_hit')

    def _load_owned(self, key, ttl, refresh, fetch):
        with self._lock:
            item = self._cache.get(key)
            if item and (not refresh) and (item[0] > time.monotonic()):
                self._note_cache(key)
                return copy.deepcopy(item[1])
        try:
            with metadata_action():
                value = fetch()
        except AdapterError:
            raise
        except Exception:
            raise AdapterError('Metadata response invalid', category='invalid_metadata') from None
        size = len(json.dumps(value).encode())
        with self._lock:
            self._cache.pop(key, None)
            if size <= 16 * 1024 ** 2:
                self._cache[key] = (time.monotonic() + ttl, copy.deepcopy(value), size)
            while len(self._cache) > 64 or sum((x[2] for x in self._cache.values())) > 16 * 1024 ** 2:
                self._cache.popitem(last=False)
        return value

    def _summary(self, album):
        result = summary(album)
        if not result['artist']:
            result['artist'] = next((a['name'] for a in self.artists() if a['id'] == result['artist_id']), '')
        return result

    def artists(self, query='', refresh=False):
        data = self._load('artists', 300, refresh, lambda: [dict(id=positive_id(a.get('id')), name=text(a.get('artistName'))) for a in rows(self.lidarr.artists())])
        return [a for a in data if query.casefold() in a['name'].casefold()]

    def albums(self, artist_id, query='', refresh=False):
        positive_id(artist_id)
        data = self._load(('albums', artist_id), 300, refresh, lambda: [self._summary(a) for a in rows(self.lidarr.albums(artist_id))])
        return [a for a in data if query.casefold() in a['title'].casefold()]

    def library_inventory(self):
        """One bulk Lidarr read; AutomationService refreshes the compact result every five minutes."""
        artists = {artist['id']: artist['name'] for artist in self.artists(refresh=True)}
        albums, seen = [], set()
        records = rows(self.lidarr.all_albums())
        for record in records:
            if record.get('statistics') is not None and not isinstance(record['statistics'], dict):
                raise AdapterError('Invalid album inventory statistics')
            item = summary(record)
            if item['id'] in seen:
                raise AdapterError('Duplicate album in library inventory')
            seen.add(item['id'])
            if item['has_files']:
                item['artist'] = item['artist'] or artists.get(item['artist_id'], 'Unknown artist')
                albums.append(item)
        return {'albums': albums, 'tracked_total': len(records), 'observed_at': int(time.time() * 1000)}

    def library_qualities(self, artist_id, refresh=False):
        """One cached read supplies the table, rather than one per album."""
        positive_id(artist_id)
        def fetch():
            result = {}
            for item in rows(self.lidarr.artist_track_files(artist_id)):
                album_id = positive_id(item.get('albumId'))
                media = item.get('mediaInfo') or {}
                result.setdefault(album_id, []).append({
                    'id': positive_id(item.get('id')),
                    'path': text(item.get('path')),
                    'size_bytes': count(item.get('size')),
                    'codec': text(media.get('audioCodec')),
                    'bits': reported(media.get('audioBits'), r'(\d+)bit'),
                    'sample_rate_hz': reported(media.get('audioSampleRate'), r'([\d.]+)kHz', 1000),
                    'channels': media.get('audioChannels')})
            return result
        return self._load(('artist-qualities', artist_id), 300, refresh, fetch)

    def album_summary(self, album_id, refresh=False):
        positive_id(album_id)
        return self._load(('album', album_id), 300, refresh, lambda: self._summary(self.lidarr.album(album_id)))

    def tidal_request_metadata(self, album_id):
        """Optional catalog request facts, separate from edition verification evidence."""
        a = self.lidarr.album(positive_id(album_id))
        summary = self._summary(a)
        releases = [r for r in rows(a.get('releases') or []) if r.get('monitored') is True]
        release = releases[0] if len(releases) == 1 else {}
        labels = release.get('label') or []
        label = ', '.join(dict.fromkeys(x.strip() for x in labels if isinstance(x, str) and x.strip())) if isinstance(labels, list) else ''
        date = summary.get('release_date') or ''
        year = date[:4] if len(date) >= 4 and date[:4].isdigit() and date[:4] != '0001' else ''
        return {'fields': {'artist': summary['artist'], 'album': summary['title'], 'country': '',
                           'label': label, 'year': year, 'distributor': ''},
                'source': {'album_id': album_id, 'musicbrainz_album_id': text(a.get('foreignAlbumId')),
                           'musicbrainz_release_id': text(release.get('foreignReleaseId'))}}

    def library_snapshot(self, album_id, refresh=False):

        def fetch():
            a = self.lidarr.album(album_id)
            result = self._summary(a)
            if result['id'] != album_id:
                raise AdapterError('Library album identity changed')
            raw_tracks = rows(self.lidarr.tracks(album_id))
            if len(raw_tracks) > 2000:
                raise AdapterError('Too many library tracks')
            for t in raw_tracks:
                check_parent(t, album_id)
            tracks = unique_tracks([track(t, 'lidarr') for t in raw_tracks])
            files = []
            for f in rows(self.lidarr.track_files(album_id)):
                check_parent(f, album_id)
                media = f.get('mediaInfo') or {}
                files.append(dict(id=positive_id(f.get('id')), path=text(f.get('path')), size_bytes=count(f.get('size')), codec=text(media.get('audioCodec')), bits=reported(media.get('audioBits'), '(\\d+)bit'), sample_rate_hz=reported(media.get('audioSampleRate'), '([\\d.]+)kHz', 1000), channels=media.get('audioChannels') if type(media.get('audioChannels')) is int and media['audioChannels']>0 else None))
            if len({f['id'] for f in files}) != len(files):
                raise AdapterError('Duplicate library file')
            releases = [r for r in rows(a.get('releases') or []) if r.get('monitored') is True]
            release = {k: releases[0].get(k) for k in ('id', 'foreignReleaseId', 'title', 'disambiguation', 'country', 'format', 'trackCount')} if len(releases) == 1 else None
            issues = []
            if result['track_count'] is not None and result['track_count'] != len(tracks):
                issues.append('Declared library track count differs from returned tracks')
            if result['file_count'] != len(files):
                issues.append('Declared library file count differs from returned files')
            if release and release.get('trackCount') != len(tracks):
                issues.append('Tracked release track count is inconsistent or unknown')
            if not contiguous(tracks, result.get('disc_count')):
                issues.append('Library disc or track positions are incomplete')
            ids = {f['id'] for f in files}
            if not tracks or any((not t['has_file'] or t['file_id'] not in ids for t in tracks)):
                issues.append('Library tracks have missing file associations')
            if ids != {t['file_id'] for t in tracks if t['has_file']}:
                issues.append('Library track/file coverage differs')
            if len(releases) != 1:
                issues.append('Tracked library release is ambiguous')
            if any(((not f['bits'] and str(f.get('codec') or '').casefold() != 'aac') or not f['sample_rate_hz'] or (not f['channels']) for f in files)):
                issues.append('Some library file properties are unknown')
            result.update(kind='library', tracks=tracks, files=sorted(files, key=lambda f: f['id']), tracked_release=release, release_ambiguous=len(releases) != 1, issues=issues, complete=True, observed_at=int(time.time() * 1000))
            return result
        return self._load(('library', positive_id(album_id)), 60, refresh, fetch)

    def search_editions(self, query, offset=0, refresh=False):

        def fetch():
            if not isinstance(query, str) or not query.strip() or len(query) > 300 or (type(offset) is not int) or (offset < 0):
                raise AdapterError('Invalid search parameters')
            bucket = self.tidal.search(query, offset).get('albums')
            if not isinstance(bucket, dict):
                raise AdapterError('Invalid album search response')
            items = [tidal_summary(a, self.country) for a in rows(bucket.get('items'))]
            total = bucket.get('totalNumberOfItems')
            if type(total) is not int or total < 0 or len(items) > min(20, max(0, total - offset)) or (len({a['id'] for a in items}) != len(items)):
                raise AdapterError('Invalid search page')
            return dict(items=items, query=query, offset=offset, limit=20, total=total, country=self.country, observed_at=int(time.time() * 1000))
        return self._load(('search', query, offset, self.country), 120, refresh, fetch)

    def tidal_snapshot(self, tidal_id, refresh=False):

        def fetch():
            a = self.tidal.album(tidal_id)
            result = tidal_summary(a, self.country)
            total = result['track_count']
            if result['id'] != tidal_id or a.get('countryCode', self.country) != self.country:
                raise AdapterError('Catalog identity or country changed')
            if type(total) is not int or not 1 <= total <= 2000:
                raise AdapterError('Invalid album track count')
            tracks = []
            for offset in range(0, total, 100):
                page = self.tidal.tracks(tidal_id, offset)
                if type(page.get('totalNumberOfItems')) is not int or type(page.get('offset')) is not int or page.get('totalNumberOfItems') != total or (page.get('offset') != offset) or (page.get('limit', 100) != 100):
                    raise AdapterError('Album track pagination changed')
                items = rows(page.get('items'))
                if len(items) != min(100, total - offset):
                    raise AdapterError('Incomplete album track page')
                for t in items:
                    check_parent(t, tidal_id, tidal=True)
                tracks.extend((track(t, 'tidal') for t in items))
            tracks = unique_tracks(tracks)
            if not contiguous(tracks, result['disc_count']):
                raise AdapterError('Catalog disc or track positions are incomplete')
            issues = []
            for t in [result, *tracks]:
                if t['available'] is not True:
                    issues.append('Catalog availability is unproven')
                if t['audio_modes'] != ['STEREO']:
                    issues.append('Stereo-only catalog mode is unproven')
            result.update(kind='tidal', tracks=tracks, issues=sorted(set(issues)), complete=True, observed_at=int(time.time() * 1000))
            return result
        return self._load(('tidal', positive_id(tidal_id), self.country), 60, refresh, fetch)
