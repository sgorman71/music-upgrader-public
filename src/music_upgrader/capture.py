"""Private artifact capture. Filesystem quota enforcement is a deployment gate."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

BUDGET_BYTES = 20 * 1024 ** 3

def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

def audio_fingerprint(path):
    """Hash FLAC audio frames, excluding metadata blocks changed by taggers."""
    with open(path, 'rb') as stream:
        if stream.read(4) != b'fLaC':
            return None
        while True:
            header = stream.read(4)
            if len(header) != 4:
                return None
            length = int.from_bytes(header[1:], 'big')
            if len(stream.read(length)) != length:
                return None
            if header[0] & 128:
                break
        checksum = hashlib.sha256()
        size = 0
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            size += len(block)
            checksum.update(block)
        return checksum.hexdigest() if size else None


def inventory(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('unsafe root')
    result = []
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('links prohibited')
        if path.is_file():
            result.append(path)
        elif not path.is_dir():
            raise ValueError('special file prohibited')
    return result

def storage_usage(roots):
    return sum(p.stat().st_size for root in roots for p in inventory(root))

def reserve_capture(roots, required_bytes, budget=BUDGET_BYTES):
    if required_bytes < 0 or storage_usage(roots) + required_bytes > budget:
        raise ValueError('candidate budget insufficient')

def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def source_fingerprint(observed):
    """Detect source changes without treating read-driven access time as a write."""
    return (observed.st_dev, observed.st_ino, observed.st_mode, observed.st_nlink,
            observed.st_uid, observed.st_gid, observed.st_size,
            observed.st_mtime_ns, observed.st_ctime_ns)

def capture_workspace(workspace, artifacts, attempt_id, *, writer_complete=False, budget_roots=None):
    if not writer_complete:
        raise ValueError('writer completion required')
    if Path(workspace).is_symlink():
        raise ValueError('unsafe workspace')
    workspace, artifacts = Path(workspace).resolve(), Path(artifacts)
    if artifacts.is_symlink() or not artifacts.is_dir():
        raise ValueError('unsafe artifact root')
    if artifacts.resolve().is_relative_to(workspace) or workspace.is_relative_to(artifacts.resolve()):
        raise ValueError('artifact root overlaps workspace')
    files = inventory(workspace)
    if not files:
        raise ValueError('empty workspace')
    roots = budget_roots if budget_roots is not None else [workspace, artifacts]
    reserve_capture(roots, sum(p.stat().st_size for p in files) + 65536)
    artifact_id = str(uuid.uuid4())
    partial = artifacts / (artifact_id + '.partial')
    partial.mkdir()
    rows = []
    for source in files:
        before = source.stat()
        relative = source.relative_to(workspace).as_posix()
        destination = partial / 'audio' / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        source_hash = digest(source)
        if digest(destination) != source_hash or source_fingerprint(source.stat()) != source_fingerprint(before):
            raise ValueError('source changed or copy mismatch')
        with destination.open('rb') as stream:
            os.fsync(stream.fileno())
        rows.append({'path': relative, 'size_bytes': before.st_size, 'sha256': source_hash})
    manifest = {'version': 1, 'artifact_id': artifact_id, 'attempt_id': attempt_id, 'files': rows}
    encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    with (partial / 'manifest.json').open('xb') as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    for directory in sorted((p for p in partial.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        sync_directory(directory)
    sync_directory(partial)
    final = artifacts / artifact_id
    partial.rename(final)
    sync_directory(artifacts)
    return {'path': str(final), 'manifest_hash': hashlib.sha256(encoded).hexdigest(), 'manifest': manifest}

def cleanup_workspace(workspace, artifact, *, writer_complete=False, durable_recorded=False):
    if not writer_complete or not durable_recorded:
        raise ValueError('cleanup preconditions missing')
    workspace = Path(workspace)
    sealed = Path(artifact['path'])
    if digest(sealed / 'manifest.json') != artifact['manifest_hash']:
        raise ValueError('manifest changed')
    manifest = verify_artifact(artifact)
    for row in manifest['files']:
        relative = Path(row['path'])
        if relative.is_absolute() or '..' in relative.parts or not relative.parts:
            raise ValueError('unsafe manifest path')
    files = inventory(workspace)
    expected = {row['path']: row for row in manifest['files']}
    if {p.relative_to(workspace).as_posix() for p in files} != set(expected):
        raise ValueError('workspace changed')
    for path in files:
        row = expected[path.relative_to(workspace).as_posix()]
        if digest(path) != row['sha256'] or digest(sealed / 'audio' / row['path']) != row['sha256']:
            raise ValueError('integrity uncertain')
    for path in files:
        path.unlink()
    for directory in sorted((p for p in workspace.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        directory.rmdir()
    sync_directory(workspace)


def verify_artifact(artifact, *, attempt_id=None):
    """Validate the complete sealed tree against its canonical manifest."""
    sealed = Path(artifact['path'])
    files = inventory(sealed)
    encoded = (sealed / 'manifest.json').read_bytes()
    if hashlib.sha256(encoded).hexdigest() != artifact['manifest_hash']:
        raise ValueError('manifest changed')
    manifest = json.loads(encoded)
    if manifest.get('version') not in (1, 2) or manifest.get('artifact_id') != sealed.name:
        raise ValueError('artifact identity mismatch')
    if attempt_id is not None and manifest.get('attempt_id') != attempt_id:
        raise ValueError('attempt identity mismatch')
    expected = {'manifest.json'}
    for row in manifest['files']:
        relative = Path(row['path'])
        if relative.is_absolute() or '..' in relative.parts or not relative.parts:
            raise ValueError('unsafe manifest path')
        if manifest.get('version') == 2:
            continue
        name = 'audio/' + relative.as_posix()
        if name in expected:
            raise ValueError('duplicate manifest path')
        expected.add(name)
        audio = sealed / name
        if audio.stat().st_size != row['size_bytes'] or digest(audio) != row['sha256']:
            raise ValueError('artifact integrity mismatch')
    if {path.relative_to(sealed).as_posix() for path in files} != expected:
        raise ValueError('artifact inventory mismatch')
    return manifest


def observe_workspace(workspace, artifacts, attempt_id, **kwargs):
    """Record staged-file evidence without copying or deleting audio."""
    workspace = Path(workspace).resolve()
    rows = []
    for path in inventory(workspace):
        before = source_fingerprint(path.stat())
        checksum = digest(path)
        if source_fingerprint(path.stat()) != before:
            raise ValueError('staged file changed during observation')
        audio_hash = audio_fingerprint(path) if path.suffix.lower() == '.flac' else None
        if source_fingerprint(path.stat()) != before:
            raise ValueError('staged file changed during observation')
        row = {'path': path.relative_to(workspace).as_posix(), 'size_bytes': path.stat().st_size, 'sha256': checksum}
        if audio_hash:
            row['audio_sha256'] = audio_hash
        rows.append(row)
    identifier = str(uuid.uuid4())
    manifest = {'version': 2, 'artifact_id': identifier, 'attempt_id': attempt_id,
                'source_root': str(workspace), 'files': rows}
    encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    destination = Path(artifacts) / identifier
    destination.mkdir()
    (destination / 'manifest.json').write_bytes(encoded)
    return {'path': str(destination), 'manifest_hash': hashlib.sha256(encoded).hexdigest(), 'manifest': manifest}


def staged_evidence_status(manifest):
    """Report availability separately from the integrity of the saved observation."""
    if manifest.get('version') != 2:
        return 'retained artifact'
    root = Path(manifest['source_root'])
    for entry in manifest['files']:
        path = root / entry['path']
        if not path.is_file():
            return 'unavailable'
        if path.stat().st_size != entry['size_bytes']:
            return 'changed'
    return 'available (hashes recorded at verification)'
