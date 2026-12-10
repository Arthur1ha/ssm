/* Readable teaching predicates from current Card schemas. No API/model/device.
 * NODE_PATH must expose React and sucrase. Run from the repository root. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const {transform}=require('sucrase');
const context=vm.createContext({window:{},React:require('react')});
for(const file of ['app/src/utils/behaviorDraft.js','app/src/hooks/useTraining.js','app/src/utils/responsePolicies.js']) {
  vm.runInContext(transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code,context);
  Object.assign(context,context.window);
}
const catalog={presentation:{actions:{Dance1:'跳舞'}},transitions:[{id:'dance',action:'Dance1',state_field:'body_state',
  src:'standing',dst:'dancing1',completion_state:'standing',source_label:'站立',destination_label:'舞蹈1'}],events:[
  {id:'vision.body_posture',name:'姿态识别',parameter_labels:{posture:'姿态'},params_schema:{properties:{
    posture:{type:'string','x-enum-labels':{crouching:'下蹲',standing:'站立'}}}}},
  {id:'vision.target_presence',name:'看到物品',parameter_labels:{target:'目标'},fields:{target:'string',detected:'boolean'}},
  {id:'peer.message',name:'同伴消息'},
  {id:'device.action_completed',name:'动作完成'},
  {id:'device.parameter_changed',name:'参数变化'},
  {id:'system.timer',name:'定时'}],
  state_fields:{body_state:{label:'身体',labels:{standing:'站立',sitting:'坐下'}}},
  event_sources:[{unit_id:'lamp',name:'台灯',parameters:{color:{},brightness:{}},actions:[{
    action:'BLINK',label:'闪烁',events:['device.action_completed'],params_schema:{properties:{
      r:{type:'integer'},g:{type:'integer'},b:{type:'integer'},brightness:{type:'integer'},count:{type:'integer'}}}}]}],
  color_matching:{colors:[{id:'purple',label:'紫色',swatch:'#ff00ff'}]}};
const text=(event_id,where)=>context.trainingSharedEventText({event_id,where},catalog);
assert.equal(text('vision.body_posture',{posture:'crouching'}),'姿态识别（姿态：下蹲）');
assert.notEqual(text('vision.body_posture',{posture:'standing'}),text('vision.body_posture',{posture:'crouching'}),
  'Two predicates of the same event must remain distinguishable');
assert.match(text('vision.target_presence',{target:'杯子',detected:false}),/目标：杯子.*否/,
  'False predicates cannot disappear from readable text');
assert.match(text('peer.message',{source_unit_id:'lamp',situation:'请求安静'}),/台灯.*请求安静/,
  'Message context survives the short event sentence');
const action=text('device.action_completed',{source_unit_id:'lamp',action:'BLINK',color:'purple',params:{brightness:42,count:3}});
for(const detail of ['台灯','闪烁','紫色','3次','亮度：42'])assert(action.includes(detail),detail);
const exactColor=text('device.parameter_changed',{source_unit_id:'lamp',parameter:'color',r:1,g:2,b:3});
for(const detail of ['红色：1','绿色：2','蓝色：3'])assert(exactColor.includes(detail),detail);
assert.match(text('system.timer',{kind:'daily',time:'09:15',timezone:'Asia/Shanghai'}),/09:15.*Asia\/Shanghai/);
assert.equal(context.trainingConditionsText([{field:'body_state',op:'in',value:['standing','sitting']},
  {field:'requester_is_owner',op:'eq',value:false}],catalog),'身体为站立或坐下且请求者不是主人');
assert.match(text('event.no_longer_declared',{target:'杯子'}),/事件待同步.*杯子/,
  'Unavailable Card labels must not erase the saved predicate');
const behavior={definition:{steps:[{transition_ids:['dance'],defaults:{},
  conditions:[{field:'body_state',op:'eq',value:'standing'}]}]}};
const sentence=context.trainingRuleSentence(behavior,catalog);
assert(sentence.includes('身体为站立')&&sentence.includes('跳舞')&&!sentence.includes('切换到舞蹈1'),
  'Behavior summaries retain explicit guards and name the action rather than its transient telemetry state');
assert.equal(context.ResponsePolicies.actionText(behavior,catalog),sentence.replace(/^调用此行为时，/,'').replace(/。$/,''),
  'The library and confirmation share the same executable description');
console.log('PASS: shared teaching descriptions preserve local/shared event parameters, conditions, false values and timezones.');
const graphRecord={teaching_id:'waiting-library',revision:2,name:'旧迎宾',desired_status:'enabled',definition:{steps:[],graph:{
  entry:'first',nodes:[{id:'first',field:'body_state',value:'standing'}],transitions:[
    {id:'start',source:'first',target:'first',trigger:{event_id:'vision.person_presence',where:{detected:true}},steps:[]}]}}};
const before=JSON.stringify(graphRecord);
const needsSync=context.trainingCanvasRecords({records:[graphRecord],policies:[]})[0];
assert.equal(needsSync.draft_dirty,true);assert.equal(needsSync.entry_sync_required,true);
assert.equal(JSON.stringify(graphRecord),before,'Read projections do not migrate saved data');
const compiled={...graphRecord,entry_policy_ids:['owned-listener']},listener={policy_id:'owned-listener',desired_status:'enabled',
  definition:{trigger:graphRecord.definition.graph.transitions[0].trigger,candidates:[{teaching_id:graphRecord.teaching_id,entry_node:'first'}]}};
assert.equal(context.trainingCanvasRecords({records:[compiled],policies:[listener]})[0].entry_sync_required,undefined);
assert.equal(context.trainingCanvasRecords({records:[graphRecord],policies:[],boards:[{behavior_id:graphRecord.teaching_id}]})[0],graphRecord,
  'Task-owned roots retain their own workboard synchronization projection');
console.log('PASS: an old standalone graph without derived listeners offers explicit resave without mutating saved definitions.');
