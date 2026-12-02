#!/usr/bin/env python3
"""Independent HTTP interoperability and containment checks for a native server image."""
import argparse, hashlib, importlib.util, json, os, socket, subprocess, tempfile, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('binary');p.add_argument('--output');args=p.parse_args()
results=[]
def check(name,condition,**evidence):
 results.append({'name':name,'passed':bool(condition),**evidence})
 if not condition:raise AssertionError(name)
with tempfile.TemporaryDirectory(prefix='code-crawl-service-test-') as temp:
 root=Path(temp)
 (root/'web/dist/assets').mkdir(parents=True);(root/'data').mkdir();(root/'source/src').mkdir(parents=True)
 (root/'web/dist/index.html').write_text('<!doctype html><title>Code Crawl native</title><h1>Code Crawl</h1>')
 (root/'web/dist/assets/app.js').write_text('console.log("native")')
 meta=b'{"repo":"finiteloop/truss","commit":"fixture"}'
 (root/'data/meta.json').write_bytes(meta);(root/'data/analysis.json').write_text('{"status":"complete"}')
 (root/'data/snapshot.ndjson').write_text('{"kind":"header","repo":"finiteloop/truss"}\n{"kind":"summary","files":1,"complete":true,"semanticCompleteness":false}\n')
 (root/'data/source-allowlist.txt').write_text('src/main.truss\nsrc/link.truss\n')
 source=b'function main() -> UInt8 { 0 }\n';(root/'source/src/main.truss').write_bytes(source)
 (root/'source/src/link.truss').symlink_to('/etc/passwd')
 scope_key='7265706f3a7472757373'
 architecture=b'{"schema":"code-crawl-pyramid-v1","snapshotId":"fixture-a","rootKey":"7265706f3a7472757373"}'
 catalog=b'{"snapshotId":"fixture-a","observations":[],"behaviors":[]}'
 scope=b'{"key":"7265706f3a7472757373","snapshotId":"fixture-a","label":"Quoted \\"scope\\"","children":[]}'
 (root/'data/architecture/scopes').mkdir(parents=True)
 (root/'data/architecture/index.json').write_bytes(architecture)
 (root/'data/architecture/catalog.json').write_bytes(catalog)
 (root/f'data/architecture/scopes/{scope_key}.json').write_bytes(scope)
 (root/'data/architecture/scopes/abcd.json').symlink_to('/etc/passwd')
 book=json.dumps({'schema':'code-crawl-book-v1','edition':'fixture-edition','sourceCommit':'fixture','snapshotSha256':hashlib.sha256((root/'data/snapshot.ndjson').read_bytes()).hexdigest(),'chapters':[{'id':'chapter:meet-project'}]}).encode()
 chapter=b'{"schema":"code-crawl-chapter-v1","editionId":"fixture-edition","id":"chapter:meet-project","title":"Meet the project","sections":[]}'
 chapter_key='chapter:meet-project'.encode().hex()
 (root/'data/book/chapters').mkdir(parents=True)
 (root/'data/book/index.json').write_bytes(book)
 (root/f'data/book/chapters/{chapter_key}.json').write_bytes(chapter)
 (root/'data/book/chapters/abcd.json').symlink_to('/etc/passwd')
 long_key='ab'*1024
 # Build one component at a time: macOS PATH_MAX is smaller than the safe native
 # rooted-descriptor path limit. This checks the entire advertised key bound.
 components=[long_key[i:i+240] for i in range(0,len(long_key),240)]
 current=os.open(root/'data/architecture/scopes',os.O_RDONLY|os.O_DIRECTORY)
 try:
  for component in components[:-1]:
   os.mkdir(component,dir_fd=current)
   child=os.open(component,os.O_RDONLY|os.O_DIRECTORY,dir_fd=current);os.close(current);current=child
  leaf=os.open(components[-1]+'.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o644,dir_fd=current)
  with os.fdopen(leaf,'wb') as stream:stream.write(scope)
 finally:os.close(current)
 current=os.open(root/'data/book/chapters',os.O_RDONLY|os.O_DIRECTORY)
 try:
  for component in components[:-1]:
   os.mkdir(component,dir_fd=current)
   child=os.open(component,os.O_RDONLY|os.O_DIRECTORY,dir_fd=current);os.close(current);current=child
  leaf=os.open(components[-1]+'.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o644,dir_fd=current)
  with os.fdopen(leaf,'wb') as stream:stream.write(chapter)
 finally:os.close(current)
 escaped_path='src/quote "space".truss';escaped_source=b'// exact UTF-8 and quotes: "source" \xe2\x9c\x93\n'
 (root/'source'/escaped_path).write_bytes(escaped_source)
 with (root/'data/source-allowlist.txt').open('a') as inventory:inventory.write(escaped_path+'\n')
 spec=importlib.util.spec_from_file_location('route_builder',Path(__file__).resolve().parents[1]/'deploy/build-routes.py')
 route_builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(route_builder);route_builder.build(root)
 spec=importlib.util.spec_from_file_location('collection_builder',Path(__file__).resolve().parents[1]/'deploy/build-collection.py')
 collection_builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(collection_builder);collection_builder.build(root)
 with socket.socket() as pick:pick.bind(('127.0.0.1',0));port=pick.getsockname()[1]
 proc=subprocess.Popen([str(Path(args.binary).resolve()),str(port),str(root),str(root/'source')],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
 base=f'http://127.0.0.1:{port}'
 def request(target,method='GET'):
  try:
   with urllib.request.urlopen(urllib.request.Request(base+target,method=method),timeout=3) as r:return r.status,r.read(),dict(r.headers)
  except urllib.error.HTTPError as e:return e.code,e.read(),dict(e.headers)
 try:
  for attempt in range(100):
   if proc.poll() is not None:raise RuntimeError(proc.stderr.read().decode())
   try:
    if request('/healthz')[0]==200:break
   except OSError:pass
   time.sleep(.03)
  else:raise RuntimeError('service did not become ready')
  for target,expected in [('/',200),('/?tab=source&file=src%2Fmain.truss&line=1',200),('/index.html?tab=map&file=src%2Fmain.truss&zoom=1.25',200),('/?scope='+scope_key+'&snapshot=fixture-a',200),('/assets/app.js',200),('/api/meta',200),('/api/snapshot',200),('/healthz',200),('/api/source?path=src/main.truss',200),('/api/source?path=../etc/passwd',403),('/api/source?path=src/link.truss',404),('/api/source?path=src%2fmain.truss',200),('/api/source?path=%252e%252e/etc/passwd',403),('/api/source?path=src/main.truss%00',403),('/assets/../data/meta.json',404),('/unknown',404)]:
   status,body,headers=request(target);check(target,status==expected,status=status,bytes=len(body))
   if target=='/api/source?path=src/main.truss':check('source exact bytes',body==source,sha256=hashlib.sha256(body).hexdigest())
   if target=='/':check('response security headers',headers.get('X-Content-Type-Options')=='nosniff' and "script-src 'self'" in headers.get('Content-Security-Policy','') and 'frame-ancestors' in headers.get('Content-Security-Policy','') and 'no-transform' in headers.get('Cache-Control',''))
   if target.startswith('/?') or target.startswith('/index.html?'):check('deep link serves application HTML',body==(root/'web/dist/index.html').read_bytes())
  routes_bytes=(root/'data/routes.json').read_bytes()
  for target,expected in [('/api/routes',200),('/truss',200),('/truss/',200),('/repos/finiteloop/truss',200),('/truss/chapters/meet-project',200),('/repos/finiteloop/truss/chapters/meet-project?route=learn',200),('/truss/explore?lens=relations',200),('/truss/explore/repo/truss',200),('/truss/source/src/main.truss',200),('/truss/reference',200),('/truss/reference/glossary',200),('/truss/reference/sources',200),('/truss/reference/evidence',200),('/truss/reference/edition',200),('/wrong-repo',404),('/truss-other',404),('/repos/wrong/truss',404),('/truss/chapters/unknown',200),('/truss/chapters/not--a-slug',404),('/truss/chapters/../source',404),('/truss/chapters/extra/segment',404),('/truss/chapters/nested%2fsegment',400),('/truss/reference/source',404),('/truss/explore/repo/wrong',404),('/truss/explore/unknown/truss',404),('/truss/source/src/link.truss',404),('/truss/source/.env',404),('/truss/source/../etc/passwd',404),('/truss/source/src%2Fmain.truss',400),('/truss/source/src%252Fmain.truss',400),('/truss/source/src\\main.truss',400),('/truss/%61pi/meta',404),('/truss/assets/app.js',404),('/api/routes?repo=another',404),('/assets/missing.js',404),('/assets/%2e%2e/data/meta.json',404)]:
   status,body,headers=request(target);check('native friendly route '+target,status==expected,status=status)
   if expected==200:
    expected_body=routes_bytes if target=='/api/routes' else (root/'web/dist/index.html').read_bytes()
    check('friendly exact artifact '+target,body==expected_body)
    status,body,headers=request(target,'HEAD');check('friendly HEAD '+target,status==200 and body==b'' and int(headers['Content-Length'])==len(expected_body))
  status,_,_=request('/truss/source/'+urllib.parse.quote(escaped_path,safe='/'));check('friendly escaped source path',status==200)
  status,body,headers=request('/api/meta','HEAD');check('HEAD metadata',status==200 and body==b'' and int(headers['Content-Length'])==len(meta))
  for target,expected in [('/api/architecture',architecture),('/api/catalog',catalog),('/api/scope?id='+scope_key,scope),('/api/scope?id='+long_key,scope)]:
   status,body,headers=request(target);check('lazy artifact '+target[:70],status==200 and body==expected and headers.get('Content-Type')=='application/json; charset=utf-8',bytes=len(body),sha256=hashlib.sha256(body).hexdigest())
   status,body,headers=request(target,'HEAD');check('HEAD lazy artifact '+target[:70],status==200 and body==b'' and int(headers['Content-Length'])==len(expected))
  for key in ['', 'ABCDEF', 'abc', 'gg', '../meta', '%61%62', '%2561%2562', 'ab/cd', 'ab&snapshot=fixture-b', 'ab#fragment', 'ab'*1025]:
   # A raw fragment is stripped by URL clients, so encode it to test rejection on the wire.
   key=key.replace('#','%23')
   check('invalid scope '+key[:70],request('/api/scope?id='+key)[0]==400)
  check('unknown valid scope unavailable',request('/api/scope?id=deadbeef')[0]==404)
  check('scope symlink containment',request('/api/scope?id=abcd')[0]==404)
  for prefix in ['/api','/api/repositories/'+'finiteloop/truss'.encode().hex()]:
   for suffix in ['/analysis','/book','/book?edition=another','/chapter','/chapter?id='+chapter_key,'/chapter?id=abcd','/chapter?id='+long_key]:
    for method in ['GET','HEAD']:
     status,body,_=request(prefix+suffix,method)
     check('retired analysis artifact '+method+' '+(prefix+suffix)[:95],status==404 and body==(b'' if method=='HEAD' else b'Request unavailable\n'))
  status,body,_=request('/api/source?path='+urllib.parse.quote(escaped_path,safe=''))
  check('escaped source exact UTF-8 bytes',status==200 and body==escaped_source,sha256=hashlib.sha256(body).hexdigest())
  (root/'data/architecture/index.json').unlink();check('missing hierarchy is unavailable',request('/api/architecture')[0]==503)
  (root/'data/architecture/catalog.json').unlink();check('missing catalog is unavailable',request('/api/catalog')[0]==503)
  check('write method rejected',request('/api/meta','POST')[0]==405)
  # Rejecting a method must finish its response and permit late body framing
  # to drain before close. Immediate retirement reset/truncated empty-chunk POSTs.
  def rejected_wire(method,framing,body,delay):
   started=time.monotonic();reply=b''
   with socket.create_connection(('127.0.0.1',port),timeout=2) as wire:
    wire.settimeout(2);wire.sendall(method+b' /api/meta HTTP/1.1\r\nHost: localhost\r\n'+framing+b'Connection: close\r\n\r\n')
    if delay:time.sleep(delay)
    if body:wire.sendall(body)
    while True:
     piece=wire.recv(4096)
     if not piece:break
     reply+=piece
   head,received=reply.split(b'\r\n\r\n',1);length=int(next(line.split(b':',1)[1] for line in head.split(b'\r\n') if line.lower().startswith(b'content-length:')))
   return int(head.split(b' ',2)[1]),received,length,time.monotonic()-started,reply.count(b'HTTP/1.1 ')
  for label,method,framing,body,expected in [('chunked-empty POST',b'POST',b'Transfer-Encoding: chunked\r\n',b'0\r\n\r\n',405),('body-bearing POST',b'POST',b'Content-Length: 1\r\n',b'x',413),('body-bearing GET',b'GET',b'Transfer-Encoding: chunked\r\n',b'0\r\n\r\n',400)]:
   for delay in [0,.002,.02,.1]:
    for repeat in range(4):
     status,received,length,elapsed,responses=rejected_wire(method,framing,body,delay)
     check(f'graceful rejected response {label} delay={delay} repeat={repeat}',status==expected and received==b'Request unavailable\n' and len(received)==length and responses==1 and elapsed<1.5,status=status,bytes=len(received),elapsedSeconds=elapsed)
  status,received,length,elapsed,responses=rejected_wire(b'POST',b'Transfer-Encoding: chunked\r\n',b'0\r\n\r\nGET /api/meta HTTP/1.1\r\nHost: localhost\r\n\r\n',.02)
  check('post-response discard never executes a pipelined request',status==405 and responses==1 and received==b'Request unavailable\n')
  status,received,length,elapsed,responses=rejected_wire(b'POST',b'Transfer-Encoding: chunked\r\n',b'',0)
  check('absolute rejected-body drain deadline',status==405 and .15<=elapsed<1.5,elapsedSeconds=elapsed)
  rejected=socket.create_connection(('127.0.0.1',port));rejected.sendall(b'POST /api/meta HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n')
  started=time.monotonic();status,_,_=request('/healthz');elapsed=time.monotonic()-started;check('rejected body drain leaves second peer available',status==200 and elapsed<1,elapsedSeconds=elapsed);rejected.close()
  (root/'data/meta.json').unlink();check('missing metadata is unready',request('/healthz')[0]==503);(root/'data/meta.json').write_bytes(meta)
  payload=(b'{"kind":"fixture","payload":"'+b'x'*1000+b'"}\n')*1024+b'{"kind":"summary","files":1,"complete":true,"semanticCompleteness":false}\n'
  (root/'data/snapshot.ndjson').write_bytes(payload)
  status,body,_=request('/api/snapshot');check('large snapshot exact bytes',status==200 and body==payload,bytes=len(body),sha256=hashlib.sha256(body).hexdigest())
  (root/'data/snapshot.ndjson').write_text('{"kind":"header"}\n');check('partial snapshot is unready',request('/healthz')[0]==503 and request('/api/snapshot')[0]==503);(root/'data/snapshot.ndjson').write_bytes(payload)
  slow=socket.create_connection(('127.0.0.1',port));slow.sendall(b'GET / HTTP/1.1\r\n')
  start=time.monotonic();status,_,_=request('/healthz');elapsed=time.monotonic()-start
  check('stalled peer isolation',status==200 and elapsed<2,elapsedSeconds=elapsed)
  slow.settimeout(6.5);check('absolute stalled peer deadline',slow.recv(1)==b'',elapsedSeconds=time.monotonic()-start);slow.close()
  raw=socket.create_connection(('127.0.0.1',port));raw.sendall(b'GET / HTTP/1.1\r\nX-Test: '+b'x'*17000)
  raw.settimeout(3);reply=raw.recv(2048);check('oversized head rejected',reply.startswith(b'HTTP/1.1 431'));raw.close()
 finally:
  proc.terminate()
  try:proc.wait(timeout=3)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report={'binary':str(Path(args.binary).resolve()),'binarySha256':hashlib.sha256(Path(args.binary).read_bytes()).hexdigest(),'passed':len(results),'results':results}
if args.output:Path(args.output).write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
