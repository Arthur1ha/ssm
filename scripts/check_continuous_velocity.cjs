/* The real CommandBus controller/sequence transport, with controlled receipts
 * and clock ticks. No API, model, saved asset or physical device is accessed. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),{webcrypto}=require('node:crypto');
const descriptor={action:'velocity',prepare_action:'EnterMoveControl',stop_action:'StopMove',
  params_schema:{type:'object',properties:{direction:{type:'string',enum:['forward','backward','left','right','turn_left','turn_right'],default:'forward'},
    speed:{type:'number',minimum:.1,maximum:.8,default:.3}},required:['direction','speed']},
  directions:{forward:{vx:1,vy:0,vyaw:0,max_speed:.5},backward:{vx:-1,vy:0,vyaw:0,max_speed:.5},
    left:{vx:0,vy:1,vyaw:0,max_speed:.5},right:{vx:0,vy:-1,vyaw:0,max_speed:.5},
    turn_left:{vx:0,vy:0,vyaw:1,max_speed:.8},turn_right:{vx:0,vy:0,vyaw:-1,max_speed:.8}}};
const transition={id:'native_move',action:'Move',src:'standing',dst:'moving',velocity_control:descriptor};
const accepted={result:'accepted',confirmation:'transport'};
const flush=async()=>{for(let index=0;index<10;index++)await Promise.resolve();};
const deferred=()=>{let resolve;const promise=new Promise(done=>{resolve=done;});return {promise,resolve};};
function harness(reply=()=>accepted){
  const writes=[],states=[],results=[],timers=new Map();let next=0,ready=true;
  const context=vm.createContext({window:{},crypto:webcrypto,setInterval,clearInterval,setTimeout,clearTimeout});
  vm.runInContext(fs.readFileSync('app/src/CommandBus.js','utf8')+'\nwindow.testBus=commandBus;',context);
  vm.runInContext(fs.readFileSync('app/src/hooks/useContinuousVelocity.js','utf8'),context);
  const bus=context.window.testBus;
  bus.command=async(unit,action,params,options)=>{const write={unit,action,params:JSON.parse(JSON.stringify(params)),options};
    writes.push(write);return reply(write,writes);};
  const control=context.window.createContinuousVelocityControl({unitId:'go2',bus,isReady:()=>ready,
    onState:state=>states.push(state),onResult:result=>results.push(result),
    schedule:callback=>{const id=++next;timers.set(id,callback);return id;},unschedule:id=>timers.delete(id)});
  return {control,writes,states,results,timers,context,ready:value=>{ready=value;},
    tick:async()=>{for(const callback of [...timers.values()])callback();await flush();}};
}
const active=write=>write.action==='velocity'&&['vx','vy','vyaw'].some(axis=>write.params[axis]);
const zero=write=>write.action==='velocity'&&!active(write);
(async()=>{
  const h=harness();
  await h.control.start(transition,{direction:'left',speed:.4});await flush();
  for(let index=0;index<8;index++)await h.tick();
  assert.equal(h.writes[0].action,'EnterMoveControl');
  const frames=h.writes.filter(active);
  assert(frames.length>1,'A native start keeps renewing velocity without a distance or task.');
  assert(frames.every(write=>write.params.vx===0&&write.params.vy===.4&&write.params.vyaw===0));
  assert.equal(h.results.filter(item=>item.kind==='start').length,1,'Accepted refreshes do not flood the transcript.');
  await h.control.stop('user_stop');await h.tick();
  const writes=h.writes.filter(write=>write.action==='velocity');
  assert.equal(new Set(writes.map(write=>write.params.controller_id)).size,1,'Stop stays bound to the original controller.');
  assert.deepEqual(writes.map(write=>write.params.sequence),writes.map((_,index)=>index+1));
  assert(zero(writes.at(-1)));assert.equal(h.timers.size,0);
  assert.equal(h.results.filter(item=>item.kind==='stop').length,1);
  assert(!h.writes.some(write=>['run_behavior','MOVE','NAVIGATE'].includes(write.action)));
  assert(!h.states.some(state=>'body_state' in state),'Local control phases never invent physical state.');

  const preparation=deferred();
  const early=harness(write=>write.action==='EnterMoveControl'?preparation.promise:accepted);
  const old=early.control.start(transition,{direction:'forward',speed:.3});await flush();
  await early.control.stop('user_stop');preparation.resolve(accepted);await old;await early.tick();
  assert(!early.writes.some(active),'Stopping during preparation prevents every nonzero frame, including after a late acceptance.');
  assert(early.writes.some(zero)&&early.writes.some(write=>write.action==='StopMove'),
    'An unknown-controller zero is accompanied by cancellation of the preparing goal.');
  assert.equal(early.results.filter(item=>item.kind==='start').length,0);

  const delayed=deferred();let sent=0;
  const replaced=harness(write=>active(write)?++sent===1?accepted:sent===2?delayed.promise:
    {result:'error',error:'user_goal_superseded'}:accepted);
  await replaced.control.start(transition,{direction:'forward',speed:.3});await replaced.tick();await replaced.tick();await flush();
  const stoppedCount=replaced.writes.length;
  delayed.resolve(accepted);await flush();await replaced.tick();
  assert.equal(replaced.writes.length,stoppedCount,'A late old receipt cannot restart a revoked stream.');
  assert.equal(replaced.timers.size,0);assert(zero(replaced.writes.at(-1)));

  for(const reason of ['state_invalid','blur','hidden','pagehide','unmount','user_command']){
    const ended=harness();await ended.control.start(transition,{direction:'turn_right',speed:.8});await flush();
    if(reason==='state_invalid'){ended.ready(false);await ended.tick();}
    else if(reason==='unmount')ended.control.dispose();else await ended.control.stop(reason);
    await flush();const count=ended.writes.length;await ended.tick();
    assert(zero(ended.writes.at(-1)),reason+' sends zero immediately');
    assert.equal(ended.writes.length,count,reason+' cannot resume from later timer ticks');
    assert.equal(ended.timers.size,0);
  }
  const unknown=harness(write=>zero(write)?{result:'timeout'}:accepted);
  await unknown.control.start(transition,{direction:'forward',speed:.3});await flush();
  const receipt=await unknown.control.stop('user_stop');
  assert.equal(receipt.result,'timeout');await unknown.tick();assert.equal(unknown.timers.size,0);
  assert.equal(unknown.writes.filter(active).length,1,'An unknown stop never automatically restarts or changes controller.');

  const opening=deferred();let openingCount=0;
  const ordered=harness(write=>active(write)&&++openingCount===1?opening.promise:accepted);
  await ordered.control.start(transition,{direction:'backward',speed:.3});
  for(let index=0;index<4;index++)await ordered.tick();
  assert.equal(ordered.writes.filter(active).length,1,
    'The opening frame must establish its server controller before refreshes can overtake it.');
  opening.resolve(accepted);await flush();await ordered.tick();
  assert(ordered.writes.filter(active).length>1);
  await ordered.control.stop('user_stop');

  const late=deferred();let refreshes=0;
  const reordered=harness(write=>active(write)&&++refreshes===2?late.promise:accepted);
  await reordered.control.start(transition,{direction:'backward',speed:.3});await flush();
  await reordered.tick();await reordered.tick();
  late.resolve({result:'accepted',ignored:true,reason:'superseded_velocity'});await flush();
  assert.equal(reordered.control.getState().phase,'running',
    'An older refresh discarded by sequence ordering must not stop newer accepted movement.');
  await reordered.tick();assert(!reordered.writes.some(zero));
  await reordered.control.stop('user_stop');

  const firstPending=deferred();
  const cancelOpening=harness(write=>active(write)?firstPending.promise:accepted);
  await cancelOpening.control.start(transition,{direction:'forward',speed:.3});await cancelOpening.tick();
  await cancelOpening.control.stop('user_stop');
  assert(zero(cancelOpening.writes.at(-1)),'Stop bypasses an unacknowledged opening frame.');
  firstPending.resolve(accepted);await flush();await cancelOpening.tick();
  assert.equal(cancelOpening.writes.filter(active).length,1,'A late opening receipt never flushes queued refreshes after stop.');

  const closed=harness(write=>active(write)?{result:'accepted',ignored:true,reason:'velocity_controller_closed'}:accepted);
  await closed.control.start(transition,{direction:'backward',speed:.3});await flush();
  assert.equal(closed.control.getState().phase,'idle','A retired controller still terminates local renewal.');

  const repeat=harness();
  await repeat.control.start(transition,{direction:'forward',speed:.3});await flush();
  const forwardId=repeat.writes.find(active).params.controller_id;
  await repeat.control.stop('user_stop');
  await repeat.control.start(transition,{direction:'backward',speed:.3});await flush();await repeat.tick();
  assert.equal(repeat.control.getState().phase,'running');
  assert(repeat.writes.filter(active).some(write=>write.params.vx<0 && write.params.controller_id!==forwardId));
  await repeat.control.stop('user_stop');
  for(const params of [{direction:'forward',speed:.6},{direction:'turn_left',speed:.9},
    {direction:'forward',speed:0},{direction:'diagonal',speed:.3},{direction:'forward',speed:.3,distance_m:1}]){
    const invalid=harness();assert.equal((await invalid.control.start(transition,params)).result,'error');
    assert.equal(invalid.writes.length,0,'Invalid native parameters never prepare or dispatch movement.');
  }
  // Execute the page's real StopMove dispatch, with an unresolved zero-speed
  // receipt, another pending request and a reconnecting state stream.
  const pageSource=fs.readFileSync('app/src/pages/FsmDevicePage.jsx','utf8');
  const dispatchSource=pageSource.slice(pageSource.indexOf('  const dispatchTransition = async t => {'),
    pageSource.indexOf('  /* A triangle submits'));
  const order=[],never=deferred(),scope={current:'test'};
  const pageContext=vm.createContext({window:{},continuousVelocity:{stop(){order.push('zero');return never.promise;}},
    offline:false,stateHealth:'reconnecting',controlPending:{current:true},controlScope:scope,nextRequestId:{current:0},unitId:'go2',sm:{},
    currentControlRequest:{current:null},training:{catalog:{hash:'fixture'}},setControlReceipt(){},
    regions:[{transitions:[transition]}],
    setExecution(){},setMessages(){},setControlBusy(){},reportExecution(){},stateCommandFeedback(){return '';},
    commandBus:{async command(unit,action){order.push(action);return accepted;}},apiErrorText:()=>''});
  vm.runInContext(fs.readFileSync('app/src/utils/stateMachine.js','utf8'),pageContext);
  vm.runInContext(dispatchSource+'\nwindow.dispatch=dispatchTransition;',pageContext);
  const stopTransition={action:'StopMove',trigger:'StopMove',src:'moving',dst:'standing'};
  let finished=false;pageContext.window.dispatch(stopTransition).then(()=>{finished=true;});await flush();
  assert.deepEqual(order,['zero','StopMove'],'Native stop dispatch follows zero transmission without awaiting its receipt.');
  assert(finished,'A hanging velocity receipt cannot hold up native movement stop.');
  assert.equal(pageContext.controlPending.current,true,'Stopping cannot clear another pending command.');
  const region={id:'body',state_field:'body_state',transitions:[transition,stopTransition],
    available_actions_field:'available_actions',blocked_actions_field:'blocked_actions'};
  const machine={primary_region:'body',freshness_field:'body_telemetry_fresh'};
  for(const body of ['moving',null,'standing']){
    const state={body_state:body,body_telemetry_fresh:false,available_actions:['StopMove']};
    assert.equal(pageContext.stateActionReason(machine,region,stopTransition,state,
      {busy:true,stale:true,offline:false,actor:'admin'}),'',
      'Stopping stays enabled through missing body feedback, stale state and a pending command.');
    assert(pageContext.stateActionReason(machine,region,stopTransition,state,{offline:true}));
    assert(pageContext.stateActionReason(machine,region,{...stopTransition,required_actor:'admin'},state,{actor:'visitor'}));
  }
  // Editing a native control must not leave a non-trainable transition ID in
  // the next chat's teaching selection; retain normal trainable selections.
  const workspaceSource=fs.readFileSync('app/src/components/BehaviorWorkspace.jsx','utf8');
  const gateSource=workspaceSource.slice(workspaceSource.indexOf('  const controlExecutionFor=item=>{'),
    workspaceSource.indexOf('  const nativeControlFor='));
  const choice={id:transition.id,controlSpec:{params_schema:descriptor.params_schema},
    controlTransition:transition,controlParams:{direction:'forward',speed:.3}};
  const gateContext=vm.createContext({window:{},graph:{nodes:[{id:'standing',field:'body_state'}]},
    card:{state_machine:{...machine,regions:[{...region,views:{standing:{label:'站立'}}}]}},
    liveState:{body_state:'moving',body_telemetry_fresh:true,available_actions:['Move','StopMove']},
    velocityControl:{transitionId:transition.id,phase:'running'},controlContext:{actor:'admin'},
    busy:false,submitting:false,canEdit:true,catalog:{},navigationControl:()=>false,
    B:{parameterIssues:()=>[]},BehaviorMaterials:{label:item=>item.action},
    continuousVelocityParams:h.context.window.continuousVelocityParams});
  vm.runInContext(fs.readFileSync('app/src/utils/stateMachine.js','utf8'),gateContext);
  vm.runInContext(gateSource+'\nwindow.gate=controlExecutionFor;',gateContext);
  const controlItem={source:'standing',alternatives:[choice],controlTransition:transition};
  assert.equal(gateContext.window.gate(controlItem).controlIssue,'',
    'An active velocity control offers stop; observed walking must not ask the user to stand first.');
  assert.equal(gateContext.window.gate(controlItem).disabled,false);
  gateContext.velocityControl.phase='idle';
  assert.equal(gateContext.window.gate(controlItem).controlIssue,'请先切换到站立',
    'A new movement still needs its declared entry posture.');
  assert.equal(gateContext.window.gate(controlItem).disabled,true);
  gateContext.velocityControl.phase='running';gateContext.liveState.body_state=null;
  gateContext.liveState.body_telemetry_fresh=false;gateContext.controlContext.stale=true;
  assert.equal(gateContext.window.gate(controlItem).controlIssue,'');
  assert.equal(gateContext.window.gate(controlItem).disabled,false,
    'Missing body feedback cannot require standing before sending stop.');
  const patchSource=workspaceSource.slice(workspaceSource.indexOf('  const patchBaseControl=(item,choice,params)=>{'),
    workspaceSource.indexOf('  const chooseBaseControl='));
  const selections=[],selectionContext=vm.createContext({window:{},B:{copy:value=>JSON.parse(JSON.stringify(value)),
    definitionFor:steps=>({steps}),stepFor:spec=>({transition_ids:[spec.id]})},manualView:{current:false},cancelAutoLayout(){},setGraph(){},
    setSelected(){},setError(){},callbacks:{current:{onSelection:value=>selections.push(value)}}});
  vm.runInContext(patchSource+'\nwindow.patch=patchBaseControl;',selectionContext);
  selectionContext.window.patch({id:'relationship'}, {controlSpec:{id:'native',trainable:false},controlTransition:{id:'native'}},{});
  assert.equal(selections.at(-1),null,'Native parameter edits clear teaching selection.');
  selectionContext.window.patch({id:'relationship'}, {controlSpec:{id:'trainable',trainable:true},controlTransition:{id:'trainable'}},{});
  assert.equal(selections.at(-1).id,'trainable','Trainable action edits keep their original selection.');
  console.log('PASS continuous native movement: real controller/sequence transport, preparation cancellation, delayed receipts, revoked goals, lifecycle stops, unknown outcomes and exact directional limits.');
})().catch(error=>{console.error(error);process.exitCode=1;});
