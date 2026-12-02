#!/usr/bin/env python3
"""Publication gate for the immutable public Truss bundle, never request logic."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


def digest(path):
    # Stream hashes without loading large source files into memory.
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def public_provenance(root, required=False):
    """Host-produced anonymous acquisition receipts approve exact extra cohorts."""
    root = Path(root)
    path = root / 'publication/public-github-repositories.json'
    if not path.exists():
        if required:
            raise ValueError('missing durable public GitHub provenance')
        return set()
    if path.is_symlink():
        raise ValueError('public provenance must be a regular publication artifact')
    document = json.loads(path.read_bytes())
    if document.get('schema') != 'code-crawl-public-github-provenance-v1' or not isinstance(document.get('repositories'), list):
        raise ValueError('unsupported public GitHub provenance')
    index = json.loads((root / 'data/repositories.json').read_bytes())
    expected = {entry['repository']: entry for entry in index['repositories'] if entry['repository'] != 'finiteloop/truss'}
    approved = set()
    for record in document['repositories']:
        repository = record.get('repository')
        entry = expected.get(repository)
        if (entry is None or repository in approved or record.get('visibility') != 'public'
                or record.get('acquisition') != 'anonymous-github-https'
                or not isinstance(record.get('githubId'), int) or isinstance(record['githubId'], bool) or record['githubId'] <= 0
                or not isinstance(record.get('checkedAt'), int) or record['checkedAt'] <= 0
                or not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', str(record.get('sourceCommit')))
                or record.get('sourceCommit') != entry['sourceCommit']
                or record.get('snapshotSha256') != entry['snapshotSha256']):
            raise ValueError('public provenance differs from registered source cohort')
        approved.add(repository)
    if approved != set(expected):
        raise ValueError('registered public repository lacks exact acquisition provenance')
    return approved


def scope_path(root, key):
    if not isinstance(key, str) or not re.fullmatch(r'(?:[0-9a-f]{2}){1,1024}', key):
        raise ValueError('noncanonical scope key')
    parts = [key[i:i + 240] for i in range(0, len(key), 240)]
    return root.joinpath(*parts[:-1], parts[-1] + '.json')


def validate_catalog_shape(catalog):
    """Finite reader contract: arrays/records dereferenced by the atlas renderer."""
    def record(value, where):
        if not isinstance(value, dict): raise ValueError(where + ' must be an object')
    def texts(value, fields, where):
        record(value, where)
        for field in fields:
            if not isinstance(value.get(field), str): raise ValueError(where + '.' + field + ' must be text')
    def array(value, field, where, optional=False, objects=False):
        if optional and field not in value: return []
        rows = value.get(field)
        if not isinstance(rows, list): raise ValueError(where + '.' + field + ' must be an array')
        for item in rows:
            if not isinstance(item, dict if objects else str): raise ValueError(where + '.' + field + ' has an invalid item')
        return rows
    record(catalog, 'catalog')
    purpose = catalog.get('purpose'); texts(purpose, ['title', 'summary'], 'catalog.purpose')
    for name in ['outcomes', 'evidenceIds']: array(purpose, name, 'catalog.purpose', optional=True)
    for item in array(catalog, 'observations', 'catalog', objects=True):
        texts(item, ['id', 'title', 'summary', 'classification', 'status'], 'observation')
        for name in ['evidenceIds', 'anchorFiles']: array(item, name, 'observation')
        array(item, 'scopeIds', 'observation', optional=True)
    for item in array(catalog, 'flows', 'catalog', objects=True):
        texts(item, ['id', 'label', 'summary', 'status'], 'flow')
        for step in array(item, 'steps', 'flow', objects=True):
            texts(step, ['id', 'label'], 'flow step'); array(step, 'evidenceIds', 'flow step', optional=True)
        for edge in array(item, 'edges', 'flow', objects=True): texts(edge, ['from', 'to'], 'flow edge')
        for name in ['anchorFiles', 'scopeIds']: array(item, name, 'flow', optional=True)
    for item in array(catalog, 'guarantees', 'catalog', objects=True):
        texts(item, ['id', 'label', 'property', 'status', 'scope'], 'guarantee')
        for name in ['premises', 'evidenceIds']: array(item, name, 'guarantee')
        for name in ['unsupportedOrUnknown', 'anchorFiles', 'scopeIds']: array(item, name, 'guarantee', optional=True)
    for item in array(catalog, 'evidence', 'catalog', objects=True): texts(item, ['id', 'kind', 'status'], 'evidence')
    for item in array(catalog, 'areas', 'catalog', optional=True, objects=True):
        texts(item, ['id', 'key', 'label', 'summary'], 'area')
        for name in ['anchorFiles', 'evidenceIds']: array(item, name, 'area')
    for item in array(catalog, 'drillPaths', 'catalog', optional=True, objects=True):
        texts(item, ['id', 'title', 'summary'], 'drill path')
        for stage in array(item, 'stages', 'drill path', objects=True):
            texts(stage, ['label'], 'drill stage'); array(stage, 'evidenceIds', 'drill stage', optional=True)
    for item in array(catalog, 'changeImpact', 'catalog', optional=True, objects=True):
        texts(item, ['id', 'title', 'summary', 'entryScopeId'], 'change plan')
        for name in ['evidenceIds', 'recommendedChecks']: array(item, name, 'change plan')
        array(item, 'reviewSources', 'change plan', objects=True)
        for name in ['anchorFiles', 'scopeIds']: array(item, name, 'change plan', optional=True)


def validate_ready_repository(root, entry):
    """Library entries advertise an available atlas, never a raw crawl draft."""
    key = entry.get('key')
    repository = entry.get('repository')
    if not isinstance(repository, str) or key != repository.lower().encode().hex():
        raise ValueError('collection repository key differs from identity')
    prefix = entry.get('storagePrefix')
    if prefix not in ['', 'repositories/' + key]:
        raise ValueError('collection has unsafe repository storage')
    cohort = root if not prefix else root / prefix
    architecture = cohort / 'data/architecture'
    if not all((architecture / name).is_file() for name in ['index.json', 'catalog.json']) or not (architecture / 'scopes').is_dir():
        raise ValueError('registered repository has no qualified architecture: ' + repository)
    index = json.loads((architecture / 'index.json').read_bytes())
    catalog = json.loads((architecture / 'catalog.json').read_bytes())
    validate_catalog_shape(catalog)
    if (index.get('schema') != 'code-crawl-hierarchy-v1' or index.get('snapshotSha256') != entry.get('snapshotSha256')
            or index.get('rootKey') != entry.get('rootScopeKey')):
        raise ValueError('registered repository hierarchy identity differs: ' + repository)
    root_scope = scope_path(architecture / 'scopes', entry.get('rootScopeKey'))
    if not root_scope.is_file():
        raise ValueError('registered repository root scope missing: ' + repository)
    root_node = json.loads(root_scope.read_bytes()).get('node', {})
    if (index.get('rootId') != root_node.get('id') or not str(root_node.get('id', '')).startswith('repo:')
            or root_node.get('key') != entry.get('rootScopeKey') or root_node.get('parentKey') is not None):
        raise ValueError('registered repository root identity differs: ' + repository)
    if catalog.get('schema') != 'code-crawl-architecture-catalog-v1' or catalog.get('sourceCommit') != entry.get('sourceCommit'):
        raise ValueError('registered repository catalog identity differs: ' + repository)
    if catalog.get('snapshotSha256', entry.get('snapshotSha256')) != entry.get('snapshotSha256'):
        raise ValueError('registered repository catalog snapshot differs: ' + repository)
    if catalog.get('sourceRepository', repository) not in [repository, 'https://github.com/' + repository]:
        raise ValueError('registered repository catalog owner differs: ' + repository)
    scope_count = sum(1 for path in (architecture / 'scopes').rglob('*.json'))
    if index.get('summary', {}).get('nodes', scope_count) != scope_count:
        raise ValueError('registered repository scope inventory differs: ' + repository)
    for node in index.get('lookup', []):
        if not scope_path(architecture / 'scopes', node.get('key')).is_file():
            raise ValueError('registered repository hierarchy lookup scope missing: ' + repository)
    inventory = set((cohort / 'data/source-allowlist.txt').read_text().splitlines())
    def catalog_references(value):
        if isinstance(value, dict):
            for field, item in value.items():
                if (field.endswith('ScopeKey') or field in ['scopeKey', 'fileKey']) and item is not None:
                    if not scope_path(architecture / 'scopes', item).is_file():
                        raise ValueError('registered repository catalog scope missing: ' + repository)
                catalog_references(item)
            if 'path' in value and 'sha256' in value:
                name = value['path']
                if name not in inventory or name.startswith('/') or any(part in ['', '.', '..'] for part in name.split('/')):
                    raise ValueError('registered repository catalog source not inventoried: ' + repository)
                source = cohort / 'source' / name
                if digest(source) != value['sha256']:
                    raise ValueError('registered repository catalog source hash differs: ' + repository)
                if 'excerpt' in value and 'line' in value:
                    lines = source.read_text().splitlines(); first, end = value['line'], value.get('endLine', value['line'])
                    if not 1 <= first <= end <= len(lines) or '\n'.join(lines[first - 1:end]) != value['excerpt']:
                        raise ValueError('registered repository catalog excerpt differs: ' + repository)
        elif isinstance(value, list):
            for item in value: catalog_references(item)
    catalog_references(catalog)
    return {'repository': repository, 'rootScopeKey': entry['rootScopeKey'], 'scopes': scope_count,
            'architectureSha256': digest(architecture / 'index.json'), 'catalogSha256': digest(architecture / 'catalog.json')}


def validate(root, require_pyramid=False, require_book=False, require_routes=False, require_collection=False, approved_repositories=None):
    root = Path(root).resolve()
    for name in ['bin/code-crawl-service', 'web/dist/index.html', 'data/meta.json',
                 'data/snapshot.ndjson', 'data/source-allowlist.txt']:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise ValueError('missing regular artifact: ' + name)
    if (root / 'bin/code-crawl-service').stat().st_mode & 0o111 == 0:
        raise ValueError('native HTTP service is not executable')
    if not (root / 'source').is_dir():
        raise ValueError('missing approved source')
    for path in root.rglob('*'):
        if path.is_symlink():
            raise ValueError('release contains a symlink: ' + str(path.relative_to(root)))
    meta = json.loads((root / 'data/meta.json').read_bytes())
    approved = set(['finiteloop/truss', 'https://github.com/finiteloop/truss'] + list(approved_repositories or []))
    approved.update(public_provenance(root))
    if meta.get('repo', meta.get('repository')) not in approved:
        raise ValueError('only the approved public Truss repository can be published')
    snapshot = root / 'data/snapshot.ndjson'
    snapshot_sha = digest(snapshot)
    files = {}
    symbols = set()
    last = None
    with snapshot.open('rb') as stream:
        for line in stream:
            last = json.loads(line)
            if last.get('kind') == 'file':
                if last['path'] in files:
                    raise ValueError('duplicate native file inventory')
                files[last['path']] = last
            elif last.get('kind') == 'symbol':
                symbols.add(last['id'])
    if not last or last.get('kind') != 'summary' or last.get('complete') is not True:
        raise ValueError('incomplete native snapshot')
    allowlist = (root / 'data/source-allowlist.txt').read_text().splitlines()
    served = {name: record for name, record in files.items() if record.get('analysis') != 'excluded'}
    if len(allowlist) != len(set(allowlist)) or set(allowlist) != set(served):
        raise ValueError('source allowlist differs from native regular file inventory')
    for name, record in files.items():
        if name.startswith('/') or any(x in ['', '.', '..'] for x in name.split('/')):
            raise ValueError('unsafe inventory path')
        path = root / 'source' / name
        if record.get('analysis') == 'excluded':
            if (record.get('sha256') is not None or record.get('size') != 0 or record.get('reason') != 'tracked-symlink-or-gitlink'
                    or path.exists() or path.is_symlink()):
                raise ValueError('excluded entry must not materialize source: ' + name)
            continue
        if not isinstance(record.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', record['sha256']):
            raise ValueError('source file missing SHA256: ' + name)
        if not path.is_file() or digest(path) != record['sha256']:
            raise ValueError('source bytes differ from native snapshot: ' + name)
    if {path.relative_to(root / 'source').as_posix() for path in (root / 'source').rglob('*') if path.is_file() or path.is_symlink()} != set(served):
        raise ValueError('unregistered source bytes in release')
    report = {'repo': meta.get('repo'), 'commit': meta.get('commit'), 'sourceFiles': len(files),
              'servedSourceFiles': len(served), 'excludedSourceFiles': len(files) - len(served),
              'snapshotSha256': snapshot_sha, 'pyramid': False}
    architecture = root / 'data/architecture'
    if require_pyramid or architecture.exists():
        index = json.loads((architecture / 'index.json').read_bytes())
        catalog = json.loads((architecture / 'catalog.json').read_bytes())
        if index.get('schema') != 'code-crawl-hierarchy-v1' or index.get('snapshotSha256') != snapshot_sha:
            raise ValueError('hierarchy belongs to a different snapshot')
        if catalog.get('schema') != 'code-crawl-architecture-catalog-v1' or catalog.get('sourceCommit') != meta.get('commit'):
            raise ValueError('catalog belongs to a different source commit')
        scopes = {}
        for path in (architecture / 'scopes').rglob('*.json'):
            scope = json.loads(path.read_bytes())
            node = scope.get('node', {})
            key = node.get('key')
            if scope.get('schema') != 'code-crawl-scope-v1' or scope.get('snapshotSha256') != snapshot_sha:
                raise ValueError('scope belongs to a different snapshot: ' + str(path))
            if key != node.get('id', '').encode().hex() or path != scope_path(architecture / 'scopes', key):
                raise ValueError('scope identity differs from canonical path: ' + str(path))
            if key in scopes:
                raise ValueError('duplicate scope key')
            scopes[key] = scope
        if index.get('rootKey') not in scopes:
            raise ValueError('missing root scope')
        if index.get('summary', {}).get('nodes', len(scopes)) != len(scopes):
            raise ValueError('scope count differs from manifest')
        for canonical_id in ['file:' + name for name in files] + list(symbols):
            if canonical_id.encode().hex() not in scopes:
                raise ValueError('native file or symbol lacks its scope: ' + canonical_id)
        for key, scope in scopes.items():
            node = scope['node']
            if node.get('parentKey') is not None and node['parentKey'] not in scopes:
                raise ValueError('missing parent scope: ' + key)
            for child in scope.get('children', []):
                if child.get('key') not in scopes or scopes[child['key']]['node'].get('parentKey') != key:
                    raise ValueError('missing or inconsistent child scope: ' + key)
        for node in index.get('lookup', []):
            if node.get('key') not in scopes:
                raise ValueError('manifest references an absent scope')

        def validate_catalog(value):
            if isinstance(value, dict):
                for field, item in value.items():
                    if (field.endswith('ScopeKey') or field in ['scopeKey', 'fileKey']) and item not in scopes:
                        raise ValueError('catalog references an absent scope: ' + str(item))
                    validate_catalog(item)
                # Source anchors are exact, inventoried upstream bytes; experiment receipts
                # have their separate classification and embedded evidence in the catalog.
                if 'path' in value and 'sha256' in value:
                    name = value['path']
                    if name not in served or value['sha256'] != served[name]['sha256']:
                        raise ValueError('catalog source anchor differs from snapshot: ' + name)
                    if 'excerpt' in value and 'line' in value:
                        lines = (root / 'source' / name).read_text().splitlines()
                        first, end = value['line'], value.get('endLine', value['line'])
                        if not 1 <= first <= end <= len(lines) or '\n'.join(lines[first - 1:end]) != value['excerpt']:
                            raise ValueError('catalog excerpt differs from source: ' + name)
            elif isinstance(value, list):
                for item in value:
                    validate_catalog(item)

        validate_catalog(catalog)
        report.update(pyramid=True, scopes=len(scopes), architectureSha256=digest(architecture / 'index.json'),
                      catalogSha256=digest(architecture / 'catalog.json'),
                      observations=len(catalog.get('observations', [])), flows=len(catalog.get('flows', [])))
    book_root = root / 'data/book'
    if require_book or book_root.exists():
        if not report['pyramid']:
            raise ValueError('book requires a qualified architecture cohort')
        book = json.loads((book_root / 'index.json').read_bytes())
        if book.get('schema') != 'code-crawl-book-v1':
            raise ValueError('unsupported repository book schema')
        edition = book.get('edition')
        if not isinstance(edition, str) or not edition:
            raise ValueError('missing repository book edition')
        if book.get('sourceCommit') != meta.get('commit') or book.get('snapshotSha256') != snapshot_sha:
            raise ValueError('book belongs to a different source snapshot')
        if book.get('catalogSha256') != digest(architecture / 'catalog.json'):
            raise ValueError('book belongs to a different reviewed catalog')
        chapters = {}
        for path in (book_root / 'chapters').rglob('*.json'):
            chapter = json.loads(path.read_bytes())
            key = chapter.get('key')
            if chapter.get('schema') != 'code-crawl-chapter-v1' or key != chapter.get('id', '').encode().hex():
                raise ValueError('chapter has a noncanonical identity')
            if path != scope_path(book_root / 'chapters', key) or key in chapters:
                raise ValueError('chapter identity differs from publication path')
            if (chapter.get('edition') != edition or chapter.get('sourceCommit') != meta.get('commit')
                    or chapter.get('snapshotSha256') != snapshot_sha):
                raise ValueError('chapter belongs to a different book edition')
            chapters[key] = chapter
        summaries = book.get('chapters', [])
        if not summaries or len(summaries) != len(chapters):
            raise ValueError('book chapter inventory is incomplete')
        summary_keys = set()
        for item in summaries:
            key = item.get('key')
            if key in summary_keys or key != item.get('id', '').encode().hex() or key not in chapters:
                raise ValueError('book references an absent or duplicate chapter')
            if item.get('number') != chapters[key].get('number') or item.get('title') != chapters[key].get('title'):
                raise ValueError('book summary differs from its chapter')
            summary_keys.add(key)
        def validate_book_references(value):
            if isinstance(value, dict):
                for field, item in value.items():
                    if field == 'scopeIds':
                        if not isinstance(item, list):
                            raise ValueError('book scopeIds must be a list')
                        for canonical_id in item:
                            if not isinstance(canonical_id, str) or canonical_id.encode().hex() not in scopes:
                                raise ValueError('book references an absent native scope: ' + str(canonical_id))
                    elif field == 'scopeId' or field.endswith('ScopeId'):
                        if item is not None and (not isinstance(item, str) or item.encode().hex() not in scopes):
                            raise ValueError('book references an absent native scope: ' + str(item))
                    elif field in ['scopeKey', 'fileKey', 'symbolKey'] or field.endswith('ScopeKey'):
                        if item is not None and item not in scopes:
                            raise ValueError('book references an absent native key: ' + str(item))
                    validate_book_references(item)
                if value.get('scopeId') and value.get('scopeKey') is not None and value['scopeKey'] != value['scopeId'].encode().hex():
                    raise ValueError('book scope ID/key pair disagrees')
            elif isinstance(value, list):
                for item in value:
                    validate_book_references(item)

        validate_book_references(book)
        for chapter in chapters.values():
            validate_book_references(chapter)
        validator = root / 'publication/validate-book.py'
        if not validator.is_file() or validator.is_symlink():
            raise ValueError('missing immutable book publication validator')
        process = subprocess.run([sys.executable, str(validator), str(root)], capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise ValueError('book source/editorial validation failed: ' + process.stderr[-1000:] + process.stdout[-1000:])
        try:
            book_validation = json.loads(process.stdout)
        except ValueError:
            raise ValueError('book validator did not return a structured receipt')
        if book_validation.get('status') != 'passed':
            raise ValueError('book validator did not pass its source/editorial gates')
        report.update(book=True, edition=edition, chapters=len(chapters),
                      bookSha256=digest(book_root / 'index.json'),
                      bookValidation=book_validation,
                      bookValidatorSha256=digest(validator))
    if require_routes or (root / 'data/routes.json').exists():
        validator = root / 'publication/validate-routes.py'
        if not validator.is_file() or validator.is_symlink():
            raise ValueError('missing immutable route publication validator')
        process = subprocess.run([sys.executable, str(validator), str(root), '--validate'], capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise ValueError('route publication validation failed: ' + process.stderr[-1000:])
        routes_validation = json.loads(process.stdout)
        if routes_validation.get('status') != 'passed':
            raise ValueError('route publication validation did not pass')
        report.update(routes=True, routesValidation=routes_validation, routeValidatorSha256=digest(validator))
    if require_collection or (root / 'data/repositories.json').exists():
        index = json.loads((root / 'data/repositories.json').read_bytes())
        ready_repositories = []
        for entry in index.get('repositories', []):
            if entry.get('repository') not in approved:
                raise ValueError('collection repository was not explicitly approved for publication: ' + str(entry.get('repository')))
            ready_repositories.append(validate_ready_repository(root, entry))
        validator = root / 'publication/validate-collection.py'
        if not validator.is_file() or validator.is_symlink():
            raise ValueError('missing immutable collection publication validator')
        process = subprocess.run([sys.executable, str(validator), str(root), '--validate'], capture_output=True, text=True, timeout=180)
        if process.returncode != 0:
            raise ValueError('collection publication validation failed: ' + process.stderr[-1000:])
        collection_validation = json.loads(process.stdout)
        if collection_validation.get('status') != 'passed':
            raise ValueError('collection publication validation did not pass')
        report.update(collection=True, readyRepositories=ready_repositories, collectionValidation=collection_validation, collectionValidatorSha256=digest(validator))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle')
    parser.add_argument('--require-pyramid', action='store_true')
    parser.add_argument('--require-book', action='store_true')
    parser.add_argument('--require-routes', action='store_true')
    parser.add_argument('--require-collection', action='store_true')
    parser.add_argument('--approved-repository', action='append', default=[])
    parser.add_argument('--output')
    args = parser.parse_args()
    result = validate(args.bundle, args.require_pyramid or args.require_book, args.require_book, args.require_routes, args.require_collection, args.approved_repository)
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
