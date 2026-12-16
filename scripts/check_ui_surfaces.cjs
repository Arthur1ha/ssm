/* Unified space-settings browser regression, using local React and fixture APIs.
 * NODE_PATH exposes sucrase and puppeteer. Set SSM_CHECK_REACT/SSM_CHECK_REACT_DOM;
 * optionally PUPPETEER_EXECUTABLE_PATH, SSM_CHECK_FONT and SCREENSHOT_DIR.
 * No live API, model or device access. Run from the repository root. */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const sucrase = require('sucrase');
const puppeteer = require('puppeteer');
const compile = file => sucrase.transform(fs.readFileSync(file, 'utf8'), {transforms:['jsx'], production:true}).code;

(async () => {
  const browser = await puppeteer.launch({headless:true, executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    const page = await browser.newPage(), errors = [];
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => { errors.push(error.message); console.error('Settings browser error:',error.message); });
    await page.setRequestInterception(true);
    page.on('request', request => {
      if (request.isNavigationRequest() && request.url()==='http://ssm.test/')
        request.respond({status:200,contentType:'text/html',body:'<html lang="zh-CN"><meta name="viewport" content="width=device-width,initial-scale=1"><div id="root"></div></html>'});
      else if (request.url()==='http://ssm.test/favicon.ico') request.respond({status:204,body:''});
      else if (/^(?:data|blob):/.test(request.url())) request.continue();
      else { errors.push('Unexpected network: '+request.url()); request.abort(); }
    });
    await page.goto('http://ssm.test/');
    await page.emulateMediaFeatures([{name:'prefers-reduced-motion',value:'reduce'}]);
    for (const file of ['tokens','app','desktop-settings','agent-workspace','space-people','space-settings'])
      await page.addStyleTag({path:`app/styles/${file}.css`});
    for (const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]) {
      assert(file,'Set SSM_CHECK_REACT and SSM_CHECK_REACT_DOM'); await page.addScriptTag({path:file});
    }
    for (const file of ['utils/inputAttributes.js','utils/agentMeta.js','utils/qrLibrary.js','utils/qrcode.vendor.js',
      'ApiClient.js','components/Icon.jsx','components/Toast.jsx','components/ConfirmationDialog.jsx','components/SessionGate.jsx',
      'components/SpaceMenu.jsx','components/AdminSpaceDrawer.jsx','components/SpacePeopleDrawer.jsx',
      'components/SettingsDialog.jsx','components/AgentWorkspace.jsx','components/SpaceSettingsDialog.jsx'])
      await page.addScriptTag({content:compile('app/src/'+file)});
    if (process.env.SSM_CHECK_FONT) {
      await page.evaluate(async data => {
        const font=new FontFace('SettingsCheckCJK',`url(data:font/otf;base64,${data})`);
        await font.load(); document.fonts.add(font);
      },fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:SettingsCheckCJK,sans-serif;--font-mono:SettingsCheckCJK,monospace}'});
    }
    await page.addScriptTag({content:`
      window.setAgentDisplayNames=()=>{};
      const fixtures={
        '/api/admin/space':{name:'测试空间',device_ids:['esp32_desk','go2']},
        '/api/admin/device-candidates':[
          {device_id:'esp32_desk',name:'桌面智能灯',description:'灯光与环境感知',online:true},
          {device_id:'go2',name:'Go2',description:'移动、观察与互动',online:false},
          {device_id:'esp32_spare',name:'备用智能灯',description:'灯光与环境感知',online:false}],
        '/api/people':[{person_id:'person-a',name:'陈小明',role:'owner',face_count:2},
          {person_id:'person-b',name:'一个用于检查窄屏排版的较长人员名字',role:'friend',face_count:0}],
        '/api/admin/invite':{enabled:true,version:1,share_id:'simulated-stable-space-share-code'},
        '/api/agents/cloud_orchestrator/personality':{name:'空间管家',prompt:'用简洁自然的语言回应。',autonomy_prompt:'意图有歧义时先利用已有上下文。',revision:3,
          traits:{warmth:65,clarification_tendency:45},trait_specs:{
            warmth:{label:'温暖度',category:'profile',description:'影响回复的语气',min:0,max:100},
            clarification_tendency:{label:'澄清倾向',category:'autonomy',description:'倾向先询问清楚',min:0,max:100}}},
        '/api/agents/cloud_orchestrator/memory':{revision:0,entries:[],status:'empty',namespace:['main','steward']},
        '/api/agents/cloud_orchestrator/growth':{supported:false,last_evolved:null,records:[]},
      };
      window.__managementRequests=[];window.__addDeviceCount=0;window.__exitCount=0;window.__fixtureFailures={};
      apiClient.request=async(endpoint,options={})=>{
        __managementRequests.push({endpoint,method:options.method || 'GET',body:options.body});
        const failure=window.__fixtureFailures[(options.method || 'GET')+' '+endpoint] || window.__fixtureFailures[endpoint];
        if(failure)throw typeof failure==='string'?new Error(failure):Object.assign(new Error(failure.message),{status:failure.status});
        if(window.__holdSave && options.method==='PATCH')await new Promise(resolve=>window.__finishSave=resolve);
        if(endpoint.startsWith('/api/admin/device-codes/'))return {code:'ssm-device:v1:fixture:simulated-token'};
        if(endpoint.startsWith('/api/admin/devices/') && options.method==='DELETE'){
          const deviceId=decodeURIComponent(endpoint.split('/').pop());
          fixtures['/api/admin/space'].device_ids=fixtures['/api/admin/space'].device_ids.filter(id=>id!==deviceId);
          return {device_id:deviceId,result:'removed'};
        }
        if(endpoint.startsWith('/api/people/') && options.method==='DELETE'){
          fixtures['/api/people']=fixtures['/api/people'].filter(row=>row.person_id!==decodeURIComponent(endpoint.split('/').pop()));return {ok:true};
        }
        if(!(endpoint in fixtures))throw new Error('Unexpected API: '+endpoint);
        if(options.method==='POST' && endpoint==='/api/people'){
          const person={person_id:'person-new',name:options.body.name,role:options.body.role,face_count:1};
          fixtures[endpoint]=[...fixtures[endpoint],person];return structuredClone(person);
        }
        if(options.method==='PATCH')fixtures[endpoint]={...fixtures[endpoint],...options.body};
        if(options.method==='PUT' && endpoint.endsWith('/personality')){
          if(options.body.revision!==fixtures[endpoint].revision)throw new Error('Missing original revision');
          fixtures[endpoint]={...fixtures[endpoint],...options.body,revision:fixtures[endpoint].revision+1};
        }
        return structuredClone(fixtures[endpoint]);
      };
      function SurfaceHarness(){
        const [open,setOpen]=React.useState(false),[spaceName,setSpaceName]=React.useState('测试空间');
        const {toast,showToast}=useToast();window.__showSettingsNotice=showToast;
        return React.createElement(React.Fragment,null,
          React.createElement(SpaceMenu,{open,onOpen:()=>setOpen(true)}),
          React.createElement(SpaceSettingsDialog,{open,onClose:()=>setOpen(false),spaceName,notice:toast,
            onSpaceRenamed:()=>setSpaceName(fixtures['/api/admin/space'].name),onDevicesChanged:()=>{},
            onAddDevice:()=>{window.__addDeviceCount++;},onExit:()=>{window.__exitCount++;}}));
      }
      window.__root=ReactDOM.createRoot(document.getElementById('root'));
      __root.render(React.createElement(SurfaceHarness));
    `});
    const panel='#space-settings-dialog', trigger='.space-menu__trigger';
    const section=key=>`${panel} [data-settings-section="${key}"]`;
    const navigate=async key=>{
      const visible=await page.$eval(section(key),node=>Boolean(node.getClientRects().length));
      if(!visible)await page.click('.space-settings__back');
      await page.click(section(key)); await page.waitForFunction(key=>
      document.querySelector('#space-settings-dialog [data-settings-section="'+key+'"]').getAttribute('aria-current')==='page',{},key);};
    const clickText=async(selector,text)=>page.$$eval(selector,(nodes,text)=>{
      const button=nodes.find(node=>node.textContent.trim()===text);if(!button)throw new Error('Button missing: '+text);button.click();
    },text);
    const setInput=async(selector,value)=>page.$eval(selector,(input,value)=>{
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,value);
      input.dispatchEvent(new Event('input',{bubbles:true}));
    },value);
    const screenshot=async name=>{
      if(!process.env.SCREENSHOT_DIR)return;
      fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
      await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,name+'.png')});
    };
    const assertLayout=async()=>{
      const layout=await page.$eval(panel,node=>{
        const rect=node.getBoundingClientRect(),style=getComputedStyle(node);
        const probe=document.createElement('div');probe.style.boxShadow='var(--shadow-modal)';node.append(probe);
        const expectedShadow=getComputedStyle(probe).boxShadow;probe.remove();
        return {left:rect.left,right:rect.right,top:rect.top,bottom:rect.bottom,height:rect.height,width:innerWidth,
          viewportHeight:innerHeight,scroll:node.scrollWidth,client:node.clientWidth,
          documentWidth:document.documentElement.scrollWidth,shadow:style.boxShadow,expectedShadow};
      });
      assert(layout.left>=0 && layout.right<=layout.width+1 && layout.top>=0 && layout.bottom<=layout.viewportHeight+1,JSON.stringify(layout));
      assert(layout.height>0 && layout.scroll<=layout.client && layout.documentWidth<=layout.width,'Settings must fit without horizontal overflow');
      assert.equal(layout.shadow,layout.expectedShadow,'Use the shared modal elevation');
    };
    await page.waitForSelector(trigger);
    assert.equal(await page.$eval(trigger,node=>node.getAttribute('aria-label')),'空间设置');
    assert(!fs.readFileSync('app/src/app.jsx','utf8').includes('trainingOpen'),'Home must no longer mount orchestration management');
    for(const width of [320,390,1280]){
      await page.setViewport({width,height:844});
      await page.click(trigger);
      await page.waitForSelector(panel,{visible:true});
      assert.equal(await page.$('.space-menu__panel,.training-drawer'),null,'The gear opens settings directly');
      assert.equal(await page.$eval(panel,node=>node.getAttribute('role')),'dialog');
      assert.equal(await page.$eval(panel,node=>node.inert),false);
      assert.equal(await page.$$eval(`${panel} [data-settings-section]`,nodes=>nodes.every(node=>
        document.getElementById(node.getAttribute('aria-controls')))),true,'Each settings category controls a stable existing panel');
      assert.equal(await page.$(`${panel} [data-settings-section="share"]`),null,'Sharing belongs to space information');
      assert.equal(await page.$eval(section('general'),node=>node.textContent.trim()),'空间信息');
      for(const key of ['general','devices','people','steward']){
        if(process.env.SSM_CHECK_VERBOSE)console.log('Checking settings:',width,key);
        await navigate(key);
        await assertLayout();
        if(key==='general'){
          await page.waitForSelector('#space-name');
          assert.equal(await page.$$eval('.space-settings-assets button[aria-label*="刷新"]',nodes=>nodes.filter(node=>node.getClientRects().length).length),0,
            'A name form does not need a persistent refresh control');
          await page.waitForSelector('.space-settings-sharing .invite-pass__qr canvas');
          await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.__copiedInvite=text;}}}));
          await page.click('[aria-label="复制邀请链接"]');
          await page.waitForFunction(()=>window.__copiedInvite?.includes('#invite=simulated-stable-space-share-code'));
        }
        if(key==='devices'){
          await page.waitForSelector('.space-device-option');
          assert.equal(await page.$$eval('.space-device-option',nodes=>nodes.length),2);
          await page.click('.space-device-option button[aria-haspopup="menu"]');
          await page.waitForSelector('.space-device-menu:not([hidden])');
          assert.deepEqual(await page.$$eval('.space-device-menu:not([hidden]) [role="menuitem"]',nodes=>nodes.map(node=>node.textContent.trim())),['设备标签','移除设备']);
          await page.keyboard.press('Escape');
          assert.equal(await page.$('.space-device-menu:not([hidden])'),null);
          assert.equal(await page.$eval(panel,node=>node.getClientRects().length>0),true,'Closing a device menu retains settings');
        }
        if(key==='people'){
          await page.waitForSelector('.person-row');
          assert.equal(await page.$$eval('.person-row',nodes=>nodes.length),2);
          assert.equal(await page.$eval('.person-enrol',node=>node.getClientRects().length),0,'Registration is opened on demand');
          const rows=await page.$$eval('.person-row',nodes=>nodes.map(node=>({scroll:node.scrollWidth,client:node.clientWidth})));
          rows.forEach(row=>assert(row.scroll<=row.client,'Long person names must wrap within the row'));
        }
        if(key==='steward'){
          await page.waitForSelector('.agent-workspace');
          assert(await page.$('[aria-label="智能体分类"]'),'Steward reuses the current agent editor');
          assert.equal(await page.$('.space-settings__steward > .space-settings__section-heading'),null,'The steward editor must not repeat its object title and introduction');
          assert.equal(await page.$('.agent-workspace__heading'),null,'The active category is already named by its navigation');
          await page.click('.agent-workspace__nav button[aria-controls$="-profile"]');
          await page.waitForSelector('#agent-name-cloud_orchestrator',{visible:true});
          await page.click('.agent-workspace__nav button[aria-controls$="-autonomy"]');
          await page.waitForSelector('#agent-autonomy-cloud_orchestrator',{visible:true});
          assert((await page.$eval('#agent-autonomy-cloud_orchestrator',node=>node.getBoundingClientRect().height))<=136,
            'Short instructions use a compact editor inside settings');
        }
        await screenshot(`settings-${key}-${width}`);
      }
      // Both ends of the modal keyboard order remain inside the settings surface.
      await page.$eval(panel,node=>{
        const buttons=[...node.querySelectorAll('button,input,textarea,select,a[href],[tabindex="0"]')]
          .filter(item=>!item.disabled && item.getClientRects().length);buttons[buttons.length-1].focus();
      });
      await page.keyboard.press('Tab');
      assert(await page.evaluate(()=>Boolean(document.activeElement.closest('#space-settings-dialog'))),'Modal keyboard focus escaped');
      await page.keyboard.press('Escape');
      await page.waitForSelector(panel,{hidden:true});
      assert.equal(await page.$eval(trigger,node=>node===document.activeElement),true,'Close restores the gear focus');
      for(let i=0;i<4;i++){
        await page.keyboard.press('Tab');
        assert.equal(await page.evaluate(()=>Boolean(document.activeElement.closest('#space-settings-dialog'))),false,'Closed settings received keyboard focus');
      }
    }
    await page.setViewport({width:1280,height:844});
    await page.click(trigger);await navigate('general');
    await page.evaluate(()=>{
      window.__settingsUndoCount=0;
      __showSettingsNotice('已添加模拟设备',{action:{label:'撤销',onClick:async()=>{window.__settingsUndoCount++;}}});
    });
    await page.waitForSelector('.toast__action');
    assert.equal(await page.$eval('.toast__action',node=>Boolean(node.closest('#space-settings-dialog'))),true,
      'Settings notices and their actions belong inside the active modal');
    await page.$eval('.space-settings__close',node=>node.focus());
    let reachedNotice=false;
    for(let i=0;i<25;i++){
      await page.keyboard.press('Tab');
      if(await page.$eval('.toast__action',node=>node===document.activeElement)){reachedNotice=true;break;}
    }
    assert(reachedNotice,'The notice action must be reachable in the settings keyboard order');
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>window.__settingsUndoCount===1);
    await setInput('#space-name','尚未保存的空间名');
    await navigate('devices');await navigate('general');
    assert.equal(await page.$eval('#space-name',node=>node.value),'尚未保存的空间名','Category navigation must preserve the name draft');
    await page.keyboard.press('Escape');
    await page.waitForSelector('.confirmation-dialog',{visible:true});
    await clickText('.confirmation-dialog button','取消');
    assert.equal(await page.$eval('#space-name',node=>node.value),'尚未保存的空间名');
    await page.keyboard.press('Escape');
    await page.waitForSelector('.confirmation-dialog',{visible:true});
    await clickText('.confirmation-dialog button','保留并关闭');
    await page.waitForSelector(panel,{hidden:true});
    await page.click(trigger);await navigate('general');
    assert.equal(await page.$eval('#space-name',node=>node.value),'尚未保存的空间名','Closing and reopening preserves the unsaved draft');
    await page.evaluate(()=>{window.__holdSave=true;});
    await page.$eval('#space-name',node=>node.form.requestSubmit());
    await page.waitForFunction(()=>window.__finishSave);
    await page.keyboard.press('Escape');
    assert.equal(await page.$eval(panel,node=>node.getClientRects().length>0),true,'Pending writes must keep the settings open');
    assert.equal(await page.$('.confirmation-dialog'),null,'Pending writes must not offer a premature close');
    const nameWrites=await page.evaluate(()=>__managementRequests.filter(row=>row.method==='PATCH').length);
    await page.$eval('#space-name',node=>node.form.requestSubmit());
    assert.equal(await page.evaluate(()=>__managementRequests.filter(row=>row.method==='PATCH').length),nameWrites,'Do not dispatch duplicate saves');
    await page.evaluate(()=>{window.__holdSave=false;__finishSave();});
    await page.waitForFunction(()=>document.querySelector('#space-name').value==='尚未保存的空间名' && document.body.innerText.includes('已保存'));
    const saved=await page.evaluate(()=>__managementRequests.find(row=>row.method==='PATCH'));
    assert.deepEqual(saved.body,{name:'尚未保存的空间名'});

    await navigate('devices');
    await page.click('.space-device-option button[aria-haspopup="menu"]');
    await page.click('.space-device-menu:not([hidden]) [role="menuitem"]:not(.btn--danger)');
    await page.waitForSelector('.device-label-qr canvas');
    assert.equal(await page.$eval(panel,node=>node.inert),true,'Settings must be inert behind the device label');
    for(let i=0;i<4;i++){
      await page.keyboard.press('Tab');
      assert(await page.evaluate(()=>Boolean(document.activeElement.closest('.device-label-dialog'))),'Device label focus escaped');
    }
    await page.keyboard.press('Escape');
    await page.waitForSelector('.device-label-dialog',{hidden:true});
    assert.equal(await page.$eval(panel,node=>node.inert),false);
    await page.click('.space-device-option button[aria-haspopup="menu"]');
    await page.click('.space-device-menu:not([hidden]) .btn--danger');
    await page.waitForSelector('.confirmation-dialog',{visible:true});
    await clickText('.confirmation-dialog button','取消');
    assert.equal(await page.$$eval('.space-device-option',nodes=>nodes.length),2);
    await page.click('.space-device-option button[aria-haspopup="menu"]');
    await page.click('.space-device-menu:not([hidden]) .btn--danger');
    await page.$$eval('.confirmation-dialog button',nodes=>nodes.find(node=>node.textContent.includes('移除')).click());
    await page.waitForFunction(()=>document.querySelectorAll('.space-device-option').length===1);
    assert.equal(await page.evaluate(()=>__managementRequests.filter(row=>row.method==='DELETE').at(-1).endpoint),'/api/admin/devices/esp32_desk');

    await navigate('people');
    await page.click('.person-row__remove');
    await page.waitForSelector('.confirmation-dialog',{visible:true});
    await clickText('.confirmation-dialog button','取消');
    assert.equal(await page.evaluate(()=>__managementRequests.some(row=>row.method==='DELETE' && row.endpoint.startsWith('/api/people/'))),false,'Canceling deletion must not write');
    await clickText('.space-settings__content button','添加人员');
    await page.waitForSelector('.person-enrol',{visible:true});
    assert.equal(await page.$eval('.person-enrol button[type="submit"]',node=>node.disabled),true);
    await setInput('#person-name','待登记朋友');
    await navigate('general');await navigate('people');
    assert.equal(await page.$eval('#person-name',node=>node.value),'待登记朋友','Registration draft must survive category navigation');
    await page.evaluate(async()=>{
      const canvas=document.createElement('canvas');canvas.width=96;canvas.height=96;
      canvas.getContext('2d').fillRect(0,0,96,96);
      const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
      const transfer=new DataTransfer();transfer.items.add(new File([blob],'fixture-person.png',{type:'image/png'}));
      const input=document.querySelector('#person-photo');input.files=transfer.files;
      input.dispatchEvent(new Event('change',{bubbles:true}));
    });
    await page.waitForFunction(()=>document.querySelector('.space-person-preview img')?.naturalWidth===96);
    await page.evaluate(()=>{window.__fixtureFailures['POST /api/people']='Simulated registration transport failure';});
    await page.$eval('.person-enrol',node=>node.requestSubmit());
    await page.waitForFunction(()=>document.body.innerText.includes('登记结果尚未确认'));
    assert.equal(await page.$eval('#person-name',node=>node.value),'待登记朋友','Unknown registration results retain the form');
    assert.equal(await page.$eval('#person-photo',node=>node.files[0].name),'fixture-person.png');
    assert.equal(await page.$eval('.person-enrol button[type="submit"]',node=>node.disabled),true,'Unknown writes require review before another submission');
    const createCount=await page.evaluate(()=>__managementRequests.filter(row=>row.method==='POST').length);
    await page.$eval('.person-enrol',node=>node.requestSubmit());
    assert.equal(await page.evaluate(()=>__managementRequests.filter(row=>row.method==='POST').length),createCount,'Do not blindly resend an uncertain registration');
    await page.evaluate(()=>{delete window.__fixtureFailures['POST /api/people'];});
    await page.click('[aria-label="刷新人员库"]');
    await page.waitForFunction(()=>!document.querySelector('[aria-label="刷新人员库"]').disabled);
    await clickText('.space-settings__content button','已确认未登记，继续填写');
    assert.equal(await page.$eval('.person-enrol button[type="submit"]',node=>node.disabled),false);
    await screenshot('settings-people-form-1280');
    // A first-load error must not masquerade as an empty personnel directory.
    await page.evaluate(()=>{
      window.__fixtureFailures['GET /api/people']='模拟人员库读取失败';
      __root.render(React.createElement(SurfaceHarness,{key:'people-load-error'}));
    });
    await page.waitForSelector(panel,{hidden:true});
    await page.click(trigger);await navigate('people');
    await page.waitForFunction(()=>document.body.innerText.includes('模拟人员库读取失败'));
    assert.equal(await page.$eval('.people-directory',node=>node.innerText.includes('0 人')),false,'A load error is not zero people');
    assert.equal(await page.$eval('.people-directory .asset-empty',node=>node.innerText).catch(()=>null),null,'A failed load must not display an empty-state claim');
    await page.evaluate(()=>{delete window.__fixtureFailures['GET /api/people'];});
    await clickText('.space-settings__content button','重新读取人员库');
    await page.waitForSelector('.person-row');
    assert.equal(await page.$$eval('.person-row',nodes=>nodes.length),2);
    assert.deepEqual(errors,[]);
    console.log('PASS: unified settings at 320/390/1280px; direct gear, all categories, shared steward editor, invite copy, name draft/save/deduplication, modal focus, device-label nesting and confirmed removal, on-demand personnel form/photo preview/draft preservation, uncertain registration review and first-load failure/retry. Fixture APIs only.');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
