/* The non-active parent stays in the same world while one child is edited. */
function statechartParentLayout(record,callId,childBounds) {
  const graph=record?.definition?.graph || {nodes:[],transitions:[]};
  const saved=new Map((record?.layout?.nodes || []).map(node=>[node.id,node]));
  const nodes=graph.nodes.map((node,index)=>({...node,x:saved.get(node.id)?.x ?? 130+index*260,y:saved.get(node.id)?.y ?? 180}));
  const edges=graph.transitions.map(edge=>{
    const display=record?.layout?.edges?.find(row=>row.id===edge.id)?.executionTarget,placed=saved.get(display);
    if(!placed)return edge;
    if(!nodes.some(node=>node.id===display))nodes.push({...placed});
    return {...edge,target:display,completionTarget:edge.target};
  });
  const edge=edges.find(edge=>edge.id===callId),source=nodes.find(node=>node.id===edge?.source),target=nodes.find(node=>node.id===edge?.target);
  const at=record?.layout?.edges?.find(item=>item.id===callId)?.position;
  const width=Math.max(400,(childBounds?.width || 500)+64),height=Math.max(240,(childBounds?.height || 180)+112);
  const frame={x:at?.x ?? ((source?.x || 130)+(target?.x || 760))/2-110,y:(at?.y ?? source?.y ?? 180)-70,width,height};
  for(const node of nodes){
    if(node.id===edge?.source)node.x=Math.min(node.x,frame.x-160);
    else if(node.x>=frame.x-65 && node.x<frame.x+width+70)node.x=frame.x+width+160;
  }
  const bypasses={};let lane=0;
  for(const branch of edges){
    if(branch.id===callId)continue;
    const from=nodes.find(node=>node.id===branch.source),to=nodes.find(node=>node.id===branch.target);
    if(from && to && from.x<frame.x && to.x>frame.x+frame.width
      && Math.min(from.y,to.y)<frame.y+frame.height+24 && Math.max(from.y,to.y)>frame.y-24){
      bypasses[branch.id]={y:frame.y+frame.height+76+lane*76,left:frame.x-58-lane*20,right:frame.x+frame.width+58+lane*20};lane++;
    }
  }
  const boxes=[frame,...nodes.map(node=>({x:node.x-65,y:node.y-36,width:130,height:72})),
    ...Object.values(bypasses).map(route=>({x:route.left,y:route.y-44,width:route.right-route.left,height:64}))];
  const x=Math.min(...boxes.map(box=>box.x))-32,y=Math.min(...boxes.map(box=>box.y))-32;
  const bounds={x,y,width:Math.max(...boxes.map(box=>box.x+box.width))-x+32,height:Math.max(...boxes.map(box=>box.y+box.height))-y+32};
  return {nodes,edges,decisions:graph.decisions || [],frame,callId,bypasses,bounds,focusBounds:bounds,
    graphOrigin:{x:frame.x+32-(childBounds?.x || 0),y:frame.y+72-(childBounds?.y || 0)}};
}

function StatechartParentScene({layout,card,catalog,records,path,onBack,liveState={},runFacts=[],controlContext={}}) {
  const B=BehaviorDraft;
  const graph=B.graphFromRecord(card,catalog,path[0]);
  const runtime=B.boardRuntime(graph,runFacts,liveState,{...controlContext,unitId:card?.unit_id,machine:card?.state_machine});
  const label=node=>catalog?.state_fields?.[node?.field]?.labels?.[node?.value] || node?.value || '状态';
  const stateMark=node=>{
    const single=node.sourceAlternatives?.length>1?null:node;
    return <BehaviorStateMark field={single?.field} value={single?.value}
      view={behaviorStateView(card,single?.field,single?.value)}/>;
  };
  const groups=layout.decisions.filter(item=>item.mode!=='fixed').map((decision,index)=>{
    const source=layout.nodes.find(node=>node.id===decision.source);
    return source?{...decision,key:B.decisionKey(decision.source,decision.trigger),x:source.x+125,y:source.y}:null;
  }).filter(Boolean);
  const pathTo=(from,to)=>`M ${from.x} ${from.y} C ${(from.x+to.x)/2} ${from.y}, ${(from.x+to.x)/2} ${to.y}, ${to.x} ${to.y}`;
  const frame=layout.frame;
  return <div className="statechart-parent-scene" data-statechart-parent="true">
    <svg className="statechart-parent-connections"><defs><marker id="statechart-parent-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M2 1 8 5 2 9"/></marker></defs>
      {groups.map(group=>{const source=layout.nodes.find(node=>node.id===group.source);return <g key={group.key}><path d={pathTo({x:source.x+60,y:source.y},{x:group.x-24,y:group.y})}/>
        {layout.edges.some(edge=>runtime.running.has(edge.id) && B.decisionKey(edge.source,edge.trigger)===group.key)
          && <path className="behavior-connection-flow" d={pathTo({x:source.x+60,y:source.y},{x:group.x-24,y:group.y})}/>}
        {group.trigger && <foreignObject x={source.x-65} y={source.y-59} width="140" height="26"><span className="statechart-parent-edge-label">{trainingSharedEventText(group.trigger,catalog)}</span></foreignObject>}</g>;})}
      {layout.edges.map(edge=>{
        const source=layout.nodes.find(node=>node.id===edge.source),target=layout.nodes.find(node=>node.id===edge.target);if(!source || !target)return null;
        const group=groups.find(group=>group.key===B.decisionKey(edge.source,edge.trigger));
        const from=group?{x:group.x+24,y:group.y}:{x:source.x+60,y:source.y};
        const expanded=edge.id===layout.callId,to=expanded?{x:frame.x,y:frame.y+frame.height/2}:{x:target.x-60,y:target.y};
        const returnNode=layout.nodes.find(node=>node.id===edge.completionTarget);
        const bypass=layout.bypasses[edge.id];
        const record=records.find(record=>record.teaching_id===edge.behavior?.teaching_id);
        const title=[edge.trigger?trainingSharedEventText(edge.trigger,catalog):'',edge.behavior?record?.name || '引用行为':behaviorTransitionActionLabel({steps:edge.steps},catalog)].filter(Boolean).join(' · ');
        const route=bypass?`M ${from.x} ${from.y} H ${bypass.left} V ${bypass.y} H ${bypass.right} V ${to.y} H ${to.x}`:pathTo(from,to);
        return <g key={edge.id} data-parent-transition={edge.id} data-transition-running={runtime.running.has(edge.id)?'true':'false'}><path d={route} markerEnd="url(#statechart-parent-arrow)"/>
          {runtime.running.has(edge.id) && <path d={route} className="behavior-connection-flow"/>}
          {returnNode && <path d={pathTo({x:target.x,y:target.y+28},{x:returnNode.x,y:returnNode.y+28})} markerEnd="url(#statechart-parent-arrow)"><title>任务完成并确认停稳后回到{label(returnNode)}</title></path>}
          {expanded && <path d={pathTo({x:frame.x+frame.width,y:frame.y+frame.height/2},{x:target.x-60,y:target.y})} markerEnd="url(#statechart-parent-arrow)"/>}
          {expanded && runtime.running.has(edge.id) && <path className="behavior-connection-flow" d={pathTo({x:frame.x+frame.width,y:frame.y+frame.height/2},{x:target.x-60,y:target.y})}/>}
          {!expanded && <foreignObject x={bypass?frame.x+8:from.x+10} y={bypass?bypass.y-35:Math.min(from.y,to.y)-32} width={bypass?frame.width-16:Math.max(110,to.x-from.x-20)} height="30"><span className="statechart-parent-edge-label">{title}</span></foreignObject>}
        </g>;
      })}
    </svg>
    {layout.nodes.map(node=><div key={node.id} className={`behavior-state statechart-parent-state${B.nodeIsCurrent(card,node,liveState,controlContext)?' is-physical':''}${runtime.nodeId===node.id?' is-flow-current':''}`} data-parent-state={node.id}
      data-node-physical={B.nodeIsCurrent(card,node,liveState,controlContext)?'true':'false'}
      data-node-running={runtime.nodeId===node.id?'true':'false'}
      style={{left:node.x-60,top:node.y-28}}><span className="behavior-state__content">
        <span className="behavior-state__glyph">{stateMark(node)}</span>
        <span className="behavior-state__label">{label(node)}</span>
      </span></div>)}
    {groups.map(group=><div key={group.key} className="behavior-shared-decision statechart-parent-decision" data-decision-mode={group.mode} style={{left:group.x-24,top:group.y-24}}><span><small>{ResponsePolicies.modes[group.mode]}</small></span></div>)}
    <section className="statechart-composite-frame" data-statechart-composite={path[path.length-1]?.teaching_id} style={{left:frame.x,top:frame.y,width:frame.width,height:frame.height}}>
      <header><div><nav aria-label="行为层级路径">{path.map((record,index)=><React.Fragment key={index}>{index>0?' / ':''}{index<path.length-1?<button type="button" onClick={()=>onBack(index)}>{record.name}</button>:record.name}</React.Fragment>)}</nav></div>
        <div><button type="button" onClick={()=>onBack(-1)}>收起 ↑</button></div>
      </header>
    </section>
  </div>;
}
Object.assign(window,{StatechartParentScene,statechartParentLayout});
