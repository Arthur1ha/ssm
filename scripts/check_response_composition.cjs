/* Display-only event response layout checks. No browser, API, model or device.
 * Run: node scripts/check_response_composition.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const context=vm.createContext({window:{}});
vm.runInContext(fs.readFileSync('app/src/utils/responseComposition.js','utf8'),context);
const C=context.window.ResponseComposition;
const behavior=(id)=>({teaching_id:id,revision:3,name:id,definition:{graph:{
  nodes:[{id:'ready'},{id:'done'}],transitions:[{id:'go',source:'ready',target:'done'}]},steps:[]}});
const records=[behavior('greet'),behavior('dance')];
const candidate=id=>({teaching_id:id,revision:1,conditions:[],situation:''});
const policy=(mode,ids)=>({definition:{trigger:{event_id:'vision.person_presence',where:{detected:true}},mode,
  instructions:'',candidates:ids.map(candidate)}});
const types=layout=>Array.from(layout.nodes,node=>node.kind);
const fixed=policy('fixed',['greet']),before=JSON.stringify({fixed,records});
const direct=C.layout(fixed,records);
assert.deepEqual(types(direct),['event','candidate'],'Fixed responses connect the event directly to the referenced behavior');
assert.equal(direct.connections.length,1);
assert.equal(direct.connections[0].source,'event');
assert.equal(direct.connections[0].target,'candidate:greet');
assert.equal(direct.nodes.find(node=>node.kind==='candidate').record.revision,3,
  'The current behavior is displayed even when a persisted candidate carries an older revision');
assert.equal(JSON.stringify({fixed,records}),before,'Layout must not rewrite policies or device definitions');

const empty=C.layout(policy('fixed',[]),records);
assert.deepEqual(types(empty),['event','add'],'An incomplete response has an actionable empty branch');
assert.equal(empty.connections[0].target,'add');

for(const mode of ['conditions','agent']) {
  const result=C.layout(policy(mode,['greet','dance']),records);
  assert.equal(result.nodes.filter(node=>node.kind==='decision').length,1);
  assert.equal(result.nodes.filter(node=>node.kind==='candidate').length,2);
  assert.equal(result.nodes.filter(node=>node.kind==='outcome').length,1);
  const decision=result.nodes.find(node=>node.kind==='decision');
  for(const edge of result.connections.filter(edge=>edge.index!==undefined))assert.equal(edge.source,decision.id);
}
const expanded=C.layout(policy('agent',['greet','dance']),records,{
  expandedTeachingId:'greet',graphBounds:{x:-120,y:-80,width:600,height:400},
});
assert.equal(expanded.frame.teachingId,'greet');
assert.equal(expanded.graphOrigin.x-120,expanded.frame.x+32);
assert.equal(expanded.graphOrigin.y-80,expanded.frame.y+68);
assert(expanded.bounds.x+expanded.bounds.width>=expanded.frame.x+expanded.frame.width);
assert(expanded.bounds.y+expanded.bounds.height>=expanded.frame.y+expanded.frame.height);
assert(expanded.nodes.find(node=>node.teachingId==='dance').y>expanded.frame.y+expanded.frame.height,
  'Following candidates must leave room for an expanded internal state machine');
assert.equal(C.layout(fixed,records,{expandedTeachingId:'dance'}).frame,null,
  'A behavior outside this policy cannot create an expansion frame');

const moved=C.layout(fixed,records,{positions:{event:{x:140,y:220},'candidate:greet':{x:NaN,y:0}}});
assert.equal(moved.nodes[0].x,140);
assert.equal(moved.nodes[0].y,220);
assert(Number.isFinite(moved.nodes[1].x),'Invalid presentation coordinates cannot poison the canvas');
assert.equal(C.actionNames(records[0],{})[0],'完整行为 · 2 个状态 · 1 条转换');
console.log('PASS: fixed/direct and multi-candidate response canvases, current shared behavior display, read-only projection, empty branches, and isolated internal-state expansion.');
