/* Local presentation checks. No API, model, stored training or device access.
 * NODE_PATH must expose React, ReactDOM and Sucrase, as other UI checks do. */
const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const React=require('react');
const {renderToStaticMarkup}=require('react-dom/server');
const {transform}=require('sucrase');
const context=vm.createContext({React,window:{},BehaviorDraft:{eventDefaults:()=>({recognized:true}),schemaDefaults:()=>({})}});
vm.runInContext(transform(fs.readFileSync('app/src/components/BehaviorMaterials.jsx','utf8'),
  {transforms:['jsx'],production:true}).code,context);
const {BehaviorParameterFields,BehaviorCapabilityCard,BehaviorKindIcon,BehaviorMaterials}=context.window;
const schema={type:'object',properties:{target:{type:'string'},decision_reason:{type:'string'},
  max_advance_m:{type:'number'},localization_session_id:{type:'string',readOnly:true}},required:['target']};
const params={target:'蓝色杯子',decision_reason:'existing observation',localization_session_id:'original-session'};
const markup=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:{kind:'skill',id:'visual',
  action:'VISUAL_NAVIGATE',label:'视觉目标导航',schema},value:{params}}));
assert.match(markup,/视觉导航/);
assert.match(markup,/aria-label="目标"/);
assert.match(markup,/最多前进（米）/);
assert.doesNotMatch(markup,/decision_reason|localization_session_id|视觉目标导航/);
assert.doesNotMatch(markup,/<details|更多参数/,'Every editable skill parameter is immediately visible.');
assert.doesNotMatch(markup,/width:(100|145)px/,'Empty controls do not reserve fixed text-input widths.');
assert.match(markup,/placeholder="目标"/,'Implicit target fields retain a meaningful Chinese hint.');
assert.match(markup,/<svg/);
let updated;
const card=BehaviorCapabilityCard({item:{kind:'skill',id:'visual',action:'VISUAL_NAVIGATE',schema},
  value:{params},onChange:value=>{updated=value;}});
const fields=React.Children.toArray(card.props.children).find(child=>child.type===BehaviorParameterFields);
fields.props.onChange('target','绿色杯子');
assert.equal(updated.params.target,'绿色杯子');
assert.equal(updated.params.decision_reason,'existing observation','Hiding an internal parameter must not erase it from an existing definition');
assert.equal(updated.params.localization_session_id,'original-session');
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
assert.match(visibility,/data-field="speed"/);assert.match(visibility,/data-field="max_advance_m"/);
assert.doesNotMatch(visibility,/<details|data-field="(?:fixed|readonly|constant|_internal)"/,
  'Always-visible optional parameters keep the original schema and authority filtering.');
for(const kind of ['state','identity','event','action','skill'])assert.match(renderToStaticMarkup(React.createElement(BehaviorKindIcon,{kind})),/viewBox="0 0 16 16"/);
assert.equal(BehaviorMaterials.parameterLabel('unknown',{},{}),'参数');
assert.equal(BehaviorMaterials.valueLabel('unknown',{enum:['unknown']}),'选项 1');
assert.equal(BehaviorMaterials.label({id:'sensor.sound_detected',label:'sensor.sound_detected'}),'检测到声音');
const eventItem={id:'owner',kind:'event',label:'识别到主人',available:false,
  availabilityReason:'当前识别服务不可用，暂不能自动触发',schema:{properties:{}},fields:{recognized:'boolean'}};
const unavailable=renderToStaticMarkup(React.createElement(BehaviorCapabilityCard,{item:eventItem,value:{params:{recognized:true}}}));
assert.match(unavailable,/当前识别服务不可用，暂不能自动触发/);
assert.doesNotMatch(unavailable,/aria-disabled="true"/,'Future teachings may be edited while recognition is unavailable.');
let chosen=0;
const disabledCard=BehaviorCapabilityCard({item:eventItem,value:{params:{}},disabled:true,onChoose:()=>chosen++});
disabledCard.props.onClick({target:{closest:()=>null}});
disabledCard.props.onKeyDown({target:1,currentTarget:1,key:'Enter',preventDefault(){}});
assert.equal(chosen,0,'A read-only material cannot change a teaching through pointer or keyboard gestures.');
console.log('PASS shared SVGs, always-visible Chinese parameters, content-sized inputs/selects, event availability hints, read-only material guards, and preservation of hidden saved values.');
