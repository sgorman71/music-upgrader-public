"""Validated owner preferences and protected connection overrides."""
import json
import os
from pathlib import Path
import stat
import tempfile

DEFAULTS = dict(albums_per_batch=10, wait_min_minutes=45, wait_max_minutes=90, request_spacing_seconds=5, requests_per_batch=60, recheck_days=30)
BOUNDS = dict(albums_per_batch=(1,100),wait_min_minutes=(1,1440),wait_max_minutes=(1,1440),request_spacing_seconds=(1,300),requests_per_batch=(1,1000),recheck_days=(1,365))
DURATIONS = (3600,28800,86400,604800,2592000)


def discovery_settings(db, batch=None):
    if batch and batch['settings_json']:
        return dict(DEFAULTS, **json.loads(batch['settings_json']))
    row = db.execute("SELECT value_json FROM preferences WHERE name='discovery'").fetchone()
    return dict(DEFAULTS, **json.loads(row[0])) if row else dict(DEFAULTS)


class SettingsStore:
    def __init__(self, service, path=None, initial_config=None):
        self.service, self.path = service, Path(path) if path else None
        self.initial_config = dict(initial_config or {})

    def discovery(self):
        with self.service.connect() as db:
            return discovery_settings(db)

    def _save(self, name, value):
        with self.service.connect() as db:
            db.execute('INSERT OR REPLACE INTO preferences VALUES(?,?)', (name,json.dumps(value)))

    def save_discovery(self, values):
        result = {}
        for key,(low,high) in BOUNDS.items():
            value = values.get(key)
            if isinstance(value,bool) or not str(value).isdigit() or not low <= int(value) <= high:
                raise ValueError(f'{key.replace("_", " ")} must be between {low} and {high}')
            result[key] = int(value)
        if result['wait_min_minutes'] > result['wait_max_minutes']:
            raise ValueError('Minimum batch wait must not exceed maximum wait')
        self._save('discovery',result)
        return result

    def login_duration(self):
        with self.service.connect() as db:
            row=db.execute("SELECT value_json FROM preferences WHERE name='login_duration'").fetchone()
        return json.loads(row[0]) if row else 3600

    def save_login_duration(self, value):
        if str(value) not in {str(v) for v in DURATIONS}:
            raise ValueError('Choose a supported login duration')
        self._save('login_duration',int(value))

    def config(self):
        result=dict(self.initial_config)
        if self.path and (self.path.exists() or self.path.is_symlink()):
            info=self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ValueError('Connection settings must be an owner-only regular file')
            result.update(json.loads(self.path.read_text()))
        return result

    def save_config(self, values):
        if self.path is None:
            raise ValueError('Connection configuration is unavailable')
        # Refuse unexpected existing entries, including dangling links.
        self.config()
        temporary=None
        try:
            fd,temporary=tempfile.mkstemp(prefix='.connections-',dir=self.path.parent)
            with os.fdopen(fd,'w') as handle:
                os.fchmod(handle.fileno(),0o600)
                json.dump(values,handle);handle.flush();os.fsync(handle.fileno())
            os.replace(temporary,self.path);temporary=None
            try:
                directory=os.open(self.path.parent,os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError:
                pass
        finally:
            if temporary:
                Path(temporary).unlink(missing_ok=True)
