/* Local presentation checks. No API, model, stored training or device access.
 * NODE_PATH must expose React, ReactDOM and Sucrase, as other UI checks do. */
const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const React=require('react');
const {renderToStaticMarkup}=require('react-dom/server');
const {transform}=require('sucrase');
const BehaviorDraft=require('../app/src/utils/behaviorDraft.js');
const context=vm.createContext({React,window:{},BehaviorDraft});
vm.runInContext(transform(fs.readFileSync('app/src/components/BehaviorMaterials.jsx','utf8'),
  {transforms:['jsx'],production:true}).code,context);
const {BehaviorParameterFields,BehaviorMaterialParameters,BehaviorCapabilityCard,BehaviorKindIcon,BehaviorMaterials}=context.window;
const schema={type:'object',properties:{target_type:{type:'string',enum:['visual','location','coordinate']},
  target:{type:'string'},x:{type:'number'},y:{type:'number'},decision_reason:{type:'string'},
  max_advance_m:{type:'number',title:'本次最大推进距离'},localization_session_id:{type:'string',readOnly:true}},required:['target_type']};
schema.properties=Object.fromEntries(Object.entries(schema.properties).sort(([a],[b])=>a.localeCompare(b)));
const params={target_type:'visual',target:'蓝色杯子',decision_reason:'existing observation'};
const markup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:{kind:'skill',id:'go2_navigate',
  action:'NAVIGATE',label:'导航到目标',schema},value:{params}}));
assert.match(markup,/导航到目标/);
assert.match(markup,/aria-label="目标"/);
assert.match(markup,/data-field="target_type"[\s\S]*data-field="target"/);
assert.doesNotMatch(markup,/最多前进|最大推进距离|max_advance_m|decision_reason|localization_session_id|data-field="[xy]"/);
assert.doesNotMatch(markup,/<details|更多参数/,'Every editable skill parameter is immediately visible.');
assert.doesNotMatch(markup,/width:(100|145)px/,'Empty controls do not reserve fixed text-input widths.');
assert.match(markup,/placeholder="目标"/,'Implicit target fields retain a meaningful Chinese hint.');
assert.match(markup,/<svg/);
let updated;
const card=BehaviorCapabilityCard({item:{kind:'skill',id:'go2_navigate',action:'NAVIGATE',schema},
  value:{params},onChange:value=>{updated=value;}});
const fields=React.Children.toArray(card.props.children).find(child=>child.type===BehaviorParameterFields);
fields.props.onChange('target','绿色杯子');
assert.equal(updated.params.target,'绿色杯子');
assert.equal(updated.params.decision_reason,'existing observation','Hiding an internal parameter must not erase it from an existing definition');
assert.equal(updated.params.target_type,'visual');
assert.equal(updated.params.localization_session_id,undefined,'Visual targets do not acquire coordinate map bindings.');
const move=renderToStaticMarkup(React.createElement(BehaviorParameterFields,{schema:{properties:{
  direction:{type:'string',enum:['forward','turn_left']},distance_m:{type:'number'},angle_deg:{type:'number'},speed:{type:'number'}}},
  compact:true,values:{direction:'turn_left',angle_deg:90}}));
assert.match(move,/前进/);assert.match(move,/左转/);assert.match(move,/角度（度）/);assert.match(move,/速度/);
assert.doesNotMatch(move,/aria-label="距离（米）"|更多/);
const inputFor=(values,spec={type:'string'})=>{
  const fields=BehaviorParameterFields({schema:{properties:{target:spec}},values,compact:true});
  return React.Children.toArray(fields.props.children)[0].props.children[1];
};
const empty=inputFor({}),short=inputFor({target:'杯子'}),long=inputFor({target:'窗台旁边的蓝色杯子'});
assert.equal(empty.props.placeholder,'目标');
assert.equal(empty.props.style.width,short.props.style.width,'A short value uses the same compact space as its hint.');
const widthUnits=control=>Number(control.props.style.width.match(/calc\((\d+)ch/)[1]);
assert(widthUnits(long)>widthUnits(short),'Typing a longer target expands that input.');
const enumSpec={type:'string',enum:['forward','turn_left'],'x-enum-labels':{forward:'前进',turn_left:'向左原地旋转'}};
assert(widthUnits(inputFor({target:'turn_left'},enumSpec))>widthUnits(inputFor({target:'forward'},enumSpec)),
  'Select width follows the current Chinese option rather than the longest option.');
const visibility=renderToStaticMarkup(React.createElement(BehaviorParameterFields,{compact:true,
  schema:{properties:{speed:{type:'number'},max_advance_m:{type:'number'},fixed:{type:'number'},
    readonly:{type:'string',readOnly:true},constant:{type:'string',const:'kept'},_internal:{type:'string'}}},fixed:['fixed']}));
assert.match(visibility,/data-field="speed"/);
assert.doesNotMatch(visibility,/<details|data-field="(?:max_advance_m|fixed|readonly|constant|_internal)"/,
  'Always-visible optional parameters keep the original schema and authority filtering.');
for(const kind of ['state','event','action','skill'])assert.match(renderToStaticMarkup(React.createElement(BehaviorKindIcon,{kind})),/viewBox="0 0 16 16"/);
assert.equal(BehaviorMaterials.parameterLabel('unknown',{},{}),'参数');
assert.equal(BehaviorMaterials.valueLabel('unknown',{enum:['unknown']}),'选项 1');
assert.equal(BehaviorMaterials.label({id:'sensor.sound_detected',label:'sensor.sound_detected'}),'检测到声音');
const userStart={id:'manual',kind:'start',startSource:true,label:'用户请求',description:'由用户启动整个流程'};
const startMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:userStart}));
assert.match(startMarkup,/用户请求/);
assert.match(startMarkup,/由用户启动整个流程/);
assert.match(startMarkup,/role="button"/);
assert.match(startMarkup,/draggable="true"/);
let startChosen=0,startDragged;
const startCard=BehaviorCapabilityCard({item:userStart,onChoose:item=>{startChosen++;assert.equal(item.startSource,true);},onDragStart:(event,item)=>{startDragged=item;}});
startCard.props.onClick({target:{closest:()=>null}});
startCard.props.onKeyDown({target:1,currentTarget:1,key:'Enter',preventDefault(){}});
startCard.props.onDragStart({});
assert.equal(startChosen,2,'The restored user request source supports pointer and keyboard selection.');
assert.equal(startDragged.kind,'start','Dragging retains startup semantics instead of fabricating an observation event.');
const readOnlyStart=BehaviorCapabilityCard({item:userStart,disabled:true,onChoose:()=>startChosen++});
readOnlyStart.props.onClick({target:{closest:()=>null}});
assert.equal(startChosen,2,'Read-only users cannot edit the startup source.');
const messageEvent={id:'peer.message',kind:'event',sources:[{unit_id:'lamp',name:'灯'}]};
const messageValue={params:{source_unit_id:'lamp'},situation:'邀请游戏'};
const messageParameters=renderToStaticMarkup(React.createElement(BehaviorMaterialParameters,{item:messageEvent,value:messageValue}));
assert.match(messageParameters,/消息适用情境/,'Message materials retain their authored situation input.');
const triggerParameters=renderToStaticMarkup(React.createElement(BehaviorMaterialParameters,{item:messageEvent,value:messageValue,showSituation:false}));
assert.doesNotMatch(triggerParameters,/消息适用情境|内容符合|邀请游戏/,'Trigger editors hide unsupported situation input instead of showing an edit that cannot be saved.');
assert.match(triggerParameters,/data-field="source_unit_id"/,'Hiding situation preserves the declared message event fields.');
const eventItem={id:'vision.owner_recognized',kind:'event',label:'识别到主人',available:false,
  availabilityReason:'当前识别服务不可用，暂不能自动触发',schema:{properties:{}},fields:{recognized:'boolean'}};
const unavailable=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:eventItem,value:{params:{recognized:true}}}));
assert.match(unavailable,/当前识别服务不可用，暂不能自动触发/);
assert.match(unavailable,/看到主人/);
assert.doesNotMatch(unavailable,/识别到主人|icon-identity/,'Saved identity events use the same seeing vocabulary and event icon.');
assert.doesNotMatch(unavailable,/aria-disabled="true"/,'Future teachings may be edited while recognition is unavailable.');
let chosen=0;
const disabledCard=BehaviorCapabilityCard({item:eventItem,value:{params:{}},disabled:true,onChoose:()=>chosen++});
disabledCard.props.onClick({target:{closest:()=>null}});
disabledCard.props.onKeyDown({target:1,currentTarget:1,key:'Enter',preventDefault(){}});
assert.equal(chosen,0,'A read-only material cannot change a teaching through pointer or keyboard gestures.');
vm.runInContext(transform(fs.readFileSync('app/src/components/BehaviorBoardVisuals.jsx','utf8'),
  {transforms:['jsx'],production:true}).code,context);
assert.equal(context.window.behaviorTransitionEventLabel(null,{trigger:null},{}),'自动衔接',
  'An internal transition without an event is automatic, never an implicit user request.');
const gestureEvent={id:'vision.hand_gesture',kind:'event',schema:{type:'object',required:['gesture'],properties:{
  gesture:{type:'string',enum:['Closed_Fist','Thumb_Up'],'x-enum-labels':{Closed_Fist:'握拳',Thumb_Up:'点赞'}}}},
  available:false,availabilityReason:'手势模型未加载'};
const gestureMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:gestureEvent,
  value:{params:{gesture:'Thumb_Up'}}}));
assert.match(gestureMarkup,/手势识别/);assert.match(gestureMarkup,/aria-label="手势"/);
assert.match(gestureMarkup,/<option value="Thumb_Up" selected="">点赞<\/option>/);
assert.match(gestureMarkup,/手势模型未加载/);
let gestureChosen;
const gestureCard=BehaviorCapabilityCard({item:gestureEvent,value:{params:{gesture:'Thumb_Up'}},onChoose:value=>{gestureChosen=value;}});
gestureCard.props.onClick({target:{closest:()=>null}});
assert.equal(gestureChosen.id,'vision.hand_gesture');
assert.equal(gestureChosen.params.gesture,'Thumb_Up','Choosing material preserves the selected gesture, even while unavailable.');
const postureEvent={id:'vision.body_posture',kind:'event',schema:{required:['posture'],properties:{
  posture:{type:'string',enum:['standing','both_hands_raised','crouch_to_stand']}}}};
let bodySelection;
const bodyCard=BehaviorCapabilityCard({item:postureEvent,
  value:{params:{posture:'both_hands_raised'}},onChange:value=>{bodySelection=value;}});
React.Children.toArray(bodyCard.props.children).find(child=>child.type===BehaviorParameterFields)
  .props.onChange('posture','crouch_to_stand');
assert.deepEqual(JSON.parse(JSON.stringify(bodySelection)),{variant:postureEvent.id,params:{posture:'crouch_to_stand'}},
  'Crouch-to-stand is one action value in the same observation.');
const bodyMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:postureEvent,
  value:{params:{posture:'crouch_to_stand'}}}));
assert.match(bodyMarkup,/姿态识别/);
assert.match(bodyMarkup,/aria-label="姿态"/);
assert.doesNotMatch(bodyMarkup,/动作识别/);
assert.match(bodyMarkup,/<option value="crouch_to_stand" selected="">蹲后站起<\/option>/);
assert.doesNotMatch(bodyMarkup,/behavior-material__variant|data-field="from"|data-field="to"|原动作|新动作|原姿态/);
const eventLabel=(event,where)=>context.window.behaviorTransitionEventLabel(event,{trigger:{event_id:event.id,where}},{});
assert.equal(eventLabel(gestureEvent,{gesture:'Thumb_Up'}),'点赞');
assert.equal(eventLabel(postureEvent,{posture:'both_hands_raised'}),'双手举起');
assert.equal(eventLabel(postureEvent,{posture:'crouch_to_stand'}),'蹲后站起');
const timerMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:{
  id:'system.timer',kind:'event',schema:{properties:{}}},value:{params:{kind:'once',
  timezone:'Asia/Shanghai',at:'2026-12-02T09:30'}}}));
assert.match(timerMarkup,/定时触发/);
assert.match(timerMarkup,/type="datetime-local"/);
assert.doesNotMatch(timerMarkup,/北京时间|data-field="timezone"|请选择/);
assert.doesNotMatch(timerMarkup,/source_unit_id|data-field="minutes"/);
const sharedEvent={id:'device.action_started',kind:'event',label:'动作开始',schema:{properties:{}},sources:[{
  unit_id:'lamp',name:'智能灯',online:true,actions:[{action:'BLINK',label:'闪烁',events:['device.action_started'],
    params_schema:{type:'object',properties:{r:{type:'integer',minimum:0,maximum:255},
      g:{type:'integer',minimum:0,maximum:255},b:{type:'integer',minimum:0,maximum:255}}}}]}]};
const sourceValue={params:{source_unit_id:'lamp',action:'BLINK',params:{r:0,g:0,b:255}}};
const sharedMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:sharedEvent,value:sourceValue}));
const sharedParameters=renderToStaticMarkup(React.createElement(BehaviorMaterialParameters,{item:sharedEvent,value:sourceValue}));
assert(sharedMarkup.includes(sharedParameters),'The focused editor and capability shelf share the same compact parameter controls.');
assert.match(sharedMarkup,/behavior-capability--event/,'Shared sources use the original event card style.');
assert.match(sharedMarkup,/智能灯/);assert.match(sharedMarkup,/闪烁/);
assert.doesNotMatch(sharedMarkup,/请选择/);
assert.match(sharedMarkup,/data-field="params\.b"/,'Source action filters remain editable inline.');
let sharedUpdate;
const sharedCard=BehaviorCapabilityCard({item:sharedEvent,value:sourceValue,onChange:value=>{sharedUpdate=value;}});
React.Children.toArray(sharedCard.props.children).find(child=>child.type===BehaviorParameterFields).props.onChange('params.b',128);
assert.equal(sharedUpdate.params.params.b,128);
assert.equal(sharedUpdate.params.source_unit_id,'lamp');
let focusedUpdate;
const focusedParameters=BehaviorMaterialParameters({item:sharedEvent,value:sourceValue,onChange:value=>{focusedUpdate=value;}});
React.Children.toArray(focusedParameters.props.children).find(child=>child.type===BehaviorParameterFields).props.onChange('params.b',128);
assert.deepEqual(focusedUpdate,sharedUpdate,'Focused parameter editing retains the same nested event filters as the material card.');
const colorMatching={version:1,colors:[{id:'red',label:'红色',swatch:'#ff0000'},
  {id:'blue',label:'蓝色',swatch:'#0000ff'}]};
const categoryEvent={...sharedEvent,colorMatching};
const categoryMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:categoryEvent,
  value:{params:{source_unit_id:'lamp',action:'BLINK',color:'red'}}}));
assert.match(categoryMarkup,/aria-label="颜色"/);
assert.match(categoryMarkup,/<option value="red" selected="">红色<\/option>/);
assert.match(categoryMarkup,/behavior-event-color/);
assert.doesNotMatch(categoryMarkup,/data-field="params\.[rgb]"/,'New action conditions use named colors instead of RGB inputs.');
const legacyMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:categoryEvent,value:sourceValue}));
assert.match(legacyMarkup,/原精确颜色/);
assert.doesNotMatch(legacyMarkup,/data-field="params\.[rgb]"/,'Legacy RGB is preserved without requiring numeric editing.');
const categoryCard=BehaviorCapabilityCard({item:categoryEvent,value:sourceValue,onChange:value=>{sharedUpdate=value;}});
React.Children.toArray(categoryCard.props.children).find(child=>child.type===BehaviorParameterFields).props.onChange('color','blue');
assert.deepEqual(sharedUpdate.params,{source_unit_id:'lamp',action:'BLINK',color:'blue'});
const parameterColorEvent={...categoryEvent,id:'device.parameter_changed',sources:[{
  unit_id:'lamp',name:'智能灯',parameters:{color:{channels:['r','g','b'],minimum:0,maximum:255}}}]};
const parameterMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:parameterColorEvent,
  value:{params:{source_unit_id:'lamp',parameter:'color',color:'blue'}}}));
assert.match(parameterMarkup,/<option value="blue" selected="">蓝色<\/option>/);
assert.doesNotMatch(parameterMarkup,/data-field="[rgb]"/);
assert.equal(eventLabel(parameterColorEvent,{source_unit_id:'lamp',parameter:'color',color:'red'}),'智能灯变红');
const messageItem={...sharedEvent,id:'peer.message',label:'收到消息'};
const messageMarkup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:messageItem,
  value:{params:{source_unit_id:'lamp'},situation:'希望我提醒'}}));
assert.match(messageMarkup,/aria-label="消息适用情境"/);
assert.match(messageMarkup,/希望我提醒/);
const {BehaviorStateMark}=context.window;
const stateGroups={body_state:['standing','lying','sitting','moving'],life_state:['idle','play','explore','rest'],ism:['OFF','ON','BLINKING']};
const svgOf=markup=>markup.match(/<svg\b[\s\S]*?<\/svg>/)?.[0];
const stateMarkup=props=>renderToStaticMarkup(React.createElement(BehaviorStateMark,props));
const stateIcons=[];
for(const [field,values] of Object.entries(stateGroups))for(const value of values){
  const icon=stateMarkup({field,value}),svg=svgOf(icon);
  assert(svg,`${field}:${value} has an SVG glyph`);
  assert.match(svg,/viewBox="0 0 24 24"/);
  assert.match(svg,/stroke="currentColor"/);
  assert.match(svg,/stroke-width="1\.5"/);
  assert.match(icon,/aria-hidden="true"/,'The adjacent state label supplies the accessible name.');
  assert.doesNotMatch(icon,/data-state-icon="generic"|<animate/,'Known states have static semantic icons.');
  stateIcons.push(svg);
  const item={kind:'state',key:`${field}:${value}`,field,value,label:`状态${value}`};
  const shelf=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item}));
  assert.equal(svgOf(shelf),svg,`${field}:${value} has the same icon in the shelf and board presentation`);
}
assert.equal(new Set(stateIcons).size,11,'All body, life and lamp states remain distinguishable without color or motion.');
for(const props of [{field:'custom_state',value:'standing'},{field:'body_state',value:'idle'},
  {field:'ism',value:'idle'},{field:'life_state',value:'future'},{}]){
  assert.match(stateMarkup(props),/data-state-icon="generic"/,'Unknown states never inherit a familiar icon from another state axis.');
}
assert.match(stateMarkup({view:{type:'robot_pose',pose:'standing'}}),/data-state-icon="body-standing"/,
  'Card-declared posture views remain usable when a compact preview omits the state field.');
assert.match(stateMarkup({view:{type:'light_ring'},value:'ON'}),/data-state-icon="lamp-on"/);
assert.match(stateMarkup({view:{type:'robot_pose',pose:'future'}}),/data-state-icon="robot"/);
const declaredView={type:'robot_pose',pose:'standing'};
const customState={kind:'state',key:'custom:ready',field:'custom',value:'ready',label:'准备就绪'};
assert.match(renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:customState,stateView:declaredView})),
  /data-state-icon="body-standing"/,'The shelf honors the same Card-declared presentation as a canvas node.');
let draggedState;
BehaviorCapabilityCard({item:customState,stateView:declaredView,onDragStart:(event,material)=>{draggedState=material;}})
  .props.onDragStart({});
assert.deepEqual(JSON.parse(JSON.stringify(draggedState)),{...customState,params:{}},
  'A display-only view never leaks into a dragged state or saved behavior.');
vm.runInContext(transform(fs.readFileSync('app/src/components/StatechartParentScene.jsx','utf8'),
  {transforms:['jsx'],production:true}).code,context);
for(const [field,values] of Object.entries(stateGroups))for(const value of values){
  const node={id:'parent',field,value,x:100,y:100};
  const parent=renderToStaticMarkup(React.createElement(context.window.StatechartParentScene,{
    layout:{nodes:[node],edges:[],decisions:[],frame:{x:0,y:0,width:400,height:200},bypasses:{}},
    catalog:{},card:{state_machine:{regions:[]}},records:[],path:[],onBack(){}}));
  assert.equal(svgOf(parent.match(/<div[^>]*data-parent-state="parent"[\s\S]*/)?.[0] || ''),svgOf(stateMarkup({field,value})),
    `${field}:${value} retains its icon in the nested parent canvas`);
}
console.log('PASS shared SVGs including 11 distinct body/life/lamp states across shelf and parent canvas, safe unknown-state fallback, always-visible Chinese parameters, content-sized controls, read-only guards, and preservation of hidden saved values.');
