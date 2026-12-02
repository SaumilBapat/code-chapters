#!/usr/bin/env python3
"""Native two-repository HTTP fixture: registered identity, isolation, strict paths."""
import argparse,concurrent.futures,hashlib,importlib.util,json,os,socket,subprocess,tempfile,time,urllib.error,urllib.request
from pathlib import Path
project=Path(__file__).resolve().parents[1]
def module(name,filename):
 spec=importlib.util.spec_from_file_location(name,project/'deploy'/filename);value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value
routes=module('routes','build-routes.py');collection=module('collection','build-collection.py')
p=argparse.ArgumentParser();p.add_argument('binary');p.add_argument('--output');args=p.parse_args();results=[]
def check(name,passed,**evidence):
 results.append(dict(name=name,passed=bool(passed),**evidence))
 if not passed:raise AssertionError(name)
def fixture(root,repository,label,root_id,source):
 (root/'data/architecture/scopes').mkdir(parents=True);(root/'source/src').mkdir(parents=True);(root/'web/dist').mkdir(parents=True)
 (root/'web/dist/index.html').write_text('<!doctype html><title>Repository library fixture</title>')
 (root/'source/src/main.truss').write_bytes(source);sha=hashlib.sha256(source).hexdigest()
 snapshot=(json.dumps({'kind':'file','id':'file:src/main.truss','path':'src/main.truss','sha256':sha},separators=(',',':'))+'\n'+json.dumps({'kind':'summary','files':1,'complete':True},separators=(',',':'))+'\n').encode()
 (root/'data/snapshot.ndjson').write_bytes(snapshot);snapshot_sha=hashlib.sha256(snapshot).hexdigest()
 (root/'data/source-allowlist.txt').write_text('src/main.truss\n');(root/'data/meta.json').write_text(json.dumps({'repo':repository,'name':label,'commit':repository+'-commit','coverage':{'files':1}}));(root/'data/analysis.json').write_text('{"status":"completed"}')
 root_key=root_id.encode().hex();file_key='file:src/main.truss'.encode().hex()
 (root/'data/architecture/index.json').write_text(json.dumps({'schema':'code-crawl-hierarchy-v1','rootKey':root_key,'snapshotSha256':snapshot_sha}))
 for identity,parent,children in [(root_id,None,[{'key':file_key}]),('file:src/main.truss',root_key,[])]:
  key=identity.encode().hex();(root/f'data/architecture/scopes/{key}.json').write_text(json.dumps({'schema':'code-crawl-scope-v1','snapshotSha256':snapshot_sha,'node':{'id':identity,'key':key,'parentKey':parent},'children':children}))
 routes.build(root);collection.build(root)
 return collection.key_for(repository),snapshot_sha
with tempfile.TemporaryDirectory(prefix='code-crawl-two-repos-') as temp:
 temp=Path(temp);root=temp/'collection';extra=temp/'field-guide'
 akey,asha=fixture(root,'finiteloop/truss','Truss','repo:truss',b'// Truss-only source\n')
 bkey,bsha=fixture(extra,'codex-fixtures/field-guide','Field Guide','repo:field-guide',b'// Field Guide owned synthetic fixture\n')
 collection.build(root,[extra]);receipt=collection.validate(root);check('two independently qualified source cohorts',receipt['repositories']==2)
 live=temp/'live'
 art={'diagram.png':(b'\x89PNG\r\n\x1a\n'+b'fixture-a','image/png'),
      'diagram.jpg':(b'\xff\xd8\xff'+b'fixture-a','image/jpeg'),
      'diagram.webp':(b'RIFF\x00\x00\x00\x00WEBP'+b'fixture-a','image/webp')}
 for key in [akey,bkey,'deadbeef']:
  (live/key/'assets').mkdir(parents=True)
  (live/key/'book.json').write_text(json.dumps({'revision':1,'key':key}))
 for name,(payload,_) in art.items():
  (live/akey/'assets'/name).write_bytes(payload)
 (live/bkey/'assets/diagram.png').write_bytes(art['diagram.png'][0]+b'-other-repository')
 (live/akey/'assets/link.png').symlink_to(live/bkey/'assets/diagram.png')
 (live/akey/'assets/unsupported.svg').write_text('<svg/>')
 with (live/akey/'assets/oversize.png').open('wb') as oversized:oversized.truncate(8*1024*1024+1)
 with socket.socket() as pick:pick.bind(('127.0.0.1',0));port=pick.getsockname()[1]
 proc=subprocess.Popen([str(Path(args.binary).resolve()),str(port),str(root),str(root/'source')],stdout=subprocess.PIPE,stderr=subprocess.PIPE,env={**os.environ,'CODE_CRAWL_LIVE_BOOK_ROOT':str(live)})
 def request(target,method='GET'):
  try:
   with urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}'+target,method=method),timeout=3) as r:return r.status,r.read(),dict(r.headers)
  except urllib.error.HTTPError as e:return e.code,e.read(),dict(e.headers)
 try:
  for attempt in range(100):
   if proc.poll() is not None:raise RuntimeError(proc.stderr.read().decode())
   try:
    if request('/healthz')[0]==200:break
   except OSError:pass
   time.sleep(.03)
  else:raise RuntimeError('native fixture did not start')
  status,body,_=request('/api/repositories');index=json.loads(body);check('native repository collection exact bytes',status==200 and body==(root/'data/repositories.json').read_bytes() and len(index['repositories'])==2 and index['defaultRepositoryKey']==akey)
  for key,base,repo,sha,expected_source in [(akey,'/truss','finiteloop/truss',asha,b'// Truss-only source\n'),(bkey,'/field-guide','codex-fixtures/field-guide',bsha,b'// Field Guide owned synthetic fixture\n')]:
   api='/api/repositories/'+key
   status,body,_=request(api+'/meta');check('scoped metadata '+repo,status==200 and json.loads(body)['repo']==repo)
   status,body,_=request(api+'/routes');manifest=json.loads(body);check('scoped route manifest '+repo,status==200 and manifest['repository']==repo and manifest['snapshotSha256']==sha)
   status,body,_=request(api+'/source?path=src/main.truss');check('same source path isolated by repository '+repo,status==200 and body==expected_source,sha256=hashlib.sha256(body).hexdigest())
   status,body,_=request(api+'/snapshot');check('scoped snapshot exact cohort '+repo,status==200 and hashlib.sha256(body).hexdigest()==sha)
   for suffix in ['', '/explore','/explore/repo/'+base[1:],'/source/src/main.truss']:
    status,body,headers=request(base+suffix);check('native direct/reload SPA '+base+suffix,status==200 and body==(root/'web/dist/index.html').read_bytes())
    status,head,headers=request(base+suffix,'HEAD');check('native direct HEAD '+base+suffix,status==200 and head==b'' and int(headers['Content-Length'])==len(body))
   for legacy_path in [base+'/live',base+'/live/',base+'/live?view=read','/repos/'+repo+'/live']:
    for method in ['GET','HEAD']:
     status,_,headers=request(legacy_path,method)
     check('retired live URL returns 404 '+method+' '+legacy_path,status==404 and 'Location' not in headers)
   status,_,_=request(api+'/scope?id='+('repo:'+base[1:]).encode().hex());check('scoped root artifact '+repo,status==200)
   other_root='repo:field-guide' if repo=='finiteloop/truss' else 'repo:truss'
   status,_,_=request(api+'/scope?id='+other_root.encode().hex());check('cross-repository scope unavailable '+repo,status==404)
   status,_,_=request(base+'/explore/repo/'+other_root.split(':',1)[1]);check('cross-repository friendly scope unavailable '+repo,status==404)
   check('reference bookmark opens reader without an archived route '+repo,request(base+'/reference/sources')[0]==200)
   check('chapter bookmark opens reader without an archived route '+repo,request(base+'/chapters/meet-project')[0]==200)
   check('retired book artifact unavailable '+repo,request(api+'/book')[0]==404)
   check('retired analysis artifact unavailable '+repo,request(api+'/analysis')[0]==404)
   status,body,headers=request(api+'/live-book')
   check('exact live book with fresh-cache policy '+repo,status==200 and body==(live/key/'book.json').read_bytes() and headers['Cache-Control']=='no-store' and headers['Content-Type']=='application/json; charset=utf-8')
   status,head,headers=request(api+'/live-book','HEAD');check('live book HEAD '+repo,status==200 and head==b'' and int(headers['Content-Length'])==len(body))
   status,body,_=request(api+'/live-book/assets/diagram.png');check('same live asset name isolated '+repo,status==200 and body==(live/key/'assets/diagram.png').read_bytes())
  api='/api/repositories/'+akey+'/live-book'
  book_path=live/akey/'book.json'
  replacement=book_path.with_suffix('.next')
  replacement.write_text(json.dumps({'revision':2,'key':akey}));replacement.replace(book_path)
  check('atomic live book replacement needs no native restart',json.loads(request(api)[1])['revision']==2)
  book_path.unlink()
  for method in ['GET','HEAD']:
   status,body,headers=request(api,method)
   check('absent live book is optional '+method,status==204 and body==b'' and 'Content-Length' not in headers and headers['Cache-Control']=='no-store')
  for name,(payload,mime) in art.items():
   status,body,headers=request(api+'/assets/'+name)
   check('live asset response '+name,status==200 and body==payload and headers['Content-Type']==mime and headers['Cache-Control']=='no-store')
   status,head,headers=request(api+'/assets/'+name,'HEAD');check('live asset HEAD '+name,status==200 and head==b'' and int(headers['Content-Length'])==len(payload))
  for target in ['/api/live-book','/api/repositories/deadbeef/live-book',api+'?chapter=1',api+'/assets/diagram.png?alt=1',api+'/assets/link.png',api+'/assets/unsupported.svg',api+'/assets/oversize.png','/not-a-repository/live']:
   check('live book selector rejected '+target,request(target)[0]==404)
  check('live book write rejected',request(api,'POST')[0]==405)
  for target,expected in [('/unknown',404),('/api/repositories/deadbeef/meta',404),('/api/repositories/'+bkey+'/repositories',404),('/api/repositories/'+bkey+'/../meta',404),('/api/repositories/%2e%2e/meta',404),('/field-guide/source/src%2Fmain.truss',400),('/field-guide/source/%252e%252e/etc/passwd',400),('/field-guide/source/../data/meta.json',404),('/field-guide/chapters/bad--slug',404),('/repos/codex-fixtures/field-guide',200),('/repos/finiteloop/field-guide',404),('/api/routes?repo=field-guide',404)]:
   status,_,_=request(target);check('strict collection path '+target,status==expected,status=status)
  def raw_status(target):
   with socket.create_connection(('127.0.0.1',port),timeout=3) as wire:
    wire.sendall(b'GET '+target.encode()+b' HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
    return int(wire.recv(2048).split(b' ',2)[1])
  for target,expected in [('/field-guide/source/src/main.truss%00',400),('/field-guide/source/src%5cmain.truss',400),('/field-guide/source/src%2fmain.truss',400),('/field-guide/explore/file/src%2fmain.truss',400),('/field-guide/source//src/main.truss',404),('/field-guide/source/docs/../src/main.truss',404),('/field-guide/source/src/main.truss#L1',400),('/api/repositories/'+bkey+'/source?path=src%252Fmain.truss',403)]:
   check('raw target containment '+target,raw_status(target)==expected)
  for name in ['../book.json','nested/diagram.png','diagram%2epng','%2e%2e%2fdiagram.png']:
   check('live asset requires one literal filename '+name,raw_status(api+'/assets/'+name)==404)
  def concurrent_read(item):
   key,expected=item;status,body,_=request('/api/repositories/'+key+'/source?path=src/main.truss');return status==200 and body==expected
  jobs=[(akey,b'// Truss-only source\n'),(bkey,b'// Field Guide owned synthetic fixture\n')]*32
  with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:verified=list(pool.map(concurrent_read,jobs))
  check('concurrent alternating repository reads preserve exact same-path source isolation',all(verified),requests=len(jobs),concurrency=4,explicitRetries=0)
  status,body,_=request('/api/meta');check('legacy metadata remains explicit default',status==200 and json.loads(body)['repo']=='finiteloop/truss')
  status,body,_=request('/api/source?path=src/main.truss');check('legacy source remains default bytes',status==200 and body==b'// Truss-only source\n')
 finally:
  proc.terminate()
  try:proc.wait(timeout=3)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report={'status':'passed','binarySha256':hashlib.sha256(Path(args.binary).read_bytes()).hexdigest(),'passed':len(results),'fixture':'owned synthetic two-repository HTTP contract fixture, not a repository crawl','results':results}
if args.output:Path(args.output).write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
