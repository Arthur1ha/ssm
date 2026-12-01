/* Presentation-only regression: no API, model, runtime data or device calls. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const code=fs.readFileSync('app/src/components/BehaviorWorkspace.jsx','utf8').split('/* One behavior editor')[0];
const context=vm.createContext({});vm.runInContext(code,context);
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
let edited=context.behaviorBoardUpdateDefinition(base,'movement',changed,tools);
assert.equal(edited.kind,'base','Editing a base relationship stays on the base board');
assert.deepEqual(clone(edited.nodes),clone(base.nodes),'A parameter edit preserves every state and position');
assert.deepEqual(clone(edited.edges.map(edge=>edge.id)),clone(base.edges.map(edge=>edge.id)),'A parameter edit preserves all edge identities');
assert.equal(edited.edges[1],base.edges[1],'Unrelated controls remain untouched');
assert.equal(edited.edges[0].target,'moving','A movement parameter edit retains the real motion endpoint');
assert.equal(edited.edges[0].completionTarget,'standing','Teaching completion still waits for the stable state');
assert.equal(edited.edges[0].editing,true);
assert.equal(edited.edges[0].definition.steps[0].defaults.distance_m,2);
const triggered=B.copy(changed);triggered.trigger={event_id:'vision.target_presence',where:{target:'红杯子'}};
const withEvent=context.behaviorBoardUpdateDefinition(edited,'movement',triggered,tools);
assert.deepEqual(clone(withEvent.nodes),clone(edited.nodes),'Changing event parameters must not rebuild the state machine');
assert.deepEqual(clone(withEvent.edges.map(edge=>[edge.id,edge.source,edge.target])),clone(edited.edges.map(edge=>[edge.id,edge.source,edge.target])));
const appended=B.copy(triggered);appended.steps.push(B.stepFor(catalog.transitions[1]));
edited=context.behaviorBoardUpdateDefinition(withEvent,'movement',appended,tools);
assert.equal(edited.nodes.length,base.nodes.length,'Structural edits reuse states already visible on the board');
assert.equal(edited.edges[0].target,'sitting','Only the edited relationship follows the new final state');
assert.equal(edited.edges[1],base.edges[1],'Adding a step preserves the neighbouring relationship');
const more=B.copy(appended);more.steps.push(B.stepFor(catalog.transitions[2]));
edited=context.behaviorBoardUpdateDefinition(edited,'movement',more,tools);
assert.equal(edited.nodes.length,base.nodes.length+1,'Only a genuinely missing state is added locally');
assert.equal(edited.nodes.at(-1).value,'lying');
edited=context.behaviorBoardUpdateDefinition(edited,'movement',triggered,tools);
assert.equal(edited.nodes.length,base.nodes.length,'Removing a step removes only its now-unreferenced locally added state');
assert(edited.nodes.some(node=>node.id==='sitting'),'An original board state is never deleted by a local edit');
const saved={...base,kind:'saved',edges:[{...base.edges[0],id:'saved_edge',target:'standing',teaching_id:'existing'}]};
const savedEdit=context.behaviorBoardUpdateDefinition(saved,'saved_edge',changed,tools);
assert.equal(savedEdit.edges[0].id,'saved_edge');
assert.equal(savedEdit.edges[0].teaching_id,'existing');
assert.deepEqual(clone(savedEdit.nodes),clone(saved.nodes),'Editing an opened teaching preserves existing state objects and positions');
const linkCache={},linkLayout=layout(base,{},linkCache),returnLine=linkLayout.find(edge=>edge.id==='stationary');
assert(returnLine?.isLink && returnLine.paths.length===1,'A passive state return has one direct connection');
assert.equal(returnLine.width,0,'Passive state returns have no event card');
assert(!linkCache.cards.has('stationary'),'Feedback never reserves an editable or measured event card');
console.log('PASS: inline parameter/event/step edits retain board identity and neighbours; passive returns have no cards.');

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
assert.equal(stableSides.inputSide,'right','Dragging a node does not spontaneously flip card roles');
assert.equal(stableSides.outputSide,'left');
const reorganized=layout(swapped,reversedSizes,{})[0];
assert.equal(reorganized.inputSide,'left','A fresh explicit arrangement can select the newly shorter direction');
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

const shared={nodes:[{id:'off',field:'ism',value:'OFF',x:900,y:110},{id:'on',field:'ism',value:'ON',x:900,y:310},{id:'blink',field:'ism',value:'BLINKING',x:900,y:510}],
  edges:[{id:'steady',sources:['off','on','blink'],source:'off',target:'on',position:{x:160,y:288},inputSide:'left',outputSide:'right',targetPort:'left'}]};
const sharedLayout=layout(shared,{steady:{width:550,height:42}},{});
assert.equal(sharedLayout[0].sourceBranches.length,3);
assert.equal(sharedLayout[0].paths.length,4,'One grouped action retains all three incoming paths and its true output.');
assert(!sharedLayout[0].blocked,'Grouped sources must have complete routes.');
const sharedEdit=context.behaviorBoardUpdateDefinition({...shared,kind:'base',materials:[]},'steady',
  {steps:[{transition_ids:['on_steady']}]},{B:{copy:clone,stepEdges:()=>[{state_field:'ism',src:'ON'}],stepEnd:()=>({field:'ism',value:'ON'})},
  catalog:{},card:{},uid:()=>{throw new Error('No invented nodes');}});
assert.equal(sharedEdit.edges[0].source,'on','Teaching edits choose their exact declared source.');
assert.equal(sharedEdit.edges[0].sources,undefined);
assert.deepEqual(clone(sharedEdit.edges[0].controlOriginal.sources),['off','on','blink']);
