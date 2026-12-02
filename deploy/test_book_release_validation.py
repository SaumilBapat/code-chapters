#!/usr/bin/env python3
"""Independent book release identity and publication-boundary cases."""
import argparse
import hashlib
import importlib.util
import json
import tempfile
from pathlib import Path
spec=importlib.util.spec_from_file_location('release_validation',Path(__file__).with_name('validate-release.py'))
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
p=argparse.ArgumentParser();p.add_argument('--output');args=p.parse_args();results=[]
with tempfile.TemporaryDirectory(prefix='code-crawl-book-publication-') as temp:
 root=Path(temp)
 for directory in ['bin','web/dist','source','data/architecture/scopes','data/book/chapters','publication']:(root/directory).mkdir(parents=True)
 (root/'bin/code-crawl-service').write_bytes(b'fixture');(root/'bin/code-crawl-service').chmod(0o755);(root/'web/dist/index.html').write_text('<title>Book</title>')
 source=b'first\nsecond\n';sha=hashlib.sha256(source).hexdigest();(root/'source/README.md').write_bytes(source)
 (root/'data/meta.json').write_text(json.dumps({'repo':'finiteloop/truss','commit':'commit-a'}));(root/'data/source-allowlist.txt').write_text('README.md\n')
 snapshot=(json.dumps({'kind':'file','path':'README.md','sha256':sha})+'\n'+ '{"kind":"summary","complete":true}\n').encode();(root/'data/snapshot.ndjson').write_bytes(snapshot);snapshot_sha=hashlib.sha256(snapshot).hexdigest()
 root_key='repo:truss'.encode().hex();file_key='file:README.md'.encode().hex()
 architecture={'schema':'code-crawl-hierarchy-v1','snapshotSha256':snapshot_sha,'rootKey':root_key,'lookup':[]}
 (root/'data/architecture/index.json').write_text(json.dumps(architecture))
 for id,key,parent,children in [('repo:truss',root_key,None,[{'key':file_key}]),('file:README.md',file_key,root_key,[])]:
  (root/f'data/architecture/scopes/{key}.json').write_text(json.dumps({'schema':'code-crawl-scope-v1','snapshotSha256':snapshot_sha,'node':{'id':id,'key':key,'parentKey':parent},'children':children}))
 catalog={'schema':'code-crawl-architecture-catalog-v1','sourceCommit':'commit-a','evidence':[]};catalog_path=root/'data/architecture/catalog.json';catalog_path.write_text(json.dumps(catalog))
 id='chapter:meet-project';key=id.encode().hex();chapter={'schema':'code-crawl-chapter-v1','edition':'fixture-edition','sourceCommit':'commit-a','snapshotSha256':snapshot_sha,'id':id,'key':key,'number':1,'title':'Meet the project','sections':[]}
 book={'schema':'code-crawl-book-v1','edition':'fixture-edition','sourceCommit':'commit-a','snapshotSha256':snapshot_sha,'catalogSha256':module.digest(catalog_path),'chapters':[{'id':id,'key':key,'number':1,'title':'Meet the project'}]}
 book_path=root/'data/book/index.json';chapter_path=root/f'data/book/chapters/{key}.json';validator=root/'publication/validate-book.py'
 def restore():
  book_path.write_text(json.dumps(book));chapter_path.write_text(json.dumps(chapter));validator.write_text('import json\nprint(json.dumps({"status":"passed","scope":"test fixture"}))\n')
  extra=root/'data/book/chapters/abcd.json'
  if extra.exists():extra.unlink()
 def check(name,change=None,reject=False):
  restore()
  if change:change()
  try:r=module.validate(root,True,True)
  except (ValueError,FileNotFoundError) as e:
   if not reject:raise
   results.append({'name':name,'passed':True,'rejection':str(e)})
  else:
   if reject:raise AssertionError('unsafe book accepted: '+name)
   assert r['book'] and r['chapters']==1;results.append({'name':name,'passed':True})
 check('matching complete book cohort')
 check('book source commit mismatch',lambda:book_path.write_text(json.dumps(dict(book,sourceCommit='commit-b'))),True)
 check('book snapshot mismatch',lambda:book_path.write_text(json.dumps(dict(book,snapshotSha256='0'*64))),True)
 check('book catalog mismatch',lambda:book_path.write_text(json.dumps(dict(book,catalogSha256='0'*64))),True)
 check('chapter edition mismatch',lambda:chapter_path.write_text(json.dumps(dict(chapter,edition='another'))),True)
 check('chapter snapshot mismatch',lambda:chapter_path.write_text(json.dumps(dict(chapter,snapshotSha256='0'*64))),True)
 check('chapter source mismatch',lambda:chapter_path.write_text(json.dumps(dict(chapter,sourceCommit='commit-b'))),True)
 check('chapter canonical identity mismatch',lambda:chapter_path.write_text(json.dumps(dict(chapter,key='abcd'))),True)
 check('missing chapter',lambda:chapter_path.unlink(),True)
 check('duplicate chapter summary',lambda:book_path.write_text(json.dumps(dict(book,chapters=book['chapters']*2))),True)
 check('incorrect chapter title',lambda:chapter_path.write_text(json.dumps(dict(chapter,title='Wrong'))),True)
 check('chapter at noncanonical path',lambda:(root/'data/book/chapters/abcd.json').write_text(json.dumps(chapter)),True)
 check('native scope ID can derive its canonical key',lambda:book_path.write_text(json.dumps(dict(book,orientation={'nodes':[{'scopeId':'repo:truss'}]}))))
 check('mismatched native scope pair',lambda:book_path.write_text(json.dumps(dict(book,orientation={'nodes':[{'scopeId':'repo:truss','scopeKey':file_key}]}))),True)
 check('absent plural native scope reference',lambda:book_path.write_text(json.dumps(dict(book,claims=[{'scopeIds':['component:missing']}]))),True)
 check('absent orientation native scope',lambda:book_path.write_text(json.dumps(dict(book,orientation={'nodes':[{'scopeId':'component:missing','scopeKey':'component:missing'.encode().hex()}]}))),True)
 check('missing immutable book validator',lambda:validator.unlink(),True)
 check('failed editorial source validation',lambda:validator.write_text('raise SystemExit("source anchor mismatch")\n'),True)
 check('nonpassing structured editorial review',lambda:validator.write_text('print(\'{"status":"pending"}\')\n'),True)
report={'passed':len(results),'results':results}
if args.output:Path(args.output).write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
