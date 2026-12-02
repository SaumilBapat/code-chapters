#!/usr/bin/env python3
"""Route publication identity, namespace, and rollback-boundary cases."""
import argparse
import hashlib
import importlib.util
import json
import tempfile
from pathlib import Path
spec = importlib.util.spec_from_file_location('routes', Path(__file__).with_name('build-routes.py'))
routes = importlib.util.module_from_spec(spec); spec.loader.exec_module(routes)
p = argparse.ArgumentParser(); p.add_argument('--output'); args = p.parse_args(); results = []
with tempfile.TemporaryDirectory(prefix='code-crawl-routes-publication-') as temp:
    root = Path(temp); (root/'data/architecture').mkdir(parents=True)
    (root/'data/snapshot.ndjson').write_text('{"kind":"summary","complete":true}\n')
    meta_path = root/'data/meta.json'
    meta = {'repo':'Example-Labs/Field-Guide','commit':'fixture-commit'}
    meta_path.write_text(json.dumps(meta))
    (root/'data/architecture/index.json').write_text(json.dumps({'rootKey':'repo:field-guide'.encode().hex()}))
    def check(name, operation, reject=False):
        try: operation()
        except (ValueError, FileNotFoundError) as error:
            if not reject: raise
            results.append({'name':name,'passed':True,'rejection':str(error)})
        else:
            if reject: raise AssertionError(name)
            results.append({'name':name,'passed':True})
    def expected(repo, canonical, aliases):
        meta_path.write_text(json.dumps(dict(meta,repo=repo)))
        receipt = routes.build(root); manifest = json.loads((root/'data/routes.json').read_bytes())
        assert receipt['repository']==repo and manifest['canonicalBasePath']==canonical and manifest['aliases']==aliases
        assert manifest['rootScopeKey']=='repo:field-guide'.encode().hex() and manifest['defaultEdition'] is None
        assert manifest['referenceSections']==[] and canonical.lstrip('/')+'/reference' not in (root/'data/routes-pages.txt').read_text().splitlines()
    check('non-Truss metadata drives canonical and qualified namespace', lambda:expected('Example-Labs/Field-Guide','/field-guide',['/repos/example-labs/field-guide']))
    for name in sorted(routes.RESERVED):
        check('reserved short slug '+name,lambda name=name:expected('Example-Labs/'+name,'/repos/example-labs/'+name,[]))
    check('local Git checkout keeps generic routing',lambda:expected('local:field-guide','/field-guide',['/repos/local/field-guide']))
    for name in ['../private','owner/../secret','owner/name?query','owner/name%2Fsecret','owner/name\\private','owner/name/third','owner/.','owner/..','owner/name.','owner/name\nprivate']:
        meta_path.write_text(json.dumps(dict(meta,repo=name)))
        check('reject unsafe namespace '+repr(name),lambda:routes.build(root),True)
    meta_path.write_text(json.dumps(meta));routes.build(root)
    for filename in ['routes.json','routes-bases.txt','routes-pages.txt']:
        old=(root/'data'/filename).read_bytes();(root/'data'/filename).write_text('wrong')
        check('reject changed native manifest/table '+filename,lambda:routes.validate(root),True)
        (root/'data'/filename).write_bytes(old)
    meta_path.write_text(json.dumps(dict(meta,commit='other')))
    check('reject route cohort source change',lambda:routes.validate(root),True)
    meta_path.write_text(json.dumps(meta));routes.build(root)
    (root/'data/book').mkdir();book_path=root/'data/book/index.json'
    book={'sourceCommit':'fixture-commit','snapshotSha256':routes.sha(root/'data/snapshot.ndjson'),'edition':'fixture-edition','chapters':[{'id':'chapter:welcome'}]}
    book_path.write_text(json.dumps(book));check('edition and published chapter slug derived',lambda:routes.build(root))
    manifest=json.loads((root/'data/routes.json').read_bytes());assert manifest['defaultEdition']=='fixture-edition' and manifest['chapters']==[{'id':'chapter:welcome','slug':'welcome'}]
    before={name:(root/'data'/name).read_bytes() for name in ['routes.json','routes-bases.txt','routes-pages.txt']}
    book_path.write_text(json.dumps(dict(book,sourceCommit='another')))
    check('stale optional book fails before replacing prior route cohort',lambda:routes.build(root),True)
    assert before=={name:(root/'data'/name).read_bytes() for name in before}
    book_path.write_text(json.dumps(dict(book,chapters=[{'id':'chapter:../secret'}])))
    check('reject unsafe chapter slug',lambda:routes.build(root),True)
    book_path.write_text(json.dumps(dict(book,chapters=book['chapters']*2)))
    check('reject duplicate chapter slug',lambda:routes.build(root),True)
report={'status':'passed','passed':len(results),'results':results}
if args.output:Path(args.output).write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
