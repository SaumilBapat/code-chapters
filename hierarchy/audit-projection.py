#!/usr/bin/env python3
"""Independent reference audit of a native hierarchy stream (not product generation)."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path


def classify(path):
    parts = path.split('/')
    area = parts[0] if len(parts) > 1 else 'repository'
    stem = parts[-1].split('.')[0]
    if area in ('bootstrap', 'compiler'):
        if stem.startswith(('package_proof', 'proof', 'portable', 'linear')):
            subsystem = 'proof'
        elif stem.startswith(('parser', 'parse', 'lexer', 'syntax', 'types', 'generic', 'scope', 'constant')):
            subsystem = 'front-end'
        elif stem.startswith(('package', 'resolution', 'source_files', 'manifest', 'workspace')):
            subsystem = 'packages'
        elif stem.startswith(('codegen', 'asm', 'ir', 'emit', 'encode', 'elf', 'macho', 'amd64', 'frame', 'register', 'layout', 'native')):
            subsystem = 'native-code'
        else:
            subsystem = 'host-runtime'
        families = [('package_proof', 'package-proof'), ('proof_cache', 'proof-cache'), ('portable_affine', 'portable-affine'), ('portable_', 'portable-judgments'), ('proof_', 'proof-search'), ('parser', 'parser'), ('parse_', 'parser'), ('package_', 'package-resolution'), ('codegen', 'code-generation'), ('native_', 'native-linking')]
        component = next((label for prefix, label in families if stem.startswith(prefix)), stem.replace('_', '-'))
        if stem == 'proof':
            component = 'proof-search'
        return f'area:{area}', f'subsystem:{area}/{subsystem}', f'component:{area}/{component}'
    subsystem = parts[1] if len(parts) > 2 else 'metadata'
    component = parts[2] if len(parts) > 3 else subsystem
    return f'area:{area}', f'subsystem:{area}/{subsystem}', f'component:{area}/{subsystem}/{component}'


def audit(snapshot_path, stream_path, root_id='repo:truss', display_name=None):
    snapshot_digest = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
    source = {}
    packages = []
    edges = {}
    source_counts = Counter()
    summary = None
    with snapshot_path.open() as handle:
        for line in handle:
            item = json.loads(line)
            source_counts[item['kind']] += 1
            if item['kind'] in ('file', 'symbol'):
                assert item['id'] not in source, ('duplicate source id', item['id'])
                source[item['id']] = item
            elif item['kind'] == 'package':
                packages.append(item)
            elif item['kind'] == 'edge':
                assert item['id'] not in edges, ('duplicate edge id', item['id'])
                edges[item['id']] = item
            elif item['kind'] == 'summary':
                summary = item
    nodes = {}
    children = {}
    scopes = 0
    max_scope = 0
    max_key = 0
    manifest = None
    complete = None
    with stream_path.open() as handle:
        for line in handle:
            item = json.loads(line)
            if item['kind'] == 'manifest':
                manifest = item['manifest']
                assert manifest['snapshotSha256'] == snapshot_digest
                assert manifest['rootId'] == root_id
                assert manifest['rootKey'] == root_id.encode().hex()
            elif item['kind'] == 'scope':
                scope = item['scope']
                node = scope['node']
                assert item['key'] == node['id'].encode().hex() == node['key']
                assert node['id'] not in nodes
                nodes[node['id']] = node
                children[node['id']] = [n['id'] for n in scope['children']]
                assert len(children[node['id']]) == len(set(children[node['id']]))
                assert node['hasChildren'] == bool(scope['children'])
                assert scope['snapshotSha256'] == snapshot_digest
                if node['level'] >= 4:
                    native = source[node['id']]
                    assert scope['evidence']['sourceRecord'] == native
                    file_id = node['id'] if node['level'] == 4 else 'file:' + native['file']
                    assert scope['evidence']['fileRecord'] == source[file_id]
                    assert node['source']['sha256'] == source[file_id]['sha256']
                    assert node['source']['path'] == source[file_id]['path']
                    if node['level'] == 5:
                        assert all(node['source'][field] == native[field] for field in ('line', 'start', 'end'))
                scopes += 1
                max_scope = max(max_scope, len(line.encode()))
                max_key = max(max_key, len(item['key']))
            elif item['kind'] == 'complete':
                complete = item
    assert manifest and complete and complete['scopes'] == scopes == manifest['summary']['nodes']
    assert root_id in nodes and nodes[root_id]['parentId'] is None
    assert manifest['summary']['files'] == source_counts['file'] == summary['files']
    assert manifest['summary']['symbols'] == source_counts['symbol'] == summary['symbols']
    assert manifest['summary']['edges'] == source_counts['edge'] == summary['edges']
    assert {n for n in nodes if nodes[n]['level'] >= 4} == set(source)
    assert {n['id']: n for n in manifest['lookup']} == {id_: n for id_, n in nodes.items() if n['level'] < 4}
    canonical_children = defaultdict(list)
    own_counts = defaultdict(lambda: [0, 0])
    for id_, node in nodes.items():
        parent = node['parentId']
        if parent:
            assert parent in nodes
            assert node['parentKey'] == nodes[parent]['key']
            assert nodes[parent]['level'] + 1 == node['level']
            canonical_children[parent].append(id_)
        else:
            assert id_ == root_id
            assert node['level'] == 0
            if display_name is not None:
                assert node['label'] == display_name
        if node['level'] == 4:
            area, subsystem, component = classify(source[id_]['path'])
            assert parent == component, (id_, parent, component)
            assert nodes[component]['parentId'] == subsystem
            assert nodes[subsystem]['parentId'] == area
            own_counts[id_][0] = 1
        if node['level'] == 5:
            assert parent == 'file:' + source[id_]['file']
            own_counts[id_][1] = 1
    for id_, node in sorted(nodes.items(), key=lambda pair: -pair[1]['level']):
        actual = own_counts[id_]
        assert [node['fileCount'], node['symbolCount']] == actual, (id_, actual)
        if node['parentId']:
            target = own_counts[node['parentId']]
            target[0] += actual[0]
            target[1] += actual[1]
        assert set(children[id_]) == set(canonical_children[id_])
    aliases = defaultdict(set)
    for package in packages:
        aliases[package['id']].add(nodes['file:' + package['file']]['parentId'])
    resolved = {id_: id_ for id_ in nodes}
    for alias, targets in aliases.items():
        if len(targets) == 1:
            resolved[alias] = next(iter(targets))
    def ancestors(id_):
        while id_:
            yield id_
            id_ = nodes[id_]['parentId']
    def lift(id_, level):
        while nodes[id_]['level'] > level:
            id_ = nodes[id_]['parentId']
        return id_
    expected = defaultdict(set)
    declared_references = defaultdict(set)
    projected_edges = set()
    for id_, edge in edges.items():
        if edge['relation'] == 'contains':
            continue
        declared_references['file:' + edge['file']].add(id_)
        from_ = resolved.get(edge['from'])
        to = resolved.get(edge['to'])
        if not from_ or not to:
            continue
        projected_edges.add(id_)
        for scope_id in set(ancestors(from_)) | set(ancestors(to)):
            level = nodes[scope_id]['level']
            if level > 4:
                continue
            source_ = lift(from_, level + 1)
            target = lift(to, level + 1)
            if source_ != target:
                expected[(scope_id, source_, target, edge['relation'])].add(id_)
    actual = set()
    support_instances = 0
    relations = 0
    references = 0
    with stream_path.open() as handle:
        for line in handle:
            record = json.loads(line)
            if record['kind'] != 'scope':
                continue
            scope = record['scope']
            id_ = scope['node']['id']
            assert scope['node'] == nodes[id_]
            path = list(ancestors(id_))[1:][::-1]
            assert [n['id'] for n in scope['ancestors']] == path
            for child in scope['children'] + scope['neighbors'] + scope['ancestors']:
                assert child == nodes[child['id']]
            support_records = {r['id']: r for r in scope['evidence']['records']}
            for edge_id, edge in support_records.items():
                assert edges[edge_id] == edge
            scoped_supports = set()
            for relation in scope['relations']:
                key = (id_, relation['source'], relation['target'], relation['kind'])
                kind_code = {'imports': 1, 'requires': 2, 'binds-provider': 3, 'implements': 4, 'published-evidence-for': 5, 'declares-package': 6, 'belongs-to-package': 7}[relation['kind']]
                assert relation['id'] == f"rollup:{id_.encode().hex()}:{kind_code}:{relation['source'].encode().hex()}:{relation['target'].encode().hex()}"
                assert key not in actual
                actual.add(key)
                assert relation['count'] == len(relation['support']) == len(set(relation['support']))
                assert set(relation['support']) == expected[key], key
                for edge_id in relation['support']:
                    assert edge_id in support_records
                scoped_supports.update(relation['support'])
                assert relation['method'] == 'declared-rollup-v1'
                assert relation['resolution'] == 'nominal-family-candidate'
                support_instances += relation['count']
                relations += 1
            assert scoped_supports == set(support_records)
            file_refs = {r['id']: r for r in scope['references']}
            assert set(file_refs) == declared_references.get(id_, set())
            for edge_id, edge in file_refs.items():
                assert edge == edges[edge_id]
            references += len(file_refs)
    assert actual == set(expected)
    assert relations == manifest['summary']['aggregateRelations']
    receipt = {'schema': 'code-crawl-hierarchy-reference-audit-v1', 'status': 'passed', 'snapshotSha256': snapshot_digest, 'nativeStreamSha256': hashlib.sha256(stream_path.read_bytes()).hexdigest(), 'files': source_counts['file'], 'symbols': source_counts['symbol'], 'scopes': scopes, 'structuralNodes': scopes - source_counts['file'] - source_counts['symbol'], 'nativeEdges': source_counts['edge'], 'aggregateRelations': relations, 'supportInstances': support_instances, 'directDeclaredReferences': references, 'unambiguousNominalFamilies': sum(len(t) == 1 for t in aliases.values()), 'ambiguousNominalFamilies': sum(len(t) > 1 for t in aliases.values()), 'maximumNativeScopeRecordBytes': max_scope, 'maximumKeyCharacters': max_key, 'checks': ['every inventory file assigned exactly once by reviewed responsibility rule', 'every native symbol assigned to exact canonical source file', 'all repeated node summaries and ancestor chains consistent', 'all file and symbol source hashes/spans match snapshot', 'all counts recomputed independently from canonical memberships', 'all declared relation kinds and supports exactly match independent ancestor rollup', 'all support records equal original snapshot records', 'all unresolved direct declarations retained at file scope', 'nominal variants remain candidates and ambiguous families remain unresolved']}
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('stream', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--root-id', default='repo:truss')
    parser.add_argument('--display-name')
    args = parser.parse_args()
    receipt = audit(args.snapshot, args.stream, args.root_id, args.display_name)
    text = json.dumps(receipt, indent=2) + '\n'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    print(text, end='')
