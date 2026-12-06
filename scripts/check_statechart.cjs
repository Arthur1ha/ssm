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
console.log('PASS: native statechart projection preserves shared references, separate entrances and exact saved identities.');
