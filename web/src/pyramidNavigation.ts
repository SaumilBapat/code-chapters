import { scopeKey, type Lens } from './hierarchyModel';
import type { Viewport } from '@xyflow/react';
import { canonicalReturn } from './bookNavigation';
import { contextualHref, linkState } from './appNavigation';
import { parseRepositoryPath, scopeHref, scopeIdFromKey } from './repositoryRouting';
export interface PyramidNavigation {
  scope: string; selected: string; lens: Lens; flow: string; observation: string;
  query: string; limit: number; source: boolean; line: number; step: string; evidence:string; panel:string; boundaryLimit:number; relation:string;
  returnTo:string; returnLabel:string;
}
export function readPyramidLocation(): PyramidNavigation {
  const p = new URLSearchParams(location.search), path = parseRepositoryPath(location.pathname);
  const lens = p.get('lens') ?? 'structure', legacyFile = p.get('file');
  const friendlyScope = path.scopeId ? scopeKey(path.scopeId) : path.file ? scopeKey('file:' + path.file) : '';
  if (path.surface !== 'legacy' && ((p.has('scope') && p.get('scope') !== friendlyScope) || legacyFile && legacyFile !== path.file)) throw Error('The URL path and architecture selectors disagree.');
  const fragmentLine = /^#L([1-9][0-9]*)$/.exec(location.hash)?.[1];
  const returning = history.state?.readerReturn;
  return {scope: friendlyScope || p.get('scope') || (legacyFile ? scopeKey('file:' + legacyFile) : ''), selected:p.get('selected')??'',lens:(['structure','behavior','impact','guarantees'].includes(lens)?lens:'structure') as Lens,
    flow:p.get('flow')??'',observation:p.get('observation')??'',query:p.get('q')??'',limit:Math.max(3,Math.min(500,Number(p.get('limit'))||12)),
    source:path.surface === 'source' || p.get('source')==='1'||p.get('tab')==='source',line:Math.max(0,Number(fragmentLine ?? p.get('line'))||0),step:p.get('step')??'',evidence:p.get('evidence')??'',panel:p.get('panel')??'scope',relation:p.get('relation')??'',boundaryLimit:Math.max(2,Math.min(500,Number(p.get('neighbors'))||4)),returnTo:canonicalReturn(p.get('return')??returning?.href??''),returnLabel:(p.get('returnLabel')??returning?.label??'').slice(0,200)};
}
export function pyramidUrl(value: PyramidNavigation): string {
  const p = new URLSearchParams();
  if(value.selected)p.set('selected',value.selected);
  if(value.lens!=='structure')p.set('lens',value.lens);
  if(value.flow)p.set('flow',value.flow);
  if(value.observation)p.set('observation',value.observation);
  if(value.query)p.set('q',value.query);
  if(value.limit!==12)p.set('limit',String(value.limit));
  if(value.step)p.set('step',value.step);
  if(value.evidence)p.set('evidence',value.evidence);
  if(value.relation)p.set('relation',value.relation);
  if(value.panel!=='scope')p.set('panel',value.panel);
  if(value.boundaryLimit!==4)p.set('neighbors',String(value.boundaryLimit));
  if(value.source && !scopeIdFromKey(value.scope).startsWith('file:'))p.set('tab','source');
  let href=scopeHref(value.scope,value.source);
  if(p.size)href+='?'+p;
  if(value.line)href+='#L'+value.line;
  const returning=canonicalReturn(value.returnTo);
  return contextualHref(href,returning?{readerReturn:{href:returning,label:value.returnLabel,state:{...linkState(returning)}}}:{});
}
export interface SavedFrame {scope:string;lens:Lens;flow:string;viewport:Viewport}
