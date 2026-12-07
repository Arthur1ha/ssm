/* Pure statechart projection checks. No API, model, saved data or hardware.
 * Run: node scripts/check_statechart.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const context=vm.createContext({window:{}});
vm.runInContext(fs.readFileSync('app/src/utils/statechart.js','utf8'),context);
const C=context.window.Statechart;
const behavior=(id,target)=>({teaching_id:id,revision:3,name:id,definition:{steps:[],graph:{
  entry:'ready',terminals:['done'],nodes:[{id:'ready',field:'body_state',value:'standing'},
    {id:'done',field:'body_state',value:target}],transitions:[{id:'go',source:'ready',target:'done'}]}}});
const records=[behavior('greet','standing'),behavior('sit','sitting')];
const trigger={event_id:'vision.person_presence',where:{detected:true}};
const candidate=id=>({teaching_id:id,revision:1,conditions:[],situation:'适合互动时'});
const policy=(id,mode,ids)=>({policy_id:id,revision:2,name:id,desired_status:'enabled',
  definition:{trigger,mode,instructions:'依据当次观察',candidates:ids.map(candidate)}});
const policies=[policy('owner','agent',['greet','sit']),policy('visitor','fixed',['greet'])];
const before=JSON.stringify({policies,records});
const result=C.statechartProjection({name:'互动白板'},policies,records,{});
const graph=result.record.definition.graph;
assert.equal(result.issues.length,0);
assert.equal(graph.decisions.length,1);
assert.equal(graph.decisions[0].mode,'agent');
assert.equal(graph.transitions.length,3);
assert.deepEqual(Array.from(graph.transitions,edge=>edge.behavior.teaching_id),['greet','sit','greet'],
  'Projection preserves shared behavior identities rather than copying their actions');
assert.equal(graph.nodes.length,5);
assert.notEqual(result.entries[0].entry_node,result.entries[1].entry_node,
  'Different external entrances retain distinct logical phases even with the same physical posture');
assert.equal(result.entries[0].policy_id,'owner');
assert.equal(result.entries[0].expected_revision,2);
assert.equal(JSON.stringify({policies,records}),before,'Opening a projection cannot rewrite saved definitions');
const missing=C.statechartProjection({name:'缺失引用'},[policy('broken','fixed',['missing'])],records,{});
assert.equal(missing.issues.length,1,'Missing references must be reported so a partial projection cannot be saved');
const completionGraph={entry:'ready',terminals:['done'],nodes:[{id:'ready'},{id:'done'}],edges:[
  {id:'self',source:'ready',target:'ready',completion:'finish',definition:{trigger:null}},
  {id:'wait',source:'ready',target:'watch',definition:{trigger:null}},
  {id:'next-event',source:'watch',target:'done',definition:{trigger}},
  {id:'child',source:'ready',target:'done',behavior:{teaching_id:'greet',completion:'finish'}},
  {id:'shared-end',source:'ready',target:'done',completion:'continue'}]};
const completionBefore=JSON.stringify(completionGraph),edge=id=>completionGraph.edges.find(item=>item.id===id);
assert.equal(C.completionFor(edge('self'),completionGraph).kind,'behavior',
  'A native self-loop can visibly finish the current behavior without changing the physical state');
assert.equal(C.completionFor(edge('child'),completionGraph).kind,'response',
  'Finishing a child call retains its whole-response meaning');
assert.equal(C.completionFor(edge('shared-end'),completionGraph).terminal,true);
assert.equal(C.completionFor(edge('wait'),completionGraph).waiting,true,
  'A continuation whose next transitions require events is shown as a wait');
const unconnected=C.completionFor({target:'unconnected'},completionGraph);
assert.equal(unconnected.waiting,false,'A missing continuation is not presented as a configured event wait');
assert.equal(unconnected.unconnected,true);
assert.equal(unconnected.label,'尚未连接后续步骤');
const continued=C.setCompletion(completionGraph,'child',false);
assert.equal(continued.edges.find(item=>item.id==='child').behavior.completion,'return');
assert.equal(C.completionFor(continued.edges.find(item=>item.id==='child'),continued).kind,'behavior',
  'Returning from a child at a terminal still ends the current graph, rather than the whole response');
const shared=C.setCompletion(completionGraph,'shared-end',false);
assert.deepEqual(Array.from(shared.terminals),['done'],
  'Changing one edge never removes a shared terminal or changes another route');
assert.equal(C.setCompletion(completionGraph,'self',false).edges[0].completion,'continue');
assert.equal(JSON.stringify(completionGraph),completionBefore,'Completion display and editing preserve the source graph');
console.log('PASS: native statechart projection preserves shared references, separate entrances and exact saved identities.');
