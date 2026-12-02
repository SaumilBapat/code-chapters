#!/usr/bin/env python3
"""Standalone stdlib publication audit for one repository-book edition (Python3.9+)."""
import argparse,hashlib,json,re,sys
from pathlib import Path

def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def routed(root,key):
 assert re.fullmatch(r'(?:[0-9a-f]{2}){1,1024}',key),'noncanonical book key'
 parts=[key[i:i+240]for i in range(0,len(key),240)]
 return root.joinpath(*parts[:-1],parts[-1]+'.json')
def read(path):
 assert not any(p.is_symlink()for p in [path]+list(path.parents)), 'symlink artifact path'
 assert path.is_file()and not path.is_symlink(),'missing or symlink artifact: '+str(path)
 return json.loads(path.read_text())
def wordcount(ch):return sum(len(b.get('text','').split())for s in ch['sections']for b in s['blocks']if b['type']=='paragraph')
def walk(value):
 if isinstance(value,dict):
  yield value
  for child in value.values():yield from walk(child)
 elif isinstance(value,list):
  for child in value:yield from walk(child)
def validate_walkthrough(block, evidence):
    assert block["title"] and block["introduction"], "missing walkthrough introduction"
    cases = block["cases"]
    assert 1 <= len(cases) <= 4 and len({c["id"] for c in cases}) == len(cases), "invalid walkthrough cases"
    for case in cases:
        provenance = case["provenance"]
        assert provenance in ("illustrative", "source-inferred", "observed"), "invalid walkthrough provenance"
        assert case["label"] and case["outcome"], "missing walkthrough outcome"
        if provenance == "observed":
            assert any(evidence[e].get("kind") == "experiment" and evidence[e].get("receipt")
                       for e in case["evidenceIds"]), "observed walkthrough needs experiment evidence"
        steps = case["steps"]
        assert 1 <= len(steps) <= 10 and len({step["id"] for step in steps}) == len(steps), "invalid walkthrough steps"
        for step in steps:
            assert step["title"] and step["explanation"], "empty walkthrough step"
            anchor = evidence.get(step.get("sourceEvidenceId"))
            assert anchor and anchor.get("fileKey"), "walkthrough step needs source"
            assert all(type(line) is int and anchor["line"] <= line <= anchor["endLine"]
                       for line in step.get("focusLines", [])), "walkthrough highlights outside source excerpt"
            assert all(v["label"] and v["value"] for v in step.get("state", [])), "empty walkthrough state"
        if "prediction" in case:
            prediction = case["prediction"]
            choices = prediction["choices"]
            ids = {choice["id"] for choice in choices}
            assert prediction["question"] and 2 <= len(choices) <= 5 and len(ids) == len(choices), "invalid prediction"
            assert prediction["answerId"] in ids, "invalid prediction answer"

def validate(bundle,book_root=None):
 data=bundle/'data';book_root=book_root or data/'book';index=read(book_root/'index.json');meta=read(data/'meta.json');cat_path=data/'architecture/catalog.json';cat=read(cat_path)
 assert index['schema']=='code-crawl-book-v1'
 assert index['sourceRepository']==meta['repo']==cat['sourceRepository'].removeprefix('https://github.com/').removesuffix('.git').rstrip('/'),'mixed source repository'
 assert index['sourceCommit']==meta['commit']==cat['sourceCommit'],'mixed source commit'
 snapshot=digest(data/'snapshot.ndjson');assert index['snapshotSha256']==snapshot,'mixed snapshot'
 assert index['catalogSha256']==digest(cat_path),'mixed catalog'
 assert isinstance(index['edition'],str)and index['edition'],'missing edition'
 generated=index['review']['status']=='generated-source-model'
 expected_editorial='generated' if generated else 'reviewed'
 assert index['review']['status'] in ('reviewed-source-model','generated-source-model') and index['review']['editorialStatus']==expected_editorial
 assert index['review']['sourceValidation']=='passed'
 if generated:
  assert re.fullmatch(r'[0-9a-f]{64}',index['review']['contextSha256']),'missing guide context identity'
 assert 1<=len(index['orientation']['nodes'])<=5,'orientation density'
 assert len(index['introduction'])>=1 and len(' '.join(index['introduction'][:2]).split())<=65,'opening too dense'
 summaries=index['chapters'];assert len(summaries)>=1 and len(summaries)==index['coverage']['authoredChapters'],'incomplete reference book'
 ids=[c['id']for c in summaries];keys=[c['key']for c in summaries]
 assert len(set(ids))==len(ids)and len(set(keys))==len(keys),'duplicate chapter'
 retired=index.get('previousChapterSlugs',[])
 assert len(retired)<=80 and len(retired)==len(set(retired)),'invalid prior chapter list'
 assert all(re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',slug) and 'chapter:'+slug not in ids
            for slug in retired),'invalid prior chapter path'
 assert index['coverage']['inventoryFiles']==meta['coverage']['files']and index['coverage']['lexicallyAnalyzedFiles']==meta['coverage']['analyzed'],'coverage mismatch'
 assert index['coverage']['indexedOtherFiles']==meta['coverage']['unsupported']+meta['coverage'].get('excluded',0),'indexed coverage mismatch'
 assert [c['number']for c in summaries]==list(range(1,len(summaries)+1)),'invalid reading order'
 concepts={c['id']:c for c in index['concepts']};assert len(concepts)==len(index['concepts'])
 claims={c['id']:c for c in index['claims']};assert len(claims)==len(index['claims'])
 evidence={e['id']:e for e in cat['evidence']+index.get('evidence',[])}
 assert len(evidence)==len(cat['evidence'])+len(index.get('evidence',[])),'duplicate evidence'
 flows={f['id']:f for f in cat['flows']};findings={o['id']:o for o in cat['observations']};guarantees={g['id']:g for g in cat['guarantees']};changes={c['id']:c for c in index['changes']}
 assert generated or changes,'missing contribution recipes'
 chapters=[];scopes=set();anchors=set();paragraphs={};blocktypes={'paragraph','list','concepts','diagram','flow','source','finding','guarantee','change','checkpoint','note','explore','deep-dive','walkthrough'}
 source_cache={};scope_cache={}
 def native_scope(id,key=None):
  if key is None:key=id.encode().hex()
  assert key==id.encode().hex(),'scope identity mismatch'
  if key not in scope_cache:scope_cache[key]=read(routed(data/'architecture/scopes',key))
  s=scope_cache[key];assert s['snapshotSha256']==snapshot and s['node']['id']==id and s['node']['key']==key,'stale native scope'
  scopes.add(id)
 def source_evidence(e):
  if not e.get('fileKey'):return
  path=e.get('file')or e.get('path');assert path and not Path(path).is_absolute()and '..'not in Path(path).parts,'invalid source path'
  full=bundle/'source'/path;assert not any(p.is_symlink()for p in [full]+list(full.parents)), 'symlink cited source path'
  assert full.is_file()and not full.is_symlink(),'missing cited source'
  if path not in source_cache:source_cache[path]=full.read_bytes()
  raw=source_cache[path];assert hashlib.sha256(raw).hexdigest()==e['sha256'],'changed cited source: '+path
  lines=raw.decode('utf-8').splitlines();a=e['line'];b=e.get('endLine')or a;assert 1<=a<=b<=len(lines),'invalid source span'
  assert '\n'.join(lines[a-1:b])==e['excerpt'],'incorrect source excerpt: '+e['id']
  assert e['fileKey']==('file:'+path).encode().hex(),'file key mismatch'
  native_scope('file:'+path,e['fileKey']);assert scope_cache[e['fileKey']]['node']['source']['sha256']==e['sha256'],'native/source hash mismatch';anchors.add((path,a,b))
  url=e.get('sourceUrl')
  if index['sourceRepository'].startswith('local:') and generated:
   assert not url,'local source has an external citation'
  else:
   assert url and url.startswith('https://github.com/'+index['sourceRepository']+'/blob/'+index['sourceCommit']+'/'),'unversioned citation'
 def check_refs(obj):
  for e in obj.get('evidenceIds',[]):assert e in evidence,'missing evidence '+e
  for c in obj.get('claimIds',[]):assert c in claims,'missing claim '+c
  for c in obj.get('conceptIds',[]):assert c in concepts,'missing concept '+c
  for field,mapping in [('evidenceId',evidence),('sourceEvidenceId',evidence),('flowId',flows),('observationId',findings),('guaranteeId',guarantees),('changeId',changes)]:
   if obj.get(field):assert obj[field]in mapping,'missing '+field
  if obj.get('scopeId'):native_scope(obj['scopeId'],obj.get('scopeKey'))
  for id in obj.get('scopeIds',[]):native_scope(id)
 for obj in walk(index):check_refs(obj)
 for e in evidence.values():source_evidence(e)
 for c in concepts.values():
  assert c['chapterId']in ids and c['definition'].strip(),'missing concept introduction'
  for prerequisite in c['prerequisiteConceptIds']:
   assert prerequisite in concepts
   assert ids.index(concepts[prerequisite]['chapterId'])<=ids.index(c['chapterId']),'definition before prerequisite'
  check_refs(c)
 def concept_dag(id,active,done):
  assert id not in active,'concept cycle must be introduced as a named group'
  if id in done:return
  active.add(id)
  for other in concepts[id]['prerequisiteConceptIds']:concept_dag(other,active,done)
  active.remove(id);done.add(id)
 done=set()
 for id in concepts:concept_dag(id,set(),done)
 for route in index['routes']:
  assert route['id']in ['learn','overview','change']and route['chapterIds']
  assert len(set(route['chapterIds']))==len(route['chapterIds'])
  assert all(c in ids for c in route['chapterIds'])
 assert next(r for r in index['routes']if r['id']=='learn')['chapterIds']==ids
 for claim in claims.values():
  assert claim['evidenceIds']and claim['classification']in ['documented-intent','reviewed-interpretation','source-inferred','experiment-result','declared-property']
  check_refs(claim)
 for change in changes.values():assert change['steps']and change['checks']and change['evidenceIds'];check_refs(change)
 for number,summary in enumerate(summaries,1):
  id=summary['id'];key=summary['key'];assert key==id.encode().hex()
  ch=read(routed(book_root/'chapters',key));chapters.append(ch)
  assert ch['schema']=='code-crawl-chapter-v1'and ch['id']==id and ch['key']==key
  for field in ['edition','sourceCommit','snapshotSha256']:assert ch[field]==index[field],'chapter '+field+' mismatch'
  for field in ['number','title','question','summary','objectives','prerequisiteConceptIds','introducesConceptIds']:assert ch[field]==summary[field],'summary mismatch'
  assert ch['number']==number and ch['objectives']and ch['recap']and ch['nextQuestion']
  assert all(isinstance(ch[k],str)and ch[k].strip()for k in ['title','question','summary','nextQuestion']),'empty chapter contract'
  assert ch['previousChapterId']==(ids[number-2]if number>1 else None)
  assert ch['nextChapterId']==(ids[number]if number<len(summaries)else None)
  assert ch['review']['editorialStatus']==expected_editorial and ch['review']['sourceValidation']=='passed'
  if generated:assert ch['review']==index['review'],'chapter guide provenance differs from index'
  words=wordcount(ch);assert words>=(1 if generated else 180),'chapter lacks teaching prose: '+id
  assert ch.get('paragraphWordCount')==words,'word count mismatch'
  for concept in ch['prerequisiteConceptIds']:assert concept in concepts and ids.index(concepts[concept]['chapterId'])<number-1,'prerequisite introduced too late'
  for concept in ch['introducesConceptIds']:assert concepts[concept]['chapterId']==id,'wrong introduction chapter'
  section_ids=[s['id']for s in ch['sections']];assert len(set(section_ids))==len(section_ids)
  blockids=[]
  for sec in ch['sections']:
   assert sec['title']and sec['blocks']
   for block in sec['blocks']:
    assert block['type']in blocktypes;blockids.append(block['id'])
    if block['type']=='paragraph':
     text=block['text'].strip();assert len(text)>20
     if text in paragraphs:assert paragraphs[text]==id,'repeated chapter prose'
     paragraphs[text]=id
     for cid in block.get('claimIds',[]):assert claims[cid]['text']==text,'claim prose mismatch'
    if block['type']=='diagram':
     nodes={n['id']for n in block['nodes']};assert len(nodes)==len(block['nodes'])
     assert all(e['from']in nodes and e['to']in nodes and e['label']for e in block['edges']),'broken diagram'
    if block['type']=='walkthrough':validate_walkthrough(block,evidence)
    if block['type']=='checkpoint':assert block['question']and block['answer']
    if block['type']=='deep-dive':assert block['paragraphs']and block['summary']
    for obj in walk(block):check_refs(obj)
  assert len(set(blockids))==len(blockids),'duplicate block id'
  assert ch['sourceDependencies'],'chapter has no source support'
  for dep in ch['sourceDependencies']:
   assert dep['evidenceId']in evidence
   e=evidence[dep['evidenceId']];assert (dep['file'],dep['sha256'],dep['line'],dep['endLine'])==(e['file'],e['sha256'],e['line'],e['endLine'])
 # The dependency index must exactly reflect emitted chapters, not just an editorial status bit.
 expected=sorted(json.dumps(dict(d,chapterId=ch['id']),sort_keys=True)for ch in chapters for d in ch['sourceDependencies'])
 actual=sorted(json.dumps(d,sort_keys=True)for d in index['dependencyIndex']['chapterDependencies']);assert expected==actual,'incomplete freshness dependencies'
 serialized=json.dumps([e['receipt'] for e in index.get('evidence',[]) if 'receipt' in e]);assert not re.search(r'/Users/|/(?:private/)?tmp/|\b127\.0\.0\.1\b',serialized),'unredacted companion receipt'
 return index,chapters,{'schema':'code-crawl-book-validation-v1','status':'passed','sourceCommit':index['sourceCommit'],'snapshotSha256':snapshot,'edition':index['edition'],'chapters':len(chapters),'concepts':len(concepts),'claims':len(claims),'changes':len(changes),'sourceFiles':len(source_cache),'sourceAnchors':len(anchors),'nativeScopeReferences':len(scopes),'paragraphWords':{ch['id']:wordcount(ch)for ch in chapters},'sourceValidation':'passed','editorialChecks':['distinct supported chapter questions','minimum teaching prose','concept prerequisites/introduction order','resolved chapter/diagram/source/scope references','specific claim classifications','complete worked-flow references','versioned evidence and exact source excerpts','exact source-to-chapter freshness dependencies','redacted companion receipts'],'editorialScope':'Structural and source audit; independent human/browser reader review is a separate gate.'}

def freshness(index,chapters,root):
 changed=[]
 for path in index['dependencyIndex']['sourcePaths']:
  expected=next(d['sha256']for d in index['dependencyIndex']['chapterDependencies']if d['file']==path);p=root/path
  if not p.is_file()or digest(p)!=expected:changed.append(path)
 affected_evidence={d['evidenceId']for d in index['dependencyIndex']['chapterDependencies']if d['file']in changed}
 affected_chapters=[ch['id']for ch in chapters if any(d['file']in changed for d in ch['sourceDependencies'])]
 affected_claims=[c['id']for c in index['claims']if set(c['evidenceIds'])&affected_evidence]
 return {'schema':'code-crawl-book-freshness-v1','status':'review-required'if changed else'unchanged','edition':index['edition'],'changedSourcePaths':changed,'affectedEvidenceIds':sorted(affected_evidence),'affectedClaimIds':affected_claims,'affectedChapterIds':affected_chapters,'historicalReceiptsRetainOriginalScope':True,'rule':'This report marks dependencies for review; it does not relabel prior experiments as rerun.'}

def main():
 p=argparse.ArgumentParser();p.add_argument('bundle',type=Path);p.add_argument('--output',type=Path);p.add_argument('--changed-source',type=Path);p.add_argument('--freshness-output',type=Path);a=p.parse_args()
 try:
  index,chapters,result=validate(a.bundle.resolve())
  if a.changed_source:
   fr=freshness(index,chapters,a.changed_source.resolve());result['freshness']=fr
   if a.freshness_output:a.freshness_output.write_text(json.dumps(fr,indent=2)+'\n')
  if a.output:a.output.write_text(json.dumps(result,indent=2)+'\n')
  print(json.dumps(result))
 except (AssertionError,KeyError,ValueError,OSError,UnicodeError)as error:
  result={'schema':'code-crawl-book-validation-v1','status':'failed','error':str(error)}
  if a.output:a.output.write_text(json.dumps(result,indent=2)+'\n')
  print(json.dumps(result));return 1
 return 0
if __name__=='__main__':sys.exit(main())
