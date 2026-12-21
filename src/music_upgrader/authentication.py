"""Owner-changeable admin hash; bootstrap credentials remain read-only."""
import os
from pathlib import Path
import stat
import tempfile
import threading
from werkzeug.security import check_password_hash, generate_password_hash


class PasswordError(ValueError):
    pass


def _valid_hash(value):
    parts = value.split('$')
    if len(parts) != 3 or parts[0].split(':')[0] not in ('scrypt', 'pbkdf2') or not parts[1] or not parts[2]:
        return False
    try:
        check_password_hash(value, '')
    except (ValueError, TypeError):
        return False
    return True


class PasswordStore:
    def __init__(self, path, initial_hash):
        self.path = Path(path)
        self._lock = threading.RLock()
        value = initial_hash
        if self.path.exists() or self.path.is_symlink():
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise PasswordError('Admin password file must be a regular owner-only file')
            value = self.path.read_text().strip()
        if not isinstance(value, str) or not _valid_hash(value):
            raise PasswordError('Admin password hash is invalid')
        self._hash = value

    @property
    def current_hash(self):
        with self._lock:
            return self._hash

    def change(self, current_password, new_password, confirmation):
        with self._lock:
            if not isinstance(current_password, str) or not check_password_hash(self._hash, current_password):
                raise PasswordError('Current password is incorrect')
            if not isinstance(new_password, str) or not 8 <= len(new_password) <= 1024:
                raise PasswordError('New password must contain between 8 and 1024 characters')
            if new_password != confirmation:
                raise PasswordError('New passwords do not match')
            value = generate_password_hash(new_password)
            temporary = None
            try:
                fd, temporary = tempfile.mkstemp(prefix='.admin-password-', dir=self.path.parent)
                with os.fdopen(fd, 'w') as handle:
                    os.fchmod(handle.fileno(), 0o600)
                    handle.write(value + '\n')
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                temporary = None
                # The rename is the commit point. Directory sync is best effort on
                # filesystems that do not support it; the hash is already replaced.
                self._hash = value
                try:
                    directory = os.open(self.path.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                except OSError:
                    pass
            except OSError:
                raise PasswordError('Could not save the password; please try again') from None
            finally:
                if temporary is not None:
                    Path(temporary).unlink(missing_ok=True)


class SessionStore:
    """Persist token digests and absolute expirations, never raw tokens."""
    def __init__(self, service):
        self.service = service

    @staticmethod
    def digest(token):
        import hashlib
        return hashlib.sha256(token.encode()).hexdigest()

    def prune(self, instant):
        with self.service.connect() as db:
            db.execute('DELETE FROM browser_sessions WHERE expires_at<=?', (instant,))

    def __len__(self):
        with self.service.connect() as db:
            return db.execute('SELECT COUNT(*) FROM browser_sessions').fetchone()[0]

    def get(self, token):
        import json
        if not token:
            return None
        with self.service.connect() as db:
            row = db.execute('SELECT data_json FROM browser_sessions WHERE token_hash=?', (self.digest(token),)).fetchone()
        return json.loads(row[0]) if row else None

    def __setitem__(self, token, item):
        import json
        with self.service.connect() as db:
            db.execute('INSERT OR REPLACE INTO browser_sessions VALUES(?,?,?)', (self.digest(token), json.dumps(item), item['expires']))

    def save_existing(self, token, item):
        import json
        with self.service.connect() as db:
            db.execute('UPDATE browser_sessions SET data_json=? WHERE token_hash=?', (json.dumps(item), self.digest(token)))

    def pop(self, token, default=None):
        if token:
            with self.service.connect() as db:
                db.execute('DELETE FROM browser_sessions WHERE token_hash=?', (self.digest(token),))
        return default

    def clear(self):
        with self.service.connect() as db:
            db.execute('DELETE FROM browser_sessions')
