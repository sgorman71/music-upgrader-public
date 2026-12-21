"""Synthetic metadata source for domain tests; no traffic or audio."""
from music_upgrader.adapters import AdapterError


class MetadataFixture:
    country = 'US'

    def __init__(self):
        self.stamp = 1000
        self.library_changed = False
        self.unavailable = False
        self.on_refresh = None

    def album_summary(self, aid, refresh=False):
        if self.unavailable:
            raise AdapterError('Metadata request failed')
        return dict(id=aid, artist_id=1, artist='Fixture artist', title=f'Album {aid}', release_date='2000-01-01', track_count=1, file_count=1, has_files=True, any_release_ok=True)

    def library_snapshot(self, aid, refresh=False):
        if refresh and self.on_refresh:
            self.on_refresh()
        self.stamp += 1
        result = self.album_summary(aid)
        result.update(kind='library', tracked_release={'id': 10, 'title': 'Tracked release'}, release_ambiguous=False, complete=True, observed_at=self.stamp, issues=[])
        result['tracks'] = [dict(id=aid*100, title='Track', disc=1, number=1, duration_ms=1000, version='', isrc=None, file_id=aid*100+1, has_file=True, explicit=False)]
        result['files'] = [dict(id=aid*100+1, path='/data/Music/fixture.flac', size_bytes=10, codec='FLAC', bits=24 if self.library_changed else 16, sample_rate_hz=44100, channels=2)]
        return result

    def tidal_snapshot(self, tid, refresh=False):
        if self.unavailable:
            raise AdapterError('Metadata request failed')
        self.stamp += 1
        return dict(kind='tidal', id=tid, artist='Fixture artist', title='Edition', version='', release_date='2000-01-01', country=self.country, track_count=1, disc_count=1, catalog_quality='LOSSLESS', audio_modes=['STEREO'], available=True, explicit=False, complete=True, observed_at=self.stamp, issues=[], tracks=[dict(id=tid*100, title='Track', disc=1, number=1, duration_ms=1000, version='', isrc='US0000000001', audio_modes=['STEREO'], available=True, explicit=False)])
