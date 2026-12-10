/* Component-handler regression for protected base controls and behavior event editing.
 * NODE_PATH must expose sucrase. Fixtures are declarations only; no browser,
 * server, model, saved teaching data or device is used.
 * Run: node scripts/check_behavior_event_editor.cjs
 * User-request handlers only: node scripts/check_behavior_event_editor.cjs --user-requests
 * Execution-event handlers only: node scripts/check_behavior_event_editor.cjs --execution-events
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
    return find(node=>String(node.props.className || '').split(' ').includes('behavior-board__focus-content'));};
  const decision=id=>{
    const item=graph().edges.find(edge=>edge.id===id),key=context.BehaviorDraft.decisionKey(item.source,item.definition.trigger);
    const current=all(node=>node.props['data-behavior-focus-decision']===key)[0];if(current)return current;
    const close=all(node=>['关闭转换编辑','关闭决策编辑'].includes(node.props['aria-label']))[0];
    if(close){click(close);render();}
    click(find(node=>node.props['data-behavior-decision']===key));render();
    return find(node=>!!node.props['data-behavior-focus-decision']);
  };
  const settleLayout=async()=>{
    for(let pass=0;pass<20;pass++){
      const layouts=[...timers].filter(([,timer])=>timer.delay===80);if(!layouts.length)return;
      for(const [id,timer] of layouts){timers.delete(id);await timer.fn();}render();
    }
    throw new Error('Workspace layout failed to settle');
  };
  render();
  return {context,render,all,find,graph,open,decision,click,saved,executed,drafts,props,settleLayout};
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
  assert.equal(ui.find(node=>node.props['aria-label']==='触发事件',focused).props.value,'user.request',
    'Trainable base controls use the same optional event editor without needing a live connection');
  assert(ui.all(node=>node.props.eventFields,focused).every(node=>node.props.value.variant==='user.request'
    && Object.keys(node.props.value.params).length===0),'Manual requests expose no observation parameters.');
  assert.equal(ui.all(node=>node.props['data-behavior-port']).length,0,'Editing an overlay never unlocks native ports');
  assert.equal(ui.all(node=>node.props['aria-label']==='保存状态机').length,0,'Opening a control does not make a draft');
  assert.equal(ui.graph().dirty,false);
  ui.click(ui.find(node=>node.props['aria-label']==='接续动作',focused));ui.render();
  assert.equal(ui.drafts.at(-1).complete,false,'Native overlays report an editor-only unfinished action');
  assert.equal(ui.drafts.at(-1).dirty,true);
  focused=ui.open(base.id);
  assert.equal(ui.find(node=>node.props['data-behavior-play']===base.id,focused).props.disabled,true,
    'A blank action row cannot fall back to native direct execution');
  await ui.find(node=>node.props['data-behavior-play']===base.id,focused).props.onClick({stopPropagation(){}});ui.render();
  assert.equal(controls.length,0);assert.equal(ui.executed.length,0);
  ui.click(ui.find(node=>node.props['aria-label']==='移除待选动作',ui.open(base.id)));ui.render();
  focused=ui.open(base.id);
  assert.equal(ui.context.behaviorBoardUpdateDefinition(ui.graph(),base.id,{steps:[]},{}),ui.graph(),
    'An unpromoted native graph still rejects arbitrary definition mutation');
  ui.find(node=>node.props['aria-label']==='触发事件',focused).props.onChange({target:{value:eventId}});ui.render();
  const edited=ui.graph().edges.find(item=>item.id===base.id);
  assert.equal(edited.base_source_transition_id,base.controlTransition.id);
  assert.equal(edited.response_trigger.event_id,eventId);
  assert(edited.dirty && edited.editing);
  const authoredSummary=ui.find(node=>node.type===ui.context.BehaviorTransitionLabel,
    ui.find(node=>node.props['data-behavior-edge']===base.id));
  assert.equal(authoredSummary.props.eventLabel,ui.context.behaviorTransitionEventLabel(null,{trigger:edited.response_trigger},fixture.catalog),
    'A configured observation retains its own trigger label instead of falling back to a manual request');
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
  assert.equal(ui.executed.length,1);
  assert.equal(ui.executed[0].teaching_id,'base-user-'+key);
  assert.equal(ui.executed[0].revision,1);
  assert.equal(ui.executed[0].dirty,false,'A saved overlay executes its persisted object, never an unsaved action test');
  assert.equal(controls.length,0);
  const reloaded=workspace(fixture,{...uiProps,baseControlEdits:plain(ui.props.baseControlEdits)});
  await reloaded.settleLayout();
  let reopened=reloaded.open(base.id);
  assert.equal(reloaded.find(node=>node.props['aria-label']==='触发事件',reopened).props.value,eventId);
  assert.equal(reloaded.graph().edges.find(item=>item.id===base.id).definition.steps[0].transition_ids[0],expectedAction);
  assert.equal(reloaded.saved.length,0);assert.equal(reloaded.executed.length,0);
  reloaded.click(reloaded.find(node=>node.props['aria-label']==='接续动作',reopened));reloaded.render();
  const pendingBase=plain(reloaded.props.baseControlEdits[0]);
  reloaded.props.baseControlEdits=[{...pendingBase,board:{...pendingBase.board,revision:20},record:{...pendingBase.record,revision:20}}];reloaded.render();
  assert.equal(reloaded.graph().edges.find(row=>row.id===base.id).base_record.revision,1,
    'A pending row pins the native overlay revision before any real action is appended');
  reloaded.click(reloaded.find(node=>node.props['aria-label']==='移除待选动作',reloaded.open(base.id)));reloaded.render();
  assert.equal(reloaded.graph().edges.find(row=>row.id===base.id).base_record.revision,20,
    'Discarding the local row allows fresh external overlay projections again');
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
  ui.click(ui.find(node=>node.props['aria-label']==='关闭转换编辑'));ui.render();
  const canvas=ui.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布');
  canvas.props.onKeyDown({key:'Delete',target:canvas,currentTarget:canvas,preventDefault(){}});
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
  let branch=ui.open('internal-edge');
  assert.equal(ui.all(node=>node.props['aria-label']==='触发事件' || node.props['aria-label']==='响应决策',branch).length,0,
    'A candidate editor cannot edit the shared event or selection mode');
  assert.equal(ui.all(node=>node.props['aria-label']==='后续流程',branch).length,0);
  assert.deepEqual(plain(ui.graph().terminals),['end'],'Opening the execution editor preserves terminal configuration');
  const compact=ui.find(node=>node.props['data-behavior-edge']==='internal-edge');
  assert.equal(ui.find(node=>node.type===ui.context.BehaviorTransitionLabel,compact).props.showEvent,false);
  assert(ui.all(node=>node.props['data-behavior-decision']).length,'Fixed single responses retain a visible decision diamond');
  let focused=ui.decision('internal-edge');
  let select=ui.find(node=>node.props['aria-label']==='触发事件',focused);
  assert.equal(select.props.value,'');
  assert(ui.all(node=>node.type==='option' && node.props.value==='' && node.props.children.includes('自动继续'),select).length);
  assert.equal(ui.all(node=>node.props.eventFields,focused).length,0);
  const decision=ui.find(node=>node.props['aria-label']==='响应决策',focused);
  assert.deepEqual(ui.all(node=>node.type==='option',decision).map(node=>node.props.value),['fixed','conditions','agent']);
  assert.equal(decision.props.value,'fixed','Fixed single candidates retain a shared decision editing entry');
  assert.equal(ui.all(node=>node.props['aria-label']==='转换执行内容' || node.props['data-behavior-play'],focused).length,0,
    'The decision editor cannot configure or execute an action sequence');
  assert(ui.all(node=>node.type==='option' && node.props.value==='system.timer',select).length,
    'The first event of a standalone graph can be a visible timer.');
  const oldKey=focused.props['data-behavior-focus-decision'];
  select.props.onChange({target:{value:'vision.hand_gesture'}});ui.render();
  focused=ui.find(node=>!!node.props['data-behavior-focus-decision']);
  assert.notEqual(focused.props['data-behavior-focus-decision'],oldKey,'Editing the event preserves decision focus under its new key');
  assert.equal(ui.graph().edges[0].definition.trigger.event_id,'vision.hand_gesture');
  assert.equal(ui.drafts.at(-1).definition.graph.transitions[0].trigger.event_id,'vision.hand_gesture');
  assert.equal(ui.all(node=>node.props.eventFields,focused).length,1);
  ui.find(node=>node.props['aria-label']==='触发事件',focused).props.onChange({target:{value:''}});ui.render();
  assert.equal(ui.graph().edges[0].definition.trigger,null);
  assert.equal(ui.all(node=>node.props.eventFields,ui.decision('internal-edge')).length,0);
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
}

function manualOnly() {
  const ui=workspace(fixtures.dog);
  const base=ui.graph().edges.find(item=>item.controlTransition?.velocity_control);
  assert(base && !base.definition);
  const compact=ui.find(node=>node.props['data-behavior-edge']===base.id);
  const summary=ui.find(node=>node.type===ui.context.BehaviorTransitionLabel,compact);
  assert.equal(summary.props.showEvent,true,'Manual-only base controls retain the common event/action summary');
  assert.equal(summary.props.eventLabel,'用户请求','A direct control describes its real manual trigger without inventing an automatic event');
  const focused=ui.open(base.id);
  const controls=ui.all(node=>node.type==='select' && node.props['data-field']==='event',focused);
  assert(!controls.length || controls.every(node=>node.props.disabled),
    'Continuous manual controls do not gain autonomous event authoring');
  assert(!ui.all(node=>node.props['aria-label']==='保存状态机').length);
}

async function baseControlTriggerLabels() {
  const ui=workspace(fixtures.dog);
  await ui.settleLayout();
  const seen=new Set();
  for(const edge of ui.graph().edges){
    const compact=ui.find(node=>node.props['data-behavior-edge']===edge.id);
    const summary=ui.find(node=>node.type===ui.context.BehaviorTransitionLabel,compact);
    assert.equal(summary.props.showEvent,true,'Trainable and direct base controls use one event/action summary');
    assert.equal(summary.props.eventLabel,'用户请求');
    const control=edge.controlTransition;
    seen.add(control.action==='LIFE'?control.params.action:control.action);
  }
  for(const action of ['Move','StopMove','start_explore','stop_explore','Hello','request_rest'])
    assert(seen.has(action),'The uniformity check includes '+action);
  for(const link of ui.graph().links)
    assert.equal(ui.all(node=>node.props['data-behavior-edge']===link.id).length,0,
      'Observation-only feedback stays a passive link without a fabricated action card');
}

function chooseShelf(ui,predicate) {
  const card=ui.find(node=>node.type===ui.context.BehaviorCapabilityCard && predicate(node.props.item));
  // Exercise the actual card's material serialization, not a hand-built group.
  ui.click(ui.context.BehaviorCapabilityCard(card.props));ui.render();
}

function emptyEvent(ui) {
  chooseShelf(ui,item=>item.kind==='event' && item.id==='vision.hand_gesture');
  const canvas=ui.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布');
  canvas.props.ref.current={focus(){},getBoundingClientRect:()=>({left:0,top:0})};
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
    const focus=ui.open(id);ui.click(ui.find(node=>node.props['aria-label']==='接续动作',focus));ui.render();
    const select=ui.find(node=>node.props['aria-label']==='选择新增动作');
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
  ui.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布').props.onKeyDown({key:'Escape',preventDefault(){}});ui.render();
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

function timerMaterialsRequireConnectedTransition() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js'),caps=B.capabilities(fixture.card,fixture.catalog);
  const timer=caps.eventCards.find(item=>item.id==='system.timer'),hello=caps.actions.find(item=>item.action==='Hello');
  assert(timer && hello);
  const ui=workspace(fixture,{workspaceRequest:{request:1,kind:'new',reusable:true},workboardRoot:true});
  let canvas=ui.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布');
  canvas.props.ref.current={focus(){},getBoundingClientRect:()=>({left:0,top:0})};
  const drop=(material,target=null)=>{
    canvas=ui.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布');
    canvas.props.onDrop({preventDefault(){},stopPropagation(){},clientX:300,clientY:150,
      dataTransfer:{getData:()=>JSON.stringify(material)},target:{closest:selector=>target?.[selector] || null}});ui.render();
  };
  const blank=plain(ui.graph());drop(timer);
  assert.deepEqual(plain(ui.graph()),blank,'A timer dropped on empty canvas never becomes an internal timer transition');
  assert(JSON.stringify(ui.all(node=>node.props.role==='alert')).includes('已连接输入状态'));
  drop(hello);
  const loose=ui.graph().materials[0];assert(loose,'An unplaced action is a loose material');
  const before=plain(ui.graph());drop(timer,{'[data-behavior-material]':{dataset:{behaviorMaterial:loose.id}}});
  assert.deepEqual(plain(ui.graph()),before,'A timer cannot combine with loose action material into an invalid internal edge');
  const dangling=workspace(fixture,{workspaceRequest:{request:3,kind:'new',reusable:true},workboardRoot:true});
  const id=emptyEvent(dangling),graphBefore=plain(dangling.graph());
  dangling.open(id);
  dangling.find(node=>node.props['data-behavior-focus-edge']===id).props.onDrop({preventDefault(){},stopPropagation(){},clientX:300,clientY:150,
    dataTransfer:{getData:()=>JSON.stringify(timer)},target:{closest:selector=>selector==='[data-behavior-edge],[data-behavior-focus-edge]'?{dataset:{behaviorFocusEdge:id}}:null}});dangling.render();
  assert.deepEqual(plain(dangling.graph()),graphBefore,'Timer material on a disconnected conversion is rejected');
  // Select the candidate first: decision editors deliberately reject action materials.
  dangling.open(id);chooseShelf(dangling,item=>item.action==='Hello');
  let focus=dangling.decision(id);
  dangling.find(node=>node.props['aria-label']==='触发事件',focus).props.onChange({target:{value:'system.timer'}});dangling.render();
  const edge=dangling.graph().edges.find(row=>row.id===id);
  assert.equal(edge.definition.trigger.event_id,'system.timer','Connected timers stay in the ordinary visible graph trigger');
  assert(!Object.hasOwn(edge,'external_trigger'));
  const originalSteps=plain(edge.definition.steps);
  dangling.open(id);
  const branch=dangling.find(node=>node.props['data-behavior-focus-edge']===id);
  branch.props.onDrop({preventDefault(){},stopPropagation(){},clientX:300,clientY:150,
    dataTransfer:{getData:()=>JSON.stringify(timer)},
    target:{closest:selector=>selector==='[data-behavior-edge],[data-behavior-focus-edge]'?{dataset:{behaviorFocusEdge:id}}:null}});dangling.render();
  assert.equal(dangling.graph().edges[0].definition.trigger.event_id,'system.timer','Explicit edge timer drops use the same visible trigger');
  dangling.click(dangling.find(node=>node.props['aria-label']==='关闭转换编辑'));dangling.render();
  dangling.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布').props.onDrop({preventDefault(){},stopPropagation(){},clientX:300,clientY:150,
    dataTransfer:{getData:()=>JSON.stringify(timer)},target:{closest(){return null;}}});dangling.render();
  assert.equal(dangling.graph().edges[0].definition.trigger.event_id,'system.timer','A selected start keeps its timer in the graph');
  assert.deepEqual(plain(dangling.graph().edges[0].definition.steps),originalSteps);
  assert.equal(dangling.drafts.at(-1).complete,false,'An unfilled timer is visibly incomplete instead of hiding invalid external settings');
  assert(dangling.drafts.at(-1).issues.some(issue=>issue.includes('时间')));
  assert.equal(ui.saved.length+dangling.saved.length,0);assert.equal(ui.executed.length+dangling.executed.length,0);
}

function existingBehaviorReference() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const steps=['Hello','Dance1'].map(action=>B.stepFor(fixture.catalog.transitions.find(row=>row.action===action)));
  const child={teaching_id:'greeting',revision:3,name:'欢迎动作',desired_status:'enabled',definition:B.reusableDefinition(B.definitionFor(steps))};
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'start',terminals:['end'],
    nodes:[{id:'start',field:'body_state',value:'standing'},{id:'end',field:'body_state',value:'standing'}],
    transitions:[{id:'greet',source:'start',target:'end',steps:[],trigger:{event_id:'vision.person_presence',where:{detected:true}}}]}};
  const ui=workspace(fixture,{record:{teaching_id:'parent',revision:1,name:'主白板',definition},workboardRoot:true,behaviorRecords:[child]});
  assert.deepEqual(ui.all(node=>node.props.role==='tab').map(node=>node.props['data-capability-tab']),['states','events','actions']);
  assert.equal(ui.all(node=>node.type===ui.context.BehaviorCapabilityCard && node.props.item.kind==='behavior').length,0);
  const focused=ui.open('greet');
  ui.click(ui.find(node=>node.type==='button' && node.props.children.includes('引用行为'),focused));ui.render();
  const selector=ui.find(node=>node.props['aria-label']==='转换引用行为',ui.open('greet'));
  selector.props.onChange({target:{value:child.teaching_id}});ui.render();
  const payload=ui.drafts.at(-1),edge=payload.definition.graph.transitions[0];
  assert.equal(payload.complete,true,payload.issues.join('；'));
  assert.equal(edge.behavior.teaching_id,child.teaching_id);
  assert.equal(edge.behavior.completion,'return');
  assert.equal(edge.steps.length,0,'A saved behavior is referenced, never copied into the parent');
  assert.equal(edge.trigger.event_id,'vision.person_presence');
  const restored=workspace(fixture,{record:{teaching_id:'parent',revision:1,name:'主白板',definition:payload.definition},behaviorRecords:[child],workboardRoot:true});
  assert.equal(restored.graph().edges[0].behavior.teaching_id,child.teaching_id);
  assert.equal(restored.drafts.at(-1).complete,true);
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
  let initial=ui.open('switch');ui.click(ui.find(node=>node.props['aria-label']==='接续动作',initial));ui.render();
  assert(ui.all(node=>node.props['data-pending-step']).length,'Switching execution starts with a visible editor-only row');
  const toggle=label=>{const focused=ui.open('switch');ui.click(ui.find(node=>node.type==='button' && node.props.children.includes(label),focused));ui.render();};
  toggle('引用行为');
  assert.equal(ui.all(node=>node.props['data-pending-step']).length,0,'Changing to a behavior reference discards the now-hidden pending row');
  let focused=ui.open('switch');
  assert.equal(ui.all(node=>node.props['aria-label']==='后续流程',focused).length,0);
  assert.equal(ui.graph().edges[0].behavior.completion,'return','A new behavior reference retains its existing return default');
  toggle('直接动作');
  assert.equal(ui.all(node=>node.props['data-pending-step']).length,0,'Returning to direct actions does not restore an unfinished row');
  assert.equal(ui.graph().edges[0].completion,'finish','Switching execution retains the original direct completion');
  assert.deepEqual(plain(ui.graph().edges[0].definition.steps),[step]);
  toggle('引用行为');
  assert.equal(ui.graph().edges[0].behavior.teaching_id,'child');
  assert.equal(ui.graph().edges[0].behavior.completion,'return','Switching back retains the referenced behavior completion');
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
  let focused=ui.decision('first');
  ui.find(node=>node.props['aria-label']==='响应决策',focused).props.onChange({target:{value:mode}});ui.render();
  focused=ui.decision('first');
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],focused).length,1);
  if(mode==='conditions')assert.equal(ui.find(node=>node.props.label==='本响应的条件',ui.open('first')).props.value.length,0,
    'Condition choices expose their condition editor even before a condition is added');
  focused=ui.decision('first');
  ui.click(ui.find(node=>node.props['aria-label']==='添加响应',focused));ui.render();
  const added=ui.graph().edges.find(edge=>edge.id!=='first');
  assert.equal(added.source,'start');assert.deepEqual(plain(added.definition.trigger),trigger);
  assert.equal(added.definition.steps.length,0,'Adding a branch does not silently duplicate a physical action');
  assert.equal(ui.drafts.at(-1).complete,false,'An unfinished branch cannot be saved');
  focused=ui.open(added.id);
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],ui.decision(added.id)).length,2);
  focused=ui.open(added.id);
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
  focused=restored.decision(added.id);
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
  const mode=(id,value)=>{const focus=ui.decision(id);ui.find(node=>node.props['aria-label']==='响应决策',focus).props.onChange({target:{value}});ui.render();};
  mode('greet','agent');
  let focus=ui.decision('greet');
  ui.find(node=>node.props['aria-label']==='转换智能选择偏好',focus).props.onChange({target:{value:'依据来访者当前动作选择'}});ui.render();
  focus=ui.open('greet');
  ui.find(node=>node.props['aria-label']==='本响应适用情境',focus).props.onChange({target:{value:'对方正在挥手'}});ui.render();
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.decision('patrol')).props.value,'fixed',
    'The same person event in a different workflow location keeps its own decision');
  mode('patrol','conditions');
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.decision('greet')).props.value,'agent');
  assert.equal(ui.find(node=>node.props['aria-label']==='转换智能选择偏好',ui.decision('greet')).props.value,'依据来访者当前动作选择');
  const beforeChoice=plain(ui.graph());
  mode('greet','fixed');
  assert.deepEqual(plain(ui.graph()),beforeChoice,'Choosing fixed mode alone cannot discard or silently choose a response');
  focus=ui.decision('greet');
  const chooser=ui.find(node=>node.props['aria-label']==='选择固定执行的响应',focus);
  const choices=ui.all(node=>node.type==='button' && node.props.children.includes('固定执行：'),chooser);
  assert.equal(choices.length,2);
  ui.click(choices[0]);ui.render();
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.decision('greet')).props.value,'fixed');
  assert.deepEqual(ui.drafts.at(-1).definition.graph.transitions.map(edge=>edge.id).sort(),['greet','patrol']);
  assert(!JSON.stringify(ui.drafts.at(-1).definition).includes('responseDecisionDrafts'));
  mode('greet','agent');
  focus=ui.decision('greet');
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],focus).length,2,'Switching back restores both candidate responses');
  assert.equal(ui.find(node=>node.props['aria-label']==='转换智能选择偏好',focus).props.value,'依据来访者当前动作选择');
  assert.equal(ui.find(node=>node.props['aria-label']==='本响应适用情境',ui.open('greet')).props.value,'对方正在挥手');
  assert.equal(ui.find(node=>node.props['aria-label']==='响应决策',ui.decision('patrol')).props.value,'conditions');
  assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
  focus=ui.decision('greet');
  ui.find(node=>node.props['aria-label']==='触发事件',focus).props.onChange({target:{value:'vision.hand_gesture'}});ui.render();
  assert(ui.graph().edges.filter(edge=>edge.source==='greeting').every(edge=>edge.definition.trigger.event_id==='vision.hand_gesture'),
    'Editing a shared event updates every candidate at the current location');
  assert.equal(ui.graph().edges.find(edge=>edge.id==='patrol').definition.trigger.event_id,'vision.person_presence',
    'The same old event in another location remains unchanged');
  assert.equal(ui.graph().decisions.find(row=>row.source==='greeting').trigger.event_id,'vision.hand_gesture');
  assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
  mode('greet','fixed');focus=ui.decision('greet');
  const fixedAgain=ui.find(node=>node.props['aria-label']==='选择固定执行的响应',focus);
  ui.click(ui.all(node=>node.type==='button' && node.props.children.includes('固定执行：'),fixedAgain)[0]);ui.render();
  focus=ui.decision('greet');
  ui.find(node=>node.props['aria-label']==='触发事件',focus).props.onChange({target:{value:'group:vision'}});ui.render();
  mode('greet','agent');
  assert(ui.graph().edges.filter(edge=>edge.source==='greeting').every(edge=>edge.definition.trigger.event_id==='vision.person_presence'),
    'Event edits while fixed also rekey cached candidates before restoring them');
  assert.equal(ui.all(node=>node.props['data-behavior-branch'],ui.decision('greet')).length,2);
  assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0,'Configuring decisions never runs a device action');
}

function whiteboardCompactSummaryKeepsOtherContexts() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const hello=fixture.catalog.transitions.find(row=>row.action==='Hello' && row.src==='standing'),step=B.stepFor(hello);
  const trigger={event_id:'vision.person_presence',where:{detected:true}};
  const child={teaching_id:'compact-child',revision:1,name:'欢迎动作',desired_status:'enabled',definition:B.reusableDefinition(B.definitionFor([step,step]))};
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'start',terminals:['end'],
    nodes:[{id:'start',field:'body_state',value:'standing'},{id:'end',field:'body_state',value:'standing'}],
    transitions:[{id:'direct',source:'start',target:'end',trigger,steps:[step,step]},
      {id:'call',source:'start',target:'end',trigger,steps:[],behavior:{teaching_id:child.teaching_id,completion:'finish'}}],
    decisions:[{source:'start',trigger,mode:'conditions'}]}};
  const record={teaching_id:'compact-parent',revision:1,name:'紧凑白板',definition},opened=[];
  const ui=workspace(fixture,{record,workboardRoot:true,behaviorRecords:[child],onOpenBehavior:(...args)=>opened.push(args)});
  for(const id of ['direct','call']){
    const compact=ui.find(node=>node.props['data-behavior-edge']===id);
    assert.equal(compact.props['data-workboard-transition'],'true');
    const summary=ui.find(node=>node.type===ui.context.BehaviorTransitionLabel,compact);
    assert.equal(summary.props.showEvent,false);
    assert.equal(summary.props.remainingCount,id==='direct'?1:0);
    assert.equal(ui.all(node=>['behavior-branch-condition','behavior-entry-status','behavior-flow-marker','behavior-call-summary'].includes(node.props.className),compact).length,0,
      'A whiteboard transition does not stack branch, admission, finish or expanded-call summary rows');
    assert.equal(ui.all(node=>node.props['data-behavior-play']===id,compact).length,1);
  }
  const call=ui.find(node=>node.props['data-behavior-edge']==='call');
  assert.equal(ui.find(node=>node.type===ui.context.BehaviorTransitionLabel,call).props.actionLabel,child.name,
    'A referenced behavior uses its name without a repeated behavior prefix');
  const expand=ui.find(node=>node.props['data-behavior-call']===child.teaching_id,call);
  assert.equal(expand.type,'button');assert.equal(expand.props.className,'behavior-workboard-call-open');
  assert.equal(expand.props['aria-label'],'展开引用行为');ui.click(expand);ui.render();
  assert.deepEqual(plain(opened),[[child.teaching_id,{transition_id:'call'}]],'The compact expansion icon preserves the original call identity');
  assert.equal(ui.all(node=>node.props.className==='behavior-start-sources').length,0);
  const library=workspace(fixture,{record,behaviorRecords:[child],onOpenBehavior(){}});
  const libraryCall=library.find(node=>node.props['data-behavior-edge']==='call');
  assert.equal(libraryCall.props['data-workboard-transition'],undefined);
  assert.equal(library.find(node=>node.type===library.context.BehaviorTransitionLabel,libraryCall).props.actionLabel,'行为：'+child.name);
  assert.equal(library.all(node=>node.props.className==='behavior-branch-condition',libraryCall).length,1);
  assert.equal(library.all(node=>node.props.className==='behavior-flow-marker',libraryCall).length,1);
  assert.equal(library.find(node=>node.props['data-behavior-call']===child.teaching_id,libraryCall).type,'div',
    'Existing library call cards keep their original summary layout');
  const focus=ui.open('direct');
  assert.equal(ui.all(node=>node.props['aria-label']==='所属决策' || node.props['aria-label']==='编辑共享触发与决策',focus).length,0,
    'Execution editors contain no shared decision summary or return navigation');
  assert.equal(ui.all(node=>node.props['aria-label']==='触发事件' || node.props['aria-label']==='后续流程',focus).length,0);
  assert.deepEqual(plain(ui.graph().terminals),['end']);
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
}

async function pendingActionsStayLocal() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const hello=fixture.catalog.transitions.find(row=>row.action==='Hello' && row.src==='standing');
  const step=B.stepFor(hello),dirty=[];
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'start',terminals:['end'],
    nodes:[{id:'start',field:'body_state',value:'standing'},{id:'end',field:'body_state',value:'standing'}],
    transitions:[{id:'act',source:'start',target:'end',trigger:null,steps:[step]}]}};
  const ui=workspace(fixture,{record:{teaching_id:'pending',revision:1,name:'待选动作',definition},workboardRoot:true,onDirtyChange:value=>dirty.push(value)});
  let focus=ui.open('act');
  const header=ui.find(node=>node.props.className==='workspace-transition-heading',focus);
  assert.equal(ui.all(node=>String(node.props.className || '').includes('eyebrow'),header).length,0);
  assert.equal(ui.all(node=>node.type==='footer',focus).length,0);
  assert.equal(ui.all(node=>node.props['data-behavior-play']==='act',header).length,1,'The header owns the single editor test button');
  const executionLabel=ui.find(node=>node.props.className==='behavior-execution-label',focus);
  assert.equal(ui.all(node=>node.props['aria-label']==='接续动作',executionLabel).length,1,'The add action button sits beside the execution label');
  assert.equal(ui.all(node=>node.props['aria-label']==='接续动作',ui.find(node=>node.props.className==='behavior-sequence',focus)).length,0,
    'Adding an action no longer takes a separate sequence row');
  const before=plain(ui.graph());
  ui.click(ui.find(node=>node.props['aria-label']==='接续动作',focus));ui.render();
  assert.equal(ui.all(node=>node.props['data-pending-step']==='act').length,2,'Canvas and editor project one local pending row');
  assert.deepEqual(plain(ui.graph()),before,'An empty action row never becomes an invalid executable step');
  assert.equal(ui.drafts.at(-1).complete,false);assert.equal(ui.drafts.at(-1).dirty,true);assert.equal(dirty.at(-1),true);
  assert.equal(ui.drafts.at(-1).definition.graph.transitions[0].steps.length,1);
  assert.equal(ui.find(node=>node.props['aria-label']==='保存状态机').props.disabled,true);
  assert.equal(ui.find(node=>node.props['data-behavior-play']==='act',ui.open('act')).props.disabled,true);
  await ui.find(node=>node.props['data-behavior-play']==='act',ui.open('act')).props.onClick({stopPropagation(){}});ui.render();
  assert.equal(ui.executed.length,0,'Handler guards prevent testing through a pending blank row');
  ui.click(ui.find(node=>node.props['aria-label']==='移除待选动作',ui.open('act')));ui.render();
  assert.equal(ui.drafts.at(-1).complete,true);assert.equal(dirty.at(-1),false);
  focus=ui.open('act');ui.click(ui.find(node=>node.props['aria-label']==='接续动作',focus));ui.render();
  let pending=ui.find(node=>node.props['aria-label']==='选择新增动作',ui.open('act'));
  pending.props.onChange({target:{value:B.capabilities(fixture.card,fixture.catalog).actions.find(row=>row.action==='Stretch').id}});ui.render();
  assert.equal(ui.graph().edges[0].definition.steps.length,2);
  assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
  assert.equal(ui.all(node=>node.props['data-pending-step']).length,0);
  focus=ui.open('act');ui.click(ui.find(node=>node.props['aria-label']==='接续动作',focus));ui.render();
  const canvas=ui.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布');
  canvas.props.onKeyDown({key:'z',ctrlKey:true,target:canvas,currentTarget:canvas,preventDefault(){}});ui.render();
  assert.equal(ui.all(node=>node.props['data-pending-step']).length,0,'Undo first discards the editor-only empty row');
  assert.equal(ui.graph().edges[0].definition.steps.length,2,'Undoing an empty row does not undo the prior valid action');
  focus=ui.open('act');ui.click(ui.find(node=>node.props['aria-label']==='接续动作',focus));ui.render();
  chooseShelf(ui,item=>item.action==='Dance1');
  assert.equal(ui.all(node=>node.props['data-pending-step']).length,0,'Selecting a compatible action from materials fills the pending row');
  assert.equal(ui.graph().edges[0].definition.steps.length,3);
  const fresh=workspace(fixture,{record:{teaching_id:'versioned',revision:1,name:'版本保留',definition},workboardRoot:true});
  focus=fresh.open('act');fresh.click(fresh.find(node=>node.props['aria-label']==='接续动作',focus));fresh.render();
  fresh.props.record={...fresh.props.record,revision:2,definition:{...definition,graph:{...definition.graph,
    transitions:[{...definition.graph.transitions[0],steps:[step,step]}]}}};fresh.render();
  assert(fresh.all(node=>node.props['data-pending-step']).length,'A late external version cannot silently discard a local pending row');
  assert.equal(fresh.graph().behaviorIdentity.revision,1);
  fresh.click(fresh.find(node=>node.type==='button' && node.props.children.includes('查看新草案')));fresh.render();
  assert.equal(fresh.all(node=>node.props['data-pending-step']).length,0,'Explicitly loading another source clears local action placeholders');
  assert.equal(fresh.graph().behaviorIdentity.revision,2);
  const full=workspace(fixture,{record:{teaching_id:'twelve',revision:1,name:'最多十二步',definition:{...definition,graph:{...definition.graph,
    transitions:[{...definition.graph.transitions[0],steps:Array.from({length:12},()=>step)}]}}},workboardRoot:true});
  assert.equal(full.find(node=>node.props['aria-label']==='接续动作',full.open('act')).props.disabled,true);
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
}

function decisionSelectionAndTriggerCollision() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const hello=fixture.catalog.transitions.find(row=>row.action==='Hello' && row.src==='standing');
  const person={event_id:'vision.person_presence',where:{detected:true}},hand={event_id:'vision.hand_gesture',where:{gesture:'Open_Palm'}};
  const definition={steps:[],origins:['agent_autonomous'],graph:{entry:'start',terminals:['end'],
    nodes:[{id:'start',field:'body_state',value:'standing'},{id:'end',field:'body_state',value:'standing'}],
    transitions:[{id:'person',source:'start',target:'end',trigger:person,steps:[B.stepFor(hello)]},
      {id:'hand',source:'start',target:'end',trigger:hand,steps:[B.stepFor(hello)]}],
    decisions:[{source:'start',trigger:person,mode:'agent'},{source:'start',trigger:hand,mode:'conditions'}]}};
  const ui=workspace(fixture,{record:{teaching_id:'collision',revision:1,name:'共享事件碰撞',definition}});
  const key=B.decisionKey('start',hand);
  const diamond=ui.find(node=>node.props['data-behavior-decision']===key);
  const before=plain(ui.graph());ui.click(diamond);ui.render();
  assert.equal(ui.find(node=>node.props['data-behavior-decision']===key).props['data-decision-selected'],'true');
  assert.equal(ui.all(node=>node.props['data-transition-selected']==='true').length,0,
    'Selecting a decision never silently selects its first branch');
  assert.equal(ui.all(node=>node.props['data-behavior-focus-edge']).length,0);
  const background=ui.find(node=>node.props.className==='behavior-board__world');
  assert.equal(background.props.inert,'','A decision editor isolates background controls from keyboard focus');
  assert.equal(background.props['aria-hidden'],true);
  assert.deepEqual(plain(ui.graph()),before,'Opening a decision never edits or executes the graph');
  assert.equal(ui.all(node=>node.props['aria-label']==='流程启动来源').length,0,
    'Behavior editors omit the fixed startup explanation');
  let focus=ui.find(node=>node.props['data-behavior-focus-decision']===key);
  ui.find(node=>node.props['aria-label']==='触发事件',focus).props.onChange({target:{value:'group:vision'}});ui.render();
  assert.deepEqual(plain(ui.graph()),before,'An event edit cannot silently merge two decision groups');
  assert(JSON.stringify(ui.all(node=>node.props.role==='alert')).includes('已有相同触发时机'));
  assert.equal(ui.find(node=>node.props['data-behavior-focus-decision']===key).props['data-behavior-focus-decision'],key);
  focus=ui.decision('hand');
  ui.click(ui.find(node=>node.props['data-behavior-branch']==='hand',focus));ui.render();
  assert.equal(ui.find(node=>node.props['data-behavior-focus-edge']==='hand').props['data-transition-selected'],'true');
  assert.equal(ui.find(node=>node.props['data-behavior-decision']===key).props['data-decision-selected'],'false');
  assert.equal(ui.all(node=>node.props['data-behavior-focus-decision']).length,0);
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
}

function selfLoopEndMarkers() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const hello=fixture.catalog.transitions.find(row=>row.action==='Hello' && row.src==='standing');
  const trigger={event_id:'vision.person_presence',where:{detected:true}};
  const definition={steps:[],origins:['user_delegated','agent_autonomous'],graph:{entry:'ready',terminals:[],
    nodes:[{id:'ready',field:'body_state',value:'standing'}],transitions:[{id:'wave',source:'ready',target:'ready',
      trigger,conditions:[],steps:[B.stepFor(hello)],completion:'finish'}]}};
  const ui=workspace(fixture,{record:{teaching_id:'self-loop',revision:1,name:'挥手后结束',definition}});
  const before=plain(ui.graph()),serialized=plain(ui.drafts.at(-1).definition);
  const focus=ui.open('wave');
  assert.equal(ui.all(node=>node.props['aria-label']==='后续流程' || node.props['aria-label']==='标记为结束'
    || node.props['aria-label']==='取消结束标记' || node.props['aria-label']==='所属决策'
    || node.props['aria-label']==='编辑共享触发与决策' || node.props['aria-label']==='触发事件',focus).length,0,
    'The action editor offers neither completion controls nor shared decision navigation');
  assert.deepEqual(plain(ui.graph()),before,'Hiding completion controls never edits an existing finish or terminal definition');
  assert.deepEqual(plain(ui.drafts.at(-1).definition),serialized);
  assert.equal(ui.drafts.at(-1).definition.graph.transitions[0].completion,'finish');
  const C=ui.context.Statechart;
  assert.equal(C.completionFor(ui.graph().edges[0],ui.graph()).kind,'behavior');
  const continued=C.setCompletion(ui.graph(),'wave',false);
  assert.equal(C.completionFor(continued.edges[0],continued).kind,'continue','Completion projection retains its runtime semantics');
  const finished=C.setCompletion(continued,'wave',true);
  assert.equal(finished.edges[0].completion,'finish');
  assert.equal(ui.graph().nodes.length,1,'No extra state is invented for an existing self-loop finish');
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

function go2ExecutionStateAuthoring() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const record={teaching_id:'motion-board',revision:1,name:'移动编排',definition:{steps:[],origins:['user_delegated','agent_autonomous'],graph:{
    entry:'ready',terminals:['moving'],nodes:[{id:'ready',field:'body_state',value:'standing'},
      {id:'moving',field:'body_state',value:'moving'}],transitions:[]}}};
  const ui=workspace(fixture,{record,workboardRoot:true});
  for(const id of ['ready','moving']){
    ui.find(node=>node.props['data-behavior-node']===id).props.onKeyDown({target:1,currentTarget:1,key:'Enter',shiftKey:true,preventDefault(){},stopPropagation(){}});ui.render();
  }
  assert.equal(ui.graph().edges.length,1,'Standing to moving offers a finite Card task.');
  const edge=ui.graph().edges[0];
  assert.equal(edge.target,'moving');assert.equal(edge.completionTarget,'ready');
  assert.equal(edge.completion,'finish','A finite move returning to its source does not become an automatic cycle.');
  assert(!ui.graph().terminals.includes('moving'),'An execution state cannot become a completed-flow terminal.');
  const focused=ui.open(edge.id),fields=ui.find(node=>node.type===ui.context.BehaviorParameterFields,focused);
  fields.props.onChange('distance_m',1);ui.render();
  const payload=ui.drafts.at(-1);
  assert.equal(payload.complete,true,payload.issues.join('；'));
  assert.deepEqual(payload.definition.graph.nodes.map(node=>node.value),['standing']);
  assert.equal(payload.definition.graph.transitions[0].target,'ready');
  assert.equal(payload.layout.edges[0].executionTarget,'moving');
  const scene=ui.context.behaviorBoardSceneLayout(ui.graph(),{}, {cards:new Map(),routes:new Map()},120,56);
  assert(scene.geometries.some(row=>row.isLink && row.sourceNode.id==='moving' && row.targetNode.id==='ready'),
    'The canvas explains the measured return with a read-only link, without another executable action.');
  assert(ui.all(node=>node.props['data-execution-return']===edge.id).length,'The editor explains the running and measured completion states.');
  const restored=workspace(fixture,{record:{...record,definition:payload.definition,layout:payload.layout},workboardRoot:true});
  assert.equal(restored.graph().edges[0].target,'moving');assert.equal(restored.graph().edges[0].completionTarget,'ready');
  assert.equal(restored.drafts.at(-1).complete,true);
  assert.deepEqual(plain(B.graphDefinition(restored.graph()).graph),payload.definition.graph,'Reload preserves executable topology without giving the display node execution authority.');
  const canvas=ui.find(node=>node.props['aria-label']==='可平移和缩放的状态机画布');
  canvas.props.ref.current={focus(){},getBoundingClientRect:()=>({left:0,top:0})};
  const lying=B.capabilities(fixture.card,fixture.catalog).states.find(node=>node.value==='lying');
  canvas.props.onDrop({preventDefault(){},stopPropagation(){},clientX:300,clientY:200,
    dataTransfer:{getData:()=>JSON.stringify({...lying,kind:'state'})},target:{closest(){return null;}}});ui.render();
  assert(ui.graph().nodes.some(node=>node.value==='lying'),'Dragging a state onto the canvas closes the unrelated editor and places the state.');
  assert.equal(ui.all(node=>!!node.props['data-behavior-focus-edge']).length,0);
  assert.match(B.connectionReason(fixture.catalog,{field:'body_state',value:'moving'},{field:'body_state',value:'standing'}),/即时手动控制/);
  assert.match(B.connectionReason(fixture.catalog,{field:'life_state',value:'idle'},{field:'life_state',value:'explore'}),/仅支持手动控制/);
  assert.match(B.connectionReason(fixture.catalog,{field:'body_state',value:'standing'},{field:'life_state',value:'idle'}),/并行状态/);
  assert.equal(ui.executed.length,0,'Editing and reloading never send a physical action.');
  console.log('PASS: finite Go2 movement authoring, exact completion, safe save/reload and state drops while editing.');
}

async function userRequestTransitions() {
  const fixture=fixtures.dog,B=require('../app/src/utils/behaviorDraft.js');
  const step=action=>B.stepFor(fixture.catalog.transitions.find(row=>row.action===action && row.src==='standing'));
  const definition={steps:[],origins:['user_delegated'],graph:{entry:'ready',terminals:['done'],nodes:[
    {id:'ready',field:'body_state',value:'standing'},
    {id:'middle',field:'body_state',value:'standing'},
    {id:'done',field:'body_state',value:'standing'}],transitions:[
    {id:'first',source:'ready',target:'middle',trigger:null,steps:[step('Hello')]},
    {id:'second',source:'middle',target:'done',trigger:null,steps:[step('Dance1')]}]}};
  const manual={event_id:'user.request',where:{}},observation={event_id:'vision.hand_gesture',where:{gesture:'Closed_Fist'}};
  const capabilities=B.capabilities(fixture.card,fixture.catalog),shelf=capabilities.eventCards.find(row=>row.id==='manual');
  assert.equal(shelf.label,'用户请求');assert.equal(shelf.startSource,true);
  assert(!capabilities.eventCards.some(row=>row.id==='user.request'),'The existing user-request shelf card is retained without a second card.');
  assert.deepEqual(plain(B.setTrigger(B.definitionFor([step('Hello')]),shelf,{ignored:'not an observation'},fixture.catalog).trigger),manual,
    'Selecting the existing manual material stores an explicit user request with no fabricated observation fields.');
  assert.equal(B.setTrigger(B.definitionFor([step('Hello')]),null,{},fixture.catalog).trigger,null);
  for(const workboardRoot of [false,true]) {
    const calls=[];
    const ui=workspace(fixture,{workboardRoot,record:{teaching_id:'manual-requests',revision:1,name:'请求转换',definition:plain(definition)},
      onExecute:async payload=>{calls.push(plain(payload));return {training_graph_run_id:'manual-graph-1',behavior_graph_waiting:true};}});
    for(const id of ['first','second']) {
      const selector=ui.find(node=>node.props['aria-label']==='触发事件',ui.decision(id));
      const option=value=>ui.find(node=>node.type==='option' && node.props.value===value,selector);
      assert.equal(option('user.request').props.children.join(''),'用户请求');
      assert.equal(option('').props.children.join(''),'自动继续');
      assert(!selector.props.disabled && !option('user.request').props.disabled && !option('').props.disabled,
        'Both entry and internal transitions offer selectable user requests and automatic continuation.');
      selector.props.onChange({target:{value:'user.request'}});ui.render();
      assert.deepEqual(plain(ui.graph().edges.find(row=>row.id===id).definition.trigger),manual);
      assert.deepEqual(plain(ui.drafts.at(-1).definition.graph.transitions.find(row=>row.id===id).trigger),manual,
        'The save payload retains user.request instead of turning the selection into an automatic edge.');
      const manualSelector=ui.find(node=>node.props['aria-label']==='触发事件',ui.decision(id));
      assert.equal(manualSelector.props.value,'user.request');
      manualSelector.props.onChange({target:{value:''}});ui.render();
      assert.equal(ui.drafts.at(-1).definition.graph.transitions.find(row=>row.id===id).trigger,null);
      ui.find(node=>node.props['aria-label']==='触发事件',ui.decision(id)).props.onChange({target:{value:'user.request'}});ui.render();
    }
    assert.equal(ui.drafts.at(-1).complete,true,ui.drafts.at(-1).issues.join('；'));
    const saveButton=ui.find(node=>node.props['aria-label']==='保存状态机');
    assert.equal(saveButton.props.disabled,false);
    await saveButton.props.onClick();ui.render();
    assert.equal(ui.saved.length,1);
    assert.deepEqual(ui.saved[0].definition.graph.transitions.map(edge=>edge.trigger),[manual,manual],
      'The actual save callback receives both explicit user-request transitions.');
    const execute=async id=>{
      ui.open(id);
      const button=ui.find(node=>node.props['data-behavior-play']===id);
      assert.equal(button.props.disabled,false);
      button.props.onClick({stopPropagation(){}});await Promise.resolve();await Promise.resolve();ui.render();
    };
    await execute('first');
    assert.equal(calls[0].teaching_id,'saved-behavior');assert.equal(calls[0].revision,2);
    assert.equal(calls[0].user_transition_id,'first');
    assert.equal(calls[0].definition.graph.transitions.length,2,'A user request sends the exact whole graph with its selected transition.');
    assert.equal(calls[0].resume_graph_run_id,undefined);
    await execute('second');
    assert.equal(calls[1].user_transition_id,'second');assert.equal(calls[1].resume_graph_run_id,'manual-graph-1');
    assert.equal(calls[1].definition.graph.transitions.length,2,'Continuing uses the original graph rather than a detached action chain.');
    ui.find(node=>node.props['aria-label']==='触发事件',ui.decision('second')).props.onChange({target:{value:observation.event_id}});ui.render();
    assert.deepEqual(plain(ui.drafts.at(-1).definition.graph.transitions.find(row=>row.id==='second').trigger),observation);
    ui.open('second');
    assert.equal(ui.find(node=>node.props['data-behavior-play']==='second').props.disabled,true,
      'An edited definition cannot execute under the previous saved identity.');
    await ui.find(node=>node.props['aria-label']==='保存状态机').props.onClick();ui.render();
    await execute('second');
    assert.equal(calls[2].user_transition_id,undefined);assert.equal(calls[2].resume_graph_run_id,undefined);
    assert.equal(calls[2].definition.graph.transitions.length,2,'Event transitions start the whole saved graph without a detached action test.');
    assert.equal(calls[2].revision,3);
  }
  const ui=workspace(fixture),C=ui.context.Statechart;
  const graph={entry:'ready',terminals:['done'],nodes:plain(definition.graph.nodes),transitions:[
    {...plain(definition.graph.transitions[0]),trigger:manual},
    {...plain(definition.graph.transitions[1]),trigger:null},
    {...plain(definition.graph.transitions[0]),id:'observed',trigger:observation}]};
  const payload={name:'请求转换',board_id:null,teaching_id:null,board_revision:0,expected_revision:0,
    definition:{steps:[],origins:['user_delegated','agent_autonomous'],graph},external_trigger:manual};
  const base=C.baseControlSave(payload);
  assert.deepEqual(plain(base.options.entrySettings),[],
    'Base control saves send settings only; the graph is the unique event definition.');
  assert.deepEqual(plain(C.entryEvents(base.options.behavior.definition.graph).map(entry=>entry.trigger)),[observation],
    'The server can derive only first-node observations, excluding user requests and continuation.');
  assert(!Object.hasOwn(base.options,'entries'));
  assert.deepEqual(plain(C.entryEvents({...graph,transitions:[graph.transitions[0]]})),[]);
  console.log('PASS: user-request and automatic options at entries/internal transitions, unchanged shelf, exact manual execution/resume, observation tests and subscription exclusion.');
}

async function unifiedTriggerAuthoring() {
  const fixture=plain(fixtures.dog),B=require('../app/src/utils/behaviorDraft.js');
  const spec=fixture.catalog.transitions.find(edge=>edge.action==='Hello' && edge.src==='standing');
  const person={event_id:'vision.person_presence',where:{detected:true}};
  const gesture={event_id:'vision.hand_gesture',where:B.eventDefaults(B.capabilities(fixture.card,fixture.catalog).events.find(event=>event.id==='vision.hand_gesture'))};
  const definition={origins:['user_delegated','agent_autonomous'],steps:[],graph:{entry:'first',terminals:['end'],nodes:[
    {id:'first',field:'body_state',value:'standing'},{id:'wait',field:'body_state',value:'standing'},
    {id:'end',field:'body_state',value:'standing'}],transitions:[
      {id:'begin',source:'first',target:'wait',trigger:person,steps:[B.stepFor(spec)]},
      {id:'later',source:'wait',target:'end',trigger:gesture,steps:[B.stepFor(spec)]}]}};
  const ui=workspace(fixture,{record:{teaching_id:'root-graph',revision:1,name:'事件同步',definition}});
  let select=ui.find(node=>node.props['aria-label']==='触发事件',ui.decision('begin'));
  assert(ui.all(node=>node.type==='option' && node.props.value==='system.timer',select).length);
  select.props.onChange({target:{value:'vision.hand_gesture'}});ui.render();
  const payload=plain(ui.drafts.at(-1));
  assert.equal(payload.definition.graph.transitions[0].trigger.event_id,'vision.hand_gesture');
  assert(!Object.hasOwn(payload,'external_entries'));
  assert(!JSON.stringify(payload.definition.graph).includes('external_trigger'));
  assert.equal(ui.context.Statechart.entryEvents(payload.definition.graph).length,1,
    'The later wait never becomes an automatic start even when both states are physically standing.');
  select=ui.find(node=>node.props['aria-label']==='触发事件',ui.decision('later'));
  assert(!ui.all(node=>node.type==='option' && node.props.value==='system.timer',select).length);
  const before=plain(ui.graph());
  select.props.onChange({target:{value:'system.timer'}});ui.render();
  assert.deepEqual(plain(ui.graph()),before,'Attempting an internal timer cannot alter the saved graph');
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
  const sync=workspace(fixture,{record:{teaching_id:'needs-sync',revision:2,name:'待同步迎宾',definition,
    draft_dirty:true,entry_sync_required:true}});
  await sync.settleLayout();
  assert.equal(sync.find(node=>node.props['aria-label']==='保存状态机').props.disabled,false,
    'An existing library graph can be explicitly resaved to synchronize listeners without arbitrary edits.');
  assert.equal(sync.saved.length,0,'Opening a graph never silently persists listener changes.');
  const paused=workspace(fixture,{record:{teaching_id:'paused-graph',revision:2,name:'暂停迎宾',definition,response_enabled:false}});
  assert(JSON.stringify(paused.all(node=>node.props.role==='status')).includes('编排已暂停'),
    'A persisted library pause is visible in the existing canvas feedback.');
  console.log('PASS: standalone graph entry edits are the sole trigger definition; same-state later waits remain internal and timer placement is explicit.');
}

function executionEventAuthoring() {
  const fixture=plain(fixtures.lamp),B=require('../app/src/utils/behaviorDraft.js');
  const event={id:'device.execution',name:'执行过程',fields:{source_unit_id:'string',execution_kind:'string',execution_id:'string',phase:'string'}};
  fixture.catalog.events=[...fixture.catalog.events.filter(row=>row.id!==event.id),event];
  fixture.catalog.event_sources=[{unit_id:'go2',name:'皮皮狗',executions:[
    {execution_kind:'behavior',execution_id:'welcome',name:'迎宾',revision:2},
    {execution_kind:'task',execution_id:'patrol',name:'巡逻',revision:3}]}];
  const step=B.stepFor(fixture.catalog.transitions.find(row=>row.action==='BLINK' && row.src==='OFF'),{count:3});
  const definition={origins:['user_delegated','agent_autonomous'],reusable:true,steps:[],graph:{
    entry:'ready',terminals:['done'],nodes:[{id:'ready',field:'ism',value:'OFF'},{id:'done',field:'ism',value:'OFF'}],
    transitions:[{id:'flash',source:'ready',target:'done',trigger:null,conditions:[],steps:[step]}]}};
  const ui=workspace(fixture,{record:{teaching_id:'lamp-flow',revision:1,name:'迎宾提示',definition}});
  ui.find(node=>node.props['aria-label']==='触发事件',ui.decision('flash')).props.onChange({target:{value:event.id}});ui.render();
  const edit=(key,value)=>{
    const focused=ui.decision('flash');
    const parameters=ui.find(node=>node.props.eventFields,focused);
    const rendered=ui.context.BehaviorMaterialParameters(parameters.props);
    const fields=ui.find(node=>node.type===ui.context.BehaviorParameterFields,rendered);
    const native=ui.context.BehaviorParameterFields(fields.props);
    ui.find(node=>node.props['data-field']===key,native).props.onChange({target:{value}});ui.render();
  };
  for(const phase of ['started','ended','failed','cancelled']) {
    edit('phase',phase);
    const trigger={event_id:event.id,where:{source_unit_id:'go2',execution_kind:'behavior',execution_id:'welcome',phase}};
    assert.deepEqual(plain(ui.graph().edges[0].definition.trigger),trigger);
    assert.deepEqual(plain(ui.drafts.at(-1).definition.graph.transitions[0].trigger),trigger);
    assert.equal(ui.graph().dirty,true,'Event parameter edits mark the task draft dirty.');
  }
  edit('execution_ref','task:patrol');
  const trigger=ui.graph().edges[0].definition.trigger;
  assert.equal(trigger.where.execution_kind,'task');assert.equal(trigger.where.execution_id,'patrol');
  assert(!JSON.stringify(ui.drafts.at(-1)).includes('execution_ref'),'Combined selector never escapes into authored wire content.');
  const reopened=workspace(fixture,{record:{teaching_id:'lamp-flow',revision:2,name:'迎宾提示',definition:ui.drafts.at(-1).definition}});
  const parameters=reopened.find(node=>node.props.eventFields,reopened.decision('flash'));
  assert.deepEqual(plain(parameters.props.value.params),plain(trigger.where),'Reloading the existing editor preserves kind, ID and phase.');
  assert.equal(ui.saved.length,0);assert.equal(ui.executed.length,0);
  assert.equal(reopened.saved.length,0);assert.equal(reopened.executed.length,0);
  console.log('PASS: execution phases and grouped object edits roundtrip through the existing task event editor, draft projection and reopening without execution.');
}

(async()=>{
  if(process.argv.includes('--unified-triggers')){await unifiedTriggerAuthoring();timerMaterialsRequireConnectedTransition();return;}
  if(process.argv.includes('--execution-events')){executionEventAuthoring();return;}
  if(process.argv.includes('--user-requests')){await userRequestTransitions();return;}
  if(process.argv.includes('--go2-authoring')){go2ExecutionStateAuthoring();return;}
  editorPlacementKeepsLabelVisible();
  await baseControlTriggerLabels();
  await editableBase('dog','Hello');
  await editableBase('lamp','BLINK');
  await baseBatchSaveKeepsConcurrentEdits();
  internalEvents();manualOnly();executionSettingsSurviveSwitching();decisionBranches('conditions');decisionBranches('agent');
  independentResponseDecisions();whiteboardCompactSummaryKeepsOtherContexts();await pendingActionsStayLocal();decisionSelectionAndTriggerCollision();selfLoopEndMarkers();quickEventActions();timerMaterialsRequireConnectedTransition();existingBehaviorReference();executionEventAuthoring();
  console.log('PASS: persisted base-control overlays and protected native source definitions; event/branch editing; empty-event action insertion; eight standing gestures; explicit drop targets; saved behavior references and reopening without execution.');
})().catch(error=>{console.error(error);process.exitCode=1;});
