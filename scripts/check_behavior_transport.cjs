/* Pure transport regression with simulated receipts. No API server or devices.
 * Run: node scripts/check_behavior_transport.cjs
 */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {webcrypto} = require('node:crypto');
const source = fs.readFileSync('app/src/CommandBus.js', 'utf8');
const definition = {origins:['user_delegated','agent_autonomous'],
  trigger:{event_id:'vision.owner_recognized',where:{recognized:true}},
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
    name:'顺序动作',run_id:runId,teaching_id:'editor-only',layout:{x:20}});
  assert.equal(result.result,'ok');
  const posts = calls.filter(call => call.options.method === 'POST');
  assert.equal(posts.length,1,'A lost response must query the original run, never dispatch a second behavior');
  const posted = JSON.parse(JSON.stringify(posts[0].options.body));
  assert.deepEqual(posted,{action:'run_behavior',request_id:runId,
    params:{definition,capability_hash:'catalog',name:'顺序动作'}});
  assert.equal(calls[1].path,unitId === 'go2'
    ? `/api/commands/go2/tasks/${runId}` : `/api/commands/${unitId}/runs/${runId}`);
}

(async()=>{
  await check('go2','go2_original',false);
  await check('go2','go2_lost_response',true);
  await check('esp32_desk_led','lamp_original',false);
  await check('esp32_desk_led','lamp_lost_response',true);
  let submitted;
  const context = vm.createContext({crypto:webcrypto,AbortController,setTimeout,clearTimeout,
    apiClient:{async request(path,options) {submitted={path,body:options.body};return {result:'ok'};}}});
  vm.runInContext(source+'\nthis.bus=commandBus;',context);
  await context.bus.command('go2','chat',{message:'把最后一个动作换成伸展',resume_run_id:'go2_waiting',
    behavior_draft:{definition,capability_hash:'catalog'}});
  assert.equal(submitted.path,'/api/commands/go2/tasks/go2_waiting/resume');
  assert.deepEqual(JSON.parse(JSON.stringify(submitted.body.params.behavior_draft)),{definition,capability_hash:'catalog'});
  console.log('PASS: triangle execution retains one run across acceptance/timeouts, queries original receipts, and keeps visual draft context on clarification.');
})().catch(error=>{console.error(error);process.exitCode=1;});
