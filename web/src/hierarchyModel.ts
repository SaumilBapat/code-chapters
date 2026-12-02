import type { Edge, Node } from '@xyflow/react';
export type Lens = 'structure' | 'behavior' | 'impact' | 'guarantees';
export interface SourceRef { path?: string; file?: string; line?: number; endLine?: number; start?: number; end?: number; sha256?: string; symbol?: string; fileId?:string; fileKey?:string; symbolId?:string; symbolKey?:string; excerpt?:string; sourceUrl?:string }
export interface ScopeNode {
  id: string; key: string; parentId?: string; parentKey?: string; level: number;
  kind: string; label: string; description?: string; method?: string;
  fileCount?: number; symbolCount?: number; childrenCount?: number; childCount?: number;
  hasChildren?: boolean; source?: SourceRef; sha256?: string;
}
export interface ScopeRelation {
  id: string; source: string; target: string; kind: string; count: number;
  support?: string[]; supportingIds?: string[]; method?: string; resolved?: boolean; resolution?:string;
  evidence?: SourceRef[];
}
export interface ScopeDocument {
  schema: string; snapshotSha256: string; node: ScopeNode; ancestors: ScopeNode[];
  children: ScopeNode[]; relations: ScopeRelation[]; neighbors?: ScopeNode[];
  evidence?: { records?: { id:string; file?:string; line?:number; from?:string; to?:string; relation?:string; resolved?:boolean }[]; sourceRecord?:Record<string,unknown> };
  references?:{id:string;file?:string;line?:number;from?:string;to?:string;relation?:string;resolved?:boolean}[];
}
export interface ArchitectureIndex {
  schema: string; snapshotSha256: string; rootId: string; rootKey: string;
  levels?: (string | { level: number; label: string })[]; summary?: Record<string, number | string | boolean>;
  sourceCommit?: string; nodes?: ScopeNode[]; lookup?:ScopeNode[];
}
export interface CatalogEvidence extends SourceRef {
  id: string; kind: string; status: string; claim?: string; sourceUrl?: string;
  receipt?: unknown;
}
export interface Observation {
  id: string; title: string; summary: string; whyItMatters?: string; classification: string;
  status: string; evidenceIds: string[]; anchorFiles: string[]; scopeIds?: string[];
  drill?: { label: string; file: string; symbol?: string; line?: number; scopeId?: string; scopeKey?: string }[];
  entryScopeId?: string; entryScopeKey?: string; source?:SourceRef; next?:string;
}
export interface FlowStep {
  id: string; label: string; description?: string; kind?: string; source?: SourceRef;
  evidenceIds?: string[]; scopeIds?: string[]; scopeKey?: string;
  entryScopeId?:string; entryScopeKey?:string;
}
export interface ArchitectureFlow {
  id: string; label: string; summary: string; status: string; anchorFiles?: string[]; scopeIds?: string[];
  entryScopeId?:string; entryScopeKey?:string; classification?:string;
  steps: FlowStep[]; edges: { from: string; to: string; label?: string; kind?: string }[];
}
export interface Guarantee {
  id: string; label: string; property: string; status: string; scope: string;
  anchorFiles?: string[]; scopeIds?: string[]; evidenceIds: string[]; premises: string[];
  entryScopeId?:string; entryScopeKey?:string; unsupportedOrUnknown?:string[];
}
export interface ArchitectureCatalog {
  schema: string; sourceCommit: string; provenance?: Record<string, unknown>;
  purpose: { title: string; promise: string; summary: string; outcomes?: string[]; evidenceIds?:string[] };
  observations: Observation[]; flows: ArchitectureFlow[]; guarantees: Guarantee[];
  evidence: CatalogEvidence[]; trustBoundaries?: { id?: string; label?: string; description?: string; summary?:string; evidenceIds?: string[] }[];
  areas?:{id:string;key:string;label:string;summary:string;anchorFiles:string[];evidenceIds:string[]}[];
  drillPaths?:{id:string;title:string;summary:string;stages:{label:string;scopeId?:string;scopeKey?:string;source?:SourceRef;flowId?:string;observationId?:string;evidenceIds?:string[]}[]}[];
  changeImpact?:{id:string;title:string;summary:string;entryScopeId:string;scopeIds?:string[];anchorFiles?:string[];evidenceIds:string[];reviewSources:SourceRef[];recommendedChecks:string[]}[];
}
export const LEVEL_NAMES = ['Purpose', 'Architecture', 'Subsystems', 'Components', 'Operations', 'Source & evidence'];
export function scopeKey(id: string): string {
  return [...new TextEncoder().encode(id)].map(v => v.toString(16).padStart(2, '0')).join('');
}
export const sourcePath = (source?: SourceRef) => source?.path ?? source?.file ?? '';
export const levelIndex = (node?: ScopeNode) => Math.max(0, Math.min(5, node?.level ?? 0));
export const humanKind = (kind: string) => kind.replace(/[-_]/g, ' ');
export const count = (n = 0) => n.toLocaleString();
export const isLeaf = (n: ScopeNode) => ['symbol','function','operation'].includes(n.kind) || n.id.startsWith('symbol:');
export const nodeHasInterior = (n: ScopeNode) => n.hasChildren ?? ((n.childrenCount ?? n.childCount ?? 0) > 0 || !isLeaf(n));
export interface ScopeGraphData extends Record<string, unknown> {
  label: string; kind: string; subtitle: string; selected: boolean; current: boolean;
  node: ScopeNode; onExplore: (node: ScopeNode) => void;
  external?:boolean; flowStep?:FlowStep; guaranteeCount?:number;
}
export function structuralGraph(scope: ScopeDocument, selected: string, query: string, limit: number, compact: boolean,
  onExplore: (node: ScopeNode) => void, lens: Lens,boundaryLimit=4): { nodes: Node<ScopeGraphData>[]; edges: Edge[]; total: number; hidden: number; shown: ScopeNode[]; hiddenNeighbors:number; boundaryCount:number; hiddenRelations:number } {
  const matching = scope.children.filter(n => `${n.label} ${n.kind} ${sourcePath(n.source)}`.toLowerCase().includes(query.toLowerCase()));
  if(query)matching.sort((a,b)=>Number(b.label.toLowerCase()===query.toLowerCase())-Number(a.label.toLowerCase()===query.toLowerCase()));
  const shown = matching.slice(0, limit);
  const selectedChild = matching.find(n => n.id === selected);
  if (selectedChild && !shown.some(n => n.id === selected)) shown.unshift(selectedChild);
  const columns = compact ? 1 : shown.length <= 2 ? 2 : 3;
  const nodeWidth = compact ? 252 : 244;
  const gapX = 46, gapY = 65;
  const canvasWidth = columns * nodeWidth + (columns - 1) * gapX;
  const boundaries=(scope.neighbors??[]).filter(n=>n.id!==scope.node.id&&!scope.children.some(c=>c.id===n.id));
  const boundaryNodes=boundaries.slice(0,compact&&boundaryLimit===4?2:boundaryLimit);
  const selectedBoundary=boundaries.find(n=>n.id===selected);if(selectedBoundary&&!boundaryNodes.some(n=>n.id===selected))boundaryNodes.unshift(selectedBoundary);
  const all = [scope.node, ...shown,...boundaryNodes];
  const nodes: Node<ScopeGraphData>[] = all.map((node,i) => ({
    id: node.id, type: 'scope', zIndex:10,position: i === 0 ? {x:(canvasWidth-nodeWidth)/2,y:0} : i>shown.length ?
      {x:canvasWidth+90,y:165+(i-shown.length-1)*150} : {x:((i-1)%columns)*(nodeWidth+gapX),y:165+Math.floor((i-1)/columns)*(102+gapY)},
    data: {label:node.label,kind:humanKind(node.kind),subtitle: isLeaf(node) ? `Line ${node.source?.line ?? 1}` :
      `${count(node.fileCount)} files · ${count(node.symbolCount)} declarations`,selected:node.id===selected,current:i===0,node,onExplore,external:i>shown.length},
    selected:node.id===selected, style:{width:nodeWidth},
  }));
  const visible = new Set(nodes.map(n => n.id));
  const dependencies = scope.relations.filter(r => visible.has(r.source) && visible.has(r.target) && r.source !== r.target);
  const supportEdges: Edge[] = dependencies.map(r => ({id:r.id,source:r.source,target:r.target,label:`${humanKind(r.kind)}${r.count>1?` · ${count(r.count)}`:''}`,
    type:'smoothstep',zIndex:0,data:{relation:r},style:{stroke: r.resolved === false || /candidate|declared|reference/.test(r.method ?? '') ? '#a56b35' : '#6b61a8',strokeWidth:1.5,
      strokeDasharray:r.resolved === false?'5 4':undefined},labelStyle:{fill:'#262630',fontSize:12},labelBgStyle:{fill:'#fffefb'},labelBgPadding:[5,3],
    markerEnd:{type:'arrowclosed' as any,color:'#6b61a8'},
  }));
  const edges: Edge[] = shown.map(n => ({id:`hierarchy:${n.id}`,source:scope.node.id,target:n.id,type:'smoothstep',zIndex:0,selectable:false,focusable:false,style:{stroke:'#b5afc5',strokeWidth:1},data:{hierarchy:true}}));
  return {nodes,edges: lens==='impact' ? [...edges,...supportEdges.filter(e=>e.source===selected||e.target===selected||selected===scope.node.id)] : [...edges,...supportEdges],
    total:matching.length,hidden:matching.length-shown.length,shown,hiddenNeighbors:boundaries.length-boundaryNodes.length,boundaryCount:boundaries.length,hiddenRelations:scope.relations.length-dependencies.length};
}
