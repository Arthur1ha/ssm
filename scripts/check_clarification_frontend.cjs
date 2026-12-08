/* Focused real ChatInput/useSendIntent browser regression with simulated APIs.
 * NODE_PATH: sucrase/puppeteer; SSM_CHECK_REACT and SSM_CHECK_REACT_DOM:
 * local React 18 UMD files. Optional PUPPETEER_EXECUTABLE_PATH. No devices. */
const fs = require('node:fs');
const assert = require('node:assert/strict');
const sucrase = require('sucrase');
const puppeteer = require('puppeteer');
const compile = file => sucrase.transform(fs.readFileSync(file, 'utf8'),
  {transforms:['jsx'],production:true}).code;

(async()=>{
  const browser=await puppeteer.launch({headless:true,
    executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    const page=await browser.newPage();
    const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.setRequestInterception(true);
    page.on('request',request=>request.respond({status:200,contentType:'text/html',
      body:'<html><body><div id="root"></div></body></html>'}));
    await page.goto('http://localhost/');
    for(const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM])
      await page.addScriptTag({path:file});
    await page.addStyleTag({path:'app/styles/tokens.css'});
    await page.addStyleTag({path:'app/styles/app.css'});
    await page.evaluate(()=>{
      window.apiClient=new EventTarget();
      window.requests=[];window.replies=[];window.statuses=[];
      apiClient.request=async(path,options)=>new Promise(resolve=>requests.push({path,body:options.body,resolve}));
      window.apiErrorText=error=>error.message;
      window.Icon=()=>React.createElement('span',null,'↑');
      window.ChatMessages=()=>React.createElement('div',{className:'chat-messages'});
    });
    for(const file of ['app/src/utils/inputAttributes.js','app/src/components/ChatPanel.jsx',
      'app/src/hooks/useSendIntent.js'])await page.addScriptTag({content:compile(file)});
    await page.evaluate(()=>{
      window.root=ReactDOM.createRoot(document.getElementById('root'));
      function Probe(){
        const hook=useSendIntent();
        const onSend=(text,options={})=>hook.send(text,{resume:options.resume===true,
          onMessage:message=>replies.push(message),onStatus:message=>statuses.push(message)});
        return React.createElement(ChatPanel,{busy:hook.thinking,stopping:hook.stopping,
          canStop:hook.waiting,clarification:hook.clarification,onSend,onStop:hook.stop});
      }
      ReactDOM.flushSync(()=>root.render(React.createElement(Probe)));
      window.emit=(trace_id,type,more={})=>apiClient.dispatchEvent(new CustomEvent('server-event',{
        detail:{trace_id,type,agent_id:'cloud_orchestrator',event_id:crypto.randomUUID(),...more}}));
    });

    await page.type('[aria-label="聊天消息"]','去一个房间');
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>requests.length===1);
    await page.evaluate(()=>requests[0].resolve({trace_id:'original-trace',goal_revision:10}));
    await page.evaluate(()=>emit('original-trace','agent_progress',{agent_id:'go2',
      run_id:'child-only',stage:'question',status:'needs_clarification',question:'设备内部的问题'}));
    assert.equal(await page.$('.chat-clarification'),null,'Child progress became the root reply target');

    await page.evaluate(()=>emit('original-trace','agent_reply',{run_id:'original-run',
      status:'needs_clarification',text:'去哪个房间？'}));
    await page.waitForFunction(()=>document.querySelector('.chat-clarification')?.textContent.includes('去哪个房间？'));
    await page.type('[aria-label="聊天消息"]','客厅');
    await page.click('[aria-label="发送回答"]');
    await page.waitForFunction(()=>requests.length===2);
    assert.equal(await page.evaluate(()=>requests[1].body.resume_run_id),'original-run');
    assert.equal(await page.evaluate(()=>requests[1].body.text),'客厅');

    await page.evaluate(()=>requests[1].resolve({trace_id:'original-trace',goal_revision:10}));
    await page.evaluate(()=>emit('original-trace','agent_reply',{run_id:'original-run',
      status:'needs_clarification',text:'到客厅后要做什么？'}));
    await page.waitForFunction(()=>document.querySelector('.chat-clarification')?.textContent.includes('到客厅后要做什么？'));
    await page.evaluate(()=>Array.from(document.querySelectorAll('.chat-clarification button'))
      .find(button=>button.textContent==='发起新要求').click());
    await page.type('[aria-label="聊天消息"]','先别去了，把灯关掉');
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>requests.length===3);
    assert.equal(await page.evaluate(()=>requests[2].body.resume_run_id),undefined);
    assert.equal(await page.evaluate(()=>requests[2].body.text),'先别去了，把灯关掉');
    await page.evaluate(()=>requests[2].resolve({trace_id:'new-trace',goal_revision:11}));
    await page.evaluate(()=>{
      emit('original-trace','agent_reply',{run_id:'original-run',status:'needs_clarification',text:'迟到旧追问'});
      emit('new-trace','agent_reply',{run_id:'new-run',status:'ok',text:'新要求已接收'});
    });
    await page.waitForFunction(()=>document.querySelector('.chat-panel').getAttribute('aria-busy')==='false');
    assert.equal(await page.$('.chat-clarification'),null);
    assert(!await page.evaluate(()=>replies.includes('迟到旧追问')));
    assert.deepEqual(await page.evaluate(()=>statuses),[]);
    assert.deepEqual(errors,[]);
    console.log('PASS: real chat composer explicitly resumes root questions, starts independent new goals, rejects child resume targets, and suppresses superseded questions.');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
