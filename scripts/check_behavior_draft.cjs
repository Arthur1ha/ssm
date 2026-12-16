/* Pure editor contract checks against current Card-derived capabilities.
 * Reads declarations only; no API, model, saved data or hardware is contacted. */
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const B = require('../app/src/utils/behaviorDraft.js');
const fixtureFile=process.env.SSM_CHECK_BEHAVIOR_FIXTURE;
const fixtures = JSON.parse(fixtureFile ? require('node:fs').readFileSync(fixtureFile,'utf8') : execFileSync('uv',['run','python','-c',`
import json
from cloud.go2.card import _build_go2_card
from cloud.cards.builder import build_card_from_manifest
from cloud.agents.common.training.catalog import catalog_for
from edge.lamp_contract import FSM_VERSION
dog = _build_go2_card()
lamp = build_card_from_manifest({'unit_id':'test_lamp','name':'测试灯','firmware_ver':'test',
 'agent_type':'actuator','fsm_version':FSM_VERSION,
 'capabilities':[{'action':'SET_STEADY'},{'action':'TURN_OFF'},{'action':'BLINK'}]})
print(json.dumps({name:{'card':card,'catalog':catalog_for(card, source_cards=[dog,lamp])} for name,card in [('dog',dog),('lamp',lamp)]}))
`],{encoding:'utf8',env:{...process.env,UV_CACHE_DIR:process.env.UV_CACHE_DIR || '/tmp/ssm-uv-cache'}}));
const {card,catalog}=fixtures.dog;
const items=B.capabilities(card,catalog);
const timer=items.events.find(item=>item.id==='system.timer');
assert(timer,'Confirmed teaching catalogs expose server timer events.');
const timerDefaults=B.eventDefaults(timer);
assert.deepEqual(timerDefaults,{kind:'daily',timezone:'Asia/Shanghai'});
const daily=B.eventSpec(timer,{...timerDefaults,time:'09:30'});
assert.equal(daily.schema.properties.time.format,'time');
assert(!daily.schema.properties.at && !daily.schema.properties.minutes);
const delayWhere=B.updateEventParams(timer,{...timerDefaults,time:'09:30'},'kind','delay');
assert.deepEqual(delayWhere,{timezone:'Asia/Shanghai',kind:'delay'},'Switching timer mode removes obsolete time fields.');
assert(B.parameterIssues(B.eventSpec(timer,delayWhere).schema,{...delayWhere,minutes:0}).length);
assert.equal(B.parameterIssues(daily.schema,{...timerDefaults,time:'25:30'}).length,1);
assert.equal(B.eventSpec(timer,{kind:'once'}).schema.properties.at.format,'datetime-local');
assert.deepEqual(B.eventGroups(items.eventCards).map(group=>group.label),['用户触发','本机感知','同伴事件','系统事件']);
const entryOptions=B.eventOptions(items),internalOptions=B.eventOptions(items,{internal:true});
const eventShelf=B.eventOptions(items,{includeStartSources:true});
assert(eventShelf.eventCards.some(item=>item.id==='manual' && item.startSource),'User request remains an actionable source in the event shelf.');
assert(!entryOptions.eventCards.some(item=>item.id==='manual'),'Event selectors do not present a start source as an internal waiting event.');
assert(!internalOptions.events.some(item=>item.id==='manual'));
assert(entryOptions.events.some(event=>event.id==='system.timer'),'Timers remain available for external starts.');
assert(entryOptions.eventCards.some(event=>event.id==='system.timer'));
assert(!internalOptions.events.some(event=>event.id==='system.timer'),'Timers cannot become internal wait events.');
assert(!internalOptions.eventCards.some(event=>event.id==='system.timer'));
assert(items.eventCards.some(event=>event.id==='system.timer'),'Context filtering leaves the shared catalog intact.');
const unavailableGesture={id:'vision.hand_gesture',kind:'event',available:false,availabilityReason:'手势模型未加载'};
const filtered=B.eventOptions({events:[unavailableGesture],eventCards:[
  {id:'manual',manual:true},
  {id:'group:observations',variants:[unavailableGesture,{id:'removed'}]}]}, {internal:true});
assert.deepEqual(filtered.events,[unavailableGesture],'Unavailable declared events remain editable with their availability reason.');
assert.deepEqual(filtered.eventCards[0].variants,[unavailableGesture],'Both shelf and select use the same declared event options.');
assert.equal(filtered.eventCards.length,1);
const sharedAction=items.events.find(item=>item.id==='device.action_started');
const lampSource=catalog.event_sources.find(item=>item.unit_id===fixtures.lamp.card.unit_id);
assert(lampSource,'Event source options project the other fixture Card.');
const sourceWhere={source_unit_id:lampSource.unit_id,action:'BLINK',params:{r:0,g:0,b:255,count:3}};
const sourceFields=B.eventSpec(sharedAction,sourceWhere);
assert.equal(sourceFields.schema.properties.action['x-enum-labels'].BLINK,'闪烁');
assert.equal(sourceFields.schema.properties['params.r'].maximum,255);
assert.equal(sourceFields.schema.properties['params.r'].readOnly,true,'Legacy RGB is retained without exposing numeric color inputs.');
assert.equal(sourceFields.schema.properties.color.emptyLabel,'原精确颜色');
assert.equal(B.eventValues(sharedAction,sourceWhere)['params.b'],255);
assert.deepEqual(B.updateEventParams(sharedAction,sourceWhere,'params.b',128),
  {...sourceWhere,params:{r:0,g:0,b:128,count:3}},'Editing event parameters preserves the nested saved condition.');
assert.deepEqual(B.updateEventParams(sharedAction,sourceWhere,'source_unit_id','replacement'),
  {source_unit_id:'replacement'},'Changing source clears obsolete source-specific conditions.');
assert.deepEqual(B.updateEventParams(sharedAction,sourceWhere,'action','TURN_OFF'),
  {source_unit_id:lampSource.unit_id,action:'TURN_OFF'},'Changing action clears obsolete RGB/count conditions.');
const categoryWhere=B.updateEventParams(sharedAction,sourceWhere,'color','red');
assert.deepEqual(categoryWhere,{source_unit_id:lampSource.unit_id,action:'BLINK',color:'red',params:{count:3}},
  'Choosing a category replaces exact RGB atomically and keeps unrelated filters.');
assert.deepEqual(sourceWhere.params,{r:0,g:0,b:255,count:3},'Opening or editing never mutates a saved legacy rule.');
assert.deepEqual(B.eventSpec(sharedAction,categoryWhere).schema.properties.color.enum,
  catalog.color_matching.colors.map(item=>item.id),'Color choices come from the server matching contract.');
assert.deepEqual(B.updateEventParams(sharedAction,categoryWhere,'action','TURN_OFF'),
  {source_unit_id:lampSource.unit_id,action:'TURN_OFF'});
assert(!B.eventSpec(sharedAction,{source_unit_id:lampSource.unit_id,action:'TURN_OFF'}).schema.properties.color,
  'Only actions with actual RGB parameters offer color filtering.');
const parameterEvent=items.events.find(item=>item.id==='device.parameter_changed');
const parameterWhere=B.eventDefaults(parameterEvent);
assert.deepEqual(parameterWhere,{source_unit_id:lampSource.unit_id,parameter:'color',color:'red'});
const legacyParameter={source_unit_id:lampSource.unit_id,parameter:'color',r:0,g:0,b:255};
assert.deepEqual(B.eventSelection(parameterEvent,legacyParameter),legacyParameter,'Legacy exact RGB is not silently categorized.');
assert.deepEqual(B.updateEventParams(parameterEvent,legacyParameter,'color','blue'),
  {source_unit_id:lampSource.unit_id,parameter:'color',color:'blue'});
assert.deepEqual(B.updateEventParams(parameterEvent,parameterWhere,'parameter','brightness'),
  {source_unit_id:lampSource.unit_id,parameter:'brightness'});
const coloredAction=B.setTrigger(B.definitionFor([B.stepFor(catalog.transitions.find(edge=>edge.action==='Hello'))]),sharedAction,categoryWhere,catalog);
assert.deepEqual(B.definitionIssues(coloredAction,catalog),[]);
const coloredGraph=B.graphFromRecord(card,catalog,{name:'红灯问候',definition:coloredAction});
assert.deepEqual(coloredGraph.edges[0].definition.trigger,coloredAction.trigger,'Save/reload retains category and action filters.');
assert.equal(B.eventSpec(items.events.find(item=>item.id==='device.state_changed'),
  {source_unit_id:lampSource.unit_id,state_field:'ism'}).schema.properties.value['x-enum-labels'].OFF,'熄灭');
const groups=[...items.actions,...items.skills].flatMap(group=>group.variants || [group]);
const group=action=>groups.find(item=>item.action===action);
const body=catalog.transitions.find(edge=>edge.action==='Hello');
const dance=catalog.transitions.find(edge=>edge.action==='Dance1');
const initial=B.baseGraph(card,catalog);
assert.deepEqual(initial.nodes.map(node=>node.value).sort(),['standing','lying','sitting','moving','idle','play','explore','rest'].sort());
assert.deepEqual(items.states.map(node=>node.value).sort(),initial.nodes.map(node=>node.value).sort(),
  'The capability shelf and base board expose the same stable states.');
const shelfIds=new Set(groups.flatMap(group=>group.transitions.map(spec=>spec.id)));
for(const choice of initial.edges.flatMap(edge=>edge.alternatives || []))
  assert(shelfIds.has(choice.id),'Every base board command has a capability material: '+choice.id);
const nativeMaterial=groups.find(group=>group.action==='Move');
assert(nativeMaterial.manualOnly,'Continuous motion remains manual rather than becoming a teaching.');
assert.equal(B.compatibleStep(nativeMaterial,null),null,'Manual controls cannot enter teaching action selectors or steps.');
assert.deepEqual(nativeMaterial.schema,initial.edges.find(edge=>edge.controlTransition.velocity_control).controlSpec.params_schema);
assert(initial.nodes.every(node=>!node.phase && node.kind!=='phase'),'Movement remains a real Card state.');
assert(initial.edges.every(edge=>!edge.structural),'The base graph cannot invent phase events.');
const represented=new Set(initial.edges.flatMap(edge=>(edge.alternatives || []).flatMap(choice=>(choice.definition?.steps || []).flatMap(step=>step.transition_ids))));
const visibleIds=catalog.transitions.filter(edge=>edge.trainable && !edge.cloud_action).map(edge=>edge.id);
assert.deepEqual([...represented].sort(),visibleIds.sort(),'Grouping must preserve every composable action, including all same-state actions and navigation skills.');
assert(initial.edges.some(edge=>edge.alternatives?.length>1));
const noCatalog=B.baseGraph(card,null);
assert(noCatalog.edges.some(edge=>edge.controlTransition.velocity_control),'Native movement remains available without the teaching catalog.');
assert(noCatalog.edges.every(edge=>edge.definition===null),'Missing teaching capability data cannot authorize a definition.');
const loadingItems=B.capabilities(card,null);
assert.deepEqual(loadingItems.actions.map(item=>item.action).sort(),items.actions.filter(item=>item.action!=='send_message').map(item=>item.action).sort(),
  'Loading the teaching catalog must not move skill cards out of the action shelf.');
const send=group('send_message'),incoming=items.events.find(item=>item.id==='peer.message');
assert(send && !loadingItems.actions.some(item=>item.action==='send_message'));
for(const edge of send.transitions) {
  const position={field:edge.state_field,value:edge.src};
  const step=B.compatibleStep(send,position,{target:lampSource.unit_id,content:'准备 好了'});
  assert.deepEqual(step.transition_ids,[edge.id],'Communication stays in the authored region and state.');
  assert.deepEqual(B.stepEnd(step,catalog),position);
  assert(!B.optionsBetween(catalog,position,position,{base:true}).some(row=>row.cloud_action));
}
const anyMessage=B.eventDefaults(incoming);
assert.deepEqual(anyMessage,{source_unit_id:lampSource.unit_id});
const exact=B.updateEventParams(incoming,anyMessage,'content','准备 好了');
assert.deepEqual(exact,{...anyMessage,content:'准备 好了'});
assert.deepEqual(B.updateEventParams(incoming,exact,'content',undefined),anyMessage);
const noPeers=structuredClone(send);
noPeers.schema.properties.target.enum=[];
assert.equal(B.compatibleStep(noPeers,null),null);
assert.equal(loadingItems.skills.length,0,'Composable skill materials wait for the teaching catalog.');
assert(initial.edges.every(edge=>edge.controlTransition?.action && !edge.readOnly && !edge.observation),
  'The editable card collection contains only declared controls, never telemetry feedback cards.');
const controls=initial.edges.flatMap(edge=>edge.alternatives || []);
assert(!controls.some(choice=>choice.controlTransition.action==='EnterMoveControl'),'Movement preparation is part of the native entry, not another board event.');
assert(!controls.some(choice=>['Move','StopMove'].includes(choice.controlTransition.action)
  && choice.controlTransition.src==='moving' && choice.controlTransition.dst==='moving'),'Velocity refreshes and stop requests cannot add movement self-loops.');
assert(!controls.some(choice=>choice.controlTransition.safety || choice.controlTransition.action==='STOP'),
  'Retired custom stop controls must not be projected into board relationships.');
assert(controls.every(choice=>choice.controlTransition.id===choice.id),'Control commands retain exact Card transition identity.');
const region=card.state_machine.regions.find(region=>region.id===card.state_machine.primary_region);
const displayedStates=new Set(initial.nodes.map(node=>node.value));
assert(!region.transitions.some(raw=>raw.action==='STOP'),
  'The Card must not declare the retired custom stop command.');
const expectedControls=card.state_machine.regions.flatMap(region=>region.transitions).filter(raw=>raw.action && !raw.safety && displayedStates.has(raw.src)
  && raw.action!=='EnterMoveControl'
  && !(raw.src==='moving' && raw.dst==='moving' && ['Move','StopMove'].includes(raw.action)));
assert.deepEqual(controls.map(choice=>choice.id).sort(),expectedControls.map(raw=>raw.id).sort(),'Default controls retain every manual command available from displayed states.');
const nodeValue=id=>initial.nodes.find(node=>node.id===id)?.value;
const observations=initial.links;
const expectedObservations=card.state_machine.regions.flatMap(region=>region.transitions).filter(raw=>!raw.action && !raw.safety
  && displayedStates.has(raw.src) && displayedStates.has(raw.dst)
  && !initial.edges.some(edge=>nodeValue(edge.source)===raw.src && nodeValue(edge.target)===raw.dst));
assert.deepEqual(observations.map(edge=>edge.observationTransition.id).sort(),expectedObservations.map(raw=>raw.id).sort(),
  'Only missing physical connections survive as passive links, with the original Card identity.');
assert(observations.every(link=>link.readOnly && !link.definition && !link.controlTransition && !link.alternatives),
  'Passive links cannot acquire executable definitions or action choices.');
assert(!observations.some(edge=>edge.observationTransition.trigger==='motion_observed'),
  'The existing movement command already explains standing to moving; no duplicate feedback component is needed.');
assert(!observations.some(edge=>edge.observationTransition.trigger==='motion_stationary'),
  'The explicit StopMove command represents the return without a duplicate passive line.');
assert(observations.every(link=>B.edgePayload(link,catalog).readOnly && !B.edgePayload(link,catalog).definition),
  'Passive feedback cannot be dispatched or saved as teaching actions.');
const finiteCommands=controls.filter(choice=>choice.controlTransition.completion_state==='standing'
  && choice.controlTransition.dst==='moving');
assert(finiteCommands.some(choice=>choice.controlTransition.action==='MOVE'));
assert(finiteCommands.some(choice=>choice.controlTransition.action==='NAVIGATE'));
for(const command of finiteCommands){
  const relationship=initial.edges.find(edge=>edge.alternatives?.some(choice=>choice.id===command.id));
  assert.equal(nodeValue(relationship.source),'standing');
  assert.equal(nodeValue(relationship.target),'moving','A finite task enters moving rather than collapsing into a standing self-loop.');
  assert.equal(B.stepEnd(command.definition.steps[0],catalog).value,'standing',
    'Task completion and teaching continuation still require the original stable completion state.');
}
const standing=initial.nodes.find(node=>node.value==='standing'),moving=initial.nodes.find(node=>node.value==='moving');
const nativeMotion=initial.edges.find(edge=>edge.source===standing.id && edge.target===moving.id);
assert.equal(nativeMotion.controlTransition.action,'Move','Basic native velocity movement is the default, never a finite distance or navigation task.');
assert(nativeMotion.controlTransition.velocity_control);
assert.equal(nativeMotion.definition,null,'Basic continuous movement cannot become a teaching step.');
assert.deepEqual(nativeMotion.controlParams,{direction:'forward',speed:.3});
assert.deepEqual(nativeMotion.controlSpec.params_schema,nativeMotion.controlTransition.velocity_control.params_schema);
assert(nativeMotion.alternatives.some(choice=>choice.controlTransition.action==='MOVE' && choice.definition));
assert(nativeMotion.alternatives.some(choice=>choice.controlTransition.action==='NAVIGATE' && choice.definition));
const nativeStop=initial.edges.find(edge=>nodeValue(edge.source)==='moving' && nodeValue(edge.target)==='standing');
assert.equal(nativeStop.controlTransition.action,'StopMove','Movement has a clickable native stop on the return to standing.');
assert.equal(nativeStop.controlTransition.trigger,'StopMove');
assert.equal(nativeStop.label,'停止移动');
assert.equal(nativeStop.definition,null,'Native stopping never enters a teaching Graph.');
assert.deepEqual(nativeStop.controlParams,{});
assert(noCatalog.edges.some(edge=>edge.controlTransition.action==='StopMove'
  && edge.controlTransition.src==='moving' && edge.controlTransition.dst==='standing'),
  'Stopping remains available while the teaching catalog loads.');
assert(!initial.edges.some(edge=>edge.source===moving.id && edge.target===moving.id));
assert(region.transitions.some(raw=>raw.action==='EnterMoveControl') && region.transitions.some(raw=>raw.action==='StopMove'),
  'Board filtering cannot remove original preparation or stopping declarations.');
const baseMotionOptions=B.optionsBetween(catalog,standing,moving,{base:true,states:initial.nodes});
assert(baseMotionOptions.some(edge=>edge.action==='MOVE'));
assert(baseMotionOptions.some(edge=>edge.action==='NAVIGATE'),
  'Connecting the displayed standing and moving ports must offer the same finite tasks as the base relationship.');
assert.deepEqual(B.optionsBetween(catalog,standing,moving).map(edge=>edge.id),baseMotionOptions.map(edge=>edge.id),
  'Authoring offers the same finite movement tasks, while keeping their measured completion separate.');
const baseSelfOptions=B.optionsBetween(catalog,standing,standing,{base:true,states:initial.nodes});
assert(baseSelfOptions.some(edge=>edge.action==='Hello'),'Compact transient gestures remain available on the displayed self-loop.');
assert(!baseSelfOptions.some(edge=>['MOVE','NAVIGATE'].includes(edge.action)),
  'Finite movement cannot be selected as a base standing self-loop.');
assert(items.actions.some(item=>item.action==='LIFE'),'Behavior transitions remain available from the same Card-derived action catalog.');
assert(items.states.every(item=>!['greeting','dancing1'].includes(item.value)),'Transient poses belong to actions.');
const seeing=items.eventCards.find(item=>item.id==='group:vision');
assert(seeing && seeing.label==='看到','Visual events share one user-facing entry.');
assert.deepEqual(seeing.variants.map(item=>item.variantLabel),['人','主人','陌生人','物品']);
assert.deepEqual(seeing.variants.map(item=>item.id),
  ['vision.person_presence','vision.owner_recognized','vision.stranger_recognized','vision.target_presence'],
  'The shared selector preserves the actual observation evidence contract.');
assert(!items.eventCards.some(item=>item.id==='vision.face_presence' || item.label==='识别到'));
assert(!items.events.some(item=>item.id==='vision.face_presence'),'Retired face events are absent from the current catalog.');
assert.deepEqual(B.eventDefaults(seeing.variants.find(item=>item.id==='vision.owner_recognized')),{recognized:true});
assert.deepEqual(B.eventDefaults(seeing.variants.find(item=>item.id==='vision.person_presence')),{detected:true});
assert(items.eventCards.some(item=>item.id==='manual' && item.startSource),'User requests remain available from the capability shelf.');
assert.equal(items.startSources[0].label,'用户请求');
assert.equal(items.startSources[0].kind,'start');
const handGesture=items.eventCards.find(item=>item.id==='vision.hand_gesture');
assert(handGesture,'The Card-derived event shelf exposes gesture recognition.');
assert.deepEqual(handGesture.schema.properties.gesture.enum,
  ['Closed_Fist','Open_Palm','Pointing_Up','Thumb_Up','Thumb_Down','Victory','ILoveYou']);
const bodyRecognition=items.eventCards.find(item=>item.id==='vision.body_posture');
assert.equal(bodyRecognition.label,'姿态识别');
assert.equal(bodyRecognition.variants,undefined,'All body actions use a single condition selector.');
assert.deepEqual(bodyRecognition.schema.properties.posture.enum,
  ['standing','crouching','one_hand_raised','both_hands_raised','arms_extended','crouch_to_stand']);
assert.deepEqual(Object.keys(bodyRecognition.schema.properties),['posture']);
assert(B.eventGroups(items.eventCards).find(group=>group.id==='local').items.includes(bodyRecognition));
for(const [event,where] of [[handGesture,{gesture:'Thumb_Up'}],
  [bodyRecognition,{posture:'both_hands_raised'}],
  [bodyRecognition,{posture:'crouch_to_stand'}]]) {
  const triggered=B.setTrigger(B.definitionFor([B.stepFor(body)]),event,where,catalog);
  assert.deepEqual(triggered.trigger,{event_id:event.id,where});
  const restored=B.graphFromRecord(card,catalog,{name:'感知教导',definition:triggered});
  assert.deepEqual(restored.edges[0].definition.trigger,triggered.trigger,
    'Restoring recognition material preserves exact observation ID and selected condition.');
}
for(const event of items.events)for(const [key,spec] of Object.entries(event.schema.properties || {}))
  if(['recognized','detected'].includes(key))assert.equal(spec.readOnly,true,'Evidence predicates are not editable controls.');
const definition=B.definitionFor([B.stepFor(body),B.stepFor(dance)],
  {event_id:'vision.owner_recognized',where:{recognized:true}});
const self=B.graphFromRecord(card,catalog,{definition,name:'通用动作组合'});
assert.equal(self.nodes.length,1);
assert.equal(self.edges[0].source,self.edges[0].target);
assert.equal(self.edges[0].definition.steps.length,2);
assert.deepEqual(B.definitionIssues(definition,catalog),[]);
assert.deepEqual(definition.steps.map(step=>step.transition_ids[0]),[body.id,dance.id]);
assert.equal(B.edgePayload(self.edges[0],catalog).definition.steps.length,2,'A triangle receives the whole ordered sequence.');
assert.equal(definition.trigger.where.recognized,true,'Manual execution must not mutate the saved trigger.');
const named=group('NAVIGATE');
assert(named,'Named navigation is an existing declared composable skill.');
const plan=B.appendStep(B.definitionFor([B.stepFor(body)]),named,{target_type:'location',target:'工作台'},catalog);
const path=B.graphFromRecord(card,catalog,{definition:plan,name:'问候后导航'});
assert.deepEqual(path.nodes.map(node=>node.value),['standing']);
assert.equal(path.edges.length,1,'One event starts one complete sequence across its projected path.');
assert.equal(path.edges[0].via.length,0);
assert.equal(path.edges[0].definition.steps.length,2);
assert.deepEqual(B.definitionIssues(plan,catalog),[]);
const relative=group('MOVE');
const moveDefinition=B.appendStep(B.definitionFor([B.compatibleStep(relative,{field:'body_state',value:'standing'},
  {direction:'forward',distance_m:1.25})]),relative,{direction:'turn_left',angle_deg:35},catalog);
const motionGraph=B.graphFromRecord(card,catalog,{definition:moveDefinition,name:'连续移动'});
assert.deepEqual(motionGraph.nodes.map(node=>node.value),['standing']);
assert.equal(motionGraph.edges.length,1);
const motionExecution=motionGraph.edges[0];
assert.deepEqual(motionExecution.definition,moveDefinition,'Every ordered native step remains in the teaching definition.');
assert.deepEqual(B.definitionIssues(motionExecution.definition,catalog),[]);
assert.deepEqual(B.graphFromRecord(card,catalog,{definition:B.edgePayload(motionExecution,catalog).definition})
  .edges[0].definition,moveDefinition,'Save/reload preserves the whole teaching without synthetic runtime phases.');
const layout={nodes:motionGraph.nodes.map(node=>({id:node.id,field:node.field,value:node.value,x:node.x+15,y:node.y+20})),
  edges:[{id:'behavior_main',sourcePort:'bottom',targetPort:'left',position:{x:75,y:125}}]};
const positioned=B.graphFromRecord(card,catalog,{definition:moveDefinition,layout});
assert.equal(positioned.nodes[0].x,motionGraph.nodes[0].x+15);
assert.deepEqual(positioned.edges[0].position,{x:75,y:125});
assert.equal(positioned.edges[0].sourcePort,'bottom');
assert.deepEqual(positioned.edges[0].definition,moveDefinition,'Presentation coordinates cannot change executable steps.');
const freeAnchors={sourceAnchor:{x:0.23,y:0},targetAnchor:{x:1,y:0.71},inputSide:'top',outputSide:'bottom'};
const anchored=B.graphFromRecord(card,catalog,{definition:moveDefinition,layout:{...layout,
  edges:[{...layout.edges[0],...freeAnchors}]}});
for(const [key,value] of Object.entries(freeAnchors))assert.deepEqual(anchored.edges[0][key],value,
  'Saved perimeter connection positions and vertical card sides restore exactly');
assert.deepEqual(anchored.edges[0].definition,moveDefinition,'Free connection positions remain presentation metadata.');
for(const invalid of [{x:0.4,y:0.6},{x:0,y:1.01},{x:-0.01,y:0},{x:NaN,y:0},{x:1,y:Infinity},
  {x:'0',y:0.7},{x:false,y:0.7},{x:0,y:0.7,actor:'admin'}]){
  const rejected=B.graphFromRecord(card,catalog,{definition:moveDefinition,layout:{...layout,
    edges:[{id:'behavior_main',sourceAnchor:invalid,targetAnchor:invalid}]}});
  assert.equal(rejected.edges[0].sourceAnchor,undefined,'Invalid perimeter anchors never enter the displayed graph');
  assert.equal(rejected.edges[0].targetAnchor,undefined);
}
const tampered=B.graphFromRecord(card,catalog,{definition:moveDefinition,layout:{nodes:[{...layout.nodes[0],value:'invented',x:NaN,y:0}],
  edges:[{id:'behavior_main',sourcePort:'invented',position:{x:Infinity,y:0}}]}});
assert.equal(tampered.nodes[0].x,motionGraph.nodes[0].x);
assert.equal(tampered.edges[0].position,undefined);
assert.equal(tampered.edges[0].sourcePort,undefined);
assert.deepEqual(B.setTrigger(definition,items.startSources[0],{},catalog).trigger,{event_id:'user.request',where:{}},
  'The existing user request material selects an explicit manual transition.');
assert.deepEqual(B.setTrigger(definition,{id:'manual',manual:true},{},catalog).trigger,{event_id:'user.request',where:{}},
  'User requests never silently become automatic transitions.');
assert(B.eventOptions(items,{includeUserRequest:true}).eventCards.some(event=>event.id==='user.request'));
assert.equal(items.eventCards.filter(event=>event.id==='manual').length,1,'The original shelf card is retained.');
assert.equal(B.setTrigger(definition,null,{},catalog).trigger,null,'Explicit automatic continuation clears the event trigger.');
const saved=B.copy(plan);
const incompatible=B.replaceStep(plan,0,group('Sit'),{},catalog);
assert(B.definitionIssues(incompatible,catalog).some(issue=>issue.includes('接续')));
assert.deepEqual(plan,saved,'Edits must not mutate the saved definition.');
const coordinate=group('NAVIGATE');
assert(coordinate);
const unbound=B.compatibleStep(coordinate,{field:'body_state',value:'standing'},{target_type:'coordinate',x:0,y:1});
assert(B.definitionIssues(B.definitionFor([unbound]),catalog).some(issue=>issue.includes('定位')));
const boundCatalog={...catalog,bindings:{localization_session_id:'session-A'}};
const boundGroups=B.capabilities(card,boundCatalog).skills.flatMap(item=>item.variants || [item]);
const boundCoordinate=boundGroups.find(item=>item.action==='NAVIGATE');
const step=B.compatibleStep(boundCoordinate,{field:'body_state',value:'standing'},{target_type:'coordinate',x:0,y:1});
assert.equal(step.defaults.localization_session_id,'session-A');
assert.deepEqual(B.definitionIssues(B.definitionFor([step]),boundCatalog),[]);
assert.equal(B.graphFromRecord(card,{...boundCatalog,bindings:{localization_session_id:'session-B'}},
  {definition:B.definitionFor([step])}).edges.find(edge=>edge.definition).definition.steps[0].defaults.localization_session_id,'session-A',
  'Reconnection must not silently rebind a saved coordinate.');
const draft=B.graphFromRecord(card,catalog,{proposal_id:'p1',operation:'create',expected_revision:0,
  teaching_id:'tentative',after:{definition,revision:1,name:'暂存'}});
assert.equal(draft.edges[0].expected_revision,0);
assert.equal(draft.edges[0].proposal_id,'p1');
const confirmed=B.graphFromRecord(card,catalog,{proposal_id:'p1',confirmed:true,expected_revision:0,
  teaching_id:'saved',after:{definition,revision:1,name:'已确认'}});
assert.equal(confirmed.edges[0].expected_revision,1);
assert.equal(confirmed.edges[0].proposal_id,undefined,'A confirmed proposal cannot be superseded by later edits.');
const postureCandidates=catalog.transitions.filter(edge=>['StandUp','RiseSit'].includes(edge.action)
  && ['lying','sitting'].includes(edge.src) && edge.completion_state==='standing');
const goalDefinition=B.definitionFor([{transition_ids:postureCandidates.map(edge=>edge.id),conditions:[],defaults:{},goal_state:'standing'}]);
const goalGraph=B.graphFromRecord(card,catalog,{definition:goalDefinition});
assert.deepEqual(goalGraph.nodes[0].sourceAlternatives.map(source=>source.value).sort(),['lying','sitting']);
assert(goalGraph.nodes[0].sourceAlternatives.every(source=>source.field==='body_state' && source.label));
assert.deepEqual(goalGraph.edges[0].definition,goalDefinition,'Alternative starting postures stay inside the original goal step.');
const staleDefinition=B.definitionFor([{transition_ids:['retired_transition'],conditions:[],defaults:{}}]);
const stale=B.graphFromRecord(card,catalog,{teaching_id:'original_teaching',revision:7,name:'待修复教导',definition:staleDefinition});
assert(stale.error);
assert.equal(stale.nodes.length,0,'An unknown entry transition cannot become an unrelated base state machine.');
assert.equal(stale.edges.length,1);
assert.equal(stale.edges[0].id,'behavior_main');
assert.equal(stale.edges[0].teaching_id,'original_teaching');
assert.equal(stale.edges[0].expected_revision,7);
assert.deepEqual(stale.edges[0].definition,staleDefinition,'Repair must retain the original teaching and complete invalid definition.');
assert.equal(B.edgePayload(stale.edges[0],catalog).complete,false);
const lamp=fixtures.lamp;
const lampBase=B.baseGraph(lamp.card,lamp.catalog);
assert.deepEqual(lampBase.nodes.map(node=>node.value).sort(),['OFF','ON','BLINKING'].sort());
assert(lampBase.edges.every(edge=>!edge.observation && !edge.readOnly && edge.definition),
  'Lamp completion telemetry is never a component; teaching controls retain the original blink action.');
const lampStates=new Set(lampBase.nodes.map(node=>node.value));
const lampRegion=lamp.card.state_machine.regions.find(region=>region.id===lamp.card.state_machine.primary_region);
assert.deepEqual(lampBase.links.map(link=>link.observationTransition.id).sort(),
  lampRegion.transitions.filter(raw=>!raw.action && !raw.safety && lampStates.has(raw.src) && lampStates.has(raw.dst)
    && !lampBase.edges.some(edge=>(edge.sources || [edge.source]).some(id=>lampBase.nodes.find(node=>node.id===id)?.value===raw.src)
      && lampBase.nodes.find(node=>node.id===edge.target)?.value===raw.dst)).map(raw=>raw.id).sort(),
  'Lamp return observations do not duplicate directions already represented by a command.');
assert.equal(lampBase.edges.length,9,'The common base graph retains all nine directed state pairs.');
assert.equal(new Set(lampBase.edges.map(edge=>edge.source+':'+edge.target)).size,9,
  'Lamp commands use the same exact source/target grouping as every base state machine.');
const lampChoices=lampBase.edges.flatMap(edge=>edge.alternatives || []);
assert.deepEqual([...new Set(lampChoices.map(choice=>choice.controlSpec.action))].sort(),['SET_STEADY','TURN_OFF','BLINK'].sort());
for(const group of lampBase.edges) {
  const source=lampBase.nodes.find(node=>node.id===group.source),target=lampBase.nodes.find(node=>node.id===group.target);
  assert.equal(group.sources,undefined,'A directed state pair has one explicit source.');
  assert.equal(new Set(group.alternatives.map(choice=>choice.controlSpec.action)).size,1);
  for(const value of ['OFF','ON','BLINKING'])assert.equal(B.baseControlChoice(group,{ism:value}).controlTransition.src,source.value,
    'Telemetry cannot change the identity of an explicit directed transition.');
  assert.equal(B.baseControlChoice(group,{}).controlTransition.src,source.value);
  for(const choice of group.alternatives) {
    assert.equal(source.value,choice.controlSpec.src);
    assert.equal(target.value,choice.controlSpec.dst);
    assert.equal(choice.controlTransition.src,source.value);
    assert.equal(choice.controlTransition.dst,target.value);
  }
}
const steady=B.capabilities(lamp.card,lamp.catalog).actions.find(item=>item.action==='SET_STEADY');
assert.deepEqual(B.schemaDefaults(steady.schema),{},'Opening without parameters restores firmware memory instead of a frontend color.');
assert.deepEqual(B.parameterIssues(steady.schema,{}),[]);
for(const invalid of [{brightness:0},{r:0,g:0,b:0},{r:30}])
  assert(B.parameterIssues(steady.schema,invalid).length,'The shared schema rejects darkness and incomplete RGB.');
assert.deepEqual(B.parameterIssues(steady.schema,{r:30,g:0,b:0,brightness:1}),[]);
assert(lampChoices.some(choice=>B.stepEdges(choice.definition.steps[0],lamp.catalog).some(edge=>edge.action==='SET_STEADY')),'Color changes cannot disappear from grouped state relations.');
assert(lampChoices.some(choice=>B.stepEdges(choice.definition.steps[0],lamp.catalog).some(edge=>edge.action==='BLINK' && edge.src==='BLINKING')));
for(const choice of lampChoices) {
  for(const selected of B.stepEdges(choice.definition.steps[0],lamp.catalog))
    for(const key of selected.fixed_params)assert.equal(choice.definition.steps[0].defaults[key],undefined,
      'Fixed selector parameters cannot be edited or copied into defaults.');
}
const blink=B.capabilities(lamp.card,lamp.catalog).actions.find(item=>item.action==='BLINK');
const blinkDef=B.definitionFor([B.compatibleStep(blink,{field:'ism',value:'OFF'},{count:3})]);
assert.deepEqual(B.definitionIssues(blinkDef,lamp.catalog),[]);
const unboundEvent={id:'test.unbound',kind:'event',fields:{detected:'boolean'},schema:{type:'object',properties:{detected:{type:'boolean'}},required:['detected'],additionalProperties:false}};
const unboundCatalog={...lamp.catalog,events:[...lamp.catalog.events,unboundEvent]};
assert(B.capabilities(lamp.card,unboundCatalog).events.some(event=>event.id==='test.unbound'),
  'The event shelf is sourced from the event catalog, not action allowlists.');
assert.doesNotThrow(()=>B.setTrigger(blinkDef,unboundEvent,{detected:true},unboundCatalog),
  'A declared event can start a behavior even when the selected transition does not list it.');
const independentDefinition=B.setTrigger(B.appendStep(blinkDef,
  B.capabilities(lamp.card,unboundCatalog).actions.find(item=>item.action==='TURN_OFF'),{},unboundCatalog),
  unboundEvent,{detected:true},unboundCatalog);
const independentGraph=B.graphFromRecord(lamp.card,unboundCatalog,{name:'独立事件行为',definition:independentDefinition});
const independentPayload=B.edgePayload(independentGraph.edges[0],unboundCatalog);
assert.deepEqual(independentPayload.issues,[],
  'Final editor validation must accept a declared event independently of action allowlists.');
assert.equal(independentPayload.complete,true,'Independent event/action combinations remain saveable and executable.');
assert.deepEqual(independentPayload.definition,independentDefinition,'The execution payload keeps the trigger and whole ordered behavior.');
assert.deepEqual(B.graphFromRecord(lamp.card,unboundCatalog,{definition:independentPayload.definition}).edges[0].definition,
  independentDefinition,'Reloading preserves the independent event and every step.');
assert(B.definitionIssues({...independentDefinition,trigger:{event_id:'test.unknown',where:{detected:true}}},unboundCatalog).length,
  'Undeclared events are still rejected.');
assert(B.definitionIssues({...independentDefinition,trigger:{event_id:unboundEvent.id,where:{detected:'true'}}},unboundCatalog).length,
  'Independent event selection still validates event parameters.');
const invalidIndependent=B.copy(independentDefinition);invalidIndependent.steps[0].defaults.count=-1;
assert(B.definitionIssues(invalidIndependent,unboundCatalog).length,'Action parameters remain validated independently.');
const behaviorGraphDefinition={...B.reusableDefinition(B.definitionFor([])),graph:{
  entry:'start',terminals:['done'],nodes:[{id:'start',field:'ism',value:'OFF'},
    {id:'blinking',field:'ism',value:'BLINKING'},{id:'done',field:'ism',value:'OFF'}],
  transitions:[{id:'blink',source:'start',target:'blinking',trigger:null,conditions:[],steps:[independentDefinition.steps[0]]},
    {id:'off',source:'blinking',target:'done',trigger:{event_id:unboundEvent.id,where:{detected:true}},conditions:[],steps:[independentDefinition.steps[1]]}],
}};
assert.deepEqual(B.definitionIssues(behaviorGraphDefinition,unboundCatalog),[],
  'One behavior owns its whole graph, including internal event-triggered transitions.');
const restoredBehavior=B.graphFromRecord(lamp.card,unboundCatalog,{teaching_id:'whole_behavior',revision:4,
  name:'完整互动',definition:behaviorGraphDefinition});
assert.equal(restoredBehavior.behaviorGraph,true);
assert.equal(restoredBehavior.behaviorIdentity.teaching_id,'whole_behavior');
assert.deepEqual(B.graphDefinition(restoredBehavior),behaviorGraphDefinition,'Save/reload retains a single complete graph definition.');
assert.equal(restoredBehavior.nodes.filter(node=>node.value==='OFF').length,2,'Initial and final instances may reference the same physical state.');
assert.deepEqual(restoredBehavior.edges[1].definition.trigger,behaviorGraphDefinition.graph.transitions[1].trigger);
assert.equal(B.allSteps(behaviorGraphDefinition).length,2);
const decisionDefinition=B.copy(behaviorGraphDefinition);
decisionDefinition.graph.decisions=[{source:'start',trigger:null,mode:'agent',instructions:'依据当次观察判断是否提醒'}];
decisionDefinition.graph.transitions[0].situation='需要提醒时';
const decisionBoard=B.graphFromRecord(lamp.card,unboundCatalog,{teaching_id:'decision_behavior',revision:2,
  name:'智能提醒',definition:decisionDefinition});
assert.deepEqual(B.graphDefinition(decisionBoard),decisionDefinition,
  'Editing and saving a graph must preserve its exact decision group and branch preference');
const responseTrigger={event_id:'vision.person_presence',where:{detected:true}};
const responseEdge=(id,source,target)=>({id,source,target,definition:B.definitionFor([],responseTrigger),
  conditions:[{field:'ism',op:'eq',value:'OFF'}],situation:id+'适用情境'});
const responseBoard={entry:'first',entries:['other'],terminals:['a','b_done','other_done'],
  nodes:['first','a','b','b_done','other','other_done'].map(id=>({id,field:'ism',value:'OFF'})),
  edges:[responseEdge('a_response','first','a'),responseEdge('b_response','first','b'),
    {...responseEdge('b_next','b','b_done'),definition:B.definitionFor([])},responseEdge('other_response','other','other_done')],
  decisions:[{source:'first',trigger:responseTrigger,mode:'agent',instructions:'保持安静'},
    {source:'b',trigger:null,mode:'agent',instructions:'分支内部决策'},
    {source:'other',trigger:responseTrigger,mode:'fixed',instructions:''}]};
const responseSnapshot=JSON.stringify(responseBoard);
assert.equal(B.responseDecision(responseBoard,'a_response').mode,'agent');
assert.equal(B.responseDecision(responseBoard,'other_response').mode,'fixed');
assert.deepEqual(B.responseDecision(responseBoard,'a_response').branches.map(edge=>edge.id),['a_response','b_response'],
  'The same event at another workflow location has its own response decision');
const inferredResponse=B.copy(responseBoard);inferredResponse.decisions=[];
assert.equal(B.responseDecision(inferredResponse,'a_response').mode,'conditions');
assert.equal(B.responseDecision(inferredResponse,'other_response').mode,'fixed');
assert.equal(JSON.stringify(responseBoard),responseSnapshot,'Reading decisions never edits saved or draft configuration');
let editedResponse=B.setResponseDecision(responseBoard,'a_response',{mode:'conditions'});
let responsePayload=B.graphDefinition(editedResponse).graph;
assert.equal(responsePayload.decisions.find(row=>row.source==='first').instructions,'');
assert(!Object.hasOwn(responsePayload.transitions.find(row=>row.id==='a_response'),'situation'));
assert.deepEqual(responsePayload.transitions.find(row=>row.id==='a_response').conditions,responseBoard.edges[0].conditions,
  'Hard admission conditions apply in all decision modes');
editedResponse.edges.find(row=>row.id==='a_response').conditions=[{field:'ism',op:'eq',value:'ON'}];
editedResponse=B.setResponseDecision(editedResponse,'a_response',{mode:'agent'});
assert.equal(B.responseDecision(editedResponse,'a_response').instructions,'保持安静');
assert.equal(editedResponse.edges.find(row=>row.id==='a_response').situation,'a_response适用情境');
assert.equal(editedResponse.edges.find(row=>row.id==='a_response').conditions[0].value,'ON',
  'Switching decisions preserves current edits rather than restoring stale candidate snapshots');
assert.throws(()=>B.setResponseDecision(editedResponse,'a_response',{mode:'fixed'}),error=>error.code==='response_choice_required',
  'Multiple responses require an explicit fixed response selection');
let fixedResponse=B.setResponseDecision(editedResponse,'a_response',{mode:'fixed'},{fixedEdgeId:'a_response'});
assert.deepEqual(B.responseDecision(fixedResponse,'a_response').branches.map(edge=>edge.id),['a_response']);
assert(!fixedResponse.nodes.some(node=>node.id==='b'),'Newly unreachable branch phases are held only in the draft');
assert(!fixedResponse.decisions.some(row=>row.source==='b'),'Detached branch decisions cannot leak into the executable graph');
assert.equal(B.responseDecision(fixedResponse,'other_response').mode,'fixed','Other workflow decisions remain independent');
responsePayload=B.authorDefinition(B.graphDefinition(fixedResponse));
assert(!JSON.stringify(responsePayload).includes('responseDecisionDrafts'),'Candidate draft caches are never authored');
assert(!responsePayload.graph.transitions.some(edge=>edge.id==='b_response' || edge.id==='b_next'));
assert.deepEqual(responsePayload.graph.transitions.find(edge=>edge.id==='a_response').conditions,[{field:'ism',op:'eq',value:'ON'}]);
fixedResponse.edges.find(edge=>edge.id==='a_response').situation='最近编辑的情境';
fixedResponse=B.setResponseDecision(fixedResponse,'a_response',{mode:'agent',instructions:'最近编辑的偏好'});
assert.deepEqual(B.responseDecision(fixedResponse,'a_response').branches.map(edge=>edge.id).sort(),['a_response','b_response']);
assert(fixedResponse.edges.some(edge=>edge.id==='b_next'));
assert(fixedResponse.nodes.some(node=>node.id==='b'));
assert(fixedResponse.terminals.includes('b_done'));
assert(fixedResponse.decisions.some(row=>row.source==='b'),'Restoring a candidate also restores its downstream decision');
assert.equal(fixedResponse.edges.find(edge=>edge.id==='a_response').situation,'最近编辑的情境');
assert.equal(B.responseDecision(fixedResponse,'a_response').instructions,'最近编辑的偏好');
assert.equal(JSON.stringify(responseBoard),responseSnapshot,'All mode updates are immutable');
const childDefinition=B.copy(behaviorGraphDefinition);
childDefinition.graph.transitions[0].steps=[];
childDefinition.graph.transitions[0].behavior={teaching_id:'shared_blink',completion:'return'};
const childBoard=B.graphFromRecord(lamp.card,unboundCatalog,{teaching_id:'parent_behavior',revision:3,
  name:'调用共享行为',definition:childDefinition});
assert.equal(childBoard.edges.length,2,'A behavior call remains a transition even without inline action steps');
assert.deepEqual(B.graphDefinition(childBoard),childDefinition,
  'An expanded resource roundtrip keeps the original child reference and return mode');
const externalAdmission={entry_node:childDefinition.graph.entry,automatic_start:true,
  trigger:{event_id:'vision.person_presence',where:{detected:true}}};
const admissionBoard=B.graphFromRecord(lamp.card,unboundCatalog,{teaching_id:'external_entry',revision:1,
  definition:childDefinition,external_entries:[externalAdmission]});
assert(!Object.hasOwn(admissionBoard,'external_entries'),
  'Execution graphs do not retain a second hidden source of event triggers');
assert(!Object.hasOwn(B.graphDefinition(admissionBoard),'external_entries'),
  'External admissions remain board metadata and never enter the behavior execution definition');
const hierarchyFact={training_graph_run_id:'hierarchy-run',device_epoch:'connection-a',
  public_result:{teaching_id:'shared_blink',revision:2,node_id:'child_wait',behavior_graph_waiting:true,
    behavior_path:[{teaching_id:'parent_behavior',revision:3,node_id:'start',transition_id:'blink'},
      {teaching_id:'shared_blink',revision:2,node_id:'child_wait',transition_id:null}]}};
const parentFacts=B.runFactsFor({teaching_id:'parent_behavior',revision:3},[hierarchyFact],'connection-a');
assert.equal(parentFacts.length,1);
assert.equal(parentFacts[0].flow_node_id,'start','A parent view uses its own frame, never the child node ID');
assert.equal(parentFacts[0].flow_transition_id,'blink');
assert.equal(B.runFactsFor({teaching_id:'shared_blink',revision:2},[hierarchyFact],'connection-a')[0].flow_node_id,'child_wait');
assert.equal(B.runFactsFor({teaching_id:'shared_blink',revision:3},[hierarchyFact],'connection-a').length,0,
  'An edited child cannot acquire an old version execution position');
assert.equal(B.runFactsFor({teaching_id:'parent_behavior',revision:3},[hierarchyFact],'connection-b').length,0);
const noEntry=B.copy(behaviorGraphDefinition);noEntry.graph.entry='missing';
assert(B.definitionIssues(noEntry,unboundCatalog).some(issue=>issue.includes('起点')));
const internalTimer=B.copy(behaviorGraphDefinition);internalTimer.graph.transitions[1].trigger={event_id:'system.timer',where:{kind:'daily',time:'09:00',timezone:'Asia/Shanghai'}};
assert(B.definitionIssues(internalTimer,unboundCatalog).some(issue=>issue.includes('起始状态')));
const unavailable=items.events.filter(event=>event.available===false);
assert(unavailable.every(event=>event.availabilityReason),'Unavailable observations explain current triggering availability.');
assert.deepEqual(B.definitionIssues(definition,catalog),[],'An unavailable recognition service must not prevent saving a future teaching.');
console.log('PASS complete Card capability groups, real observed states, whole teaching definitions, layout recovery, unavailable event hints, coordinate sessions, exact revisions, and lamp selectors.');
