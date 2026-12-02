"""One host publication mutex shared by the job publisher and manual activation."""
import fcntl
import json
import os
from pathlib import Path
import stat
import time


def acquire(root, inherited_fd=None, *, guard=None, timeout=None):
    path = Path(root) / 'publication.lock'
    if inherited_fd is None:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    else:
        descriptor = os.dup(inherited_fd)
        actual = os.fstat(descriptor)
        expected = path.lstat()
        if not stat.S_ISREG(actual.st_mode) or (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
            os.close(descriptor)
            raise ValueError('inherited publication lock is not this deployment lock')
    try:
        if guard is None and timeout is None:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        else:
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                if guard: guard()
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError('publication mutex deadline exceeded')
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.05)
    except BaseException:
        os.close(descriptor)
        raise
    return os.fdopen(descriptor, 'r+b', buffering=0)


def current_release(root, channel):
    root = Path(root).resolve()
    if channel not in ['current', 'preview', 'rehearsal']:
        raise ValueError('unknown publication channel')
    link = root / channel
    if not link.is_symlink():
        raise ValueError('publication channel is not a release symlink')
    target = link.resolve(strict=True)
    if target.parent != root / 'releases':
        raise ValueError('publication channel escapes immutable releases')
    return target


def require_expected(root, channel, expected):
    actual = current_release(root, channel)
    if expected is not None and actual.name != expected:
        raise ValueError('active release changed; refusing stale publication')
    return actual


def publication_guard(root, channel, candidate, expected, allow_removal=False):
    """Prevent serialized stale app candidates from erasing worker publications."""
    root = Path(root)
    configured = (root / 'control-state' / channel / 'config.json').exists()
    if (configured or allow_removal) and expected is None:
        raise ValueError('expected-current is required for a configured crawl channel or explicit rollback')
    previous = require_expected(root, channel, expected)
    old = json.loads((previous / 'data/repositories.json').read_bytes())
    new = json.loads((Path(candidate) / 'data/repositories.json').read_bytes())
    entries = {entry['key']: entry for entry in new['repositories']}
    if new['defaultRepositoryKey'] != old['defaultRepositoryKey']:
        raise ValueError('publication cannot retarget the default repository')
    for entry in old['repositories']:
        replacement = entries.get(entry['key'])
        if replacement is None:
            if allow_removal: continue
            raise ValueError('publication would remove an already registered repository')
        if (any(replacement.get(field) != entry.get(field) for field in ['repository','canonicalBasePath','apiBasePath','storagePrefix'])
                or not set(entry.get('aliases', [])).issubset(replacement.get('aliases', []))):
            raise ValueError('publication would retarget an already registered namespace')
    return previous
