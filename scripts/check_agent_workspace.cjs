/* Real AgentWorkspace interactions with in-memory API/command fixtures only.
 * NODE_PATH exposes puppeteer and sucrase. SSM_CHECK_REACT / SSM_CHECK_REACT_DOM
 * point to React 18 UMD scripts. Optional PUPPETEER_EXECUTABLE_PATH,
 * SSM_CHECK_FONT and SCREENSHOT_DIR. Run from the repository root. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const puppeteer=require('puppeteer'),{transform}=require('sucrase');
const compile=file=>transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code;
(async()=>{
  const browser=await puppeteer.launch({headless:true,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try{
    const page=await browser.newPage(),errors=[];page.setDefaultTimeout(10000);
    const trace=message=>{if(process.env.SSM_CHECK_TRACE)console.log(message);};
    let expectedDialog=false;
    page.on('dialog',async dialog=>{if(!expectedDialog)errors.push('Unexpected dialog: '+dialog.message());expectedDialog=false;await dialog.accept();});
    page.on('pageerror',error=>errors.push(error.message));
    await page.setRequestInterception(true);
    page.on('request',request=>{
      if(request.url().startsWith('data:'))return request.continue();
      if(request.isNavigationRequest())return request.respond({status:200,contentType:'text/html',body:'<html lang="zh-CN"><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body><div id="root"></div></body></html>'});
      if(request.url().endsWith('/favicon.ico'))return request.respond({status:204,body:''});
      errors.push('Unexpected network: '+request.url());request.abort();
    });
    await page.goto('http://ssm.test/');
    for(const file of ['app/styles/tokens.css','app/styles/app.css','app/styles/agent-workspace.css'])await page.addStyleTag({path:file});
    await page.addStyleTag({content:'html,body,#root{height:100%;margin:0;overflow:hidden}#harness{height:100%;display:flex;flex-direction:column}#workarea{flex:1;min-height:0;display:flex}#workarea[hidden]{display:none}'});
    for(const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]){
      assert(file,'Set SSM_CHECK_REACT and SSM_CHECK_REACT_DOM');await page.addScriptTag({path:file});
    }
    if(process.env.SSM_CHECK_FONT){
      await page.evaluate(async data=>{const font=new FontFace('AgentCheckCJK',`url(data:font/otf;base64,${data})`);await font.load();document.fonts.add(font);},fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:AgentCheckCJK,system-ui,sans-serif}'});
    }
    for(const file of ['app/src/utils/inputAttributes.js','app/src/utils/agentMeta.js','app/src/ApiClient.js','app/src/components/AgentWorkspace.jsx'])
      await page.addScriptTag({content:compile(file)});
    await page.addScriptTag({content:`
      window.__requests=[];window.__commands=[];window.__dirty=false;window.__busy=false;window.__failMemory=false;
      window.__profile={agent_id:'go2',name:'呆呆狗',prompt:'热情、坦率，简单请求简短回应。',autonomy_prompt:'先观察再分享。',revision:1,
        cognition_supported:true,motivations:{companionship:'balanced',discovery:'balanced'},motivation_specs:{
          companionship:{label:'陪伴与回应',description:'关注人的回应与陪伴需要。',default:'balanced'},
          discovery:{label:'观察与发现',description:'在允许的探索机会中留意新事物。',default:'balanced'}},
        autonomy_preferences:{sharing:'balanced',interruption:'balanced'},autonomy_specs:{
          sharing:{label:'分享发现',description:'有价值信息的分享方式。',default:'balanced',options:[{value:'reserved',label:'较少主动分享'},{value:'balanced',label:'适时分享'},{value:'proactive',label:'更愿意分享'}]},
          interruption:{label:'主动打扰',description:'结合忙碌或不回应的可靠线索。',default:'balanced',options:[{value:'quiet',label:'尽量少打扰'},{value:'balanced',label:'结合情境'},{value:'welcoming',label:'更愿意开口'}]}},
        growth_supported:true,growth:{enabled:true,locked_traits:[]},traits:{curiosity:70,extraversion:80,boldness:60},trait_specs:{
          curiosity:{label:'好奇心',category:'autonomy',description:'影响探索评估的机会。',low_label:'较少评估探索',high_label:'更常评估探索',min:0,max:100},
          extraversion:{label:'外向性',category:'autonomy',description:'影响同伴交流和互动表达。',low_label:'偏向被动回应',high_label:'偏向主动互动',min:0,max:100},
          boldness:{label:'大胆程度',category:'autonomy',description:'在已有机会中参与判断。',low_label:'偏向先观察',high_label:'偏向参与互动',min:0,max:100}}};
      window.__memory={revision:1,entries:[{key:'quiet',kind:'preference',content:'用户喜欢安静的问候。',updated_at:1700000000,
        source:{user_text:'请记住，我更喜欢安静地打招呼。',ts:1700000000}}]};
      window.__places=[{name:'窗边',x:1.25,y:2.5,heading:null}];
      window.__growth={supported:true,last_evolved:'2026-12-08',records:[{date:'2026-12-08',source_date:'2026-12-07',revision:1,
        changes:[{key:'curiosity',before:68,after:70}],source_summary:'完成了一次观察，并与同伴交流。'}]};
      apiClient.request=async(url,options={})=>{
        __requests.push({url,...options});const method=options.method||'GET';
        if(url.endsWith('/personality')){
          if(method==='PUT'){
            if(window.__holdProfile)await new Promise(resolve=>window.__releaseProfile=resolve);
            if(options.body.revision!==__profile.revision)throw Object.assign(new Error('stale'),{status:409});
            __profile={...__profile,...options.body,revision:__profile.revision+1};
          }return structuredClone(__profile);
        }
        if(url.endsWith('/growth'))return structuredClone(__growth);
        if(url.endsWith('/cognition')){
          const snapshot=structuredClone({revision:__memory.revision,
          relationships:{status:'available',entries:__memory.entries.filter(row=>row.topic==='relationship'),interactions:{kind:'history',events:[{event_id:'interaction-1',ts:1700000000,text:'同伴邀请稍后再玩。'}]}},
          environment:{status:'available',known:__memory.entries.filter(row=>row.topic==='environment'),observations:[
            {source:'light_sensor',status:'current',as_of:1700000000,values:{level:'BRIGHT'}},
            {source:'presence_sensor',status:'stale',as_of:1699999900,values:{presence:true}}],history:{kind:'history',observations:[],discoveries:[],summary:''}},
          entities:[{type:'person',id:'person-a',label:'小明'},{type:'agent',id:'esp32_desk_led',label:'皮皮灯'},{type:'area',id:'reading-area',label:'阅读区'},
            ...__memory.entries.filter(row=>row.topic==='environment'&&row.subject).map(row=>({...row.subject,reference_status:'user_defined'}))]});
          if(window.__failCognition)throw new Error('cognition unavailable');
          if(window.__holdCognition)await new Promise(resolve=>window.__releaseCognition=resolve);
          return snapshot;
        }
        if(url.startsWith('/api/agents/')&&url.includes('/memory')){
          if(method==='GET')return structuredClone(__memory);
          if(__failMemory||options.body.revision!==__memory.revision)throw Object.assign(new Error('stale'),{status:409});
          if(window.__holdMemory)await new Promise(resolve=>window.__releaseMemory=resolve);
          const key=url.split('/memory/')[1]||'added-'+__memory.revision;
          if(method==='DELETE')__memory.entries=__memory.entries.filter(row=>row.key!==key);
          else{
            __memory.entries=__memory.entries.filter(row=>row.key!==key);
            __memory.entries.push({key,kind:options.body.kind,content:options.body.content,topic:options.body.topic,subject:options.body.subject,updated_at:1700000300,source:{user_text:options.body.content}});
          }
          __memory.revision++;return {result:'ok',changed:true,revision:__memory.revision,memory:structuredClone(__memory)};
        }
        if(url==='/api/go2/memory')return {today:'完成一次空间观察。',summaries:[{date:'2026-12-07',summary:'今天与同伴交流。'}]};
        if(url==='/api/esp32/esp32_desk_led/memory')return {daily_summary:'提供阅读照明。',episodes:[{ts:1700000000,detail:'响应一次照明请求。'}]};
        if(url==='/api/go2/navigation/locations')return structuredClone(__places);
        throw new Error('Unexpected API '+url);
      };
      window.commandBus={command:async(unit,action,params)=>{
        __commands.push({unit,action,params});
        if(window.__holdPlace)await new Promise(resolve=>window.__releasePlace=resolve);
        if(action==='tag_location')__places.push({name:params.name,x:3,y:4,heading:0});
        if(action==='delete_location')__places=__places.filter(row=>row.name!==params.name);
        return {result:'ok'};
      },describe:()=> '操作未确认'};
      function Harness(){
        const [active,setActive]=React.useState(true),[canEdit,setCanEdit]=React.useState(true),[agentId,setAgentId]=React.useState('go2');
        window.__viewer=()=>setCanEdit(false);window.__admin=()=>setCanEdit(true);
        window.__selectAgent=id=>{__profile.agent_id=id;__profile.growth_supported=id==='go2';setAgentId(id);};
        return React.createElement('div',{id:'harness'},React.createElement('button',{id:'switch-view',onClick:()=>setActive(value=>!value)},'切换编排'),
          React.createElement('div',{id:'workarea',hidden:!active},React.createElement(AgentWorkspace,{agentId,active,canEdit,
            onDirtyChange:value=>window.__dirty=value,onBusyChange:value=>window.__busy=value})));
      }
      window.__agentRoot=ReactDOM.createRoot(document.getElementById('root'));__agentRoot.render(React.createElement(Harness));
    `});
    const nav=async label=>{await page.evaluate(label=>[...document.querySelectorAll('.agent-workspace__nav button')].find(node=>node.textContent.includes(label)).click(),label);};
    const subnav=async label=>{await page.evaluate(label=>[...document.querySelectorAll('.agent-workspace__subnav button')].find(node=>node.textContent===label).click(),label);};
    const set=async(selector,value)=>{await page.$eval(selector,(node,value)=>{
      Object.getOwnPropertyDescriptor(node.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype,'value').set.call(node,value);
      node.dispatchEvent(new Event('input',{bubbles:true}));
    },value);};
    const save=()=>page.click('.agent-workspace__footer button[type="submit"]');
    await page.waitForSelector('#agent-name-go2',{visible:true});
    trace('loaded profile');
    assert.equal(await page.evaluate(()=>__requests.filter(row=>row.method).length),0,'Opening the editor must never write');
    assert.equal(await page.evaluate(()=>__commands.length),0,'Opening the editor must never operate the device');
    assert.deepEqual(await page.$$eval('.agent-workspace__nav button',nodes=>nodes.map(node=>node.textContent.trim())),['人格','目标与动机','自主方式','记忆与关系','环境认知','成长']);
    assert.equal(await page.$('.agent-workspace__heading'),null,'Active category must not repeat a title and introduction above the fields');
    await nav('目标与动机');await page.select('#agent-motivation-go2-companionship','high');
    assert(await page.$eval('.agent-preference__copy p',node=>node.textContent.includes('陪伴需要')),'Motivations explain their real effect');
    await nav('自主方式');await page.select('#agent-autonomy-go2-sharing','reserved');
    assert(await page.$eval('.agent-workspace__trait-effect',node=>node.textContent.includes('探索评估')),'Traits explain their real effect');
    await set('#agent-autonomy-go2','多留意空间变化，有实际发现再分享。');
    await page.waitForFunction(()=>__dirty);
    await nav('人格');await set('#agent-name-go2','小狗');
    await page.click('#switch-view');await page.click('#switch-view');await nav('自主方式');
    assert.equal(await page.$eval('#agent-autonomy-go2',node=>node.value),'多留意空间变化，有实际发现再分享。','View switches lost the draft');
    await page.evaluate(()=>__holdProfile=true);await save();await page.waitForFunction(()=>__busy);
    assert.equal(await page.$eval('#agent-autonomy-go2',node=>node.matches(':disabled')),true,'Saving must protect the submitted draft');
    await page.evaluate(()=>{__holdProfile=false;__releaseProfile();});await page.waitForFunction(()=>!__dirty&&!__busy);
    trace('saved archive');
    const profileSave=await page.evaluate(()=>__requests.find(row=>row.method==='PUT'&&row.url.endsWith('/personality')));
    assert.equal(profileSave.body.name,'小狗');assert.equal(profileSave.body.autonomy_prompt,'多留意空间变化，有实际发现再分享。');
    assert.equal(profileSave.body.motivations.companionship,'high');
    assert.equal(profileSave.body.autonomy_preferences.sharing,'reserved');
    assert.equal(profileSave.body.revision,1);assert(!('actor'in profileSave.body));
    await set('#agent-autonomy-go2','当前窗口尚未保存的自主指引。');
    await page.evaluate(()=>__profile.revision++);await save();
    await page.waitForFunction(()=>document.querySelector('.agent-workspace__footer [role="alert"]')?.textContent.includes('其他窗口更新'));
    assert.equal(await page.$eval('#agent-autonomy-go2',node=>node.value),'当前窗口尚未保存的自主指引。','An archive conflict lost the draft');
    expectedDialog=true;
    await page.evaluate(()=>[...document.querySelectorAll('.agent-workspace__footer button')].find(node=>node.textContent==='重新加载').click());
    await page.waitForFunction(()=>!__dirty);
    await nav('成长');await page.waitForSelector('.agent-growth-record');
    await page.click('#agent-section-go2-growth > .agent-workspace__check input');
    await page.click('#agent-section-go2-growth .agent-workspace__group .agent-workspace__check input');
    await save();await page.waitForFunction(()=>!__dirty);
    trace('saved growth settings');
    const growthSave=await page.evaluate(()=>__requests.filter(row=>row.method==='PUT'&&row.url.endsWith('/personality')).at(-1));
    assert.deepEqual(growthSave.body.growth,{enabled:false,locked_traits:['curiosity']});
    await nav('记忆');await page.waitForSelector('.agent-memory-entry');
    assert.equal(await page.$eval('.agent-workspace',node=>Boolean(node.querySelector('.agent-workspace__footer')?.getClientRects().length)),false,'Memory must not offer the profile save action');
    assert.equal(await page.$eval('.agent-memory-entry details',node=>node.open),false,'Provenance is shown on demand');
    await page.click('.agent-memory-entry summary');assert(await page.$eval('.agent-memory-entry details',node=>node.textContent.includes('请记住')));
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-entry button')].find(node=>node.textContent==='编辑').click());
    assert.equal(await page.$eval('.agent-memory-editor',node=>Boolean(node.closest('.agent-memory-entry'))),true,'Memory corrections belong inside their original entry');
    await set('#agent-memory-content-go2','用户现在喜欢简短而热情的问候。');
    await page.waitForFunction(()=>__dirty);
    await nav('自主方式');await nav('记忆');
    assert.equal(await page.$eval('#agent-memory-content-go2',node=>node.value),'用户现在喜欢简短而热情的问候。');
    await page.evaluate(()=>__failMemory=true);await page.click('.agent-memory-editor button[type="submit"]');
    await page.waitForFunction(()=>document.querySelector('.agent-memory-panel [role="alert"]')?.textContent.includes('其他位置更新'));
    assert.equal(await page.$eval('.agent-memory-editor button[type="submit"]',node=>node.disabled),true);
    assert.equal(await page.$eval('#agent-memory-content-go2',node=>node.value),'用户现在喜欢简短而热情的问候。','A conflict lost the memory correction');
    await page.evaluate(()=>{__failMemory=false;__memory.revision++;});
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-panel button')].find(node=>node.textContent==='刷新记录').click());
    await page.waitForFunction(()=>!document.querySelector('.agent-memory-editor button[type="submit"]').disabled);
    trace('refreshed conflicted memory');
    await page.evaluate(()=>__holdMemory=true);await page.click('.agent-memory-editor button[type="submit"]');await page.waitForFunction(()=>__busy);
    await page.evaluate(()=>{__holdMemory=false;__releaseMemory();});await page.waitForFunction(()=>!__dirty&&!__busy);
    trace('corrected memory');
    assert.equal(await page.evaluate(()=>__memory.entries[0].content),'用户现在喜欢简短而热情的问候。');
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-panel button')].find(node=>node.textContent==='新增记忆').click());
    await set('#agent-memory-content-go2','用户把窗边称为阅读角。');await page.select('#agent-memory-kind-go2','fact');await page.click('.agent-memory-editor button[type="submit"]');
    await page.waitForFunction(()=>__memory.entries.length===2);
    const filter=label=>page.$$eval('[aria-label="记忆筛选"] button',(nodes,label)=>nodes.find(node=>node.textContent.trim()===label).click(),label);
    await filter('偏好');assert.equal(await page.$$eval('.agent-memory-entry',nodes=>nodes.filter(node=>node.getClientRects().length).length),1);
    await filter('事实');assert.equal(await page.$$eval('.agent-memory-entry',nodes=>nodes.filter(node=>node.getClientRects().length).length),1);
    await filter('全部');assert.equal(await page.$$eval('.agent-memory-entry',nodes=>nodes.filter(node=>node.getClientRects().length).length),2);
    expectedDialog=true;
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-entry button')].find(node=>node.textContent==='撤回').click());
    await page.waitForFunction(()=>__memory.entries.length===1);
    trace('created and retracted memory');
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-panel button')].find(node=>node.textContent==='新增记忆').click());
    await page.select('#agent-memory-topic-go2','relationship');
    await set('#agent-memory-content-go2','小明喜欢先打招呼，再邀请一起玩。');
    assert(await page.$eval('.agent-memory-editor button[type="submit"]',node=>node.disabled),'Relationship memories require a subject');
    await page.select('#agent-memory-subject-go2','person:person-a');
    await page.click('.agent-memory-editor button[type="submit"]');await page.waitForFunction(()=>__memory.entries.length===2);
    const relationshipSave=await page.evaluate(()=>__requests.filter(row=>row.method==='POST'&&row.url.endsWith('/memory')).at(-1));
    assert.equal(relationshipSave.body.topic,'relationship');assert.deepEqual(relationshipSave.body.subject,{type:'person',id:'person-a',label:'小明'});
    await page.$$eval('[aria-label="记忆归属"] button',nodes=>nodes.find(node=>node.textContent==='关系').click());
    assert.equal(await page.$$eval('.agent-memory-entry',nodes=>nodes.length),1,'Relationship filter must not include general facts');
    assert(await page.$eval('.agent-memory-entry__association',node=>node.textContent.includes('小明')));
    assert(await page.$eval('.agent-memory-panel .agent-workspace__group',node=>node.textContent.includes('近期互动经历')));
    await subnav('经历');await page.waitForSelector('.agent-experience-panel');
    await nav('环境认知');await page.waitForSelector('.agent-place-entry');
    await page.waitForSelector('.agent-cognition-entry');
    assert.equal(await page.$$eval('.agent-cognition-values dd',nodes=>nodes.map(node=>node.textContent).join(',')),'BRIGHT','Stale observations must not expose stale values as current facts');
    await page.evaluate(()=>[...document.querySelectorAll('.agent-cognition-panel button')].find(node=>node.textContent==='管理环境知识').click());
    await page.waitForSelector('.agent-memory-panel',{visible:true});
    assert(await page.$eval('[aria-label="记忆归属"] button[aria-pressed="true"]',node=>node.textContent==='环境知识'));
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-panel button')].find(node=>node.textContent==='新增记忆').click());
    assert.equal(await page.$eval('#agent-memory-topic-go2',node=>node.value),'environment');
    await page.select('#agent-memory-subject-go2','area:reading-area');
    await set('#agent-memory-content-go2','阅读区在窗边，桌面用于看书。');
    await page.click('.agent-memory-editor button[type="submit"]');await page.waitForFunction(()=>__memory.entries.length===3);
    await nav('环境认知');await page.waitForFunction(()=>document.querySelector('.agent-cognition-panel').textContent.includes('阅读区在窗边'));
    await page.evaluate(()=>[...document.querySelectorAll('.agent-cognition-panel button')].find(node=>node.textContent==='管理环境知识').click());
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-panel button')].find(node=>node.textContent==='新增记忆').click());
    await page.click('.agent-memory-subject-editor summary');
    await page.select('#agent-memory-subject-type-go2','object');
    await set('#agent-memory-subject-id-go2','  窗边书桌  ');
    await set('#agent-memory-content-go2','窗边书桌用于阅读。');
    await page.click('.agent-memory-editor button[type="submit"]');await page.waitForFunction(()=>__memory.entries.length===4);
    const objectSave=await page.evaluate(()=>__requests.filter(row=>row.method==='POST'&&row.url.endsWith('/memory')).at(-1));
    assert.deepEqual(objectSave.body.subject,{type:'object',id:'窗边书桌'},'An optional empty subject label is omitted and the stable ID is trimmed');
    await page.evaluate(()=>[...document.querySelectorAll('.agent-memory-panel button')].find(node=>node.textContent==='新增记忆').click());
    await page.waitForFunction(()=>[...document.querySelectorAll('#agent-memory-subject-go2 option')].some(node=>node.value==='object:窗边书桌'));
    await page.select('#agent-memory-subject-go2','object:窗边书桌');
    assert.equal(await page.$eval('#agent-memory-subject-go2',node=>node.value),'object:窗边书桌','A newly saved environment object is immediately reusable');
    await page.click('.agent-memory-editor .btn:not([type="submit"])');
    await nav('环境认知');await page.waitForFunction(()=>document.querySelector('.agent-cognition-panel').textContent.includes('窗边书桌用于阅读'));
    assert(await page.$eval('.agent-place-entry small',node=>node.textContent.includes('朝向 —')),'Unknown heading became a fabricated zero');
    assert.equal(await page.evaluate(()=>__commands.length),0,'Reading memories or places dispatched a command');
    await set('#agent-place-name','阅读角');await page.evaluate(()=>__holdPlace=true);await page.click('.agent-place-form button[type="submit"]');
    await page.waitForFunction(()=>__busy);await page.evaluate(()=>{__holdPlace=false;__releasePlace();});
    await page.waitForFunction(()=>__places.length===2);
    assert.deepEqual(await page.evaluate(()=>__commands[0]),{unit:'go2',action:'tag_location',params:{name:'阅读角'}});

    for(const [width,height] of [[1440,900],[1024,768],[390,844],[320,568],[768,450]]){
      await page.setViewport({width,height});
      for(const label of ['自主方式','目标与动机','人格','记忆','环境认知','成长']){
        await nav(label);
        const geometry=await page.$eval('.agent-workspace',node=>{
          const main=node.querySelector('.agent-workspace__main'),content=node.querySelector('.agent-workspace__content'),footer=node.querySelector('.agent-workspace__footer');
          const rect=node.getBoundingClientRect(),end=footer?.getBoundingClientRect();
          return {page:document.documentElement.scrollWidth,viewport:innerWidth,scroll:node.scrollWidth,width:node.clientWidth,
            mainScroll:main.scrollWidth,mainWidth:main.clientWidth,contentWidth:content.clientWidth,contentScroll:content.scrollWidth,
            bottom:rect.bottom,footerVisible:Boolean(footer?.getClientRects().length),footerBottom:end?.bottom,footerTop:end?.top,height:innerHeight};
        });
        assert(geometry.page<=geometry.viewport,`${label} page overflow at ${width}`);
        assert(geometry.scroll<=geometry.width,`${label} root overflow at ${width}`);
        assert(geometry.mainScroll<=geometry.mainWidth,`${label} main overflow at ${width}`);
        assert(geometry.contentScroll<=geometry.contentWidth,`${label} content overflow at ${width}`);
        if(geometry.footerVisible)assert(geometry.footerBottom<=geometry.height+1 && geometry.footerTop>=0,`${label} save actions left the viewport at ${width}`);
      }
      if(process.env.SCREENSHOT_DIR && [1440,390,320].includes(width)){
        fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await nav('目标与动机');await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`agent-workspace-${width}.png`)});
      }
    }
    const count=await page.evaluate(()=>__requests.length);await page.evaluate(()=>__viewer());
    await page.waitForSelector('.agent-workspace--restricted');
    assert.equal(await page.evaluate(()=>__requests.length),count,'A visitor requested protected configuration');
    await page.evaluate(()=>{__profile.growth_supported=false;__admin();});await page.waitForSelector('#agent-name-go2',{visible:true});
    assert.equal(await page.$$eval('.agent-workspace__nav button',nodes=>nodes.some(node=>node.textContent.includes('成长'))),false,
      'Unsupported growth controls must not appear');
    const writesBeforeRoles=await page.evaluate(()=>__requests.filter(row=>row.method).length),commandsBeforeRoles=await page.evaluate(()=>__commands.length);
    for(const agentId of ['cloud_orchestrator','esp32_desk_led','go2']){
      await page.evaluate(id=>__selectAgent(id),agentId);await page.waitForSelector('#agent-name-'+agentId,{visible:true});
      for(const width of [1440,390]){
        await page.setViewport({width,height:844});await nav('自主方式');
        const selector='#agent-autonomy-'+agentId;
        await set(selector,'先观察再分享。');
        await page.waitForFunction(selector=>document.querySelector(selector).getBoundingClientRect().height<=136,{},selector);
        const shortHeight=await page.$eval(selector,node=>node.getBoundingClientRect().height);
        const longText=Array.from({length:45},(_,index)=>'第'+index+'条具体自主指引。').join('\n');
        await set(selector,longText);
        await page.waitForFunction((selector,shortHeight)=>document.querySelector(selector).getBoundingClientRect().height>shortHeight,{},selector,shortHeight);
        const longGeometry=await page.$eval(selector,node=>({height:node.getBoundingClientRect().height,value:node.value,scroll:node.scrollHeight,client:node.clientHeight,font:parseFloat(getComputedStyle(node).fontSize)}));
        assert(longGeometry.height<=360,agentId+' long text must have a bounded editor height');
        assert(longGeometry.scroll>longGeometry.client,agentId+' long text stays scrollable');
        assert.equal(longGeometry.value,longText,'Resizing must preserve the complete instruction');
        assert.equal(longGeometry.font,width>=1024?14:16,'Input typography follows compact desktop and touch roles');
        await set(selector,'先观察再分享。');
        await page.waitForFunction(selector=>document.querySelector(selector).getBoundingClientRect().height<=136,{},selector);
        await nav('环境认知');
        assert.equal(await page.$$eval('.agent-places-panel',nodes=>nodes.some(node=>node.getClientRects().length)),agentId==='go2');
        await nav('自主方式');
        if(process.env.SCREENSHOT_DIR){
          fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`compact-${agentId}-${width}.png`)});
        }
      }
      await nav('记忆');await page.waitForSelector('.agent-memory-panel');
      assert.equal(await page.$eval('.agent-workspace',node=>Boolean(node.querySelector('.agent-workspace__footer')?.getClientRects().length)),false);
      assert.equal(await page.$$eval('[aria-label="记忆分类"]',nodes=>nodes.filter(node=>node.getClientRects().length).length),agentId==='cloud_orchestrator'?0:1,
        'Only agents with experiences need a memory sub-navigation');
    }
    assert.equal(await page.evaluate(()=>__requests.filter(row=>row.method).length),writesBeforeRoles,'Role browsing and resizing must not save drafts automatically');
    assert.equal(await page.evaluate(()=>__commands.length),commandsBeforeRoles,'Role browsing and resizing must not operate a device');
    await page.evaluate(()=>{
      window.__holdCognition=true;
      function CognitionHarness(){
        const [revision,setRevision]=React.useState(0);window.__advanceCognition=()=>setRevision(value=>value+1);
        return React.createElement(AgentCognitionPanel,{agentId:'go2',active:true,refreshKey:revision,onEditKnowledge:()=>{}});
      }
      __agentRoot.render(React.createElement(CognitionHarness));
    });
    await page.waitForFunction(()=>typeof __releaseCognition==='function');
    await page.evaluate(()=>{
      __memory.entries=__memory.entries.map(entry=>entry.topic==='environment'?{...entry,content:'并发更新后的环境知识。'}:entry);
      __advanceCognition();__holdCognition=false;__releaseCognition();
    });
    await page.waitForFunction(()=>document.querySelector('.agent-cognition-panel')?.textContent.includes('并发更新后的环境知识。'));
    const cognitionReads=await page.evaluate(()=>__requests.filter(row=>row.url.endsWith('/cognition')).length);
    await page.evaluate(()=>{__failCognition=true;__advanceCognition();});
    await page.waitForSelector('.agent-cognition-panel [role="alert"]');
    await new Promise(resolve=>setTimeout(resolve,80));
    assert.equal(await page.evaluate(()=>__requests.filter(row=>row.url.endsWith('/cognition')).length),cognitionReads+1,'A failed cognition request must not retry indefinitely');
    assert.deepEqual(errors,[]);
    console.log('PASS: role-specific settings, motivation/autonomy saves, trait effects, relation/environment memory, sources/conflicts/retraction, cognition freshness and concurrent refresh, existing Go2 growth/places, visitor boundary and responsive layouts; fixtures only.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
