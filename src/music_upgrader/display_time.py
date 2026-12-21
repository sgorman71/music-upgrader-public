"""US Eastern display time; persisted timestamps remain UTC milliseconds."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo('America/New_York')


def local_time(value):
    if not isinstance(value, (int, float)):
        return 'Unknown'
    try:
        return datetime.fromtimestamp(value / 1000, timezone.utc).astimezone(EASTERN).strftime('%Y-%m-%d %H:%M:%S %Z (%z)')
    except (ValueError, OverflowError, OSError):
        return 'Unknown'


def local_label(value):
    return datetime.fromtimestamp(value / 1000, timezone.utc).astimezone(EASTERN).strftime('%b %d %H:%M %Z (%z)')
