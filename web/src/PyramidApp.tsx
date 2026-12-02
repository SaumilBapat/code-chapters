import OpenSourceLinks from './OpenSourceLinks';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { Edge, Node, Viewport } from '@xyflow/react';
import { graphlib, layout } from '@dagrejs/dagre';
import ScopeCanvas from './ScopeCanvas';
import { BrandMark, productName } from './Brand';
import { count, humanKind, isLeaf, LEVEL_NAMES, levelIndex, scopeKey, sourcePath, structuralGraph } from './hierarchyModel';
import type { ArchitectureCatalog, ArchitectureFlow, ArchitectureIndex, CatalogEvidence, FlowStep, Guarantee, Lens, ScopeDocument, ScopeGraphData, ScopeNode, ScopeRelation, SourceRef } from './hierarchyModel';
import { pyramidUrl, readPyramidLocation } from './pyramidNavigation';
import type { PyramidNavigation } from './pyramidNavigation';
import { assertRepositoryIdentity, repositoryApi, repositoryHref, repositoryRoutes } from './repositoryRouting';
import { followAppLink, returningHref } from './appNavigation';
import './pyramid.css';

const LENSES:{id:Lens;name:string;description:string}[]=[
  {id:'structure',name:'Structure',description:'Canonical ownership and declared dependencies'},
  {id:'behavior',name:'Behavior',description:'Directed source-inferred paths, with branches'},
  {id:'impact',name:'Change impact',description:'Potential impact through declared dependencies'},
  {id:'guarantees',name:'Guarantees',description:'Properties, premises and the limits of assurance'},
];
async function json<T>(url:string,signal?:AbortSignal):Promise<T>{
  const response=await fetch(repositoryApi(url),{signal});if(!response.ok)throw new Error(`${response.status}: ${url.startsWith('/api/scope')?'This architecture scope is unavailable.':'The crawl artifact is unavailable.'}`);
  return response.json();
}
function belongs(id:string,node:ScopeNode,anchors:string[]=[],scopeIds:string[]=[]){
  if(id===node.id||scopeIds.includes(node.id))return true;
  const n=node.id.replace(/^(?:area|subsystem|component):/,'');
  if(['area','subsystem','component'].includes(node.kind)&&scopeIds.some(s=>s.replace(/^(?:area|subsystem|component):/,'').startsWith(n+'/')))return true;
  const path=sourcePath(node.source)||node.id.replace(/^file:/,'');
  return !!path&&anchors.includes(path);
}
function flowGraph(flow:ArchitectureFlow,selected:string,compact:boolean,onSource:(source:SourceRef)=>void){
  const width=compact?252:270;
  const topology=new graphlib.Graph({multigraph:true}).setGraph({rankdir:'TB',nodesep:80,ranksep:85,marginx:30,marginy:30}).setDefaultEdgeLabel(()=>({}));
  for(const step of flow.steps)topology.setNode(step.id,{width,height:160});
  flow.edges.forEach((edge,i)=>topology.setEdge(edge.from,edge.to,{width:100,height:20},String(i)));layout(topology);
  const nodes:Node<ScopeGraphData>[]=flow.steps.map(step=>{
    const position=topology.node(step.id);
    const node:ScopeNode={id:step.id,key:step.id,level:5,kind:step.kind??'operation',label:step.label,source:step.source,hasChildren:false};
    return {id:step.id,type:'scope',zIndex:10,position:{x:position.x-width/2,y:position.y-80},style:{width},selected:selected===step.id,
      data:{label:step.label,kind:humanKind(step.kind??'operation'),subtitle:sourcePath(step.source)?`${sourcePath(step.source).split('/').slice(-2).join('/')} : ${step.source?.line??1}`:'Source-inferred step',selected:selected===step.id,current:false,node,flowStep:step,onExplore:()=>step.source&&onSource(step.source)}};
  });
  const edges:Edge[]=flow.edges.map((edge,i)=>({id:`flow:${i}`,zIndex:0,source:edge.from,target:edge.to,label:edge.label??edge.kind,type:'smoothstep',
    style:{stroke:/failure|reject/.test(edge.kind??'')?'#a14b37':'#6b61a8',strokeWidth:2},markerEnd:{type:'arrowclosed' as any,color:'#6b61a8'},labelStyle:{fill:'#262630',fontSize:12},labelBgStyle:{fill:'#fffefb'},labelBgPadding:[6,4]}));
  return {nodes,edges};
}
function statusLabel(status:string){return status.replace(/[-_]/g,' ');}

export default function PyramidApp({bookAlreadyChecked=false}: {bookAlreadyChecked?: boolean}){
  const [index,setIndex]=useState<ArchitectureIndex|null>(null),[catalog,setCatalog]=useState<ArchitectureCatalog|null>(null),[meta,setMeta]=useState<Record<string,any>|null>(null);
  const [scope,setScope]=useState<ScopeDocument|null>(null),[error,setError]=useState(''),[scopeError,setScopeError]=useState(''),[busy,setBusy]=useState(true);
  const [nav,setNav]=useState(readPyramidLocation),[compact,setCompact]=useState(matchMedia('(max-width: 900px)').matches),[menu,setMenu]=useState(false),[inspector,setInspector]=useState(false);
  const [source,setSource]=useState<{path:string;text:string;state:string;error?:string}>({path:'',text:'',state:'idle'});
  const [sourceLine,setSourceLine]=useState(''),[copied,setCopied]=useState(false);
  const [bookAvailable,setBookAvailable]=useState(false);
  const cache=useRef(new Map<string,ScopeDocument>()),frames=useRef(new Map<string,Viewport>()),sourcePane=useRef<HTMLDivElement>(null),currentNav=useRef(nav);
  currentNav.current=nav;
  const activeKey=nav.scope||index?.rootKey||'';
  const activeScope=scope?.node.key===activeKey?scope:null;
  const githubSource = typeof meta?.sourceUrl === 'string' && /^https:\/\/github\.com\/[^/]+\/[^/]+$/.test(meta.sourceUrl) ? meta.sourceUrl : '';
  const relation=activeScope?.relations.find(r=>r.id===nav.relation)??null;
  const selectRelation=(value:ScopeRelation|null)=>navigate({relation:value?.id??'',evidence:'',panel:'scope'});
  const frameKey=`${activeKey}:${nav.lens}:${nav.flow}:${nav.query}:${nav.limit}:${nav.boundaryLimit}`;
  const [restoredFrame,setRestoredFrame]=useState<Viewport|undefined>(history.state?.frame);
  function navigate(patch:Partial<PyramidNavigation>,replace=false){
    const previous=currentNav.current,next={...previous,...patch};
    const changedScope=next.scope!==previous.scope;
    if(patch.relation===undefined&&(changedScope||patch.lens!==undefined||patch.selected!==undefined||patch.source!==undefined||patch.evidence!==undefined))next.relation='';
    if(changedScope){if(patch.panel===undefined)next.panel='scope';if(patch.flow===undefined)next.flow='';if(patch.selected===undefined)next.selected='';if(patch.query===undefined)next.query='';if(patch.limit===undefined)next.limit=12;if(patch.boundaryLimit===undefined)next.boundaryLimit=4;if(patch.source===undefined)next.source=false;if(patch.line===undefined)next.line=0;}
    const nextKey=`${next.scope||index?.rootKey||''}:${next.lens}:${next.flow}:${next.query}:${next.limit}:${next.boundaryLimit}`;
    const frame=nextKey===frameKey?history.state?.frame:frames.current.get(nextKey);
    if(pyramidUrl(next)!==location.pathname+location.search+location.hash){
      if(replace)history.replaceState({...history.state,frame},'',pyramidUrl(next));else history.pushState({...history.state,frame},'',pyramidUrl(next));
    }
    setRestoredFrame(frame);setNav(next);setMenu(false);
  }
  useEffect(()=>{const restore=()=>{setRestoredFrame(history.state?.frame);setNav(readPyramidLocation());setMenu(false);};addEventListener('popstate',restore);return()=>removeEventListener('popstate',restore);},[]);
  useEffect(()=>{const media=matchMedia('(max-width: 900px)'),update=()=>setCompact(media.matches);media.addEventListener('change',update);return()=>media.removeEventListener('change',update);},[]);
  useEffect(()=>{
    let pending: AbortController | undefined;
    let timer: number | undefined;
    let found=false, stopped=false, attempts=0;
    const endpoint=repositoryApi('/api/live-book');
    async function check(){
      if(stopped||found||pending||document.hidden)return;
      window.clearTimeout(timer);
      const controller=new AbortController();
      pending=controller;
      const deadline=window.setTimeout(()=>controller.abort(),8000);
      try {
        const response=await fetch(endpoint,{method:'HEAD',cache:'no-store',signal:controller.signal});
        if(!controller.signal.aborted&&response.status===200){found=true;setBookAvailable(true);}
      } catch { /* Source and structure remain usable while the book check retries. */ }
      finally {
        window.clearTimeout(deadline);
        pending=undefined;
        if(!stopped&&!found&&!document.hidden)timer=window.setTimeout(check,++attempts<5?4000:15000);
      }
    }
    function visibilityChanged(){
      if(document.hidden)window.clearTimeout(timer);
      else void check();
    }
    document.addEventListener('visibilitychange',visibilityChanged);
    if(bookAlreadyChecked)timer=window.setTimeout(check,4000);
    else void check();
    return()=>{
      stopped=true;
      pending?.abort();
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange',visibilityChanged);
    };
  },[bookAlreadyChecked]);
  useEffect(()=>{
    const controller=new AbortController();
    Promise.all([json<ArchitectureIndex>('/api/architecture',controller.signal),json<ArchitectureCatalog>('/api/catalog',controller.signal),json<Record<string,any>>('/api/meta',controller.signal)])
      .then(([a,c,m])=>{assertRepositoryIdentity(m);if(c.sourceCommit!==m.commit||a.snapshotSha256!==m.snapshotSha256)throw new Error('The architecture and source snapshot do not match. Publication is incomplete.');setIndex(a);setCatalog(c);setMeta(m);})
      .catch(e=>{if(e.name!=='AbortError')setError(e.message);}).finally(()=>setBusy(false));
    return()=>controller.abort();
  },[]);
  useEffect(()=>{
    if(!index||!activeKey)return;
    const cached=cache.current.get(activeKey);setScopeError('');if(cached){setScope(cached);return;}
    const controller=new AbortController();
    json<ScopeDocument>('/api/scope?id='+activeKey,controller.signal).then(doc=>{if(doc.snapshotSha256!==index.snapshotSha256||doc.node.key!==activeKey)throw new Error('The scope belongs to a different crawl.');cache.current.set(activeKey,doc);setScope(doc);})
      .catch(e=>{if(e.name!=='AbortError')setScopeError(e.message);});
    return()=>controller.abort();
  },[index,activeKey]);
  const hasBehavior=!!catalog?.flows.length,hasGuarantees=!!catalog?.guarantees.length;
  const levels=hasBehavior||hasGuarantees?LEVEL_NAMES:['Repository',...LEVEL_NAMES.slice(1)];
  useEffect(()=>{
    if(catalog&&((nav.lens==='behavior'&&!hasBehavior)||(nav.lens==='guarantees'&&!hasGuarantees))){
      navigate({lens:'structure',flow:'',step:'',evidence:''},true);
    }
  },[catalog,nav.lens,hasBehavior,hasGuarantees]);
  const selected=activeScope?[activeScope.node,...activeScope.children,...activeScope.neighbors??[]].find(n=>n.id===nav.selected)??activeScope.node:null;
  const flow=catalog?.flows.find(f=>f.id===nav.flow)??catalog?.flows.find(f=>activeScope&&belongs(f.entryScopeId??'',activeScope.node,f.anchorFiles,f.scopeIds))??catalog?.flows[0];
  const flowInScope=!!flow&&!!activeScope&&(activeScope.node.level===0||belongs(flow.entryScopeId??'',activeScope.node,flow.anchorFiles,flow.scopeIds));
  const step=flow?.steps.find(s=>s.id===nav.step);
  const observation=catalog?.observations.find(o=>o.id===nav.observation);
  const selectedEvidence=catalog?.evidence.find(e=>e.id===nav.evidence);
  const evidenceById=useMemo(()=>new Map(catalog?.evidence.map(e=>[e.id,e])??[]),[catalog]);
  const currentArea=catalog?.areas?.find(a=>a.id===selected?.id);
  const relevantGuarantees=catalog?.guarantees.filter(g=>selected&&belongs(g.scope,selected,g.anchorFiles,g.scopeIds))??[];
  const relevantObservations=catalog?.observations.filter(o=>selected&&belongs(o.entryScopeId??'',selected,o.anchorFiles,o.scopeIds))??[];
  const impactPlans=catalog?.changeImpact?.filter(plan=>activeScope&&(activeScope.node.level===0||belongs(plan.entryScopeId,activeScope.node,plan.anchorFiles,plan.scopeIds)))??[];
  function enter(node:ScopeNode){navigate({scope:node.key,source:isLeaf(node),step:'',evidence:'',line:node.source?.line??0});}
  function openSource(ref:SourceRef){const path=sourcePath(ref);if(path)navigate({scope:ref.fileKey||scopeKey('file:'+path),source:true,line:ref.line??1,selected:'',step:'',evidence:''});}
  function showObservation(id:string){navigate({observation:id,evidence:'',step:'',panel:'observation'});setInspector(true);}
  function showEvidence(id:string){navigate({evidence:id});setInspector(true);}
  const structural=useMemo(()=>activeScope?structuralGraph(activeScope,selected?.id??'',nav.query,nav.limit,compact,enter,nav.lens,nav.boundaryLimit):null,[activeScope,selected?.id,nav.query,nav.limit,compact,nav.lens,nav.boundaryLimit]);
  const graph=useMemo(()=>{
    if(nav.lens==='behavior'&&flow)return flowGraph(flow,nav.step,compact,openSource);
    if(!structural)return {nodes:[],edges:[]};
    return {nodes:structural.nodes.map(n=>({...n,data:{...n.data,guaranteeCount:nav.lens==='guarantees'?catalog?.guarantees.filter(g=>belongs(g.scope,n.data.node,g.anchorFiles,g.scopeIds)).length:undefined}})),edges:structural.edges};
  },[structural,flow,nav.lens,nav.step,compact,catalog]);
  const activePath=activeScope?sourcePath(activeScope.node.source):'';
  const recordHash=activeScope?.evidence?.sourceRecord?.sha256;
  const expectedHash=activeScope?.node.source?.sha256??activeScope?.node.sha256??(typeof recordHash==='string'?recordHash:'');
  useEffect(()=>{
    if(!nav.source||!activePath)return;
    const controller=new AbortController();setSource({path:activePath,text:'',state:'loading'});
    (async()=>{const response=await fetch(repositoryApi('/api/source?path='+encodeURIComponent(activePath)),{signal:controller.signal});if(!response.ok)throw new Error('The pinned source file is unavailable.');
      const bytes=await response.arrayBuffer(),hash=[...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(n=>n.toString(16).padStart(2,'0')).join('');
      if(controller.signal.aborted)return;if(!expectedHash)throw new Error('The scope has no source hash. Source verification is unavailable.');if(hash!==expectedHash)throw new Error('The file hash does not match this crawl.');
      if(new Uint8Array(bytes).includes(0)){setSource({path:activePath,text:'',state:'binary'});return;}
      let text='';try{text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);}catch{setSource({path:activePath,text:'',state:'binary'});return;}
      setSource({path:activePath,text,state:'verified'});
    })().catch(e=>{if(e.name!=='AbortError'&&!controller.signal.aborted)setSource({path:activePath,text:'',state:'error',error:e.message});});
    return()=>controller.abort();
  },[activePath,expectedHash,nav.source]);
  useEffect(()=>{if(!nav.source||source.path!==activePath||source.state!=='verified'||!nav.line)return;
    const panel=sourcePane.current,target=panel?.querySelector<HTMLElement>(`[data-line="${nav.line}"]`);if(panel&&target)panel.scrollTo({top:target.getBoundingClientRect().top-panel.getBoundingClientRect().top+panel.scrollTop-65,behavior:'instant'});setSourceLine(String(nav.line));
  },[nav.source,nav.line,source.state,source.path,activePath]);
  const pathForObservation=catalog?.drillPaths?.find(p=>p.stages.some(s=>s.observationId===observation?.id))??catalog?.drillPaths?.[0];
  function runStage(stage:NonNullable<ArchitectureCatalog['drillPaths']>[number]['stages'][number],observationId=nav.observation){
    if(stage.flowId){const f=catalog?.flows.find(x=>x.id===stage.flowId);navigate({scope:f?.entryScopeKey??activeKey,lens:'behavior',flow:stage.flowId,source:false,step:'',evidence:'',observation:observationId});}
    else if(stage.observationId){navigate({observation:stage.observationId,evidence:stage.evidenceIds?.[0]??'',panel:'observation'});setInspector(true);}
    else if(stage.scopeKey)navigate({scope:stage.scopeKey,source:false,lens:'structure',step:'',evidence:'',observation:observationId});
    else if(stage.source){if(stage.source.symbolKey)navigate({scope:stage.source.symbolKey,source:false,line:stage.source.line??0,lens:'guarantees',evidence:'',observation:observationId});else openSource(stage.source);}
  }
  function evidenceLinks(ids:string[]=[]){return <div className="pyr-evidence-links">{ids.map(id=>{const e=evidenceById.get(id);return e?<button key={id} onClick={()=>showEvidence(id)}>{e.kind==='experiment'?'Experiment receipt':e.kind==='proof-artifact'?'Proof artifact':`${sourcePath(e).split('/').pop()}:${e.line??1}`}<span>{statusLabel(e.status)}</span></button>:null;})}</div>;}
  function guaranteeCard(g:Guarantee){return <article data-testid="guarantee-detail" className="pyr-guarantee" key={g.id}><span className="pyr-tag">{g.status}</span><h3>{g.label}</h3><p>{g.property}</p><details><summary>Premises & limits</summary><ul>{g.premises.map(p=><li key={p}>{p}</li>)}</ul>{g.unsupportedOrUnknown?.map(p=><p key={p} className="pyr-muted">{p}</p>)}</details>{evidenceLinks(g.evidenceIds)}</article>;}
  function sourceButton(ref?:SourceRef,label='Open pinned source'){return ref&&sourcePath(ref)?<button className="pyr-button" onClick={()=>openSource(ref)}>{label} ↗</button>:null;}
  function saveViewport(viewport:Viewport){frames.current.set(frameKey,viewport);history.replaceState({...history.state,frame:viewport},'',location.href);}
  const relationSupport=relation?(activeScope?.evidence?.records??[]).filter(r=>(relation.support??relation.supportingIds??[]).includes(r.id)):[];
  const selectedRelations=(activeScope?.relations??[]).filter(r=>r.source===selected?.id||r.target===selected?.id);
  const neighborsById=new Map([...(activeScope?.children??[]),...(activeScope?.neighbors??[]),...(activeScope?[activeScope.node]:[])].map(n=>[n.id,n]));
  const structuralSearch=(index?.lookup??index?.nodes??[]).filter(n=>n.level>0&&nav.query.length>1&&`${n.label} ${n.id}`.toLowerCase().includes(nav.query.toLowerCase())).slice(0,20);
  if(error)return <main className="pyr-fatal"><h1>Architecture unavailable</h1><p>{error}</p><button onClick={()=>location.reload()}>Retry</button></main>;
  if(busy||!index||!catalog||!meta)return <main className="pyr-fatal"><BrandMark className="pyr-logo"/><h1>Opening repository architecture</h1><p>Loading the repository structure…</p></main>;
  return <div className="pyr-app has-book-nav">
    <header className="pyr-header"><button className="pyr-mobile-toggle" aria-label="Open architecture navigation" onClick={()=>setMenu(!menu)}>☰</button><a className="pyr-brand" href="/"><BrandMark className="pyr-logo"/><span>{productName}<small>Architecture explorer</small></span></a><div className="pyr-repo"><strong>{String(meta.repo ?? meta.repository).replace('/', ' / ')}</strong><span className="pyr-status-dot"/> Native crawl <span>{githubSource?<a href={`${githubSource}/tree/${meta.commit}`} target="_blank" rel="noreferrer">{String(meta.commit).slice(0,7)} ↗</a>:String(meta.commit).slice(0,7)}</span></div><button className="pyr-mobile-toggle" aria-label="Open inspector" onClick={()=>setInspector(!inspector)}>ⓘ</button><a className="pyr-header-link" href={repositoryApi('/api/architecture')} target="_blank">Crawl manifest ↗</a><nav className="bk-atlas-modes" aria-label="Repository views">{bookAvailable&&<a href={repositoryHref()}>Read</a>}<a href={repositoryHref('explore')} aria-current="page">Explore</a><a href="/">Repositories</a></nav></header>
    {menu&&<button className="pyr-scrim" aria-label="Close architecture navigation" onClick={()=>setMenu(false)}/>}
    <aside className={`pyr-sidebar ${menu?'is-open':''}`}>
      <div className="pyr-sidebar-top"><h2>Repository structure</h2><p>Choose a scope to see its relationships and source.</p></div>
      <nav className="pyr-pyramid" aria-label="Abstraction levels">{levels.map((label,i)=>{const ancestor=[...(activeScope?.ancestors??[]),...(activeScope?[activeScope.node]:[])].find(n=>levelIndex(n)===i);const active=nav.source?i===5:levelIndex(activeScope?.node)===i;return <button key={label} style={{'--depth':i} as React.CSSProperties} className={active?'is-active':''} title={ancestor?`Return to ${ancestor.label}`:"Explore a graph node to reach this depth"} disabled={!ancestor} onClick={()=>ancestor&&navigate({scope:ancestor.key,source:i===5&&isLeaf(ancestor),step:'',evidence:''})}><span>0{i+1}</span>{label}<span>{ancestor?'↗':''}</span></button>;})}</nav>
      <div className="pyr-sidebar-section"><span className="pyr-eyebrow">Current scope</span><strong>{activeScope?.node.label??'Loading…'}</strong><div className="pyr-child-list">{(activeScope?.children??[]).slice(0,30).map(n=><button key={n.id} onClick={()=>enter(n)} title={n.id}><span>{n.kind==='symbol'?'ƒ':'◇'}</span>{n.label}<span>›</span></button>)}{(activeScope?.children.length??0)>30&&<small>Use graph search for all {count(activeScope?.children.length)} children.</small>}</div></div>
      <div className="pyr-sidebar-footer"><span className="pyr-status-dot"/> Commit-pinned evidence<p>{count(Number(index.summary?.files))} files · {count(Number(index.summary?.symbols))} declarations</p><small>Native inventory and hierarchy.</small></div>
    </aside>
    <main className="pyr-main">{nav.returnTo&&<a className="bk-return bk-atlas-return" data-testid="book-return" href={returningHref(nav.returnTo)} onClick={event=>followAppLink(event,returningHref(nav.returnTo))}>Return to {nav.returnLabel||'reading'}</a>}
      <nav data-testid="breadcrumbs" className="pyr-breadcrumb" aria-label="Architecture breadcrumb"><button onClick={()=>history.back()} aria-label="Go back">←</button>{[...(activeScope?.ancestors??[]),...(activeScope?[activeScope.node]:[])].map((n,i)=><span key={n.id}>{i>0&&<b> / </b>}<button aria-current={n.key===activeKey?'page':undefined} onClick={()=>navigate({scope:n.key,source:false,step:'',evidence:''})}>{n.label}</button></span>)}</nav>
      {scopeError?<section className="pyr-error"><h2>This scope could not be opened</h2><p>{scopeError}</p><button onClick={()=>navigate({scope:index.rootKey,source:false,selected:'',query:''})}>Return to repository</button></section>:!activeScope?<section className="pyr-loading" aria-live="polite">Loading this scope…</section>:<>
        <section className="pyr-intro"><div><span className="pyr-eyebrow">{levels[nav.source?5:levelIndex(activeScope.node)]} <span> / </span> {humanKind(activeScope.node.kind)}</span><h1 data-testid="scope-title">{activeScope.node.level===0?`${meta.name??'Repository'} architecture`:activeScope.node.label}</h1><p>{activeScope.node.level===0?'Explore repository structure, declared relationships, and source.':catalog.areas?.find(a=>a.id===activeScope.node.id)?.summary??catalog.flows.find(f=>f.entryScopeId===activeScope.node.id)?.summary??activeScope.node.description}</p></div><button className={`pyr-button ${nav.source?'is-active':''}`} disabled={!activePath} onClick={()=>navigate({source:!nav.source,line:activeScope.node.source?.line??1})}>{nav.source?'View scope graph':'View source'}</button></section>
        {observation&&<section className="pyr-drill-ribbon"><div><span className="pyr-eyebrow">Guided question</span><strong>{observation.title}</strong><button aria-label="Close guided question" onClick={()=>navigate({observation:'',evidence:''})}>×</button></div><p>{observation.summary}</p><nav aria-label="Guided drill path">{pathForObservation?.stages.map((stage,i)=><button key={`${i}:${stage.label}`} onClick={()=>runStage(stage)}><span>{i+1}</span>{stage.label} ›</button>)}</nav></section>}
        <section className="pyr-workspace">
          <div className="pyr-lens-bar" role="tablist" aria-label="Architecture lens">{LENSES.filter(l=>(l.id!=='behavior'||hasBehavior)&&(l.id!=='guarantees'||hasGuarantees)).map(l=><button data-testid={`lens-${l.id}`} role="tab" aria-selected={nav.lens===l.id} key={l.id} onClick={()=>navigate({lens:l.id,source:false,step:'',evidence:''})} title={l.description}>{l.name}</button>)}<button className="pyr-inspect-toggle" onClick={()=>setInspector(true)}>Inspector ↗</button></div>
          {nav.lens==='behavior'&&hasBehavior&&!nav.source?<div className="pyr-graph-toolbar"><label>Trace <select aria-label="Behavior flow" value={flow?.id??''} onChange={e=>navigate({flow:e.target.value,step:'',source:false})}>{catalog.flows.map(f=><option key={f.id} value={f.id}>{f.label}</option>)}</select></label><span className="pyr-tag">Source-inferred · not a runtime trace</span><p>{flow?.summary}</p>{!flowInScope&&<p className="pyr-flow-context">This catalog flow belongs to another scope. No reviewed behavior flow is attached here. <button className="pyr-button" onClick={()=>navigate({scope:flow?.entryScopeKey,flow:flow?.id,step:'',source:false})}>Open this flow’s component ↗</button></p>}</div>:!nav.source?<div className="pyr-graph-toolbar"><label className="pyr-search">⌕ <input aria-label="Search this scope" placeholder="Search this scope…" value={nav.query} onChange={e=>navigate({query:e.target.value},true)}/>{nav.query&&<button aria-label="Clear scope search" onClick={()=>navigate({query:''},true)}>×</button>}</label><span>{count(structural?.shown.length)} / {count(structural?.total)} children</span><span className="pyr-tag">{nav.lens==='impact'?'Potential impact · declared dependencies':nav.lens==='guarantees'?'Scoped claims · inspect premises':'Ownership + typed declared relations'}</span>{structuralSearch.length>0&&<div className="pyr-search-results"><strong>Matching architecture scopes</strong>{structuralSearch.map(n=><button key={n.id} onClick={()=>enter(n)}>{n.label}<small>{n.id}</small></button>)}</div>}</div>:null}
          {nav.source?<div className="pyr-source-view"><div className="pyr-source-toolbar"><span title={activePath}>{activePath}</span><span data-testid="source-status" className={`pyr-tag ${source.state==='verified'?'is-verified':''}`}>{source.path===activePath?source.state==='binary'?'verified binary':source.state:'loading'} SHA-256</span><form onSubmit={e=>{e.preventDefault();navigate({line:Math.max(1,Number(sourceLine)||1)});}}><label>Line <input aria-label="Go to source line" inputMode="numeric" value={sourceLine} onChange={e=>setSourceLine(e.target.value)}/></label><button>Go</button></form><button disabled={source.state!=='verified'} onClick={()=>{navigator.clipboard.writeText(source.text).then(()=>{setCopied(true);setTimeout(()=>setCopied(false),1200);});}}>{copied?'Copied':'Copy'}</button></div><div className="pyr-source-code" ref={sourcePane} tabIndex={0} aria-label="Pinned source code">{source.path!==activePath||source.state==='loading'?<p>Fetching and verifying pinned source…</p>:source.state==='binary'?<div className="pyr-binary"><h3>Binary source artifact</h3><p>SHA-256 matches the pinned inventory. These bytes contain binary content or are not valid UTF-8, so they are not displayed as code.</p><a href={repositoryApi('/api/source?path='+encodeURIComponent(activePath))} download>Download exact bytes ↗</a></div>:source.state==='error'?<p className="pyr-error">{source.error}</p>:source.text.split('\n').map((line,i)=><div data-testid={`source-line-${i+1}`} data-line={i+1} className={i+1===nav.line?'is-highlighted':''} key={i}><button aria-label={`Source line ${i+1}`} onClick={()=>navigate({line:i+1},true)}>{i+1}</button><code>{line||' '}</code></div>)}</div><div className="pyr-source-footer">Exact bytes from <span>{githubSource?<a href={`${githubSource}/blob/${meta.commit}/${activePath}#L${nav.line||1}`} target="_blank" rel="noreferrer">{String(meta.commit).slice(0,7)} ↗</a>:String(meta.commit).slice(0,7)}</span><span title={expectedHash}>{expectedHash?.slice(0,20)}…</span></div></div>:<>
            <div className="pyr-canvas" data-testid="graph-canvas"><ScopeCanvas nodes={graph.nodes} edges={graph.edges} scopeId={activeScope.node.id} frameKey={frameKey} compact={compact} savedViewport={restoredFrame??frames.current.get(frameKey)} onSelect={id=>{if(nav.lens==='behavior')navigate({step:id,evidence:''});else navigate({selected:id,evidence:'',panel:'scope'});}} onEnter={node=>{if(nav.lens==='behavior'){const s=flow?.steps.find(x=>x.id===node.id);if(s?.source)openSource(s.source);}else enter(node);}} onRelation={edge=>{if(edge.data?.relation){selectRelation(edge.data.relation as ScopeRelation);setInspector(true);}}} onViewport={saveViewport}/></div>
            <div className="pyr-graph-footer"><span>{nav.lens==='behavior'?'Directed trace continues beyond the initial frame · Fit full graph for all branches · Select a step, then Focus selected':'Click to inspect · Explore inside to drill · Pan and zoom to frame'}</span>{nav.lens!=='behavior'&&(structural?.hiddenNeighbors??0)>0&&<button onClick={()=>navigate({boundaryLimit:nav.boundaryLimit+8})}>Show boundary neighbors ({structural?.hiddenNeighbors} hidden)</button>}{nav.lens!=='behavior'&&(structural?.hiddenRelations??0)>0&&<span>{count(structural?.hiddenRelations)} relations outside the visible node set; inspect a node for all support.</span>}<span className="pyr-legend"><i/> {nav.lens==='behavior'?'directed transition':'ownership'} <i/> {nav.lens==='behavior'?'decision / failure branch':'declared relation'}</span>{nav.lens!=='behavior'&&(structural?.hidden??0)>0&&<button onClick={()=>navigate({limit:nav.limit+12})}>Show 12 more ({count(structural?.hidden)} remaining)</button>}</div>
          </>}
        </section>
        {nav.lens==='behavior'&&flow&&!nav.source&&<section className="pyr-flow-steps"><span className="pyr-eyebrow">All steps · accessible trace navigation</span><div>{flow.steps.map((s,i)=><button className={s.id===nav.step?'is-active':''} onClick={()=>{navigate({step:s.id,evidence:''});setInspector(true);}} key={s.id}>{i+1}. {s.label} ↗</button>)}</div></section>}
        {nav.lens==='impact'&&impactPlans.length>0&&!nav.source&&<section className="pyr-impact-plans"><div className="pyr-section-line"><h2>Review plans for consequential changes</h2><span>Prospective checks, with explicit source scope</span></div>{impactPlans.map(plan=><article className="pyr-guarantee" key={plan.id}><span className="pyr-tag">Reviewed change plan · not an exhaustive caller graph</span><h3>{plan.title}</h3><p>{plan.summary}</p><details><summary>Required review and regression checks</summary><ol>{plan.recommendedChecks.map(check=><li key={check}>{check}</li>)}</ol></details><div className="pyr-review-sources">{plan.reviewSources.map(ref=><button className="pyr-button" key={`${sourcePath(ref)}:${ref.line}`} onClick={()=>openSource(ref)}>{sourcePath(ref).split('/').slice(-2).join('/')}:{ref.line} ↗</button>)}</div>{evidenceLinks(plan.evidenceIds)}</article>)}</section>}
        {nav.lens==='guarantees'&&hasGuarantees&&!nav.source&&<section className="pyr-guarantees-list"><div className="pyr-section-line"><h2>Claims in this context</h2><span>Declared, checked, inferred and unknown stay distinct</span></div>{(activeScope.node.level===0?catalog.guarantees:catalog.guarantees.filter(g=>belongs(g.scope,activeScope.node,g.anchorFiles,g.scopeIds))).map(guaranteeCard)}{activeScope.node.level>0&&!catalog.guarantees.some(g=>belongs(g.scope,activeScope.node,g.anchorFiles,g.scopeIds))&&<p>No reviewed assurance claim is attached to this scope. Absence of a catalog claim is not proof of failure or coverage.</p>}</section>}
        {activeScope.node.level===0&&!observation&&!!catalog.drillPaths?.length&&<section className="pyr-journeys"><div className="pyr-section-line"><h2>Follow a question through the pyramid</h2><span>{catalog.drillPaths?.length} source-backed journeys</span></div>{catalog.drillPaths?.map(p=><article data-testid={`path-${p.id}`} key={p.id}><h3>{p.title}</h3><p>{p.summary}</p><div>{p.stages.map((s,i)=><button key={i} onClick={()=>{const o=p.stages.find(x=>x.observationId)?.observationId;runStage(s,o);}}><span>{i+1}</span>{s.label} ›</button>)}</div></article>)}</section>}
        <footer className="pyr-main-footer"><OpenSourceLinks/><span>Native hierarchy · {count(Number(index.summary?.nodes))} canonical scopes · lazy scope loading</span><span title={index.snapshotSha256}>Snapshot {index.snapshotSha256.slice(0,12)}…</span></footer>
      </>}
    </main>
    {inspector&&compact&&<button className="pyr-scrim pyr-inspector-scrim" aria-label="Close inspector" onClick={()=>setInspector(false)}/>}
    <aside className={`pyr-inspector ${inspector?'is-open':''}`} aria-label="Architecture inspector"><div className="pyr-inspector-heading"><span className="pyr-eyebrow">{relation?'Relationship evidence':selectedEvidence?'Evidence record':step&&nav.lens==='behavior'?'Behavior step':observation&&nav.panel==='observation'?'Architectural observation':'Scope inspector'}</span><button aria-label="Close inspector" onClick={()=>setInspector(false)}>×</button></div>
      {selectedEvidence?<><span className="pyr-tag">{selectedEvidence.kind} · {selectedEvidence.status}</span><h2>{selectedEvidence.claim??selectedEvidence.id}</h2><p className="pyr-path">{sourcePath(selectedEvidence)}:{selectedEvidence.line}–{selectedEvidence.endLine??selectedEvidence.line}</p>{selectedEvidence.kind!=='experiment'&&sourceButton(selectedEvidence)}{selectedEvidence.excerpt&&<pre className="pyr-evidence-excerpt">{selectedEvidence.excerpt}</pre>}{selectedEvidence.receipt&&<details open><summary>Reproduction receipt</summary><pre className="pyr-receipt">{JSON.stringify(selectedEvidence.receipt,null,2)}</pre></details>}<p className="pyr-trust-note">Source anchors are pinned to this commit. An experiment receipt records the described check; its scope is limited to that experiment.</p><button className="pyr-button" onClick={()=>navigate({evidence:''})}>Back to inspector</button></>:relation?<><span className="pyr-tag">{relation.method??'declared relation'}</span><h2>{humanKind(relation.kind)}</h2><p>{neighborsById.get(relation.source)?.label??relation.source}<br/>↓<br/>{neighborsById.get(relation.target)?.label??relation.target}</p><p>{count(relation.count)} concrete supporting edges. Package-family variants remain candidate targets; this graph does not claim compiler-resolved dispatch.</p><div className="pyr-support-list">{relationSupport.map((r,i)=><article key={`${r.id}:${i}`}><strong>{r.relation??relation.kind}</strong><p>{r.from} → {r.to}</p>{r.file&&<button data-testid={`relationship-source-${i}`} aria-label={`Open supporting source ${i+1}`} onClick={()=>openSource({path:r.file,line:r.line})}>{r.file}:{r.line??1} ↗</button>}</article>)}</div>{!relationSupport.length&&<p>No concrete support records are available in this scope.</p>}<button className="pyr-button" onClick={()=>selectRelation(null)}>Back to scope</button></>:step&&nav.lens==='behavior'?<><span className="pyr-tag">{step.kind} · source-inferred</span><h2>{step.label}</h2><p>{step.description}</p>{sourceButton(step.source)}{evidenceLinks(step.evidenceIds)}<h3>Directed transitions</h3>{flow?.edges.filter(e=>e.from===step.id||e.to===step.id).map((e,i)=><button className="pyr-transition" key={i} onClick={()=>navigate({step:e.from===step.id?e.to:e.from})}>{e.from===step.id?'Next →':'← Previous'} {flow.steps.find(s=>s.id===(e.from===step.id?e.to:e.from))?.label}<small>{e.label??e.kind}</small></button>)}</>:observation&&nav.panel==='observation'?<><span className="pyr-tag">{observation.status} · {observation.classification}</span><h2>{observation.title}</h2><p>{observation.summary}</p><h3>Why this matters</h3><p>{observation.whyItMatters}</p><button className="pyr-button pyr-primary" onClick={()=>navigate({scope:observation.entryScopeKey,selected:'',source:false,lens:'structure',step:'',evidence:''})}>Locate in architecture ↓</button>{sourceButton(observation.source)}{observation.next&&<><h3>Next useful change</h3><p>{observation.next}</p></>}{evidenceLinks(observation.evidenceIds)}<button className="pyr-button" onClick={()=>navigate({observation:''})}>Inspect selected scope</button></>:selected?<><span className="pyr-tag">{humanKind(selected.kind)} · {selected.method??'native extraction'}</span><h2>{selected.label}</h2><p>{currentArea?.summary??catalog.flows.find(f=>f.entryScopeId===selected.id)?.summary??(selected.level===0?catalog.purpose.summary:undefined)??selected.description??(isLeaf(selected)?'A declaration extracted from the pinned source. Lexical extraction identifies syntax; it does not establish runtime behavior.':'Canonical ownership scope with source-backed membership.')}</p><dl className="pyr-scope-facts"><div><dt>Files</dt><dd>{count(selected.fileCount)}</dd></div><div><dt>Declarations</dt><dd>{count(selected.symbolCount)}</dd></div></dl>{selected.id!==activeScope?.node.id&&<button className="pyr-button pyr-primary" onClick={()=>enter(selected)}>{isLeaf(selected)?'Inspect source & evidence':'Explore inside'} ↓</button>}{sourceButton(selected.source)}{currentArea&&evidenceLinks(currentArea.evidenceIds)}{selected.level===0&&!!catalog.purpose.outcomes?.length&&<><h3>Intended outcomes</h3><ul className="pyr-outcomes">{catalog.purpose.outcomes?.map(outcome=><li key={outcome}>{outcome}</li>)}</ul>{evidenceLinks(catalog.purpose.evidenceIds)}</>}{relevantObservations.length>0&&<><h3>Questions in this scope</h3>{relevantObservations.map(o=><button className="pyr-related" onClick={()=>showObservation(o.id)} key={o.id}>{o.title} ↗</button>)}</>}{nav.lens==='guarantees'&&hasGuarantees&&<><h3>Assurance in this scope</h3>{relevantGuarantees.map(guaranteeCard)}{!relevantGuarantees.length&&<p className="pyr-muted">No reviewed claim attached here. Inspect a containing scope or the source contract.</p>}</>}<h3>{nav.lens==='impact'?'Potential dependency impact':'Declared relationships'}</h3>{nav.lens==='impact'&&<p className="pyr-muted">Edges indicate potential impact from declarations. They do not establish runtime reachability or a transitive call graph.</p>}{selectedRelations.length?selectedRelations.map(r=><button className="pyr-related" key={r.id} onClick={()=>selectRelation(r)}><strong>{humanKind(r.kind)} · {count(r.count)}</strong><span>{neighborsById.get(r.source)?.label??r.source} → {neighborsById.get(r.target)?.label??r.target}</span></button>):<p className="pyr-muted">No cross-boundary relation is extracted for this selection in the current scope.</p>}{selected.id===activeScope?.node.id&&(activeScope?.references?.length??0)>0&&<details className="pyr-declared-references"><summary>{count(activeScope?.references?.length)} direct declared references</summary><p>Unresolved targets remain visible as declarations; they are not silently converted into resolved calls.</p>{activeScope?.references?.map((ref,i)=><button className="pyr-related" key={`${ref.id}:${i}`} onClick={()=>openSource({path:ref.file,line:ref.line})}><strong>{humanKind(ref.relation??'reference')} · {ref.resolved?'declared target':'unresolved / candidate'}</strong><span>{ref.to}</span><small>{ref.file}:{ref.line} ↗</small></button>)}</details>}<details className="pyr-provenance"><summary>Extraction & identity</summary><p>{selected.method}</p><code>{selected.id}</code>{selected.source&&<p>{sourcePath(selected.source)}:{selected.source.line??1}</p>}<p>Symbol spans and declared relationships come from the repository crawl.</p></details></>:<p>Select a graph node to inspect its responsibility and evidence.</p>}
    </aside>
  </div>;
}
