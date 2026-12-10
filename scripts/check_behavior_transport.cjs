/* Pure transport regression with simulated receipts. No API server or devices.
 * Run: node scripts/check_behavior_transport.cjs
 */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {webcrypto} = require('node:crypto');
const source = fs.readFileSync('app/src/CommandBus.js', 'utf8');
const definition = {origins:['user_delegated','agent_autonomous'],
  graph:null,
  steps:[{transition_ids:['hello'],defaults:{}},{transition_ids:['dance'],defaults:{}}]};

async function check(unitId, runId, failFirst) {
  const calls = [];
  const context = vm.createContext({crypto:webcrypto,AbortController,setTimeout,clearTimeout,
    apiClient:{async request(path, options = {}) {
      calls.push({path,options});
      if (options.method === 'POST') {
        if (failFirst) throw Object.assign(new Error('response lost'),{name:'AbortError'});
        return {result:{result:'executing',...(unitId === 'go2' ? {task_id:runId} : {run_id:runId})}};
      }
      return {result:'ok',run_id:runId,task_id:runId};
    }}});
  vm.runInContext(source + '\nthis.bus=commandBus;',context);
  const result = await context.bus.executeBehavior(unitId,{definition,capability_hash:'catalog',
    name:'顺序动作',run_id:runId,teaching_id:'saved-performance',revision:3,layout:{x:20}});
  assert.equal(result.result,'ok');
  const posts = calls.filter(call => call.options.method === 'POST');
  assert.equal(posts.length,1,'A lost response must query the original run, never dispatch a second behavior');
  const posted = JSON.parse(JSON.stringify(posts[0].options.body));
  assert.deepEqual(posted,{action:'run_behavior',request_id:runId,
    params:{teaching_id:'saved-performance',revision:3}});
  assert.equal(calls[1].path,unitId === 'go2'
    ? `/api/commands/go2/tasks/${runId}` : `/api/commands/${unitId}/runs/${runId}`);
}

(async()=>{
  const receipts=[],nativeCalls=[],taskId='task_'+'1'.repeat(32);
  const native=vm.createContext({crypto:webcrypto,AbortController,setTimeout,clearTimeout,
    apiClient:{async request(path,options={}){
      nativeCalls.push({path,method:options.method});
      return options.method==='POST'?{accepted:true,status:'dispatched',task_id:taskId,result:'accepted'}
        :{task_id:taskId,result:'ok'};
    }}});
  vm.runInContext(source+'\nthis.bus=commandBus;',native);
  assert.equal((await native.bus.command('esp32_desk_led','SET_STEADY',{},
    {onReceipt:receipt=>receipts.push(receipt)})).result,'ok');
  assert.deepEqual(receipts.map(receipt=>receipt.result),['accepted','ok']);
  assert(receipts.every(receipt=>receipt.task_id===taskId),'Native presentation retains the original server task ID');
  assert.equal(nativeCalls.filter(call=>call.method==='POST').length,1);
  assert.equal(nativeCalls[1].path,`/api/commands/esp32_desk_led/tasks/${taskId}`);
  assert.equal((await native.bus.command('esp32_desk_led','SET_STEADY',{},
    {onReceipt(){throw new Error('optional visual failed');}})).result,'ok',
    'Optional presentation failures cannot change the execution result');
  await check('go2','go2_original',false);
  await check('go2','go2_lost_response',true);
  await check('esp32_desk_led','lamp_original',false);
  await check('esp32_desk_led','lamp_lost_response',true);
  const guarded=vm.createContext({crypto:webcrypto});
  vm.runInContext(source+'\nthis.bus=commandBus;',guarded);
  guarded.bus.command=()=>{throw new Error('An unsaved editor must not dispatch');};
  for(const draft of [{definition},{teaching_id:'saved',revision:1,dirty:true},
    {teaching_id:'saved',revision:0},{teaching_id:'saved',revision:'1'}])
    assert.throws(()=>guarded.bus.executeBehavior('go2',draft),/请先保存/);
  const waitingContext=vm.createContext({});
  vm.runInContext(source+'\nthis.bus=commandBus;',waitingContext);
  assert.equal(waitingContext.bus.describe({result:'ok',status:'waiting',behavior_graph_waiting:true}),
    '行为已启动，等待新事件','A waiting behavior must not be described as physically completed.');
  let submitted;
  const context = vm.createContext({crypto:webcrypto,AbortController,setTimeout,clearTimeout,
    apiClient:{async request(path,options) {submitted={path,body:options.body};return {result:'ok'};}}});
  vm.runInContext(source+'\nthis.bus=commandBus;',context);
  await context.bus.command('go2','chat',{message:'把最后一个动作换成伸展',resume_run_id:'go2_waiting',
    behavior_draft:{definition,capability_hash:'catalog'}});
  assert.equal(submitted.path,'/api/commands/go2/tasks/go2_waiting/resume');
  assert.deepEqual(JSON.parse(JSON.stringify(submitted.body.params.behavior_draft)),{definition,capability_hash:'catalog'});
  for (const unitId of ['go2','esp32_desk_led']) {
    // A user stop aborts the original POST without entering timeout recovery.
    const controller=new AbortController();
    const requests=[];
    let entered;
    const posted=new Promise(resolve=>entered=resolve);
    const stopped=vm.createContext({crypto:webcrypto,AbortController,setTimeout,clearTimeout,
      apiClient:{request(path,options) {
        requests.push(path);entered();
        return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>
          reject(Object.assign(new Error('explicit stop'),{name:'AbortError'})),{once:true}));
      }}});
    vm.runInContext(source+'\nthis.bus=commandBus;',stopped);
    const work=stopped.bus.command(unitId,'chat',{message:'cancel',run_id:'lamp_stop',task_id:'go2_stop'},
      {signal:controller.signal});
    await posted;controller.abort();
    assert.equal((await work).result,'cancelled');
    assert.equal(requests.length,1,'Explicit cancellation must not query or resend the original task');
    const alreadyStopped=await stopped.bus.waitForLampRun(unitId,'old',1000,controller.signal);
    assert.equal(alreadyStopped.result,'cancelled');
    assert.equal(requests.length,1,'Cancelled query wait must not issue another request');
    const waitingController=new AbortController();
    const queried=new Promise(resolve=>entered=resolve);
    stopped.apiClient.request=(path,options)=>{
      requests.push(path);
      if (options.method==='POST') return Promise.resolve({result:{result:'executing',task_id:'go2_wait',run_id:'lamp_wait'}});
      entered();
      return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>
        reject(Object.assign(new Error('stop query'),{name:'AbortError'})),{once:true}));
    };
    const waiting=stopped.bus.command(unitId,'chat',{message:'cancel wait',run_id:'lamp_wait',task_id:'go2_wait'},
      {signal:waitingController.signal});
    await queried;waitingController.abort();
    assert.equal((await waiting).result,'cancelled');
    assert.equal(requests.length,3,'Stopping a result query must not restart polling');
  }
  console.log('PASS: triangle execution retains one run across acceptance/timeouts, queries original receipts, and keeps visual draft context on clarification.');
})().catch(error=>{console.error(error);process.exitCode=1;});
