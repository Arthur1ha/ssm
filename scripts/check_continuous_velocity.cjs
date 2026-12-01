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
  const replaced=harness(write=>active(write)?++sent===1?delayed.promise:{result:'error',error:'user_goal_superseded'}:accepted);
  await replaced.control.start(transition,{direction:'forward',speed:.3});await replaced.tick();await flush();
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
  for(const params of [{direction:'forward',speed:.6},{direction:'turn_left',speed:.9},
    {direction:'forward',speed:0},{direction:'diagonal',speed:.3},{direction:'forward',speed:.3,distance_m:1}]){
    const invalid=harness();assert.equal((await invalid.control.start(transition,params)).result,'error');
    assert.equal(invalid.writes.length,0,'Invalid native parameters never prepare or dispatch movement.');
  }
  // Execute the page's actual safety dispatch, with an unresolved zero-speed
  // receipt. The independent safety action must never queue behind it.
  const pageSource=fs.readFileSync('app/src/pages/FsmDevicePage.jsx','utf8');
  const dispatchSource=pageSource.slice(pageSource.indexOf('  const dispatchTransition = async t => {'),
    pageSource.indexOf('  /* A triangle submits'));
  const order=[],never=deferred(),scope={current:'test'};
  const pageContext=vm.createContext({window:{},continuousVelocity:{stop(){order.push('zero');return never.promise;}},
    offline:false,stateHealth:'live',controlPending:{current:true},controlScope:scope,nextRequestId:{current:0},unitId:'go2',sm:{},
    setExecution(){},setMessages(){},setControlBusy(){},reportExecution(){},stateCommandFeedback(){return '';},
    commandBus:{async command(unit,action){order.push(action);return accepted;}},apiErrorText:()=>''});
  vm.runInContext(dispatchSource+'\nwindow.dispatch=dispatchTransition;',pageContext);
  let finished=false;pageContext.window.dispatch({action:'STOP',safety:true}).then(()=>{finished=true;});await flush();
  assert.deepEqual(order,['zero','STOP'],'Independent STOP dispatch follows zero transmission without awaiting its receipt.');
  assert(finished,'A hanging velocity receipt cannot hold up the independent safety request.');
  // Editing a native control must not leave a non-trainable transition ID in
  // the next chat's teaching selection; retain normal trainable selections.
  const workspaceSource=fs.readFileSync('app/src/components/BehaviorWorkspace.jsx','utf8');
  const patchSource=workspaceSource.slice(workspaceSource.indexOf('  const patchBaseControl=(item,choice,params)=>{'),
    workspaceSource.indexOf('  const chooseBaseControl='));
  const selections=[],selectionContext=vm.createContext({window:{},B:{copy:value=>JSON.parse(JSON.stringify(value)),
    definitionFor:steps=>({steps}),stepFor:spec=>({transition_ids:[spec.id]})},manualView:{current:false},setGraph(){},
    setSelected(){},setError(){},callbacks:{current:{onSelection:value=>selections.push(value)}}});
  vm.runInContext(patchSource+'\nwindow.patch=patchBaseControl;',selectionContext);
  selectionContext.window.patch({id:'relationship'}, {controlSpec:{id:'native',trainable:false},controlTransition:{id:'native'}},{});
  assert.equal(selections.at(-1),null,'Native parameter edits clear teaching selection.');
  selectionContext.window.patch({id:'relationship'}, {controlSpec:{id:'trainable',trainable:true},controlTransition:{id:'trainable'}},{});
  assert.equal(selections.at(-1).id,'trainable','Trainable action edits keep their original selection.');
  console.log('PASS continuous native movement: real controller/sequence transport, preparation cancellation, delayed receipts, revoked goals, lifecycle stops, unknown outcomes and exact directional limits.');
})().catch(error=>{console.error(error);process.exitCode=1;});
