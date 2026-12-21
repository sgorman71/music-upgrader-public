"""Worker readiness boundary and bounded, single-process acquisition runner.

Existing Tidarr owns download execution; the coordinator tracks its jobs.
"""
import logging
import threading
from contextlib import nullcontext

class UnavailableWorker:

    def readiness(self):
        return {'ready': False, 'reasons': ['Existing Tidarr and staging have not been configured.']}

class AcquisitionRunner:

    def __init__(self, acquisition, interval=1):
        if interval <= 0:
            raise ValueError('Positive polling interval required')
        self.acquisition = acquisition
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            raise RuntimeError('Acquisition runner already started')
        self._thread = threading.Thread(target=self._run, name='acquisition', daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                with getattr(self, 'configuration_gate', None).read() if getattr(self, 'configuration_gate', None) else nullcontext():
                    self.acquisition.step()
            except Exception:
                self.acquisition.runner_error = True
                logging.error('Acquisition runner stopped; operator reconciliation required')
                return
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

class MetadataRunner:
    """Slow catalog reads must not hold up download/import status polling."""
    def __init__(self, automation, interval=1):
        self.automation = automation
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            raise RuntimeError('Metadata runner already started')
        self._thread = threading.Thread(target=self._run, name='metadata', daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                from .adapters import metadata_background
                with (getattr(self, 'configuration_gate', None).read() if getattr(self, 'configuration_gate', None) else nullcontext()), metadata_background():
                    self.automation.tick()
            except Exception:
                logging.error('Metadata discovery paused; saved work is retained')
                return
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


class TidarrWorker:
    """Existing Tidarr queue and read-only staging adapter."""
    shared_staging = True
    trial_only = False

    def __init__(self, origin, workspace, token=None, transport=None, processing_root=None):
        from pathlib import Path
        from urllib.parse import urlsplit
        from urllib.request import build_opener, ProxyHandler
        from .adapters import NoRedirect
        p = urlsplit(origin)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('', '/'):
            raise ValueError('Tidarr origin required')
        self.origin, self.workspace, self.token = origin.rstrip('/'), Path(workspace), token
        self.processing_root = Path(processing_root) if processing_root else None
        self.transport = transport or build_opener(ProxyHandler({}), NoRedirect).open

    def _json(self, path, body=None):
        import json
        from urllib.request import Request
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['X-Api-Key'] = self.token
        try:
            with self.transport(Request(self.origin + path, headers=headers, data=None if body is None else json.dumps(body).encode(), method='GET' if body is None else 'POST'), timeout=20) as response:
                raw = response.read(8388609)
                if len(raw) > 8388608:
                    raise ValueError('Queue response too large')
                if body is not None:
                    return None
                return json.loads(raw) if raw else None
        except Exception:
            raise ValueError('Tidarr request failed; check connection and authentication') from None

    def readiness(self):
        self._json('/api/queue/status')
        ready = self.workspace.is_dir() and not self.workspace.is_symlink()
        return {'ready': ready, 'reasons': [] if ready else ['Staging mount unavailable'], 'budget_roots': [str(self.workspace)], 'external_used_bytes': 0, 'single_album_only': False}

    def tracked_usage_bytes(self, job_ids):
        """Count only this coordinator's temporary Tidarr job directories."""
        import re
        total = 0
        if self.processing_root is None or not self.processing_root.is_dir():
            return total
        for identifier in job_ids:
            if not re.fullmatch('[A-Za-z0-9-]{1,100}', str(identifier)):
                continue
            directory = self.processing_root / str(identifier)
            if directory.is_dir() and not directory.is_symlink():
                total += sum(p.stat().st_size for p in directory.rglob('*') if p.is_file() and not p.is_symlink())
        return total

    def submit(self, request):
        import re
        identifier = str(request['attempt_id'])
        if not re.fullmatch('[A-Za-z0-9-]{1,100}', identifier):
            raise ValueError('Invalid job identity')
        tidal = request['confirmation']['tidal']
        item = {'id': identifier, 'type': 'album', 'status': 'queue_download', 'url': 'album/' + str(request['tidal_album_id']), 'quality': 'max', 'atmosFilter': 'none', 'artist': tidal['artist'], 'title': tidal['title'], 'loading': False, 'error': False}
        self._json('/api/save', {'item': item})
        return {'id': identifier}

    def observe(self, identifier):
        import mutagen
        offset, item = 0, None
        while item is None:
            page = self._json('/api/queue/list?offset=' + str(offset) + '&limit=100')
            item = next((x for x in page['queue'] if str(x['id']) == identifier), None)
            offset += len(page['queue'])
            if item is None and (not page['queue'] or offset >= page['total']):
                raise ValueError('Tidarr job missing; review before retrying')
        if item['status'] not in ('finished', 'error'):
            return {'state': 'running', 'writer_complete': False, 'progress': item.get('progress')}
        if item['status'] == 'error':
            if item.get('loading') is True:
                return {'state': 'running', 'writer_complete': False}
            return {'state': 'failed', 'writer_complete': True}
        matches = {}
        for path in self.workspace.rglob('*'):
            if path.is_symlink() or not path.is_file() or path.suffix.lower() not in ('.flac', '.m4a', '.mp3', '.wav', '.ogg', '.opus'):
                continue
            audio = mutagen.File(path, easy=True)
            if audio is None or audio.tags is None:
                continue
            tags = audio.tags
            album = str(tags.get('album', [''])[0])
            artist = str(tags.get('albumartist', tags.get('artist', ['']))[0])
            if album.casefold() == item['title'].casefold() and artist.casefold() == item['artist'].casefold():
                matches.setdefault(path.parent, []).append(path)
        if len(matches) != 1:
            raise ValueError('Album output is missing or ambiguous in staging; review files')
        directory, files = next(iter(matches.items()))
        tracks = []
        for path in sorted(files):
            tags = mutagen.File(path, easy=True).tags
            def number(key, default):
                try:
                    return int(str(tags.get(key, [default])[0]).split('/')[0])
                except (TypeError, ValueError):
                    return None
            tracks.append({'relative_path': str(path.relative_to(directory)), 'provider_track_id': None, 'disc_number': number('discnumber', 1), 'track_number': number('tracknumber', 0), 'title': str(tags.get('title', [''])[0])})
        return {'state': 'complete', 'writer_complete': True, 'workspace': str(directory), 'tracks': tracks, 'policy_evidence': {'requested_quality': 'MAX', 'atmos_filter': 'none'}}
