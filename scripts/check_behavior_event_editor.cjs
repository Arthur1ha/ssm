/* Component-handler regression for event editing on the basic state machine.
 * NODE_PATH must expose sucrase. Fixtures are declarations only; no browser,
 * server, model, saved teaching data or device is used.
 * Run: node scripts/check_behavior_event_editor.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const {transform}=require('sucrase');
const fixturePath=process.env.SSM_CHECK_BEHAVIOR_FIXTURE;
const fixtures=JSON.parse(fixturePath?fs.readFileSync(fixturePath,'utf8'):execFileSync('uv',['run','python','-c',`
import json
from cloud.go2.card import _build_go2_card
from cloud.cards.builder import build_card_from_manifest
from cloud.agents.common.training.catalog import catalog_for
from edge.lamp_contract import FSM_VERSION
dog=_build_go2_card()
lamp=build_card_from_manifest({'unit_id':'test_lamp','name':'测试灯','firmware_ver':'test',
 'agent_type':'actuator','fsm_version':FSM_VERSION,
 'capabilities':[{'action':'SET_STEADY'},{'action':'TURN_OFF'},{'action':'BLINK'}]})
print(json.dumps({name:{'card':card,'catalog':catalog_for(card,source_cards=[dog,lamp])}
 for name,card in [('dog',dog),('lamp',lamp)]}))
`],{encoding:'utf8',env:{...process.env,UV_CACHE_DIR:process.env.UV_CACHE_DIR || '/tmp/ssm-uv-cache'}}));
const plain=value=>JSON.parse(JSON.stringify(value));
const equalDeps=(a,b)=>a && b && a.length===b.length && a.every((value,index)=>Object.is(value,b[index]));

function workspace(fixture,extra={}) {
  const cells=[];
  let cursor=0,changed=false,pending=[],tree;
  const saved=[],executed=[],drafts=[];
  // Host nodes remain plain elements so handlers can be called without DOM or
  // browser layout. State, dependencies and effects retain their React order.
  const React={
    Fragment:Symbol('Fragment'),
    createElement(type,props,...children){return {type,props:{...props,children}};},
    useState(initial){const at=cursor++;if(!(at in cells))cells[at]=typeof initial==='function'?initial():initial;
      return [cells[at],value=>{const next=typeof value==='function'?value(cells[at]):value;
        if(!Object.is(next,cells[at])){cells[at]=next;changed=true;}}];},
    useRef(initial){const at=cursor++;return cells[at] || (cells[at]={current:initial});},
    useMemo(fn,deps){const at=cursor++;if(!equalDeps(cells[at]?.deps,deps))cells[at]={deps,value:fn()};return cells[at].value;},
    useCallback(fn,deps){return React.useMemo(()=>fn,deps);},
    useEffect(fn,deps){const at=cursor++;if(!equalDeps(cells[at]?.deps,deps)){
      const previous=cells[at];cells[at]={deps};pending.push(()=>{previous?.cleanup?.();cells[at].cleanup=fn();});}},
  };
  React.useLayoutEffect=React.useEffect;
  const context=vm.createContext({React,console,window:{addEventListener(){},removeEventListener(){}},
    setTimeout(){return 1;},clearTimeout(){},Icon(){},ResponseCandidateConditions(){},
    continuousVelocityParams(){return {};}});
  for(const file of ['app/src/utils/stateMachine.js','app/src/utils/behaviorDraft.js','app/src/utils/behaviorLayout.js',
    'app/src/components/BehaviorMaterials.jsx','app/src/components/BehaviorBoardVisuals.jsx',
    'app/src/components/BehaviorWorkspace.jsx']) {
    vm.runInContext(transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code,context,{filename:file});
    Object.assign(context,context.window);
  }
  const props={...fixture,canEdit:true,liveState:{body_state:'standing',ism:'OFF'},
    onSave:async payload=>{
      saved.push(plain(payload));
      return {teaching_id:'saved-behavior',revision:(payload.expected_revision || 0)+1,name:payload.name,
        definition:{...context.BehaviorDraft.authorDefinition(payload.definition),reusable:true},
        response_trigger:payload.response_trigger || null,
        response_policy:payload.response_trigger?{policy_id:'saved-policy',revision:(payload.response_policy?.revision || 0)+1}:null};
    },
    onExecute:async payload=>{executed.push(plain(payload));return {result:'ok'};},
    onDraftChange:payload=>drafts.push(payload&&plain(payload)),...extra};
  const render=()=>{
    for(let pass=0;pass<20;pass++){
      cursor=0;pending=[];changed=false;tree=context.BehaviorWorkspace(props);
      const effects=pending;pending=[];effects.forEach(effect=>effect());
      if(!changed)return tree;
    }
    throw new Error('Workspace failed to settle');
  };
  const all=(predicate,node=tree,result=[])=>{
    const visit=value=>{
      if(Array.isArray(value))value.forEach(visit);
      else if(value && typeof value==='object' && value.props){
        if(predicate(value))result.push(value);
        visit(value.props.children);
      }
    };
    visit(node);
    return result;
  };
  const find=(predicate,node)=>{const result=all(predicate,node);assert(result.length,'Expected matching component element');return result[0];};
  const graph=()=>cells.find(value=>value && value.kind && Array.isArray(value.edges) && Array.isArray(value.nodes));
  const click=(node)=>node.props.onClick({stopPropagation(){},target:{closest(){return null;}}});
  const open=id=>{click(find(node=>node.props['data-behavior-edge']===id));render();
    return find(node=>node.props['data-behavior-focus-edge']===id);};
  render();
  return {context,render,all,find,graph,open,click,saved,executed,drafts,props};
}

async function basicEvents(key,action) {
  const ui=workspace(fixtures[key]);
  const original=plain(ui.graph());
  const base=original.edges.find(item=>item.controlTransition?.action===action && item.definition);
  assert(base,'Fixture must expose a trainable base control');
  let focused=ui.open(base.id);
  assert(!ui.all(node=>node.props.children?.includes('编排为行为')).length,
    'Editing must not require a separate conversion-to-behavior action');
  let select=ui.find(node=>node.type==='select' && node.props['data-field']==='event',focused);
  assert.equal(select.props.disabled,false,'Trainable base events are editable by an administrator');
  assert.equal(select.props.value,'manual');
  select.props.onChange({target:{value:'device.state_changed'}});ui.render();
  focused=ui.find(node=>node.props['data-behavior-focus-edge']===base.id);
  const edited=ui.graph().edges.find(item=>item.id===base.id);
  assert(edited.editing && edited.dirty);
  assert.equal(edited.response_trigger.event_id,'device.state_changed');
  assert.equal(edited.definition.trigger,null,'The external start event stays outside the behavior definition');
  assert.deepEqual(plain(ui.graph().edges.filter(item=>item.id!==base.id)),original.edges.filter(item=>item.id!==base.id),
    'Editing one base transition never edits neighbouring controls');
  const fields=ui.find(node=>node.type===ui.context.BehaviorParameterFields && node.props.eventFields,focused);
  fields.props.onChange('value',key==='dog'?'BLINKING':'online');ui.render();
  const draft=ui.drafts.at(-1);
  assert.equal(draft.response_trigger.where.value,key==='dog'?'BLINKING':'online');
  assert.equal(draft.definition.trigger,null);
  assert.equal(draft.definition.steps.length,1,'Draft context contains just this base control');
  const save=ui.find(node=>node.props['aria-label']==='保存状态机');
  assert.equal(save.props.disabled,false,'A complete edited base transition has a save action: '+JSON.stringify(draft.issues));
  await save.props.onClick();ui.render();
  assert.equal(ui.saved.length,1);
  assert.deepEqual(ui.saved[0].response_trigger,draft.response_trigger);
  assert.equal(ui.saved[0].definition.trigger,null);
  assert.equal(ui.executed.length,0,'Editing and saving events never performs a physical action');
  const associated=ui.graph().edges.find(item=>item.id===base.id);
  assert.equal(associated.response_policy.policy_id,'saved-policy','Further edits retain the precise saved policy identity');
  assert.deepEqual(plain(associated.response_trigger),draft.response_trigger,
    'The event remains visible after receiving the saved behavior and policy');
  focused=ui.open(base.id);
  const savedFields=ui.find(node=>node.type===ui.context.BehaviorParameterFields && node.props.eventFields,focused);
  savedFields.props.onChange('value',key==='dog'?'ON':'connecting');ui.render();
  await ui.find(node=>node.props['aria-label']==='保存状态机').props.onClick();ui.render();
  assert.equal(ui.saved[1].expected_revision,1);
  assert.equal(ui.saved[1].response_policy.policy_id,'saved-policy');
  assert.equal(ui.saved[1].response_policy.revision,1,'A second save updates the exact existing policy version');
  assert.equal(ui.graph().edges.find(item=>item.id===base.id).revision,2);
  assert.equal(ui.graph().edges.find(item=>item.id===base.id).response_policy.revision,2);
  focused=ui.open(base.id);
  select=ui.find(node=>node.type==='select' && node.props['data-field']==='event',focused);
  select.props.onChange({target:{value:'manual'}});ui.render();
  assert.equal(ui.graph().edges.find(item=>item.id===base.id).response_trigger,null,
    'Returning to user requests removes the external start event');
  const manualDraft=ui.drafts.at(-1);
  assert.equal(manualDraft.response_policy.policy_id,'saved-policy',
    'Removing a saved trigger retains the policy version for its atomic removal');
  assert.equal(manualDraft.response_trigger,null);
  await ui.find(node=>node.props['aria-label']==='保存状态机').props.onClick();ui.render();
  assert.equal(ui.saved.length,3);
  assert.equal(ui.saved[2].expected_revision,2);
  assert.equal(ui.saved[2].response_trigger,null);
  assert.equal(ui.saved[2].response_policy.policy_id,'saved-policy');
  assert.equal(ui.saved[2].response_policy.revision,2);
  assert.equal(ui.graph().edges.find(item=>item.id===base.id).response_policy,null,
    'A confirmed manual-only save clears the removed policy identity');
  return ui;
}

function materialEvents() {
  const ui=workspace(fixtures.dog);
  const original=plain(ui.graph());
  const base=original.edges.find(item=>item.controlTransition?.action==='Hello');
  let focused=ui.open(base.id);
  const card=ui.find(node=>node.type===ui.context.BehaviorCapabilityCard && node.props.item.id==='vision.hand_gesture');
  card.props.onChoose({...card.props.item,params:ui.context.BehaviorDraft.eventDefaults(card.props.item)});ui.render();
  focused=ui.find(node=>node.props['data-behavior-focus-edge']===base.id);
  ui.click(focused);ui.render();
  let edited=ui.graph().edges.find(item=>item.id===base.id);
  assert.equal(edited.response_trigger.event_id,'vision.hand_gesture',
    'Placing an event capability on the base transition uses the same external-trigger editing path');
  assert.equal(edited.definition.trigger,null);
  const action=ui.find(node=>node.type===ui.context.BehaviorCapabilityCard
    && node.props.item.kind!=='event' && node.props.item.action==='Dance1');
  action.props.onChoose({...action.props.item,params:{}});ui.render();
  focused=ui.find(node=>node.props['data-behavior-focus-edge']===base.id);
  ui.click(focused);ui.render();
  edited=ui.graph().edges.find(item=>item.id===base.id);
  assert.equal(edited.definition.steps.length,2,'Actions can be appended directly without a conversion button');
  assert.equal(edited.response_trigger.event_id,'vision.hand_gesture','Appending an action retains its external policy event');
  assert.equal(edited.definition.trigger,null);
  assert.equal(ui.executed.length,0);
}

function internalEvents() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const transition=fixture.catalog.transitions.find(item=>item.action==='Hello');
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],reusable:true,
    graph:{entry:'start',terminals:['end'],nodes:[{id:'start',field:transition.state_field,value:transition.src},
      {id:'end',field:transition.state_field,value:B.endState(transition)}],
      transitions:[{id:'internal-edge',source:'start',target:'end',trigger:null,conditions:[],steps:[B.stepFor(transition)]}]}};
  const ui=workspace(fixture,{record:{teaching_id:'graph',revision:1,name:'内部事件',definition}});
  let focused=ui.open('internal-edge');
  let select=ui.find(node=>node.props['aria-label']==='内部触发事件',focused);
  assert(!ui.all(node=>node.type==='option' && node.props.value==='system.timer',select).length,
    'Internal transitions do not introduce external scheduler events');
  select.props.onChange({target:{value:'vision.hand_gesture'}});ui.render();
  const graph=ui.graph();
  assert.equal(graph.edges[0].definition.trigger.event_id,'vision.hand_gesture');
  assert.equal(graph.edges[0].response_trigger,undefined,
    'Internal events remain attached to their own graph transition');
  const draft=ui.drafts.at(-1);
  assert.equal(draft.definition.graph.transitions[0].trigger.event_id,'vision.hand_gesture');
  assert.equal(draft.response_trigger,undefined);
}

function manualOnly() {
  const ui=workspace(fixtures.dog);
  const base=ui.graph().edges.find(item=>item.controlTransition?.velocity_control);
  assert(base && !base.definition);
  const focused=ui.open(base.id);
  const controls=ui.all(node=>node.type==='select' && node.props['data-field']==='event',focused);
  assert(!controls.length || controls.every(node=>node.props.disabled),
    'Continuous manual controls do not gain autonomous event authoring');
  assert(!ui.all(node=>node.props['aria-label']==='保存状态机').length);
}

(async()=>{
  await basicEvents('dog','Hello');
  await basicEvents('lamp','BLINK');
  materialEvents();internalEvents();manualOnly();
  console.log('PASS: real workspace handlers edit basic events, preserve pure behavior content and exact policy identity, save one transition, clear manual triggers, and retain internal graph events.');
})().catch(error=>{console.error(error);process.exitCode=1;});
