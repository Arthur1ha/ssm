/* Fixture and hook checks for saved user edits on the base canvas.
 * NODE_PATH exposes sucrase. No API server, model, runtime data or device is used.
 * Run: node scripts/check_base_control_persistence.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const {transform}=require('sucrase'),B=require('../app/src/utils/behaviorDraft.js');
const plain=value=>JSON.parse(JSON.stringify(value));
const environment=vm.createContext({window:{},BehaviorDraft:B});
vm.runInContext(fs.readFileSync('app/src/utils/statechart.js','utf8'),environment);
const C=environment.window.Statechart;
const trigger={event_id:'sensor.signal',where:{detected:true}};
const definition={origins:['user_delegated','agent_autonomous'],steps:[],graph:{entry:'start',nodes:[
  {id:'start',field:'body_state',value:'standing'}],terminals:[],transitions:[{
  id:'act',source:'start',target:'start',trigger:null,completion:'finish',steps:[{transition_ids:['hello'],defaults:{}}]}]}};
const draft={source_transition_id:'hello',name:'问候',definition,board_id:null,teaching_id:null,board_revision:0,expected_revision:0};
const before=plain(draft);
const first=C.baseControlSave(draft);
assert.deepEqual(plain(first.options.entries),[],'No event creates no autonomous entry');
assert.equal(first.board.source_transition_id,'hello');
assert.equal(first.options.behavior.expected_revision,0);
assert.deepEqual(plain(first.options.behavior.definition),definition);
const board={board_id:'base-hello',revision:2,unit_id:'go2',source_transition_id:'hello',policy_ids:['old-event'],layout:{positions:{}}};
const record={teaching_id:'owned-hello',revision:3,unit_id:'go2',name:'问候',definition};
const policy={policy_id:'old-event',revision:4,unit_id:'go2',definition:{trigger,candidates:[{teaching_id:record.teaching_id,entry_node:'start'}]},desired_status:'enabled'};
const current={board,record,policies:[policy]};
const edit={...draft,board_id:board.board_id,board_revision:board.revision,teaching_id:record.teaching_id,expected_revision:record.revision};
const removed=C.baseControlSave(edit,current);
assert.deepEqual(plain(removed.board.policy_ids),[]);
assert.deepEqual(plain(removed.options.policyRemovals),[{policy_id:policy.policy_id,expected_revision:4}]);
const eventEdit=plain(edit);eventEdit.definition.graph.transitions[0].trigger=trigger;eventEdit.external_trigger=trigger;
const preserved=C.baseControlSave(eventEdit,current);
assert.equal(preserved.options.entries.length,1,'Entry trigger and graph trigger refer to one admission');
assert.equal(preserved.options.entries[0].policy_id,policy.policy_id);
assert.equal(preserved.options.entries[0].expected_revision,4);
assert.deepEqual(plain(preserved.options.policyRemovals),[]);
const timerEdit={...edit,external_trigger:{event_id:'system.timer',where:{kind:'delay',minutes:5}}};
const timed=C.baseControlSave(timerEdit,current);
assert.equal(timed.options.entries[0].trigger.event_id,'system.timer');
assert.equal(timed.options.behavior.definition.graph.transitions[0].trigger,null,'Timer admission stays external');
assert.equal(timed.options.entries[0].policy_id,null);
assert.deepEqual(plain(timed.options.policyRemovals),[{policy_id:policy.policy_id,expected_revision:4}]);
for(const change of [{board_revision:1},{expected_revision:2},{board_id:'other'},{teaching_id:'other'}])
  assert.throws(()=>C.baseControlSave({...edit,...change},current),/已有新版本/);
assert.deepEqual(plain(draft),before,'Serializing user edits never mutates the original graph');
assert.equal(record.revision,3);assert.equal(policy.revision,4);

function hooksFor(file,name,apiClient) {
  const cells=[];let cursor=0;
  const React={useState(initial){const at=cursor++;if(!(at in cells))cells[at]=typeof initial==='function'?initial():initial;
    return [cells[at],value=>{cells[at]=typeof value==='function'?value(cells[at]):value;}];},
    useRef(initial){const at=cursor++;return cells[at] || (cells[at]={current:initial});},useCallback:fn=>fn,useEffect(){}};
  const context=vm.createContext({React,apiClient,window:{},BehaviorDraft:B,AbortController,Map,Set,
    apiErrorText:(error,fallback)=>error.message || fallback});
  vm.runInContext(transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code,context);
  const read=(unit='go2',session='fixture')=>{cursor=0;return context.window[name](unit,{sessionId:session,canEdit:true,capabilityHash:'catalog'});};
  return {read};
}
async function checkWorkboards(){
  const calls=[];let wrongSource=false;const native={...board,revision:1,policy_ids:[],behavior_id:record.teaching_id};
  const ordinary={board_id:'task',revision:1,unit_id:'go2',name:'我的白板',policy_ids:[]};
  const snapshot={unit_id:'go2',cursor:1,boards:[native,ordinary],owned_behavior_ids:[record.teaching_id]};
  const api={addEventListener(){},removeEventListener(){},async request(path,options={}){
    calls.push({path,options});if(!options.method)return plain(snapshot);
    const body=options.body;
    return {saved:true,executed:false,cursor:2,board:{...native,...body,revision:body.expected_revision+1,
      ...(wrongSource?{source_transition_id:'other'}:{})},
      behavior:{...record,revision:body.behavior.expected_revision+1},policies:[]};
  }};
  const {read}=hooksFor('app/src/hooks/useWorkboards.js','useWorkboards',api);
  await read().load();let hook=read();
  assert.deepEqual(plain(hook.boards),[ordinary],'Associated controls do not appear as new task boards');
  assert.deepEqual(plain(hook.controlBoards),[native]);
  assert.deepEqual(plain(hook.ownedBehaviorIds),[record.teaching_id]);
  const request=C.baseControlSave({...draft,board_id:native.board_id,board_revision:1,teaching_id:record.teaching_id,expected_revision:3},{board:native,record,policies:[]});
  await hook.save(request.board,request.options);
  const post=calls.find(call=>call.options.method==='POST');
  assert.equal(post.path,'/api/training/workboards/save');
  assert.equal(post.options.body.source_transition_id,'hello');
  assert.equal(post.options.body.expected_revision,1);
  assert.equal(post.options.body.behavior.expected_revision,3);
  assert(calls.every(call=>call.path.includes('workboards')),'Only existing workboard APIs are used');
  wrongSource=true;
  await assert.rejects(()=>read().save(request.board,request.options),/完整转换编排保存回执/,
    'An unrelated source association cannot claim a successful edit');
}
async function checkTrainingReceipt(){
  let response={unit_id:'go2',cursor:1,catalog:{hash:'catalog'},behaviors:[record],records:[record],policies:[]},resolveOld;
  const api={addEventListener(){},removeEventListener(){},request(){return resolveOld==='defer'
    ?new Promise(resolve=>{resolveOld=resolve;}):Promise.resolve(plain(response));}};
  const {read}=hooksFor('app/src/hooks/useTraining.js','useTraining',api);
  await read().load();resolveOld='defer';const oldRead=read().load();
  const newer={...record,revision:4,name:'已保存新内容'};
  assert.equal(read().acceptReceipt({saved:true,executed:false,cursor:3,behavior:newer,policies:[]}),true);
  resolveOld({unit_id:'go2',cursor:1,catalog:{hash:'catalog'},behaviors:[record],records:[record],policies:[]});
  await oldRead;resolveOld=null;
  assert.equal(read().records[0].revision,4,'A read begun before save cannot restore the older record');
  response={...response,cursor:2};await read().load();
  assert.equal(read().records[0].revision,4,'A late lower-cursor snapshot cannot overwrite the receipt');
  assert.equal(read().acceptReceipt({saved:true,executed:false,cursor:4,behavior:{...newer,unit_id:'other'}}),false);
  assert.equal(read().acceptReceipt({saved:true,executed:false,cursor:1,behavior:record}),false);
  assert.equal(read().records[0].name,newer.name);
  const oldScope=read();read('other','new-session');
  assert.equal(oldScope.acceptReceipt({saved:true,executed:false,cursor:99,behavior:{...newer,revision:10}}),false,
    'An old unit/session closure cannot advance the new scope cursor or records');
}
(async()=>{await checkWorkboards();await checkTrainingReceipt();console.log('PASS: base edits use exact workboard/behavior/policy versions, preserve optional event semantics and hidden resource ownership, and merge receipts without stale snapshot rollback.');})()
  .catch(error=>{console.error(error);process.exitCode=1;});
