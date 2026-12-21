"""Conservative measured-file eligibility; never import authorization."""
import subprocess

LOSSY = {'mp3', 'aac', 'vorbis', 'opus', 'mp2', 'wma'}
LOSSLESS = {'flac', 'alac', 'wav', 'aiff', 'wavpack'}

def evaluate_track(baseline, delivered, *, edition_confirmed=False):
    reasons = []
    if not edition_confirmed:
        reasons.append('edition_unconfirmed')
    if delivered.get('channels') != 2 or delivered.get('atmos') is not False:
        reasons.append('stereo_not_proven')
    if delivered.get('decode_status') != 'complete':
        reasons.append('decode_not_complete')
    before = str(baseline.get('codec') or '').lower()
    after = str(delivered.get('codec') or '').lower()
    if not all(type(delivered.get(field)) is int and delivered[field] > 0 for field in ('bits', 'sample_rate_hz')):
        reasons.append('delivered_resolution_unknown')
    if after == 'wavpack' and delivered.get('lossless') is not True:
        reasons.append('wavpack_losslessness_unproven')
    if after not in LOSSLESS:
        reasons.append('candidate_not_lossless')
    if before not in LOSSLESS | LOSSY:
        reasons.append('baseline_unknown')
    if before in LOSSLESS:
        values = [baseline.get('bits'), baseline.get('sample_rate_hz'), delivered.get('bits'), delivered.get('sample_rate_hz')]
        if not all(type(x) is int and x > 0 for x in values):
            reasons.append('resolution_unknown')
        elif values[2] < values[0] or values[3] < values[1] or values[:2] == values[2:]:
            reasons.append('no_comparable_increase')
    return {'outcome': 'review_required' if reasons else 'eligible', 'reasons': reasons,
            'requested_quality': 'MAX', 'delivered': delivered,
            'fallback': delivered.get('fallback', 'unknown')}

def evaluate_album(tracks, *, complete=False):
    reasons = []
    if not complete or not tracks:
        reasons.append('coverage_incomplete')
    if any(t['outcome'] != 'eligible' for t in tracks):
        reasons.append('track_review_required')
    resolutions = {(t['delivered'].get('bits'), t['delivered'].get('sample_rate_hz')) for t in tracks}
    if len(resolutions) > 1:
        reasons.append('mixed_resolution')
    return {'outcome': 'review_required' if reasons else 'eligible', 'reasons': reasons, 'tracks': tracks}

def decode_file(path, timeout=300, executable='ffmpeg'):
    """Decode all audio without writing audio output. Never retain decoder diagnostics."""
    try:
        result = subprocess.run([executable, '-nostdin', '-v', 'error', '-xerror', '-i', str(path), '-map', '0:a', '-f', 'null', '-'], capture_output=True, timeout=timeout, check=False)
        return 'complete' if result.returncode == 0 else 'failed'
    except (OSError, subprocess.TimeoutExpired):
        return 'failed'


def measure_file(path, *, timeout=300):
    """Read declared properties and independently decode the full audio stream.

    A two-channel FLAC stream is ordinary stereo lossless audio. Other
    formats retain unknown Atmos status unless separate evidence is available.
    """
    import mutagen
    result = {'codec': 'unknown', 'bits': None, 'sample_rate_hz': None,
              'channels': None, 'atmos': None, 'decode_status': 'failed',
              'fallback': 'unknown'}
    try:
        audio = mutagen.File(path)
        if audio is None:
            return result
        kind = type(audio).__name__.lower()
        codec = {'flac': 'flac', 'wave': 'wav', 'aiff': 'aiff', 'mp3': 'mp3',
                 'oggvorbis': 'vorbis', 'oggopus': 'opus', 'wavpack': 'wavpack'}.get(kind, 'unknown')
        info = audio.info
        if kind == 'mp4':
            codec = 'alac' if getattr(info, 'codec', '').lower() == 'alac' else ('aac' if getattr(info, 'codec', '').lower().startswith('mp4a') else 'unknown')
        result.update(codec=codec, bits=getattr(info, 'bits_per_sample', None),
                      sample_rate_hz=getattr(info, 'sample_rate', None),
                      channels=getattr(info, 'channels', None),
                      duration_ms=round(info.length * 1000))
        result['decode_status'] = decode_file(path, timeout=timeout)
        if codec == 'flac' and result['channels'] == 2:
            result['atmos'] = False
    except (OSError, ValueError, mutagen.MutagenError):
        pass
    return result
