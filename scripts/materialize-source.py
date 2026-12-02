#!/usr/bin/env python3
"""Copy only regular Git blobs into a fresh source root; never extract links/tar.

The exact original ls-tree inventory is retained for native exclusion accounting.
No checkout filters, hooks, repository programs, submodules or LFS are executed.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess


def tree_entries(payload):
    if payload and not payload.endswith(b'\0'):
        raise ValueError('Git inventory is not NUL terminated')
    seen = set()
    for row in payload.split(b'\0'):
        if not row:
            continue
        metadata, separator, raw = row.partition(b'\t')
        match = re.fullmatch(rb'(100644|100755|120000|160000) (blob|commit) ([0-9a-f]{40}|[0-9a-f]{64})', metadata)
        if not separator or not match:
            raise ValueError('unsupported Git tree entry')
        mode, kind, oid = (value.decode('ascii') for value in match.groups())
        if (mode == '160000') != (kind == 'commit'):
            raise ValueError('Git tree mode/object mismatch')
        path = raw.decode('utf-8', errors='strict')
        parts = path.split('/')
        if (not path or path in seen or any(part in ['', '.', '..'] or part.lower() == '.git' for part in parts)
                or any(ord(c) < 32 or ord(c) == 127 for c in path) or '\\' in path):
            raise ValueError('unsafe or duplicate Git source path')
        if any(len(part.encode()) > 255 for part in parts):
            raise ValueError('Git source component exceeds rooted reader bound')
        seen.add(path)
        yield mode, oid, path


def materialize(checkout, inventory, destination, *, git='/usr/bin/git', max_files=100000, max_bytes=1073741824):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink() or any(destination.iterdir()):
        raise ValueError('source destination must be a fresh empty directory')
    entries = list(tree_entries(Path(inventory).read_bytes()))
    if len(entries) > max_files:
        raise ValueError('Git file inventory exceeds configured bound')
    environment = {key: os.environ[key] for key in ['PATH', 'TMPDIR', 'SYSTEMROOT'] if key in os.environ}
    environment.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1')
    command = [git, '-c', 'protocol.file.allow=never', '-c', 'protocol.ext.allow=never', '-C', str(checkout), 'cat-file', '--batch']
    total = 0
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment)
    try:
        for mode, oid, path in entries:
            if mode not in ['100644', '100755']:
                continue
            child.stdin.write(oid.encode() + b'\n'); child.stdin.flush()
            fields = child.stdout.readline(256).rstrip(b'\n').split(b' ')
            if len(fields) != 3 or fields[:2] != [oid.encode(), b'blob'] or not fields[2].isdigit():
                raise ValueError('Git blob response differs from pinned tree')
            length = int(fields[2]); total += length
            if total > max_bytes:
                raise ValueError('Git source bytes exceed configured bound')
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.new('sha1' if len(oid) == 40 else 'sha256')
            digest.update(b'blob ' + str(length).encode() + b'\0')
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
            with os.fdopen(descriptor, 'wb') as output:
                remaining = length
                while remaining:
                    chunk = child.stdout.read(min(1048576, remaining))
                    if not chunk:
                        raise ValueError('Git blob body truncated')
                    digest.update(chunk); output.write(chunk); remaining -= len(chunk)
            if child.stdout.read(1) != b'\n' or digest.hexdigest() != oid:
                raise ValueError('Git blob object identity differs from pinned tree')
        child.stdin.close()
        if child.wait(timeout=10) != 0:
            raise ValueError('Git blob reader failed')
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
        for stream in [child.stdin, child.stdout]:
            if not stream.closed:
                stream.close()
    return {'entries': len(entries), 'regularFiles': sum(mode in ['100644', '100755'] for mode, _, _ in entries), 'bytes': total}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('checkout'); parser.add_argument('inventory'); parser.add_argument('destination')
    args = parser.parse_args()
    materialize(args.checkout, args.inventory, args.destination)
