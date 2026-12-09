/* Presentation-only regression: no API, model, runtime data or device calls. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const workspace=fs.readFileSync('app/src/components/BehaviorWorkspace.jsx','utf8');
const code=fs.readFileSync('app/src/utils/behaviorLayout.js','utf8')+'\n'+workspace.slice(
  workspace.indexOf('function behaviorBoardUpdateDefinition'),workspace.indexOf('/* One behavior editor'));
const context=vm.createContext({});vm.runInContext(code,context);
// ELK uses realm-local Array checks; instantiate its graph adapter in Node's
// realm rather than passing graph objects across a VM boundary.
const autoEngine=new Function('ELK',code+';return {auto:behaviorBoardAutoLayout,layout:behaviorBoardLayout,scene:behaviorBoardSceneLayout,structureKey:behaviorBoardStructureKey,measurementKey:behaviorBoardMeasurementKey,geometryKey:behaviorBoardGeometryKey};')(require('../app/vendor/elk.bundled.js'));
const layout=(graph,sizes,cache)=>context.behaviorBoardLayout(graph,sizes,cache);
const clone=value=>JSON.parse(JSON.stringify(value));
const graph={nodes:[{id:'a',x:200,y:200},{id:'b',x:650,y:200},{id:'c',x:650,y:550},{id:'d',x:1050,y:550}],
  edges:[{id:'ab',source:'a',target:'b'},{id:'ba',source:'b',target:'a'},
    {id:'aa',source:'a',target:'a'},{id:'cd',source:'c',target:'d',observation:true}]};
const sizes=Object.fromEntries(graph.edges.map(edge=>[edge.id,{width:edge.observation?130:240,height:edge.observation?30:42}]));
const cache={},first=layout(graph,sizes,cache);
assert(first.every(edge=>!edge.blocked && edge.paths.length===2),'Every initial transition has input and output connections');
assert(!first.some((box,index)=>first.slice(index+1).some(other=>box.x<other.x+other.width && box.x+box.width>other.x && box.y<other.y+other.height && box.y+box.height>other.y)),
  'The first measured layout separates event labels');
assert.equal(new Set(first.filter(edge=>['ab','aa'].includes(edge.id)).map(edge=>`${edge.sourcePort}:${edge.sourceOffset}`)).size,2,
  'Connections sharing a state use separate endpoints');
const moved=clone(graph);moved.nodes.find(node=>node.id==='a').x-=15;
const after=layout(moved,sizes,cache);
for(const before of first){const next=after.find(edge=>edge.id===before.id);
  assert.deepEqual([next.x,next.y],[before.x,before.y],'Dragging a state must not move any event label');}
assert.deepEqual(clone(after.find(edge=>edge.id==='cd').paths),clone(first.find(edge=>edge.id==='cd').paths),
  'Unrelated routes remain byte-for-byte stable after another state moves');
assert.notDeepEqual(clone(after.find(edge=>edge.id==='ab').paths),clone(first.find(edge=>edge.id==='ab').paths),
  'A connection still follows its moved endpoint');
const resized=layout(moved,{...sizes,ab:{width:260,height:60}},cache);
for(const before of after){const next=resized.find(edge=>edge.id===before.id);
  assert.deepEqual([next.x,next.y],[before.x,before.y],'Changing an action parameter must not rearrange event labels');}
const requested=clone(moved);requested.edges[0].position={x:-300,y:700};
assert.deepEqual(clone(layout(requested,sizes,cache)[0]).x,-300,'Manual positions override cached placement');
const boxes=[{x:30,y:-20,width:40,height:40}],start={x:0,y:0},end={x:100,y:0};
const detour=context.behaviorBoardRoute(start,end,boxes);
assert(detour.length>2,'The route detours around an intervening card');
assert(detour.slice(1).every((point,index)=>!context.behaviorBoardSegmentBlocked(detour[index],point,boxes)),
  'Every segment remains outside unrelated cards');
assert.equal(context.behaviorBoardRoute({x:40,y:0},end,boxes).length,0,
  'An obstructed endpoint never falls back to a line through another card');
const oldLane=[[{x:0,y:0},{x:100,y:0}]];
const alternative=context.behaviorBoardRoute(start,end,[],oldLane);
assert(alternative.some(point=>point.y!==0),'Parallel paths get a separate lane instead of complete overlap');
for(const vertical of [false,true]){
  const point=(along,across)=>vertical?{x:across,y:along}:{x:along,y:across};
  const used=[[point(0,0),point(200,0)]],near=context.behaviorBoardRoute(point(20,1),point(180,1),[],used);
  assert(near.some(point=>Math.abs(vertical?point.x:point.y)>=12),
    'Almost coincident horizontal and vertical relationships prefer distinct readable lanes');
  assert(near.slice(1).every((point,index)=>point.x===near[index].x || point.y===near[index].y),
    'Lane separation retains orthogonal routes');
  const clear=context.behaviorBoardRoute(point(20,12),point(180,12),[],used);
  assert(clear.every(point=>(vertical?point.x:point.y)===12),'An already separated lane keeps its straight route');
}
const narrowBoxes=[{x:-10,y:-20,width:220,height:20},{x:-10,y:8,width:220,height:20}];
const narrowParallel=context.behaviorBoardRoute({x:20,y:4},{x:180,y:4},narrowBoxes,[[{x:0,y:1},{x:200,y:1}]]);
assert(narrowParallel.length>1 && narrowParallel.slice(1).every((point,index)=>!context.behaviorBoardSegmentBlocked(narrowParallel[index],point,narrowBoxes)),
  'Parallel clearance is a preference, never an obstacle that blocks a narrow valid connection');
const restored=layout(graph,sizes,{});
assert.deepEqual(clone(restored.map(({id,x,y})=>({id,x,y}))),clone(first.map(({id,x,y})=>({id,x,y}))),
  'Fresh layouts are deterministic across navigation');
console.log('PASS: stable measured labels and unrelated routes, independent ports, manual placement, resize stability, obstacle detours and separate lanes.');

const B=require('../app/src/utils/behaviorDraft.js');
const card={state_machine:{primary_region:'body',regions:[{id:'body',state_field:'body_state',
  states:['standing','moving','sitting','lying'],views:{},transitions:[]}]}};
const catalog={transitions:[
  {id:'move',src:'standing',dst:'moving',completion_state:'standing',action:'MOVE',state_field:'body_state'},
  {id:'sit',src:'standing',dst:'sitting',action:'Sit',state_field:'body_state'},
  {id:'lie',src:'standing',dst:'lying',action:'StandDown',state_field:'body_state'}]};
let serial=0;
const tools={B,card,catalog,uid:prefix=>`${prefix}_${++serial}`};
const move=B.definitionFor([B.stepFor(catalog.transitions[0],{distance_m:1,speed:.2})]);
const base={kind:'base',dirty:false,materials:[],nodes:[
  {id:'standing',field:'body_state',value:'standing',x:100,y:200},
  {id:'moving',field:'body_state',value:'moving',x:500,y:200},
  {id:'sitting',field:'body_state',value:'sitting',x:500,y:500}],
  edges:[{id:'movement',source:'standing',target:'moving',via:[],definition:move,controlTransition:{action:'MOVE'}},
    {id:'neighbour',source:'standing',target:'sitting',definition:B.definitionFor([B.stepFor(catalog.transitions[1])])}],
  links:[{id:'stationary',source:'moving',target:'standing',label:'设备确认停稳',readOnly:true}]};
const changed=B.copy(move);changed.steps[0].defaults.distance_m=2;
assert.equal(context.behaviorBoardUpdateDefinition(base,'movement',changed,tools),base,
  'The definition editor cannot rewrite the Card-derived base topology');
const saved={...base,kind:'saved',edges:[{...base.edges[0],id:'saved_edge',target:'standing',teaching_id:'existing'}]};
const savedEdit=context.behaviorBoardUpdateDefinition(saved,'saved_edge',changed,tools);
assert.equal(savedEdit.edges[0].id,'saved_edge');
assert.equal(savedEdit.edges[0].teaching_id,'existing');
assert.deepEqual(clone(savedEdit.nodes),clone(saved.nodes),'Editing an opened teaching preserves existing state objects and positions');
assert.equal(savedEdit.edges[0].definition.steps[0].defaults.distance_m,2);
const triggered=B.copy(changed);triggered.trigger={event_id:'vision.target_presence',where:{target:'红杯子',detected:true}};
const withEvent=context.behaviorBoardUpdateDefinition(savedEdit,'saved_edge',triggered,tools);
assert.deepEqual(clone(withEvent.nodes),clone(savedEdit.nodes),'Changing a behavior event preserves existing states and positions');
assert.deepEqual(clone(withEvent.edges[0].definition.trigger),triggered.trigger);
const appended=B.copy(triggered);appended.steps.push(B.stepFor(catalog.transitions[1]));
const extended=context.behaviorBoardUpdateDefinition(withEvent,'saved_edge',appended,tools);
assert.equal(extended.edges[0].target,'sitting','An independent behavior follows its new final state');
assert.equal(extended.nodes.length,saved.nodes.length,'Independent edits reuse compatible existing states');
const linkCache={},linkLayout=layout(base,{},linkCache),returnLine=linkLayout.find(edge=>edge.id==='stationary');
assert(returnLine?.isLink && returnLine.paths.length===1,'A passive state return has one direct connection');
assert.equal(returnLine.width,0,'Passive state returns have no event card');
assert(!linkCache.cards.has('stationary'),'Feedback never reserves an editable or measured event card');
console.log('PASS: protected base topology, independent behavior parameter/event/step edits, and passive returns without cards.');

const reversed={nodes:[{id:'left',x:100,y:200},{id:'right',x:700,y:200}],
  edges:[{id:'reverse',source:'right',target:'left',position:{x:300,y:300}}]};
const reversedSizes={reverse:{width:200,height:42}},reversedCache={};
const rightInput=layout(reversed,reversedSizes,reversedCache)[0];
assert.equal(rightInput.inputSide,'right','A right-to-left relationship enters the near right card port');
assert.equal(rightInput.outputSide,'left','The same relationship exits from the left port');
assert.equal(rightInput.blocked,false);
assert.equal(rightInput.paths.length,2);
assert.deepEqual(clone(reversedCache.routes.get('reverse:0').points.at(-1)),clone(rightInput.input),
  'The first arrow ends at the logical input even when that port is on the right');
assert.deepEqual(clone(reversedCache.routes.get('reverse:1').points[0]),clone(rightInput.output),
  'The outgoing arrow begins at the logical output even when it is on the left');
const totalLength=cache=>['reverse:0','reverse:1'].reduce((sum,id)=>{
  const points=cache.routes.get(id).points;
  return sum+points.slice(1).reduce((length,p,index)=>length+Math.abs(p.x-points[index].x)+Math.abs(p.y-points[index].y),0);
},0);
const forcedCache={};layout({...reversed,edges:[{...reversed.edges[0],inputSide:'left',outputSide:'right'}]},reversedSizes,forcedCache);
assert(totalLength(reversedCache)<totalLength(forcedCache),'The selected reversed ports avoid the old unnecessary detour');
const swapped=clone(reversed);swapped.nodes.reverse();swapped.nodes.find(node=>node.id==='left').x=900;
const stableSides=layout(swapped,reversedSizes,reversedCache)[0];
assert.equal(stableSides.outputSide,'top','Dragging a state releases the old left output for a nearer side');
assert.deepEqual(clone(reversedCache.routes.get('reverse:0').points.at(-1)),clone(stableSides.input),
  'Changing physical sides preserves the logical input role');
const reorganized=layout(swapped,reversedSizes,{})[0];
assert.deepEqual([reorganized.inputSide,reorganized.outputSide],[stableSides.inputSide,stableSides.outputSide],
  'Dragged and fresh automatic geometry select the same nearby ports');
const reopened=layout({...swapped,edges:[{...swapped.edges[0],inputSide:'right',outputSide:'left'}]},reversedSizes,{})[0];
assert.equal(reopened.inputSide,'right','Saved card-side preferences take precedence when reopening');
assert.equal(reopened.outputSide,'left');
const incoming=context.behaviorBoardEventConnection({id:'event',source:'old_source',target:'old_target'},
  {id:'new_source',side:'top'},{role:'input',side:'right'});
assert.equal(incoming.source,'new_source','The input role sets source independently of physical side');
assert.equal(incoming.target,'old_target');assert.equal(incoming.sourcePort,'top');
assert.equal(incoming.inputSide,'right');assert.equal(incoming.outputSide,'left');
const outgoing=context.behaviorBoardEventConnection(incoming,{id:'new_target',side:'bottom'},{role:'output',side:'left'});
assert.equal(outgoing.source,'new_source');assert.equal(outgoing.target,'new_target');assert.equal(outgoing.targetPort,'bottom');
assert.equal(context.behaviorBoardEventConnection(incoming,{id:'bad',side:'left'},{side:'left'}),null,
  'A physical side alone cannot reverse the logical source and target');
console.log('PASS: shorter right-in/left-out routes, directional arrow endpoints, cached/restored sides and role-based connections.');

const straightGraph={kind:'draft',nodes:[{id:'start',x:100,y:200},{id:'end',x:700,y:200}],
  edges:[{id:'straight',source:'start',target:'end'}]};
const straightCache={},straightSize={straight:{width:200,height:42}};
const straight=layout(straightGraph,straightSize,straightCache)[0];
assert(straight.routePoints.every(point=>point.y===200),
  'A newly connected horizontal state pair puts its action and both arrows on the state row');
const verticalGraph={...straightGraph,nodes:[{id:'start',x:100,y:100},{id:'end',x:100,y:600}]};
const vertical=layout(verticalGraph,straightSize,{})[0];
assert.equal(vertical.inputSide,'top');assert.equal(vertical.outputSide,'bottom');
assert(vertical.routePoints.every(point=>point.x===100),'Vertical state pairs use vertical action ports without side detours');
const hint={...straightGraph.edges[0],sourcePort:'right',targetPort:'left',inputSide:'left',outputSide:'right',position:{x:300,y:179}};
const released=context.behaviorBoardReleasePorts(hint);
assert.equal(released.sourcePort,undefined);assert.equal(released.inputSide,undefined);
assert.deepEqual(clone(hint.position),clone(released.position),'Releasing automatic port hints never moves an action');
const manual={...hint,sourceAnchor:{x:.25,y:0},manualEndpoints:true};
assert.equal(context.behaviorBoardReleasePorts(manual),manual,'Hand-selected perimeter attachments and action sides remain fixed');
const returned=layout({...straightGraph,edges:[released],nodes:verticalGraph.nodes},straightSize,straightCache)[0];
assert.equal(returned.outputSide,'bottom','A previously horizontal action can rotate its automatic output after dragging');
const obstacleGraph={...straightGraph,nodes:[...straightGraph.nodes,{id:'obstacle',x:250,y:200}],
  edges:[{...hint,position:{x:400,y:179}}]};
const obstacleCache={};layout(obstacleGraph,straightSize,obstacleCache);
assert(obstacleCache.routes.get('straight:0').points.some(point=>point.y!==200));
const cleared={...obstacleGraph,nodes:obstacleGraph.nodes.map(node=>node.id==='obstacle'?{...node,y:700}:node)};
layout(cleared,straightSize,obstacleCache);
assert(obstacleCache.routes.get('straight:0').points.every(point=>point.y===200),
  'Moving an obstacle away shortens an old detour even when neither endpoint changed');
const layoutGraph={nodes:[{id:'a',field:'phase',value:'waiting',x:0,y:0},{id:'b',field:'phase',value:'done',x:0,y:0}],
  edges:[{id:'next',source:'a',target:'b'}]};
const completeLayout={nodes:clone(layoutGraph.nodes),edges:[{id:'next',position:{x:200,y:200}}]};
assert(context.behaviorBoardHasLayout(layoutGraph,completeLayout));
assert(!context.behaviorBoardHasLayout({...layoutGraph,nodes:[...layoutGraph.nodes,{id:'c',field:'phase',value:'new'}]},completeLayout),
  'A natural-language revision adding states cannot reuse a partial previous layout');
assert(!context.behaviorBoardHasLayout({...layoutGraph,edges:[...layoutGraph.edges,{id:'branch',source:'a',target:'b'}]},completeLayout),
  'A natural-language revision adding transitions reserves space for the new action cards');
console.log('PASS: straight new transitions, vertical ports, released automatic hints, preserved manual anchors, shortened old detours and complete-layout detection.');

const shared={nodes:[{id:'off',field:'ism',value:'OFF',x:900,y:110},{id:'on',field:'ism',value:'ON',x:900,y:310},{id:'blink',field:'ism',value:'BLINKING',x:900,y:510}],
  edges:[{id:'steady',sources:['off','on','blink'],source:'off',target:'on',position:{x:160,y:288},inputSide:'left',outputSide:'right',targetPort:'left'}]};
const sharedLayout=layout(shared,{steady:{width:550,height:42}},{});
assert.equal(sharedLayout[0].sourceBranches.length,3);
assert.equal(sharedLayout[0].paths.length,4,'One grouped action retains all three incoming paths and its true output.');
assert(!sharedLayout[0].blocked,'Grouped sources must have complete routes.');
const sharedEdit=context.behaviorBoardUpdateDefinition({...shared,kind:'base',materials:[]},'steady',
  {steps:[{transition_ids:['on_steady']}]},{B:{copy:clone,stepEdges:()=>[{state_field:'ism',src:'ON'}],stepEnd:()=>({field:'ism',value:'ON'})},
  catalog:{},card:{},uid:()=>{throw new Error('No invented nodes');}});
assert.equal(sharedEdit.edges[0].source,'off');
assert.deepEqual(clone(sharedEdit.edges[0].sources),['off','on','blink'],
  'Base controls keep all Card-declared source alternatives');


(async()=>{
  const plain=context.behaviorBoardRoute({x:0,y:0},{x:100,y:0},[]);
  assert(plain.every(point=>point.y===0),'An unobstructed ordinary transition takes the direct line');
  const input={kind:'base',dirty:false,materials:[],nodes:[
    {id:'start',x:0,y:0},{id:'end',x:0,y:0},{id:'branch',x:0,y:0}],edges:[
    {id:'forward',source:'start',target:'end'},
    {id:'reverse',source:'end',target:'start'},
    {id:'parallel',source:'start',target:'end'},
    {id:'branching',source:'start',target:'branch'},
    {id:'loop',source:'start',target:'start'}],links:[]};
  const measured=Object.fromEntries(input.edges.map(edge=>[edge.id,{width:180,height:42}]));
  const original=clone(input),arranged=await autoEngine.auto(input,measured);
  assert.deepEqual(input,original,'ELK arrangement does not mutate the editable graph');
  assert.deepEqual(clone(arranged.graph.nodes.map(node=>node.id)),input.nodes.map(node=>node.id));
  assert.deepEqual(clone(arranged.graph.edges.map(edge=>[edge.id,edge.source,edge.target])),
    input.edges.map(edge=>[edge.id,edge.source,edge.target]),'Arrangement preserves logical transitions');
  assert(arranged.graph.nodes.every(node=>node.x%20===0 && node.y%20===0),'ELK state centers align to the 20px grid');
  const routes=autoEngine.layout(arranged.graph,measured,arranged.cache);
  assert(routes.every(edge=>!edge.blocked && edge.paths.length===2),'Every arranged transition has complete input/output routes');
  const boxes=[...arranged.graph.nodes.map(node=>({id:node.id,x:node.x-55,y:node.y-24,width:110,height:48})),...routes];
  const intersects=(a,b)=>a.x<b.x+b.width && a.x+a.width>b.x && a.y<b.y+b.height && a.y+a.height>b.y;
  for(let index=0;index<boxes.length;index++)for(const other of boxes.slice(index+1))
    assert(!intersects(boxes[index],other),`Arrangement reserves node and label space: ${boxes[index].id}/${other.id}`);
  const byId=Object.fromEntries(routes.map(edge=>[edge.id,edge]));
  assert.notDeepEqual([byId.forward.sourcePort,byId.forward.sourceOffset],
    [byId.reverse.targetPort,byId.reverse.targetOffset],
    'Reciprocal transitions use distinct connection points at their shared endpoint');
  const siblings=routes.filter(edge=>['forward','parallel','branching'].includes(edge.id));
  assert.equal(new Set(siblings.map(edge=>JSON.stringify(edge.paths))).size,siblings.length,
    'Multiple outgoing transitions remain visually distinct even when sharing a state port');
  assert.equal(new Set(siblings.map(edge=>edge.x+':'+edge.y)).size,siblings.length,'Outgoing labels occupy distinct layers');
  const loop=byId.loop,node=arranged.graph.nodes.find(node=>node.id==='start');
  assert.notEqual(loop.sourcePort+':'+loop.sourceOffset,loop.targetPort+':'+loop.targetOffset,'A self loop has separate entry and exit slots');
  for(const key of ['loop:0','loop:1']){const points=arranged.cache.routes.get(key).points;
    assert(points.slice(1).every((point,index)=>!context.behaviorBoardSegmentBlocked(points[index],point,[{x:node.x-55,y:node.y-24,width:110,height:48}])),
      'Self-loop paths stay outside the state interior');}
  assert(loop.routePoints.some(point=>point.x<node.x-55 || point.x>node.x+55 || point.y<node.y-24 || point.y>node.y+24),
    'The self loop returns around the outside of its state');
  for(const [id,row] of arranged.cache.routes)if(!id.startsWith('slot:') && row.points)
    assert(row.points.slice(1).every((point,index)=>point.x===row.points[index].x || point.y===row.points[index].y),
      `All route segments are orthogonal: ${id}`);
  const hub={kind:'base',dirty:false,materials:[],nodes:['standing','lying','sitting','moving'].map((value,index)=>({id:value,field:'body_state',value,x:index*100,y:0})),
    edges:[{id:'lie',source:'standing',target:'lying'},{id:'rise',source:'lying',target:'standing'},
      {id:'sit',source:'standing',target:'sitting'},{id:'stand',source:'sitting',target:'standing'},
      {id:'move',source:'standing',target:'moving'},{id:'gesture',source:'standing',target:'standing'}],
    links:[{id:'stopped',source:'moving',target:'standing'}]};
  const hubSizes=Object.fromEntries(hub.edges.map(edge=>[edge.id,{width:200,height:42}]));
  const hubLayout=await autoEngine.auto(hub,hubSizes,150,80),states=Object.fromEntries(hubLayout.graph.nodes.map(node=>[node.value,node]));
  assert(states.lying.x<states.standing.x && states.sitting.x>states.standing.x,'Go2 centers standing between lying and sitting');
  assert.equal(states.lying.y,states.standing.y);assert.equal(states.sitting.y,states.standing.y);
  assert.equal(states.moving.x,states.standing.x);assert(states.moving.y>states.standing.y,'Moving stays below the standing hub');
  const hubRoutes=autoEngine.layout(hubLayout.graph,hubSizes,hubLayout.cache,150,80);
  assert(hubRoutes.every(edge=>!edge.blocked),'The centered arrangement retains every command and feedback route');
  assert(hubRoutes.find(edge=>edge.id==='gesture').y+42<states.standing.y-40,'The self-loop label occupies space above standing');
  const renamedHub={...hub,nodes:hub.nodes.map((node,index)=>({...node,field:'declared_phase',value:'phase_'+index}))};
  const renamedLayout=await autoEngine.auto(renamedHub,hubSizes,150,80);
  assert.deepEqual(clone(renamedLayout.graph.nodes.map(({id,x,y})=>({id,x,y}))),clone(hubLayout.graph.nodes.map(({id,x,y})=>({id,x,y}))),
    'Hub placement follows graph topology and remains unchanged when device-specific state values are renamed');
  const lampStates=['off','on','blinking'];
  const ordered={kind:'base',dirty:false,materials:[],nodes:lampStates.map(id=>({id,field:'ism',value:id.toUpperCase(),x:0,y:0})),
    edges:lampStates.flatMap(source=>lampStates.map(target=>({id:source+'_'+target,source,target}))),links:[]};
  const orderedSizes=Object.fromEntries(ordered.edges.map(edge=>[edge.id,{width:140,height:30}]));
  const orderedLayout=await autoEngine.auto(ordered,orderedSizes,150,80);
  const orderedRoutes=autoEngine.layout(orderedLayout.graph,orderedSizes,orderedLayout.cache,150,80);
  assert.equal(orderedLayout.graph.edges.length,9,'Every ordered lamp state pair remains a separate transition');
  assert(orderedRoutes.every(edge=>!edge.blocked && edge.paths.length===2),'The same layout engine gives all nine lamp pairs complete routes');
  const grouped=await autoEngine.auto(shared,{steady:{width:550,height:42}});
  const groupedPaths=autoEngine.layout(grouped.graph,{steady:{width:550,height:42}},grouped.cache);
  assert.equal(groupedPaths[0].sourceBranches.length,3,'ELK retains every legacy grouped input');
  assert.equal(groupedPaths[0].paths.length,4,'ELK renders each grouped input and the real output');
  assert(!groupedPaths[0].blocked,'Legacy grouped routing remains complete after arrangement');
  console.log('PASS: ELK grid alignment, reserved label/node space, reciprocal endpoints, distinct outgoing routes, perimeter loops and orthogonal paths.');

  // All editable elements share one spatial model. Identities intentionally use
  // generic phases and events rather than device actions or one example flow.
  const phase=id=>({id,field:'phase',value:id,x:0,y:0});
  const transition=(id,source,target,event=null)=>({id,source,target,via:[],
    definition:{steps:[],trigger:event?{event_id:event,where:{detected:true}}:null}});
  const editable={kind:'draft',behaviorGraph:true,entry:'alpha',terminals:['delta'],
    nodes:['alpha','beta','gamma','delta','unconnected'].map(phase),
    edges:[transition('stay','alpha','alpha'),transition('advance','alpha','beta'),
      transition('alternative','alpha','gamma'),transition('return','beta','alpha','event.one'),
      transition('finish','gamma','delta','event.two'),transition('next','beta','delta','event.three'),
      {...transition('incomplete',null,null,'event.four')}],
    materials:[{id:'loose-one',kind:'action',x:0,y:0},{id:'loose-two',kind:'event',x:0,y:0}],links:[]};
  const dimensions=Object.fromEntries(editable.edges.map((edge,index)=>[edge.id,{width:150+index*31,height:38+(index%3)*17}]));
  dimensions['material:loose-one']={width:340,height:92};
  dimensions['material:loose-two']={width:210,height:76};
  const originalEditable=clone(editable),organized=await autoEngine.auto(editable,dimensions,120,56);
  assert.deepEqual(editable,originalEditable,'Arranging a complete whiteboard does not mutate business data');
  const scene=autoEngine.scene(organized.graph,dimensions,organized.cache,120,56);
  const visualBoxes=[...organized.graph.nodes.map(node=>({id:'state:'+node.id,x:node.x-60,y:node.y-28,width:120,height:56})),
    ...scene.geometries.filter(item=>!item.isLink),
    ...scene.decisions.map(item=>({id:'decision:'+item.key,x:item.x-item.width/2,y:item.y-item.height/2,width:item.width,height:item.height})),
    ...scene.materials];
  assert.equal(scene.decisions.length,4,'Every distinct source/event group gets a shared decision, including single candidates');
  assert.equal(scene.decisions.find(item=>item.source.id==='alpha').branches.length,3,'A decision owns all its candidate responses');
  assert.equal(scene.materials.length,2,'Disconnected materials participate in the same arrangement');
  assert(scene.geometries.every(item=>!item.blocked),'Complete and partially connected drafts both remain routable');
  assert(!scene.hasBlockedRoutes && scene.decisions.every(item=>!item.blocked && item.paths.length===1),
    'Every shared input retains one continuous state-to-decision connection');
  for(let index=0;index<visualBoxes.length;index++)for(const other of visualBoxes.slice(index+1))
    assert(!intersects(visualBoxes[index],other),`The full scene reserves space: ${visualBoxes[index].id}/${other.id}`);
  for(const box of visualBoxes){
    assert(box.x>=scene.bounds.x && box.y>=scene.bounds.y
      && box.x+box.width<=scene.bounds.x+scene.bounds.width && box.y+box.height<=scene.bounds.y+scene.bounds.height,
      `Fit bounds include every visible element: ${box.id}`);
  }
  assert(!scene.boxes.some(item=>item.type==='event'),'Inline trigger summaries do not reserve detached event-label boxes');
  assert(scene.decisions.every(item=>!Object.hasOwn(item,'label')),'Decision geometry contains no invisible event-label reservation');
  assert.equal(scene.materials.find(item=>item.id==='loose-one').height,92,'Measured loose material height participates in occupancy');
  const decisionsByBranch=new Map(scene.decisions.flatMap(decision=>decision.branches.map(branch=>[branch.id,decision])));
  for(const item of scene.geometries.filter(item=>decisionsByBranch.has(item.id))){
    const route=organized.cache.routes.get(item.id+':0');
    assert(route?.points?.length>1,`Every candidate retains an input route: ${item.id}`);
    assert.deepEqual(clone(route.points.at(-1)),clone(item.input),`The displayed input uses the actual action port: ${item.id}`);
  }
  for(const [id,row] of organized.cache.routes)if(row.points){
    assert(row.points.slice(1).every((point,index)=>point.x===row.points[index].x || point.y===row.points[index].y),
      `Every final scene route is orthogonal: ${id}`);
    assert(row.points.slice(1).every((point,index)=>!context.behaviorBoardSegmentBlocked(row.points[index],point,visualBoxes)),
      `Every final scene route avoids visible nodes, decisions, labels and materials: ${id}`);
  }
  const permuted={...editable,nodes:[...editable.nodes].reverse(),edges:[...editable.edges].reverse(),materials:[...editable.materials].reverse()};
  const reorder=await autoEngine.auto(permuted,dimensions,120,56),reorderedScene=autoEngine.scene(reorder.graph,dimensions,reorder.cache,120,56);
  const positions=value=>value.map(({id,x,y})=>({id,x,y})).sort((a,b)=>a.id.localeCompare(b.id));
  assert.deepEqual(positions(reorder.graph.nodes),positions(organized.graph.nodes),'State positions do not depend on editor array order');
  assert.deepEqual(positions(reorderedScene.geometries),positions(scene.geometries),'Action positions do not depend on candidate insertion order');
  assert.deepEqual(positions(reorderedScene.decisions.map(item=>({...item,id:item.key}))),positions(scene.decisions.map(item=>({...item,id:item.key}))),
    'Shared decision placement is independent of whichever branch appears first');
  const topologyKey=autoEngine.structureKey(editable);
  assert.equal(autoEngine.structureKey(permuted),topologyKey,'Equivalent graph permutations have the same structural identity');
  const presentation=clone(editable);presentation.nodes[0].x=999;presentation.edges[0].position={x:400,y:300};
  presentation.edges[0].runtime_run_id='telemetry';presentation.edges[0].definition.steps=[{defaults:{speed:.2}}];
  assert.equal(autoEngine.structureKey(presentation),topologyKey,'Coordinates, runtime presentation and action parameters do not alter topology');
  const reattached=clone(presentation);reattached.edges[0].sourceAnchor={x:.7,y:0};reattached.edges[0].sourcePort='top';
  assert.notEqual(autoEngine.geometryKey(reattached),autoEngine.geometryKey(presentation),
    'Reconnecting the same logical endpoints at a different perimeter point invalidates routing geometry');
  for(const change of [
    graph=>graph.nodes.push(phase('added')),
    graph=>graph.edges.push(transition('added','delta','alpha')),
    graph=>{graph.edges[0].target='delta';},
    graph=>{graph.edges[0].definition.trigger={event_id:'another.event'};},
    graph=>graph.edges.pop(),
    graph=>graph.materials.push({id:'new-material',kind:'action',x:0,y:0}),
  ]){const changedGraph=clone(editable);change(changedGraph);assert.notEqual(autoEngine.structureKey(changedGraph),topologyKey,'All structural editing operations invalidate the shared layout');}
  assert.notEqual(autoEngine.measurementKey(editable,dimensions),autoEngine.measurementKey(editable,{...dimensions,'material:loose-two':{width:210,height:110}}),
    'Resizing any whiteboard element invalidates the shared occupied-space calculation');
  const extendedScene=clone(organized.graph);
  extendedScene.nodes.push({...phase('new-island'),x:scene.bounds.x+scene.bounds.width+300,y:scene.bounds.y});
  const increment=await autoEngine.auto(extendedScene,dimensions,120,56,{cache:organized.cache,preservePositions:true});
  const incrementalScene=autoEngine.scene(increment.graph,dimensions,increment.cache,120,56);
  assert(!incrementalScene.hasBlockedRoutes && incrementalScene.decisions.every(item=>!item.blocked && item.paths.length===1),
    'Incremental edits retain shared input routes as well as visible node positions');
  assert.deepEqual(positions(increment.graph.nodes.filter(node=>node.id!=='new-island')),positions(organized.graph.nodes),
    'Automatically admitting a new isolated node preserves every existing clear state position');
  assert.deepEqual(positions(increment.graph.edges.map(edge=>({id:edge.id,...edge.position}))),positions(organized.graph.edges.map(edge=>({id:edge.id,...edge.position}))),
    'Incremental organization preserves clear action positions instead of rearranging the board');
  const incomingAnchor={x:.25,y:0},outgoingAnchor={x:.75,y:1};
  const explicit={kind:'draft',behaviorGraph:true,entry:'source',terminals:['target'],
    nodes:[{...phase('source'),x:100,y:300},{...phase('target'),x:900,y:300}],materials:[],links:[],
    edges:[{...transition('attached','source','target'),sourceAnchor:incomingAnchor,targetAnchor:outgoingAnchor,
      sourcePort:'top',targetPort:'bottom',manualEndpoints:true,position:{x:480,y:200}}]};
  const attached=await autoEngine.auto(explicit,{attached:{width:210,height:55}},120,56,{preservePositions:true});
  const attachedScene=autoEngine.scene(attached.graph,{attached:{width:210,height:55}},attached.cache,120,56);
  const stateStart=attached.graph.nodes.find(node=>node.id==='source'),stateEnd=attached.graph.nodes.find(node=>node.id==='target');
  assert.deepEqual(clone(attachedScene.decisions[0].routePoints[0]),{x:stateStart.x-30,y:stateStart.y-28},
    'Inserting a shared decision preserves the original state perimeter attachment');
  assert.deepEqual(clone(attached.cache.routes.get('attached:1').points.at(-1)),{x:stateEnd.x+30,y:stateEnd.y+28},
    'The action output retains the independently chosen target attachment');
  const fresh={kind:'draft',nodes:[{id:'from',x:100,y:200},{id:'to',x:700,y:200}],materials:[],
    edges:[{id:'a-unplaced',source:'from',target:'to'},
      {id:'z-placed',source:'from',target:'to',position:{x:310,y:179}}]};
  const freshSizes={'a-unplaced':{width:180,height:42},'z-placed':{width:180,height:42}};
  const admitted=await autoEngine.auto(fresh,freshSizes,110,48,{preservePositions:true});
  const admittedScene=autoEngine.scene(admitted.graph,freshSizes,admitted.cache,110,48);
  assert(!intersects(...admittedScene.geometries),'Fresh allocation reserves explicit positions before placing any unpositioned action');
  assert.deepEqual(admitted.graph.edges.find(edge=>edge.id==='z-placed').position,{x:310,y:179},
    'A later explicitly placed action retains its clear position when an earlier action is new');
  const narrow={nodes:[{id:'from',x:100,y:200},{id:'nearby',x:225,y:200},{id:'to',x:700,y:200}],
    edges:[{id:'narrow',source:'from',target:'to',position:{x:300,y:179},inputSide:'left',outputSide:'right'}]};
  const narrowCache={},narrowRoute=layout(narrow,{narrow:{width:180,height:42}},narrowCache)[0];
  assert(!narrowRoute.blocked && narrowRoute.paths.length===2,
    'A clear narrow corridor near an endpoint remains routable even when a full lead would enter neighboring clearance');
  const nearby={x:170,y:176,width:110,height:48};
  const points=narrowCache.routes.get('narrow:0').points;
  assert(points.slice(1).every((point,index)=>!context.behaviorBoardSegmentBlocked(points[index],point,[nearby])),
    'Shortening the endpoint lead preserves real obstacle clearance throughout the detour');
  const sideAt=(point,box)=>Math.abs(point.x-box.x)<.001?'left':Math.abs(point.x-box.x-box.width)<.001?'right'
    :Math.abs(point.y-box.y)<.001?'top':Math.abs(point.y-box.y-box.height)<.001?'bottom':null;
  const noReverse=(points,id)=>{
    const clean=points.filter((point,index)=>!index || point.x!==points[index-1].x || point.y!==points[index-1].y);
    for(let index=1;index<clean.length-1;index++){
      const a=clean[index-1],b=clean[index],c=clean[index+1];
      assert((b.x-a.x)*(c.x-b.x)+(b.y-a.y)*(c.y-b.y)>=0,`A continuous route never reverses at an automatic join: ${id}`);
    }
  };
  const semanticCases=[
    {entry:'root',nodes:['root'].map(phase),edges:[transition('repeat','root','root')]},
    {entry:'root',nodes:['root','branch','end'].map(phase),edges:[transition('repeat','root','root'),
      transition('advance','root','branch'),transition('complete','branch','end','event.continue')]},
    {entry:'root',nodes:['root','same-pose-later'].map(id=>({...phase(id),value:'same-pose'})),
      edges:[transition('same-pose-transition','root','same-pose-later')]},
  ];
  for(const [caseIndex,input] of semanticCases.entries())for(const renamed of [false,true]){
    const rename=id=>renamed?'renamed_'+id:id;
    const semantic={kind:'draft',behaviorGraph:true,entry:rename(input.entry),materials:[],links:[],
      nodes:input.nodes.map(node=>({...node,id:rename(node.id),value:'arbitrary_'+node.value})),
      edges:input.edges.map(edge=>({...clone(edge),source:rename(edge.source),target:rename(edge.target)}))};
    if(renamed){semantic.nodes.reverse();semantic.edges.reverse();}
    const measured=Object.fromEntries(semantic.edges.map(edge=>[edge.id,{width:180,height:48}]));
    const result=await autoEngine.auto(semantic,measured,120,56),full=autoEngine.scene(result.graph,measured,result.cache,120,56);
    assert.equal(result.graph.nodes.length,semantic.nodes.length,'Equal physical values never merge independently identified flow states');
    for(const decision of full.decisions){
      const originalState=result.graph.nodes.find(node=>node.id===decision.source.id);
      const stateBox={x:originalState.x-60,y:originalState.y-28,width:120,height:56};
      const decisionBox={x:decision.x-decision.width/2,y:decision.y-decision.height/2,width:decision.width,height:decision.height};
      const shared=result.cache.routes.get(decision.labelId+':0')?.points;
      assert.equal(decision.paths.length,1,'Inline trigger text does not interrupt the semantic state-to-decision connection');
      assert(shared?.length>1 && sideAt(shared[0],stateBox),'The shared input begins at its original source state');
      const decisionInputSide=sideAt(shared.at(-1),decisionBox);
      assert(decisionInputSide,'The shared input terminates at its own decision boundary');
      noReverse(shared,decision.key);
      for(const branch of decision.branches){
        const action=full.geometries.find(item=>item.id===branch.id),incoming=result.cache.routes.get(branch.id+':0').points;
        const outgoing=result.cache.routes.get(branch.id+':1').points;
        assert.notEqual(decisionInputSide,sideAt(incoming[0],decisionBox),'Decision inputs and candidate outputs use distinct faces');
        assert.deepEqual(clone(incoming.at(-1)),clone(action.input),'The next semantic segment ends at the actual action input');
        assert.deepEqual(clone(outgoing[0]),clone(action.output),'The return segment begins at the actual action output');
        const target=result.graph.nodes.find(node=>node.id===branch.target);
        const targetBox={x:target.x-60,y:target.y-28,width:120,height:56};
        assert(sideAt(outgoing.at(-1),targetBox),'The action output returns to its declared original target state');
        noReverse(incoming,branch.id+':input');noReverse(outgoing,branch.id+':output');
        if(branch.source===branch.target){
          assert(stateBox.x+stateBox.width<decisionBox.x && decisionBox.x+decisionBox.width<action.x,
            `A logical self-loop preserves state, decision and action order: ${caseIndex}/${renamed}`);
          assert.notEqual(sideAt(shared[0],stateBox),sideAt(outgoing.at(-1),stateBox),'A self-loop departs and returns at different state faces');
          const lower=Math.max(stateBox.y+stateBox.height,decisionBox.y+decisionBox.height,action.y+action.height);
          assert(outgoing.some(point=>point.y>lower),'Logical feedback returns around the outside of the forward state/decision/action chain');
        }
      }
    }
  }
  // Trigger summaries belong to the existing action card. Removing their
  // separate reservation retains the state, decision and action themselves.
  const compactInput={...clone(semanticCases[0]),kind:'draft',behaviorGraph:true,materials:[],links:[]};
  const compactSizes={repeat:{width:180,height:48}};
  const compacted=await autoEngine.auto(compactInput,compactSizes,120,56);
  const compactScene=autoEngine.scene(compacted.graph,compactSizes,compacted.cache,120,56);
  assert.deepEqual(compactScene.boxes.map(item=>item.type).sort(),['action','decision','state'],
    'A fixed self-loop retains exactly its original state, decision and action');
  const state=compacted.graph.nodes[0],decision=compactScene.decisions[0],action=compactScene.geometries[0];
  const inputGap=decision.x-decision.width/2-state.x-60,actionGap=action.x-decision.x-decision.width/2;
  assert(inputGap<=actionGap+20,'State-to-decision spacing contains the ordinary node gap and grid rounding, with no ghost label allowance');
  console.log('PASS: complete whiteboard occupancy, routed decisions and measured labels/materials, exact action inputs, permutation stability and central structural invalidation.');
})().catch(error=>{console.error(error);process.exitCode=1;});


// Perimeter attachments are normalized points, independent of automatic slots.
const anchoredNode={id:'anchor',x:300,y:200};
const firstBoundary=context.behaviorBoardBoundaryAnchor(anchoredNode,{x:278,y:176});
const secondBoundary=context.behaviorBoardBoundaryAnchor(anchoredNode,{x:324,y:176});
assert.equal(firstBoundary.side,'top');assert.equal(secondBoundary.side,'top');
assert.notDeepEqual(clone(firstBoundary.anchor),clone(secondBoundary.anchor),'Two positions along the same edge remain distinct attachment locations');
assert.deepEqual(clone(context.behaviorBoardAnchorPoint(anchoredNode,firstBoundary.anchor)),{x:278,y:176});
const anchoredGraph={nodes:[anchoredNode,{id:'far',x:900,y:360}],edges:[
  {id:'anchored',source:'anchor',target:'far',sourcePort:'top',sourceAnchor:firstBoundary.anchor,targetPort:'left',targetAnchor:{x:0,y:.7},position:{x:500,y:100}},
  {id:'anchored2',source:'anchor',target:'far',sourcePort:'top',sourceAnchor:secondBoundary.anchor,targetPort:'left',targetAnchor:{x:0,y:.3},position:{x:500,y:230}}]};
const anchoredSizes={anchored:{width:180,height:42},anchored2:{width:180,height:42}},anchoredCache={},anchored=layout(anchoredGraph,anchoredSizes,anchoredCache);
assert(anchored.every(edge=>!edge.blocked),'Arbitrary non-midpoint attachments have complete routes');
assert.deepEqual(clone(anchoredCache.routes.get('anchored:0').points[0]),{x:278,y:176},'The route begins at the exact chosen boundary point');
const movedAnchor={...anchoredGraph,nodes:anchoredGraph.nodes.map(node=>node.id==='anchor'?{...node,x:340,y:220}:node)};
assert.deepEqual(clone(anchoredCache.routes.get('anchored2:0').points[0]),{x:324,y:176},'A sibling route keeps its own non-midpoint attachment');
layout(movedAnchor,anchoredSizes,anchoredCache);
assert.deepEqual(clone(anchoredCache.routes.get('anchored:0').points[0]),{x:318,y:196},'Dragging preserves the normalized perimeter attachment');
console.log('PASS: arbitrary perimeter points stay distinct, route exactly and follow their dragged state.');
