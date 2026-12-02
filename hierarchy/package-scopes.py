#!/usr/bin/env python3
"""Route native projector records to immutable lazy-scope files.

This is publication plumbing only: all grouping, membership, keys, aggregation,
counts and source evidence are computed by the Truss executable. No hierarchy is
constructed or repaired here. An incomplete stream is never published.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile


def write_scope(root_fd, key, payload):
    if not key or len(key) > 2048 or len(key) % 2 or any(c not in '0123456789abcdef' for c in key):
        raise ValueError('native scope key is not bounded lowercase UTF-8 hex')
    parts = [key[i:i + 240] for i in range(0, len(key), 240)]
    directory = os.dup(root_fd)
    try:
        for component in parts[:-1]:
            try:
                os.mkdir(component, mode=0o755, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(parts[-1] + '.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=directory)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(payload)
    finally:
        os.close(directory)


def publish(stream, destination):
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = Path(tempfile.mkdtemp(prefix=destination.name + '.pending-', dir=destination.parent))
    scopes = pending / 'scopes'
    scopes.mkdir()
    count = 0
    manifest = None
    completed = False
    keys = set()
    digest = hashlib.sha256()
    root_fd = os.open(scopes, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with stream.open('rb') as records:
            for line in records:
                digest.update(line)
                record = json.loads(line)
                if completed:
                    raise ValueError('record after native completion marker')
                if record.get('kind') == 'manifest':
                    if manifest is not None or count:
                        raise ValueError('duplicate or misplaced native manifest')
                    manifest = record['manifest']
                elif record.get('kind') == 'scope':
                    if manifest is None:
                        raise ValueError('scope precedes native manifest')
                    scope = record['scope']
                    key = record['key']
                    if key != scope['node']['id'].encode('utf-8').hex() or key != scope['node']['key']:
                        raise ValueError('native canonical scope key mismatch')
                    if key in keys:
                        raise ValueError('duplicate canonical scope')
                    if scope['snapshotSha256'] != manifest['snapshotSha256']:
                        raise ValueError('mixed snapshot evidence')
                    keys.add(key)
                    write_scope(root_fd, key, (json.dumps(scope, ensure_ascii=False, separators=(',', ':')) + '\n').encode())
                    count += 1
                elif record.get('kind') == 'complete':
                    if manifest is None or record.get('scopes') != count or manifest['summary']['nodes'] != count:
                        raise ValueError('native completion count mismatch')
                    completed = True
                else:
                    raise ValueError('unexpected native record')
        if not completed:
            raise ValueError('incomplete native projection; refusing publication')
        if manifest['rootKey'] not in keys:
            raise ValueError('native root scope missing')
        (pending / 'index.json').write_text(json.dumps(manifest, ensure_ascii=False, separators=(',', ':')) + '\n')
        receipt = {'schema': 'code-crawl-hierarchy-publication-v1', 'engine': 'truss-native', 'snapshotSha256': manifest['snapshotSha256'], 'nativeStreamSha256': digest.hexdigest(), 'scopes': count, 'scopeKeyShardingCharacters': 240}
        (pending / 'publication.json').write_text(json.dumps(receipt, indent=2) + '\n')
        if destination.exists():
            raise FileExistsError(f'{destination} already exists; choose a fresh immutable destination')
        os.rename(pending, destination)
        print(json.dumps(receipt))
    finally:
        os.close(root_fd)
        if pending.exists():
            shutil.rmtree(pending)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stream', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    publish(args.stream, args.destination)
