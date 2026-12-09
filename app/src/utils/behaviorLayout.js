/* The board remembers presentation positions and clear routes independently of
 * physical state. A dragged node only invalidates its own or obstructed paths. */
function behaviorBoardEditorPlacement(anchor,size,bounds,{compact=false}={}) {
  const gap=12,padding=compact?0:12;
  const clamp=(value,min,max)=>Math.max(min,Math.min(value,Math.max(min,max)));
  let width=Math.min(size.width || 460,bounds.width-padding*2);
  const height=size.height || 280,room=bounds.height-padding*2;
  const spaces={
    right:bounds.width-padding-anchor.x-anchor.width-gap,
    left:anchor.x-gap-padding,
    bottom:bounds.height-padding-anchor.y-anchor.height-gap,
    top:anchor.y-gap-padding,
  };
  // Keep the anchor visible. Shrink a tall editor rather than shifting it
  // across the label when neither horizontal side has room.
  const preferredHeight=Math.min(height,compact?bounds.height*.83:room);
  const verticalSide=spaces.bottom>=preferredHeight?'bottom':spaces.top>=preferredHeight?'top'
    :spaces.bottom>=spaces.top?'bottom':'top';
  if(compact){
    const maxHeight=Math.max(0,Math.min(bounds.height*.83,spaces[verticalSide]));
    return {placement:verticalSide,style:{left:0,right:0,width:'100%',maxHeight,
      top:verticalSide==='top'?0:'auto',bottom:verticalSide==='bottom'?0:'auto'}};
  }
  const minimumWidth=Math.min(360,width);
  const placement=spaces.right>=minimumWidth?'right':spaces.left>=minimumWidth?'left':verticalSide;
  if(placement==='right' || placement==='left')width=Math.min(width,spaces[placement]);
  const maxHeight=Math.max(0,Math.min(room,['top','bottom'].includes(placement)?spaces[placement]:room));
  const displayedHeight=Math.min(height,maxHeight);
  const left=placement==='right'?anchor.x+anchor.width+gap:placement==='left'?anchor.x-width-gap
    :clamp(anchor.x,padding,bounds.width-width-padding);
  const top=placement==='bottom'?anchor.y+anchor.height+gap:placement==='top'?anchor.y-displayedHeight-gap
    :clamp(anchor.y,padding,bounds.height-displayedHeight-padding);
  return {placement,style:{left:clamp(left,padding,bounds.width-width-padding),
    top:clamp(top,padding,bounds.height-displayedHeight-padding),width,maxHeight}};
}

function behaviorBoardSegmentBlocked(a,b,boxes) {
  return boxes.some(box=>a.x===b.x
    ? a.x>box.x && a.x<box.x+box.width && Math.max(a.y,b.y)>box.y && Math.min(a.y,b.y)<box.y+box.height
    : a.y>box.y && a.y<box.y+box.height && Math.max(a.x,b.x)>box.x && Math.min(a.x,b.x)<box.x+box.width);
}
function behaviorBoardRouteCost(points) {
  let cost=0,axis=null;
  for(let index=1;index<points.length;index++){
    const a=points[index-1],b=points[index],length=Math.abs(a.x-b.x)+Math.abs(a.y-b.y);
    if(!length)continue;
    const next=a.x===b.x?'y':'x';
    cost+=length+(axis && axis!==next?24:0);axis=next;
  }
  return cost;
}
function behaviorBoardRouteDirections(points,fromSide,toSide) {
  const distinct=points.filter((point,index,all)=>!index || point.x!==all[index-1].x || point.y!==all[index-1].y);
  if(distinct.length<2)return false;
  const outward=(a,b,side)=>side==='left'?b.x<a.x && b.y===a.y:side==='right'?b.x>a.x && b.y===a.y
    :side==='top'?b.y<a.y && b.x===a.x:b.y>a.y && b.x===a.x;
  if(!outward(distinct[0],distinct[1],fromSide) || !outward(distinct.at(-1),distinct.at(-2),toSide))return false;
  return distinct.slice(1,-1).every((at,index)=>{
    const before=distinct[index],after=distinct[index+2];
    return !(before.x===at.x && at.x===after.x && (at.y-before.y)*(after.y-at.y)<0
      || before.y===at.y && at.y===after.y && (at.x-before.x)*(after.x-at.x)<0);
  });
}
function behaviorBoardLabelAdjacent(label,points) {
  return points.slice(1).some((b,index)=>{
    const a=points[index];
    if(a.y===b.y){const gap=a.y<label.y?label.y-a.y:a.y-label.y-label.height;
      return gap>=6 && gap<=24 && Math.max(a.x,b.x)>label.x && Math.min(a.x,b.x)<label.x+label.width;}
    if(a.x===b.x){const gap=a.x<label.x?label.x-a.x:a.x-label.x-label.width;
      return gap>=6 && gap<=24 && Math.max(a.y,b.y)>label.y && Math.min(a.y,b.y)<label.y+label.height;}
    return false;
  });
}
function behaviorBoardRoute(start,end,boxes,used=[],sides={}) {
  if(![start.x,start.y,end.x,end.y].every(Number.isFinite))return [];
  if(Number.isFinite(sides.perimeterY)){
    const rows=[...new Set([sides.perimeterY,...boxes.map(box=>box.y+box.height+12).filter(y=>y>=sides.perimeterY)])].sort((a,b)=>a-b);
    for(const y of rows){
      const from={x:start.x,y},to={x:end.x,y};
      if(behaviorBoardSegmentBlocked(from,to,boxes))continue;
      const left=behaviorBoardRoute(start,from,boxes,used,{start:sides.start,end:'top'});
      const right=behaviorBoardRoute(to,end,boxes,used,{start:'top',end:sides.end});
      if(left.length && right.length)return [...left,to,...right.slice(1)].filter((point,index,all)=>!index || point.x!==all[index-1].x || point.y!==all[index-1].y);
    }
    return [];
  }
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
  const reverses=(a,b,side)=>side==='left'?b.x>a.x && b.y===a.y:side==='right'?b.x<a.x && b.y===a.y
    :side==='top'?b.y>a.y && b.x===a.x:side==='bottom'?b.y<a.y && b.x===a.x:false;
  const corridorCost=path=>{
    if(path.slice(1).some((b,index)=>behaviorBoardSegmentBlocked(path[index],b,boxes)))return Infinity;
    if(path.length>1 && (reverses(path[0],path[1],sides.start)
      || reverses(path.at(-1),path.at(-2),sides.end)))return Infinity;
    let cost=behaviorBoardRouteCost(path);
    for(let index=1;index<path.length;index++){
      const a=path[index-1],b=path[index];
      for(const [p,q] of used){
        if(a.y===b.y && p.y===q.y && p.y===a.y && Math.max(Math.min(a.x,b.x),Math.min(p.x,q.x))<Math.min(Math.max(a.x,b.x),Math.max(p.x,q.x))
          || a.x===b.x && p.x===q.x && p.x===a.x && Math.max(Math.min(a.y,b.y),Math.min(p.y,q.y))<Math.min(Math.max(a.y,b.y),Math.max(p.y,q.y)))cost+=160;
        if(a.y===b.y && p.x===q.x && p.x>=Math.min(a.x,b.x) && p.x<=Math.max(a.x,b.x) && a.y>Math.min(p.y,q.y) && a.y<Math.max(p.y,q.y)
          || a.x===b.x && p.y===q.y && p.y>=Math.min(a.y,b.y) && p.y<=Math.max(a.y,b.y) && a.x>Math.min(p.x,q.x) && a.x<Math.max(p.x,q.x))cost+=24;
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
  // A five-segment perimeter corridor handles dense groups without building
  // the much larger Cartesian visibility grid during a pointer move.
  for(const outerY of [y[0],y[y.length-1]]) {
    const columns=endpoint=>x.filter(px=>!behaviorBoardSegmentBlocked(endpoint,{x:px,y:endpoint.y},boxes)
      && !behaviorBoardSegmentBlocked({x:px,y:endpoint.y},{x:px,y:outerY},boxes))
      .sort((a,b)=>Math.abs(a-endpoint.x)-Math.abs(b-endpoint.x)).slice(0,3);
    for(const fromX of columns(start))for(const toX of columns(end)) {
      const path=[start,{x:fromX,y:start.y},{x:fromX,y:outerY},{x:toX,y:outerY},{x:toX,y:end.y},end]
        .filter((point,index,all)=>!index || point.x!==all[index-1].x || point.y!==all[index-1].y);
      const cost=corridorCost(path);if(cost<best){best=cost;corridor=path;}
    }
  }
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
      if(current.point===origin && reverses(a,b,sides.start) || next===target && reverses(b,a,sides.end))continue;
      let overlaps=0,crossings=0;
      for(const [p,q] of used){
        if(axis===1 && p.y===q.y && p.y===a.y && Math.max(Math.min(a.x,b.x),Math.min(p.x,q.x))<Math.min(Math.max(a.x,b.x),Math.max(p.x,q.x))
          || axis===2 && p.x===q.x && p.x===a.x && Math.max(Math.min(a.y,b.y),Math.min(p.y,q.y))<Math.min(Math.max(a.y,b.y),Math.max(p.y,q.y)))overlaps++;
        if(axis===1 && p.x===q.x && p.x>=Math.min(a.x,b.x) && p.x<=Math.max(a.x,b.x) && a.y>Math.min(p.y,q.y) && a.y<Math.max(p.y,q.y)
          || axis===2 && p.y===q.y && p.y>=Math.min(a.y,b.y) && p.y<=Math.max(a.y,b.y) && a.x>Math.min(p.x,q.x) && a.x<Math.max(p.x,q.x))crossings++;
      }
      const cost=current.cost+Math.abs(a.x-b.x)+Math.abs(a.y-b.y)+(current.axis && current.axis!==axis?24:0)+overlaps*160+crossings*24,key=next+':'+axis;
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
  points=points.filter((point,index,all)=>!index || point.x!==all[index-1].x || point.y!==all[index-1].y);
  points=points.filter((point,index,all)=>!index || index===all.length-1
    || !((all[index-1].x===point.x && point.x===all[index+1].x) || (all[index-1].y===point.y && point.y===all[index+1].y)));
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
/* Anchors belong to the node perimeter, independent of any visible handles. */
function behaviorBoardBoundaryAnchor(node,worldPoint,nodeWidth=110,nodeHeight=48) {
  const left=node.x-nodeWidth/2,top=node.y-nodeHeight/2;
  const clamp=value=>Math.max(0,Math.min(1,value));
  const x=clamp((worldPoint.x-left)/nodeWidth),y=clamp((worldPoint.y-top)/nodeHeight);
  const candidates=[{side:'left',anchor:{x:0,y}},{side:'right',anchor:{x:1,y}},
    {side:'top',anchor:{x,y:0}},{side:'bottom',anchor:{x,y:1}}];
  const nearest=candidates.reduce((best,item)=>{
    const point=behaviorBoardAnchorPoint(node,item.anchor,nodeWidth,nodeHeight);
    const distance=Math.hypot(point.x-worldPoint.x,point.y-worldPoint.y);
    return !best || distance<best.distance?{...item,distance}:best;
  },null);
  return {side:nearest.side,anchor:nearest.anchor};
}
function behaviorBoardAnchorPoint(node,anchor,nodeWidth=110,nodeHeight=48) {
  return {x:node.x+(anchor.x-.5)*nodeWidth,y:node.y+(anchor.y-.5)*nodeHeight};
}
function behaviorBoardAnchorSide(anchor) {
  if(anchor.x===0)return 'left';if(anchor.x===1)return 'right';
  return anchor.y===0?'top':'bottom';
}
function behaviorBoardEventConnection(item,state,event) {
  if(!['input','output'].includes(event.role) || !['left','right','top','bottom'].includes(event.side))return null;
  const input=event.role==='input',opposite={left:'right',right:'left',top:'bottom',bottom:'top'}[event.side];
  const next={...item,[input?'source':'target']:state.id,[input?'sourcePort':'targetPort']:state.side,
    inputSide:input?event.side:opposite,outputSide:input?opposite:event.side};
  if(state.anchor)next[input?'sourceAnchor':'targetAnchor']={...state.anchor};
  else delete next[input?'sourceAnchor':'targetAnchor'];
  return next;
}
/* A conversational revision can retain the previous layout while adding states
 * or transitions. Partial geometry must not suppress the initial arrangement. */
function behaviorBoardHasLayout(graph,layout) {
  const finite=point=>point && Number.isFinite(point.x) && Number.isFinite(point.y);
  return !!graph.nodes.length && graph.nodes.every(node=>layout?.nodes?.some(saved=>
    saved.id===node.id && saved.field===node.field && saved.value===node.value && finite(saved)))
    && graph.edges.every(edge=>layout?.edges?.some(saved=>saved.id===edge.id && finite(saved.position)));
}
/* Moving a state or action releases automatic side hints, including restored
 * hints. Explicit perimeter attachments still belong to the user's connection. */
function behaviorBoardReleasePorts(item) {
  if(item.manualEndpoints || item.sourceAnchor || item.targetAnchor)return item;
  const next={...item};
  for(const key of ['sourcePort','targetPort','inputSide','outputSide'])delete next[key];
  return next;
}
function behaviorBoardRouteLayout(graph,sizes,cache,nodeWidth=110,nodeHeight=48,{labelPass=0}={}) {
  cache.cards ||= new Map();cache.routes ||= new Map();cache.labels ||= new Map();
  const ids=new Set(graph.edges.map(item=>item.id));
  for(const id of cache.cards.keys())if(!ids.has(id))cache.cards.delete(id);
  const nodeBoxes=graph.nodes.map(node=>{const size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);return {id:node.id,x:node.x-size.width/2-5,y:node.y-size.height/2-5,width:size.width+10,height:size.height+10};});
  // The first real measurement may replace an estimate. Subsequent parameter
  // or selection changes resize only that card, retaining all saved positions.
  for(const item of graph.edges){const saved=cache.cards.get(item.id);if(saved && !saved.measured && sizes[item.id])cache.cards.delete(item.id);}
  const occupied=[...nodeBoxes],pairs=new Map();
  for(const item of graph.edges){const saved=cache.cards.get(item.id),position=item.position || saved;if(position)occupied.push({id:item.id,x:position.x,y:position.y,
    width:sizes[item.id]?.width || saved?.width || behaviorBoardCardSize(item,sizes).width,height:sizes[item.id]?.height || saved?.height || behaviorBoardCardSize(item,sizes).height});}
  const cards=graph.edges.map(item=>{
    const sourceNode=graph.nodes.find(node=>node.id===item.source),targetNode=graph.nodes.find(node=>node.id===item.target);
    const measured=sizes[item.id],saved=cache.cards.get(item.id);
    const width=measured?.width || (item.observation?150:Math.min(520,195+Math.max(0,(item.definition?.steps?.length || 1)-1)*95)),height=measured?.height || (item.observation?32:42);
    const pair=[item.source,item.target].sort().join(':'),index=pairs.get(pair)||0;pairs.set(pair,index+1);
    const loop=!!item._layoutLoop || sourceNode && targetNode && item.source===item.target;
    const midX=sourceNode && targetNode ? (sourceNode.x+targetNode.x)/2 : sourceNode?.x || targetNode?.x || 230;
    const baseline=sourceNode && targetNode ? (sourceNode.y+targetNode.y)/2 : sourceNode?.y || targetNode?.y || 180;
    let x=item.position?.x ?? saved?.x ?? midX-width/2;
    let y=item.position?.y ?? saved?.y ?? (loop?baseline-120-height-index*65:baseline-height/2);
    if(item._layoutLogicalSource && !item.position && !saved && sourceNode){
      const direction=sourceNode._layoutOutputSide==='left'?-1:1,size=behaviorBoardNodeSize(sourceNode,nodeWidth,nodeHeight);
      x=sourceNode.x+direction*(size.width/2+80)+(direction<0?-width:0);y=sourceNode.y-height/2;
    }
    if(!item.position && !saved){
      const placed=behaviorBoardFreeBox({id:item.id,x,y,width,height},occupied);
      x=placed.x;y=placed.y;occupied.push(placed);
    }
    const facing=(node,point)=>{const size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);return Math.abs(point.x-node.x)/size.width>Math.abs(point.y-node.y)/size.height
      ? point.x<node.x?'left':'right' : point.y<node.y?'top':'bottom';};
    const left={x,y:y+height/2},right={x:x+width,y:y+height/2};
    const outputNode=(item.via || []).map(id=>graph.nodes.find(node=>node.id===id)).find(Boolean) || targetNode;
    const opposite=side=>({left:'right',right:'left',top:'bottom',bottom:'top'})[side];
    const cardPoint=side=>side==='left'?left:side==='right'?right:{x:x+width/2,y:side==='top'?y:y+height};
    const placementKey=JSON.stringify([x,y,width,height,sourceNode?.x,sourceNode?.y,outputNode?.x,outputNode?.y]);
    const stable=saved?.placementKey===placementKey;
    const distance=(node,side)=>{
      if(!node)return 0;
      const p=cardPoint(side),out={x:p.x+(side==='left'?-20:side==='right'?20:0),y:p.y+(side==='top'?-20:side==='bottom'?20:0)};
      return Math.abs(node.x-out.x)+Math.abs(node.y-out.y);
    };
    const sides=loop?['left','right']:['left','right','top','bottom'];
    const choices=sides.flatMap(input=>sides.filter(output=>output!==input).map(output=>({input,output,
      cost:distance(sourceNode,input)+distance(outputNode,output)+(output===opposite(input)?0:24)})));
    const preferred=choices.sort((a,b)=>a.cost-b.cost)[0];
    const inputSide=item.inputSide || (item.outputSide?opposite(item.outputSide):stable?saved.inputSide:null) || preferred.input;
    const outputSide=item.outputSide || (item.inputSide?opposite(item.inputSide):stable?saved.outputSide:null) || preferred.output;
    const input=cardPoint(inputSide),output=cardPoint(outputSide);
    const sourcePort=(item.sourceAnchor?behaviorBoardAnchorSide(item.sourceAnchor):null) || item.sourcePort || sourceNode?._layoutOutputSide || (sourceNode?facing(sourceNode,input):'bottom');
    const targetPort=(item.targetAnchor?behaviorBoardAnchorSide(item.targetAnchor):null) || item.targetPort || (item._layoutLoop || item._layoutFeedback?'bottom':null) || (targetNode?facing(targetNode,output):'top');
    const geometry={id:item.id,x,y,width,height,sourceNode,targetNode,index,left,right,input,output,inputSide,outputSide,sourcePort,targetPort,
      sourceAnchor:item.sourceAnchor,targetAnchor:item.targetAnchor,measured:!!measured};
    if(item.sources && !item.editing)geometry.sourceBranches=item.sources.map(id=>graph.nodes.find(node=>node.id===id)).filter(Boolean)
      .map(node=>({id:item.id+':from:'+node.id,sourceNode:node,
        sourceAnchor:node.id===item.source?item.sourceAnchor:undefined,
        sourcePort:node.id===item.source && item.sourceAnchor?behaviorBoardAnchorSide(item.sourceAnchor)
          :cache.routes.get('slot:'+item.id+':from:'+node.id+':source')?.side || (node.x>x?'left':'right')}));
    cache.cards.set(item.id,{x,y,width,height,sourcePort,targetPort,inputSide,outputSide,placementKey,measured:!!measured});
    if(item.position && !saved)occupied.push(geometry);
    return geometry;
  });
  const links=(graph.links || []).flatMap(item=>{
    const sourceNode=graph.nodes.find(node=>node.id===item.source),targetNode=graph.nodes.find(node=>node.id===item.target);
    if(!sourceNode || !targetNode)return [];
    const facing=(from,to)=>{const size=behaviorBoardNodeSize(from,nodeWidth,nodeHeight);return Math.abs(to.x-from.x)/size.width>Math.abs(to.y-from.y)/size.height
      ? to.x<from.x?'left':'right' : to.y<from.y?'top':'bottom';};
    return [{id:item.id,sourceNode,targetNode,isLink:true,title:item.observationTransition?.trigger_condition || item.label,
      x:sourceNode.x,y:sourceNode.y,width:0,height:0,sourceAnchor:item.sourceAnchor,targetAnchor:item.targetAnchor,
      sourcePort:(item.sourceAnchor?behaviorBoardAnchorSide(item.sourceAnchor):null) || item.sourcePort || cache.routes.get('slot:'+item.id+':source')?.side || facing(sourceNode,targetNode),
      targetPort:(item.targetAnchor?behaviorBoardAnchorSide(item.targetAnchor):null) || item.targetPort || targetNode._layoutInputSide || cache.routes.get('slot:'+item.id+':target')?.side || facing(targetNode,sourceNode),
      _layoutLabel:item._layoutLabel}];
  });
  const labelBoxes=[],labelIds=new Set();
  for(const link of links.filter(item=>item._layoutLabel)){
    const descriptor=link._layoutLabel,saved=cache.labels.get(link.id),key=JSON.stringify([link.sourceNode.x,link.sourceNode.y,link.targetNode.x,link.targetNode.y,descriptor.width,descriptor.height]);
    const desired={id:descriptor.id,x:saved && (!saved.key || saved.key===key)?saved.x:(link.sourceNode.x+link.targetNode.x-descriptor.width)/2,
      y:saved && (!saved.key || saved.key===key)?saved.y:(link.sourceNode.y+link.targetNode.y)/2-descriptor.height-12,width:descriptor.width,height:descriptor.height};
    link.label=behaviorBoardFreeBox(desired,[...nodeBoxes,...cards,...labelBoxes],8);labelBoxes.push(link.label);labelIds.add(link.id);
    cache.labels.set(link.id,{...link.label,key});
  }
  for(const id of cache.labels.keys())if(!labelIds.has(id))cache.labels.delete(id);
  if(cache.suspendRouting)return [...cards,...links].map(geometry=>({...geometry,paths:[],routePoints:[],blocked:false}));
  const boxes=[...nodeBoxes,...cards,...labelBoxes],tasks=[],used=[],routeIds=new Set();
  const slotGroups=new Map();
  for(const geometry of [...cards,...cards.flatMap(item=>item.sourceBranches || []),...links]){
    for(const role of ['source','target']){
      if(role==='source' && geometry.sourceBranches)continue;
      const node=geometry[role+'Node'];if(!node)continue;
      const key=node.id+':'+geometry[role+'Port'];
      if(!slotGroups.has(key))slotGroups.set(key,[]);slotGroups.get(key).push({geometry,role});
    }
  }
  for(const slots of slotGroups.values()) {
    const side=slots[0].geometry[slots[0].role+'Port'];
    const node=slots[0].geometry[slots[0].role+'Node'],size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);
    const limit=['top','bottom'].includes(side)?size.width/2-13:size.height/2-7;
    const gap=node._layoutSinglePort?0:Math.min(16,limit*2/Math.max(1,slots.length-1));
    const fixed=slots.map(({geometry,role})=>{
      const anchor=geometry[role+'Anchor'];
      return anchor?(['top','bottom'].includes(side)?(anchor.x-.5)*size.width:(anchor.y-.5)*size.height):null;
    });
    const offsets=slots.map(({geometry,role},index)=>{
      if(fixed[index]!==null)return fixed[index];
      const saved=cache.routes.get('slot:'+geometry.id+':'+role);
      return saved?.side===side?saved.offset:null;
    });
    let redistribute=offsets.some((offset,index)=>offset!==null && offsets.slice(0,index).some(other=>other!==null && Math.abs(other-offset)<gap-.01));
    if(!redistribute)for(let index=0;index<offsets.length;index++) {
      if(offsets[index]!==null)continue;
      const desired=(index-(slots.length-1)/2)*gap;
      const candidates=[desired,0,...Array.from({length:slots.length+1},(_,i)=>-limit+i*limit*2/Math.max(1,slots.length))]
        .filter(offset=>offset>=-limit && offset<=limit).sort((a,b)=>Math.abs(a-desired)-Math.abs(b-desired));
      const offset=candidates.find(candidate=>offsets.every(other=>other===null || Math.abs(candidate-other)>=gap-.01));
      if(offset===undefined){redistribute=true;break;}
      offsets[index]=offset;
    }
    slots.forEach(({geometry,role},index)=>{
      let offset=redistribute?(index-(slots.length-1)/2)*gap:offsets[index];
      if(fixed[index]!==null)offset=fixed[index];
      else if(fixed.some(value=>value!==null && Math.abs(offset-value)<Math.min(6,gap))) {
        const candidates=Array.from({length:65},(_,i)=>-limit+i*limit/32);
        offset=candidates.sort((a,b)=>Math.abs(a-offset)-Math.abs(b-offset))
          .find(value=>fixed.every(other=>other===null || Math.abs(value-other)>=Math.min(6,gap))) ?? offset;
      }
      geometry[role+'Offset']=offset;
      cache.routes.set('slot:'+geometry.id+':'+role,{side,offset});routeIds.add('slot:'+geometry.id+':'+role);
    });
  }
  const point=(node,side,offset=0)=>{const size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);if(node._layoutSinglePort)offset=0;return {x:node.x+(side==='left'?-size.width/2:side==='right'?size.width/2:offset),y:node.y+(side==='top'?-size.height/2:side==='bottom'?size.height/2:offset)};};
  const endpoint=(geometry,role,node=geometry[role+'Node'])=>geometry[role+'Anchor']
    ? behaviorBoardAnchorPoint(node,geometry[role+'Anchor'],behaviorBoardNodeSize(node,nodeWidth,nodeHeight).width,behaviorBoardNodeSize(node,nodeWidth,nodeHeight).height)
    :point(node,geometry[role+'Port'],geometry[role+'Offset']);
  const stepOut=(p,side,obstacles)=>{
    // A narrow clear corridor may be shorter than the preferred 20px lead.
    // Reserve an outward lead that actually fits instead of putting the
    // router's start point inside the neighbouring node's padded obstacle.
    for(const distance of [20,12,6,1]){
      const point={x:p.x+(side==='left'?-distance:side==='right'?distance:0),y:p.y+(side==='top'?-distance:side==='bottom'?distance:0)};
      if(!behaviorBoardSegmentBlocked(p,point,obstacles))return point;
    }
    return p;
  };
  const add=(geometry,from,fromSide,to,toSide,excluded,perimeterY=null)=>{
    const id=geometry.id+':'+geometry.segments.length,key=JSON.stringify([from,fromSide,to,toSide,...(perimeterY===null?[]:[perimeterY])]);
    const obstacles=boxes.map(box=>excluded.includes(box.id) && nodeBoxes.some(node=>node.id===box.id)
      ? {...box,x:box.x+5,y:box.y+5,width:box.width-10,height:box.height-10}:box);
    const previous=cache.routes.get(id);
    const valid=previous?.key===key && previous.points.length>1 && behaviorBoardRouteDirections(previous.points,fromSide,toSide)
      && (perimeterY===null || previous.points.some(point=>point.y>=perimeterY)) && previous.points.slice(1).every((p,index)=>!behaviorBoardSegmentBlocked(previous.points[index],p,obstacles));
    const obstacleKey=JSON.stringify(obstacles.map(({x,y,width,height})=>[x,y,width,height]));
    const task={id,key,geometry,from,fromSide,to,toSide,obstacles,obstacleKey,perimeterY,review:valid && previous.obstacleKey!==obstacleKey,points:valid?previous.points:null,lanes:[]};
    if(task.points)task.points.slice(1).forEach((p,index)=>{const lane=[task.points[index],p];used.push(lane);task.lanes.push(lane);});
    geometry.segments.push(task);tasks.push(task);routeIds.add(id);
  };
  for(const geometry of cards){
    geometry.segments=[];
    const item=graph.edges.find(row=>row.id===geometry.id),{sourceNode,targetNode,input,output}=geometry;
    if(geometry.sourceBranches)for(const branch of geometry.sourceBranches)
      add(geometry,endpoint(branch,'source'),branch.sourcePort,input,geometry.inputSide,[branch.sourceNode.id]);
    else if(sourceNode)add(geometry,endpoint(geometry,'source'),geometry.sourcePort,input,geometry.inputSide,[sourceNode.id]);
    const routeNodes=[...(item.via || []).map(id=>graph.nodes.find(node=>node.id===id)).filter(Boolean),...(targetNode?[targetNode]:[])];
    let previous=output,previousSide=geometry.outputSide,previousNode=null;
    routeNodes.forEach((node,index)=>{
      const side=index<routeNodes.length-1?'left':geometry.targetPort;
      const perimeterY=item._layoutLoop?Math.max(geometry.y+geometry.height,sourceNode.y+behaviorBoardNodeSize(sourceNode,nodeWidth,nodeHeight).height/2,
        node.y+behaviorBoardNodeSize(node,nodeWidth,nodeHeight).height/2)+24:null;
      add(geometry,previous,previousSide,index===routeNodes.length-1?endpoint(geometry,'target',node):point(node,side),side,[node.id,...(previousNode?[previousNode.id]:[])],perimeterY);
      previous=point(node,'right');previousSide='right';previousNode=node;
    });
  }
  for(const geometry of links){
    geometry.segments=[];
    add(geometry,endpoint(geometry,'source'),geometry.sourcePort,
      endpoint(geometry,'target'),geometry.targetPort,[geometry.sourceNode.id,geometry.targetNode.id]);
  }
  for(const task of tasks){
    if(!task.points || task.review){
      const own=new Set(task.lanes);
      for(let index=used.length-1;index>=0;index--)if(own.has(used[index]))used.splice(index,1);
      const middle=behaviorBoardRoute(stepOut(task.from,task.fromSide,task.obstacles),stepOut(task.to,task.toSide,task.obstacles),task.obstacles,used,
        {start:task.fromSide,end:task.toSide,perimeterY:task.perimeterY});
      const points=middle.length?[task.from,...middle,task.to].filter((p,index,all)=>!index || p.x!==all[index-1].x || p.y!==all[index-1].y):[];
      const clear=points.length && behaviorBoardRouteDirections(points,task.fromSide,task.toSide) && points.slice(1).every((p,index)=>!behaviorBoardSegmentBlocked(points[index],p,task.obstacles));
      if(!task.points || clear && behaviorBoardRouteCost(points)+24<behaviorBoardRouteCost(task.points))task.points=clear?points:[];
      task.points.slice(1).forEach((p,index)=>used.push([task.points[index],p]));
      cache.routes.set(task.id,{key:task.key,points:task.points,obstacleKey:task.obstacleKey});
    }
  }
  if(labelPass<=labelBoxes.length){
    let moved=false;
    for(const geometry of links.filter(item=>item.label)){
      const points=geometry.segments[0]?.points || [];if(!points.length || behaviorBoardLabelAdjacent(geometry.label,points))continue;
      const candidates=[];
      for(let index=1;index<points.length;index++){
        const a=points[index-1],b=points[index],{width,height}=geometry.label,length=Math.abs(a.x-b.x)+Math.abs(a.y-b.y);
        if(a.y===b.y)for(const x of [(a.x+b.x-width)/2,Math.min(a.x,b.x)+8,Math.max(a.x,b.x)-width-8]){
          candidates.push({...geometry.label,x,y:a.y-height-12,length},{...geometry.label,x,y:a.y+12,length});
        }else for(const y of [(a.y+b.y-height)/2,Math.min(a.y,b.y)+8,Math.max(a.y,b.y)-height-8]){
          candidates.push({...geometry.label,x:a.x-width-12,y,length},{...geometry.label,x:a.x+12,y,length});
        }
      }
      const others=[...nodeBoxes,...cards,...links.filter(item=>item!==geometry && item.label).map(item=>item.label)];
      const candidate=candidates.sort((a,b)=>b.length-a.length).find(label=>behaviorBoardLabelAdjacent(label,points)
        && !others.some(box=>behaviorBoardOverlaps(label,box,8))
        && points.slice(1).every((point,index)=>!behaviorBoardSegmentBlocked(points[index],point,[label])));
      if(candidate){const {length,...label}=candidate;const saved=cache.labels.get(geometry.id);cache.labels.set(geometry.id,{...saved,...label});moved=true;}
    }
    if(moved)return behaviorBoardRouteLayout(graph,sizes,cache,nodeWidth,nodeHeight,{labelPass:labelPass+1});
  }
  for(const id of cache.routes.keys())if(!routeIds.has(id))cache.routes.delete(id);
  return [...cards,...links].map(({segments,...geometry})=>({...geometry,blocked:segments.some(task=>!task.points.length),
    ...(geometry.label?{labelAdjacent:behaviorBoardLabelAdjacent(geometry.label,segments[0]?.points || [])}:{}),
    paths:segments.map(task=>behaviorBoardPath(task.points)).filter(Boolean),routePoints:segments.flatMap(task=>task.points)}));
}

/* ELK owns whole-board arrangement only. The synchronous router above owns
 * subsequent presentation edits, so telemetry never becomes a layout input. */
function behaviorBoardSnap(value) { return Math.round(value/20)*20; }
function behaviorBoardCardSize(item,sizes={}) {
  return {width:sizes[item.id]?.width || (item.observation?150:Math.min(520,195+Math.max(0,(item.definition?.steps?.length || 1)-1)*95)),
    height:sizes[item.id]?.height || (item.observation?32:42)};
}
/* Every base machine uses the same topology-driven organization: its most
 * connected state is the hub, paired peers flank it, passive returns sit below
 * and peer-to-peer transitions take the outer perimeter. */
function behaviorBoardCenteredLayout(graph,sizes,nodeWidth,nodeHeight) {
  if(graph.kind!=='base' || !graph.nodes.length || graph._layoutProjection || graph.nodes.some(node=>node._layoutSize))return null;
  const known=new Set(graph.nodes.map(node=>node.id)),relations=[...graph.edges,...(graph.links || [])];
  if(relations.some(item=>item.sources?.length>1 || !known.has(item.source) || !known.has(item.target)))return null;
  const neighbors=new Map(graph.nodes.map(node=>[node.id,new Set()]));
  for(const item of relations)if(item.source!==item.target) {
    neighbors.get(item.source).add(item.target);neighbors.get(item.target).add(item.source);
  }
  const middle=(graph.nodes.length-1)/2;
  const hub=graph.nodes.map((node,index)=>({node,index,degree:neighbors.get(node.id).size}))
    .sort((a,b)=>b.degree-a.degree || Math.abs(a.index-middle)-Math.abs(b.index-middle) || a.index-b.index)[0].node.id;
  const next={...graph,nodes:graph.nodes.map(node=>({...node})),edges:graph.edges.map(item=>({...item})),
    links:(graph.links || []).map(item=>({...item}))};
  const byId=new Map(next.nodes.map(node=>[node.id,node]));
  const leaves=next.nodes.filter(node=>node.id!==hub);
  const passive=leaves.filter(node=>next.edges.some(item=>item.source===hub && item.target===node.id)
    && next.links.some(item=>item.source===node.id && item.target===hub));
  const flanks=leaves.filter(node=>!passive.includes(node)).slice(0,2);
  const lower=[...passive,...leaves.filter(node=>!passive.includes(node) && !flanks.includes(node))];
  const flankingIds=new Set(flanks.map(node=>node.id));
  const horizontal=next.edges.filter(item=>item.source===hub && flankingIds.has(item.target)
    || item.target===hub && flankingIds.has(item.source));
  const maxWidth=Math.max(180,...next.edges.map(item=>behaviorBoardCardSize(item,sizes).width));
  const maxHeight=Math.max(24,...next.edges.map(item=>behaviorBoardCardSize(item,sizes).height));
  const horizontalWidth=Math.max(180,...horizontal.map(item=>behaviorBoardCardSize(item,sizes).width));
  const horizontalHeight=Math.max(24,...horizontal.map(item=>behaviorBoardCardSize(item,sizes).height));
  const spacing=behaviorBoardSnap(Math.max(horizontalWidth,maxWidth*.7)+nodeWidth+100),cx=spacing+120,cy=220;
  Object.assign(byId.get(hub),{x:cx,y:cy});
  flanks.forEach((node,index)=>Object.assign(node,{x:cx+(index?1:-1)*spacing,y:cy}));
  const rowHeight=behaviorBoardSnap(nodeHeight+maxHeight+180);
  lower.forEach((node,index)=>Object.assign(node,{x:cx+[0,-1,1][index%3]*spacing,y:cy+(Math.floor(index/3)+1)*rowHeight}));
  const counts=new Map();
  for(const item of [...next.edges,...next.links]) {
    delete item.position;delete item.sourceAnchor;delete item.targetAnchor;
    const source=byId.get(item.source),target=byId.get(item.target),isLink=next.links.includes(item);
    const size=isLink?{width:0,height:0}:behaviorBoardCardSize(item,sizes);
    const key=item.source+':'+item.target,index=counts.get(key)||0;counts.set(key,index+1);
    const setAnchors=(sourceAnchor,targetAnchor)=>{
      item.sourceAnchor=sourceAnchor;item.targetAnchor=targetAnchor;
      item.sourcePort=behaviorBoardAnchorSide(sourceAnchor);item.targetPort=behaviorBoardAnchorSide(targetAnchor);
    };
    if(item.source===item.target) {
      setAnchors({x:.25,y:0},{x:.75,y:0});item.inputSide='left';item.outputSide='right';
      if(!isLink)item.position={x:source.x-size.width/2,y:source.y-nodeHeight/2-90-size.height-index*(size.height+24)};
    } else if(item.source!==hub && item.target!==hub) {
      // Perimeter relationships belong to their own side of the radial
      // arrangement. Stacking every pair below the graph needlessly stretches
      // a compact triangle into a long column of return paths.
      if(source.y===target.y){
        const rightward=target.x>source.x,lane=(rightward?0:1)+index*2;
        setAnchors({x:.85,y:0},{x:.15,y:0});
        item.inputSide=rightward?'left':'right';item.outputSide=rightward?'right':'left';
        if(!isLink)item.position={x:(source.x+target.x-size.width)/2,
          y:Math.min(source.y,target.y)-nodeHeight/2-90-size.height-lane*(maxHeight+28)};
      }else{
        const down=target.y>source.y,upper=down?source:target,lower=down?target:source;
        const left=upper.x<=lower.x,lowerSide=left?'right':'left';
        const paired=next.edges.some(other=>other.source===item.target && other.target===item.source);
        setAnchors(down?{x:left?.35:.65,y:1}:{x:left?0:1,y:.75},
          down?{x:left?0:1,y:.35}:{x:left?.75:.25,y:1});
        item.inputSide=down?'top':lowerSide;item.outputSide=down?lowerSide:'top';
        const lane=(paired?(down?-1:1)*(maxHeight+24)/2:0)+index*(maxHeight+28);
        if(!isLink)item.position={x:upper.x+(lower.x-upper.x)*.25-size.width/2,
          y:(source.y+target.y-size.height)/2+lane};
      }
    } else if(source.y!==target.y) {
      const down=target.y>source.y,anchorX=down?.36:.74;
      setAnchors({x:anchorX,y:down?1:0},{x:anchorX,y:down?0:1});
      item.inputSide=down?'top':'bottom';item.outputSide=down?'bottom':'top';
      const leaf=source.id===hub?target:source;
      const pairedCard=next.edges.some(other=>other.source===item.target && other.target===item.source);
      const labelX=pairedCard?leaf.x+(down?-1:1)*(maxWidth+24)/2:leaf.x+(anchorX-.5)*nodeWidth;
      if(!isLink)item.position={x:labelX-size.width/2,
        y:(source.y+target.y-size.height)/2+index*(size.height+28)};
    } else {
      const fromHub=item.source===hub,rightward=target.x>source.x;
      const lane=(fromHub?-1:1)*(Math.max(horizontalHeight+14,nodeHeight*.65)/2+index*(size.height+20));
      const boundaryY=Math.max(.12,Math.min(.88,.5+lane/nodeHeight));
      setAnchors({x:rightward?1:0,y:boundaryY},{x:rightward?0:1,y:boundaryY});
      item.inputSide=rightward?'left':'right';item.outputSide=rightward?'right':'left';
      if(!isLink)item.position={x:(source.x+target.x-size.width)/2,y:cy+lane-size.height/2};
    }
  }
  const nodes=next.nodes.map(node=>({x:node.x-nodeWidth/2,y:node.y-nodeHeight/2,width:nodeWidth,height:nodeHeight}));
  const labels=next.edges.map(item=>({...item.position,...behaviorBoardCardSize(item,sizes)}));
  const overlaps=(a,b)=>a.x<b.x+b.width+12 && a.x+a.width+12>b.x && a.y<b.y+b.height+12 && a.y+a.height+12>b.y;
  // Richer topologies may consume the same lane twice. Let ELK reserve the
  // necessary space rather than allowing either a label or a state to overlap.
  if(labels.some((label,index)=>nodes.some(node=>overlaps(label,node)) || labels.slice(0,index).some(other=>overlaps(label,other))))return null;
  const cache={cards:new Map(),routes:new Map()};
  behaviorBoardRouteLayout(next,sizes,cache,nodeWidth,nodeHeight);
  return {graph:next,cache};
}
async function behaviorBoardArrangeLayout(graph,sizes={},nodeWidth=110,nodeHeight=48) {
  const centered=behaviorBoardCenteredLayout(graph,sizes,nodeWidth,nodeHeight);
  if(centered)return centered;
  if(typeof ELK==='undefined')throw new Error('自动布局组件未能加载，请刷新页面后重试。');
  if(!graph.nodes.length && !graph.edges.length)return {graph,cache:{cards:new Map(),routes:new Map()}};
  const next={...graph,nodes:graph.nodes.map(node=>({...node})),edges:graph.edges.map(edge=>({...edge})),
    links:(graph.links || []).map(edge=>({...edge}))};
  const children=[],modelEdges=[],stateModels=new Map(),specs=[],portGroups=new Map();
  const sides={left:'WEST',right:'EAST',top:'NORTH',bottom:'SOUTH'};
  next.nodes.forEach((node,index)=>{
    const model={id:'state_'+index,...behaviorBoardNodeSize(node,nodeWidth,nodeHeight),ports:[],_layoutSinglePort:!!node._layoutSinglePort,
      layoutOptions:{'elk.portConstraints':'FIXED_POS',...(node._layoutPrimary?{'elk.layered.layering.layerConstraint':'FIRST'}:{})}};
    children.push(model);stateModels.set(node.id,model);
  });
  const relations=[...next.edges,...next.links];
  const reciprocal=item=>relations.some(other=>other!==item && (other.sources || [other.source]).includes(item.target) && other.target===item.source);
  const order=new Map(next.nodes.map((node,index)=>[node.id,index]));
  const port=(model,side,slotKey,anchor)=>{
    const result={id:model.id+'_p'+model.ports.length,width:0,height:0,layoutOptions:{'elk.port.side':sides[side]}};
    model.ports.push(result);
    const key=model.id+':'+side;
    if(!portGroups.has(key))portGroups.set(key,[]);
    portGroups.get(key).push({model,side,port:result,slotKey,anchor});return result.id;
  };
  const stateSide=(item,role)=>{
    if(item[role+'Anchor'])return behaviorBoardAnchorSide(item[role+'Anchor']);
    if(item._layoutSharedInput)return role==='source'?'right':'left';
    if(item._layoutLogicalSource)return role==='source'?'right':item._layoutLoop || item._layoutFeedback?'bottom':'left';
    if(item.source===item.target)return 'top';
    // Reciprocal relationships leave the state on separate sides. Feedback
    // paths take the lower corridor rather than retracing their command.
    if(reciprocal(item) && order.get(item.source)>order.get(item.target))return 'bottom';
    return role==='source'?'right':'left';
  };
  next.edges.forEach((item,index)=>{
    const size=behaviorBoardCardSize(item,sizes),reversed=!item._layoutLogicalSource && reciprocal(item) && order.get(item.source)>order.get(item.target);
    delete item.position;delete item.sourcePort;delete item.targetPort;delete item.inputSide;delete item.outputSide;
    const model={id:'event_'+index,...size,ports:[],layoutOptions:{'elk.portConstraints':'FIXED_POS'}};
    children.push(model);
    const inputSide=reversed?'right':'left',outputSide=reversed?'left':'right';
    item.inputSide=inputSide;item.outputSide=outputSide;
    const input=port(model,inputSide),output=port(model,outputSide);
    const sources=item.sources && !item.editing?item.sources:[item.source];
    let segment=0;
    for(const source of sources){
      const state=stateModels.get(source);if(!state)continue;
      const side=sources.length>1?'right':stateSide(item,'source');
      const slotKey=sources.length>1?item.id+':from:'+source:item.id;
      const endpoint=port(state,side,'slot:'+slotKey+':source',source===item.source?item.sourceAnchor:null);
      if(source===item.source)item.sourcePort=side;
      specs.push({id:item.id+':'+segment++,from:state.id,to:model.id});
      modelEdges.push({id:specs[specs.length-1].id,sources:[endpoint],targets:[input],
        layoutOptions:{'elk.layered.priority.direction':reversed?'1':'10'}});
    }
    const route=[...(item.via || []),item.target];let previous=model,previousPort=output;
    route.forEach((target,pathIndex)=>{
      const state=stateModels.get(target);if(!state)return;
      const final=pathIndex===route.length-1,side=final?stateSide(item,'target'):'left';
      if(final)item.targetPort=side;
      const endpoint=port(state,side,final?'slot:'+item.id+':target':null,final?item.targetAnchor:null);
      specs.push({id:item.id+':'+segment++,from:previous.id,to:state.id});
      modelEdges.push({id:specs[specs.length-1].id,sources:[previousPort],targets:[endpoint],
        layoutOptions:{'elk.layered.priority.direction':item._layoutLoop || item._layoutFeedback?'1':reversed?'1':'10'}});
      previous=state;if(!final)previousPort=port(state,'right');
    });
  });
  next.links.forEach(item=>{
    const source=stateModels.get(item.source),target=stateModels.get(item.target);if(!source || !target)return;
    item.sourcePort=stateSide(item,'source');item.targetPort=stateSide(item,'target');
    specs.push({id:item.id+':0',from:source.id,to:target.id});
    modelEdges.push({id:item.id+':0',sources:[port(source,item.sourcePort,'slot:'+item.id+':source',item.sourceAnchor)],
      targets:[port(target,item.targetPort,'slot:'+item.id+':target',item.targetAnchor)],
      ...(item._layoutLabel?{labels:[{id:item._layoutLabel.id,text:' ',width:item._layoutLabel.width,height:item._layoutLabel.height,layoutOptions:{'elk.edgeLabels.placement':'HEAD','elk.edgeLabels.inline':'false'}}]}:{}),
      layoutOptions:{'elk.layered.priority.direction':item._layoutSharedInput?'100':'1'}});
  });
  const cache={cards:new Map(),routes:new Map()};
  for(const group of portGroups.values())group.forEach(({model,side,port:entry,slotKey,anchor},index)=>{
    const vertical=side==='left' || side==='right',limit=vertical?model.height/2-7:model.width/2-13;
    const offset=anchor?(vertical?(anchor.y-.5)*model.height:(anchor.x-.5)*model.width)
      :model._layoutSinglePort?0:(index-(group.length-1)/2)*Math.min(16,limit*2/Math.max(1,group.length-1));
    entry.x=side==='left'?0:side==='right'?model.width:model.width/2+offset;
    entry.y=side==='top'?0:side==='bottom'?model.height:model.height/2+offset;
    if(slotKey)cache.routes.set(slotKey,{side,offset});
  });
  const elk=behaviorBoardArrangeLayout.engine || (behaviorBoardArrangeLayout.engine=new ELK());
  const result=await elk.layout({id:'behavior_board',layoutOptions:{
      'elk.algorithm':'layered','elk.direction':'RIGHT','elk.edgeRouting':'ORTHOGONAL',
      'elk.padding':'[top=60,left=60,bottom=60,right=60]',
      'elk.spacing.nodeNode':'50','elk.spacing.edgeNode':'28','elk.spacing.edgeEdge':'20',
      'elk.layered.spacing.nodeNodeBetweenLayers':'100','elk.layered.spacing.edgeNodeBetweenLayers':'28',
      'elk.layered.spacing.edgeEdgeBetweenLayers':'20','elk.layered.mergeEdges':'false',
      'elk.layered.considerModelOrder.strategy':'NODES_AND_EDGES','elk.randomSeed':'1'
    },children,edges:modelEdges});
  if(result.children.some(child=>![child.x,child.y].every(Number.isFinite)))
    throw new Error('自动布局没有返回有效坐标，请重试。');
  const placed=new Map(result.children.map(child=>[child.id,child]));
  for(const node of next.nodes){const model=placed.get(stateModels.get(node.id).id);
    node.x=behaviorBoardSnap(model.x+model.width/2);node.y=behaviorBoardSnap(model.y+model.height/2);}
  next.edges.forEach((item,index)=>{const model=placed.get('event_'+index);
    // Align the label's connector center with state grid rows so a simple
    // transition stays straight instead of adding a 1px height-offset dogleg.
    item.position={x:behaviorBoardSnap(model.x),y:behaviorBoardSnap(model.y+model.height/2)-model.height/2};});
  // ELK port hints reserve layers; actual automatic sides follow the snapped
  // geometry, using the same rules as dragging and hand-built behavior graphs.
  if(next.kind!=='base')next.edges=next.edges.map(behaviorBoardReleasePorts);
  cache.labels=new Map((result.edges || []).filter(edge=>edge.labels?.[0]).map(edge=>{
    const label=edge.labels[0];return [edge.id.replace(/:0$/,''),{id:label.id,x:label.x,y:label.y,width:label.width,height:label.height}];
  }));
  // Build exactly the same endpoint identities used by incremental dragging.
  // Keep an ELK route when snapping preserves clearance; otherwise the local
  // orthogonal router repairs only that relationship.
  behaviorBoardRouteLayout(next,sizes,cache,nodeWidth,nodeHeight);
  const boxes=[...next.nodes.map(node=>{const size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);return {id:node.id,x:node.x-size.width/2-5,y:node.y-size.height/2-5,width:size.width+10,height:size.height+10};}),
    ...next.edges.map(item=>({id:item.id,...item.position,...behaviorBoardCardSize(item,sizes)})),...cache.labels.values()];
  const sections=new Map((result.edges || []).map(edge=>[edge.id,edge.sections?.[0]]));
  const simplify=points=>points.filter((point,index,all)=>!index || point.x!==all[index-1].x || point.y!==all[index-1].y)
    .filter((point,index,all)=>!index || index===all.length-1 || !((all[index-1].x===point.x && point.x===all[index+1].x) || (all[index-1].y===point.y && point.y===all[index+1].y)));
  for(const spec of specs){
    const section=sections.get(spec.id),saved=cache.routes.get(spec.id);if(!section || !saved)continue;
    const [from,fromSide,to,toSide,perimeterY]=JSON.parse(saved.key);
    const raw=[section.startPoint,...(section.bendPoints || []),section.endPoint].map(point=>({x:point.x,y:point.y}));
    const excluded=[...stateModels.entries()].filter(([,model])=>model.id===spec.from || model.id===spec.to).map(([id])=>id);
    // An ELK endpoint may shift by up to half a grid cell. Add an orthogonal
    // join at the existing corridor rather than introducing a diagonal.
    const first=raw[1] || raw[0],last=raw[raw.length-2] || raw[0];
    const startJoin=fromSide==='left' || fromSide==='right'?{x:first.x,y:from.y}:{x:from.x,y:first.y};
    const endJoin=toSide==='left' || toSide==='right'?{x:last.x,y:to.y}:{x:to.x,y:last.y};
    const horizontal=fromSide==='left' || fromSide==='right';
    const midpoint=horizontal?(from.x+to.x)/2:(from.y+to.y)/2;
    const points=simplify(raw.length===2
      ? horizontal?[from,{x:midpoint,y:from.y},{x:midpoint,y:to.y},to]
        :[from,{x:from.x,y:midpoint},{x:to.x,y:midpoint},to]
      : [from,startJoin,...raw.slice(1,-1),endJoin,to]);
    const obstacles=boxes.map(box=>excluded.includes(box.id)
      ? {...box,x:box.x+5,y:box.y+5,width:box.width-10,height:box.height-10}:box);
    const orthogonal=points.slice(1).every((p,index)=>p.x===points[index].x || p.y===points[index].y);
    const cost=route=>route.slice(1).reduce((sum,p,index)=>sum+Math.abs(p.x-route[index].x)+Math.abs(p.y-route[index].y)+16,0);
    if(orthogonal && behaviorBoardRouteDirections(points,fromSide,toSide) && (perimeterY===undefined || points.some(point=>point.y>=perimeterY))
      && (!saved.points.length || points.length<=saved.points.length && cost(points)<=cost(saved.points)*1.05)
      && points.slice(1).every((p,index)=>!behaviorBoardSegmentBlocked(points[index],p,obstacles)))
      cache.routes.set(spec.id,{key:saved.key,points});
  }
  return {graph:next,cache};
}

/* A board has one visual graph. Presentation-only nodes are projected here,
 * before either arrangement or routing, and never enter executable definitions. */
function behaviorBoardNodeSize(node,nodeWidth=110,nodeHeight=48) {
  return {width:node._layoutSize?.width || nodeWidth,height:node._layoutSize?.height || nodeHeight};
}
function behaviorBoardOrdered(value) {
  return Array.isArray(value)?value.map(behaviorBoardOrdered):value && typeof value==='object'
    ?Object.fromEntries(Object.keys(value).sort().map(key=>[key,behaviorBoardOrdered(value[key])])):value;
}
function behaviorBoardDecisionKey(source,trigger) {
  return `${source}:${JSON.stringify(behaviorBoardOrdered(trigger || null))}`;
}
function behaviorBoardStructureKey(graph) {
  const sorted=rows=>rows.sort((a,b)=>String(a[0]).localeCompare(String(b[0])));
  return JSON.stringify([!!graph.behaviorGraph,graph.kind==='base',
    sorted((graph.nodes || []).map(node=>[node.id,node.field,node.value])),
    sorted((graph.edges || []).map(edge=>[edge.id,edge.source,edge.target,edge.completionTarget,
      edge.via || [],edge.sources?[...edge.sources].sort():null,!!edge.definition,!!edge.readOnly,
      behaviorBoardOrdered(edge.definition?.trigger || null),behaviorBoardOrdered(edge.external_trigger || null)])),
    sorted((graph.links || []).map(edge=>[edge.id,edge.source,edge.target])),
    sorted((graph.materials || []).map(material=>[material.id,material.kind]))]);
}
function behaviorBoardMeasurementKey(graph,sizes={}) {
  return JSON.stringify(Object.keys(sizes).sort().map(id=>[id,sizes[id].width,sizes[id].height]));
}
function behaviorBoardGeometryKey(graph) {
  const sorted=rows=>rows.sort((a,b)=>String(a[0]).localeCompare(String(b[0])));
  const endpoints=edge=>[edge.sourcePort,edge.targetPort,edge.inputSide,edge.outputSide,
    behaviorBoardOrdered(edge.sourceAnchor || null),behaviorBoardOrdered(edge.targetAnchor || null)];
  return JSON.stringify([
    sorted((graph.nodes || []).map(node=>[node.id,node.x,node.y,node._layoutSize?.width,node._layoutSize?.height])),
    sorted((graph.edges || []).map(edge=>[edge.id,edge.position?.x ?? null,edge.position?.y ?? null,...endpoints(edge)])),
    sorted((graph.links || []).map(edge=>[edge.id,...endpoints(edge)])),
    sorted((graph.materials || []).map(material=>[material.id,material.x,material.y]))]);
}
function behaviorBoardOverlaps(a,b,gap=0) {
  return a.x<b.x+b.width+gap && a.x+a.width+gap>b.x && a.y<b.y+b.height+gap && a.y+a.height+gap>b.y;
}
/* The same nearest-free placement rule allocates all newly introduced or
 * conflicting rectangles. Existing clear positions remain constraints. */
function behaviorBoardFreeBox(box,occupied,gap=20) {
  if(!occupied.some(other=>behaviorBoardOverlaps(box,other,gap)))return {...box};
  const candidates=[];
  for(const other of occupied){
    const left=other.x-box.width-gap,right=other.x+other.width+gap;
    const top=other.y-box.height-gap,bottom=other.y+other.height+gap;
    candidates.push({x:left,y:box.y},{x:right,y:box.y},{x:box.x,y:top},{x:box.x,y:bottom},
      {x:left,y:top},{x:right,y:top},{x:left,y:bottom},{x:right,y:bottom});
  }
  candidates.sort((a,b)=>(Math.abs(a.x-box.x)+Math.abs(a.y-box.y))-(Math.abs(b.x-box.x)+Math.abs(b.y-box.y)) || a.y-b.y || a.x-b.x);
  for(const position of candidates){const candidate={...box,...position};
    if(!occupied.some(other=>behaviorBoardOverlaps(candidate,other,gap)))return candidate;}
  return {...box,x:Math.max(box.x,...occupied.map(other=>other.x+other.width))+gap};
}
function behaviorBoardProject(graph,sizes,cache,nodeWidth,nodeHeight) {
  cache.sceneNodes ||= new Map();
  const originalNodes=new Map((graph.nodes || []).map(node=>[node.id,node]));
  const next={...graph,nodes:(graph.nodes || []).map(node=>({...node})),edges:(graph.edges || []).map(edge=>({...edge})),links:(graph.links || []).map(edge=>({...edge}))};
  if(graph.behaviorGraph)for(const edge of graph.edges || []){
    if(!edge.completionTarget || edge.completionTarget===edge.target)continue;
    let id='@execution-return:'+edge.id;
    while(next.links.some(link=>link.id===id) || next.edges.some(row=>row.id===id))id='@'+id;
    next.links.push({id,source:edge.target,target:edge.completionTarget,
      label:'任务完成并确认停稳后返回',executionCompletion:true});
  }
  const primary=graph.entry || [...(graph.nodes || [])].sort((a,b)=>String(a.id).localeCompare(String(b.id))).find(node=>!(graph.edges || []).some(edge=>edge.target===node.id && edge.source!==node.id))?.id || [...(graph.nodes || [])].sort((a,b)=>String(a.id).localeCompare(String(b.id)))[0]?.id;
  const ranks=new Map(primary?[[primary,0]]:[]);
  for(let pass=0;pass<next.nodes.length;pass++)for(const edge of graph.edges || [])
    if(ranks.has(edge.source) && (ranks.get(edge.target) ?? Infinity)>ranks.get(edge.source)+1)ranks.set(edge.target,ranks.get(edge.source)+1);
  if(graph.behaviorGraph)for(const node of next.nodes)node._layoutPrimary=node.id===primary;
  const projectedSizes={...sizes},decisions=[],materials=[];
  const known=new Set([...next.nodes,...next.edges,...next.links].map(item=>item.id));
  const synthetic=prefix=>{let id=prefix;while(known.has(id))id='@'+id;known.add(id);return id;};
  const occupied=next.nodes.map(node=>{const size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);
    return {id:node.id,x:node.x-size.width/2,y:node.y-size.height/2,...size};});
  for(const edge of next.edges){const saved=cache.cards?.get(edge.id),position=edge.position || saved;
    if(position)occupied.push({id:edge.id,x:position.x,y:position.y,...behaviorBoardCardSize(edge,sizes)});}
  for(const material of [...(graph.materials || [])].sort((a,b)=>String(a.id).localeCompare(String(b.id)))){
    const size={width:sizes['material:'+material.id]?.width || 300,height:sizes['material:'+material.id]?.height || 65};
    const id=synthetic('@material:'+material.id);
    const node={id,x:(material.x || 0)+size.width/2,y:(material.y || 0)+size.height/2,_layoutSize:size,_layoutType:'material'};
    next.nodes.push(node);materials.push({id:material.id,nodeId:id,...size});
    occupied.push({id,x:node.x-size.width/2,y:node.y-size.height/2,...size});
  }
  if(graph.behaviorGraph){
    const groups=new Map();
    for(const edge of next.edges.filter(edge=>edge.definition && !edge.readOnly && originalNodes.has(edge.source))){
      const key=behaviorBoardDecisionKey(edge.source,edge.definition.trigger);
      if(!groups.has(key))groups.set(key,[]);groups.get(key).push(edge);
    }
    for(const [key,branches] of [...groups].sort(([a],[b])=>a.localeCompare(b))){
      branches.sort((a,b)=>String(a.id).localeCompare(String(b.id)));
      const source=originalNodes.get(branches[0].source),trigger=branches[0].definition.trigger || null;
      const explicit=(graph.decisions || graph.behaviorDefinition?.graph?.decisions || []).find(item=>behaviorBoardDecisionKey(item.source,item.trigger)===key);
      const originals=branches.map(branch=>(graph.edges || []).find(edge=>edge.id===branch.id));
      const decision={key,source:source.id,trigger,mode:explicit?.mode || (branches.length>1?'conditions':'fixed'),instructions:explicit?.instructions || '',branches:originals,explicit:!!explicit};
      const id=synthetic('@decision:'+key),labelId=synthetic('@event:'+key);
      const size={width:Math.max(68,sizes['decision:'+key]?.width || 68),height:Math.max(68,sizes['decision:'+key]?.height || 68)};
      const branchCenters=branches.map(branch=>{
        const position=branch.position || cache.cards?.get(branch.id),target=originalNodes.get(branch.target);
        return position?{x:position.x+behaviorBoardCardSize(branch,sizes).width/2,y:position.y+behaviorBoardCardSize(branch,sizes).height/2}:target || source;
      });
      const center=branchCenters.reduce((point,next)=>({x:point.x+next.x/branchCenters.length,y:point.y+next.y/branchCenters.length}),{x:0,y:0});
      const right=center.x>=source.x,direction=right?1:-1;
      const saved=cache.sceneNodes.get(id);
      const desired={id,x:saved?saved.x-size.width/2:source.x+direction*(nodeWidth/2+130)-size.width/2,
        y:saved?saved.y-size.height/2:(source.y+center.y)/2-size.height/2,...size};
      const placed=behaviorBoardFreeBox(desired,occupied);occupied.push(placed);
      const inputSide=placed.x+size.width/2>=source.x?'left':'right';
      const node={id,x:placed.x+size.width/2,y:placed.y+size.height/2,_layoutSize:size,_layoutType:'decision',_layoutSinglePort:true,
        _layoutInputSide:inputSide,_layoutOutputSide:inputSide==='left'?'right':'left'};
      next.nodes.push(node);
      const anchored=originals.find(branch=>branch.sourceAnchor) || originals[0];
      next.links.push({id:labelId,source:source.id,target:id,_layoutSharedInput:true,
        sourceAnchor:anchored.sourceAnchor,sourcePort:anchored.sourceAnchor || anchored.manualEndpoints?anchored.sourcePort:undefined});
      for(const branch of branches){
        branch._layoutLogicalSource=branch.source;branch._layoutLogicalTarget=branch.target;
        branch._layoutLoop=branch.source===branch.target;
        branch._layoutFeedback=!branch._layoutLoop && (ranks.get(branch.target) ?? Infinity)<=(ranks.get(branch.source) ?? -1);
        branch.source=id;delete branch.sourceAnchor;delete branch.sourcePort;delete branch.sources;
      }
      decisions.push({key,decision,source,branches:originals,nodeId:id,labelId});
    }
    // Array order is not a spatial relationship. Stable semantic identities
    // give arrangement, ports and fan-out the same order on every entry path.
    next.nodes.sort((a,b)=>String(a.id).localeCompare(String(b.id)));
    next.edges.sort((a,b)=>String(a.id).localeCompare(String(b.id)));
    next.links.sort((a,b)=>String(a.id).localeCompare(String(b.id)));
  }
  if(decisions.length || materials.length)next._layoutProjection=true;
  return {graph:next,sizes:projectedSizes,decisions,materials};
}
function behaviorBoardSceneResult(original,projection,geometries,cache,nodeWidth,nodeHeight) {
  const byGeometry=new Map(geometries.map(item=>[item.id,item])),byNode=new Map(projection.graph.nodes.map(node=>[node.id,node]));
  const syntheticIds=new Set(projection.decisions.map(group=>group.nodeId));
  for(const id of cache.sceneNodes.keys())if(!syntheticIds.has(id))cache.sceneNodes.delete(id);
  const decisions=projection.decisions.map(group=>{
    const node=byNode.get(group.nodeId),input=byGeometry.get(group.labelId),size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);
    cache.sceneNodes.set(group.nodeId,{x:node.x,y:node.y});
    // Persisted layout belongs to the logical state/action relationship. The
    // decision's output side is only a port in the projected visual graph.
    for(const branch of group.branches){const placement=cache.cards.get(branch.id);
      if(placement && input)placement.sourcePort=input.sourcePort;}
    return {...group,x:node.x,y:node.y,...size,right:node.x>=group.source.x,
      paths:input?.paths || [],routePoints:input?.routePoints || [],blocked:!!input?.blocked};
  });
  const hidden=new Set(projection.decisions.map(group=>group.labelId));
  const regular=geometries.filter(item=>!hidden.has(item.id));
  const boxes=[...projection.graph.nodes.map(node=>{const size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight);return {id:node.id,type:node._layoutType || 'state',x:node.x-size.width/2,y:node.y-size.height/2,...size};}),
    ...geometries.filter(item=>!item.isLink).map(item=>({id:item.id,type:'action',x:item.x,y:item.y,width:item.width,height:item.height})),
    ...geometries.filter(item=>item.label).map(item=>({...item.label,type:'event'}))];
  const materials=projection.materials.map(material=>{const node=byNode.get(material.nodeId);return {...material,x:node.x-material.width/2,y:node.y-material.height/2};});
  const all=[...boxes,...geometries.flatMap(item=>item.routePoints.map(point=>({...point,width:0,height:0})))];
  const left=all.length?Math.min(...all.map(box=>box.x))-18:0,top=all.length?Math.min(...all.map(box=>box.y))-18:0;
  const bounds=all.length?{x:left,y:top,width:Math.max(...all.map(box=>box.x+box.width))-left+18,height:Math.max(...all.map(box=>box.y+box.height))-top+18}:{x:0,y:0,width:800,height:300};
  const hasBlockedRoutes=geometries.some(item=>item.blocked);
  const hasDetachedLabels=geometries.some(item=>item.label && !item.labelAdjacent);
  const scene={geometries:regular,decisions,materials,boxes,bounds,hasBlockedRoutes,hasDetachedLabels,
    needsArrangement:hasBlockedRoutes || hasDetachedLabels || boxes.some((box,index)=>boxes.slice(index+1).some(other=>behaviorBoardOverlaps(box,other)))};
  cache.scene=scene;return scene;
}
/* Parallel device regions share a canvas, but never influence one another's
 * node placement, action lanes or routing. User-authored graphs keep their
 * existing single-graph layout. */
function behaviorBoardRegionGraphs(graph) {
  if(graph.kind!=='base' || (graph.regions || []).length<2)return [];
  return graph.regions.map(region=>{
    const nodes=(graph.nodes || []).filter(node=>node.field===region.state_field),ids=new Set(nodes.map(node=>node.id));
    return {region,graph:{...graph,regions:undefined,nodes,
      edges:(graph.edges || []).filter(edge=>ids.has(edge.source) && ids.has(edge.target)),
      links:(graph.links || []).filter(edge=>ids.has(edge.source) && ids.has(edge.target)),materials:[]}};
  }).filter(item=>item.graph.nodes.length);
}
function behaviorBoardRegionCache(cache,id) {
  cache.regionCaches ||= new Map();
  if(!cache.regionCaches.has(id))cache.regionCaches.set(id,{cards:new Map(),routes:new Map(),sceneNodes:new Map()});
  const region=cache.regionCaches.get(id);region.suspendRouting=cache.suspendRouting;return region;
}
function behaviorBoardSceneLayout(graph,sizes={},cache={},nodeWidth=110,nodeHeight=48) {
  const regions=behaviorBoardRegionGraphs(graph);
  if(regions.length){
    const scenes=regions.map(({region,graph})=>({region,scene:behaviorBoardSceneLayout(graph,sizes,
      behaviorBoardRegionCache(cache,region.id),nodeWidth,nodeHeight)}));
    cache.cards=new Map(scenes.flatMap(({region})=>[...cache.regionCaches.get(region.id).cards]));
    cache.routes=new Map(scenes.flatMap(({region})=>[...cache.regionCaches.get(region.id).routes]));
    const left=Math.min(...scenes.map(({scene})=>scene.bounds.x)),top=Math.min(...scenes.map(({scene})=>scene.bounds.y))-36;
    const scene={geometries:scenes.flatMap(({scene})=>scene.geometries),decisions:[],materials:[],
      boxes:scenes.flatMap(({scene})=>scene.boxes),
      bounds:{x:left,y:top,width:Math.max(...scenes.map(({scene})=>scene.bounds.x+scene.bounds.width))-left,
        height:Math.max(...scenes.map(({scene})=>scene.bounds.y+scene.bounds.height))-top},
      regions:scenes.map(({region,scene})=>({...region,x:scene.bounds.x,y:scene.bounds.y-32})),
      hasBlockedRoutes:scenes.some(({scene})=>scene.hasBlockedRoutes),
      hasDetachedLabels:scenes.some(({scene})=>scene.hasDetachedLabels),
      needsArrangement:scenes.some(({scene},index)=>scene.needsArrangement
        || scenes.slice(index+1).some(other=>behaviorBoardOverlaps(scene.bounds,other.scene.bounds,70)))};
    cache.scene=scene;return scene;
  }
  const projection=behaviorBoardProject(graph,sizes,cache,nodeWidth,nodeHeight);
  const geometries=behaviorBoardRouteLayout(projection.graph,projection.sizes,cache,nodeWidth,nodeHeight);
  return behaviorBoardSceneResult(graph,projection,geometries,cache,nodeWidth,nodeHeight);
}
function behaviorBoardLayout(graph,sizes={},cache={},nodeWidth=110,nodeHeight=48) {
  return behaviorBoardSceneLayout(graph,sizes,cache,nodeWidth,nodeHeight).geometries;
}
async function behaviorBoardAutoLayout(graph,sizes={},nodeWidth=110,nodeHeight=48,{cache:previousCache,preservePositions=false}={}) {
  const regions=behaviorBoardRegionGraphs(graph);
  if(regions.length){
    const cache=previousCache || {cards:new Map(),routes:new Map()},placed=[];
    let bottom=null;
    for(const {region,graph:part} of regions){
      const result=await behaviorBoardAutoLayout(part,sizes,nodeWidth,nodeHeight,
        {cache:behaviorBoardRegionCache(cache,region.id),preservePositions});
      let scene=behaviorBoardSceneLayout(result.graph,sizes,result.cache,nodeWidth,nodeHeight);
      const dy=bottom===null?0:Math.max(0,bottom+150-scene.bounds.y);
      if(dy){
        result.graph.nodes.forEach(node=>node.y+=dy);
        result.graph.edges.forEach(edge=>{if(edge.position)edge.position={...edge.position,y:edge.position.y+dy};});
        result.cache.cards=new Map([...result.cache.cards].map(([id,value])=>[id,{...value,y:value.y+dy}]));
        result.cache.routes=new Map();
        scene=behaviorBoardSceneLayout(result.graph,sizes,result.cache,nodeWidth,nodeHeight);
      }
      cache.regionCaches.set(region.id,result.cache);bottom=scene.bounds.y+scene.bounds.height;
      placed.push(result.graph);
    }
    const source={...graph,nodes:placed.flatMap(part=>part.nodes),edges:placed.flatMap(part=>part.edges),
      links:placed.flatMap(part=>part.links || [])};
    cache.suspendRouting=false;
    behaviorBoardSceneLayout(source,sizes,cache,nodeWidth,nodeHeight);
    return {graph:source,cache};
  }
  const source={...graph,nodes:(graph.nodes || []).map(node=>({...node})),edges:(graph.edges || []).map(edge=>({...edge})),
    links:(graph.links || []).map(edge=>({...edge})),materials:(graph.materials || []).map(material=>({...material}))};
  if(preservePositions){
    const cache=previousCache || {cards:new Map(),routes:new Map()},occupied=[];
    const retain=(box)=>{const placed=behaviorBoardFreeBox(box,occupied);occupied.push(placed);return placed;};
    for(const node of source.nodes){const size=behaviorBoardNodeSize(node,nodeWidth,nodeHeight),placed=retain({x:node.x-size.width/2,y:node.y-size.height/2,...size});node.x=placed.x+size.width/2;node.y=placed.y+size.height/2;}
    for(const edge of source.edges){const saved=edge.position || cache.cards?.get(edge.id);if(!saved)continue;
      const placed=retain({x:saved.x,y:saved.y,...behaviorBoardCardSize(edge,sizes)});edge.position={x:placed.x,y:placed.y};}
    for(const material of source.materials){const size={width:sizes['material:'+material.id]?.width || 300,height:sizes['material:'+material.id]?.height || 65};
      const placed=retain({x:material.x,y:material.y,...size});material.x=placed.x;material.y=placed.y;}
    cache.suspendRouting=false;
    const scene=behaviorBoardSceneLayout(source,sizes,cache,nodeWidth,nodeHeight);
    for(const edge of source.edges){const placement=scene.geometries.find(item=>item.id===edge.id);if(placement)edge.position={x:placement.x,y:placement.y};}
    // Retained positions are a preference. If they cannot accommodate a
    // complete route, reserve space with the same whole-scene ELK model once.
    if(scene.needsArrangement)return behaviorBoardAutoLayout(source,sizes,nodeWidth,nodeHeight);
    return {graph:source,cache};
  }
  const cache={cards:new Map(),routes:new Map(),sceneNodes:new Map()};
  const projection=behaviorBoardProject(source,sizes,cache,nodeWidth,nodeHeight);
  if(behaviorBoardAutoLayout.engine)behaviorBoardArrangeLayout.engine=behaviorBoardAutoLayout.engine;
  const arranged=await behaviorBoardArrangeLayout(projection.graph,projection.sizes,nodeWidth,nodeHeight);
  behaviorBoardAutoLayout.engine=behaviorBoardArrangeLayout.engine;
  const placedNodes=new Map(arranged.graph.nodes.map(node=>[node.id,node])),placedEdges=new Map(arranged.graph.edges.map(edge=>[edge.id,edge]));
  for(const node of source.nodes){const placed=placedNodes.get(node.id);node.x=placed.x;node.y=placed.y;}
  for(const edge of source.edges){const placed=placedEdges.get(edge.id);for(const key of ['position','inputSide','outputSide','targetPort']){
      if(placed[key]!==undefined)edge[key]=placed[key];else delete edge[key];}
    if(!projection.decisions.some(group=>group.branches.some(branch=>branch.id===edge.id))){
      for(const key of ['sourcePort','sourceAnchor','targetAnchor'])if(placed[key]!==undefined)edge[key]=placed[key];
    }
  }
  for(const material of projection.materials){const placed=placedNodes.get(material.nodeId),original=source.materials.find(item=>item.id===material.id);
    original.x=placed.x-material.width/2;original.y=placed.y-material.height/2;}
  arranged.cache.sceneNodes=new Map(projection.decisions.map(group=>{const node=placedNodes.get(group.nodeId);return [group.nodeId,{x:node.x,y:node.y}];}));
  const scene=behaviorBoardSceneLayout(source,sizes,arranged.cache,nodeWidth,nodeHeight);
  if(scene.needsArrangement)throw new Error('画布空间不足以完整连接所有节点，请调整节点后重试。');
  return {graph:source,cache:arranged.cache};
}
