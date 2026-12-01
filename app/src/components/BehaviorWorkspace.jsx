/* The board remembers presentation positions and clear routes independently of
 * physical state. A dragged node only invalidates its own or obstructed paths. */
function behaviorBoardSegmentBlocked(a,b,boxes) {
  return boxes.some(box=>a.x===b.x
    ? a.x>box.x && a.x<box.x+box.width && Math.max(a.y,b.y)>box.y && Math.min(a.y,b.y)<box.y+box.height
    : a.y>box.y && a.y<box.y+box.height && Math.max(a.x,b.x)>box.x && Math.min(a.x,b.x)<box.x+box.width);
}
function behaviorBoardRoute(start,end,boxes,used=[]) {
  const margin=12,xs=[start.x,end.x],ys=[start.y,end.y];
  boxes.forEach(box=>{xs.push(box.x-margin,box.x+box.width+margin);ys.push(box.y-margin,box.y+box.height+margin);});
  used.forEach(([a,b])=>{if(a.x===b.x)xs.push(a.x-margin,a.x+margin);else ys.push(a.y-margin,a.y+margin);});
  xs.push(Math.min(...xs)-36,Math.max(...xs)+36);ys.push(Math.min(...ys)-36,Math.max(...ys)+36);
  const sorted=values=>[...new Set(values)].sort((a,b)=>a-b),x=sorted(xs),y=sorted(ys),width=x.length;
  const inside=point=>boxes.some(box=>point.x>box.x && point.x<box.x+box.width && point.y>box.y && point.y<box.y+box.height);
  if(inside(start) || inside(end))return [];
  const id=(ix,iy)=>iy*width+ix,origin=id(x.indexOf(start.x),y.indexOf(start.y)),target=id(x.indexOf(end.x),y.indexOf(end.y));
  // Most board connections fit a clear three-segment corridor. Checking
  // these first avoids building a full visibility grid during pointer moves.
  const corridorCost=path=>{
    if(path.slice(1).some((b,index)=>behaviorBoardSegmentBlocked(path[index],b,boxes)))return Infinity;
    let cost=0;
    for(let index=1;index<path.length;index++){
      const a=path[index-1],b=path[index];cost+=Math.abs(a.x-b.x)+Math.abs(a.y-b.y)+16;
      for(const [p,q] of used){
        if(a.y===b.y && p.y===q.y && p.y===a.y && Math.max(Math.min(a.x,b.x),Math.min(p.x,q.x))<Math.min(Math.max(a.x,b.x),Math.max(p.x,q.x))
          || a.x===b.x && p.x===q.x && p.x===a.x && Math.max(Math.min(a.y,b.y),Math.min(p.y,q.y))<Math.min(Math.max(a.y,b.y),Math.max(p.y,q.y)))cost+=260;
        if(a.y===b.y && p.x===q.x && p.x>=Math.min(a.x,b.x) && p.x<=Math.max(a.x,b.x) && a.y>Math.min(p.y,q.y) && a.y<Math.max(p.y,q.y)
          || a.x===b.x && p.y===q.y && p.y>=Math.min(a.y,b.y) && p.y<=Math.max(a.y,b.y) && a.x>Math.min(p.x,q.x) && a.x<Math.max(p.x,q.x))cost+=140;
      }
    }
    return cost;
  };
  const corridors=[...y.map(py=>[start,{x:start.x,y:py},{x:end.x,y:py},end]),
    ...x.map(px=>[start,{x:px,y:start.y},{x:px,y:end.y},end])];
  let corridor=null,best=Infinity;
  for(const candidate of corridors){const path=candidate.filter((p,index,all)=>!index || p.x!==all[index-1].x || p.y!==all[index-1].y);
    const cost=corridorCost(path);if(cost<best){best=cost;corridor=path;}}
  if(corridor)return corridor;
  const points=y.flatMap(py=>x.map(px=>({x:px,y:py}))),valid=points.map(point=>!inside(point));
  const distances=new Map(),parents=new Map(),heap=[];
  const push=row=>{heap.push(row);let index=heap.length-1;while(index){const parent=(index-1)>>1;if(heap[parent].score<=row.score)break;heap[index]=heap[parent];index=parent;}heap[index]=row;};
  const pop=()=>{const top=heap[0],last=heap.pop();if(heap.length){let index=0;while(index*2+1<heap.length){let child=index*2+1;if(child+1<heap.length && heap[child+1].score<heap[child].score)child++;if(heap[child].score>=last.score)break;heap[index]=heap[child];index=child;}heap[index]=last;}return top;};
  const startKey=origin+':0';distances.set(startKey,0);push({point:origin,axis:0,cost:0,score:0,key:startKey});let found=null;
  while(heap.length){
    const current=pop();if(current.cost!==distances.get(current.key))continue;
    if(current.point===target){found=current.key;break;}
    const ix=current.point%width,iy=Math.floor(current.point/width),a=points[current.point];
    for(const [nx,ny,axis] of [[ix-1,iy,1],[ix+1,iy,1],[ix,iy-1,2],[ix,iy+1,2]]){
      if(nx<0 || nx>=width || ny<0 || ny>=y.length)continue;
      const next=id(nx,ny),b=points[next];if(!valid[next] || behaviorBoardSegmentBlocked(a,b,boxes))continue;
      let overlaps=0,crossings=0;
      for(const [p,q] of used){
        if(axis===1 && p.y===q.y && p.y===a.y && Math.max(Math.min(a.x,b.x),Math.min(p.x,q.x))<Math.min(Math.max(a.x,b.x),Math.max(p.x,q.x))
          || axis===2 && p.x===q.x && p.x===a.x && Math.max(Math.min(a.y,b.y),Math.min(p.y,q.y))<Math.min(Math.max(a.y,b.y),Math.max(p.y,q.y)))overlaps++;
        if(axis===1 && p.x===q.x && p.x>=Math.min(a.x,b.x) && p.x<=Math.max(a.x,b.x) && a.y>Math.min(p.y,q.y) && a.y<Math.max(p.y,q.y)
          || axis===2 && p.y===q.y && p.y>=Math.min(a.y,b.y) && p.y<=Math.max(a.y,b.y) && a.x>Math.min(p.x,q.x) && a.x<Math.max(p.x,q.x))crossings++;
      }
      const cost=current.cost+Math.abs(a.x-b.x)+Math.abs(a.y-b.y)+(current.axis && current.axis!==axis?16:0)+overlaps*260+crossings*140,key=next+':'+axis;
      if(cost>=(distances.get(key)??Infinity))continue;
      distances.set(key,cost);parents.set(key,current.key);push({point:next,axis,cost,key,score:cost+Math.abs(b.x-end.x)+Math.abs(b.y-end.y)});
    }
  }
  // Overlapping components may make an endpoint unreachable. Keep the label
  // visible rather than drawing a fallback line through somebody else's card.
  if(!found)return [];
  const result=[];for(let key=found;key;key=parents.get(key))result.push(points[Number(key.split(':')[0])]);result.reverse();
  return result.filter((point,index)=>!index || index===result.length-1 || (result[index-1].x===point.x)!==(point.x===result[index+1].x));
}
function behaviorBoardPath(points) {
  if(points.length<2)return '';
  let path=`M ${points[0].x} ${points[0].y}`;
  for(let index=1;index<points.length-1;index++){
    const before=points[index-1],at=points[index],after=points[index+1];
    const left=Math.hypot(at.x-before.x,at.y-before.y),right=Math.hypot(after.x-at.x,after.y-at.y),radius=Math.min(8,left/2,right/2);
    if(!left || !right)continue;
    const enter={x:at.x+(before.x-at.x)*radius/left,y:at.y+(before.y-at.y)*radius/left};
    const leave={x:at.x+(after.x-at.x)*radius/right,y:at.y+(after.y-at.y)*radius/right};
    path+=` L ${enter.x} ${enter.y} Q ${at.x} ${at.y} ${leave.x} ${leave.y}`;
  }
  const end=points[points.length-1];return path+` L ${end.x} ${end.y}`;
}
function behaviorBoardEventConnection(item,state,event) {
  if(!['input','output'].includes(event.role) || !['left','right'].includes(event.side))return null;
  const input=event.role==='input',opposite=event.side==='left'?'right':'left';
  return {...item,[input?'source':'target']:state.id,[input?'sourcePort':'targetPort']:state.side,
    inputSide:input?event.side:opposite,outputSide:input?opposite:event.side};
}
function behaviorBoardLayout(graph,sizes,cache,nodeWidth=110,nodeHeight=48) {
  cache.cards ||= new Map();cache.routes ||= new Map();
  const ids=new Set(graph.edges.map(item=>item.id));
  for(const id of cache.cards.keys())if(!ids.has(id))cache.cards.delete(id);
  const nodeBoxes=graph.nodes.map(node=>({id:node.id,x:node.x-nodeWidth/2-5,y:node.y-nodeHeight/2-5,width:nodeWidth+10,height:nodeHeight+10}));
  // The first real measurement may replace an estimate. Subsequent parameter
  // or selection changes resize only that card, retaining all saved positions.
  for(const item of graph.edges){const saved=cache.cards.get(item.id);if(saved && !saved.measured && sizes[item.id])cache.cards.delete(item.id);}
  const occupied=[...nodeBoxes],pairs=new Map();
  for(const item of graph.edges){const saved=cache.cards.get(item.id);if(saved)occupied.push({id:item.id,x:item.position?.x ?? saved.x,y:item.position?.y ?? saved.y,
    width:sizes[item.id]?.width || saved.width,height:sizes[item.id]?.height || saved.height});}
  const cards=graph.edges.map(item=>{
    const sourceNode=graph.nodes.find(node=>node.id===item.source),targetNode=graph.nodes.find(node=>node.id===item.target);
    const measured=sizes[item.id],saved=cache.cards.get(item.id);
    const width=measured?.width || (item.observation?150:Math.min(520,195+Math.max(0,(item.definition?.steps?.length || 1)-1)*95)),height=measured?.height || (item.observation?32:42);
    const pair=[item.source,item.target].sort().join(':'),index=pairs.get(pair)||0;pairs.set(pair,index+1);
    const loop=sourceNode && targetNode && item.source===item.target;
    const midX=sourceNode && targetNode ? (sourceNode.x+targetNode.x)/2 : sourceNode?.x || targetNode?.x || 230;
    const baseline=sourceNode && targetNode ? (sourceNode.y+targetNode.y)/2 : sourceNode?.y || targetNode?.y || 180;
    let x=item.position?.x ?? saved?.x ?? midX-width/2;
    let y=item.position?.y ?? saved?.y ?? (loop?baseline-120-height-index*65:baseline+(index%2===0?-75-height:80+Math.floor(index/2)*65));
    if(!item.position && !saved){
      const collides=box=>occupied.some(other=>box.x<other.x+other.width+20 && box.x+box.width+20>other.x && box.y<other.y+other.height+20 && box.y+box.height+20>other.y);
      const desired={x,y};let found=false;
      for(let ring=0;ring<40 && !found;ring++){
        for(const dy of ring?[ring*75,-ring*75]:[0]){
          for(const dx of [0,-100,100,-200,200]){
            const box={x:desired.x+dx,y:desired.y+dy,width,height};
            if(!collides(box)){x=box.x;y=box.y;found=true;break;}
          }if(found)break;
        }
      }
      occupied.push({id:item.id,x,y,width,height});
    }
    const facing=(node,point)=>Math.abs(point.x-node.x)/nodeWidth>Math.abs(point.y-node.y)/nodeHeight
      ? point.x<node.x?'left':'right' : point.y<node.y?'top':'bottom';
    const left={x,y:y+height/2},right={x:x+width,y:y+height/2};
    const outputNode=(item.via || []).map(id=>graph.nodes.find(node=>node.id===id)).find(Boolean) || targetNode;
    const distance=(node,point)=>node?Math.abs(node.x-point.x)+Math.abs(node.y-point.y):0;
    const forward=distance(sourceNode,left)+distance(outputNode,right),reverse=distance(sourceNode,right)+distance(outputNode,left);
    const preferred=reverse<forward || reverse===forward && sourceNode && outputNode && sourceNode.x>outputNode.x?'right':'left';
    const opposite=side=>side==='right'?'left':'right';
    const inputSide=item.inputSide || (item.outputSide?opposite(item.outputSide):saved?.inputSide) || preferred;
    const outputSide=item.outputSide || (item.inputSide?opposite(item.inputSide):saved?.outputSide) || opposite(inputSide);
    const input=inputSide==='right'?right:left,output=outputSide==='left'?left:right;
    const sourcePort=item.sourcePort || saved?.sourcePort || (sourceNode?facing(sourceNode,input):'bottom');
    const targetPort=item.targetPort || saved?.targetPort || (targetNode?facing(targetNode,output):'top');
    const geometry={id:item.id,x,y,width,height,sourceNode,targetNode,index,left,right,input,output,inputSide,outputSide,sourcePort,targetPort,measured:!!measured};
    if(item.sources && !item.editing)geometry.sourceBranches=item.sources.map(id=>graph.nodes.find(node=>node.id===id)).filter(Boolean)
      .map(node=>({id:item.id+':from:'+node.id,sourceNode:node,sourcePort:node.x>x?'left':'right'}));
    cache.cards.set(item.id,{x,y,width,height,sourcePort,targetPort,inputSide,outputSide,measured:!!measured});
    if(item.position && !saved)occupied.push(geometry);
    return geometry;
  });
  const links=(graph.links || []).flatMap(item=>{
    const sourceNode=graph.nodes.find(node=>node.id===item.source),targetNode=graph.nodes.find(node=>node.id===item.target);
    if(!sourceNode || !targetNode)return [];
    const facing=(from,to)=>Math.abs(to.x-from.x)/nodeWidth>Math.abs(to.y-from.y)/nodeHeight
      ? to.x<from.x?'left':'right' : to.y<from.y?'top':'bottom';
    return [{id:item.id,sourceNode,targetNode,isLink:true,title:item.observationTransition?.trigger_condition || item.label,
      x:sourceNode.x,y:sourceNode.y,width:0,height:0,
      sourcePort:cache.routes.get('slot:'+item.id+':source')?.side || facing(sourceNode,targetNode),
      targetPort:cache.routes.get('slot:'+item.id+':target')?.side || facing(targetNode,sourceNode)}];
  });
  const boxes=[...nodeBoxes,...cards],tasks=[],used=[],routeIds=new Set();
  const slotGroups=new Map();
  for(const geometry of [...cards,...cards.flatMap(item=>item.sourceBranches || []),...links]){
    for(const role of ['source','target']){
      if(role==='source' && geometry.sourceBranches)continue;
      const node=geometry[role+'Node'];if(!node)continue;
      const key=node.id+':'+geometry[role+'Port'];
      if(!slotGroups.has(key))slotGroups.set(key,[]);slotGroups.get(key).push({geometry,role});
    }
  }
  for(const slots of slotGroups.values())slots.forEach(({geometry,role},index)=>{
    const side=geometry[role+'Port'],limit=['top','bottom'].includes(side)?nodeWidth/2-13:nodeHeight/2-7;
    const saved=cache.routes.get('slot:'+geometry.id+':'+role),offset=saved?.side===side?saved.offset:(index-(slots.length-1)/2)*Math.min(16,limit*2/Math.max(1,slots.length-1));
    geometry[role+'Offset']=offset;cache.routes.set('slot:'+geometry.id+':'+role,{side,offset});routeIds.add('slot:'+geometry.id+':'+role);
  });
  const point=(node,side,offset=0)=>({x:node.x+(side==='left'?-nodeWidth/2:side==='right'?nodeWidth/2:offset),y:node.y+(side==='top'?-nodeHeight/2:side==='bottom'?nodeHeight/2:offset)});
  const stepOut=(p,side)=>({x:p.x+(side==='left'?-20:side==='right'?20:0),y:p.y+(side==='top'?-20:side==='bottom'?20:0)});
  const add=(geometry,from,fromSide,to,toSide,excluded)=>{
    const id=geometry.id+':'+geometry.segments.length,key=JSON.stringify([from,fromSide,to,toSide]);
    const obstacles=boxes.filter(box=>!excluded.includes(box.id));
    const previous=cache.routes.get(id);
    const valid=previous?.key===key && previous.points.length>1 && previous.points.slice(1).every((p,index)=>!behaviorBoardSegmentBlocked(previous.points[index],p,obstacles));
    const task={id,key,geometry,from,fromSide,to,toSide,obstacles,points:valid?previous.points:null};
    if(task.points)task.points.slice(1).forEach((p,index)=>used.push([task.points[index],p]));
    geometry.segments.push(task);tasks.push(task);routeIds.add(id);
  };
  for(const geometry of cards){
    geometry.segments=[];
    const item=graph.edges.find(row=>row.id===geometry.id),{sourceNode,targetNode,input,output}=geometry;
    if(geometry.sourceBranches)for(const branch of geometry.sourceBranches)
      add(geometry,point(branch.sourceNode,branch.sourcePort,branch.sourceOffset),branch.sourcePort,input,geometry.inputSide,[branch.sourceNode.id]);
    else if(sourceNode)add(geometry,point(sourceNode,geometry.sourcePort,geometry.sourceOffset),geometry.sourcePort,input,geometry.inputSide,[sourceNode.id]);
    const routeNodes=[...(item.via || []).map(id=>graph.nodes.find(node=>node.id===id)).filter(Boolean),...(targetNode?[targetNode]:[])];
    let previous=output,previousSide=geometry.outputSide,previousNode=null;
    routeNodes.forEach((node,index)=>{
      const side=index<routeNodes.length-1?'left':geometry.targetPort;
      add(geometry,previous,previousSide,point(node,side,index===routeNodes.length-1?geometry.targetOffset:0),side,[node.id,...(previousNode?[previousNode.id]:[])]);
      previous=point(node,'right');previousSide='right';previousNode=node;
    });
  }
  for(const geometry of links){
    geometry.segments=[];
    add(geometry,point(geometry.sourceNode,geometry.sourcePort,geometry.sourceOffset),geometry.sourcePort,
      point(geometry.targetNode,geometry.targetPort,geometry.targetOffset),geometry.targetPort,[geometry.sourceNode.id,geometry.targetNode.id]);
  }
  for(const task of tasks){
    if(!task.points){
      const middle=behaviorBoardRoute(stepOut(task.from,task.fromSide),stepOut(task.to,task.toSide),task.obstacles,used);
      const points=middle.length?[task.from,...middle,task.to].filter((p,index,all)=>!index || p.x!==all[index-1].x || p.y!==all[index-1].y):[];
      task.points=points.length && points.slice(1).every((p,index)=>!behaviorBoardSegmentBlocked(points[index],p,task.obstacles))?points:[];
      task.points.slice(1).forEach((p,index)=>used.push([task.points[index],p]));
      cache.routes.set(task.id,{key:task.key,points:task.points});
    }
  }
  for(const id of cache.routes.keys())if(!routeIds.has(id))cache.routes.delete(id);
  return [...cards,...links].map(({segments,...geometry})=>({...geometry,blocked:segments.some(task=>!task.points.length),
    paths:segments.map(task=>behaviorBoardPath(task.points)).filter(Boolean),routePoints:segments.flatMap(task=>task.points)}));
}

/* Editing a definition patches its own relationship. Its neighbours are the
 * current board context, never additional definitions to submit or execute. */
function behaviorBoardUpdateDefinition(graph,id,definition,{B,card,catalog,uid}) {
  const original=graph.edges.find(item=>item.id===id);if(!original || original.readOnly)return graph;
  const signature=value=>JSON.stringify((value?.steps || []).map(step=>[step.transition_ids,step.goal_state]));
  const structural=signature(original.definition)!==signature(definition);
  const nodes=[...graph.nodes],oldPath=[original.source,...(original.via || []),original.target]
    .map(nodeId=>nodes.find(node=>node.id===nodeId)).filter(Boolean);
  const firstSpec=B.stepEdges(definition.steps?.[0],catalog)[0];
  const source=original.sources?nodes.find(node=>node.field===firstSpec?.state_field && node.value===firstSpec?.src)
    :nodes.find(node=>node.id===original.source);
  const findState=(state,near)=>{
    if(!state)return null;
    let node=oldPath.find(row=>row.field===state.field && row.value===state.value)
      || nodes.find(row=>row.field===state.field && row.value===state.value);
    if(!node){node=B.nodeFor(card,catalog,state.field,state.value,uid('state'),(near?.x || 120)+280,near?.y || 230);
      node.editorOwner=id;nodes.push(node);}
    return node;
  };
  let target=original.target,via=original.via || [],completionTarget=original.completionTarget;
  if(structural && source){
    const path=[source];
    for(const step of definition.steps){const node=findState(B.stepEnd(step,catalog),path[path.length-1]);
      if(node && node.id!==path[path.length-1].id)path.push(node);}
    target=path[path.length-1].id;via=path.slice(1,-1).map(node=>node.id);completionTarget=target;
  }else if(graph.kind==='base' && definition.steps.length){
    // A finite movement edge displays its running state; the teaching still
    // completes only after the executor confirms its stable completion state.
    completionTarget=findState(B.stepEnd(definition.steps[definition.steps.length-1],catalog),source)?.id || target;
  }
  const edited={...original,source:source?.id || original.source,sources:undefined,definition:B.copy(definition),target,via,completionTarget,
    editing:true,dirty:true,base:false,
    ...(graph.kind==='base' && !original.editing?{controlOriginal:B.copy(original)}:{})};
  const edges=graph.edges.map(item=>item.id===id?edited:item);
  const used=new Set(edges.flatMap(item=>[item.source,item.target,item.completionTarget,...(item.via || [])]));
  return {...graph,nodes:nodes.filter(node=>node.editorOwner!==id || used.has(node.id)),edges,
    kind:graph.kind==='base'?'base':'draft',dirty:true};
}

/* One behavior editor shared by robot and lamp. Only a transition's triangle
 * calls onExecute; all other gestures edit a draft or the camera. */
function BehaviorWorkspace({card,catalog,record,proposal,liveState,runFacts = [],canEdit = false,busy = false,
  onPropose,onExecute,onSelection,onDraftChange,workspaceRequest,boardNavigation,onDirtyChange,onControl,velocityControl,controlContext={}}) {
  const {useState,useEffect,useMemo,useRef,useCallback} = React;
  const B = BehaviorDraft;
  const NODE_WIDTH=110,NODE_HEIGHT=48;
  const capabilities = useMemo(() => B.capabilities(card,catalog), [card,catalog]);
  const compactBase=next=>{
    if(next.kind!=='base')return next;
    const nodes=next.nodes.map(node=>({...node}));
    if(next.edges.some(item=>item.sources)) {
      nodes.forEach((node,index)=>{node.x=900;node.y=110+index*200;});
      return {...next,nodes,edges:next.edges.map(item=>item.sources && !item.editing ? {...item,
        position:item.position || {x:160,y:(nodes.find(node=>node.id===item.target)?.y || 110)-22},
        inputSide:item.inputSide || 'left',outputSide:item.outputSide || 'right',targetPort:item.targetPort || 'left'}:item)};
    }
    const degree=node=>next.edges.filter(item=>item.source!==item.target && (item.source===node.id || item.target===node.id)).length;
    const hub=[...nodes].sort((a,b)=>degree(b)-degree(a))[0];
    if(hub){
      hub.x=330;hub.y=nodes.length===3?100:180;
      nodes.filter(node=>node!==hub).forEach((node,index)=>{
        node.x=index===0?100:index===1?560:330+(index-2)*230;
        node.y=nodes.length===3?280:index<2?180:370;
      });
    }
    return {...next,nodes};
  };
  const [graph,setGraph] = useState(() => compactBase(B.baseGraph(card,catalog)));
  const graphRef = useRef(graph);graphRef.current=graph;
  const [selected,setSelected] = useState(null);
  const [tab,setTab] = useState('actions');
  const [collapsed,setCollapsed] = useState(false);
  const [shelfValues,setShelfValues] = useState({});
  const [armed,setArmed] = useState(null);
  const [connection,setConnection] = useState(null);
  const [menu,setMenu] = useState(null);
  const [notice,setNotice] = useState('');
  const [error,setError] = useState('');
  useEffect(()=>{
    if(!notice || connection || armed)return;
    const timer=setTimeout(()=>setNotice(''),1000);
    return ()=>clearTimeout(timer);
  },[notice,connection,armed]);
  const [submitting,setSubmitting] = useState(false);
  const [incoming,setIncoming] = useState(null);
  const [view,setView] = useState({x:0,y:0,scale:1});
  const [viewport,setViewport] = useState({width:900,height:360});
  const [sizes,setSizes] = useState({});
  const [dragPreview,setDragPreview] = useState(null);
  const undo = useRef([]), nodeDrag = useRef(null), eventDrag = useRef(null), pan = useRef(null), portDrag = useRef(null);
  const manualView = useRef(false), canvasRef = useRef(null), cardRefs = useRef(new Map());
  const lastExternal = useRef(''), catalogKey = useRef(''), idCounter = useRef(0), baseCache = useRef(null),ignorePortClick=useRef(false);
  const handledRequest=useRef(null);
  const pendingSaveEdge=useRef(null);
  const layoutCache=useRef({cards:new Map(),routes:new Map()});
  const stepMemory=useRef({steps:[],tokens:[],variants:new Map(),counter:0});
  const callbacks=useRef({onPropose,onExecute,onSelection,onDraftChange});
  callbacks.current={onPropose,onExecute,onSelection,onDraftChange};
  const edge = graph.edges.find(item=>item.id===selected) || null;
  const editingEdge=edge && (graph.kind!=='base' || edge.editing)?edge:null;
  const tabs = [{id:'states',label:'状态'},{id:'events',label:'事件'},{id:'actions',label:'动作'},{id:'skills',label:'技能'}];
  const uid = prefix => `${prefix}_${++idCounter.current}`;
  const endpointIssues=(item,nodes=graph.nodes)=>{
    if(!item?.source || !item?.target)return ['请连接事件的输入与输出。'];
    const source=B.admissionState(nodes.find(node=>node.id===item.source)),target=B.admissionState(nodes.find(node=>node.id===(item.completionTarget || item.target)));
    if(!source || !target)return ['事件连接的状态已删除。'];
    if(!item.definition?.steps?.length)return [];
    const first=B.stepEdges(item.definition.steps[0],catalog),end=B.stepEnd(item.definition.steps[item.definition.steps.length-1],catalog);
    const issues=[];
    if(!first.some(row=>row.state_field===source.field && row.src===source.value))issues.push('动作不能从事件的输入状态执行。');
    if(end && (end.field!==target.field || end.value!==target.value))issues.push('动作完成状态与事件的输出状态不一致。');
    return issues;
  };
  const graphIssues = item => {
    if(graph.kind==='base'){
      const connected=new Set([item?.source,item?.target,item?.completionTarget,...(item?.via || [])]);
      return graph.nodes.some(node=>node.loose && !connected.has(node.id))?['还有未连接的状态，请连接到这份教导或删除。']:[];
    }
    const issues=[];
    if(graph.edges.filter(row=>row.definition).length>1)issues.push('每份教导只能包含一条完整动作链，请在现有转换中接续动作。');
    const connected=new Set([item?.source,item?.target,...(item?.via || [])]);
    if(graph.nodes.some(node=>!connected.has(node.id)))issues.push('还有未连接的状态，请连接到这份教导或删除。');
    return issues;
  };
  const issuesFor = item => item?.readOnly ? ['这是设备反馈，不能作为动作执行。'] : [...B.definitionIssues(item?.definition,catalog),...endpointIssues(item),...graphIssues(item)];
  const layoutFor = (item=graphRef.current.edges.find(row=>row.definition)) => {
    if(!item?.definition?.steps?.length)return {nodes:[],edges:[]};
    const current=graphRef.current;
    const projection=B.graphFromRecord(card,catalog,{definition:item.definition,name:item.name,
      display_source:current.nodes.find(node=>node.id===item.source)});
    const oldPath=[item.source,...(item.via || []),item.target].map(id=>current.nodes.find(node=>node.id===id)).filter(Boolean),used=new Set();
    const nodes=projection.nodes.map(node=>{
      const previous=current.nodes.find(row=>row.id===node.id && row.field===node.field && row.value===node.value)
        || oldPath.find(row=>!used.has(row.id) && row.field===node.field && row.value===node.value);
      if(previous)used.add(previous.id);
      return {id:node.id,field:node.field,value:node.value,x:previous?.x ?? node.x,y:previous?.y ?? node.y};
    });
    const placement=layoutCache.current.cards.get(item.id);
    const sourcePort=item.sourcePort || placement?.sourcePort,targetPort=item.targetPort || placement?.targetPort;
    const inputSide=item.inputSide || placement?.inputSide,outputSide=item.outputSide || placement?.outputSide;
    const position=item.position || (placement?{x:placement.x,y:placement.y}:null);
    return {nodes,edges:[{id:'behavior_main',...(sourcePort?{sourcePort}:{}),
      ...(targetPort?{targetPort}:{}),...(inputSide?{inputSide}:{}),...(outputSide?{outputSide}:{}),
      ...(position?{position:B.copy(position)}:{})}]};
  };
  const payloadFor = item => ({...B.edgePayload(item,catalog),dirty:!!(graphRef.current.kind==='base'?item?.dirty:graphRef.current.dirty || item?.dirty),
    layout:layoutFor(item),complete:!issuesFor(item).length,issues:issuesFor(item)});
  const selectedPayload = editingEdge ? payloadFor(editingEdge) : null;
  const source = proposal || record;
  const externalIdentity = source ? `${source.proposal_id || source.teaching_id || source.after?.teaching_id}:${source.revision || source.after?.revision || ''}:${source.confirmed}:${source.cancelled}:${source.superseded}:${source.expired}:${JSON.stringify(source.definition || source.after?.definition)}` : '';

  const resetStepMemory=()=>{
    stepMemory.current={steps:[],tokens:[],variants:new Map(),counter:stepMemory.current.counter};
  };
  const memoryForDefinition=definition=>{
    const signatures=(definition?.steps || []).map(step=>JSON.stringify(step));
    const memory=stepMemory.current;
    if(JSON.stringify(memory.steps)!==JSON.stringify(signatures)){
      resetStepMemory();
      const fresh=stepMemory.current;
      fresh.steps=signatures;fresh.tokens=signatures.map(()=>++fresh.counter);
    }
    return stepMemory.current;
  };
  const reconcileStepMemory=(before,after,{stepMap,preserveStep}={})=>{
    const memory=memoryForDefinition(before),next=after.steps.map(step=>JSON.stringify(step)),tokens=next.map(()=>null),used=new Set();
    const assign=(index,oldIndex)=>{
      if(oldIndex<0 || oldIndex>=memory.tokens.length || used.has(oldIndex))return;
      tokens[index]=memory.tokens[oldIndex];used.add(oldIndex);
    };
    if(stepMap)stepMap.forEach((oldIndex,index)=>assign(index,oldIndex));
    else {
      if(Number.isInteger(preserveStep))assign(preserveStep,preserveStep);
      next.forEach((signature,index)=>{if(tokens[index]===null && memory.steps[index]===signature)assign(index,index);});
      next.forEach((signature,index)=>{if(tokens[index]===null){const oldIndex=memory.steps.findIndex((old,oldIndex)=>!used.has(oldIndex) && old===signature);if(oldIndex>=0)assign(index,oldIndex);}});
      after.steps.forEach((step,index)=>{
        if(tokens[index]!==null || used.has(index))return;
        const old=before?.steps?.[index];
        if(old && JSON.stringify(old.transition_ids)===JSON.stringify(step.transition_ids) && old.goal_state===step.goal_state)assign(index,index);
      });
    }
    tokens.forEach((token,index)=>{if(token===null)tokens[index]=++memory.counter;});
    const live=new Set(tokens);
    memory.variants=new Map([...memory.variants].filter(([token])=>live.has(token)));
    memory.steps=next;memory.tokens=tokens;
  };
  const snapshotGraph = () => {
    const snapshot=B.copy(graphRef.current);
    snapshot.edges.forEach(item=>{const placement=layoutCache.current.cards.get(item.id);if(!placement)return;
      item.position ||= {x:placement.x,y:placement.y};
      item.sourcePort ||= placement.sourcePort;item.targetPort ||= placement.targetPort;
      item.inputSide ||= placement.inputSide;item.outputSide ||= placement.outputSide;
    });
    return snapshot;
  };
  const remember = () => {undo.current=[...undo.current.slice(-39),snapshotGraph()];};
  const changeGraph = updater => {
    if (!canEdit) return;
    remember();
    setGraph(previous => {
      const next=typeof updater==='function' ? updater(B.copy(previous)) : updater;
      return {...next,dirty:true,kind:previous.kind==='base'?'base':'draft'};
    });
    setError('');setNotice('');
  };
  const loadSource = useCallback((next,{discard=false}={}) => {
    if(discard)baseCache.current=null;
    else if(graphRef.current.dirty)baseCache.current=snapshotGraph();
    resetStepMemory();layoutCache.current={cards:new Map(),routes:new Map()};pendingSaveEdge.current=null;
    const loaded=compactBase(B.graphFromRecord(card,catalog,next));
    const main=next ? loaded.edges.find(item=>item.definition):null;
    setGraph(loaded);setSelected(main?.id || null);
    const first=main?.definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(first?{id:first,transition_id:first,teaching_id:main.teaching_id,proposal_id:main.proposal_id}:null);
    setIncoming(null);setError(loaded.error || '');setNotice('');setArmed(null);setConnection(null);setMenu(null);
    undo.current=[];manualView.current=false;setSizes({});
  },[card,catalog]);
  useEffect(() => {
    const key=`${card?.unit_id || ''}:${catalog?.hash || ''}`;
    const initial=catalogKey.current!==key;
    if (initial) {
      const changingDevice=catalogKey.current.split(':')[0] !== (card?.unit_id || '');
      catalogKey.current=key;
      if (changingDevice) {baseCache.current=null;setShelfValues({});lastExternal.current='';}
      if (changingDevice || !graphRef.current.dirty) loadSource(source);
      else setNotice('设备能力已更新，草案已保留，请检查后再确认。');
    }
    if (lastExternal.current===externalIdentity) return;
    lastExternal.current=externalIdentity;
    if(!initial && source){
      const identity=B.recordIdentity(source),definition=source.definition || source.after?.definition;
      const current=graphRef.current;
      const matching=current.edges.find(item=>item.editing && (
        identity.teaching_id && item.teaching_id===identity.teaching_id
        || identity.proposal_id && item.proposal_id===identity.proposal_id
        || item.id===pendingSaveEdge.current?.id && (pendingSaveEdge.current.proposal_id===identity.proposal_id
          || JSON.stringify(item.definition)===JSON.stringify(definition))));
      if(matching && definition){
        const next=behaviorBoardUpdateDefinition(current,matching.id,definition,{B,card,catalog,uid});
        next.edges=next.edges.map(item=>item.id===matching.id?{...item,...identity,definition:B.copy(definition),
          name:source.name || source.after?.name || item.name,dirty:false}:item);
        next.dirty=next.edges.some(item=>item.editing && item.dirty);
        setGraph(next);setIncoming(null);pendingSaveEdge.current=null;return;
      }
    }
    if (!initial && graphRef.current.dirty && source) setIncoming(source);
    else if (!initial) loadSource(source);
  },[card?.unit_id,catalog?.hash,externalIdentity,loadSource]);

  useEffect(() => {
    const payload=editingEdge ? {...payloadFor(editingEdge),
      complete:!issuesFor(editingEdge).length && !graph.materials.length,
      issues:[...issuesFor(editingEdge),...(graph.materials.length ? ['还有未连接的组件，请先连接或删除。'] : [])]}
      : graph.materials.length ? {definition:null,name:'新的教导',dirty:true,complete:false,issues:['请选择一条转换，连接事件与动作。']} : null;
    callbacks.current.onDraftChange?.(payload);
  },[graph,selected,catalog,sizes]);
  useEffect(()=>{onDirtyChange?.(!!graph.dirty);},[graph.dirty,onDirtyChange]);
  useEffect(() => {
    const canvas=canvasRef.current;if (!canvas || typeof ResizeObserver==='undefined') return;
    const observer=new ResizeObserver(entries=>{
      const {width,height}=entries[0].contentRect;
      setViewport({width:Math.max(width,1),height:Math.max(height,1)});
    });observer.observe(canvas);return()=>observer.disconnect();
  },[]);
  useEffect(() => {
    if (typeof ResizeObserver==='undefined') return;
    const observer=new ResizeObserver(entries=>setSizes(previous=>{
      let next=previous;
      for(const entry of entries) {
        const id=entry.target.dataset.behaviorEdge;
        const width=entry.target.offsetWidth,height=entry.target.offsetHeight;
        if(!id || previous[id]?.width===width && previous[id]?.height===height)continue;
        next={...next,[id]:{width,height}};
      }
      return next;
    }));cardRefs.current.forEach(element=>observer.observe(element));return()=>observer.disconnect();
  },[graph.edges,graph.nodes.length]);

  const statePortPoint=(node,side)=>({x:node.x+(side==='left'?-NODE_WIDTH/2:side==='right'?NODE_WIDTH/2:0),y:node.y+(side==='top'?-NODE_HEIGHT/2:side==='bottom'?NODE_HEIGHT/2:0)});
  const geometries=useMemo(()=>behaviorBoardLayout(graph,sizes,layoutCache.current,NODE_WIDTH,NODE_HEIGHT),
    [graph.nodes,graph.edges,graph.links,sizes]);
  const bounds=useMemo(()=>{
    const boxes=[...graph.nodes.map(node=>({x:node.x-NODE_WIDTH/2-8,y:node.y-NODE_HEIGHT/2-8,width:NODE_WIDTH+16,height:NODE_HEIGHT+16})),...geometries,
      ...geometries.flatMap(item=>item.routePoints.map(point=>({x:point.x,y:point.y,width:0,height:0}))),
      ...graph.materials.map(material=>({x:material.x,y:material.y,width:300,height:65}))];
    if(!boxes.length)return{x:0,y:0,width:800,height:300};
    const left=Math.min(...boxes.map(box=>box.x))-18,top=Math.min(...boxes.map(box=>box.y))-18;
    return{x:left,y:top,width:Math.max(...boxes.map(box=>box.x+box.width))-left+18,
      height:Math.max(...boxes.map(box=>box.y+box.height))-top+18};
  },[graph.nodes,graph.materials,geometries]);
  const fit=useCallback(()=>{
    const scale=Math.min(1,viewport.width/bounds.width,viewport.height/bounds.height);
    setView({scale:Math.max(.04,scale),x:(viewport.width-bounds.width*scale)/2-bounds.x*scale,
      y:(viewport.height-bounds.height*scale)/2-bounds.y*scale});
  },[bounds,viewport]);
  useEffect(()=>{if(!manualView.current)fit();},[fit]);
  const organize=()=>{
    remember();layoutCache.current={cards:new Map(),routes:new Map()};
    setGraph(previous=>{
      const next=compactBase({...previous,edges:previous.edges.map(item=>{
        const updated={...item,dirty:item.editing?true:item.dirty};delete updated.position;delete updated.sourcePort;delete updated.targetPort;
        delete updated.inputSide;delete updated.outputSide;return updated;
      })});
      if(next.kind!=='base')next.nodes=next.nodes.map((node,index)=>({...node,x:120+index*280,y:230}));
      return {...next,dirty:next.kind==='base'?previous.dirty || next.edges.some(item=>item.editing):true,kind:next.kind==='base'?'base':'draft'};
    });
    manualView.current=false;setNotice('白板已整理，行为动作没有执行。');
  };
  const zoom = factor => {
    manualView.current=true;setView(previous=>{
      const scale=Math.max(.04,Math.min(2.5,previous.scale*factor)),ratio=scale/previous.scale;
      return {scale,x:viewport.width/2-(viewport.width/2-previous.x)*ratio,y:viewport.height/2-(viewport.height/2-previous.y)*ratio};
    });
  };
  const worldPoint=(clientX,clientY)=>{
    const rect=canvasRef.current.getBoundingClientRect();
    return {x:(clientX-rect.left-view.x)/view.scale,y:(clientY-rect.top-view.y)/view.scale};
  };
  const selectEdge = item => {
    // Selection changes only selection, never the camera or inline block size.
    manualView.current=true;
    setSelected(item.id);setMenu(null);
    const definition=item.sources?B.baseControlChoice(item,liveState)?.definition:item.definition;
    const first=definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.({id:first,transition_id:first,teaching_id:item.teaching_id,proposal_id:item.proposal_id});
  };
  const updateEdge=(id,update)=>changeGraph(previous=>{
    const item=previous.edges.find(row=>row.id===id);if(!item)return previous;
    Object.assign(item,typeof update==='function' ? update(item) : update,{dirty:true,editing:true,base:false});return previous;
  });
  const updateDefinition=(id,definition,memoryUpdate)=>{
    const current=graphRef.current,original=current.edges.find(row=>row.id===id);if(!original || original.readOnly)return;
    remember();
    reconcileStepMemory(original.definition,definition,memoryUpdate);
    const next=behaviorBoardUpdateDefinition(current,id,definition,{B,card,catalog,uid});
    setGraph(next);setSelected(id);setError('');setNotice('');manualView.current=true;
    const first=definition.steps?.[0]?.transition_ids?.[0];callbacks.current.onSelection?.(first?{id:first,transition_id:first,
      teaching_id:original.teaching_id,proposal_id:original.proposal_id}:null);
  };
  const endNodeFor=(draft,field,value,near)=>{
    const existing=draft.nodes.find(node=>node.field===field && node.value===value);
    if(existing)return existing;
    const node=B.nodeFor(card,catalog,field,value,uid('state'),near.x+310,near.y);draft.nodes.push(node);return node;
  };
  const addActionToState=(material,node)=>{
    const current=graphRef.current;
    const existing=current.kind!=='base' ? current.edges.find(item=>item.definition)
      : current.edges.find(item=>item.id===selected && item.editing);
    if(existing){updateDefinition(existing.id,B.appendStep(existing.definition,material,material.params,catalog));return;}
    const step=B.compatibleStep(material,B.admissionState(node),material.params);
    if(!step)throw new Error('这个状态不能执行所选动作，请选择兼容的状态。');
    const related=current.kind==='base' && current.edges.find(item=>(item.sources || [item.source]).includes(node.id) && !item.editing
      && item.alternatives?.some(choice=>step.transition_ids.includes(choice.controlSpec?.id)));
    if(related){updateDefinition(related.id,B.definitionFor([step]));return;}
    remember();
    const id=uid('edge'),initial={...current,edges:[...current.edges,{id,source:node.id,target:node.id,via:[],
      definition:B.definitionFor([]),name:material.label,editing:true,base:false,dirty:true}]};
    setGraph(behaviorBoardUpdateDefinition(initial,id,B.definitionFor([step]),{B,card,catalog,uid}));
    setSelected(id);setError('');manualView.current=true;
  };
  const applyMaterial=(material,target,point)=>{
    if(!canEdit)return;
    try {
      if(material.manualOnly) {
        const current=graphRef.current;
        if(current.kind!=='base')throw new Error('这项能力仅用于基础状态机的手动控制。');
        const item=current.edges.find(row=>!row.editing && (!target?.edge || row.id===target.edge)
          && (!target?.node || row.source===target.node)
          && row.alternatives?.some(choice=>material.transitions.some(spec=>spec.id===choice.id)));
        const choice=item?.alternatives.find(choice=>material.transitions.some(spec=>spec.id===choice.id));
        if(!choice)throw new Error('请选择这项控制对应的状态或转换。');
        patchBaseControl(item,choice,{...choice.controlParams,...B.copy(material.params || {})});
        setArmed(null);setConnection(null);setNotice('');return;
      }
      if(material.kind==='state') {
        changeGraph(previous=>{previous.nodes.push({...B.copy(material),id:uid('state'),x:point.x,y:point.y,loose:true});return previous;});
      } else if(target?.edge) {
        let current=graphRef.current.edges.find(row=>row.id===target.edge);
        if(!current)return;
        if(current.sources) {
          const choice=B.baseControlChoice(current,liveState);
          if(!choice)throw new Error('等待设备同步当前状态。');
          current={...current,...choice,id:current.id};
        }
        if(current.readOnly)throw new Error('这是设备反馈，请选择可编排的动作转换。');
        if(current.controlTransition && !current.definition && material.kind==='event')throw new Error('这项控制不能添加触发事件，请先选择可编排动作。');
        let definition;
        if(material.kind==='event')definition=B.setTrigger(current.definition,material,material.params,catalog);
        else if(!current.definition?.steps?.length){
          const sourceNode=graphRef.current.nodes.find(node=>node.id===current.source);
          const step=B.compatibleStep(material,B.admissionState(sourceNode),material.params);
          if(!step)throw new Error('这个动作不能从事件的输入状态执行。');
          definition=current.definition?{...B.copy(current.definition),steps:[step]}:B.definitionFor([step]);
          if(definition.trigger)definition=B.setTrigger(definition,capabilities.events.find(event=>event.id===definition.trigger.event_id),definition.trigger.where,catalog);
        }else definition=B.appendStep(current.definition,material,material.params,catalog);
        updateDefinition(current.id,definition);
        if(material.material_id)setGraph(previous=>({...previous,materials:previous.materials.filter(row=>row.id!==material.material_id)}));
      } else if(target?.node && material.kind!=='event') {
        addActionToState(material,graphRef.current.nodes.find(row=>row.id===target.node));
      } else if(target?.material) {
        if(graphRef.current.edges.some(row=>row.definition && (graphRef.current.kind!=='base' || row.editing))){throw new Error('请把组件接入现有动作链，或删除未连接组件。');}
        const loose=graphRef.current.materials.find(row=>row.id===target.material);
        if(!loose || (loose.kind==='event')===(material.kind==='event'))throw new Error('请把事件与动作组合，或放到兼容的状态、转换上。');
        const event=loose.kind==='event' ? loose : material,action=loose.kind==='event' ? material : loose;
        const first=action.transitions?.find(row=>row.events?.includes(event.id));
        if(!first)throw new Error('这个动作不支持所选事件。');
        changeGraph(previous=>{
          const source=endNodeFor(previous,first.state_field,first.src,{x:point.x-310,y:point.y+100});
          const id=uid('edge');
          const destination=endNodeFor(previous,first.state_field,B.endState(first),source),via=[];
          previous.edges.push({id,source:source.id,target:destination.id,via,name:action.label,base:false,dirty:true,
            definition:B.definitionFor([B.compatibleStep(action,{field:first.state_field,value:first.src},action.params)],{event_id:event.id,where:B.copy(event.params || B.eventDefaults(event))})});
          previous.materials=previous.materials.filter(row=>row.id!==loose.id && row.id!==material.material_id);
          setSelected(id);return previous;
        });
      } else if(material.kind==='event') {
        const existing=graphRef.current.kind!=='base' ? graphRef.current.edges.find(item=>item.definition)
          : graphRef.current.edges.find(item=>item.id===selected && item.editing);
        if(existing){updateDefinition(existing.id,B.setTrigger(existing.definition,material,material.params,catalog));setArmed(null);return;}
        changeGraph(previous=>{
          const id=uid('edge');previous.edges.push({id,source:null,target:null,via:[],position:{x:point.x,y:point.y},
            name:material.label,base:false,editing:true,dirty:true,definition:B.definitionFor([],material.manual?null:{event_id:material.id,where:B.copy(material.params || B.eventDefaults(material))})});
          if(material.material_id)previous.materials=previous.materials.filter(row=>row.id!==material.material_id);
          setSelected(id);return previous;
        });setNotice('事件已加入草案，请连接左右端口并嵌入动作。');
      } else {
        changeGraph(previous=>{
          if(material.material_id){const loose=previous.materials.find(row=>row.id===material.material_id);if(loose){loose.x=point.x;loose.y=point.y;}}
          else previous.materials.push({...B.copy(material),id:uid('material'),x:point.x,y:point.y});
          return previous;
        });
        setNotice('组件已放入草案，可拖到兼容的转换或状态上继续连接。');
      }
      setArmed(null);
    }catch(e){setError(e.message);}
  };
  const chooseMaterial=material=>{
    if(!canEdit)return;
    if(material.manualOnly){applyMaterial(material);return;}
    setArmed(material);setConnection(null);setError('');
    setNotice(material.kind==='state' ? '点击白板放置状态。' : '点击兼容的转换、状态或白板空白处放置组件。');
  };
  const startMaterialDrag=(event,material)=>{
    if(!canEdit){event.preventDefault();return;}
    event.dataTransfer.setData('application/ssm-behavior',JSON.stringify(material));
    event.dataTransfer.effectAllowed='copyMove';setArmed(material);
  };
  const dropMaterial=event=>{
    event.preventDefault();event.stopPropagation();
    let material=armed;try{const data=event.dataTransfer.getData('application/ssm-behavior');if(data)material=JSON.parse(data);}catch{}
    if(!material)return;
    const edgeTarget=event.target.closest('[data-behavior-edge]'),nodeTarget=event.target.closest('[data-behavior-node]'),looseTarget=event.target.closest('[data-behavior-material]');
    applyMaterial(material,{edge:edgeTarget?.dataset.behaviorEdge,node:nodeTarget?.dataset.behaviorNode,material:looseTarget?.dataset.behaviorMaterial},worldPoint(event.clientX,event.clientY));
  };
  const connectPorts=(from,to)=>{
    if(!from || !to || from.id===to.id && from.kind===to.kind && from.side===to.side)return;
    const current=graphRef.current;
    const node=id=>current.nodes.find(item=>item.id===id);
    if(from.kind==='state' && to.kind==='state') {
      const existing=current.kind!=='base' && current.edges.find(item=>item.definition);
      if(existing){setError('这份教导已有动作链，请在现有转换中接续动作。');return;}
      const source=node(from.id),target=node(to.id),structural=null;
      const options=B.optionsBetween(catalog,source,target,{base:current.kind==='base',states:current.nodes});
      if(!structural && !options.length){setError('这两个状态之间没有可编排的合法转换。');return;}
      if(current.kind==='base'){
        const spec=options[0];if(spec){
          const existing=current.edges.find(item=>(item.sources || [item.source]).includes(from.id) && item.target===to.id && !item.editing
            && item.alternatives?.some(choice=>choice.controlSpec?.id===spec.id));
          if(existing)updateDefinition(existing.id,B.definitionFor([B.stepFor(spec)]));
          else{remember();const id=uid('edge');setGraph({...current,dirty:true,edges:[...current.edges,{id,
            source:from.id,target:to.id,sourcePort:from.side,targetPort:to.side,via:[],editing:true,base:false,dirty:true,
            definition:B.definitionFor([B.stepFor(spec)]),name:B.capabilityLabel(card,catalog,spec)}]});setSelected(id);manualView.current=true;}
        }setConnection(null);return;
      }
      changeGraph(previous=>{
        const spec=options[0],id=uid('edge');
        previous.edges.push({id,source:from.id,target:to.id,sourcePort:from.side,targetPort:to.side,via:[],
          ...(structural || {definition:B.definitionFor([B.stepFor(spec)]),name:B.capabilityLabel(card,catalog,spec)}),dirty:true,base:false});
        setSelected(id);return previous;
      });
    } else {
      const state=from.kind==='state'?from:to.kind==='state'?to:null;
      const event=from.kind==='event'?from:to.kind==='event'?to:null;
      if(!state || !event){setError('事件需要通过输入或输出端口连接状态，动作与技能请嵌入事件。');return;}
      const item=current.edges.find(row=>row.id===event.id);if(!item || !node(state.id))return;
      const next=behaviorBoardEventConnection(item,state,event);if(!next)return;
      if(item.structural){
        if(next.source && next.target){setError('阶段入口或出口需要连接对应的准备状态。');return;}
      } else if(next.source && next.target && next.definition?.steps?.length) {
        const invalid=endpointIssues(next,current.nodes);if(invalid.length){setError(invalid.join('；'));return;}
      }else if(next.source && next.definition?.steps?.length){
        const source=B.admissionState(node(next.source));
        if(!B.stepEdges(next.definition.steps[0],catalog).some(row=>row.state_field===source?.field && row.src===source.value)){
          setError('这个动作不能从所选输入状态执行。');return;
        }
      }
      updateEdge(item.id,{source:next.source,target:next.target,sourcePort:next.sourcePort,targetPort:next.targetPort,
        inputSide:next.inputSide,outputSide:next.outputSide,manualEndpoints:true});
      setSelected(item.id);
    }
    setConnection(null);setDragPreview(null);setNotice('端口已连接，编排内容没有执行。');
  };
  const startNodeDrag=(event,node)=>{
    if(!canEdit || event.button!==0 || event.target.closest('button,input,select'))return;
    if(armed){applyMaterial(armed,{node:node.id},{x:node.x,y:node.y});return;}
    remember();manualView.current=true;
    nodeDrag.current={id:node.id,start:worldPoint(event.clientX,event.clientY),x:node.x,y:node.y};
    event.currentTarget.setPointerCapture(event.pointerId);event.preventDefault();
  };
  const startEventDrag=(event,item)=>{
    if(!canEdit || event.button!==0 || armed || event.target.closest('button,input,select,summary,details,[data-behavior-step]'))return;
    const geometry=geometries.find(row=>row.id===item.id);if(!geometry)return;
    remember();manualView.current=true;
    eventDrag.current={id:item.id,start:worldPoint(event.clientX,event.clientY),x:geometry.x,y:geometry.y};
    event.currentTarget.setPointerCapture(event.pointerId);event.preventDefault();event.stopPropagation();
  };
  const portFromElement=element=>element?{kind:element.dataset.portKind || 'state',id:element.dataset.behaviorPort,
    side:element.dataset.portSide,role:element.dataset.portRole}:null;
  const pointAtPort=endpoint=>{
    if(endpoint.kind==='event'){
      const item=geometries.find(row=>row.id===endpoint.id);return item?.[endpoint.role] || {x:0,y:0};
    }
    const node=graphRef.current.nodes.find(row=>row.id===endpoint.id);return node?statePortPoint(node,endpoint.side):{x:0,y:0};
  };
  const startPort=(event,endpoint)=>{
    if(!canEdit)return;event.stopPropagation();event.preventDefault();
    const point=worldPoint(event.clientX,event.clientY);
    portDrag.current={...endpoint,start:point,moved:false};
    setDragPreview({...point,from:pointAtPort(endpoint)});event.currentTarget.setPointerCapture?.(event.pointerId);
  };
  const pointerMove=event=>{
    if(nodeDrag.current){
      const point=worldPoint(event.clientX,event.clientY),drag=nodeDrag.current;
      setGraph(previous=>{
        const edges=previous.edges.map(item=>item.editing && [item.source,item.target,item.completionTarget,...(item.via || [])].includes(drag.id)?{...item,dirty:true}:item);
        return {...previous,dirty:previous.kind==='base'?previous.dirty || edges.some(item=>item.editing && item.dirty):true,
          kind:previous.kind==='base'?'base':'draft',edges,nodes:previous.nodes.map(node=>node.id===drag.id
            ? {...node,x:drag.x+point.x-drag.start.x,y:drag.y+point.y-drag.start.y}:node)};
      });
    }else if(eventDrag.current){
      const point=worldPoint(event.clientX,event.clientY),drag=eventDrag.current;
      setGraph(previous=>({...previous,dirty:previous.kind==='base'?previous.dirty || !!previous.edges.find(item=>item.id===drag.id)?.editing:true,
        kind:previous.kind==='base'?'base':'draft',edges:previous.edges.map(item=>item.id===drag.id?{...item,
          dirty:previous.kind!=='base' || item.editing || item.dirty,position:{x:drag.x+point.x-drag.start.x,y:drag.y+point.y-drag.start.y}}:item)}));
    }else if(portDrag.current){
      const point=worldPoint(event.clientX,event.clientY),drag=portDrag.current;
      if(Math.hypot(point.x-drag.start.x,point.y-drag.start.y)>8){drag.moved=true;setConnection(drag);}
      setDragPreview({...point,from:pointAtPort(drag)});
    }else if(pan.current){
      manualView.current=true;const drag=pan.current;
      setView(previous=>({...previous,x:drag.x+event.clientX-drag.clientX,y:drag.y+event.clientY-drag.clientY}));
    }
  };
  const pointerEnd=event=>{
    if(portDrag.current){
      const drag=portDrag.current;portDrag.current=null;setDragPreview(null);
      if(drag.moved){
        ignorePortClick.current=true;setTimeout(()=>{ignorePortClick.current=false;},0);
        const endpoint=portFromElement(document.elementFromPoint(event.clientX,event.clientY)?.closest('[data-behavior-port]'));
        if(endpoint)connectPorts(drag,endpoint);else {setError('请连接到状态或事件的连接点。');setConnection(null);}
      }
    }
    if(nodeDrag.current){nodeDrag.current=null;setNotice('布局已修改，行为动作没有执行。');}
    if(eventDrag.current){eventDrag.current=null;setNotice('事件位置已调整，行为动作没有执行。');}
    if(pan.current){
      const moved=Math.hypot(event.clientX-pan.current.clientX,event.clientY-pan.current.clientY)>6;
      pan.current=null;if(!moved && armed)applyMaterial(armed,null,worldPoint(event.clientX,event.clientY));
    }
  };
  const selectPort=(event,endpoint)=>{
    event.stopPropagation();if(!canEdit)return;
    if(ignorePortClick.current){ignorePortClick.current=false;return;}
    if(connection)connectPorts(connection,endpoint);
    else {setConnection(endpoint);setNotice(endpoint.kind==='event'?'选择状态的连接点。':'选择事件的输入或输出端口，或另一个状态的连接点。');}
  };
  const removeNode=node=>{
    changeGraph(previous=>({...previous,nodes:previous.nodes.filter(row=>row.id!==node.id),
      edges:previous.edges.filter(row=>row.source!==node.id && row.target!==node.id && !row.via?.includes(node.id))}));
    setMenu(null);setSelected(null);
  };
  const removeEvent=item=>{
    remember();
    setGraph(previous=>{
      const edges=item.controlOriginal?previous.edges.map(row=>row.id===item.id?B.copy(item.controlOriginal):row)
        :previous.edges.filter(row=>row.id!==item.id);
      const connected=new Set(edges.flatMap(row=>[row.source,row.target,row.completionTarget,...(row.via || [])]));
      return {...previous,edges,nodes:previous.nodes.filter(node=>node.editorOwner!==item.id || connected.has(node.id)),
        dirty:previous.kind!=='base' || edges.some(row=>row.editing && row.dirty)};
    });
    setSelected(null);setError('');
  };
  const undoChange=()=>{
    resetStepMemory();
    const previous=undo.current.pop();if(!previous)return;
    setGraph(previous);setError('');setNotice('已撤销上一次修改。');
  };
  const execute=async item=>{
    if(busy || submitting || !callbacks.current.onExecute)return;
    const issues=issuesFor(item);
    if(issues.length){setError(issues.join('；'));return;}
    setError('');selectEdge(item);setSubmitting(true);
    try{
      const result=await callbacks.current.onExecute(payloadFor(item));
      const runId=result?.run_id || result?.task?.run_id;
      if(runId)setGraph(previous=>({...previous,edges:previous.edges.map(row=>row.id===item.id?{...row,runtime_run_id:runId}:row)}));
    }catch(e){setError(e.message || '执行未完成，请查看真实任务结果。');}
    finally{setSubmitting(false);}
  };
  const propose=async()=>{
    if(!edge || !canEdit || busy || submitting || !callbacks.current.onPropose)return;
    const payload=payloadFor(edge);
    if(graph.kind!=='base' && graph.edges.filter(item=>item.definition && !item.readOnly).length!==1){setError('每份教导需要一条完整动作链，请先整理或删除其他转换。');return;}
    if(!payload.complete || graph.materials.length){setError([...payload.issues,...(graph.materials.length?['还有未连接的组件。']:[])].join('；'));return;}
    if(!payload.name.trim()){setError('请填写教导名称。');return;}
    setSubmitting(true);setError('');
    try{
      pendingSaveEdge.current={id:edge.id,proposal_id:null};
      const proposed=await callbacks.current.onPropose(payload);
      if(pendingSaveEdge.current)pendingSaveEdge.current.proposal_id=proposed?.proposal_id;
      setGraph(previous=>{
        const edges=previous.edges.map(row=>row.id===edge.id?{...row,dirty:false,
          ...(proposed?B.recordIdentity(proposed):{})}:row);
        return {...previous,dirty:edges.some(row=>row.editing && row.dirty),edges};
      });
      setNotice('教导草案已提交，请确认保存。');
    }catch(e){pendingSaveEdge.current=null;setError(e.message || '草案未提交，请检查后重试。');}
    finally{setSubmitting(false);}
  };
  const newDraft=()=>{
    resetStepMemory();layoutCache.current={cards:new Map(),routes:new Map()};
    if(graphRef.current.dirty)baseCache.current=snapshotGraph();
    callbacks.current.onSelection?.(null);
    setGraph({nodes:[],edges:[],materials:[],kind:'draft',dirty:true});setSelected(null);undo.current=[];setNotice('拖入状态、事件或动作，创建一份教导。');setError('');manualView.current=false;
  };
  useEffect(()=>{
    if(!workspaceRequest || handledRequest.current===workspaceRequest.request)return;
    handledRequest.current=workspaceRequest.request;
    if(workspaceRequest.kind==='new')newDraft();
    else loadSource(workspaceRequest.kind==='base'?null:source,{discard:!!workspaceRequest.discard});
  },[workspaceRequest?.request]);
  const restoreDraft=()=>{if(baseCache.current){resetStepMemory();layoutCache.current={cards:new Map(),routes:new Map()};setGraph(baseCache.current);setSelected(baseCache.current.edges.find(item=>item.definition)?.id || null);baseCache.current=null;setNotice('已恢复上次未保存的教导草案。');manualView.current=false;}};
  const factFor=item=>{
    const facts=Array.isArray(runFacts)?runFacts:[];
    const matching=facts.filter(fact=>item.runtime_run_id ? fact.run_id===item.runtime_run_id
      : item.teaching_id && fact.teaching_id===item.teaching_id && (fact.revision || fact.version)===item.revision);
    const current=matching[matching.length-1];
    if(!current)return null;
    if(current.device_epoch && liveState?.epoch && current.device_epoch!==liveState.epoch)return null;
    const result=current.public_result?.result || current.status;
    return {text:current.public_result?.training_run_finished ? result==='ok'?'本次已完成':'本次未完成'
      : current.fact_kind==='result' ? result==='ok'?'步骤已完成':['accepted','timeout','unknown'].includes(result)?'等待确认':'步骤未完成'
        : current.fact_kind==='call'?'执行中':'',result};
  };
  const editStepParam=(item,index,key,value)=>{
    const definition=B.copy(item.definition),params=definition.steps[index].defaults;
    if(value===undefined)delete params[key];else params[key]=value;
    if(key==='direction')delete params[String(value).startsWith('turn_')?'distance_m':'angle_deg'];
    const spec=B.stepEdges(definition.steps[index],catalog)[0];
    if(['x','y'].includes(key) && spec?.params_schema?.properties?.localization_session_id?.readOnly
        && catalog?.bindings?.localization_session_id)params.localization_session_id=catalog.bindings.localization_session_id;
    updateDefinition(item.id,definition);
  };
  const allEntries=[...capabilities.actions,...capabilities.skills];
  const allGroups=allEntries.flatMap(item=>item.variants || [item]);
  const changeAction=(item,index,id)=>{
    const current=B.stepGroup(card,catalog,item.definition.steps[index]);
    let entry=allEntries.find(row=>row.id===id),group=allGroups.find(row=>row.id===id);
    const previous=index?B.stepEnd(item.definition.steps[index-1],catalog):B.admissionState(graph.nodes.find(node=>node.id===item.source));
    if(!group && entry?.variants)group=entry.variants.find(variant=>B.compatibleStep(variant,previous));
    if(!group){setError('当前状态没有可接续的这项能力。');return;}
    // Opening, selecting or re-selecting a block preserves an explicit goal.
    // Only choosing a different action replaces the step's execution semantics.
    if(current?.id===group.id)return;
    if(index===0 && previous)group={...group,transitions:group.transitions.filter(row=>row.state_field===previous.field && row.src===previous.value)};
    const variantFamily=allEntries.find(row=>row.variants?.some(variant=>variant.id===current?.id)
      && row.variants.some(variant=>variant.id===group.id));
    let params=B.schemaDefaults(group.schema);
    if(variantFamily){
      const memory=memoryForDefinition(item.definition),token=memory.tokens[index];
      const variants=memory.variants.get(token) || {};
      variants[current.id]=B.copy(item.definition.steps[index].defaults || {});
      if(variants[group.id])params=B.copy(variants[group.id]);
      memory.variants.set(token,variants);
    }
    try{updateDefinition(item.id,B.replaceStep(item.definition,index,group,params,catalog),variantFamily?{preserveStep:index,preserveCamera:true}:undefined);}
    catch(e){setError(e.message);}
  };
  const renderEventPorts=item=>{
    const geometry=geometries.find(row=>row.id===item.id);
    return ['input','output'].map(role=>{
      const side=geometry?.[role+'Side'] || item[role+'Side'] || (role==='input'?'left':'right');
      const endpoint={kind:'event',id:item.id,role,side};
      const connected=role==='input'?!!item.source:!!item.target;
      return <button key={role} type="button" className={`behavior-port behavior-event-port behavior-event-port--${side}${connected?' is-connected':''}${connection?.kind==='event' && connection?.id===item.id && connection.role===role?' is-connecting':''}`}
        data-behavior-port={item.id} data-behavior-event-port={item.id} data-port-kind="event" data-port-side={side}
        data-port-role={role} disabled={!canEdit || item.readOnly}
        aria-label={`${item.name || '事件'}${role==='input'?'输入':'输出'}连接点`}
        onPointerDown={event=>startPort(event,endpoint)} onClick={event=>selectPort(event,endpoint)}/>;
    });
  };
  const navigationControl=choice=>{
    const spec=choice.controlSpec,keys=Object.keys(spec?.params_schema?.properties || {});
    const skill=(card?.skills || []).find(row=>row.id===spec?.skill_id || row.invoke?.action===spec?.action);
    return !!skill?.tags?.includes('navigation') && (keys.includes('name') || keys.includes('x') && keys.includes('y'));
  };
  const patchBaseControl=(item,choice,params)=>{
    const next={...B.copy(choice),controlParams:B.copy(params),
      definition:choice.controlSpec?.trainable?B.definitionFor([B.stepFor(choice.controlSpec,params)]):null};
    manualView.current=true;
    setGraph(previous=>({...previous,edges:previous.edges.map(edge=>edge.id===item.id?
      {...edge,...next,id:edge.id,name:next.label,source:edge.source,target:edge.target,base:true,dirty:false,
        alternatives:edge.alternatives.map(option=>option.id===next.id?next:edge.sources?{...option,controlParams:B.copy(params),
          definition:option.controlSpec?.trainable?B.definitionFor([B.stepFor(option.controlSpec,params)]):null}:option)}:edge)}));
    setSelected(item.id);setError('');
    const first=next.definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(first?{id:first,transition_id:first}:null);
  };
  const chooseBaseControl=(item,id)=>{
    const next=id==='control:navigation'?(item.alternatives || []).find(navigationControl)
      :(item.alternatives || []).find(choice=>choice.id===id);
    if(!next)return;
    const params=B.copy(next.controlParams || {});
    // A newly chosen coordinate with no entered position uses the current
    // read-only binding. Cached coordinates keep their original session.
    for(const [key,field] of Object.entries(next.controlSpec?.params_schema?.properties || {}))
      if(field.readOnly && catalog?.bindings?.[key]!=null && params.x==null && params.y==null)params[key]=catalog.bindings[key];
    patchBaseControl(item,next,params);
  };
  const editBaseControlParam=(item,key,value)=>{
    const selected=B.baseControlChoice(item,liveState);if(!selected)return;
    const params=B.copy(selected.controlParams || {});
    if(value===undefined)delete params[key];else params[key]=value;
    if(key==='direction')delete params[String(value).startsWith('turn_')?'distance_m':'angle_deg'];
    if(['x','y'].includes(key) && selected.controlSpec?.params_schema?.properties?.localization_session_id?.readOnly
      && catalog?.bindings?.localization_session_id)params.localization_session_id=catalog.bindings.localization_session_id;
    patchBaseControl(item,selected,params);
  };
  const renderControlTransition=(item,geometry)=>{
    const allChoices=item.alternatives || [];
    const currentChoice=item.sources?B.baseControlChoice(item,liveState):null;
    const choices=item.sources?[currentChoice || allChoices[0]].filter(Boolean):allChoices;
    const selected=choices.find(choice=>choice.id===item.controlTransition?.id) || choices[0];
    if(!selected)return null;
    const spec=selected.controlSpec,definition=selected.definition,params=selected.controlParams || {};
    const native=selected.controlTransition.velocity_control;
    const velocityPhase=velocityControl?.transitionId===selected.id?velocityControl.phase:'idle';
    const velocityActive=!!native && velocityPhase!=='idle';
    const navigation=choices.filter(navigationControl),isNavigation=navigationControl(selected),used=new Set();
    const actionOptions=[];
    for(const choice of choices){
      const key=navigationControl(choice)?'control:navigation':choice.id;
      if(used.has(key))continue;used.add(key);
      actionOptions.push({id:key,label:key==='control:navigation'?'导航':BehaviorMaterials.label({action:choice.controlTransition.action,label:choice.label})});
    }
    const sourceNode=graph.nodes.find(node=>node.id===item.source);
    const region=card?.state_machine?.regions?.find(region=>region.state_field===sourceNode?.field);
    const reason=typeof stateActionReason==='function' && region?stateActionReason(card.state_machine,region,selected.controlTransition,liveState || {},
      {offline:!!controlContext.offline,stale:!!controlContext.stale,busy:busy || submitting,actor:controlContext.actor || (canEdit?'admin':'visitor')}):'';
    const parameterIssues=B.parameterIssues(spec?.params_schema || {},params,spec?.selector_params || {});
    let velocityIssue='';
    if(native)try{continuousVelocityParams(native,params);}catch(error){velocityIssue=error.message;}
    const controlIssue=(item.sources && !currentChoice?'等待设备同步当前状态。':'') || reason || parameterIssues[0] || velocityIssue || '';
    const eventOptions=capabilities.events.filter(option=>definition && B.stepEdges(definition.steps[0],catalog).every(row=>row.events?.includes(option.id)));
    const eventCards=capabilities.eventCards.map(group=>group.variants?{...group,variants:group.variants.filter(option=>eventOptions.some(row=>row.id===option.id))}:group)
      .filter(group=>!group.manual && (group.variants?group.variants.length:eventOptions.some(option=>option.id===group.id)));
    const selectTeachingEvent=event=>{
      if(!canEdit || !definition)return;
      const group=eventCards.find(row=>row.id===event.target.value);
      try{updateDefinition(item.id,B.setTrigger(definition,group?.variants?.[0] || group,undefined,catalog));}catch(error){setError(error.message);}
    };
    return <div key={item.id} ref={element=>{if(element)cardRefs.current.set(item.id,element);else cardRefs.current.delete(item.id);}}
      data-behavior-edge={item.id} data-direct-control={selected.controlTransition.id}
      data-control-action={selected.controlTransition.action} data-control-source={selected.controlTransition.src} data-control-target={selected.controlTransition.dst} data-step-count={1}
      data-native-velocity={native?'true':undefined} data-velocity-phase={native?velocityPhase:undefined}
      className={`behavior-transition behavior-transition--control${selected.id===item.controlTransition?.id && edge?.id===item.id?' is-selected':''}`}
      style={{left:geometry.x,top:geometry.y}} role="group" tabIndex={0} aria-label={selected.label}
      onKeyDown={event=>{if(event.target===event.currentTarget && ['Enter',' '].includes(event.key)){event.preventDefault();selectEdge(item);}}}
      onPointerDown={event=>startEventDrag(event,item)} onClick={event=>{event.stopPropagation();
        if(armed && !event.target.closest('input,select,summary,details,button'))applyMaterial(armed,{edge:item.id},{x:geometry.x,y:geometry.y});else selectEdge(item);}}
      onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
      <div className="behavior-trigger"><BehaviorKindIcon kind="event"/>
        <select aria-label="触发事件" data-field="event" value="manual" disabled={!canEdit || !definition} onChange={selectTeachingEvent}>
          <option value="manual">用户指令</option>{eventCards.map(option=><option key={option.id} value={option.id}>{BehaviorMaterials.label(option)}</option>)}
        </select>
      </div>
      <div className="behavior-sequence" aria-label="直接控制动作"><div className={`behavior-step${spec?.skill_id?' behavior-step--skill':''}`} data-behavior-step={0} data-step-index={0}>
        <BehaviorKindIcon kind={spec?.skill_id?'skill':'action'}/>
        <select aria-label="第 1 步动作" data-field="action" value={isNavigation?'control:navigation':selected.id}
          disabled={velocityActive}
          style={{width:Math.min(165,Math.max(56,(isNavigation?'导航':BehaviorMaterials.label({action:selected.controlTransition.action,label:selected.label})).length*13+24))}}
          onChange={event=>chooseBaseControl(item,event.target.value)}>
          {actionOptions.map(option=><option key={option.id} value={option.id}>{option.label}</option>)}
        </select>
        {isNavigation && navigation.length>1 && <select aria-label="第 1 步导航方式" data-field="navigation" className="behavior-navigation-variant"
          value={selected.id} onChange={event=>chooseBaseControl(item,event.target.value)}>
          {navigation.map(option=><option key={option.id} value={option.id}>{option.controlSpec.params_schema?.properties?.x?'坐标':'地点'}</option>)}
        </select>}
        <BehaviorParameterFields compact schema={spec?.params_schema} values={params} labels={catalog?.presentation?.parameters?.[spec?.action]}
          fixed={spec?.fixed_params} disabled={velocityActive} onChange={(key,value)=>editBaseControlParam(item,key,value)}/>
      </div>
        {canEdit && definition && <button type="button" className="behavior-add-step" aria-label="接续动作" title="接续动作，创建教导"
          onClick={()=>{updateDefinition(item.id,B.copy(definition));setTab('actions');setCollapsed(false);setNotice('从能力栏选择动作，再点击这条转换接续。');}}>＋</button>}
      </div>
      <button type="button" className="behavior-execute" data-behavior-play={item.id}
        aria-label={native?velocityActive?'停止移动':'开始持续移动':`执行控制：${selected.label}`}
        title={native && velocityActive?'停止当前移动':controlIssue || (native?'按所选方向和速度持续移动':'执行一次')}
        disabled={native?velocityActive?velocityPhase==='stopping':!!controlIssue || !velocityControl || busy || submitting
          :!!controlIssue || !onControl || (!selected.controlTransition.safety && (busy || submitting))}
        onClick={async event=>{event.stopPropagation();setError('');
          if(native){
            if(velocityActive){await velocityControl.stop('user_stop');return;}
            if(controlIssue || !velocityControl)return;
            const result=await velocityControl.start(B.copy(selected.controlTransition),B.copy(params));
            if(!['accepted','ok','cancelled'].includes(result?.result))setError(result?.error || '移动未能启动，请查看设备反馈。');
            return;
          }
          if(controlIssue || !onControl)return;setSubmitting(true);
          try{await onControl({...B.copy(selected.controlTransition),control_params:B.copy(params)});}catch(error){setError(error.message || '执行未完成，请查看设备反馈。');}finally{setSubmitting(false);}}}>{native && velocityActive?'■':'▶'}</button>
      {renderEventPorts(item)}
    </div>;
  };
  const renderTransition=item=>{
    const geometry=geometries.find(row=>row.id===item.id);if(!geometry)return null;
    if(item.controlTransition && !item.editing)return renderControlTransition(item,geometry);
    const definition=item.definition || B.definitionFor([]);
    if(item.readOnly || item.observation || item.structural)return null;
    const declaredEvent=capabilities.events.find(row=>row.id===definition.trigger?.event_id);
    const event=B.eventSpec(declaredEvent,definition.trigger?.where);
    const eventOptions=capabilities.events.filter(option=>!definition.steps.length || B.stepEdges(definition.steps[0],catalog).every(row=>row.events?.includes(option.id)));
    const eventCards=capabilities.eventCards.map(group=>group.variants?{...group,variants:group.variants.filter(option=>eventOptions.some(row=>row.id===option.id))}:group)
      .filter(group=>!group.manual && (group.variants ? group.variants.length : eventOptions.some(option=>option.id===group.id)));
    const selectedEventGroup=eventCards.find(group=>group.id===event?.id || group.variants?.some(option=>option.id===event?.id));
    const status=factFor(item);
    const selectedEventId=selectedEventGroup?.id || (definition.trigger?'unavailable':'manual');
    return <div key={item.id} ref={element=>{if(element)cardRefs.current.set(item.id,element);else cardRefs.current.delete(item.id);}}
      data-behavior-edge={item.id} data-behavior-draft={item.editing?'true':undefined}
      data-teaching-id={item.teaching_id || undefined} data-proposal-id={item.proposal_id || undefined}
      data-step-count={definition.steps.length} className={`behavior-transition${selected===item.id?' is-selected':''}${status?.text?' has-result':''}`}
      style={{left:geometry.x,top:geometry.y}} role="group" tabIndex={0} aria-label={item.name}
      onKeyDown={event=>{if(event.target===event.currentTarget && (event.key==='Enter' || event.key===' ')){event.preventDefault();selectEdge(item);}}} onPointerDown={event=>startEventDrag(event,item)}
      onClick={event=>{event.stopPropagation();if(armed && !event.target.closest('input,select,summary,details,button'))applyMaterial(armed,{edge:item.id},{x:geometry.x,y:geometry.y});else selectEdge(item);}}
      onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
      <div className="behavior-trigger">
        <BehaviorKindIcon kind="event"/>
        <select aria-label="触发事件" data-field="event" value={selectedEventId} disabled={!canEdit}
          onChange={event=>{const group=eventCards.find(row=>row.id===event.target.value);try{updateDefinition(item.id,B.setTrigger(definition,group?.variants?.[0] || group,undefined,catalog));}catch(e){setError(e.message);}}}>
          <option value="manual">用户指令</option>{selectedEventId==='unavailable' && <option value="unavailable">原事件已不可用</option>}{eventCards.map(option=><option key={option.id} value={option.id}>{BehaviorMaterials.label(option)}</option>)}
        </select>
        {selectedEventGroup?.variants && <select aria-label="事件目标" data-field="event_target" value={event?.id} disabled={!canEdit}
          onChange={event=>{try{updateDefinition(item.id,B.setTrigger(definition,eventOptions.find(row=>row.id===event.target.value),undefined,catalog));}catch(e){setError(e.message);}}}>
          {selectedEventGroup.variants.map(option=><option key={option.id} value={option.id}>{option.variantLabel || option.label}{option.availabilityReason?'（当前不可触发）':''}</option>)}
        </select>}
        {event?.availabilityReason && <span className="behavior-event-unavailable" title={event.availabilityReason}>当前不可触发</span>}
        {event && <BehaviorParameterFields compact eventFields schema={event.schema} values={B.eventValues(event,definition.trigger.where)}
          labels={event.parameterLabels} disabled={!canEdit} onChange={(key,value)=>{
            const updated=B.copy(definition);updated.trigger.where=B.updateEventParams(event,updated.trigger.where,key,value);
            updateDefinition(item.id,updated);
          }}/>}
        {event?.id==='peer.message' && <label className="behavior-param behavior-param--text" title="消息适用情境">
          <span>内容符合</span><input aria-label="消息适用情境" placeholder="不限内容" value={definition.situation || ''} disabled={!canEdit}
            style={{width:BehaviorMaterials.fieldWidth(definition.situation || '不限内容')}}
            onChange={change=>updateDefinition(item.id,{...B.copy(definition),situation:change.target.value || null})}/>
        </label>}
      </div>
      {event?.id!=='peer.message' && (definition.situation || definition.emotion) && <span className="behavior-context-note" title={definition.situation || definition.emotion}>{definition.situation || '情绪：'+definition.emotion}</span>}
      <div className="behavior-sequence" aria-label="按顺序执行的动作">
        {!definition.steps.length && <span className="behavior-sequence__empty">拖入动作或技能</span>}
        {definition.steps.map((step,index)=>{
          const spec=B.stepEdges(step,catalog)[0],group=B.stepGroup(card,catalog,step);
          const sourceNode=graph.nodes.find(node=>node.id===item.source);
          const previous=index ? B.stepEnd(definition.steps[index-1],catalog) : B.admissionState(sourceNode);
          const options=allEntries.map(option=>option.variants?{...option,variants:option.variants.filter(variant=>B.compatibleStep(variant,previous))}:option)
            .filter(option=>option.variants?option.variants.length:B.compatibleStep(option,previous));
          const currentOption=group || {id:'unavailable',label:'能力已变化'};
          const currentEntry=options.find(option=>option.id===currentOption.id || option.variants?.some(variant=>variant.id===currentOption.id)) || currentOption;
          if(!options.some(option=>option.id===currentEntry.id))options.unshift(currentEntry);
          const goalLabel=step.goal_state && B.stateSpec(card,catalog,spec?.state_field,step.goal_state).label;
          const actionLabel=goalLabel || BehaviorMaterials.label(currentEntry);
          return <div key={index} className={`behavior-step${spec?.skill_id?' behavior-step--skill':''}`} data-behavior-step={index} data-step-index={index}
            data-goal-state={step.goal_state || undefined} title={goalLabel?`目标：${goalLabel}，已满足时跳过`:undefined}>
            {definition.steps.length>1 && <span className="behavior-step__number">{index+1}</span>}
            <BehaviorKindIcon kind={spec?.skill_id?'skill':'action'}/>
            <select aria-label={`第 ${index+1} 步动作`} data-field="action" value={currentEntry.id} disabled={!canEdit}
              style={{width:Math.min(150,Math.max(54,actionLabel.length*13+24))}}
              onChange={event=>changeAction(item,index,event.target.value)}>
              {options.map(option=><option key={option.id} value={option.id}>{goalLabel && option.id===currentEntry.id?goalLabel:BehaviorMaterials.label(option)}</option>)}
            </select>
            {currentEntry.variants && <select aria-label={`第 ${index+1} 步导航方式`} data-field="navigation" className="behavior-navigation-variant"
              value={currentOption.id} disabled={!canEdit} onChange={event=>changeAction(item,index,event.target.value)}>
              {currentEntry.variants.map(variant=><option key={variant.id} value={variant.id}>{variant.variantLabel || BehaviorMaterials.label(variant)}</option>)}
            </select>}
            <BehaviorParameterFields compact schema={spec?.params_schema} values={step.defaults}
              labels={catalog?.presentation?.parameters?.[spec?.action]}
              fixed={spec?.fixed_params} disabled={!canEdit} onChange={(key,value)=>editStepParam(item,index,key,value)}/>
            {step.conditions?.length>0 && <details className="behavior-conditions"><summary>条件 {step.conditions.length}</summary>
              {step.conditions.map((condition,conditionIndex)=><div key={conditionIndex}>
                <span>{catalog?.state_fields?.[condition.field]?.label || condition.field}：{Array.isArray(condition.value)?condition.value.join(' / '):String(condition.value)}</span>
                {canEdit && <button type="button" aria-label="移除此条件" onClick={()=>{
                  const updated=B.copy(definition);updated.steps[index].conditions.splice(conditionIndex,1);updateDefinition(item.id,updated);
                }}>×</button>}
              </div>)}
            </details>}
            {canEdit && definition.steps.length>1 && <span className="behavior-step__tools">
              <button type="button" disabled={index===0} aria-label={`前移第 ${index+1} 步`} onClick={()=>{
                const updated=B.copy(definition);[updated.steps[index-1],updated.steps[index]]=[updated.steps[index],updated.steps[index-1]];updateDefinition(item.id,updated,{stepMap:updated.steps.map((_,at)=>at===index?index-1:at===index-1?index:at)});
              }}>↑</button><button type="button" aria-label={`移除第 ${index+1} 步`} onClick={()=>{
                const updated=B.copy(definition);updated.steps.splice(index,1);updateDefinition(item.id,updated,{stepMap:definition.steps.map((_,at)=>at).filter(at=>at!==index)});
              }}>×</button></span>}
          </div>;
        })}
        {canEdit && <button type="button" className="behavior-add-step" aria-label="接续动作" title="从能力栏选择动作后，点击此转换添加"
          onClick={()=>{selectEdge(item);setTab('actions');setCollapsed(false);setNotice('从能力栏选择动作，再点击这条转换接续。');}}>＋</button>}
      </div>
      <button type="button" className="behavior-execute" data-behavior-play={item.id} aria-label={`执行转换：${item.name}`} title={issuesFor(item)[0] || "手动执行这条转换的全部动作"}
        disabled={busy || submitting || !onExecute || issuesFor(item).length>0}
        onClick={event=>{event.stopPropagation();execute(item);}}>▶</button>
      {renderEventPorts(item)}
      {selected===item.id && canEdit && (item.editing || graph.kind!=='base') && <button type="button" className="behavior-remove-event"
        aria-label={item.controlOriginal?'撤销事件编辑':'删除事件'} onClick={event=>{event.stopPropagation();removeEvent(item);}}>×</button>}
      {status?.text && <span className="behavior-transition__result" role="status">{status.text}</span>}
    </div>;
  };
  const renderShelfCard=(item,type)=>{
    const normalized=type==='states'?{...item,id:item.key,kind:'state'}:item;
    const value=shelfValues[item.id || item.key] || {params:item.kind==='event'?B.eventDefaults(item):B.schemaDefaults(item.schema)};
    return <BehaviorCapabilityCard key={item.id || item.key} item={normalized} value={value} disabled={!canEdit}
      onChange={next=>setShelfValues(previous=>({...previous,[item.id || item.key]:next}))}
      onChoose={chooseMaterial} onDragStart={startMaterialDrag}/>;
  };
  return <section className="behavior-workspace" aria-label="设备行为工作台">
    <section className="behavior-shelf" aria-label="设备能力">
      <div className="behavior-shelf__heading"><span>设备能力</span><button type="button" onClick={()=>setCollapsed(value=>!value)} aria-expanded={!collapsed}>{collapsed?'展开 ⌄':'收起 ⌃'}</button></div>
      <div hidden={collapsed}>
        <div className="behavior-tabs" role="tablist" aria-label="设备能力分类" onKeyDown={event=>{
          if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
          event.preventDefault();const index=tabs.findIndex(item=>item.id===tab);
          const next=event.key==='Home'?0:event.key==='End'?3:(index+(event.key==='ArrowRight'?1:3))%4;
          setTab(tabs[next].id);event.currentTarget.querySelectorAll('[role="tab"]')[next]?.focus();
        }}>{tabs.map(item=><button key={item.id} id={`behavior-tab-${card?.unit_id}-${item.id}`} type="button" role="tab"
          data-capability-tab={item.id} tabIndex={tab===item.id?0:-1} aria-selected={tab===item.id} aria-controls={`behavior-panel-${card?.unit_id}-${item.id}`} onClick={()=>setTab(item.id)}>{item.label}</button>)}</div>
        {tabs.map(type=><div key={type.id} id={`behavior-panel-${card?.unit_id}-${type.id}`} className={`behavior-shelf__items${type.id==='events'?' behavior-shelf__items--events':''}`} role="tabpanel"
          aria-labelledby={`behavior-tab-${card?.unit_id}-${type.id}`} hidden={tab!==type.id}>
          {type.id==='events'?B.eventGroups(capabilities.eventCards).map(group=><div className="behavior-event-group" key={group.id} role="group" aria-label={group.label}>
            <span className="behavior-event-group__title">{group.label}</span>
            <div className="behavior-event-group__items">{group.items.map(item=>renderShelfCard(item,type.id))}</div>
          </div>):(capabilities[type.id] || []).map(item=>renderShelfCard(item,type.id))}
          {!(capabilities[type.id] || []).length && <span className="behavior-empty-capabilities">{catalog?'设备尚未声明可编排的这类能力':'正在读取设备能力…'}</span>}
        </div>)}
      </div>
    </section>
    <div className="behavior-board-region">
    {boardNavigation}
    <section className="behavior-board" aria-label="状态机编排白板">
      <header className="behavior-board__heading"><span>{graph.kind==='base'?'基础状态机':(graph.edges.find(item=>item.definition)?.name || '新的教导')}</span><span className="behavior-board__count">{graph.nodes.length} 个状态 · {graph.edges.reduce((sum,item)=>sum+(item.sources?.length || 1),0)} 条转换</span>
        <div className="behavior-board__tools">
          {canEdit && <button type="button" onClick={organize} aria-label="自动整理白板">整理</button>}
          <button type="button" onClick={()=>zoom(1/1.2)} aria-label="缩小白板">−</button>
          <button type="button" onClick={()=>{manualView.current=false;fit();}} aria-label="适应完整状态机">适应</button>
          <button type="button" onClick={()=>zoom(1.2)} aria-label="放大白板">＋</button>
        </div>
      </header>
      {incoming && <div className="behavior-incoming" role="status">新的教导草案已生成，当前修改仍保留。
        <button type="button" onClick={()=>loadSource(incoming)}>查看新草案</button><button type="button" onClick={()=>setIncoming(null)}>继续编辑</button>
      </div>}
      <div ref={canvasRef} className="behavior-board__canvas" tabIndex={0} aria-label="可平移和缩放的行为画布"
        onPointerMove={pointerMove} onPointerUp={pointerEnd} onPointerCancel={()=>{nodeDrag.current=null;eventDrag.current=null;portDrag.current=null;pan.current=null;setDragPreview(null);}}
        onPointerDown={event=>{
          if(event.button!==0 || event.target.closest('button,input,select,summary,[data-behavior-node],[data-behavior-edge],[data-behavior-material]'))return;
          setMenu(null);pan.current={x:view.x,y:view.y,clientX:event.clientX,clientY:event.clientY};
          event.currentTarget.setPointerCapture(event.pointerId);
        }} onWheel={event=>{if(event.ctrlKey || event.metaKey){event.preventDefault();zoom(event.deltaY<0?1.1:1/1.1);}}}
        onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}
        onKeyDown={event=>{
          if(event.target!==event.currentTarget)return;
          if(canEdit && (event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='z'){event.preventDefault();undoChange();return;}
          if(event.key==='Escape'){setArmed(null);setConnection(null);setMenu(null);setNotice('');}
          if(event.key==='+' || event.key==='='){event.preventDefault();zoom(1.2);}
          if(event.key==='-'){event.preventDefault();zoom(1/1.2);}
          if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)){
            event.preventDefault();manualView.current=true;setView(previous=>({...previous,x:previous.x+(event.key==='ArrowLeft'?40:event.key==='ArrowRight'?-40:0),
              y:previous.y+(event.key==='ArrowUp'?40:event.key==='ArrowDown'?-40:0)}));
          }
        }}>
        <div className="behavior-board__world" style={{transform:`translate(${view.x}px, ${view.y}px) scale(${view.scale})`}}>
          <svg className="behavior-board__connections" aria-hidden="true" style={{overflow:'visible'}}>
            <defs><marker id={`behavior-arrow-${card?.unit_id}`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker></defs>
            {geometries.map(item=><g key={item.id} data-behavior-connection={item.id} data-behavior-link={item.isLink?'true':undefined}
              className={`${selected===item.id?'is-selected':''}`}>{item.title && <title>{item.title}</title>}
              {item.paths.map((path,index)=><path key={index} d={path} markerEnd={`url(#behavior-arrow-${card?.unit_id})`}/>)}</g>)}
            {dragPreview && <path className="behavior-port-preview" d={`M ${dragPreview.from.x} ${dragPreview.from.y} L ${dragPreview.x} ${dragPreview.y}`}/>}
          </svg>
          {graph.nodes.map(node=><div key={node.id} data-behavior-node={node.id} className={`behavior-state${B.isPhaseNode(node)?' is-phase':''}${!B.isPhaseNode(node) && liveState?.[node.field]===node.value?' is-live':''}`}
            style={{left:node.x-NODE_WIDTH/2,top:node.y-NODE_HEIGHT/2}} role="group" aria-label={`${node.label}状态`}
            onPointerDown={event=>startNodeDrag(event,node)} onClick={event=>{
              event.stopPropagation();if(armed)applyMaterial(armed,{node:node.id},{x:node.x,y:node.y});
            }} onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
            {node.sourceAlternatives?.length>1 && <span className="behavior-state__group">起始姿态</span>}
            <span className={`behavior-state__label${node.sourceAlternatives?.length>1?' behavior-state__label--sources':''}`}
              title={node.sourceAlternatives?.length>1?node.sourceAlternatives.map(item=>item.label).join(' / '):node.label}>{node.sourceAlternatives?.length>1?node.sourceAlternatives.map(item=>item.label).join(' / '):node.label}</span>
            {!B.isPhaseNode(node) && liveState?.[node.field]===node.value && <span className="behavior-state__live" title="设备当前观测状态">当前</span>}
            {canEdit && (graph.kind!=='base' || node.loose || node.editorOwner) && <button type="button" className="behavior-state__menu" aria-label={`${node.label}状态菜单`} onClick={event=>{event.stopPropagation();setMenu(menu===node.id?null:node.id);}}>…</button>}
            {menu===node.id && <div className="behavior-state__popover"><button type="button" onClick={()=>removeNode(node)}>删除</button></div>}
            {['top','right','bottom','left'].map(side=><button key={side} type="button" className={`behavior-port behavior-port--${side}${connection?.kind==='state' && connection?.id===node.id?' is-connecting':''}`}
              data-behavior-port={node.id} data-port-kind="state" data-port-side={side} disabled={!canEdit} aria-label={`${node.label}${({top:'上',right:'右',bottom:'下',left:'左'})[side]}连接点`}
              onPointerDown={event=>startPort(event,{kind:'state',id:node.id,side})} onClick={event=>selectPort(event,{kind:'state',id:node.id,side})}/>) }
          </div>)}
          {graph.edges.map(renderTransition)}
          {graph.materials.map(material=><div key={material.id} data-behavior-material={material.id} className="behavior-loose" style={{left:material.x,top:material.y}}
            onDragOver={event=>event.preventDefault()} onDrop={dropMaterial} onClick={event=>{event.stopPropagation();if(armed)applyMaterial(armed,{material:material.id},{x:material.x,y:material.y});}}>
            <BehaviorCapabilityCard item={material} value={{params:material.params}} loose disabled={!canEdit}
              onChange={next=>changeGraph(previous=>{Object.assign(previous.materials.find(row=>row.id===material.id),next);return previous;})}
              onChoose={item=>chooseMaterial({...item,material_id:material.id})}
              onDragStart={(event,item)=>startMaterialDrag(event,{...item,material_id:material.id})}
              onRemove={()=>changeGraph(previous=>({...previous,materials:previous.materials.filter(row=>row.id!==material.id)}))}/>
          </div>)}
        </div>
        {!graph.nodes.length && !graph.materials.length && <p className="behavior-board__empty">从能力栏拖入组件，或在对话中描述要教给设备的行为。</p>}
      </div>
      {(error || notice || connection || armed) && <div className={`behavior-notice${error?' behavior-notice--error':''}`} role={error?'alert':'status'}>
        <span>{error || notice || '选择放置位置'}</span>{(connection || armed) && <button type="button" onClick={()=>{setConnection(null);setArmed(null);setNotice('');}}>取消</button>}
      </div>}
      {(edge && (edge.editing || graph.kind!=='base') || baseCache.current) && <footer className="behavior-board__footer">
        {edge && (edge.editing || graph.kind!=='base') && <input className="behavior-name" aria-label="教导名称" maxLength={120} value={edge.name}
          disabled={!canEdit} onChange={event=>updateEdge(edge.id,{name:event.target.value})}/>}
        {baseCache.current && <button type="button" className="behavior-text-button" onClick={restoreDraft}>恢复草案</button>}
        {canEdit && edge && (edge.dirty || graph.kind==='draft') && <button type="button" className="btn behavior-propose" disabled={busy || submitting || !selectedPayload?.complete || !!graph.materials.length || !onPropose} onClick={propose}>
          {submitting?'处理中…':'保存教导'}
        </button>}
      </footer>}
    </section>
    </div>
  </section>;
}
window.BehaviorWorkspace=BehaviorWorkspace;
