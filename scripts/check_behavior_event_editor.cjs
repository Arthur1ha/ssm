/* Component-handler regression for protected base controls and behavior event editing.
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
  const timers=new Map();let timerId=0;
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
    useId(){const at=cursor++;return cells[at] || (cells[at]='instance-'+at);},
    useMemo(fn,deps){const at=cursor++;if(!equalDeps(cells[at]?.deps,deps))cells[at]={deps,value:fn()};return cells[at].value;},
    useCallback(fn,deps){return React.useMemo(()=>fn,deps);},
    useEffect(fn,deps){const at=cursor++;if(!equalDeps(cells[at]?.deps,deps)){
      const previous=cells[at];cells[at]={deps};pending.push(()=>{previous?.cleanup?.();cells[at].cleanup=fn();});}},
  };
  React.useLayoutEffect=React.useEffect;
  const context=vm.createContext({React,console,window:{addEventListener(){},removeEventListener(){}},
    ELK:require('../app/vendor/elk.bundled.js'),
    setTimeout(fn,delay){const id=++timerId;timers.set(id,{fn,delay});return id;},clearTimeout(id){timers.delete(id);},Icon(){},ResponseCandidateConditions(){},
    continuousVelocityParams(){return {};}});
  for(const file of ['app/src/utils/stateMachine.js','app/src/utils/behaviorDraft.js','app/src/utils/behaviorLayout.js','app/src/utils/statechart.js','app/src/utils/responsePolicies.js',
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
  const settleLayout=async()=>{
    for(let pass=0;pass<20;pass++){
      const layouts=[...timers].filter(([,timer])=>timer.delay===80);if(!layouts.length)return;
      for(const [id,timer] of layouts){timers.delete(id);await timer.fn();}render();
    }
    throw new Error('Workspace layout failed to settle');
  };
  render();
  return {context,render,all,find,graph,open,click,saved,executed,drafts,props,settleLayout};
}

async function editableBase(key,action) {
  const fixture=fixtures[key],declaration=plain(fixture),controls=[],writes=[],removals=[];
  const eventId=key==='lamp'?'sensor.sound_detected':'vision.hand_gesture';
  let ui;
  const uiProps={baseControlsReady:true,baseControlEdits:[],controlContext:{offline:true,stale:true},
    liveState:{body_state:'standing',ism:'OFF',available_manual_actions:['Hello'],available_actions:['Hello','BLINK']},
    onControl:async value=>controls.push(plain(value)),
    onSaveBaseControl:async payload=>{
      writes.push(plain(payload));
      const revision=(payload.expected_revision || 0)+1;
      const record={teaching_id:'base-user-'+key,revision,name:payload.name,definition:plain(payload.definition),layout:plain(payload.layout)};
      const board={board_id:'base-board-'+key,revision,source_transition_id:payload.source_transition_id,behavior_id:record.teaching_id,policy_ids:payload.external_trigger?['event-entry']:[]};
      const policies=payload.external_trigger?[{policy_id:'event-entry',desired_status:'enabled',definition:{trigger:plain(payload.external_trigger),candidates:[{teaching_id:record.teaching_id}]}}]:[];
      ui.props.baseControlEdits=[{source_transition_id:payload.source_transition_id,board,record,policies}];
      return {board,record,policies};
    },
    onRemoveBaseControl:async(sourceId,expected)=>{removals.push({sourceId,expected:plain(expected)});ui.props.baseControlEdits=[];return true;},
  };
  ui=workspace(fixture,uiProps);
  await ui.settleLayout();
  const original=plain(ui.graph()),base=original.edges.find(item=>item.controlTransition?.action===action && item.definition);
  assert(base,'Fixture must expose a trainable native control');
  let focused=ui.open(base.id);
  assert.equal(ui.find(node=>node.props['aria-label']==='触发事件',focused).props.value,'',
    'Trainable base controls use the same optional event editor without needing a live connection');
  assert.equal(ui.all(node=>node.props.eventFields,focused).length,0);
  assert.equal(ui.all(node=>node.props['data-behavior-port']).length,0,'Editing an overlay never unlocks native ports');
  assert.equal(ui.all(node=>node.props['aria-label']==='保存状态机').length,0,'Opening a control does not make a draft');
  assert.equal(ui.graph().dirty,false);
  assert.equal(ui.context.behaviorBoardUpdateDefinition(ui.graph(),base.id,{steps:[]},{}),ui.graph(),
    'An unpromoted native graph still rejects arbitrary definition mutation');
  ui.find(node=>node.props['aria-label']==='触发事件',focused).props.onChange({target:{value:eventId}});ui.render();
  const edited=ui.graph().edges.find(item=>item.id===base.id);
  assert.equal(edited.base_source_transition_id,base.controlTransition.id);
  assert.equal(edited.response_trigger.event_id,eventId);
  assert(edited.dirty && edited.editing);
  assert.equal(controls.length,0);assert.equal(ui.executed.length,0);assert.equal(writes.length,0);
  assert.deepEqual(plain(fixture),declaration,'Editing the overlay preserves the source Card and catalog');
  focused=ui.open(base.id);
  const actionSelect=ui.find(node=>node.props['data-field']==='action',focused);
  const alternatives=ui.all(node=>node.type==='option' && node.props.value!==actionSelect.props.value,actionSelect);
  assert(alternatives.length,'Native control editor offers compatible replacement actions');
  actionSelect.props.onChange({target:{value:alternatives[0].props.value}});ui.render();
  const replacement=ui.graph().edges.find(item=>item.id===base.id);
  assert.equal(replacement.base_source_transition_id,base.controlTransition.id,'Replacing an action keeps the original native source identity');
  assert.notEqual(replacement.definition.steps[0].transition_ids[0],base.definition.steps[0].transition_ids[0]);
  assert.equal(replacement.response_trigger.event_id,eventId);
  const expectedAction=replacement.definition.steps[0].transition_ids[0];
  const save=ui.find(node=>node.props['aria-label']==='保存状态机');
  assert.equal(save.props.disabled,false,'Offline editing still allows valid user configuration to be saved');
  await save.props.onClick();ui.render();
  assert.equal(writes.length,1);
  const payload=writes[0],flow=payload.definition.graph;
  assert.equal(payload.source_transition_id,base.controlTransition.id);
  assert.equal(flow.transitions.length,1,'Saving one control does not persist the other native controls');
  assert.equal(flow.nodes.length,2);
  assert.equal(flow.transitions[0].steps[0].transition_ids[0],expectedAction);
  assert.equal(flow.transitions[0].trigger.event_id,eventId);
  assert.equal(payload.external_trigger.event_id,eventId);
  assert.equal(ui.graph().kind,'base','Saving does not navigate away from the base canvas');
  assert.equal(ui.graph().dirty,false);
  focused=ui.open(base.id);
  await ui.find(node=>node.props['data-behavior-play']===base.id,focused).props.onClick({stopPropagation(){}});
  await Promise.resolve();await Promise.resolve();ui.render();
  assert.equal(ui.executed.length,1);assert.equal(ui.executed[0].definition.graph,undefined,
    'The triangle tests the selected action sequence rather than starting the saved event graph');
  assert.equal(ui.executed[0].definition.trigger,null);
  assert.equal(ui.executed[0].definition.steps[0].transition_ids[0],expectedAction);
  assert.equal(controls.length,0);
  const reloaded=workspace(fixture,{...uiProps,baseControlEdits:plain(ui.props.baseControlEdits)});
  await reloaded.settleLayout();
  let reopened=reloaded.open(base.id);
  assert.equal(reloaded.find(node=>node.props['aria-label']==='触发事件',reopened).props.value,eventId);
  assert.equal(reloaded.graph().edges.find(item=>item.id===base.id).definition.steps[0].transition_ids[0],expectedAction);
  assert.equal(reloaded.saved.length,0);assert.equal(reloaded.executed.length,0);
  // A late external revision must not replace the content/revision the user is editing.
  focused=ui.open(base.id);
  ui.find(node=>node.props['aria-label']==='触发事件',focused).props.onChange({target:{value:''}});ui.render();
  const seen=plain(ui.props.baseControlEdits[0]);
  ui.props.baseControlEdits=[{...seen,board:{...seen.board,revision:20},record:{...seen.record,revision:20}}];ui.render();
  assert.equal(ui.graph().edges.find(item=>item.id===base.id).base_record.revision,1);
  assert.equal(ui.graph().edges.find(item=>item.id===base.id).response_trigger,null);
  const secondSave=ui.find(node=>node.props['aria-label']==='保存状态机');
  assert.equal(secondSave.props.disabled,false,secondSave.props.title || 'Second save should remain valid');
  await secondSave.props.onClick();ui.render();
  assert.equal(writes[1].expected_revision,1,'Saving a stale draft carries its observed record revision');
  assert.equal(writes[1].board_revision,1);
  assert.equal(writes[1].external_trigger,null);
  assert.equal(writes[1].definition.graph.transitions[0].trigger,null,'No event removes external and internal trigger together');
  focused=ui.open(base.id);
  ui.find(node=>node.props['aria-label']==='删除转换编排',focused).props.onClick({stopPropagation(){}});
  await Promise.resolve();await Promise.resolve();await Promise.resolve();ui.render();
  assert.equal(removals.length,1);
  assert.deepEqual(removals[0],{sourceId:base.controlTransition.id,expected:{board_id:'base-board-'+key,board_revision:2,teaching_id:'base-user-'+key,expected_revision:2}});
  assert.equal(ui.graph().edges.find(item=>item.id===base.id).base_source_transition_id,undefined,'Deletion restores the original native projection');
  assert.deepEqual(plain(fixture),declaration);
  const notReady=workspace(fixture,{baseControlsReady:false});
  await notReady.settleLayout();
  assert.equal(notReady.find(node=>node.props['aria-label']==='触发事件',notReady.open(base.id)).props.disabled,true);
  return ui;
}

async function baseBatchSaveKeepsConcurrentEdits() {
  const writes=[];let ui;
  ui=workspace(fixtures.lamp,{baseControlsReady:true,baseControlEdits:[],onSaveBaseControl:async payload=>{
    writes.push(plain(payload));
    if(writes.length===2)throw new Error('second control save failed');
    const revision=(payload.expected_revision || 0)+1;
    const record={teaching_id:'record:'+payload.source_transition_id,revision,name:payload.name,definition:plain(payload.definition)};
    const board={board_id:'board:'+payload.source_transition_id,revision,behavior_id:record.teaching_id,policy_ids:[]};
    ui.props.baseControlEdits=[...ui.props.baseControlEdits.filter(row=>row.source_transition_id!==payload.source_transition_id),
      {source_transition_id:payload.source_transition_id,board,record,policies:[]}];
    if(writes.length===1){
      // Editing during an awaited receipt must not be overwritten or silently marked saved.
      const edge=ui.graph().edges.find(row=>row.base_source_transition_id===payload.source_transition_id);
      const focused=ui.open(edge.id);
      ui.find(node=>node.props['aria-label']==='触发事件',focused).props.onChange({target:{value:'sensor.light_changed'}});ui.render();
    }
    return {board,record,policies:[]};
  }});
  await ui.settleLayout();
  const ids=ui.graph().edges.filter(row=>row.controlSpec?.trainable).slice(0,2).map(row=>row.id);
  for(const id of ids){
    const focused=ui.open(id);
    ui.find(node=>node.props['aria-label']==='触发事件',focused).props.onChange({target:{value:'sensor.sound_detected'}});ui.render();
  }
  const save=ui.find(node=>node.props['aria-label']==='保存状态机');assert.equal(save.props.disabled,false);
  await save.props.onClick();ui.render();
  assert.equal(writes.length,2,'Global save visits every changed control in order');
  const first=ui.graph().edges.find(row=>row.id===ids[0]),second=ui.graph().edges.find(row=>row.id===ids[1]);
  assert.equal(first.base_record.revision,1,'The first successful receipt remains recorded after a later failure');
  assert.equal(first.response_trigger.event_id,'sensor.light_changed');assert.equal(first.dirty,true,'Concurrent edits remain dirty');
  assert.equal(second.base_record,null);assert.equal(second.dirty,true,'An unsuccessful control is never marked saved');
  assert.equal(ui.graph().dirty,true);assert(ui.all(node=>node.props.role==='alert').length);
  await ui.find(node=>node.props['aria-label']==='保存状态机').props.onClick();ui.render();
  assert.equal(writes.length,4);
  assert.equal(writes[2].expected_revision,1,'A retry uses the first receipt revision while retaining the new content');
  assert.equal(writes[2].external_trigger.event_id,'sensor.light_changed');
  assert.equal(writes[3].expected_revision,0);
  assert.equal(ui.graph().dirty,false,'Only successful receipts for the current content clear the global dirty state');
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
  assert.equal(ui.all(node=>node.props['aria-label']==='执行方式',focused).length,0);
  let select=ui.find(node=>node.props['aria-label']==='触发事件',focused);
  assert.equal(select.props.value,'');
  assert(ui.all(node=>node.type==='option' && node.props.value==='' && node.props.children.includes('到达此处后执行'),select).length);
  assert.equal(ui.all(node=>node.props.eventFields,focused).length,0,'No event has no event parameters');
  const compact=ui.find(node=>node.props['data-behavior-edge']==='internal-edge');
  assert.equal(ui.find(node=>node.type===ui.context.BehaviorTransitionLabel,compact).props.showEvent,false,
    'No event omits the entire compact event label');
  assert.equal(ui.all(node=>node.type==='details' && node.props.className==='behavior-transition-options',focused).length,0);
  const decision=ui.find(node=>node.props['aria-label']==='响应决策',focused);
  assert.deepEqual(ui.all(node=>node.type==='option',decision).map(node=>node.props.value),['fixed','conditions','agent'],
    'The primary editor exposes exactly the three user response decisions');
  assert.equal(decision.props.value,'fixed');
  assert.equal(ui.all(node=>node.props['aria-label']==='动作完成方式' || node.props['aria-label']==='子行为完成方式',focused).length,0);
  assert.equal(ui.find(node=>node.props['aria-label']==='后续流程',focused).props['data-flow-outcome'],'behavior',
    'A terminal target is shown explicitly without a hidden completion selector');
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
  focused=ui.open('internal-edge');
  assert.equal(ui.all(node=>node.props.eventFields,focused).length,1,'Selecting an event reveals only its own parameters');
  ui.find(node=>node.props['aria-label']==='触发事件',focused).props.onChange({target:{value:''}});ui.render();
  assert.equal(ui.graph().edges[0].definition.trigger,null);
  assert.equal(ui.drafts.at(-1).definition.graph.transitions[0].trigger,null,'Clearing an event persists null');
  assert.equal(ui.all(node=>node.props.eventFields,ui.open('internal-edge')).length,0);
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0,'Editing event selection does not execute');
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

function chooseShelf(ui,predicate) {
  const card=ui.find(node=>node.type===ui.context.BehaviorCapabilityCard && predicate(node.props.item));
  // Exercise the actual card's material serialization, not a hand-built group.
  ui.click(ui.context.BehaviorCapabilityCard(card.props));ui.render();
}

function emptyEvent(ui) {
  chooseShelf(ui,item=>item.kind==='event' && item.id==='vision.hand_gesture');
  const canvas=ui.find(node=>node.props['aria-label']==='可平移和缩放的行为画布');
  canvas.props.ref.current={getBoundingClientRect:()=>({left:0,top:0})};
  const event={button:0,clientX:300,clientY:150,pointerId:1,target:{closest(){return null;}},
    currentTarget:{setPointerCapture(){}}};
  canvas.props.onPointerDown(event);canvas.props.onPointerUp(event);ui.render();
  assert.equal(ui.graph().edges.length,1);
  assert.equal(ui.graph().edges[0].source,null);
  return ui.graph().edges[0].id;
}

function quickEventActions() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const ui=workspace(fixture,{workspaceRequest:{request:1,kind:'new',reusable:true},workboardRoot:true});
  const id=emptyEvent(ui);
  chooseShelf(ui,item=>item.action==='Hello');
  let edge=ui.graph().edges[0];
  assert.equal(ui.graph().nodes.find(node=>node.id===edge.source).value,'standing');
  assert.equal(ui.graph().nodes.find(node=>node.id===edge.target).value,'standing');
  assert.equal(ui.graph().entry,edge.source);
  assert.equal(edge.definition.trigger.event_id,'vision.hand_gesture');
  for(const action of ['Dance1','FingerHeart','Stretch','Dance2','Content','FrontPounce','FrontJump']) {
    const focus=ui.open(id),select=ui.find(node=>node.props['aria-label']==='接续动作',focus);
    const material=B.capabilities(fixture.card,fixture.catalog).actions.find(item=>item.action===action);
    select.props.onChange({target:{value:material.id}});ui.render();
  }
  const payload=ui.drafts.at(-1);
  assert.equal(payload.complete,true,payload.issues.join('；'));
  assert.equal(payload.definition.graph.transitions[0].steps.length,8);
  const restored=workspace(fixture,{record:{teaching_id:'event-actions',revision:1,name:'事件动作',definition:payload.definition},workboardRoot:true});
  assert.equal(restored.graph().edges[0].definition.steps.length,8);
  // A real posture change must still prevent an invalid successor and explain it.
  chooseShelf(ui,item=>item.action==='Sit');
  const before=plain(ui.graph());
  chooseShelf(ui,item=>item.action==='Hello');
  assert.deepEqual(plain(ui.graph()),before);
  assert(ui.all(node=>node.props.role==='alert').some(node=>JSON.stringify(node.props.children).includes('坐下')));
  // An explicit target beats stale selection: dropping Hello on standing must
  // not append it after Sit in the still-selected event.
  const material=B.capabilities(fixture.card,fixture.catalog).actions.find(item=>item.action==='Hello');
  ui.find(node=>node.props['aria-label']==='可平移和缩放的行为画布').props.onKeyDown({key:'Escape',preventDefault(){}});ui.render();
  const standing=ui.graph().nodes.find(node=>node.value==='standing');
  const state=ui.find(node=>node.props['data-behavior-node']===standing.id);
  state.props.onDrop({preventDefault(){},stopPropagation(){},clientX:300,clientY:150,
    dataTransfer:{getData:()=>JSON.stringify(material)},target:{closest:selector=>selector==='[data-behavior-node]'?{dataset:{behaviorNode:standing.id}}:null}});
  ui.render();
  assert.equal(ui.graph().edges.length,2,'Dropping on a state creates its own transition');
  assert.equal(ui.graph().edges[1].source,standing.id);
  assert.deepEqual(plain(ui.graph().edges[0]),before.edges[0],'The previously selected event is preserved');
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
  const direct=workspace(fixture,{workspaceRequest:{request:1,kind:'new',reusable:true},workboardRoot:true});
  const empty=emptyEvent(direct),focused=direct.open(empty);
  direct.find(node=>node.props['aria-label']==='响应动作',focused).props.onChange({target:{value:material.id}});direct.render();
  assert.equal(direct.drafts.at(-1).complete,true,direct.drafts.at(-1).issues.join('；'));
}

function quickExistingBehavior() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const steps=['Hello','Dance1'].map(action=>B.stepFor(fixture.catalog.transitions.find(row=>row.action===action)));
  const child={teaching_id:'greeting',revision:3,name:'欢迎动作',desired_status:'enabled',definition:B.reusableDefinition(B.definitionFor(steps))};
  const ui=workspace(fixture,{workspaceRequest:{request:1,kind:'new',reusable:true},workboardRoot:true,behaviorRecords:[child]});
  emptyEvent(ui);
  chooseShelf(ui,item=>item.kind==='behavior' && item.teaching_id===child.teaching_id);
  const payload=ui.drafts.at(-1),edge=payload.definition.graph.transitions[0];
  assert.equal(payload.complete,true,payload.issues.join('；'));
  assert.equal(edge.behavior.teaching_id,child.teaching_id);
  assert.equal(edge.behavior.completion,'finish');
  assert.equal(edge.steps.length,0,'A saved behavior is referenced, never copied into the parent');
  assert.equal(edge.trigger.event_id,'vision.hand_gesture');
  const restored=workspace(fixture,{record:{teaching_id:'parent',revision:1,name:'主白板',definition:payload.definition},behaviorRecords:[child],workboardRoot:true});
  assert.equal(restored.graph().edges[0].behavior.teaching_id,child.teaching_id);
  assert.equal(restored.drafts.at(-1).complete,true);
  const blank=workspace(fixture,{workspaceRequest:{request:1,kind:'new',reusable:true},behaviorRecords:[child],workboardRoot:true});
  chooseShelf(blank,item=>item.kind==='behavior');
  assert.equal(blank.drafts.at(-1).complete,true,blank.drafts.at(-1).issues.join('；'));
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
}

function executionSettingsSurviveSwitching() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const step=B.stepFor(fixture.catalog.transitions.find(row=>row.action==='Hello' && row.src==='standing'));
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'start',terminals:[],
    nodes:[{id:'start',field:'body_state',value:'standing'}],
    transitions:[{id:'switch',source:'start',target:'start',steps:[step],trigger:null,completion:'finish'}]}};
  const child={teaching_id:'child',revision:1,name:'子行为',desired_status:'enabled',definition:B.reusableDefinition(B.definitionFor([step,step]))};
  const ui=workspace(fixture,{record:{teaching_id:'parent',revision:1,name:'切换执行',definition},behaviorRecords:[child]});
  const toggle=label=>{const focused=ui.open('switch');ui.click(ui.find(node=>node.type==='button' && node.props.children.includes(label),focused));ui.render();};
  toggle('引用行为');
  let focused=ui.open('switch');
  const outcome=ui.find(node=>node.props['aria-label']==='后续流程',focused);
  assert.equal(outcome.props['data-flow-outcome'],'continue');
  ui.click(ui.find(node=>node.props['aria-label']==='标记为结束',outcome));ui.render();
  toggle('直接动作');
  assert.equal(ui.graph().edges[0].completion,'finish','Switching execution retains the original direct completion');
  assert.deepEqual(plain(ui.graph().edges[0].definition.steps),[step]);
  toggle('引用行为');
  assert.equal(ui.graph().edges[0].behavior.teaching_id,'child');
  assert.equal(ui.graph().edges[0].behavior.completion,'finish','Switching back retains the referenced behavior completion');
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
}

function decisionBranches(mode) {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const transition=fixture.catalog.transitions.find(item=>item.action==='Hello' && item.src==='standing');
  const trigger={event_id:'vision.person_presence',where:{detected:true}};
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'start',terminals:['end'],
    nodes:[{id:'start',field:transition.state_field,value:transition.src},{id:'end',field:transition.state_field,value:B.endState(transition)}],
    transitions:[{id:'first',source:'start',target:'end',trigger,conditions:[],steps:[B.stepFor(transition)]}]}};
  const ui=workspace(fixture,{record:{teaching_id:'branches',revision:1,name:'选择动作',definition}});
  let focused=ui.open('first');
  ui.find(node=>node.props['aria-label']==='响应决策',focused).props.onChange({target:{value:mode}});ui.render();
  focused=ui.open('first');
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],focused).length,1);
  if(mode==='conditions')assert.equal(ui.find(node=>node.props.label==='本响应的条件',focused).props.value.length,0,
    'Condition choices expose their condition editor even before a condition is added');
  ui.click(ui.find(node=>node.props['aria-label']==='添加响应',focused));ui.render();
  const added=ui.graph().edges.find(edge=>edge.id!=='first');
  assert.equal(added.source,'start');assert.deepEqual(plain(added.definition.trigger),trigger);
  assert.equal(added.definition.steps.length,0,'Adding a branch does not silently duplicate a physical action');
  assert.equal(ui.drafts.at(-1).complete,false,'An unfinished branch cannot be saved');
  focused=ui.open(added.id);
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],focused).length,2);
  const actions=ui.find(node=>node.props['aria-label']==='响应动作',focused);
  const materials=B.capabilities(fixture.card,fixture.catalog);
  for(const option of ui.all(node=>node.type==='option' && !!node.props.value,actions)){
    const material=[...materials.actions,...materials.skills].find(row=>row.id===option.props.value);
    assert(material.transitions.some(edge=>edge.state_field===transition.state_field && edge.src===transition.src),
      'Branch actions must start in the actual source state and state region');
  }
  const sit=ui.all(node=>node.type==='option',actions).find(node=>String(node.props.children).includes('坐下'));
  assert(sit,'New branches expose compatible declared actions');
  actions.props.onChange({target:{value:sit.props.value}});ui.render();
  const payload=ui.drafts.at(-1),edge=payload.definition.graph.transitions.find(edge=>edge.id===added.id);
  assert.equal(edge.source,'start');assert.deepEqual(edge.trigger,trigger);
  assert.equal(edge.completion,'finish','A branch copied from an ending path still finishes when its action changes the target state');
  assert.equal(B.stepEdges(edge.steps[0],fixture.catalog)[0].action,'Sit');
  assert.equal(payload.definition.graph.nodes.find(node=>node.id===edge.target).value,'sitting');
  assert.equal(payload.definition.graph.decisions[0].mode,mode);
  assert.equal(payload.complete,true,payload.issues.join('；'));
  assert.equal(ui.executed.length,0);assert.equal(ui.saved.length,0);
  const restored=workspace(fixture,{record:{teaching_id:'branches',revision:2,name:'选择动作',definition:payload.definition},canEdit:false});
  focused=restored.open(added.id);
  assert.equal(restored.all(node=>node.props['data-behavior-branch'],focused).length,2,'Both branches survive reopening');
  assert.equal(restored.all(node=>node.props['aria-label']==='添加响应',focused).length,0);
}

function independentResponseDecisions() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const hello=fixture.catalog.transitions.find(row=>row.action==='Hello' && row.src==='standing');
  const sit=fixture.catalog.transitions.find(row=>row.action==='Sit' && row.src==='standing');
  const trigger={event_id:'vision.person_presence',where:{detected:true}};
  const node=(id,value='standing')=>({id,field:'body_state',value});
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'greeting',entries:['patrol'],
    terminals:['greet_done','sit_done','patrol_done'],
    nodes:[node('greeting'),node('patrol'),node('greet_done'),node('sit_done',B.endState(sit)),node('patrol_done')],
    transitions:[{id:'greet',source:'greeting',target:'greet_done',trigger,conditions:[],steps:[B.stepFor(hello)]},
      {id:'sit',source:'greeting',target:'sit_done',trigger,conditions:[],steps:[B.stepFor(sit)]},
      {id:'patrol',source:'patrol',target:'patrol_done',trigger,conditions:[],steps:[B.stepFor(hello)]}],
    decisions:[{source:'patrol',trigger,mode:'fixed',instructions:''}]}};
  const ui=workspace(fixture,{record:{teaching_id:'separate-decisions',revision:1,name:'独立事件决策',definition}});
  const mode=(id,value)=>{const focus=ui.open(id);ui.find(node=>node.props['aria-label']==='响应决策',focus).props.onChange({target:{value}});ui.render();};
  mode('greet','agent');
  let focus=ui.open('greet');
  ui.find(node=>node.props['aria-label']==='转换智能选择偏好',focus).props.onChange({target:{value:'依据来访者当前动作选择'}});ui.render();
  focus=ui.open('greet');
  ui.find(node=>node.props['aria-label']==='本响应适用情境',focus).props.onChange({target:{value:'对方正在挥手'}});ui.render();
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.open('patrol')).props.value,'fixed',
    'The same person event in a different workflow location keeps its own decision');
  mode('patrol','conditions');
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.open('greet')).props.value,'agent');
  assert.equal(ui.find(node=>node.props['aria-label']==='转换智能选择偏好',ui.open('greet')).props.value,'依据来访者当前动作选择');
  const beforeChoice=plain(ui.graph());
  mode('greet','fixed');
  assert.deepEqual(plain(ui.graph()),beforeChoice,'Choosing fixed mode alone cannot discard or silently choose a response');
  focus=ui.open('greet');
  const chooser=ui.find(node=>node.props['aria-label']==='选择固定执行的响应',focus);
  const choices=ui.all(node=>node.type==='button' && node.props.children.includes('固定执行：'),chooser);
  assert.equal(choices.length,2);
  ui.click(choices[0]);ui.render();
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.open('greet')).props.value,'fixed');
  assert.deepEqual(ui.drafts.at(-1).definition.graph.transitions.map(edge=>edge.id).sort(),['greet','patrol']);
  assert(!JSON.stringify(ui.drafts.at(-1).definition).includes('responseDecisionDrafts'));
  mode('greet','agent');
  focus=ui.open('greet');
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],focus).length,2,'Switching back restores both candidate responses');
  assert.equal(ui.find(node=>node.props['aria-label']==='转换智能选择偏好',focus).props.value,'依据来访者当前动作选择');
  assert.equal(ui.find(node=>node.props['aria-label']==='本响应适用情境',focus).props.value,'对方正在挥手');
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.open('patrol')).props.value,'conditions');
  assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
  focus=ui.open('greet');
  ui.find(node=>node.props['aria-label']==='触发事件',focus).props.onChange({target:{value:'vision.hand_gesture'}});ui.render();
  assert(ui.graph().edges.filter(edge=>edge.source==='greeting').every(edge=>edge.definition.trigger.event_id==='vision.hand_gesture'),
    'Editing a shared event updates every candidate at the current location');
  assert.equal(ui.graph().edges.find(edge=>edge.id==='patrol').definition.trigger.event_id,'vision.person_presence',
    'The same old event in another location remains unchanged');
  assert.equal(ui.graph().decisions.find(row=>row.source==='greeting').trigger.event_id,'vision.hand_gesture');
  assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
  mode('greet','fixed');focus=ui.open('greet');
  const fixedAgain=ui.find(node=>node.props['aria-label']==='选择固定执行的响应',focus);
  ui.click(ui.all(node=>node.type==='button' && node.props.children.includes('固定执行：'),fixedAgain)[0]);ui.render();
  focus=ui.open('greet');
  ui.find(node=>node.props['aria-label']==='触发事件',focus).props.onChange({target:{value:'group:vision'}});ui.render();
  mode('greet','agent');
  assert(ui.graph().edges.filter(edge=>edge.source==='greeting').every(edge=>edge.definition.trigger.event_id==='vision.person_presence'),
    'Event edits while fixed also rekey cached candidates before restoring them');
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],ui.open('greet')).length,2);
  assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0,'Configuring decisions never runs a device action');
}

function selfLoopEndMarkers() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const hello=fixture.catalog.transitions.find(row=>row.action==='Hello' && row.src==='standing');
  const trigger={event_id:'vision.person_presence',where:{detected:true}};
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'ready',terminals:[],
    nodes:[{id:'ready',field:'body_state',value:'standing'}],transitions:[{id:'wave',source:'ready',target:'ready',
      trigger,conditions:[],steps:[B.stepFor(hello)],completion:'finish'}]}};
  const ui=workspace(fixture,{record:{teaching_id:'self-loop',revision:1,name:'挥手后结束',definition}});
  assert.equal(ui.all(node=>node.props['data-behavior-end']==='behavior').length,1,
    'An action returning to the same physical state still shows an explicit workflow end marker');
  let focus=ui.open('wave');
  assert.equal(ui.find(node=>node.props['aria-label']==='后续流程',focus).props['data-flow-outcome'],'behavior');
  assert.equal(ui.all(node=>node.props['aria-label']==='动作完成方式' || node.props['aria-label']==='子行为完成方式',focus).length,0);
  ui.click(ui.find(node=>node.props['aria-label']==='取消结束标记',focus));ui.render();
  focus=ui.open('wave');
  const outcome=ui.find(node=>node.props['aria-label']==='后续流程',focus);
  assert.equal(outcome.props['data-flow-outcome'],'continue');
  assert(JSON.stringify(outcome.props.children).includes('等待下一事件'));
  assert.equal(ui.all(node=>node.props['data-behavior-end']==='behavior').length,0);
  ui.click(ui.find(node=>node.props['aria-label']==='标记为结束',outcome));ui.render();
  assert.equal(ui.drafts.at(-1).definition.graph.transitions[0].completion,'finish');
  assert.equal(ui.all(node=>node.props['data-behavior-end']==='behavior').length,1);
  assert.equal(ui.graph().nodes.length,1,'Flow markers do not invent a second physical device state');
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
}

function editorPlacementKeepsLabelVisible() {
  const context=vm.createContext({});
  vm.runInContext(fs.readFileSync('app/src/utils/behaviorLayout.js','utf8'),context);
  const place=context.behaviorBoardEditorPlacement;
  const desktop={width:900,height:600};
  const rect=(style,height)=>({x:style.left,y:style.top,width:style.width,height:Math.min(height,style.maxHeight)});
  const separated=(a,b)=>Math.max(b.x-a.x-a.width,a.x-b.x-b.width,b.y-a.y-a.height,a.y-b.y-b.height)>=11.9;
  let cases=0;
  for(const bounds of [desktop,{width:710,height:230}])for(const x of [12,130,300,bounds.width-172])for(const y of [12,bounds.height/2,bounds.height-58])for(const height of [140,400,1200]){
    const anchor={x,y,width:150,height:30};
    const result=place(anchor,{width:460,height},bounds),panel=rect(result.style,height);
    assert(panel.x>=12 && panel.y>=12 && panel.x+panel.width<=bounds.width-11.9 && panel.y+panel.height<=bounds.height-11.9,'Desktop editor stays in the canvas');
    assert(separated(anchor,panel),'Editor avoids the source label at edges and with very tall content');
    cases++;
  }
  assert.equal(place({x:50,y:150,width:100,height:30},{width:460,height:300},desktop).placement,'right');
  assert.equal(place({x:700,y:150,width:100,height:30},{width:460,height:300},desktop).placement,'left');
  const mobile={width:390,height:844};
  for(const y of [30,200,500,760]){
    const anchor={x:40,y,width:180,height:40};
    const result=place(anchor,{width:460,height:1200},mobile,{compact:true});
    const panel={x:0,y:result.placement==='top'?0:mobile.height-result.style.maxHeight,width:mobile.width,height:result.style.maxHeight};
    assert(panel.height>0 && panel.height<=mobile.height*.83);
    assert(separated(anchor,panel),'Mobile sheet leaves the original label visible');
  }
  console.log(`PASS: ${cases} desktop edge/tall-content placements and mobile sheets keep the source label visible.`);
}

(async()=>{
  editorPlacementKeepsLabelVisible();
  await editableBase('dog','Hello');
  await editableBase('lamp','BLINK');
  await baseBatchSaveKeepsConcurrentEdits();
  internalEvents();manualOnly();executionSettingsSurviveSwitching();decisionBranches('conditions');decisionBranches('agent');
  independentResponseDecisions();selfLoopEndMarkers();quickEventActions();quickExistingBehavior();
  console.log('PASS: persisted base-control overlays and protected native source definitions; event/branch editing; empty-event action insertion; eight standing gestures; explicit drop targets; saved behavior references and reopening without execution.');
})().catch(error=>{console.error(error);process.exitCode=1;});
