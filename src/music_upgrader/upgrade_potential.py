"""Catalog-only upgrade potential; never a substitute for measured verification."""
from .policy import LOSSY, LOSSLESS


def upgrade_potential(files, quality):
    quality=str(quality or '').upper()
    if quality in ('LOW','HIGH'):
        return 'none'
    if quality not in ('LOSSLESS','HI_RES_LOSSLESS') or not files:
        return 'unknown'
    codecs=[str(f.get('codec') or '').lower() for f in files]
    if any(c not in LOSSY|LOSSLESS for c in codecs):
        return 'unknown'
    if any(c in LOSSY for c in codecs):
        return 'potential'
    if quality=='HI_RES_LOSSLESS' and all(type(f.get('bits')) is int and 0<f['bits']<=16 and type(f.get('sample_rate_hz')) is int and 0<f['sample_rate_hz']<=48000 for f in files):
        return 'potential'
    return 'unknown'


def plausible_album(library, item):
    """Include edition suffixes and added credits for quality screening only."""
    import re
    from .discovery import label
    def base_title(value):
        return label(re.sub(r'\s*[\(\[].*?[\)\]]\s*$', '', value or ''))
    artist=label(library['artist'])
    credits=[label(value) for value in item['artist'].split(',')]
    return base_title(library['title'])==base_title(item['title']) and (label(item['artist'])==artist or artist in credits)
