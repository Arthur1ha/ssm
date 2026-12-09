/* Presentation facts only; no model, API, stored data or hardware. */
const assert=require('node:assert/strict');
const B=require('../app/src/utils/behaviorDraft.js');
const graph={behaviorGraph:true,behaviorIdentity:{teaching_id:'board',revision:2},nodes:[],
  edges:[{id:'sit',source:'ready',target:'seated'},{id:'rise',source:'seated',target:'done'}]};
const state={epoch:'current',connected:true,body_telemetry_fresh:true};
const machine={execution_field:'pending_action',connection_field:'connected',freshness_field:'body_telemetry_fresh'};
const context={unitId:'go2',machine};
const call=(extra={})=>({agent_id:'go2',device_epoch:'current',teaching_id:'board',revision:2,run_id:'run-1',
  training_graph_run_id:'run-1',training_transition_id:'sit',step_id:'run-1:sit:0:0',sequence:1,ts:10,
  fact_kind:'call',result_kind:'training',status:'executing',...extra});
const result=(extra={})=>call({fact_kind:'result',status:'ok',sequence:2,ts:11,...extra});
const project=(facts,overrides={},model=graph,ctx=context)=>B.boardRuntime(model,facts,{...state,...overrides},ctx);
const ids=runtime=>[...runtime.running];
assert.deepEqual(ids(project([call()])),['sit']);
for(const status of ['ok','accepted','timeout','unknown','cancelled','error']){
  assert.deepEqual(ids(project([call(),result({status,public_result:{result:status}})])),[],`${status} stops flow`);
  assert.deepEqual(ids(project([result({status}),call()])),[],'Late/replayed calls never reopen a completed step');
}
assert.deepEqual(ids(project([call({fact_kind:'decision'})])),[]);
assert.deepEqual(ids(project([call({result_kind:'query'})])),[]);
assert.deepEqual(ids(project([call()],{},{...graph,dirty:true})),[],'An edited graph cannot claim to run its older saved definition');
assert.deepEqual(ids(project([call({dispatch_only:true})])),[]);
assert.deepEqual(ids(project([call({status:'accepted',stage:'executing'})])),[],'Admission alone never starts flow');
for(const overrides of [{connected:false},{body_telemetry_fresh:false},{epoch:'next'}])assert.deepEqual(ids(project([call()],overrides)),[]);
assert.deepEqual(ids(project([call()],{},graph,{...context,stale:true})),[]);
assert.deepEqual(ids(project([call({revision:1})])),[],'Old behavior versions cannot animate');
assert.deepEqual(ids(project([call({agent_id:'lamp'})])),[],'Another device cannot animate this graph');
assert.deepEqual(ids(project([call(),result({ts:12,public_result:{behavior_graph_waiting:true,node_id:'seated'}})])),[]);
assert.equal(project([result({public_result:{node_id:'seated'}})]).nodeId,'seated');
const next=call({training_transition_id:'rise',step_id:'run-1:rise:1:0',sequence:1001,ts:13});
assert.deepEqual(ids(project([call(),result(),next])),['rise']);
assert.deepEqual(ids(project([call(),result(),{...next,ts:11}])),['rise'],'Step sequence resolves equal timestamps');
assert.deepEqual(ids(project([call(),result({public_result:{behavior_graph_finished:true}}),next])),[],
  'A finished graph cannot be revived by a delayed call');
const newer=call({run_id:'run-2',training_graph_run_id:'run-2',step_id:'run-2:sit:0:0',ts:14});
assert.deepEqual(ids(project([call(),newer,result({ts:15})])),['sit'],'Late receipts stay with the older run');
const nested=call({teaching_id:'child',revision:3,public_result:{behavior_path:[
  {teaching_id:'board',revision:2,node_id:'ready',transition_id:'sit'},
  {teaching_id:'child',revision:3,node_id:'start',transition_id:'child-step'}]}});
assert.deepEqual(ids(project([nested])),['sit'],'A child call illuminates its exact parent transition');
assert.deepEqual(ids(project([nested,result({teaching_id:'child',revision:3,public_result:{...nested.public_result,
  training_run_finished:true,behavior_graph_finished:true}}),next])),['rise'],'A completed child does not close its parent');
const base={kind:'base',edges:[{id:'sit',alternatives:[{controlTransition:{id:'sit-standing',action:'Sit',src:'standing'}}]},
  {id:'sit-other',alternatives:[{controlTransition:{id:'sit-moving',action:'Sit',src:'moving'}}]}]};
const pending={request_id:'physical-1',command:'Sit',source_state:'standing',phase:'executing'};
assert.deepEqual(ids(project([],{pending_action:pending},base)),['sit']);
for(const phase of ['sending','accepted','sent','timeout','cancelled_unconfirmed','stop_requested_unconfirmed'])
  assert.deepEqual(ids(project([],{pending_action:{...pending,phase}},base)),[],'Admission and uncertain results are not physical execution');
assert.deepEqual(ids(project([],{pending_action:{...pending,source_state:undefined}},base)),[],'Ambiguous sources stay unmarked');
assert.deepEqual(ids(project([call({transition_id:'sit-standing'})],{},base)),['sit']);
assert.deepEqual(ids(project([call({transition_id:'sit-standing'})],{pending_action:{...pending,phase:'timeout'}},base)),[],
  'An uncertain physical receipt stops the path even if a process result has not arrived');
const receipt={unitId:'go2',requestId:'control:1',transitionId:'sit-standing',taskId:'original-task',
  capabilityHash:'fixture-hash',status:'executing',final:false};
const receiptContext={...context,capabilityHash:'fixture-hash',controlReceipt:receipt};
assert.deepEqual(ids(project([],{},base,receiptContext)),['sit'],'Native server task receipts illuminate the exact Card transition');
for(const status of ['requesting','accepted','ok','unknown','timeout','error','cancelled']){
  const runtime=project([],{},base,{...receiptContext,controlReceipt:{...receipt,status}});
  assert.deepEqual(ids(runtime),[],`${status} never claims native execution`);
  assert.deepEqual([...runtime.requested],['requesting','accepted'].includes(status)?['sit']:[],
    'Only pending native requests retain static emphasis');
}
assert.deepEqual(ids(project([],{},base,{...receiptContext,controlReceipt:{...receipt,taskId:null}})),[]);
assert.deepEqual(ids(project([],{},base,{...receiptContext,controlReceipt:{...receipt,capabilityHash:'old'}})),[]);
assert.deepEqual(ids(project([],{},base,{...receiptContext,controlReceipt:{...receipt,unitId:'other'}})),[]);
const card={state_machine:{...machine,primary_region:'body',regions:[{id:'body',state_field:'body_state'},{id:'life',state_field:'life_state'}]}};
assert(B.nodeIsCurrent(card,{field:'body_state',value:'standing'},{...state,body_state:'standing'}));
assert(!B.nodeIsCurrent(card,{field:'body_state',value:'standing'},{...state,body_state:null}));
assert(!B.nodeIsCurrent(card,{field:'body_state',value:'standing'},{...state,body_state:'standing',body_telemetry_fresh:false}));
assert(B.nodeIsCurrent(card,{field:'life_state',value:'play'},{...state,life_state:'play',body_telemetry_fresh:false}),
  'Parallel regions retain independently observed current states');
console.log('PASS: exact execution identity, nested graphs, receipts/unknown/stop, version/epoch/device isolation and independent observed states.');
