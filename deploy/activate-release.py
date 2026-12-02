#!/usr/bin/env python3
"""Validate and atomically select a local immutable release; the reader watches it."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.publication_lock import acquire, current_release, require_expected


def select(root, release):
    pending = root/('.current-'+str(os.getpid()))
    pending.symlink_to(Path('releases')/release)
    pending.replace(root/'current')
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(descriptor)
    finally: os.close(descriptor)


def ready(candidate, port, timeout=30):
    expected = (candidate/'data/repositories.json').read_bytes()
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/repositories', timeout=2) as reply:
                if reply.read(len(expected)+1) == expected: return
        except OSError: pass
        time.sleep(0.2)
    raise TimeoutError('The selected local reader did not acknowledge the exact collection.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('release')
    parser.add_argument('--deploy-root', required=True, type=Path)
    parser.add_argument('--expected-current', required=True)
    parser.add_argument('--port', type=int, default=4060)
    parser.add_argument('--lock-fd', type=int)
    parser.add_argument('--require-routes', action='store_true')
    parser.add_argument('--require-collection', action='store_true')
    parser.add_argument('--rollback-allow-repository-removal', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,100}', args.release): parser.error('Invalid release name.')
    root = args.deploy_root.resolve()
    with acquire(root, args.lock_fd):
        previous = require_expected(root, 'current', args.expected_current)
        candidate = root/'releases'/args.release
        if candidate.is_symlink() or candidate.resolve().parent != root/'releases':
            raise ValueError('Release must be a contained directory.')
        spec = importlib.util.spec_from_file_location('collection', Path(__file__).with_name('build-collection.py'))
        collection = importlib.util.module_from_spec(spec); spec.loader.exec_module(collection)
        collection.validate(candidate)
        old = {entry['repository'] for entry in json.loads((previous/'data/repositories.json').read_bytes())['repositories']}
        new = {entry['repository'] for entry in json.loads((candidate/'data/repositories.json').read_bytes())['repositories']}
        if not args.rollback_allow_repository_removal and not old.issubset(new):
            raise ValueError('Activation would remove an existing repository.')
        select(root, args.release)
        try: ready(candidate, args.port)
        except BaseException:
            select(root, previous.name); ready(previous, args.port); raise
        print(json.dumps({'release': args.release, 'previous': previous.name, 'ready': True}))


if __name__ == '__main__': main()
