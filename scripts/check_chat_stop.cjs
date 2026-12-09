/* Focused home/device stop regression with simulated APIs. No live devices.
 * NODE_PATH: sucrase/puppeteer; SSM_CHECK_REACT and SSM_CHECK_REACT_DOM:
 * local React 18 UMD files. Optional PUPPETEER_EXECUTABLE_PATH. */
const fs = require('node:fs');
const assert = require('node:assert/strict');
const sucrase = require('sucrase');
const puppeteer = require('puppeteer');
const compile = file => sucrase.transform(fs.readFileSync(file, 'utf8'), {transforms:['jsx'], production:true}).code;
(async () => {
  const browser = await puppeteer.launch({headless:true, executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => {errors.push(error.message); console.error('Chat page error:', error.message);});
    await page.setRequestInterception(true);
    const apiHeaders = [];
    page.on('request', request => {
      if (/\/api\/.*photo/.test(request.url())) return request.respond({status:200,contentType:'image/svg+xml',
        body:'<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#475569"/><text x="24" y="94" fill="white" font-size="20">SIMULATED OBSERVATION</text></svg>'});
      if (new URL(request.url()).pathname.startsWith('/api/')) {
        apiHeaders.push(request.headers());
        return request.respond({status:200,contentType:'application/json',body:JSON.stringify({session_id:'login-kept'})});
      }
      return request.respond({status:200, contentType:'text/html',
      body:'<html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body><div id="root"></div></body></html>'});
    });
    await page.goto('http://localhost/');
    for (const file of [process.env.SSM_CHECK_REACT, process.env.SSM_CHECK_REACT_DOM]) await page.addScriptTag({path:file});
    for (const style of ['tokens','app','process','avatars','behavior','behavior-materials','device-workspace','teaching-library']) await page.addStyleTag({path:`app/styles/${style}.css`});
    if (process.env.SSM_CHECK_FONT) {
      await page.evaluate(async data=>{const f=new FontFace('PresentationCJK',`url(data:font/otf;base64,${data})`);await f.load();document.fonts.add(f);},fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:PresentationCJK,sans-serif;--font-mono:PresentationCJK,monospace}input,button{font-family:inherit}'});
    }
    for (const file of ['utils/inputAttributes.js','utils/stateMachine.js','utils/stateSnapshot.js','utils/agentMeta.js','utils/activityView.js','utils/runProcess.js','avatars/registry.js','avatars/presentation.js',
      'components/Icon.jsx','avatars/Avatar.jsx','avatars/CompanionAvatar.jsx','utils/responsePolicies.js','hooks/useTraining.js','hooks/useResponsePolicies.js','hooks/useWorkboards.js','hooks/useContinuousVelocity.js','components/TrainingPreview.jsx','components/ActivityMembers.jsx','components/RunProcess.jsx',
      'components/ChatMessages.jsx','components/ChatPanel.jsx','components/ActivityFeed.jsx','components/ConfirmationDialog.jsx','components/TeachingLibrary.jsx','pages/FsmDevicePage.jsx']) {
      await page.addScriptTag({content:compile('app/src/'+file)});
    }
    await page.evaluate(() => {
      window.apiClient = new EventTarget();
      apiClient.request = async () => ({records:[],proposals:[]});
      window.apiErrorText = error => error.message;
      window.sent = [];
      window.finishCommands = new Map();
      window.commandBus = {describe: result => result.result, command: async (_unit, _action, params) => {
        sent.push(params);
        const runId = params.run_id || params.task_id;
        companionPresentation.beginRequest(_unit, runId, {kind:'chat',behavior:'thinking'});
        return new Promise(resolve => { window.finishCommand = result => {
          companionPresentation.finishRequest(_unit, runId, result); resolve(result);
        }; finishCommands.set(runId,window.finishCommand); });
      }};
      window.WorkboardWorkspace = () => null;
      window.BehaviorWorkspace = props => {
        window.__workspaceSource=props.record || props.proposal;
        return React.createElement('div', {style:{height:120}}, '设备状态');
      };
      window.lamp = {unit_id:'esp32_desk_led', name:'皮皮灯', _online:true, transport:{},
        state_machine:{state_field:'ism',states:['OFF','ON','BLINKING'],transitions:[],views:{}},
        modes:[],widgets:[],skills:[],suggestions:['调成暖白色']};
      window.root = ReactDOM.createRoot(document.getElementById('root'));
      window.device = (online = true, key = 'device') => root.render(React.createElement(FsmDevicePage, {
        key, unitId:lamp.unit_id, device:{...lamp,_online:online}, liveState:{state:{ism:'ON',ts:Date.now()/1000}},
        actor:'visitor', sessionId:'chat-test', onBack() {},
      }));
      sessionStorage.setItem('ssm_chat:chat-test:device:esp32_desk_led', JSON.stringify([
        {role:'user',text:'旧请求',requestKey:'old'},
        {role:'process',text:'旧过程',requestKey:'old'},
        {role:'process',text:'处理结束',requestKey:'old',terminal:true},
        {role:'assistant',text:'旧回复',requestKey:'old',final:true,agent:lamp.unit_id},
      ]));
      device();
    });
    await page.waitForSelector('[aria-label="聊天消息"]');
    // The real device page wires the shared button to the original run ID.
    await page.evaluate(()=>{
      window.deviceStops=[];
      commandBus.stopIntent=requestId=>new Promise(resolve=>deviceStops.push({requestId,resolve}));
    });
    await page.type('[aria-label="聊天消息"]','停止设备当前流程');
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>sent.length===1);
    await page.type('[aria-label="聊天消息"]','设备草稿');
    await page.click('[aria-label="停止当前任务"]');
    await page.waitForFunction(()=>deviceStops.length===1);
    assert.equal(await page.evaluate(()=>deviceStops[0].requestId),await page.evaluate(()=>sent[0].run_id));
    assert.equal(await page.$eval('[aria-label="正在停止"]',button=>button.disabled),true);
    await page.evaluate(()=>deviceStops[0].resolve({result:'cancelled',physical_stop:'unknown'}));
    await page.waitForSelector('[aria-label="发送消息"]');
    assert.equal(await page.$eval('[aria-label="聊天消息"]',input=>input.value),'设备草稿');
    await page.evaluate(()=>{
      const run_id=sent[0].run_id;
      apiClient.dispatchEvent(new CustomEvent('server-event',{detail:{type:'agent_reply',agent_id:lamp.unit_id,
        source:'device_chat',run_id,event_id:'stopped-device-reply',text:'停止后设备不应继续说话'}}));
      finishCommands.get(run_id)({result:'ok',reply:'停止后设备HTTP回复',event_id:'stopped-device-http'});
      apiClient.dispatchEvent(new CustomEvent('server-event',{detail:{type:'agent_progress',agent_id:lamp.unit_id,
        source:'device_chat',run_id,event_id:'stopped-device-receipt',fact_kind:'result',tool:'go2_move',
        arguments:{distance_m:0.42},status:'ok',public_result:{result:'ok',motion_performed:true}}}));
    });
    await page.waitForFunction(()=>document.querySelector('.chat-messages').textContent.includes('0.42'));
    assert(!await page.$eval('.chat-messages',el=>el.textContent.includes('停止后设备')));
    assert.match(await page.$eval('.chat-messages',el=>el.textContent),/设备停止尚未确认/);
    assert.equal(await page.$eval('.chat-panel',el=>el.getAttribute('aria-busy')),'false');
    // Stop a home intent before acceptance through the real hook.
    await page.addScriptTag({content:compile('app/src/hooks/useSendIntent.js')});
    await page.evaluate(()=>{
      window.goalRequests=[]; window.goalReplies=[]; window.goalProgress=[]; window.goalReplaced=[];
      apiClient.request=async (path,options)=>new Promise(resolve=>goalRequests.push({path,body:options.body,resolve}));
      function GoalProbe(){
        const {thinking,stopping,waiting,send,stop}=useSendIntent();
        window.stopGoal=stop;
        window.sendGoal=text=>send(text,{
          onMessage:message=>goalReplies.push({goal:text,message}),
          onProgress:event=>goalProgress.push({goal:text,event}),
          onSuperseded:()=>goalReplaced.push(text),
        });
        return React.createElement(ChatPanel,{busy:thinking,stopping,canStop:waiting,onStop:stop,onSend:sendGoal,messages:[]});
      }
      ReactDOM.flushSync(()=>root.render(React.createElement(GoalProbe)));
      window.goalEvent=(trace_id,type,extra={})=>apiClient.dispatchEvent(new CustomEvent('server-event',{
        detail:{trace_id,type,agent_id:'cloud_orchestrator',event_id:crypto.randomUUID(),...extra}}));
    });
    // Stop before the original POST returns: bind the precancel to its original
    // request, keep draft/SSE, and do not revive speech on late acceptance.
    await page.evaluate(()=>{sendGoal('立即停止的目标');});
    await page.waitForFunction(()=>goalRequests.length===1);
    await page.waitForSelector('[aria-label="停止当前任务"]');
    await page.type('[aria-label="聊天消息"]','保留的草稿');
    await page.click('[aria-label="停止当前任务"]');
    await page.waitForFunction(()=>goalRequests.length===2);
    assert.equal(await page.evaluate(()=>goalRequests[1].path),'/api/intents/stop');
    assert.equal(await page.evaluate(()=>goalRequests[1].body.request_id),
      await page.evaluate(()=>goalRequests[0].body.request_id));
    assert.equal(await page.$eval('[aria-label="正在停止"]',button=>button.disabled),true);
    await page.evaluate(()=>goalRequests[1].resolve({result:'cancelled',physical_stop:'unknown'}));
    await page.waitForSelector('[aria-label="发送消息"]');
    assert.equal(await page.$eval('[aria-label="聊天消息"]',input=>input.value),'保留的草稿');
    await page.evaluate(()=>goalRequests[0].resolve({trace_id:'stopped-before-acceptance'}));
    await page.evaluate(()=>{
      goalEvent('stopped-before-acceptance','agent_reply',{text:'停止后不应出现的回复'});
      goalEvent('stopped-before-acceptance','agent_progress',{fact_kind:'result',public_result:{result:'ok'},task_id:'stopped-receipt'});
    });
    await page.waitForFunction(()=>goalProgress.some(item=>item.event.task_id==='stopped-receipt'));
    assert.equal(await page.evaluate(()=>goalReplies.length),0);
    await page.click('[aria-label="发送消息"]');
    await page.waitForFunction(()=>goalRequests.length===3);
    assert.equal(await page.evaluate(()=>goalRequests[2].body.resume_run_id),undefined);
    await page.evaluate(()=>goalRequests[2].resolve({trace_id:'after-stop'}));
    await page.evaluate(()=>goalEvent('after-stop','agent_reply',{text:'新任务完成'}));
    await page.waitForFunction(()=>goalReplies.length===1);
    assert.deepEqual(errors,[]);
    console.log('PASS: home/device immediate stop, original request identity, stopping state, preserved drafts, late speech suppression, physical receipts, and a fresh goal after stop.');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
