/* Simulated state, transport and device workspace adapter checks. NODE_PATH
 * must expose sucrase. --browser/--preview forward to the current behavior
 * workspace browser regression; no real API or hardware is used. */
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const sucrase = require('sucrase');
const root = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const compile = name => sucrase.transform(read(name), { transforms: ['jsx'], jsxRuntime: 'classic', production: true }).code;
const context = vm.createContext({ window: {} });
vm.runInContext(read('app/src/utils/stateSnapshot.js'), context);
vm.runInContext(read('app/src/utils/stateMachine.js'), context);
const nodeControl = context.window.stateNodeControl;
assert.equal(context.window.stateTransitionLabel({trigger:'action_completed',label:'动作完成并确认姿态'}),'动作执行完毕');
const sittingNode = {id:'body:sitting',label:'坐下',current:false};
const sitEdge = {dst:'body:sitting',active:true,reason:'',transition:{action:'Sit',params:{}}};
assert.equal(nodeControl(sittingNode,[sitEdge]).transition.action,'Sit','Target node must resolve its legal command');
assert.equal(nodeControl(sittingNode,[{...sitEdge,active:false}]).transition,null,'Node click must not invent a multi-step route');
assert.equal(nodeControl(sittingNode,[{...sitEdge,reason:'等待有效设备反馈'}]).reason,'等待有效设备反馈');
assert.equal(nodeControl({...sittingNode,current:true},[sitEdge]).transition,null,'Current state must not re-execute');
assert.equal(nodeControl({...sittingNode,current:true},[{...sitEdge,transition:{action:'Sit',dispatch_only:true}}]).transition,null,
  'Manual dispatch must not re-execute the current posture');
assert.equal(nodeControl(sittingNode,[sitEdge,{...sitEdge,transition:{action:'Other',params:{}}}]).transition,null,'Ambiguous targets need explicit action selection');
assert.equal(nodeControl(sittingNode,[sitEdge,{...sitEdge,src:'lying'}]).choices.length,1,'Identical commands were presented as separate choices');
const automaticEdge={dst:'body:sitting',active:true,reason:'',transition:{trigger:'observed'}};
assert.equal(nodeControl(sittingNode,[automaticEdge]).reachable,true,'Automatic destination was shown as unavailable');
assert.equal(nodeControl(sittingNode,[automaticEdge]).transition,null,'Automatic event became a command');
assert.equal(nodeControl(sittingNode,[{...automaticEdge,active:false}]).reachable,false);
assert.equal(nodeControl(sittingNode,[{...automaticEdge,reason:'offline'}]).reachable,false);
const feedbackMachine={primary_region:'mode',regions:[{id:'mode',state_field:'phase',states:['ready','working'],
  transitions:[{id:'enter',src:'ready',dst:'working',trigger:'start',action:'START',label:'开始工作'}],
  views:{working:{label:'工作中',description:'按当前安排继续工作。'}}}]};
const feedbackTransition=feedbackMachine.regions[0].transitions[0];
const feedback=context.window.stateCommandFeedback;
assert.equal(feedback(feedbackMachine,feedbackTransition,null),'正在请求开始工作，等待设备反馈。');
assert.equal(feedback(feedbackMachine,feedbackTransition,{result:'ok',phase:'working'},()=>''),
  '已进入工作中。按当前安排继续工作。','Control feedback must follow Card-owned states and copy');
for(const result of [{result:'accepted',phase:'working'},{result:'ok',dispatch_only:true,phase:'working'},
  {result:'ok',confirmation_scope:'request',phase:'working'},
  {result:'timeout',phase:'working'},{result:'unknown',phase:'working'},{result:'blocked',phase:'working'},
  {result:'ok'}]) {
  assert.equal(feedback(feedbackMachine,feedbackTransition,result,()=> '原始回执'), '开始工作：原始回执。',
    'A missing or unconfirmed target must not be reported as state entry');
}
const merge = context.window.mergeStateSnapshot;
const retired = new Set();
let state = { epoch: 'old', revision: 8, body_state: 'standing' };
assert.equal(merge(state, { epoch: 'old', revision: 3 }, retired), state);
state = merge(state, { epoch: 'new', revision: 1, body_state: null }, retired);
assert.equal(state.epoch, 'new');
assert.equal(merge(state, { epoch: 'old', revision: 99 }, retired), state);
assert.equal(merge(state, { ts: Date.now() }, retired), state);
let lampOverlay = {ts:100,ism:'ON',control_ts:1000,autonomy_mode:'manual',control_state:'manual',control_hold_until:null};
lampOverlay=merge(lampOverlay,{ts:90,ism:'OFF',control_ts:1001,autonomy_mode:'reactive',control_state:'holding',control_hold_until:2000});
assert.equal(lampOverlay.ism,'ON','Control overlay replaced a newer physical fact');
assert.equal(lampOverlay.control_state,'holding','Control-only state was lost behind physical ts');
lampOverlay=merge(lampOverlay,{ts:101,ism:'BLINKING'});
assert.equal(lampOverlay.ism,'BLINKING');
assert.equal(lampOverlay.control_ts,1001,'Physical frame erased cloud control state');
lampOverlay=merge(lampOverlay,{ts:102,ism:'ON',control_ts:999,control_state:'manual',autonomy_mode:'manual'});
assert.equal(lampOverlay.control_state,'holding','Old control cursor replaced newer overlay');
let rebootedLamp = {ts:570,ism:'OFF',_received_at:1000,
  control_ts:2000,autonomy_mode:'reactive',control_state:'holding'};
rebootedLamp=merge(rebootedLamp,{ts:19,ism:'ON',_received_at:1001});
assert.equal(rebootedLamp.ism,'ON','ESP32 clock reset discarded a confirmed post-reboot state');
assert.equal(rebootedLamp.control_state,'holding','Post-reboot state erased the cloud overlay');
rebootedLamp=merge(rebootedLamp,{ts:570,ism:'OFF',_received_at:1000,
  control_ts:2001,autonomy_mode:'manual',control_state:'manual'});
assert.equal(rebootedLamp.ism,'ON','Delayed pre-reboot snapshot replaced the live state');
assert.equal(rebootedLamp.control_state,'manual','Older physical snapshot blocked a newer control overlay');
rebootedLamp=merge(rebootedLamp,{ts:null,ism:'OFF',_received_at:1002});
assert.equal(rebootedLamp.ism,'OFF','An unsynchronized device clock froze physical updates');
assert.equal(merge(rebootedLamp,{ts:9999,ism:'ON'}).ism,'OFF',
  'Retained state without live receipt evidence replaced the live state');
assert.equal(merge({ts:570,ism:'OFF'},{ts:19,ism:'ON',_received_at:1001}).ism,'ON',
  'First live post-reboot state was discarded behind a retained snapshot');
const files = ['app/src/utils/inputAttributes.js','app/src/components/Icon.jsx','app/src/avatars/registry.js','app/src/avatars/presentation.js','app/src/avatars/Avatar.jsx','app/src/avatars/CompanionAvatar.jsx','app/src/utils/color.js', 'app/src/utils/stateMachine.js', 'app/src/utils/agentMeta.js', 'app/src/utils/stateSnapshot.js',
  'app/src/utils/responsePolicies.js', 'app/src/hooks/useTraining.js', 'app/src/hooks/useResponsePolicies.js', 'app/src/hooks/useWorkboards.js', 'app/src/hooks/useContinuousVelocity.js', 'app/src/components/TrainingPreview.jsx', 'app/src/components/TrainingDrawer.jsx', 'app/src/components/ConfirmationDialog.jsx', 'app/src/components/TeachingLibrary.jsx', 'app/src/components/TrainingRuleCard.jsx',
  'app/src/components/DeviceWidgets.jsx', 'app/src/pages/fsmWidgets.jsx',
  'app/src/pages/FsmDevicePage.jsx'];
for (const name of files) compile(name);
for (const name of ['app/src/utils/behaviorDraft.js','app/src/components/BehaviorMaterials.jsx','app/src/components/BehaviorWorkspace.jsx']) compile(name);
compile('app/src/hooks/useSsmCore.js');
console.log('PASS: snapshot revision/epoch, independent lamp physical/control cursors, and modified JSX syntax.');

async function checkCommandResults() {
  let payload;
  const sandbox = vm.createContext({
    apiClient: {request: async () => payload}, AbortController, setTimeout, clearTimeout,
  });
  vm.runInContext(read('app/src/CommandBus.js') + '\nthis.bus=commandBus;', sandbox);
  for (const outcome of ['unknown', 'error', 'cancelled', 'rejected', 'blocked', 'ok', 'timeout', 'executing']) {
    payload = {accepted:true,status:'dispatched',result:outcome,task_id:'task_cached'};
    const result = await sandbox.bus.command('esp32_desk_led','BLINK',{count:2});
    assert.equal(result.result,outcome,`Compatibility accepted flag replaced ${outcome}`);
  }
  let waits=0;
  const waitForLampTask = sandbox.bus.waitForLampTask.bind(sandbox.bus);
  assert.equal((await waitForLampTask('esp32_desk_led','missing-receipt',0)).result,'timeout',
    'Missing physical receipt must not be reported as still executing after the deadline');
  payload = {result:'unknown',error:'receipt_unavailable',execution_active:false,task_id:'old'};
  assert.equal((await waitForLampTask('esp32_desk_led','old',100)).result,'unknown',
    'A device-confirmed inactive task must stop waiting without claiming success');
  assert.match(sandbox.bus.describe(payload), /已不再执行/);
  sandbox.apiClient.request = (_path, {signal}) => new Promise((_resolve, reject) =>
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), {name:'AbortError'}))));
  assert.equal((await waitForLampTask('esp32_desk_led','stalled-query',20)).result,'timeout',
    'A stalled receipt query must have a bounded wait');
  sandbox.apiClient.request = async () => payload;
  sandbox.bus.waitForLampTask = async () => { waits++; return {result:'ok'}; };
  payload = {accepted:true,status:'dispatched',result:'accepted',task_id:'task_new'};
  assert.equal((await sandbox.bus.command('esp32_desk_led','BLINK',{count:2})).result,'ok');
  assert.equal(waits,1,'New lamp dispatch stopped waiting for physical completion');
  payload = {accepted:true};
  assert.equal((await sandbox.bus.command('esp32_desk_led','OFF')).result,'accepted');
  assert.equal(sandbox.bus.describe({result:'accepted',dispatch_only:true}), '指令已发送');
  assert.equal(sandbox.bus.describe({result:'blocked',error:'training_blocked',reasons:[{code:'condition_unknown'}]}),'无法确认行为条件');
  let taskWaits = [];
  sandbox.bus.waitForGo2Task = async id => { taskWaits.push(id); return {result:'accepted',dispatch_only:true}; };
  for (const wrapped of [false,true]) {
    const result = {result:'executing',task_id:'body_preparation'};
    payload = wrapped ? {ok:true,result} : result;
    assert.equal((await sandbox.bus.command('go2','SPORT',{cmd:'Hello',prepare_standing:true})).result,'accepted');
  }
  assert.deepEqual(taskWaits,['body_preparation','body_preparation']);
  let clock=Date.now(), polls=0;
  const searchDeadline=clock/1000+270;
  const longSearch=vm.createContext({
    AbortController, Date:{now:()=>clock}, clearTimeout:()=>{},
    setTimeout:(callback,delay)=>{if(delay===1500){clock+=100000;callback();}return 1;},
    apiClient:{request:async()=>++polls<3
      ? {result:'executing',deadline:searchDeadline}
      : {result:'ok',response:'已在附近'}},
  });
  vm.runInContext(read('app/src/CommandBus.js')+'\nthis.bus=commandBus;',longSearch);
  assert.equal((await longSearch.bus.waitForGo2Task('long-search')).result,'ok',
    'Browser stopped waiting at 90 seconds while the same search was still running');
  assert.equal(polls,3);
  console.log('PASS: explicit command outcomes survive legacy accepted flags; new lamp dispatch still waits for its result.');
}

async function checkInteractions() {
  const hooks=[],calls=[],requests=[],sources=[],listeners=new Map(),subscriptions=new Map();let index=0,effects=[];
  const training={catalog:{hash:'current',transitions:[]},records:[],proposals:[],proposal:null,
    resetVersion:0,confirm(){},cancel(){},
    async saveDraft(payload){calls.push({kind:'save',payload});return training.records[0] || training.proposals[0]?.after;}};
  const React={Fragment:Symbol('Fragment'),createElement:(type,props,...children)=>({type,props:{...props,children}}),
    useState(initial){const slot=index++;if(!(slot in hooks))hooks[slot]=typeof initial==='function' ? initial() : initial;
      return [hooks[slot],next=>{hooks[slot]=typeof next==='function' ? next(hooks[slot]) : next;}];},
    useRef(initial){const slot=index++;return hooks[slot] ||= {current:initial};},
    useEffect(callback,deps){const slot=index++,previous=hooks[slot];
      if(!previous || !deps || deps.some((value,i)=>value!==previous.deps?.[i]))
        effects.push(()=>{previous?.cleanup?.();hooks[slot]={deps,cleanup:callback()};});},
    useMemo:callback=>callback(),useCallback:callback=>callback};
  const ChatPanel=()=>null,BehaviorWorkspace=()=>null;
  const ui=vm.createContext({React,window:{addEventListener(){},removeEventListener(){},dispatchEvent(){}},
    document:{hidden:false,addEventListener(){},removeEventListener(){}},
    console,setTimeout,clearTimeout,setInterval,clearInterval,crypto:{randomUUID},AbortController,ChatPanel,BehaviorWorkspace,WorkboardWorkspace:()=>null,Icon:()=>null,
    sessionStorage:{getItem(){return null},setItem(){},removeItem(){}},
    apiClient:{eventsConnected:true,devicesSynced:true,
      addEventListener(name,callback){
        if(!subscriptions.has(name))subscriptions.set(name,new Set());
        subscriptions.get(name).add(callback);
        listeners.set(name,event=>{for(const listener of subscriptions.get(name) || [])listener(event);});
      },
      removeEventListener(name,callback){subscriptions.get(name)?.delete(callback);},
      async request(url){requests.push(url);return {records:[]};}},
    commandBus:{describe:result=>result?.error || result?.result || 'unknown',
      async command(unitId,action,params){calls.push({kind:'command',unitId,action,params});return {result:'accepted'};},
      async executeBehavior(unitId,payload){calls.push({kind:'behavior',unitId,payload});return {result:'ok'};}},
    EventSource:function(){sources.push(this);this.close=()=>{};},
    DeviceAgentSettingsDialog:()=>null,apiErrorText:error=>error.message});
  for(const file of files)vm.runInContext(compile(file),ui,{filename:file});
  vm.runInContext(read('app/src/utils/behaviorDraft.js'),ui);
  ui.BehaviorDraft=ui.window.BehaviorDraft;
  vm.runInContext(read('app/src/utils/runProcess.js'),ui);
  ui.useTraining=()=>training;
  const originalRows=[{type:'user',text:'重复要求',runId:'run-old',requestId:'old'},
    {type:'ai',text:'原回复',requestId:'old'},{type:'user',text:'重复要求',runId:'run-new',requestId:'new'}];
  const cardRows=ui.window.trainingTimeline(originalRows,[
    {proposal_id:'p-old',source_run_id:'run-old',source_text:'重复要求',created_at:1},
    {proposal_id:'p-next',source_run_id:'run-old',source_text:'重复要求',created_at:2}]);
  assert.deepEqual(Array.from(cardRows,row=>row.type==='rule' ? row.proposal.proposal_id : row.runId || row.text),
    ['run-old','原回复','p-old','p-next','run-new'],'Confirmation cards must remain bound to their exact source runs');
  const sm={primary_region:'body',connection_field:'connected',regions:[
    {id:'body',label:'身体',state_field:'body_state',states:['standing','sitting'],transitions:[],views:{}}]};
  const card={unit_id:'go2',device_id:'go2',name:'Go2',online:true,
    transport:{state_stream:'/api/go2/connection/stream'},state_machine:sm,widgets:[],modes:[],skills:[]};
  const initial={epoch:'a',revision:2,connected:true,body_state:'standing'};
  const find=(tree,type)=>!tree || typeof tree!=='object' ? null : Array.isArray(tree)
    ? tree.map(item=>find(item,type)).find(Boolean) : tree.type===type ? tree : find(tree.props?.children,type);
  const render=(device=card,state=initial)=>{
    index=0;effects=[];
    const tree=ui.window.FsmDevicePage({unitId:device.unit_id,device,liveState:{state},actor:'admin',onBack(){}});
    effects.forEach(callback=>callback());return tree;};
  const board=tree=>find(tree,BehaviorWorkspace),overview=tree=>find(tree,ui.DeviceOverview);
  let tree=render();
  assert.equal(overview(tree).props.stale,true,'A cached snapshot must not confirm an unopened state stream');
  sources[0].onopen();assert.equal(overview(render()).props.stale,true,'Transport open must not confirm state');
  sources[0].onmessage({data:JSON.stringify(initial)});tree=render();
  assert.equal(overview(tree).props.stale,false);assert.equal(board(tree).props.liveState.body_state,'standing');
  const transition={action:'Sit',trigger:'Sit',dst:'sitting'};
  const disconnected=render({...card,online:false});
  assert.equal(find(disconnected,ChatPanel).props.disabled,true);
  await find(disconnected,ChatPanel).props.onSend('你在吗');
  await overview(disconnected).props.onTransition(transition);
  assert.equal(calls.filter(call=>call.kind==='command').length,0,'Cached telemetry cannot re-enable an offline device');
  tree=render();
  await Promise.all([overview(tree).props.onTransition(transition),overview(tree).props.onTransition(transition)]);
  assert.equal(calls.filter(call=>call.kind==='command').length,1,'Duplicate immediate controls dispatched twice');
  ui.commandBus.command=async()=>{throw Error('simulated request failure');};
  await overview(tree).props.onTransition(transition);
  ui.commandBus.command=async(unitId,action,params)=>{calls.push({kind:'command',unitId,action,params});return {result:'accepted'};};
  const definition={origins:['user_delegated'],steps:[{transition_ids:['greet'],defaults:{}}]};
  let completeBehavior;
  ui.commandBus.executeBehavior=async(unitId,payload)=>{calls.push({kind:'behavior',unitId,payload});
    return new Promise(resolve=>{completeBehavior=resolve;});};
  const executing=board(render()).props.onExecute({definition,name:'手动动作'});
  await assert.rejects(()=>board(render()).props.onExecute({definition}),/等待本次执行结果/);
  const dispatched=calls.find(call=>call.kind==='behavior');
  assert.equal(dispatched.payload.capability_hash,'current');
  assert.ok(dispatched.payload.run_id.startsWith('go2_'),'Triangle lost the original Graph run identity');
  listeners.get('server-event')({detail:{agent_id:'go2',type:'agent_progress',source:'device_chat',
    run_id:dispatched.payload.run_id+':step:0',parent_run_id:dispatched.payload.run_id,
    step_id:'step-0',stage:'finished',fact_kind:'result',status:'ok',tool:'apply_training',
    public_result:{step_index:0,total_steps:2,training_run_finished:false}}});
  tree=render();assert.equal(find(tree,ChatPanel).props.busy,true,'A child completion ended the whole behavior');
  assert.ok(board(tree).props.runFacts.some(fact=>fact.parent_run_id===dispatched.payload.run_id),
    'Child facts lost their exact parent relationship');
  completeBehavior({result:'ok',reply:'动作已完成'});await executing;
  assert.equal(board(render()).props.liveState.body_state,'standing','A receipt fabricated physical state');
  board(render()).props.onDraftChange({dirty:true,complete:true,definition,name:'当前草案'});
  board(render()).props.onSelection({id:'greet',proposal_id:'proposal-new'});
  find(render(),ChatPanel).props.onSend('把当前草案继续修改');
  await new Promise(resolve=>setImmediate(resolve));
  const chat=calls.findLast(call=>call.action==='chat');
  assert.equal(chat.params.behavior_draft.name,'当前草案');
  assert.equal(chat.params.behavior_draft.capability_hash,'current');
  assert.equal(chat.params.selection.proposal_id,'proposal-new');
  assert.equal(Object.hasOwn(chat.params.selection,'teaching_id'),false,
    'An unsaved proposal was incorrectly bound to an existing saved teaching');
  const record={unit_id:'go2',teaching_id:'saved-rule',revision:2,desired_status:'enabled',name:'已保存行为',definition};
  training.proposals=[{unit_id:'go2',proposal_id:'confirmed-board',confirmed:true,
    behaviors:[{operation:'update',expected_revision:1,after:record}],policies:[]}];
  training.records=[record];
  await board(render()).props.onSave({definition,name:'新草案'});tree=render();
  assert.equal(board(tree).props.proposal,null,'A confirmed proposal remained editable as a new proposal');
  assert.equal(board(tree).props.record.revision,2,'The saved server revision was lost after confirmation');
  const findSettingsButton=node=>!node || typeof node!=='object'?null:Array.isArray(node)
    ? node.map(findSettingsButton).find(Boolean)
    : Object.hasOwn(node.props || {},'data-device-agent-settings')?node:findSettingsButton(node.props?.children);
  const originalFocus=find(tree,ChatPanel).props.focusKey;
  assert.equal(findSettingsButton(tree).props['aria-label'],'打开智能体设定');
  assert.equal(find(tree,ChatPanel).props.inputAvatar,undefined,'Device chat still repeats its header avatar');
  findSettingsButton(tree).props.onClick();tree=render();
  assert.equal(board(tree).props.active,false,'The graph remained interactive behind settings');
  assert.equal(find(tree,ui.DeviceAgentSettingsDialog).props.open,true,'The avatar must open settings');
  const chatCount=calls.filter(call=>call.action==='chat').length;
  find(tree,ChatPanel).props.onSend('设置打开时背景聊天不应派发');
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls.filter(call=>call.action==='chat').length,chatCount,'Background chat dispatched behind the modal');
  find(tree,ui.DeviceAgentSettingsDialog).props.onBusyChange(true);tree=render();
  find(tree,ui.DeviceAgentSettingsDialog).props.onClose();tree=render();
  assert.equal(find(tree,ui.DeviceAgentSettingsDialog).props.open,true,'Settings closed while a save was pending');
  find(tree,ui.DeviceAgentSettingsDialog).props.onBusyChange(false);tree=render();
  find(tree,ui.DeviceAgentSettingsDialog).props.onClose();tree=render();
  assert.equal(find(tree,ui.DeviceAgentSettingsDialog).props.open,false);
  assert.equal(board(tree).props.active,true);
  assert.equal(board(tree).props.record.revision,2);
  assert.deepEqual(find(tree,ChatPanel).props.focusKey,originalFocus,'Closing settings discarded the selected teaching');
  training.records=[record];render();
  sources[0].onmessage({data:JSON.stringify({...initial,epoch:'b',revision:1,body_state:null})});
  assert.equal(board(render()).props.liveState.body_state,null);
  sources[0].onerror();assert.equal(overview(render()).props.stale,true);
  sources[0].onmessage({data:JSON.stringify({...initial,epoch:'a',revision:999})});tree=render();
  assert.equal(board(tree).props.liveState.body_state,null);
  assert.equal(overview(tree).props.stale,true,'A retired epoch restored stale transport health');
  sources[0].onmessage({data:JSON.stringify({...initial,epoch:'b',revision:2,body_state:null})});
  assert.equal(overview(render()).props.stale,false);
  const lamp={unit_id:'lamp',name:'灯',online:true,transport:{},state_machine:{primary_region:'device',regions:[
    {id:'device',label:'照明',states:['OFF','ON'],state_field:'ism',transitions:[],views:{}}]},widgets:[],modes:[],skills:[]};
  assert.equal(board(render(lamp,{ism:'ON',ts:1})).props.liveState.ism,'ON','Old Go2 stream contaminated the lamp');
  sources[0].onmessage({data:JSON.stringify({...initial,epoch:'late',revision:1})});
  assert.equal(board(render(lamp,{ism:'ON',ts:1})).props.liveState.ism,'ON');
  render(lamp,{ism:'OFF',ts:570,_received_at:1000});
  assert.equal(board(render(lamp,{ism:'ON',ts:19,_received_at:1001})).props.liveState.ism,'ON',
    'The lamp remained stuck after its physical clock reset');
  const modeCard={...card,modes:[{id:'autonomy',get:'/api/go2/autonomy',options:[]},
    {id:'other',get:'/api/go2/other-mode',options:[]}]};
  const settings=find(render(modeCard),ui.DeviceModeControls);
  assert.deepEqual(Array.from(settings.props.modes,axis=>axis.id),['other']);
  assert.equal(requests.includes('/api/go2/autonomy'),false,'Hidden autonomy management still loaded state');
  assert.equal(requests.includes('/api/go2/other-mode'),true,'Other declared settings stopped loading');
  hooks.forEach(hook=>hook?.cleanup?.());
  console.log('PASS: triangle identity, avatar settings and busy protection, background chat isolation, confirmed revisions, child facts, SSE/device isolation, and Card modes.');
}

(async()=>{
  await checkCommandResults();await checkInteractions();
  if(process.argv.includes('--browser') || process.argv.includes('--preview')) {
    const result=spawnSync(process.execPath,[path.join(__dirname,'check_behavior_frontend.cjs'),...process.argv.slice(2)],
      {cwd:root,env:{...process.env,
        SSM_CHECK_REACT:process.env.SSM_CHECK_REACT || process.env.GO2_PREVIEW_REACT,
        SSM_CHECK_REACT_DOM:process.env.SSM_CHECK_REACT_DOM || process.env.GO2_PREVIEW_REACT_DOM},stdio:'inherit'});
    if(result.error)throw result.error;
    if(result.status!==0)process.exitCode=result.status || 1;
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
