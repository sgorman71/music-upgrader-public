"""Read-only metadata adapters. Never submit jobs or follow redirects."""
import json
import math
import re
import time
import threading
from contextvars import ContextVar
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

_DEADLINE = ContextVar("metadata_deadline", default=None)
_SLOTS = threading.BoundedSemaphore(2)
_BACKGROUND = ContextVar("metadata_background", default=False)

@contextmanager
def metadata_action(interactive=None):
    priority_token = _BACKGROUND.set(False) if interactive else None
    token = _DEADLINE.set(_DEADLINE.get() or time.monotonic() + 20)
    try:
        yield
    finally:
        _DEADLINE.reset(token)
        if priority_token is not None:
            _BACKGROUND.reset(priority_token)



class AdapterError(ValueError):
    def __init__(self, message='', *, category=None, status=None):
        super().__init__(message)
        self.category = category
        self.status = status


class MetadataBackgroundYield(AdapterError):
    """Leave saved background work pending while an interactive request has priority."""


@contextmanager
def metadata_background():
    token = _BACKGROUND.set(True)
    try:
        yield
    finally:
        _BACKGROUND.reset(token)


class MetadataPriority:
    """Interactive source reads take precedence; background reads retry on later ticks."""
    def __init__(self, grace=15):
        self.grace = grace
        self._lock = threading.Lock()
        self._interactive = 0
        self._background_after = 0

    def yield_background(self):
        if _BACKGROUND.get():
            with self._lock:
                if self._interactive or time.monotonic() < self._background_after:
                    raise MetadataBackgroundYield('Background metadata is yielding to interactive work')

    @contextmanager
    def request(self, pacer):
        background = _BACKGROUND.get()
        if background:
            self.yield_background()
        else:
            with self._lock:
                self._interactive += 1
        try:
            yield
        finally:
            if not background:
                # Include a source-imposed cooldown so a waiting UI gets the first
                # opportunity when it expires, then allow time to choose an edition.
                resume = time.monotonic() + pacer.cooldown_seconds() + self.grace
                with self._lock:
                    self._interactive -= 1
                    self._background_after = max(self._background_after, resume)


_PRIORITY = MetadataPriority()


class MetadataRateLimited(AdapterError):
    status_code = 429

    def __init__(self, retry_after):
        self.retry_after = max(1, math.ceil(retry_after))
        super().__init__(f'Metadata source is rate-limited. Retry after {self.retry_after} seconds.')


class RequestPacer:
    """One clock shared by all users of a metadata client, including scan/UI threads."""
    def __init__(self, interval=0):
        self.interval = interval
        self.priority = None
        self._lock = threading.Lock()
        self._next_request = 0
        self._cooldown_until = 0

    def cooldown_seconds(self):
        with self._lock:
            return max(0, math.ceil(self._cooldown_until - time.monotonic()))

    def defer(self, seconds):
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + seconds)

    def wait(self):
        while True:
            (self.priority or _PRIORITY).yield_background()
            with self._lock:
                current = time.monotonic()
                if self._cooldown_until > current:
                    raise MetadataRateLimited(self._cooldown_until - current)
                delay = self._next_request - current
                if delay <= 0:
                    self._next_request = current + self.interval
                    return
            remaining = (_DEADLINE.get() or time.monotonic() + 20) - time.monotonic()
            if delay >= remaining:
                raise AdapterError('Metadata action deadline exceeded while pacing requests', category='timeout')
            time.sleep(delay)


def retry_delay(value):
    """Accept numeric and HTTP-date Retry-After; use a finite default for missing headers."""
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return max(1, min(int(value), 3600)) if len(value) <= 6 else 3600
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(1, min(math.ceil(date.timestamp() - time.time()), 3600))
    except (TypeError, ValueError, OverflowError):
        pass
    return 30


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MetadataClient:
    def __init__(self, base_url, headers=None, transport=None):
        parsed = urlsplit(base_url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
            raise AdapterError('Expected an HTTP(S) service origin without credentials')
        self.base_url = base_url.rstrip('/')
        self.headers = dict(headers or {})
        self.transport = transport or build_opener(ProxyHandler({}), NoRedirect).open
        self.pacer = RequestPacer()
        self.policy = None

    def _get(self, path, query=None):
        with (self.pacer.priority or _PRIORITY).request(self.pacer):
            return self._get_paced(path, query)

    def _get_paced(self, path, query=None):
        allowed = (isinstance(self, LidarrClient) and re.fullmatch(r'/api/v1/(artist|album|track|trackfile|album/[1-9][0-9]*)', path)) or (isinstance(self, TidarrCatalogClient) and re.fullmatch(r'/proxy/tidal/(v2/search|v1/albums/[1-9][0-9]*(/tracks)?)', path))
        if not allowed:
            raise AdapterError('Metadata route is not permitted')
        policy = self.policy if isinstance(self, TidarrCatalogClient) else None
        step_key = (path, tuple(sorted((query or {}).items())))
        category = 'search' if path.endswith('/search') else 'tracks' if path.endswith('/tracks') else 'album'
        if policy:
            cached = policy.cached_step(step_key)
            if cached is not None:
                policy.record_local(category, 'cache_hit')
                return cached
        request = Request(self.base_url + path + ('?' + urlencode(query) if query else ''), headers=self.headers, method='GET')
        try:
            remaining = (_DEADLINE.get() or time.monotonic() + 20) - time.monotonic()
            if remaining <= 0 or not _SLOTS.acquire(timeout=min(1, remaining)):
                raise AdapterError('Metadata source busy or deadline exceeded')
            try:
                self.pacer.wait()
                remaining = (_DEADLINE.get() or time.monotonic() + 20) - time.monotonic()
                if remaining <= 0:
                    raise AdapterError('Metadata action deadline exceeded', category='timeout')
                started = policy.before_request(category) if policy else None
                try:
                    value = self._read(request, min(15, remaining))
                except HTTPError as error:
                    if policy:
                        policy.after_request(category, started, error.code,
                                             error.headers.get('Retry-After') if error.headers else None)
                    raise
                except Exception:
                    if policy:
                        policy.after_request(category, started, None)
                    raise
                if policy:
                    policy.after_request(category, started, 200)
                    policy.save_step(step_key, value)
                return value
            finally:
                _SLOTS.release()
        except HTTPError as error:
            retry_after = error.headers.get('Retry-After', '') if error.headers else ''
            limited = error.code == 429
            error.close()
            if limited:
                wait = retry_delay(retry_after)
                self.pacer.defer(wait)
                raise MetadataRateLimited(wait) from None
            raise AdapterError('Metadata request failed', category='http_error', status=error.code) from None
        except AdapterError:
            raise
        except Exception as error:
            import socket
            category = 'timeout' if isinstance(error, (TimeoutError, socket.timeout)) or isinstance(getattr(error, 'reason', None), (TimeoutError, socket.timeout)) else 'transport'
            raise AdapterError('Metadata request failed', category=category) from None

    def _read(self, request, timeout):
        with self.transport(request, timeout=timeout) as response:
            deadline = _DEADLINE.get() or time.monotonic() + timeout
            chunks = []
            size = 0
            reader = getattr(response, 'read1', response.read)
            origin = urlsplit(request.full_url)
            limit = (64 if isinstance(self, LidarrClient) and origin.path == '/api/v1/album' and not origin.query else 8) * 1024 * 1024
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AdapterError('Metadata action deadline exceeded', category='timeout')
                # urllib's HTTPResponse uses a buffered socket. read1 performs at
                # most one underlying read, preventing slow trickle aggregation.
                try:
                    response.fp.raw._sock.settimeout(min(timeout, remaining))
                except (AttributeError, OSError):
                    pass  # Injected/in-memory transports need no socket timeout.
                block = reader(min(65536, limit + 1 - size))
                if time.monotonic() > deadline:
                    raise AdapterError('Metadata action deadline exceeded', category='timeout')
                if not block:
                    break
                chunks.append(block)
                size += len(block)
                if size > limit:
                    raise AdapterError('Metadata response exceeds size limit')
            payload = b''.join(chunks)
            result = json.loads(payload)
            if _DEADLINE.get() is not None and time.monotonic() > _DEADLINE.get():
                raise AdapterError('Metadata action deadline exceeded', category='timeout')
            return result

def positive_id(value):
    if type(value) is not int or value <= 0:
        raise AdapterError('Expected a positive integer identifier')
    return value


class LidarrClient(MetadataClient):
    def __init__(self, base_url, api_key, transport=None):
        if not api_key or '\n' in api_key or '\r' in api_key:
            raise AdapterError('API credential required')
        super().__init__(base_url, {'X-Api-Key': api_key}, transport)
        # Lidarr UI priority and source cooldowns are independent of Tidal.
        self.pacer.priority = MetadataPriority()

    def artists(self):
        return self._get('/api/v1/artist')

    def all_albums(self):
        return self._get('/api/v1/album')

    def albums(self, artist_id):
        return self._get('/api/v1/album', {'artistId': positive_id(artist_id)})

    def album(self, album_id):
        return self._get('/api/v1/album/' + str(positive_id(album_id)))

    def tracks(self, album_id):
        return self._get('/api/v1/track', {'albumId': positive_id(album_id)})

    def track_files(self, album_id):
        return self._get('/api/v1/trackfile', {'albumId': positive_id(album_id)})

    def artist_track_files(self, artist_id):
        return self._get('/api/v1/trackfile', {'artistId': positive_id(artist_id)})


class TidarrCatalogClient(MetadataClient):
    def __init__(self, base_url, region, headers=None, transport=None):
        if not isinstance(region, str) or len(region) != 2 or not region.isascii() or not region.isalpha():
            raise AdapterError('Explicit two-letter account region required')
        self.region = region.upper()
        super().__init__(base_url, headers, transport)
        self.pacer.interval = 1.0

    def search(self, query, offset=0):
        if not isinstance(query, str) or not query.strip() or len(query) > 300:
            raise AdapterError('Search text required, maximum 300 characters')
        if type(offset) is not int or offset < 0:
            raise AdapterError('Nonnegative offset required')
        return self._get('/proxy/tidal/v2/search', {'query': query, 'countryCode': self.region, 'limit': 20, 'offset': offset})

    def album(self, album_id):
        return self._get('/proxy/tidal/v1/albums/' + str(positive_id(album_id)), {'countryCode': self.region})

    def tracks(self, album_id, offset=0):
        if type(offset) is not int or offset < 0:
            raise AdapterError('Nonnegative offset required')
        return self._get('/proxy/tidal/v1/albums/' + str(positive_id(album_id)) + '/tracks', {'countryCode': self.region, 'limit': 100, 'offset': offset})


def duration_ms(value, source):
    """Normalize documented units, retaining original units in the observation."""
    if source not in ('tidal', 'lidarr') or type(value) not in (int, float) or value < 0:
        raise AdapterError('Invalid duration observation')
    import math
    if not math.isfinite(value):
        raise AdapterError('Invalid duration observation')
    return {'duration_ms': round(value * 1000) if source == 'tidal' else round(value), 'original_value': value, 'original_unit': 'seconds' if source == 'tidal' else 'milliseconds'}
