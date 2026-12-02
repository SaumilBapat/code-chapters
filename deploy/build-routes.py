#!/usr/bin/env python3
"""Publish generic, source-bound friendly routes for one immutable repository bundle.

This is build/publication tooling. Native HTTP requests never execute Python.
"""
import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path

SCHEMA = 'code-crawl-routes-v1'
RESERVED = {'api', 'assets', 'healthz', 'index.html', 'repos', 'graph.ndjson', 'source', 'reference', 'explore', 'chapters'}
SECTIONS = ['glossary', 'sources', 'evidence', 'edition']
KINDS = ['repo', 'area', 'subsystem', 'component', 'file', 'symbol']
BOUND = 65536


def sha(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1048576), b''):
            result.update(chunk)
    return result.hexdigest()


def derive(root):
    root = Path(root)
    meta = json.loads((root / 'data/meta.json').read_bytes())
    repository = meta.get('repo', meta.get('repository'))
    coordinate = 'local/' + repository[len('local:'):] if isinstance(repository, str) and repository.startswith('local:') else repository
    if not isinstance(coordinate, str) or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}', coordinate):
        raise ValueError('repository must be a safe owner/name identity')
    owner, name = coordinate.split('/')
    if name in {'.', '..'} or name.endswith('.'):
        raise ValueError('unsafe repository name')
    # Lowercase names avoid two case-insensitive GitHub identities taking two routes.
    owner, slug = owner.lower(), name.lower()
    qualified = '/repos/' + owner + '/' + slug
    policy_path = root / 'data/routes-policy.json'
    policy = json.loads(policy_path.read_bytes()) if policy_path.exists() else {}
    if policy not in [{}, {'qualifiedOnly': True}]:
        raise ValueError('unsupported route namespace policy')
    canonical = qualified if slug in RESERVED or policy.get('qualifiedOnly') else '/' + slug
    aliases = [] if canonical == qualified else [qualified]
    book_path = root / 'data/book/index.json'
    edition, chapters, previous = None, [], []
    if book_path.exists():
        book = json.loads(book_path.read_bytes())
        if book.get('sourceCommit') != meta.get('commit') or book.get('snapshotSha256') != sha(root / 'data/snapshot.ndjson'):
            raise ValueError('route book belongs to a different source snapshot')
        edition = book.get('edition')
        if not isinstance(edition, str) or not edition:
            raise ValueError('route book requires an edition')
        for chapter in book.get('chapters', []):
            identity = chapter.get('id', '')
            if not re.fullmatch(r'chapter:[a-z0-9]+(?:-[a-z0-9]+)*', identity):
                raise ValueError('chapter has no safe readable slug')
            chapters.append({'id': identity, 'slug': identity[len('chapter:'):]})
        if len({x['slug'] for x in chapters}) != len(chapters):
            raise ValueError('duplicate chapter slug')
        previous = book.get('previousChapterSlugs', [])
        if (not isinstance(previous, list) or len(previous) > 80
                or any(not isinstance(slug, str) or len(slug) > 90 or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug)
                       for slug in previous)
                or len(set(previous)) != len(previous)
                or set(previous) & {chapter['slug'] for chapter in chapters}):
            raise ValueError('invalid previous chapter slugs')
    architecture_path = root / 'data/architecture/index.json'
    root_key = json.loads(architecture_path.read_bytes()).get('rootKey') if architecture_path.exists() else None
    manifest = {'rootScopeKey': root_key, 'schema': SCHEMA, 'repository': repository, 'sourceCommit': meta.get('commit'),
                'snapshotSha256': sha(root / 'data/snapshot.ndjson'), 'defaultEdition': edition,
                'canonicalBasePath': canonical, 'aliases': aliases, 'chapters': chapters,
                'referenceSections': SECTIONS if edition else [], 'exploreKinds': KINDS,
                'scopeIdentity': 'kind:decoded-path-tail', 'pathEncoding': 'utf8-percent-encoded-segments',
                'sourcePolicy': 'exact-native-file-inventory', 'hostingScope': 'one-immutable-repository-per-service'}
    if previous:
        manifest['previousChapterSlugs'] = previous
    bases = [canonical] + aliases
    pages = []
    for base in bases:
        pages += [base, base + '/', base + '/explore']
        if edition:
            pages += [base + '/reference'] + [base + '/reference/' + value for value in SECTIONS]
        pages += [base + '/chapters/' + value['slug'] for value in chapters]
        pages += [base + '/chapters/' + slug for slug in previous]
    base_bytes = ''.join(x + '\n' for x in bases).encode()
    page_bytes = ''.join(x.lstrip('/') + '\n' for x in pages).encode()
    if len(base_bytes) > BOUND or len(page_bytes) > BOUND:
        raise ValueError('route publication exceeds native bounded tables')
    return manifest, base_bytes, page_bytes


def validate(root):
    root = Path(root)
    manifest, bases, pages = derive(root)
    route_path = root / 'data/routes.json'
    if json.loads(route_path.read_bytes()) != manifest:
        raise ValueError('route manifest differs from source metadata/book')
    for name, expected in [('routes-bases.txt', bases), ('routes-pages.txt', pages)]:
        if (root / 'data' / name).read_bytes() != expected:
            raise ValueError('native route table differs from manifest: ' + name)
    return {'status': 'passed', 'repository': manifest['repository'],
            'canonicalBasePath': manifest['canonicalBasePath'], 'aliases': manifest['aliases'],
            'sourceCommit': manifest['sourceCommit'], 'snapshotSha256': manifest['snapshotSha256'],
            'defaultEdition': manifest['defaultEdition'], 'chapters': len(manifest['chapters']),
            'routeManifestSha256': sha(route_path), 'nativeTables': {name: sha(root / 'data' / name)
            for name in ['routes-bases.txt', 'routes-pages.txt']}}


def build(root):
    root = Path(root)
    manifest, bases, pages = derive(root)
    # Replace through fresh inodes, including when a bundle was hard-linked from rollback.
    payloads = {'routes.json': (json.dumps(manifest, indent=2) + '\n').encode(),
                'routes-bases.txt': bases, 'routes-pages.txt': pages}
    for name, payload in payloads.items():
        destination = root / 'data' / name
        stage = destination.with_name('.' + name + '.stage')
        stage.write_bytes(payload)
        stage.replace(destination)
    publication = root / 'publication'
    publication.mkdir(exist_ok=True)
    destination = publication / 'validate-routes.py'
    if Path(__file__).resolve() != destination.resolve():
        stage = publication / '.validate-routes.py.stage'
        shutil.copyfile(__file__, stage)
        stage.replace(destination)
    return validate(root)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle')
    parser.add_argument('--validate', action='store_true')
    parser.add_argument('--output')
    args = parser.parse_args()
    result = validate(args.bundle) if args.validate else build(args.bundle)
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
