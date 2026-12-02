#!/usr/bin/env python3
"""Independent collection merge, approval, source-cohort, and namespace boundaries."""
import argparse,hashlib,importlib.util,json,shutil,tempfile
from pathlib import Path
project=Path(__file__).resolve().parents[1]
def module(name,file):
 spec=importlib.util.spec_from_file_location(name,project/'deploy'/file);value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value
routes=module('routes','build-routes.py');collection=module('collection','build-collection.py');release=module('release','validate-release.py')
p=argparse.ArgumentParser();p.add_argument('--output');args=p.parse_args();results=[]
def fixture(root,repo,content=b'owned source\n',ready=True):
 for path in ['data','source','bin','web/dist']:(root/path).mkdir(parents=True,exist_ok=True)
 (root/'bin/code-crawl-service').write_bytes(b'fixture');(root/'bin/code-crawl-service').chmod(0o755);(root/'web/dist/index.html').write_text('<title>Fixture</title>');(root/'source/README.md').write_bytes(content)
 snapshot=(json.dumps({'kind':'file','path':'README.md','sha256':hashlib.sha256(content).hexdigest()})+'\n'+json.dumps({'kind':'summary','complete':True})+'\n').encode();(root/'data/snapshot.ndjson').write_bytes(snapshot)
 (root/'data/source-allowlist.txt').write_text('README.md\n');(root/'data/meta.json').write_text(json.dumps({'repo':repo,'commit':repo+'-commit'}))
 if ready:
  architecture=root/'data/architecture';(architecture/'scopes').mkdir(parents=True);snapshot_sha=hashlib.sha256(snapshot).hexdigest();root_id='repo:'+repo;root_key=root_id.encode().hex();file_key='file:README.md'.encode().hex()
  (architecture/'index.json').write_text(json.dumps({'schema':'code-crawl-hierarchy-v1','rootKey':root_key,'rootId':root_id,'snapshotSha256':snapshot_sha,'summary':{'nodes':2},'lookup':[{'key':root_key},{'key':file_key}]}))
  (architecture/'catalog.json').write_text(json.dumps({'schema':'code-crawl-architecture-catalog-v1','sourceRepository':repo,'sourceCommit':repo+'-commit','snapshotSha256':snapshot_sha,'purpose':{'title':'Fixture source inventory','summary':'Owned native contract fixture; no editorial claims.'},'flows':[],'observations':[],'guarantees':[],'evidence':[]}))
  for identity,parent,children in [(root_id,None,[{'key':file_key}]),('file:README.md',root_key,[])]:
   key=identity.encode().hex();(architecture/'scopes'/(key+'.json')).write_text(json.dumps({'schema':'code-crawl-scope-v1','snapshotSha256':snapshot_sha,'node':{'id':identity,'key':key,'parentKey':parent},'children':children}))
 routes.build(root);collection.build(root)
with tempfile.TemporaryDirectory(prefix='code-crawl-collection-publication-') as temp:
 temp=Path(temp);base=temp/'base';extra=temp/'extra';fixture(base,'finiteloop/truss');fixture(extra,'codex-fixtures/field-guide',b'separate source\n');collection.build(base,[extra])
 pristine=temp/'pristine';shutil.copytree(base,pristine)
 def check(name,change=None,reject=False,public=False,approved=None):
  root=temp/'case'
  if root.exists():shutil.rmtree(root)
  shutil.copytree(pristine,root)
  if change:change(root)
  try:
   receipt=release.validate(root,require_routes=True,require_collection=True,approved_repositories=approved) if public else collection.validate(root)
  except (ValueError,FileNotFoundError,KeyError) as error:
   if not reject:raise
   results.append(dict(name=name,passed=True,rejection=str(error)))
  else:
   if reject:raise AssertionError('unsafe collection accepted: '+name)
   results.append(dict(name=name,passed=True))
 def index_change(root,fn):
  path=root/'data/repositories.json';value=json.loads(path.read_bytes());fn(value);path.write_text(json.dumps(value))
 extra_key=collection.key_for('codex-fixtures/field-guide');prefix='repositories/'+extra_key
 check('matching two independent registered source cohorts')
 check('production default rejects unapproved extra repository',reject=True,public=True)
 check('explicit owned-fixture preview approval passes',public=True,approved=['codex-fixtures/field-guide'])
 check('non-executable native binary rejected before launchd',lambda root:(root/'bin/code-crawl-service').chmod(0o644),True,True,['codex-fixtures/field-guide'])
 check('native registry tampering',lambda root:(root/'data/repositories-registry.txt').write_text('wrong'),True)
 check('collection default tampering',lambda root:index_change(root,lambda value:value.update(defaultRepositoryKey='deadbeef')),True)
 check('collection repository key tampering',lambda root:index_change(root,lambda value:value['repositories'][1].update(key='deadbeef')),True)
 check('collection API base tampering',lambda root:index_change(root,lambda value:value['repositories'][1].update(apiBasePath='/api/meta')),True)
 check('collection source commit tampering',lambda root:index_change(root,lambda value:value['repositories'][1].update(sourceCommit='other')),True)
 check('collection source snapshot tampering',lambda root:index_change(root,lambda value:value['repositories'][1].update(snapshotSha256='0'*64)),True)
 check('storage prefix traversal rejected before reading',lambda root:index_change(root,lambda value:value['repositories'][1].update(storagePrefix='../private')),True)
 check('unknown canonical storage key rejected',lambda root:index_change(root,lambda value:value['repositories'][1].update(storagePrefix='repositories/deadbeef')),True)
 check('extra repository source mutation rejected',lambda root:(root/prefix/'source/README.md').write_text('mutated'),True)
 check('extra repository inventory mutation rejected',lambda root:(root/prefix/'data/source-allowlist.txt').write_text('private.txt\n'),True)
 check('extra routes mutation rejected',lambda root:(root/prefix/'data/routes.json').write_text('{}'),True)
 check('extra bounded table mutation rejected',lambda root:(root/prefix/'data/routes-bases.txt').write_text('/truss\n'),True)
 check('extra missing source rejected',lambda root:(root/prefix/'source/README.md').unlink(),True)
 check('every extra entry must have a qualified architecture',lambda root:shutil.rmtree(root/prefix/'data/architecture'),True,True,['codex-fixtures/field-guide'])
 check('extra entry missing catalog cannot advertise atlas',lambda root:(root/prefix/'data/architecture/catalog.json').unlink(),True,True,['codex-fixtures/field-guide'])
 def mutate_json(path,**changes):
  value=json.loads(path.read_bytes());value.update(changes);path.write_text(json.dumps(value))
 check('catalog owner accepts matching canonical GitHub URL',lambda root:mutate_json(root/prefix/'data/architecture/catalog.json',sourceRepository='https://github.com/codex-fixtures/field-guide'),public=True,approved=['codex-fixtures/field-guide'])
 check('missing required catalog arrays rejected',lambda root:(root/prefix/'data/architecture/catalog.json').write_text(json.dumps({'schema':'code-crawl-architecture-catalog-v1','sourceRepository':'codex-fixtures/field-guide','sourceCommit':'codex-fixtures/field-guide-commit','snapshotSha256':hashlib.sha256((root/prefix/'data/snapshot.ndjson').read_bytes()).hexdigest(),'evidence':[]})),True,True,['codex-fixtures/field-guide'])
 check('null catalog flow list rejected',lambda root:mutate_json(root/prefix/'data/architecture/catalog.json',flows=None),True,True,['codex-fixtures/field-guide'])
 check('missing flow steps array rejected',lambda root:mutate_json(root/prefix/'data/architecture/catalog.json',flows=[{'id':'flow','label':'Flow','summary':'Fixture','status':'declared','edges':[]}]),True,True,['codex-fixtures/field-guide'])
 check('missing guarantee premises array rejected',lambda root:mutate_json(root/prefix/'data/architecture/catalog.json',guarantees=[{'id':'claim','label':'Claim','property':'Fixture','status':'declared','scope':'repo:codex-fixtures/field-guide','evidenceIds':[]}]),True,True,['codex-fixtures/field-guide'])
 check('extra catalog source commit mismatch rejected',lambda root:mutate_json(root/prefix/'data/architecture/catalog.json',sourceCommit='another'),True,True,['codex-fixtures/field-guide'])
 check('extra root identity mismatch rejected',lambda root:mutate_json(root/prefix/'data/architecture/index.json',rootId='repo:other'),True,True,['codex-fixtures/field-guide'])
 check('missing immutable collection validator rejected',lambda root:(root/'publication/validate-collection.py').unlink(),True,True,['codex-fixtures/field-guide'])
 # A raw native snapshot can be a draft, but cannot be activated as an available atlas.
 draft=temp/'draft';fixture(draft,'finiteloop/truss',ready=False)
 try:release.validate(draft,require_routes=True,require_collection=True)
 except ValueError as error:
  assert 'no qualified architecture' in str(error);results.append(dict(name='raw snapshot draft cannot publish as a ready library atlas',passed=True,rejection=str(error)))
 else:raise AssertionError('raw snapshot draft published')
 # An already registered short route keeps its owner when another owner/name joins.
 left=temp/'left';right=temp/'right';fixture(left,'alpha/tools');fixture(right,'beta/tools');collection.build(left,[right]);receipt=collection.validate(left)
 index=json.loads((left/'data/repositories.json').read_bytes());assert [value['canonicalBasePath'] for value in index['repositories']]==['/tools','/repos/beta/tools'];assert index['repositories'][0]['aliases']==['/repos/alpha/tools'];results.append(dict(name='published canonical and qualified alias ownership survives same-slug merge',passed=True))
 # With no published owner, a freshly assembled ambiguous pair gets qualified routes only.
 fresh=temp/'fresh';fixture(fresh,'gamma/tools');(fresh/'data/repositories.json').unlink();collection.build(fresh,[right]);collection.validate(fresh)
 index=json.loads((fresh/'data/repositories.json').read_bytes());assert [value['canonicalBasePath'] for value in index['repositories']]==['/repos/gamma/tools','/repos/beta/tools'] and all(value['aliases']==[] for value in index['repositories']);results.append(dict(name='fresh unregistered ambiguous pair gets qualified-only namespaces',passed=True))
 # Existing qualified aliases survive unrelated additions, preserving shareable URLs.
 value=json.loads((pristine/'data/repositories.json').read_bytes());assert value['repositories'][0]['aliases']==['/repos/finiteloop/truss'];results.append(dict(name='existing owner-qualified aliases preserved on merge',passed=True))
report={'status':'passed','passed':len(results),'results':results}
if args.output:Path(args.output).write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
