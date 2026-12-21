"""Provision local prototype credentials without printing secret values."""
import argparse
import getpass
import os
from pathlib import Path
import secrets
from werkzeug.security import generate_password_hash

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("directory", type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
destination = args.directory.expanduser().resolve()
if destination == root or root in destination.parents:
    parser.error("secret directory must be outside the repository")
password = getpass.getpass("Dedicated admin password: ")
if len(password) < 16:
    parser.error("use at least 16 characters")
if password != getpass.getpass("Confirm password: "):
    parser.error("passwords do not match")
destination.mkdir(mode=0o700, parents=True, exist_ok=True)
if destination.is_symlink() or destination.stat().st_mode & 0o077:
    parser.error("directory must have owner-only permissions")
values = {
    "admin-password-hash": generate_password_hash(password),
    "cli-token": secrets.token_urlsafe(48),
    "session-secret": secrets.token_urlsafe(48),
}
for name in values:
    if (destination / name).exists():
        parser.error("credential files already exist; refusing overwrite")
for name, value in values.items():
    fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(value + "\n")
print("Created three owner-only credential files.")
