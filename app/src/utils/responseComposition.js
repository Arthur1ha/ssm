/* A display graph for event response references. Nothing here is a physical
 * state, an execution plan or an additional source of device capabilities. */
const ResponseComposition = (() => {
  const finite=value=>typeof value==='number' && Number.isFinite(value);
  const candidateKey=(candidate,index=0)=>`candidate:${candidate?.teaching_id || `draft-${index}`}`;
  const rect=(id,kind,x,y,width,height,extra={})=>({id,kind,x,y,width,height,...extra});
  const position=(node,positions)=>{
    const saved=positions?.[node.id];
    return saved && finite(saved.x) && finite(saved.y)?{...node,x:saved.x,y:saved.y}:node;
  };
  const box=value=>({x:finite(value?.x)?value.x:0,y:finite(value?.y)?value.y:0,
    width:finite(value?.width)?Math.max(0,value.width):0,height:finite(value?.height)?Math.max(0,value.height):0});
  const union=boxes=>{
    if(!boxes.length)return {x:0,y:0,width:1080,height:320};
    const x=Math.min(...boxes.map(item=>item.x))-28,y=Math.min(...boxes.map(item=>item.y))-28;
    return {x,y,width:Math.max(...boxes.map(item=>item.x+item.width))-x+28,
      height:Math.max(...boxes.map(item=>item.y+item.height))-y+28};
  };
  function connect(id,from,to,extra={}) {
    const x=from.x+from.width,y=from.y+from.height/2,tx=to.x,ty=to.y+to.height/2;
    const bend=x+Math.max(32,(tx-x)*.42);
    const path=Math.abs(y-ty)<1?`M ${x} ${y} H ${tx}`
      :`M ${x} ${y} H ${bend-12} Q ${bend} ${y} ${bend} ${y+(ty>y?12:-12)} V ${ty+(ty>y?-12:12)} Q ${bend} ${ty} ${bend+12} ${ty} H ${tx}`;
    return {id,source:from.id,target:to.id,path,x:x+18,y:ty-18,...extra};
  }
  function layout(draft,records=[],options={}) {
    const candidates=draft?.definition?.candidates || [],positions=options.positions || {};
    const fixed=draft?.definition?.mode==='fixed';
    const initialHeight=Math.max(1,candidates.length)*202-48;
    const center=40+initialHeight/2;
    const event=position(rect('event','event',0,center-57,232,114),positions);
    const decision=position(rect('decision','decision',304,center-74,248,148),positions);
    const nodes=fixed?[event]:[event,decision],connections=fixed?[]:[connect('event-choice',event,decision)];
    const graph=box(options.graphBounds);
    let nextY=40,frame=null,graphOrigin={x:0,y:0};
    candidates.forEach((candidate,index)=>{
      const record=records.find(item=>item.teaching_id===candidate.teaching_id);
      const node=position(rect(candidateKey(candidate,index),'candidate',fixed?480:800,nextY,288,154,
        {index,teachingId:candidate.teaching_id,record}),positions);
      const expanded=!!candidate.teaching_id && options.expandedTeachingId===candidate.teaching_id;
      node.expanded=expanded;
      nodes.push(node);
      connections.push(connect(`branch-${node.id}`,fixed?event:decision,node,{index}));
      nextY=Math.max(nextY+202,node.y+node.height+48);
      if(expanded){
        frame={id:`frame:${candidate.teaching_id}`,x:node.x-20,y:node.y+node.height+26,
          width:Math.max(360,graph.width+64),height:Math.max(220,graph.height+100),teachingId:candidate.teaching_id};
        graphOrigin={x:frame.x+32-graph.x,y:frame.y+68-graph.y};
        connections.push({id:'behavior-expansion',source:node.id,target:frame.id,kind:'expansion',
          path:`M ${node.x+node.width/2} ${node.y+node.height} V ${frame.y}`});
        nextY=Math.max(nextY,frame.y+frame.height+48);
      }
    });
    const add=position(rect('add','add',fixed?480:800,candidates.length?nextY:40,288,candidates.length?52:116),positions);
    if(!fixed || !candidates.length)nodes.push(add);
    if(!candidates.length)connections.push(connect('empty-branch',fixed?event:decision,add,{kind:'empty'}));
    const outcome=position(rect('outcome','outcome',decision.x,decision.y+decision.height+96,248,62),positions);
    if(!fixed)nodes.push(outcome);
    if(!fixed)connections.push({id:'choice-outcome',source:decision.id,target:outcome.id,kind:'outcome',
      path:`M ${decision.x+decision.width/2} ${decision.y+decision.height} V ${outcome.y}`});
    const extents=[...nodes,...(frame?[frame]:[])];
    return {nodes,connections,bounds:union(extents),graphOrigin,frame};
  }
  function branchLabel(candidate,catalog,mode) {
    if(mode==='fixed')return '固定执行';
    const conditions=candidate?.conditions || [];
    if(conditions.length){
      const condition=conditions[0],field=catalog?.state_fields?.[condition.field];
      const values=condition.op==='in'?condition.value:[condition.value];
      const labels=(Array.isArray(values)?values:[values]).map(value=>field?.labels?.[value]
        || (typeof value==='boolean'?(value?'是':'否'):String(value)));
      return `${field?.label || condition.field}：${labels.join(' / ')}${conditions.length>1?'…':''}`;
    }
    const text=candidate?.situation?.trim();
    return text || (mode==='conditions'?'满足条件时':'适合此刻时');
  }
  function actionNames(record,catalog) {
    if(record?.definition?.graph)return [`完整行为 · ${record.definition.graph.nodes.length} 个状态 · ${record.definition.graph.transitions.length} 条转换`];
    return (record?.definition?.steps || []).map(step=>{
      const edge=catalog?.transitions?.find(item=>step.transition_ids?.includes(item.id));
      return edge?catalog?.presentation?.actions?.[edge.action] || edge.destination_label || edge.action:'能力待同步';
    });
  }
  return {layout,candidateKey,branchLabel,actionNames};
})();
window.ResponseComposition=ResponseComposition;
