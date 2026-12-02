#!/usr/bin/env python3
"""Independent negative publication cases for mixed or incomplete pyramid releases."""
import argparse
import hashlib
import importlib.util
import json
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location('release_validation', Path(__file__).with_name('validate-release.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
parser = argparse.ArgumentParser()
parser.add_argument('--output')
args = parser.parse_args()
results = []

with tempfile.TemporaryDirectory(prefix='code-crawl-publication-test-') as temp:
    root = Path(temp)
    for directory in ['bin', 'web/dist', 'data/architecture/scopes', 'source']:
        (root / directory).mkdir(parents=True)
    (root / 'bin/code-crawl-service').write_bytes(b'fixture')
    (root / 'bin/code-crawl-service').chmod(0o755)
    (root / 'web/dist/index.html').write_text('<title>Code Crawl</title>')
    source = b'first\nsecond\n'
    sha = hashlib.sha256(source).hexdigest()
    (root / 'source/README.md').write_bytes(source)
    (root / 'data/meta.json').write_text(json.dumps({'repo': 'finiteloop/truss', 'commit': 'fixture-a'}))
    (root / 'data/source-allowlist.txt').write_text('README.md\n')
    snapshot = (json.dumps({'kind': 'file', 'path': 'README.md', 'sha256': sha}) + '\n' +
                '{"kind":"summary","complete":true}\n').encode()
    (root / 'data/snapshot.ndjson').write_bytes(snapshot)
    snapshot_sha = hashlib.sha256(snapshot).hexdigest()
    key = 'repo:truss'.encode().hex()
    file_key = 'file:README.md'.encode().hex()
    index = {'schema': 'code-crawl-hierarchy-v1', 'snapshotSha256': snapshot_sha, 'rootKey': key, 'lookup': []}
    scope = {'schema': 'code-crawl-scope-v1', 'snapshotSha256': snapshot_sha,
             'node': {'id': 'repo:truss', 'key': key, 'parentKey': None}, 'children': [{'key': file_key}]}
    file_scope = {'schema': 'code-crawl-scope-v1', 'snapshotSha256': snapshot_sha,
                  'node': {'id': 'file:README.md', 'key': file_key, 'parentKey': key}, 'children': []}
    catalog = {'schema': 'code-crawl-architecture-catalog-v1', 'sourceCommit': 'fixture-a',
               'entryScopeKey': key, 'evidence': [{'path': 'README.md', 'line': 1,
                                                'sha256': sha, 'excerpt': 'first'}]}
    index_path = root / 'data/architecture/index.json'
    catalog_path = root / 'data/architecture/catalog.json'
    scope_file = module.scope_path(root / 'data/architecture/scopes', key)
    file_scope_path = module.scope_path(root / 'data/architecture/scopes', file_key)

    def restore():
        index_path.write_text(json.dumps(index))
        catalog_path.write_text(json.dumps(catalog))
        scope_file.write_text(json.dumps(scope))
        file_scope_path.write_text(json.dumps(file_scope))
        (root / 'source/README.md').write_bytes(source)

    def rejects(name, mutate):
        restore()
        mutate()
        try:
            module.validate(root, True)
        except (ValueError, FileNotFoundError) as error:
            results.append({'name': name, 'passed': True, 'rejection': str(error)})
        else:
            raise AssertionError('unsafe release accepted: ' + name)

    restore()
    good = module.validate(root, True)
    assert good['pyramid'] is True and good['scopes'] == 2
    results.append({'name': 'complete matching immutable release', 'passed': True})
    rejects('cross-snapshot scope', lambda: scope_file.write_text(json.dumps(dict(scope, snapshotSha256='0' * 64))))
    rejects('cross-snapshot manifest', lambda: index_path.write_text(json.dumps(dict(index, snapshotSha256='0' * 64))))
    rejects('cross-commit catalog', lambda: catalog_path.write_text(json.dumps(dict(catalog, sourceCommit='fixture-b'))))
    rejects('missing referenced scope', lambda: scope_file.write_text(json.dumps(dict(scope, children=[{'key': 'deadbeef'}]))))
    rejects('changed exact source bytes', lambda: (root / 'source/README.md').write_bytes(b'changed\n'))
    rejects('incorrect source excerpt', lambda: catalog_path.write_text(json.dumps(dict(catalog, evidence=[{'path': 'README.md', 'line': 1, 'sha256': sha, 'excerpt': 'wrong'}]))))
    rejects('catalog scope outside release', lambda: catalog_path.write_text(json.dumps(dict(catalog, entryScopeKey='deadbeef'))))
    rejects('missing structured catalog', lambda: catalog_path.unlink())

report = {'passed': len(results), 'results': results}
if args.output:
    Path(args.output).write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
