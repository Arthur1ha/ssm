/* Production response editor with React 18 and simulated API responses.
 * No model, service or device is contacted. NODE_PATH must expose puppeteer and
 * sucrase; SSM_CHECK_REACT / SSM_CHECK_REACT_DOM point to local React 18 UMDs.
 * Optional PUPPETEER_EXECUTABLE_PATH selects an installed Chrome.
 */
const fs=require('node:fs'),assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process'),{transform}=require('sucrase'),puppeteer=require('puppeteer');
const fixture=process.env.SSM_CHECK_FIXTURE?JSON.parse(fs.readFileSync(process.env.SSM_CHECK_FIXTURE,'utf8')):JSON.parse(execFileSync('uv',['run','--no-sync','python','-c',`
import json
from cloud.go2.card import _build_go2_card
from cloud.agents.common.training.catalog import catalog_for
card=_build_go2_card()
print(json.dumps({'card':card,'catalog':catalog_for(card)}))
`],{encoding:'utf8',maxBuffer:8*1024*1024,env:{...process.env,UV_CACHE_DIR:process.env.UV_CACHE_DIR || '/tmp/ssm-uv-cache'}}));
(async()=>{
  const browser=await puppeteer.launch({headless:true,pipe:true,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try{
    const page=await browser.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.setViewport({width:1180,height:820});
    await page.setContent('<html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body><div id="root" style="height:100dvh"></div></body></html>');
    for(const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]){
      assert(file,'Provide local React 18 UMD paths');await page.addScriptTag({path:file});
    }
    for(const file of ['app/styles/app.css','app/styles/behavior-materials.css','app/styles/response-policies.css'])await page.addStyleTag({path:file});
    if(process.env.SSM_CHECK_FONT)await page.addStyleTag({content:`@font-face{font-family:ResponseCheck;src:url(data:font/otf;base64,${fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64')})} :root{--font-sans:ResponseCheck,sans-serif}`});
    await page.addStyleTag({content:'*{box-sizing:border-box}html,body{margin:0}'});
    for(const file of ['app/src/utils/behaviorDraft.js','app/src/utils/responsePolicies.js','app/src/utils/agentMeta.js',
      'app/src/ApiClient.js','app/src/components/Icon.jsx','app/src/components/BehaviorMaterials.jsx','app/src/hooks/useResponsePolicies.js',
      'app/src/components/ResponsePolicyWorkspace.jsx'])await page.addScriptTag({content:transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code});
    await page.evaluate(fixture=>{
      window.__fixture=fixture;window.__policies=[];window.__writes=[];window.__cursor=0;
      const catalog=fixture.catalog;
      window.__records=['Hello','Dance1'].map((action,index)=>{
        const edge=catalog.transitions.find(row=>row.action===action && row.src==='standing');
        return {teaching_id:'behavior_'+index,name:index?'欢迎表演':'简单招呼',revision:1,desired_status:'enabled',
          definition:BehaviorDraft.reusableDefinition(BehaviorDraft.definitionFor([BehaviorDraft.stepFor(edge)]))};
      });
      window.__records.push({teaching_id:'old_rule',name:'不能引用的旧事件规则',revision:1,desired_status:'enabled',definition:{trigger:{},steps:[]}});
      apiClient.request=async(path,options={})=>{
        if(options.method && options.method!=='GET')__writes.push({path,body:structuredClone(options.body)});
        if(path.endsWith('/response-policies')){
          const snapshot={unit_id:fixture.card.unit_id,space_id:'main',policies:structuredClone(__policies),catalog,cursor:__cursor};
          if(window.__holdRead){window.__holdRead=false;await new Promise(resolve=>window.__releaseRead=resolve);}
          return snapshot;
        }
        if(path==='/api/response-policies/save'){
          const body=options.body;
          if(window.__holdSave)await new Promise(resolve=>window.__releaseSave=resolve);
          const policy={...structuredClone(body),policy_id:body.policy_id || 'policy_1',revision:body.expected_revision+1,valid:true};
          __policies=[policy];return {policy:structuredClone(policy),saved:true,cursor:++__cursor};
        }
        if(path==='/api/response-policies/preview'){
          if(window.__holdPreview)await new Promise(resolve=>window.__releasePreview=resolve);
          return {simulation:true,executed:false,decision:{choice:'select',teaching_id:options.body.definition.candidates[0].teaching_id,reason:'模拟情境适合简单招呼。'},candidates:[]};
        }
        if(path.startsWith('/api/response-policies/') && options.method==='DELETE'){
          const policy={...__policies[0],revision:options.body.expected_revision+1,desired_status:'removed'};
          __policies=[];return {policy,saved:true,cursor:++__cursor};
        }
        throw new Error('Unexpected API: '+path);
      };
      window.__root=ReactDOM.createRoot(document.getElementById('root'));
      window.__render=canEdit=>__root.render(React.createElement(ResponsePolicyWorkspace,{unitId:fixture.card.unit_id,sessionId:'editor',
        card:fixture.card,canEdit,training:{catalog,records:__records,load:async()=>{}},onCreateBehavior(){window.__create=true;},
        onViewBehavior(id){window.__opened=id;}}));
      __render(true);
    },fixture);
    await page.waitForSelector('[aria-label="策略名称"]');
    assert.equal(await page.$eval('[aria-label="策略触发事件"]',node=>Array.from(node.options).some(option=>option.value==='system.timer')),true);
    assert.equal(await page.$eval('[aria-label="策略触发事件"]',node=>Array.from(node.options).some(option=>option.value==='peer.message')),true);
    await page.select('[aria-label="策略触发事件"]','vision.person_presence');
    const clickText=async text=>page.evaluate(text=>{const button=Array.from(document.querySelectorAll('button')).find(node=>node.textContent===text);if(!button)throw new Error('Missing button '+text);button.click();},text);
    await clickText('＋ 添加候选行为');
    await page.waitForSelector('[aria-label="候选行为 1"]');
    assert.equal(await page.$eval('[aria-label="候选行为 1"]',node=>Array.from(node.options).some(option=>option.textContent.includes('旧事件规则'))),false);
    await page.type('[aria-label="智能选择偏好"]','需要安静时简单招呼。');
    await page.type('[aria-label="模拟情境"]','用户说希望安静。');
    await clickText('测试选择');await page.waitForSelector('[data-response-outcome="select"]');
    const preview=await page.evaluate(()=>__writes.find(row=>row.path.endsWith('/preview')));
    assert.equal(preview.body.context_text,'用户说希望安静。');
    assert.deepEqual(Object.keys(preview.body).sort(),['capability_hash','context_text','definition','unit_id']);
    assert.equal(preview.body.definition.candidates[0].revision,1);
    await clickText('保存策略');await page.waitForFunction(()=>document.querySelector('.response-feedback')?.textContent.includes('已保存'));
    assert.equal(await page.$eval('.response-save',node=>node.disabled),true);
    // A late, older read must not replace a successful explicit save.
    await page.evaluate(()=>{__holdRead=true;apiClient.dispatchEvent(new CustomEvent('server-event',{detail:{type:'training.updated',unit_id:__fixture.card.unit_id}}));});
    await page.waitForFunction(()=>typeof __releaseRead==='function');
    await page.type('[aria-label="策略名称"]','已保存');
    await clickText('保存策略');await page.waitForFunction(()=>document.querySelector('.response-save')?.disabled);
    await page.evaluate(async()=>{__releaseRead();await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));});
    assert((await page.$eval('[aria-label="策略名称"]',node=>node.value)).endsWith('已保存'));
    // Editing the scenario while inference is pending retires that result.
    await page.evaluate(()=>{__holdPreview=true;});
    await clickText('测试选择');await page.waitForFunction(()=>typeof __releasePreview==='function');
    await page.type('[aria-label="模拟情境"]','现在换一种情境');
    await page.evaluate(async()=>{__holdPreview=false;__releasePreview();await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));});
    assert.equal(await page.$('[data-response-outcome]'),null,'A result for an old scenario must not be displayed');
    await page.type('[aria-label="策略名称"]','修改');
    await clickText('＋ 新建');await page.waitForSelector('.response-confirm [role="dialog"]');
    await clickText('继续编辑');assert((await page.$eval('[aria-label="策略名称"]',node=>node.value)).endsWith('修改'));
    await page.evaluate(()=>{__policies[0].revision++;__cursor++;apiClient.dispatchEvent(new CustomEvent('server-event',{detail:{type:'training.updated',unit_id:__fixture.card.unit_id}}));});
    await page.waitForFunction(()=>document.querySelector('.response-message')?.textContent.includes('已有新版本'));
    assert.equal(await page.$eval('.response-save',node=>node.disabled),true,'A stale edit must not silently overwrite a newer policy');
    if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:process.env.SCREENSHOT_DIR+'/response-desktop.png'});}
    await page.setViewport({width:390,height:844});
    const bounds=await page.evaluate(()=>({width:document.documentElement.clientWidth,overflow:document.documentElement.scrollWidth,
      editor:document.querySelector('.response-editor').getBoundingClientRect().width}));
    assert(bounds.overflow<=bounds.width+1 && bounds.editor<=bounds.width,'Mobile editor must fit the viewport');
    if(process.env.SCREENSHOT_DIR)await page.screenshot({path:process.env.SCREENSHOT_DIR+'/response-mobile.png'});
    await page.evaluate(()=>__root.unmount());
    await page.evaluate(()=>{__root=ReactDOM.createRoot(document.getElementById('root'));__render(false);});
    await page.waitForSelector('[aria-label="策略名称"]');
    assert.equal(await page.$('.response-save'),null,'Visitors cannot save policies');
    assert.equal(await page.$('[aria-label="选择测试"]'),null,'Visitors cannot submit simulated context');
    assert.equal(await page.evaluate(()=>__writes.some(row=>/commands|\/chat|behavior\/execute/.test(row.path))),false,'Editing and testing must never dispatch hardware');
    assert.deepEqual(errors,[]);
    console.log('PASS: response editor supports event families, pure behavior references, preview without dispatch, explicit save, dirty navigation, stale SSE protection, mobile layout and read-only access.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
