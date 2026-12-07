/* Presentation-only regression: no API, model, runtime data or device calls. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const workspace=fs.readFileSync('app/src/components/BehaviorWorkspace.jsx','utf8');
const code=fs.readFileSync('app/src/utils/behaviorLayout.js','utf8')+'\n'+workspace.slice(
  workspace.indexOf('function behaviorBoardUpdateDefinition'),workspace.indexOf('/* One behavior editor'));
const context=vm.createContext({});vm.runInContext(code,context);
// ELK uses realm-local Array checks; instantiate its graph adapter in Node's
// realm rather than passing graph objects across a VM boundary.
const autoEngine=new Function('ELK',code+';return {auto:behaviorBoardAutoLayout,layout:behaviorBoardLayout};')(require('../app/vendor/elk.bundled.js'));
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
