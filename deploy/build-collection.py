#!/usr/bin/env python3
"""Assemble and validate an explicit immutable Code Crawl repository collection.

No directory discovery and no runtime crawling. Public approval is enforced separately
by validate-release.py; this tool establishes artifact identity and isolation.
"""
import argparse
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SCHEMA = 'code-crawl-repositories-v1'


def sha(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1048576), b''):
            result.update(chunk)
    return result.hexdigest()


def load_routes_module(bundle):
    path = bundle / 'publication/validate-routes.py'
    spec = importlib.util.spec_from_file_location('cohort_routes', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def key_for(repository):
    if not isinstance(repository, str): raise ValueError('missing repository identity')
    return repository.lower().encode().hex()


def entry(bundle, prefix):
    meta = json.loads((bundle/'data/meta.json').read_bytes())
    routes = json.loads((bundle/'data/routes.json').read_bytes())
    repository = meta.get('repo', meta.get('repository'))
    if routes.get('repository') != repository: raise ValueError('route repository differs from metadata')
    key = key_for(repository)
    return {'key': key, 'repository': repository, 'displayName': meta.get('name') or repository.split('/')[-1],
            'apiBasePath': '/api/repositories/' + key, 'canonicalBasePath': routes['canonicalBasePath'],
            'aliases': routes['aliases'], 'sourceCommit': meta.get('commit'),
            'snapshotSha256': sha(bundle/'data/snapshot.ndjson'), 'rootScopeKey': routes.get('rootScopeKey'),
            'defaultEdition': routes.get('defaultEdition'), 'bookAvailable': (bundle/'data/book/index.json').is_file(),
            'coverage': meta.get('coverage', {}), 'storagePrefix': prefix}


def derive(root, prefixes):
    root = Path(root)
    for prefix in prefixes:
        if prefix != '' and (not isinstance(prefix,str) or not re.fullmatch(r'repositories/(?:[0-9a-f]{2}){1,256}',prefix)):
            raise ValueError('unsafe repository storage prefix')
    entries = [entry(root if not prefix else root/prefix, prefix) for prefix in prefixes]
    if not entries or entries[0]['storagePrefix'] != '': raise ValueError('default cohort must be first')
    keys, namespaces = set(), set()
    rows = []
    for value in entries:
        key, prefix = value['key'], value['storagePrefix']
        if key in keys: raise ValueError('duplicate repository identity')
        keys.add(key)
        if prefix not in ['', 'repositories/' + key]: raise ValueError('repository storage differs from canonical key')
        for base in [value['canonicalBasePath']] + value['aliases']:
            if not isinstance(base,str) or not re.fullmatch(r'/(?:[a-z0-9_][a-z0-9._-]*|repos/[a-z0-9-]+/[a-z0-9_][a-z0-9._-]*)',base):
                raise ValueError('unsafe repository namespace')
            if base in namespaces: raise ValueError('repository namespace collision')
            namespaces.add(base)
            rows.append(key + '\t' + prefix + '\t' + base + '\n')
    table = ''.join(rows).encode()
    if len(table)>65536: raise ValueError('collection exceeds native bounded registry')
    return {'schema':SCHEMA, 'defaultRepositoryKey':entries[0]['key'], 'repositories':entries}, table


def atomic(path, payload):
    stage = path.with_name('.' + path.name + '.stage'); stage.write_bytes(payload); stage.replace(path)


def build(root, additions=()):
    root = Path(root)
    prefixes = ['']
    index_path = root/'data/repositories.json'
    previous = {'repositories': []}
    if index_path.exists():
        previous=json.loads(index_path.read_bytes())
        prefixes += [value['storagePrefix'] for value in previous.get('repositories',[]) if value.get('storagePrefix')]
    for source in additions:
        source = Path(source).resolve()
        repo=json.loads((source/'data/meta.json').read_bytes());key=key_for(repo.get('repo',repo.get('repository')))
        prefix='repositories/'+key
        if prefix in prefixes: raise ValueError('repository already registered')
        destination=root/prefix
        if destination.exists(): raise ValueError('repository storage already exists')
        destination.parent.mkdir(exist_ok=True)
        # Copy cohesive bundles; changed route metadata is always replaced via fresh inodes.
        shutil.copytree(source,destination)
        prefixes.append(prefix)
    # Published namespace ownership is stable. A later same-name repository gets
    # only its qualified namespace; an unregistered ambiguous pair gets neither short route.
    previous_keys = {value['key'] for value in previous.get('repositories', [])}
    previous_short_owners = {value['canonicalBasePath']: value['key'] for value in previous.get('repositories', [])
                             if not value['canonicalBasePath'].startswith('/repos/')}
    groups={}
    for prefix in prefixes:
        bundle=root if not prefix else root/prefix
        module=load_routes_module(bundle)
        manifest=module.derive(bundle)[0]
        coordinate=manifest['repository']
        slug=coordinate.split('/')[-1].removeprefix('local:').lower()
        groups.setdefault('/'+slug,[]).append((bundle,key_for(coordinate)))
    for short,bundles in groups.items():
        if len(bundles)>1:
            owner=previous_short_owners.get(short)
            for bundle,key in bundles:
                if key == owner or key in previous_keys:
                    continue
                atomic(bundle/'data/routes-policy.json',b'{"qualifiedOnly":true}\n')
                load_routes_module(bundle).build(bundle)
    # Existing canonical paths and aliases cannot be retargeted by a merge.
    for old in previous.get('repositories', []):
        prefix=old['storagePrefix'];now=entry(root if not prefix else root/prefix,prefix)
        if now['canonicalBasePath']!=old['canonicalBasePath'] or now['aliases']!=old['aliases']:
            raise ValueError('merge would change an already registered namespace')
    manifest,table=derive(root,prefixes)
    atomic(index_path,(json.dumps(manifest,indent=2)+'\n').encode())
    atomic(root/'data/repositories-registry.txt',table)
    publication=root/'publication';publication.mkdir(exist_ok=True)
    target=publication/'validate-collection.py'
    if Path(__file__).resolve()!=target.resolve():
        stage=publication/'.validate-collection.py.stage';shutil.copyfile(__file__,stage);stage.replace(target)
    return {'status':'published','schema':SCHEMA,'repositories':len(manifest['repositories']),
            'defaultRepositoryKey':manifest['defaultRepositoryKey'],'indexSha256':sha(index_path),'registrySha256':sha(root/'data/repositories-registry.txt')}


def validate_cohort(bundle):
    route_receipt=load_routes_module(bundle).validate(bundle)
    data=bundle/'data'; source=bundle/'source'
    records=[]
    with (data/'snapshot.ndjson').open() as stream:
        for line in stream:records.append(json.loads(line))
    if not records or records[-1].get('kind')!='summary' or records[-1].get('complete') is not True:raise ValueError('incomplete repository snapshot')
    rows=[record for record in records if record.get('kind')=='file']
    files={record['path']:record for record in rows}
    if len(files)!=len(rows):raise ValueError('duplicate repository file inventory')
    served={name:record for name,record in files.items() if record.get('analysis')!='excluded'}
    inventory=(data/'source-allowlist.txt').read_text().splitlines()
    if set(inventory)!=set(served) or len(inventory)!=len(set(inventory)):raise ValueError('repository inventory differs from regular source snapshot')
    for name,record in files.items():
        if name.startswith('/') or any(x in ['', '.', '..'] for x in name.split('/')):raise ValueError('unsafe repository source path')
        path=source/name
        if record.get('analysis')=='excluded':
            if (record.get('sha256') is not None or record.get('size')!=0 or record.get('reason')!='tracked-symlink-or-gitlink'
                    or path.exists() or path.is_symlink()):raise ValueError('excluded repository entry must not materialize source: '+name)
            continue
        if not isinstance(record.get('sha256'),str) or not re.fullmatch(r'[0-9a-f]{64}',record['sha256']):raise ValueError('repository file missing SHA256: '+name)
        if not path.is_file() or path.is_symlink() or sha(path)!=record.get('sha256'):raise ValueError('repository source bytes differ: '+name)
    if {p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file() or p.is_symlink()}!=set(served):raise ValueError('unregistered source bytes in repository bundle')
    architecture=data/'architecture'
    scope_count=0
    if architecture.exists():
        index=json.loads((architecture/'index.json').read_bytes())
        if index.get('snapshotSha256')!=route_receipt['snapshotSha256']:raise ValueError('repository hierarchy snapshot differs')
        keys=set();parents={};children={}
        for path in (architecture/'scopes').rglob('*.json'):
            scope=json.loads(path.read_bytes());node=scope.get('node',{});identity=node.get('id','');key=node.get('key')
            parts=[identity.encode().hex()[i:i+240] for i in range(0,len(identity.encode().hex()),240)]
            expected=(architecture/'scopes').joinpath(*parts[:-1],parts[-1]+'.json') if parts else None
            if scope.get('snapshotSha256')!=route_receipt['snapshotSha256'] or key!=identity.encode().hex() or expected!=path or key in keys:raise ValueError('repository scope identity differs')
            keys.add(key);parents[key]=node.get('parentKey');children[key]=[x.get('key') for x in scope.get('children',[])]
        if index.get('rootKey') not in keys:raise ValueError('repository root scope missing')
        for key,parent in parents.items():
            if parent is not None and parent not in keys:raise ValueError('repository scope parent missing')
            for child in children[key]:
                if child not in keys or parents[child]!=key:raise ValueError('repository scope child missing')
        for identity in ['file:'+name for name in files]+[r['id'] for r in records if r.get('kind')=='symbol']:
            if identity.encode().hex() not in keys:raise ValueError('repository file/symbol scope missing')
        scope_count=len(keys)
    if (data/'book').exists():
        validator=bundle/'publication/validate-book.py'
        process=subprocess.run([sys.executable,str(validator),str(bundle)],capture_output=True,text=True,timeout=120)
        if process.returncode or json.loads(process.stdout).get('status')!='passed':raise ValueError('repository book source/editorial validation failed')
    return dict(route_receipt,sourceFiles=len(files),servedSourceFiles=len(served),excludedSourceFiles=len(files)-len(served),scopes=scope_count)


def validate(root):
    root=Path(root)
    for path in root.rglob('*'):
        if path.is_symlink():raise ValueError('collection contains a symlink: '+str(path.relative_to(root)))
    actual=json.loads((root/'data/repositories.json').read_bytes())
    if actual.get('schema')!=SCHEMA:raise ValueError('unsupported collection schema')
    prefixes=[value.get('storagePrefix') for value in actual.get('repositories',[])]
    expected,table=derive(root,prefixes)
    if actual!=expected:raise ValueError('collection metadata differs from registered source cohorts')
    if (root/'data/repositories-registry.txt').read_bytes()!=table:raise ValueError('native collection registry differs from metadata')
    receipts=[]
    for value in actual['repositories']:
        prefix=value['storagePrefix'];bundle=root if not prefix else root/prefix
        receipts.append(dict(validate_cohort(bundle),key=value['key']))
    return {'status':'passed','schema':SCHEMA,'repositories':len(receipts),'defaultRepositoryKey':expected['defaultRepositoryKey'],
            'indexSha256':sha(root/'data/repositories.json'),'registrySha256':sha(root/'data/repositories-registry.txt'),'cohorts':receipts}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('bundle');parser.add_argument('--add-bundle',action='append',default=[]);parser.add_argument('--validate',action='store_true');parser.add_argument('--output');args=parser.parse_args()
    result=validate(args.bundle) if args.validate else build(args.bundle,args.add_bundle)
    if args.output:Path(args.output).write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
