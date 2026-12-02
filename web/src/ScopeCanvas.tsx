import { memo, useEffect, useMemo, useRef } from 'react';
import { Background, BackgroundVariant, Controls, Handle, MiniMap, Position, ReactFlow, ReactFlowProvider, useNodesInitialized, useNodesState, useReactFlow } from '@xyflow/react';
import type { Edge, Node, NodeProps, Viewport } from '@xyflow/react';
import type { ScopeGraphData, ScopeNode } from './hierarchyModel';
import '@xyflow/react/dist/style.css';

const ScopeCard=memo(function ScopeCard({data}:NodeProps<Node<ScopeGraphData>>) {
  return <div className={`pyr-node ${data.selected?'is-selected':''} ${data.current?'is-current':''} ${data.external?'is-boundary':''} ${data.flowStep?'is-flow':''}`}>
    <Handle type="target" position={Position.Top}/>
    <div className="pyr-node-kind">{data.external?'Outside this scope':data.kind}{data.guaranteeCount ? <span className="pyr-node-guarantee" title="Catalog guarantees associated with this scope">{data.guaranteeCount} claims</span>:null}</div>
    <strong>{data.label}</strong><div className="pyr-node-subtitle">{data.subtitle}</div>
    {!data.current && <button className="nodrag pyr-node-enter" onClick={event=>{event.stopPropagation();data.onExplore(data.node);}} aria-label={`Explore ${data.label}`}>
      {data.flowStep?'Inspect source':data.external?'Follow boundary':data.node.kind==='symbol'?'Inspect evidence':'Explore inside'}
    </button>}
    <Handle type="source" position={Position.Bottom}/>
  </div>;
});
const nodeTypes={scope:ScopeCard};
interface Props {
  nodes:Node<ScopeGraphData>[];edges:Edge[];scopeId:string;frameKey:string;compact:boolean;
  savedViewport?:Viewport;onSelect:(id:string)=>void;onEnter:(node:ScopeNode)=>void;
  onRelation:(edge:Edge)=>void;onViewport:(viewport:Viewport)=>void;
}
function CanvasInner(props:Props) {
  const flow=useReactFlow();const initialized=useNodesInitialized();const settled=useRef('');const ready=useRef(false);const frameGeneration=useRef(0);
  const [nodes,setNodes,onNodesChange]=useNodesState<Node<ScopeGraphData>>(props.nodes);
  useEffect(()=>setNodes(previous=>props.nodes.map(node=>{
    const measured=previous.find(p=>p.id===node.id)?.measured;
    return measured?{...node,measured}:node;
  })),[props.nodes,setNodes]);
  const ids=useMemo(()=>new Set(props.nodes.map(n=>n.id)),[props.nodes]);
  useEffect(()=>{
    if(!props.nodes.length||!initialized||!flow.viewportInitialized||settled.current===props.frameKey)return;
    ready.current=false;
    const generation=++frameGeneration.current;
    let canceled=false,attempts=0,timer:ReturnType<typeof setTimeout>;
    const frame=async()=>{
      if(canceled||generation!==frameGeneration.current)return;
      const targets=props.compact||props.nodes.some(n=>n.data.flowStep)?props.nodes.filter(n=>!n.data.external).slice(0,3):props.nodes;
      let applied=false;
      if(props.savedViewport)applied=await flow.setViewport(props.savedViewport,{duration:0});
      else {
        applied=await flow.fitView({nodes:targets.map(n=>({id:n.id})),padding:'36px',maxZoom:1,minZoom:.25,duration:0});
      }
      if(canceled||generation!==frameGeneration.current)return;
      if(applied){settled.current=props.frameKey;ready.current=true;props.onViewport(flow.getViewport());}
      else if(++attempts<8)timer=setTimeout(frame,80);
    };
    timer=setTimeout(frame,40);
    return()=>{canceled=true;clearTimeout(timer);};
  },[props.frameKey,flow,initialized]);
  async function manualFrame(action:()=>Promise<boolean>){
    const generation=++frameGeneration.current;
    settled.current=props.frameKey;ready.current=false;
    const applied=await action();
    if(generation===frameGeneration.current&&applied){ready.current=true;props.onViewport(flow.getViewport());}
  }
  return <ReactFlow nodes={nodes} onNodesChange={onNodesChange} edges={props.edges} nodeTypes={nodeTypes} minZoom={.1} maxZoom={2.5}
    onNodeClick={(_,node)=>props.onSelect(node.id)} onNodeDoubleClick={(_,node)=>props.onEnter(node.data.node)}
    onEdgeClick={(_,edge)=>{if(!edge.data?.hierarchy)props.onRelation(edge);}}
    onPaneClick={()=>props.onSelect(props.scopeId)}
    onMoveEnd={(_,viewport)=>{if(ready.current&&settled.current===props.frameKey)props.onViewport(viewport);}}
    nodesDraggable={false} nodesConnectable={false} elementsSelectable selectionOnDrag={false} zIndexMode="manual" elevateEdgesOnSelect={false}
    onlyRenderVisibleElements={false} proOptions={{hideAttribution:true}}
    onInit={()=>{}} aria-label="Architecture graph" defaultViewport={props.savedViewport??{x:0,y:0,zoom:1}}>
    <Background variant={BackgroundVariant.Dots} gap={24} size={1} color="#d9d5cf"/>
    <Controls showInteractive={false} showFitView={false}/>
    <div className="pyr-framing-controls"><button disabled={!initialized||!flow.viewportInitialized} onClick={()=>manualFrame(()=>flow.fitView({padding:'36px',maxZoom:1}))}>Fit full graph</button><button disabled={!initialized||!flow.viewportInitialized||!props.nodes.some(n=>n.data.selected)} onClick={()=>{const selected=props.nodes.find(n=>n.data.selected);if(selected)manualFrame(()=>flow.fitView({nodes:[{id:selected.id}],padding:'70px',maxZoom:1}));}}>Focus selected</button></div>
    {!props.compact&&<MiniMap pannable zoomable nodeColor={node=>node.selected?'#433b85':'#aaa3cc'} maskColor="#faf8f4bb" style={{background:'#fffefb',width:130,height:85}}/>}
    <div className="pyr-canvas-state" aria-live="polite">{ids.size} visible nodes</div>
  </ReactFlow>;
}
export default function ScopeCanvas(props:Props){return <ReactFlowProvider><CanvasInner {...props}/></ReactFlowProvider>;}
