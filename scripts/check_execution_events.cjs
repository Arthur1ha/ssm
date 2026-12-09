/* Execution event authoring and readable projection fixtures only.
 * No API, model, saved configuration, runtime assets or devices are accessed.
 * NODE_PATH must expose React, ReactDOM and Sucrase.
 * Run: node scripts/check_execution_events.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const React=require('react'),{renderToStaticMarkup}=require('react-dom/server');
const {transform}=require('sucrase');
const context=vm.createContext({React,window:{}});
for(const file of ['app/src/utils/behaviorDraft.js','app/src/components/BehaviorMaterials.jsx',
  'app/src/components/BehaviorBoardVisuals.jsx','app/src/hooks/useTraining.js']) {
  vm.runInContext(transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code,context,{filename:file});
  Object.assign(context,context.window);
}
const {BehaviorDraft:B,BehaviorMaterials:M,BehaviorCapabilityCard,BehaviorParameterFields}=context.window;
const plain=value=>JSON.parse(JSON.stringify(value));
const sources=[{unit_id:'go2',name:'皮皮狗',online:true,executions:[
  {execution_kind:'behavior',execution_id:'shared-id',name:'迎宾',revision:2},
  {execution_kind:'task',execution_id:'shared-id',name:'巡逻',revision:3}]},
  {unit_id:'lamp',name:'台灯',online:false,executions:[
    {execution_kind:'task',execution_id:'light-show',name:'晚间灯光',revision:1}]},
  {unit_id:'empty',name:'未教导设备',online:true,executions:[]}];
const event={id:'device.execution',name:'执行过程',kind:'event',sources,fields:{
  source_unit_id:'string',execution_kind:'string',execution_id:'string',phase:'string'}};
const catalog={events:[event],event_sources:sources,transitions:[],state_fields:{}};
assert.equal(M.label(event),'执行过程');
const peerGroup=B.eventGroups([event]);
assert.equal(peerGroup.length,1);assert.equal(peerGroup[0].id,'peer');
assert.equal(peerGroup[0].items.length,1,'Lifecycle phases remain one event material.');

let where=B.eventDefaults(event);
assert.deepEqual(plain(where),{source_unit_id:'go2',execution_kind:'behavior',execution_id:'shared-id',phase:'started'});
const schema=B.eventSpec(event,where).schema;
assert.deepEqual(plain(Object.keys(schema.properties)),['source_unit_id','execution_ref','phase']);
assert.deepEqual(plain(M.visibleFields(schema).map(([key])=>key)),['source_unit_id','execution_ref','phase']);
assert.deepEqual(plain(schema.properties.execution_ref['x-enum-groups']),[
  {label:'行为',values:['behavior:shared-id']},{label:'任务',values:['task:shared-id']}]);
let changed;
function controls(params=where,disabled=false) {
  const card=BehaviorCapabilityCard({item:event,value:{params},disabled,onChange:value=>{changed=plain(value);}});
  const fields=React.Children.toArray(card.props.children).find(child=>child.type===BehaviorParameterFields);
  const children=React.Children.toArray(BehaviorParameterFields(fields.props).props.children);
  const control=key=>children.find(child=>child.props['data-param-key']===key).props.children[1];
  return {card,fields,control};
}
const markup=params=>renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:event,value:{params}}));
const initial=markup(where);
for(const label of ['来源设备','行为／任务','阶段'])assert(initial.includes(`aria-label="${label}"`));
assert.equal((initial.match(/<select/g)||[]).length,3,'Only the three approved parameter controls are exposed.');
assert.match(initial,/<optgroup label="行为">[\s\S]*迎宾[\s\S]*<\/optgroup>/);
assert.match(initial,/<optgroup label="任务">[\s\S]*巡逻[\s\S]*<\/optgroup>/);
assert.doesNotMatch(initial,/data-field="execution_kind"|data-field="execution_id"|成功完成/);
assert.match(initial,/台灯（离线）/,'Offline source labels retain the current directory status.');

for(const [phase,label] of Object.entries({started:'开始',ended:'结束',failed:'失败',cancelled:'取消'})) {
  const choice=controls(where);
  choice.control('phase').props.onChange({target:{value:phase}});
  assert.equal(changed.params.phase,phase);
  assert.equal(changed.params.execution_kind,'behavior');
  const trigger={event_id:event.id,where:changed.params};
  assert.equal(context.trainingSharedEventText(trigger,catalog),`皮皮狗 · 迎宾 · ${label}`);
  assert.equal(context.behaviorTransitionEventLabel(event,{trigger},catalog),`皮皮狗 · 迎宾 · ${label}`);
  assert.deepEqual(plain(B.parameterIssues(B.eventSpec(event,changed.params).schema,
    B.eventValues(event,changed.params))),[]);
}
controls(where).control('execution_ref').props.onChange({target:{value:'task:shared-id'}});
assert.deepEqual(changed.params,{source_unit_id:'go2',execution_kind:'task',execution_id:'shared-id',phase:'started'});
assert.equal(context.trainingSharedEventText({event_id:event.id,where:changed.params},catalog),'皮皮狗 · 巡逻 · 开始');
const selected=B.setTrigger({steps:[],origins:['user_delegated']},event,changed.params,catalog);
assert.deepEqual(plain(selected.trigger.where),changed.params);
assert(!JSON.stringify(selected).includes('execution_ref'),'Presentation selector values never enter persisted definitions.');
assert.deepEqual(plain(B.eventValues(event,selected.trigger.where)),{
  source_unit_id:'go2',phase:'started',execution_ref:'task:shared-id'});

const cancelled={...where,phase:'cancelled'};
controls(cancelled).control('source_unit_id').props.onChange({target:{value:'lamp'}});
assert.deepEqual(changed.params,{phase:'cancelled',source_unit_id:'lamp',execution_kind:'task',execution_id:'light-show'});
assert(!JSON.stringify(changed.params).includes('shared-id'),'Changing source clears the old object selection.');
controls(cancelled).control('source_unit_id').props.onChange({target:{value:'empty'}});
assert.deepEqual(changed.params,{phase:'cancelled',source_unit_id:'empty'});
assert.match(markup(changed.params),/暂无可引用的行为或任务/);
assert(B.parameterIssues(B.eventSpec(event,changed.params).schema,B.eventValues(event,changed.params)).length,
  'A source without saved executions cannot form a valid predicate.');

for(const broken of [{...where,execution_id:'removed'}, {...where,source_unit_id:'removed'}, {...where,phase:'old-phase'}]) {
  assert.deepEqual(plain(B.eventSelection(event,broken)),broken,'Reading invalid references never silently substitutes another predicate.');
  const html=markup(broken);
  assert.match(html,/<option value="[^"]+" disabled="" selected="">原[^<]*已不可用<\/option>/);
  assert(context.trainingSharedEventText({event_id:event.id,where:broken},catalog).includes('已不可用'));
  assert(B.parameterIssues(B.eventSpec(event,broken).schema,B.eventValues(event,broken)).length);
}
const renamed=plain(catalog);
renamed.event_sources[0].executions[0].name='门口迎宾';
assert.equal(context.trainingSharedEventText({event_id:event.id,where},renamed),'皮皮狗 · 门口迎宾 · 开始');
for(const key of ['source_unit_id','execution_ref','phase'])assert.equal(controls(where,true).control(key).props.disabled,true);
console.log('PASS: one execution event, three controls, grouped behavior/task selection, all phases, wire roundtrip, source changes, invalid references and shared labels.');
