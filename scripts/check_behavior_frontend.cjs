/* Device workspace integration with real React components and simulated APIs.
 * No model or device is contacted. Run from the repository root; NODE_PATH must
 * expose puppeteer/sucrase. Set SSM_CHECK_REACT / SSM_CHECK_REACT_DOM to local
 * React 18 UMD files; optionally SSM_CHECK_FONT and SCREENSHOT_DIR.
 */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {transform} = require('sucrase');
const puppeteer = require('puppeteer');
const fixture = process.env.SSM_CHECK_FIXTURE ? JSON.parse(fs.readFileSync(process.env.SSM_CHECK_FIXTURE,'utf8')) : JSON.parse(execFileSync('uv',['run','python','-c',`
import json
from cloud.go2.card import _build_go2_card
from cloud.cards.builder import build_card_from_manifest
from cloud.agents.common.training.catalog import catalog_for
from edge.lamp_contract import FSM_VERSION
dog = _build_go2_card()
lamp = build_card_from_manifest({'unit_id':'esp32_desk_led','name':'ws2812_ring','firmware_ver':'0.3.0',
    'agent_type':'actuator','fsm_version':FSM_VERSION,
    'capabilities':[{'action':'SET_STEADY'},{'action':'TURN_OFF'},{'action':'BLINK'}]})
print(json.dumps({key:{'card':card,'catalog':catalog_for(card)} for key,card in [('go2',dog),('lamp',lamp)]}))
`],{encoding:'utf8',env:{...process.env,UV_CACHE_DIR:process.env.UV_CACHE_DIR || '/tmp/ssm-uv-cache'}}));
const compile = file => transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code;
const html = fs.readFileSync('app/index.html','utf8');

(async()=>{
  const verbose=message=>{if(process.env.SSM_CHECK_VERBOSE)console.log(message);};
  const browser = await puppeteer.launch({headless:true,pipe:true,timeout:15000,protocolTimeout:30000,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  verbose('Browser launched');
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(30000);
    const stateBoundaryPoint=(id,side,ratio=.5)=>page.$eval(`[data-behavior-node="${id}"]`,(node,{side,ratio})=>{
      const r=node.getBoundingClientRect();
      return {x:side==='left'?r.left+1:side==='right'?r.right-1:r.left+r.width*ratio,
        y:side==='top'?r.top+1:side==='bottom'?r.bottom-1:r.top+r.height*ratio};
    },{side,ratio});
    const clickStateBoundary=async(id,side,ratio)=>{const p=await stateBoundaryPoint(id,side,ratio);await page.mouse.click(p.x,p.y);};
    const openBaseAction=async(key,action,source)=>{
      const id=await page.evaluate(({key,action,source})=>{
        const {card,catalog}=__fixtures[key],graph=BehaviorDraft.baseGraph(card,catalog);
        return graph.edges.find(edge=>edge.alternatives?.some(choice=>choice.controlTransition.action===action && choice.controlSpec.src===source)).id;
      },{key,action,source});
      await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
      await page.waitForSelector(`[data-behavior-focus-edge="${id}"]`,{visible:true});
      return `[data-behavior-focus-edge="${id}"]`;
    };
    const errors=[];
    page.on('pageerror',error=>{errors.push(error.message);console.error('Workspace:',error.message);});
    page.on('console',message=>{if(process.env.SSM_CHECK_VERBOSE && message.type()==='warning')console.log(message.text());if(message.type()==='error' && !message.text().startsWith('Failed to load resource:'))console.error('Browser:',message.text());});
    await page.setRequestInterception(true);
    page.on('request',request=>{
      if(request.url().startsWith('data:')) return request.continue();
      if(request.isNavigationRequest()) return request.respond({status:200,contentType:'text/html',
        body:'<html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body><div id="root"></div></body></html>'});
      // Media is deliberately disconnected in these editor/layout checks.
      return request.respond({status:503,body:''});
    });
    await page.goto('http://localhost/',{waitUntil:'domcontentloaded',timeout:30000});
    verbose('Mock document loaded');
    for(const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]) {
      assert(file,'Set SSM_CHECK_REACT and SSM_CHECK_REACT_DOM to local React 18 UMD files');
      await page.addScriptTag({path:file});
    }
    verbose('React loaded');
    for(const match of html.matchAll(/<link[^>]+href="(styles\/[^\"]+\.css)"/g))
      await page.addStyleTag({path:'app/'+match[1]});
    verbose('Product styles loaded');
    await page.addStyleTag({content:'*{box-sizing:border-box;margin:0}html,body,#root{height:100%;overflow:hidden}'});
    if(process.env.SSM_CHECK_FONT) {
      await page.evaluate(async data=>{const font=new FontFace('WorkspaceCJK',`url(data:font/otf;base64,${data})`);
        await font.load();document.fonts.add(font);},fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:WorkspaceCJK,system-ui,sans-serif}'});
    }
    verbose('Font ready');
    await page.evaluate(()=>{
      window.__sources=[];
      window.EventSource=class {constructor(url){this.url=url;__sources.push(this);}
        addEventListener(){} close(){this.closed=true;}};
    });
    for(const match of html.matchAll(/<script[^>]+src="((?:src|vendor)\/[^\"]+)"/g)) {
      if(['src/app.jsx','src/boot.js'].includes(match[1])) continue;
      await page.addScriptTag(match[1].endsWith('.jsx')?{content:compile('app/'+match[1])}:{path:'app/'+match[1]});
      verbose('Loaded '+match[1]);
    }
    verbose('Product scripts loaded');
    if(process.env.SSM_CHECK_VERBOSE)await page.evaluate(()=>{
      const route=behaviorBoardLayout;
      behaviorBoardLayout=(...args)=>{
        const start=performance.now(),result=route(...args),elapsed=performance.now()-start;
        if(elapsed>100)console.warn('Routing '+Math.round(elapsed)+'ms '+args[0].kind+' nodes='+args[0].nodes.length+' edges='+args[0].edges.length);
        return result;
      };
    });
    await page.evaluate(fixture=>{
      window.__layoutRuns=0;
      const autoLayout=behaviorBoardAutoLayout;
      behaviorBoardAutoLayout=(...args)=>{
        window.__layoutRuns++;const delayed=window.__delayLayout;window.__delayLayout=false;
        const result=autoLayout(...args);
        return delayed?result.then(value=>new Promise(resolve=>{window.__releaseLayout=()=>resolve(value);})):result;
      };
      window.__fixtures=fixture;window.__writes=[];window.__proposals=[];window.__records=[];
      window.__state={epoch:'editor-test',revision:1,connected:true,connection_state:'online',
        activity_state:'active',life_state:'idle',body_state:'standing',body_confirmation:'observed',body_telemetry_fresh:true,
        available_actions:['StandUp','StandDown','Sit','RiseSit','Hello','Stretch','Dance1','Dance2','Move','EnterMoveControl','StopMove'],
        available_manual_actions:['StandUp','StandDown','Sit','RiseSit','Hello','Stretch','Dance1','Dance2'],
        available_life_actions:['request_rest','start_explore'],control_mode:'normal',ts:Date.now()/1000};
      window.__key='go2';
      apiClient.eventsConnected=true;apiClient.devicesSynced=true;
      window.__emit=detail=>apiClient.dispatchEvent(new CustomEvent('server-event',{detail}));
      window.__preview=(definition,source_kind='visual_edit',source_run_id=null,body={})=>{
        const item={proposal_id:'proposal_'+(__proposals.length+1),unit_id:__fixtures[__key].card.unit_id,
          teaching_id:body.teaching_id || 'behavior_'+(__proposals.length+1),operation:body.operation || 'create',
          expected_revision:body.expected_revision || 0,capability_hash:__fixtures[__key].catalog.hash,
          source_kind,source_run_id,source_text:source_kind==='visual_edit'?'白板编辑':'看到主人先打招呼再跳舞',
          created_at:Date.now()/1000,confirmation_allowed:true,transition_ids:[...new Set(definition.steps.flatMap(s=>s.transition_ids))],
          after:{definition,...(body.layout?{layout:structuredClone(body.layout)}:{}),name:body.name || '有序回应',revision:1,desired_status:'enabled',loaded_revision:null,load_status:'awaiting_load'}};
        item.after.teaching_id=item.teaching_id;item.after.capability_hash=item.capability_hash;
        __proposals.push(item);return structuredClone(item);
      };
      apiClient.request=async(url,options={})=>{
        if(options.method && options.method!=='GET') __writes.push({url,body:structuredClone(options.body)});
        if(url==='/api/training/board/proposals') return __preview(options.body.definition,'visual_edit',null,options.body);
        if(url==='/api/training/board/save') {
          window.__savedRequests ||= {};
          if(__savedRequests[options.body.save_id])return structuredClone(__savedRequests[options.body.save_id]);
          if(window.__holdSave)await new Promise(resolve=>{window.__releaseSave=()=>{window.__holdSave=false;resolve();};});
          const body=options.body,current=__records.find(row=>row.teaching_id===body.teaching_id);
          if(body.operation==='update' && current?.revision!==body.expected_revision)throw Object.assign(new Error('revision_conflict'),{status:409});
          const record={...current,unit_id:body.unit_id,teaching_id:body.teaching_id || 'saved_'+(Object.keys(__savedRequests).length+1),
            name:body.name,definition:structuredClone(body.definition),layout:structuredClone(body.layout),capability_hash:body.capability_hash,
            revision:body.expected_revision+1,desired_status:current?.desired_status || 'enabled',loaded_revision:null,load_status:'awaiting_load',updated_at:Date.now()/1000};
          if(body.connections)record.board={layout:structuredClone(body.layout),edges:body.connections.map((row,index)=>({
            ...structuredClone(row),teaching_id:index===0?record.teaching_id:row.teaching_id || record.teaching_id+'_edge_'+index,
            revision:index===0?record.revision:(row.expected_revision || 0)+1}))};
          __records=[...__records.filter(row=>row.teaching_id!==record.teaching_id),record];
          __savedRequests[body.save_id]=structuredClone(record);
          if(window.__loseSave){window.__loseSave=false;throw new Error('模拟保存回执丢失');}
          return structuredClone(record);
        }
        if(url.startsWith('/api/training/') && url.endsWith('/enabled') && options.method==='PUT') {
          const record=__records.find(item=>url.includes('/'+item.teaching_id+'/'));
          if(!record || record.revision!==options.body.expected_revision)throw new Error('revision_conflict');
          Object.assign(record,{revision:record.revision+1,desired_status:options.body.enabled?'enabled':'disabled',
            loaded_revision:null,load_status:'awaiting_load'});
          return structuredClone(record);
        }
        if(url.startsWith('/api/training/') && options.method==='DELETE') {
          if(window.__deleteFailure)throw new Error('模拟删除失败');
          const id=decodeURIComponent(url.split('/').at(-1));
          const record=__records.find(item=>item.teaching_id===id);
          if(!record || record.revision!==options.body.expected_revision)throw new Error('revision_conflict');
          Object.assign(record,{revision:record.revision+1,desired_status:'removed'});
          return structuredClone(record);
        }
        if(url.startsWith('/api/training/proposals/') && url.endsWith('/confirm')) {
          const proposal=__proposals.find(p=>url.includes('/'+p.proposal_id+'/'));
          proposal.confirmed=true;
          const record={...structuredClone(proposal.after),unit_id:proposal.unit_id,
            revision:proposal.expected_revision+1,teaching_id:proposal.teaching_id};
          __records=[record];return record;
        }
        if(url.startsWith('/api/training/proposals/')) return structuredClone(__proposals.find(p=>url.endsWith('/'+p.proposal_id)) || {});
        if(url.startsWith('/api/training/proposals')) return {proposals:structuredClone(__proposals)};
        if(url.endsWith('/training')) return {unit_id:__fixtures[__key].card.unit_id,
          catalog:structuredClone(__fixtures[__key].catalog),records:structuredClone(__records),edge_annotations:[]};
        if(url.startsWith('/api/commands/')) {
          if(options.body.action==='chat' && window.__nextDefinition) {
            const run=options.body.params.task_id || options.body.params.run_id;
            __preview(__nextDefinition,'conversation',run);window.__nextDefinition=null;
            __emit({type:'training.proposed',unit_id:__fixtures[__key].card.unit_id,proposal_id:__proposals.at(-1).proposal_id});
          }
          return {result:{result:'ok',run_id:options.body.request_id,reply:'本次请求已处理。'}};
        }
        return {};
      };
      window.__root=ReactDOM.createRoot(document.getElementById('root'));
      window.__render=(key='go2')=>{
        __key=key;
        const card={...__fixtures[key].card,_online:true};
        __root.render(React.createElement(FsmDevicePage,{key,unitId:card.unit_id,device:card,
          liveState:{state:key==='go2'?__state:(window.__lampState || {ism:'OFF',ts:Date.now()/1000})},actor:'admin',sessionId:'workspace-test',onBack(){}}));
      };
      __render();
      window.__heartbeat=setInterval(()=>{
        if(__key!=='go2')return;
        __state.revision++;__state.ts=Date.now()/1000;
        for(const source of __sources)if(!source.closed&&source.url.includes('connection/stream')) {
          if(!source.__opened){source.__opened=true;source.onopen?.();}
          source.onmessage?.({data:JSON.stringify(__state)});
        }
      },500);
    },fixture);
    verbose('Workspace rendered');
    // Assertions are intentionally user-facing; selectors below are the shared
    // editor's public test hooks rather than implementation-specific SVG paths.
    await page.waitForSelector('.behavior-workspace');
    await page.waitForFunction(()=>window.__sources.some(source=>source.url.includes('connection/stream')));
    await page.evaluate(()=>{for(const source of __sources){source.onopen?.();source.onmessage?.({data:JSON.stringify(__state)});}});
    await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length>=3);
    await page.waitForSelector('.behavior-shelf [data-behavior-capability]');
    await page.waitForSelector('.teaching-library');
    await page.waitForFunction(()=>__layoutRuns>0 && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
    assert.deepEqual(await page.$$eval('.behavior-tabs [role="tab"]',nodes=>nodes.map(node=>node.textContent.trim())),['状态','事件','动作','技能']);
    assert.equal(await page.$eval('.behavior-board__heading > span:first-child',node=>node.textContent),'基础状态机');
    assert.equal(await page.$('.behavior-board__context,[aria-label="撤销修改"]'),null);
    assert.equal(await page.evaluate(()=>__writes.length),0,'Entering the editor must not dispatch or save anything');
    assert.equal(await page.$('.behavior-transition--observation,[data-behavior-observation]'),null,
      'Device feedback must not appear as an authoring card');
    assert.equal(await page.$('.behavior-optional'),null,'All editable parameters are directly visible');
    assert.equal(await page.$eval('.teaching-library__toggle',node=>node.getAttribute('aria-expanded')),'false');
    assert.equal(await page.$('.device-overview__stop'),null,'The retired custom stop button is absent');
    assert.equal(await page.$$eval('[data-direct-control]',nodes=>nodes.some(node=>node.textContent.includes('紧急制停'))),false,
      'Safety commands must not enter the board action groups');
    console.log('PASS: real product loader, no feedback cards or collapsed parameters, no custom stop and no entry side effects.');
    if(process.argv.includes('--chat-context')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>__render('lamp'));
      await page.waitForFunction(()=>__key==='lamp' && document.querySelectorAll('[data-behavior-node]').length===3);
      const send=async text=>{
        await page.type('[aria-label="聊天消息"]',text);await page.keyboard.press('Enter');
        await page.waitForFunction(text=>__writes.some(row=>row.body?.params?.message===text),{},text);
        await page.waitForFunction(()=>document.querySelector('.chat-panel').getAttribute('aria-busy')==='false');
        return page.evaluate(text=>__writes.find(row=>row.body?.params?.message===text).body.params,text);
      };
      const id=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog).edges
        .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action==='SET_STEADY')).id);
      await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
      await page.waitForSelector(`[data-behavior-focus-edge="${id}"]`);
      await page.keyboard.press('Escape');
      const fresh=await send('以后狗打招呼就闪烁');
      assert.equal(fresh.selection,undefined,'Viewing a steady control cannot restrict a new blink teaching');
      assert.equal(fresh.behavior_draft,undefined,'Unedited controls are not teaching drafts');
      const blink=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog).edges
        .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action==='BLINK')).id);
      await page.$eval(`[data-behavior-edge="${blink}"]`,node=>node.click());
      await page.waitForSelector(`[data-behavior-focus-edge="${blink}"]`);
      await page.select(`[data-behavior-focus-edge="${blink}"] [data-field="event"]`,'sensor.sound_detected');
      await page.keyboard.press('Escape');
      const edited=await send('将这个闪烁改成紫色');
      assert(edited.selection?.transition_id,'A real relationship edit retains its exact transition');
      assert.equal(edited.behavior_draft.definition.trigger.event_id,'sensor.sound_detected');
      assert.equal(edited.behavior_draft.definition.steps.length,1,'Independent base controls never become an action sequence');
      assert.equal(edited.behavior_draft.layout.edges.length,1,'Draft geometry contains only the edited relationship');
      assert.equal(await page.evaluate(()=>__writes.some(row=>row.body?.action && row.body.action!=='chat')),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: base control focus leaves new chat goals unrestricted; real base edits preserve exact definition and single-relationship layout.');
      return;
    }
    if(process.argv.includes('--visual-events')) {
      await page.click('[data-capability-tab="events"]');
      const seeing='.behavior-shelf [data-behavior-capability="group:vision"]';
      await page.waitForSelector(seeing);
      assert.equal(await page.$eval(`${seeing} .behavior-capability__label`,node=>node.textContent),'看到');
      assert.deepEqual(await page.$$eval(`${seeing} .behavior-material__variant option`,nodes=>nodes.map(node=>node.value)),
        ['vision.person_presence','vision.owner_recognized','vision.stranger_recognized','vision.target_presence']);
      assert.equal(await page.$$eval('.behavior-shelf .behavior-capability__label',nodes=>nodes.some(node=>/识别到|看到人脸/.test(node.textContent))),false);
      for(const id of ['vision.owner_recognized','vision.stranger_recognized']) {
        await page.select(`${seeing} .behavior-material__variant`,id);
        assert(await page.$(`${seeing} .icon-event`));
        assert.equal(await page.$(`${seeing} [data-field="recognized"],${seeing} [data-field="detected"]`),null);
      }
      await page.select(`${seeing} .behavior-material__variant`,'vision.target_presence');
      await page.type(`${seeing} [data-field="target"]`,'蓝色杯子');
      assert.equal(await page.$eval(`${seeing} [data-field="target"]`,node=>node.value),'蓝色杯子');
      await page.select(`${seeing} .behavior-material__variant`,'vision.person_presence');
      assert.equal(await page.$(`${seeing} [data-field="target"]`),null);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Target selection does not save or execute a behavior.');
      assert.deepEqual(errors,[]);
      console.log('PASS: one seeing event, four targets, shared event icon, object input, preserved evidence fields and no selection side effects.');
      return;
    }
    if(process.argv.includes('--lamp')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{__records=[];__proposals=[];__render('lamp');});
      await page.waitForFunction(()=>__key==='lamp' && document.querySelectorAll('[data-behavior-edge]').length===9 && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
      assert.deepEqual(await page.$$eval('[data-capability-tab="actions"]',rows=>rows.map(row=>row.textContent)),['动作']);
      assert.deepEqual(await page.evaluate(()=>{
        const graph=BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog);
        return [...new Set(graph.edges.flatMap(edge=>edge.alternatives.map(choice=>choice.label)))].sort();
      }),['关灯','常亮','闪烁'].sort());
      const steady=await openBaseAction('lamp','SET_STEADY','OFF');
      assert.equal(await page.$(`${steady} [data-field="r"],${steady} [data-field="g"],${steady} [data-field="b"]`),null);
      const swatch=`${steady} .behavior-color-swatch`;
      const box=await page.$eval(swatch,node=>{const r=node.getBoundingClientRect();return {width:r.width,height:r.height,radius:getComputedStyle(node).borderRadius};});
      assert.equal(box.width,box.height);assert(box.width<=24);assert.equal(box.radius,'2px');
      assert.equal(await page.$eval(swatch,node=>node.classList.contains('is-inherited')),true);
      await page.click(swatch);
      await page.waitForSelector('[data-behavior-color-panel]',{visible:true});
      assert.equal(await page.$('[data-behavior-color-panel] [data-field="r"], [data-behavior-color-panel] .device-led-controls__presets'),null);
      assert.equal(await page.$eval('[data-behavior-color-panel] output',node=>node.textContent),'沿用上次');
      const spectrum=await page.$eval('.behavior-color-panel__spectrum',node=>{const r=node.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height};});
      await page.mouse.move(spectrum.x+spectrum.width*.65,spectrum.y+spectrum.height*.8);
      await page.mouse.down();await page.mouse.move(spectrum.x+spectrum.width*.7,spectrum.y+spectrum.height*.9,{steps:4});await page.mouse.up();
      await page.$eval('[data-behavior-color-panel] input[type="range"]',node=>{
        const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
        setter.call(node,'180');node.dispatchEvent(new Event('input',{bubbles:true}));node.dispatchEvent(new Event('change',{bubbles:true}));
      });
      assert.equal(await page.$eval('[data-behavior-color-panel] output',node=>node.textContent),'71%');
      assert.equal(await page.$eval(`${steady} .behavior-execute`,node=>node.disabled),false);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'lamp-color-picker.png')});}
      await page.keyboard.press('Escape');
      assert.equal(await page.$('[data-behavior-color-panel]'),null,'Escape closes the picker without closing the transition.');
      assert.equal(await page.$eval(swatch,node=>document.activeElement===node),true);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Color editing cannot emit a command');
      await page.click(`${steady} .behavior-execute`);
      const chosen=await page.evaluate(()=>__writes.at(-1).body);
      assert.equal(chosen.action,'SET_STEADY');assert.equal(chosen.params.brightness,180);
      assert.deepEqual(Object.keys(chosen.params).sort(),['b','brightness','g','r']);
      assert(chosen.params.b>chosen.params.r && chosen.params.b>chosen.params.g,'The chosen blue hue reaches the canonical RGB payload.');
      await page.click(swatch);
      await page.click('.behavior-color-panel__inherit');
      await page.click('.behavior-color-panel__brightness .behavior-color-panel__inherit');
      await page.click('[aria-label="关闭调色板"]');
      assert.equal(await page.$eval(swatch,node=>node.classList.contains('is-inherited')),true);
      for(const value of ['OFF','ON','BLINKING']) {
        await page.evaluate(value=>{window.__lampState={ism:value,ts:Date.now()/1000};__render('lamp');},value);
        await page.waitForFunction(value=>{const graph=BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog),id=graph.nodes.find(node=>node.value===value).id;return document.querySelector(`[data-behavior-node="${id}"]`)?.classList.contains('is-live');},{},value);
        for(const action of ['SET_STEADY','TURN_OFF','BLINK']) {
          const selector=await openBaseAction('lamp',action,value);
          const before=await page.evaluate(()=>__writes.length);
          await page.waitForSelector(`${selector} .behavior-execute:not([disabled])`);
          await page.click(`${selector} .behavior-execute`);
          await page.waitForFunction(before=>__writes.length>before,{},before);
          assert.deepEqual(await page.evaluate(()=>__writes.at(-1).body),{action,params:action==='BLINK'?{count:0}:{}},'The UI sends only the three canonical physical actions');
          assert.equal(await page.$eval(selector,node=>node.dataset.controlSource),value,'An accepted command cannot invent the measured state');
        }
      }
      await page.setViewport({width:390,height:844});
      const mobile=await openBaseAction('lamp','SET_STEADY','BLINKING');
      await page.click(`${mobile} .behavior-color-swatch`);
      const panelFits=await page.$eval('[data-behavior-color-panel]',node=>{const r=node.getBoundingClientRect();return r.left>=0 && r.top>=0 && r.right<=innerWidth && r.bottom<=innerHeight;});
      assert(panelFits,'The picker remains inside the mobile viewport.');
      await page.tap('.behavior-color-panel__spectrum');
      await page.keyboard.press('ArrowRight');
      assert.equal(await page.$eval(`${mobile} .behavior-color-swatch`,node=>node.classList.contains('is-inherited')),false);
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'lamp-color-picker-mobile.png')});
      await page.click('[aria-label="关闭调色板"]');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'lamp-three-actions.png')});}
      assert.deepEqual(errors,[]);
      console.log('PASS: three canonical lamp actions across nine ordered state pairs, inherited steady values, schema validation and canonical physical dispatch.');
      return;
    }
    if(process.argv.includes('--library') || process.argv.includes('--library-chat-context')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{
        const catalog=__fixtures.go2.catalog;
        const up=catalog.transitions.filter(edge=>edge.trainable && edge.goal_eligible && edge.dst==='standing'
          && ['StandUp','RiseSit'].includes(edge.action));
        const hello=catalog.transitions.find(edge=>edge.action==='Hello');
        const definition={steps:[{transition_ids:up.map(edge=>edge.id),conditions:[],defaults:{},goal_state:'standing'},
          {transition_ids:[hello.id],conditions:[],defaults:{},goal_state:null}],
          origins:['user_delegated','agent_autonomous'],cooldown_s:null,situation:null,emotion:null,
          trigger:{event_id:'vision.person_presence',where:{detected:true}}};
        const record={teaching_id:'person_greeting',unit_id:'go2',name:'看到人站起来并打招呼',revision:1,
          capability_hash:catalog.hash,definition,desired_status:'enabled',loaded_revision:1,load_status:'loaded',
          created_at:1,updated_at:2};
        __records=[record,{...structuredClone(record),teaching_id:'paused_greeting',name:'夜间见面教导',desired_status:'disabled'}];
        __emit({type:'training.updated',unit_id:'go2'});
      });
      await page.waitForSelector('[data-teaching-library-item="paused_greeting"]');
      assert.equal(await page.$$eval('[data-teaching-library-item]',rows=>rows.length),2);
      assert.equal(await page.$eval('.teaching-library__toggle',node=>node.getAttribute('aria-expanded')),'false');
      const beforeExpand=await page.$eval('.behavior-board__world',node=>node.innerHTML);
      await page.click('[aria-label="展开教导导航"]');
      assert.equal(await page.$eval('.teaching-library__toggle',node=>node.getAttribute('aria-expanded')),'true');
      assert.equal(await page.$eval('.behavior-board__world',node=>node.innerHTML),beforeExpand,
        'Expanding navigation does not change the current graph');
      assert.equal(await page.$('.teaching-library input,.teaching-library select,.teaching-library__scrim'),null);
      const railText=await page.$eval('.teaching-library',node=>node.textContent);
      assert.doesNotMatch(railText,/等待加载|已加载|停用|启用|筛选|搜索|自动应用|v1/);
      await page.click('[aria-label="打开教导：夜间见面教导"]');
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      assert.ok(await page.$('.teaching-library'),'Navigation stays visible beside every teaching');
      assert.equal(await page.$eval('[data-behavior-edge]',node=>node.dataset.stepCount),'2');
      assert.equal(await page.$eval('[data-goal-state="standing"] [data-field="action"]',node=>node.selectedOptions[0].textContent),'站立',
        'A posture goal shows its target, not only one source-dependent preparation command');
      const nodePosition=await page.$eval('[data-behavior-node]',node=>{const r=node.getBoundingClientRect();return{x:r.left+r.width/2,y:r.top+r.height/2};});
      await page.mouse.move(nodePosition.x,nodePosition.y);await page.mouse.down();
      await page.mouse.move(nodePosition.x+15,nodePosition.y+12,{steps:4});await page.mouse.up();
      // Successive messages stay attached to the same opened teaching.
      for(const text of ['把招呼改成伸展','继续保留站起来这一步']) {
        await page.type('[aria-label="聊天消息"]',text);await page.keyboard.press('Enter');
        await page.waitForFunction(text=>__writes.some(write=>write.body?.params?.message===text),{},text);
        await page.waitForFunction(()=>!document.querySelector('[aria-label="聊天消息"]').disabled);
      }
      const chats=await page.evaluate(()=>__writes.filter(write=>write.body?.action==='chat').map(write=>write.body.params));
      assert.equal(chats.length,2);
      assert(chats.every(params=>params.selection?.teaching_id==='paused_greeting'));
      assert(chats.every(params=>params.behavior_draft?.layout?.nodes.length>0),
        'Node-only edits must remain part of the visual draft sent with chat');
      assert(chats.every(params=>params.behavior_draft.definition.steps[0].goal_state==='standing'),
        'Visual editing must retain the full source-dependent posture goal');
      if(process.argv.includes('--library-chat-context')) {
        assert.deepEqual(errors,[]);
        console.log('PASS: opened teaching stays scoped across successive chats; visual layout edits retain the full ordered definition and source-dependent posture goal.');
        return;
      }
      await page.focus('.behavior-board__canvas');await page.keyboard.down('Control');await page.keyboard.press('z');await page.keyboard.up('Control');
      await page.click('.teaching-library__new');
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===0);
      await page.click('[aria-label="打开教导：看到人站起来并打招呼"]');
      await page.waitForSelector('.teaching-navigation-confirm');
      await page.click('.teaching-navigation-confirm__actions button:first-child');
      assert.equal(await page.$$eval('[data-behavior-node]',nodes=>nodes.length),0,'Cancel switching preserves the current unsaved draft');
      await page.click('[aria-label="打开教导：看到人站起来并打招呼"]');
      await page.click('.teaching-navigation-confirm__actions button:last-child');
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      if(process.env.SCREENSHOT_DIR) {
        fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        for(const [label,width,height] of [['desktop',1440,1000],['mobile',390,844]]) {
          await page.setViewport({width,height});
          await page.click('[aria-label="适应完整状态机"]');
          await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
          const rail=await page.evaluate(()=>{
            const navigation=document.querySelector('.teaching-library').getBoundingClientRect(),board=document.querySelector('.behavior-board').getBoundingClientRect();
            const shelf=document.querySelector('.behavior-shelf').getBoundingClientRect(),row=document.querySelector('.behavior-board-region').getBoundingClientRect();
            return {top:navigation.top,bottom:navigation.bottom,width:navigation.width,boardTop:board.top,boardBottom:board.bottom,
              shelfWidth:shelf.width,rowWidth:row.width};
          });
          assert(Math.abs(rail.top-rail.boardTop)<1 && Math.abs(rail.bottom-rail.boardBottom)<1,'The narrow rail shares the whiteboard height');
          assert(rail.width<=140 && rail.width>=70,'Navigation remains narrow on desktop and mobile');
          assert(Math.abs(rail.shelfWidth-rail.rowWidth)<1,'The capability shelf keeps its full width');
          await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`teaching-${label}.png`)});
        }
      }
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior')),false,
        'Opening and switching state machines never dispatch physical actions');
      assert.deepEqual(errors,[]);
      await page.click('[aria-label="收起教导导航"]');
      assert.equal(await page.$eval('.teaching-library',node=>node.getBoundingClientRect().width),32);
      assert.equal(await page.$$eval('[data-behavior-edge]',nodes=>nodes.length),1,'Collapsing preserves the opened teaching');
      await page.click('.device-header__settings');
      await page.waitForSelector('.device-settings-panel');
      assert.doesNotMatch(await page.$eval('.device-settings-body',node=>node.textContent),/我的教导/,
        'Device settings must not duplicate the left teaching navigation');
      await page.keyboard.press('Escape');
      await page.click('[aria-label="展开教导导航"]');
      const swipe=async id=>{
        const point=await page.$eval(`[data-teaching-library-row="${id}"]`,node=>{
          const r=node.getBoundingClientRect();return{x:r.right-8,y:r.top+r.height/2};});
        await page.mouse.move(point.x,point.y);await page.mouse.down();
        await page.mouse.move(point.x-48,point.y+1,{steps:6});await page.mouse.up();
        await page.waitForSelector(`[data-teaching-library-row="${id}"].is-revealed`);
      };
      const opened=await page.$eval('.behavior-board__world',node=>node.innerHTML);
      await swipe('paused_greeting');
      assert.equal(await page.$eval('.behavior-board__world',node=>node.innerHTML),opened,'Swiping must not open the row');
      await page.evaluate(()=>{window.__deleteFailure=true;});
      await page.click('[data-teaching-delete="paused_greeting"]');
      await page.waitForSelector('.teaching-library__error');
      assert.ok(await page.$('[data-teaching-library-item="paused_greeting"]'),'An unconfirmed deletion retains the record');
      await page.evaluate(()=>{window.__deleteFailure=false;});
      await page.click('[data-teaching-delete="paused_greeting"]');
      await page.waitForFunction(()=>!document.querySelector('[data-teaching-library-item="paused_greeting"]'));
      assert.equal(await page.$eval('.behavior-board__world',node=>node.innerHTML),opened,'Deleting another record preserves the opened graph');
      const deletes=await page.evaluate(()=>__writes.filter(write=>write.options?.method==='DELETE' || write.url==='/api/training/paused_greeting'));
      assert.equal(deletes.length,2);
      assert(deletes.every(write=>write.body.expected_revision===1 && write.body.capability_hash===fixture.go2.catalog.hash),
        'Swipe removal retains exact revision and capability validation');
      const touch=await page.createCDPSession();
      await touch.send('Emulation.setTouchEmulationEnabled',{enabled:true,maxTouchPoints:1});
      const touchPoint=await page.$eval('[data-teaching-library-row="person_greeting"]',node=>{
        const r=node.getBoundingClientRect();return{x:r.right-8,y:r.top+r.height/2};});
      await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[touchPoint]});
      for(const dx of [12,26,42,48])await touch.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:touchPoint.x-dx,y:touchPoint.y}]});
      await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
      await page.waitForSelector('[data-teaching-library-row="person_greeting"].is-revealed');
      const currentNode=await page.$eval('[data-behavior-node]',node=>{const r=node.getBoundingClientRect();return{x:r.left+r.width/2,y:r.top+r.height/2};});
      await page.mouse.move(currentNode.x,currentNode.y);await page.mouse.down();
      await page.mouse.move(currentNode.x+10,currentNode.y+10,{steps:4});await page.mouse.up();
      await page.click('[data-teaching-delete="person_greeting"]');
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===4 && !document.querySelector('[data-teaching-library-item="person_greeting"]'));
      assert.equal(await page.$('.behavior-board__footer .behavior-text-button'),null,
        'Removing the opened teaching discards its unsaved copy rather than offering to restore it');
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior')),false);
      await touch.detach();
      assert.deepEqual(errors,[]);
      console.log('PASS: collapsed navigation, mouse/touch swipe removal with real receipts, failure retention, exact versions, current-selection cleanup and no settings duplication.');
      return;
    }
    if(process.argv.includes('--ports')) {
      await page.setViewport({width:1440,height:1000});
      await page.click('[aria-label="适应完整状态机"]');
      const relation=await page.evaluate(()=>{
        const graph=BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog);
        return graph.edges.find(edge=>edge.alternatives?.some(choice=>choice.controlTransition.action==='StandDown'));
      });
      const card=`[data-behavior-edge="${relation.id}"]`;
      await page.$eval(card,node=>node.click());
      const input=`${card} [data-port-role="input"]`,output=`${card} [data-port-role="output"]`;
      assert.equal(await page.$eval(input,node=>node.dataset.portSide),'right','Standing to lying enters the nearer right side');
      assert.equal(await page.$eval(output,node=>node.dataset.portSide),'left');
      const endpoints=await page.evaluate(id=>{
        const group=document.querySelector(`[data-behavior-connection="${id}"]`);
        return [...group.querySelectorAll('path')].map(path=>{
          const p=path.getPointAtLength(path.getTotalLength()),m=path.getScreenCTM(),q=new DOMPoint(p.x,p.y).matrixTransform(m);
          return {x:q.x,y:q.y,marker:path.getAttribute('marker-end')};
        });
      },relation.id);
      const inputPoint=await page.$eval(input,node=>{const r=node.getBoundingClientRect();return{x:r.left+r.width/2,y:r.top+r.height/2};});
      assert(Math.hypot(endpoints[0].x-inputPoint.x,endpoints[0].y-inputPoint.y)<2,'The input arrow ends on the physical right port');
      assert(endpoints.every(point=>point.marker?.startsWith('url(')),'Each segment retains its logical arrow direction');
      await page.click(input);
      await clickStateBoundary(relation.source,'top',.23);
      await page.waitForSelector(`${card}[data-behavior-draft="true"]`);
      assert.equal(await page.$eval(input,node=>node.dataset.portSide),'right','Reconnect keeps input role independent of the right side');
      assert.equal(await page.$eval(output,node=>node.dataset.portSide),'left');
      await page.select(`[data-behavior-edge="${relation.id}"] [data-field="event"]`,'group:vision');
      await page.click('.behavior-propose');
      await page.waitForSelector('.training-change--open');
      const saved=await page.evaluate(()=>__writes.find(write=>write.url==='/api/training/board/proposals').body.layout);
      assert.equal(saved.edges[0].sourcePort,'top');
      assert(Math.abs(saved.edges[0].sourceAnchor.x-.23)<.02,'A non-midpoint source attachment is saved at the chosen boundary location');
      assert.equal(saved.edges[0].sourceAnchor.y,0);
      assert.equal(saved.edges[0].inputSide,'right');assert.equal(saved.edges[0].outputSide,'left');
      await page.click('.training-change--open .btn--accent');
      await page.waitForFunction(()=>__records.length===1);
      await page.click('[aria-label="展开教导导航"]');
      const recordId=await page.evaluate(()=>__records[0].teaching_id);
      await page.waitForSelector(`[data-teaching-library-item="${recordId}"]`);
      await page.click(`[data-teaching-library-item="${recordId}"]`);
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      assert.equal(await page.$eval('[data-behavior-edge="behavior_main"] [data-port-role="input"]',node=>node.dataset.portSide),'right');
      assert.equal(await page.$eval('[data-behavior-edge="behavior_main"] [data-port-role="output"]',node=>node.dataset.portSide),'left');
      const restoredAnchor=await page.evaluate(()=>{
        const graph=BehaviorDraft.graphFromRecord(__fixtures.go2.card,__fixtures.go2.catalog,__records[0]);
        const edge=graph.edges[0],node=document.querySelector(`[data-behavior-node="${edge.source}"]`),r=node.getBoundingClientRect();
        const path=document.querySelector('[data-behavior-connection="behavior_main"] path'),p=path.getPointAtLength(0),m=path.getScreenCTM(),q=new DOMPoint(p.x,p.y).matrixTransform(m);
        return {anchor:edge.sourceAnchor,error:Math.hypot(q.x-(r.left+r.width*edge.sourceAnchor.x),q.y-(r.top+r.height*edge.sourceAnchor.y))};
      });
      assert.deepEqual(restoredAnchor.anchor,saved.edges[0].sourceAnchor,'Saved perimeter anchors reopen unchanged');
      assert(restoredAnchor.error<2,'The reopened route meets the saved perimeter location');
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.url.startsWith('/api/commands/'))),false,
        'Port reconnection, saving and reopening never dispatch a physical action');
      assert.deepEqual(errors,[]);
      console.log('PASS: right-input/left-output routing, directed arrows, role-based reconnection and saved/reopened event sides and arbitrary perimeter anchors.');
      return;
    }
    if(process.argv.includes('--connections')) {
      await page.setViewport({width:1440,height:1000});
      await page.click('[aria-label="展开教导导航"]');await page.click('[aria-label="新建教导"]');
      await page.waitForFunction(()=>!document.querySelector('[data-behavior-node]'));
      const row='[data-teaching-library-row="draft"]';
      const before=await page.$eval(`${row} .teaching-library__entry`,node=>node.getBoundingClientRect().toJSON());
      await page.click(`${row} .teaching-library__more`);
      const popup=await page.$eval('.teaching-library__menu',node=>node.getBoundingClientRect().toJSON());
      const frame=await page.$eval(row,node=>node.getBoundingClientRect().toJSON());
      assert(popup.left>=frame.right && popup.width<=112,'The compact menu floats to the right of its sidebar item');
      await page.click('.teaching-library__menu button:first-child');
      const input=await page.$eval('.teaching-library__rename',node=>node.getBoundingClientRect().toJSON());
      assert(Math.abs(input.left-before.left)<1 && Math.abs(input.top-before.top)<1 && Math.abs(input.width-before.width)<1,
        'Renaming replaces the existing name in place');
      assert.equal(await page.$(`${row} button[data-teaching-library-draft]`),null,'The old name is replaced instead of duplicated');
      await page.type('.teaching-library__rename','双向动作');await page.keyboard.press('Enter');
      await page.waitForFunction(()=>document.querySelector('.behavior-board__heading > span').textContent==='双向动作');
      await page.click('[data-capability-tab="states"]');
      const canvas=await page.$eval('.behavior-board__canvas',node=>{const r=node.getBoundingClientRect();return{x:r.left,y:r.top};});
      for(const [state,x,y] of [['standing',170,110],['sitting',500,210]]){
        await page.$eval(`[data-behavior-capability="body_state:${state}"]`,node=>node.click());
        await page.mouse.click(canvas.x+x,canvas.y+y);
      }
      const [standing,sitting]=await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>node.dataset.behaviorNode));
      const close=async()=>{await page.keyboard.press('Escape');await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));};
      const connect=async(from,to,label)=>{
        await page.$eval(`[data-behavior-node="${from}"] .behavior-state__content`,node=>node.click());
        await page.click(`[data-behavior-node="${from}"] .behavior-state__connect`);
        await page.click(`[data-behavior-node="${to}"] .behavior-state__content`);
        await page.waitForSelector('[data-behavior-focus-edge]',{visible:true});
        assert.equal(await page.$eval('[data-behavior-focus-edge] [data-field="action"]',node=>node.selectedOptions[0].textContent),label);
        assert.equal(await page.$('.behavior-port-preview,.behavior-notice--error'),null,'Finishing a connection leaves no ghost line or restriction');
        await close();
      };
      await connect(standing,sitting,'坐下');await connect(sitting,standing,'坐姿起身');
      assert.equal(await page.$$eval('[data-behavior-edge]',nodes=>nodes.length),2);
      await page.$eval(`[data-behavior-node="${sitting}"] .behavior-state__content`,node=>node.click());
      await page.click(`[data-behavior-node="${sitting}"] .behavior-state__connect`);
      await page.waitForSelector('.behavior-port-preview');
      await page.mouse.click(canvas.x+40,canvas.y+30);
      assert.equal(await page.$('.behavior-port-preview'),null,'Blank canvas cancels the connection');
      await page.mouse.move(canvas.x+50,canvas.y+60);
      assert.equal(await page.$('.behavior-port-preview'),null,'Moving after cancellation cannot restore the ghost line');
      await page.$eval(`[data-behavior-node="${sitting}"] .behavior-state__content`,node=>node.click());
      await page.click(`[data-behavior-node="${sitting}"] .behavior-state__connect`);
      await page.keyboard.press('Escape');
      assert.equal(await page.$('.behavior-port-preview'),null,'Escape cancels even while the connect button has keyboard focus');
      await page.$eval(`[data-behavior-node="${sitting}"] .behavior-state__content`,node=>node.click());
      await page.click(`[data-behavior-node="${sitting}"] .behavior-state__connect`);
      await page.click(`[data-behavior-node="${sitting}"] .behavior-state__content`);
      await page.waitForSelector('.behavior-notice--error');
      assert.equal(await page.$('.behavior-port-preview'),null,'A rejected unsupported device transition also clears the preview');
      await page.mouse.click(canvas.x+40,canvas.y+30);
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      const saved=await page.evaluate(()=>structuredClone(__records[0]));
      assert.equal(saved.board.edges.length,2,'Both directions are submitted and saved');
      assert.equal(await page.$$eval('[data-teaching-library-item]',nodes=>nodes.filter(node=>node.textContent.includes('双向动作')).length),1);
      await page.click('.teaching-library__base');
      await page.click(`[data-teaching-library-item="${saved.teaching_id}"]`);
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-edge]').length===2);
      const directions=await page.$$eval('[data-behavior-edge]',nodes=>nodes.map(node=>node.textContent));
      assert(directions.some(text=>text.includes('坐下')) && directions.some(text=>text.includes('坐姿起身')),'Reopening preserves both independent definitions');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'two-directions.png')});}
      const first=await page.$eval('[data-behavior-edge]',node=>node.dataset.behaviorEdge);
      await page.$eval(`[data-behavior-edge="${first}"]`,node=>node.click());
      await page.click('[data-behavior-focus-edge] .behavior-remove-event');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      assert.equal(await page.evaluate(()=>__records[0].board.edges.length),1,'Removing one direction updates the same saved board');
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.url.startsWith('/api/commands/'))),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: compact right-side menu, inline rename, both connection directions saved/reopened, independent edge removal, blank/Escape/error cancellation and no physical dispatch.');
      return;
    }
    if(process.argv.includes('--authoring')) {
      await page.setViewport({width:1440,height:1000});
      const closeEditor=async()=>{
        if(await page.$('.behavior-board__focus-layer'))await page.keyboard.press('Escape');
        await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      };
      const assertTools=async()=>{
        const frame=await page.evaluate(()=>{
          const canvas=document.querySelector('.behavior-board__canvas').getBoundingClientRect(),tools=document.querySelector('.behavior-board__tools').getBoundingClientRect();
          return {right:canvas.right-tools.right,bottom:canvas.bottom-tools.bottom};
        });
        assert(frame.right>=0 && frame.right<=16 && frame.bottom>=0 && frame.bottom<=16,'Canvas tools stay in the lower right');
      };
      await assertTools();
      assert.equal(await page.$('.behavior-board__footer,.behavior-name,.behavior-save'),null);
      await page.click('[aria-label="展开教导导航"]');
      await page.click('[aria-label="新建教导"]');
      await page.waitForFunction(()=>!document.querySelector('[data-behavior-node]'));
      await page.click('[data-capability-tab="states"]');
      const canvas=await page.$eval('.behavior-board__canvas',node=>{const r=node.getBoundingClientRect();return{x:r.left,y:r.top};});
      for(const [state,x,y] of [['standing',160,100],['sitting',470,200]]){
        await page.$eval(`[data-behavior-capability="body_state:${state}"]`,node=>node.click());
        await page.mouse.click(canvas.x+x,canvas.y+y);
      }
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===2);
      const [standing,sitting]=await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>node.dataset.behaviorNode));
      await page.$eval(`[data-behavior-node="${standing}"] .behavior-state__content`,node=>node.click());
      await page.click('[aria-label="从站立连线"]');
      await page.click(`[data-behavior-node="${sitting}"] .behavior-state__content`);
      await page.waitForSelector('[data-behavior-focus-edge]',{visible:true});
      const editor='[data-behavior-focus-edge]';
      assert.equal(await page.$eval(`${editor} [data-field="action"]`,node=>node.selectedOptions[0].textContent),'坐下');
      await page.select(`${editor} [data-field="event"]`,'group:vision');
      await closeEditor();
      await page.$eval(`[data-behavior-node="${standing}"] .behavior-state__content`,node=>node.click());
      assert.equal(await page.$('.behavior-board__footer,.behavior-board input[aria-label="教导名称"]'),null,
        'Selecting a state does not reveal a name editor or a footer');
      assert.equal(await page.$eval('[aria-label="保存状态机"]',node=>node.disabled),false,'Save remains available when a state is selected');
      await page.click('[aria-label="管理教导：新的教导"]');
      assert.deepEqual(await page.$$eval('.teaching-library__menu button',nodes=>nodes.map(node=>node.textContent)),['重命名','删除']);
      await page.click('.teaching-library__menu button:first-child');
      await page.click('.teaching-library__rename',{clickCount:3});
      await page.type('.teaching-library__rename','测试动作');
      await page.keyboard.press('Enter');
      await page.waitForFunction(()=>document.querySelector('.behavior-board__heading > span').textContent==='测试动作');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Connecting, editing and renaming never save or execute');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      const first=await page.evaluate(()=>structuredClone(__records[0]));
      assert.equal(first.name,'测试动作');assert.equal(first.revision,1);
      assert.equal(first.definition.trigger.event_id,'vision.person_presence');
      assert.equal(first.definition.steps.length,1);
      assert.equal(await page.$('.training-change--open'),null,'Saving does not open a second confirmation');
      await page.click('[aria-label="管理教导：测试动作"]');
      await page.click('.teaching-library__menu button:first-child');
      await page.click('.teaching-library__rename',{clickCount:3});
      await page.type('.teaching-library__rename','修改后的动作');
      await page.keyboard.press('Enter');
      await page.waitForSelector('.behavior-save:not([disabled])');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      const renamed=await page.evaluate(()=>structuredClone(__records[0]));
      assert.equal(renamed.teaching_id,first.teaching_id);assert.equal(renamed.revision,2);
      assert.deepEqual(renamed.definition,first.definition,'Renaming preserves the complete definition');
      const edge=await page.$eval('[data-behavior-edge]',node=>node.dataset.behaviorEdge);
      await page.$eval(`[data-behavior-edge="${edge}"]`,node=>node.click());
      await page.select(`${editor} [aria-label="事件目标"]`,'vision.owner_recognized');
      await page.evaluate(()=>{window.__loseSave=true;});
      await page.click('[aria-label="保存状态机"]');
      await page.waitForSelector('.behavior-notice--error');
      assert.equal(await page.$eval('.behavior-save',node=>node.disabled),false,'A failed response preserves the editable draft and retry');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      const writes=await page.evaluate(()=>__writes.filter(write=>write.url==='/api/training/board/save'));
      assert.equal(writes.at(-1).body.save_id,writes.at(-2).body.save_id,'Retry reuses the original save ID');
      assert.equal(await page.evaluate(()=>__records.length),1);assert.equal(await page.evaluate(()=>__records[0].revision),3);
      await closeEditor();
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'authoring-desktop.png')});}
      await page.click('[aria-label="管理教导：修改后的动作"]');
      await page.click('[data-teaching-delete]');
      await page.waitForFunction(()=>document.querySelector('.teaching-library__base')?.getAttribute('aria-pressed')==='true');
      assert.equal(await page.$(`[data-teaching-library-item="${first.teaching_id}"]`),null,'Delete removes the saved item using its exact identity');
      await page.setViewport({width:390,height:844});
      await page.click('[aria-label="收起教导导航"]');
      await page.click('[aria-label="适应完整状态机"]');
      await assertTools();
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'authoring-mobile.png')});
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.url.startsWith('/api/commands/') || write.url.endsWith('/confirm') || write.url==='/api/training/board/proposals')),false,
        'Authoring and one-click saves do not dispatch, propose a second confirmation, or execute');
      assert.deepEqual(errors,[]);
      console.log('PASS: visible state connections, in-card event editing, sidebar rename/delete, one-click create/update/retry, no footer, stable identity and lower-right tools on desktop/mobile.');
      return;
    }
    if(process.argv.includes('--editing')) {
      const directory=process.env.SCREENSHOT_DIR;
      if(directory)fs.mkdirSync(directory,{recursive:true});
      const closeEditor=async()=>{
        const point=await page.$eval('.behavior-board__focus-backdrop',node=>{const r=node.getBoundingClientRect();return {x:r.left+3,y:r.top+3};});
        await page.mouse.click(point.x,point.y);
        await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      };
      const snapshot=()=>page.evaluate(()=>({
        view:document.querySelector('.behavior-board__world').style.transform,
        nodes:[...document.querySelectorAll('[data-behavior-node]')].map(node=>[node.dataset.behaviorNode,node.style.left,node.style.top]),
        edges:[...document.querySelectorAll('[data-behavior-edge]')].map(node=>[node.dataset.behaviorEdge,node.style.left,node.style.top])}));
      for(const [width,height] of [[1440,1000],[390,844]]) {
        await page.setViewport({width,height});
        await page.click('[aria-label="适应完整状态机"]');
        const id=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).edges
          .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action==='Hello')).id);
        const label=`[data-behavior-edge="${id}"]`,editor=`[data-behavior-focus-edge="${id}"]`;
        const before=await snapshot();
        await page.$eval(label,node=>node.click());
        await page.waitForSelector(editor,{visible:true});
        await page.waitForFunction(()=>{const c=document.querySelector('.behavior-board__canvas').getBoundingClientRect(),r=document.querySelector('.behavior-board__focus-content').getBoundingClientRect();
          return r.left>=c.left && r.top>=c.top && r.right<=c.right+1 && r.bottom<=c.bottom+1;});
        const geometry=await page.evaluate(id=>{
          const canvas=document.querySelector('.behavior-board__canvas').getBoundingClientRect(),label=document.querySelector(`[data-behavior-edge="${id}"]`).getBoundingClientRect();
          const card=document.querySelector('.behavior-board__focus-content').getBoundingClientRect(),mask=getComputedStyle(document.querySelector('.behavior-board__focus-backdrop'));
          const x=Math.max(canvas.left+12,Math.min(label.left,canvas.right-card.width-12)),y=Math.max(canvas.top+12,Math.min(label.top,canvas.bottom-card.height-12));
          return {distance:Math.hypot(card.left-x,card.top-y),blur:mask.backdropFilter,background:mask.backgroundColor};
        },id);
        assert(geometry.distance<2,'The complete card expands at its label, with only viewport clamping');
        assert.equal(geometry.blur,'blur(0.6px)');
        const alpha=Number(geometry.background.match(/, ([\d.]+)\)$/)?.[1]);
        assert(alpha>=.3 && alpha<=.4,'The dimmed background remains visible but distinct');
        assert.equal(await page.$('.behavior-collapse'),null,'There is no redundant collapse button');
        assert.deepEqual(await snapshot(),before,'Opening a card does not change the graph or camera');
        if(directory)await page.screenshot({path:path.join(directory,`event-editor-${width}.png`)});
        await closeEditor();
        assert.equal(await page.$eval(label,node=>node.dataset.transitionSelected),'true','Clicking blank space preserves selection');
        await page.$eval(label,node=>node.click());
        await page.keyboard.press('Escape');
        await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      }
      await page.setViewport({width:1440,height:1000});
      const id=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).edges
        .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action==='Hello')).id);
      const label=`[data-behavior-edge="${id}"]`,editor=`[data-behavior-focus-edge="${id}"]`;
      await page.$eval(label,node=>node.click());
      const before=await snapshot();
      await page.select(`${editor} [data-field="event"]`,'group:vision');
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true',
        'Editing a base event must not navigate to a new teaching');
      assert.equal(await page.$('.behavior-name,.behavior-propose,[data-teaching-library-draft]'),null,
        'Ordinary base edits do not enter teaching save or naming');
      assert.deepEqual(await snapshot(),before,'Changing a trigger preserves the entire base diagram');
      // Exercise the native HTML drag lifecycle from an actual shelf card.
      const material='[data-behavior-capability="action:Dance1:{}"]';
      const from=await page.$eval(`${material} .behavior-material__heading`,node=>{const r=node.getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2};});
      const to=await page.$eval(`${editor} .behavior-sequence`,node=>{const r=node.getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2};});
      await page.mouse.move(from.x,from.y);await page.mouse.down();
      await page.mouse.move(from.x+12,from.y,{steps:5});
      await page.mouse.move(to.x,to.y,{steps:20});await page.mouse.up();
      await page.waitForFunction(selector=>document.querySelector(selector)?.dataset.stepCount==='2',{},editor);
      assert.equal(await page.$eval(`${editor} [aria-label="第 2 步动作"]`,node=>node.selectedOptions[0].textContent),'舞蹈1');
      assert.equal(await page.$('[data-behavior-material]'),null,'Dropping inside the expanded event appends a step instead of a loose material');
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true');
      assert.equal(await page.$('.behavior-name,.behavior-propose,[data-teaching-library-draft]'),null);
      await closeEditor();
      await page.$eval(label,node=>node.click());
      assert.equal(await page.$eval(editor,node=>node.dataset.stepCount),'2','Closing and reopening retains the edit');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Editing and native dragging never save or dispatch');
      assert.equal(await page.$$eval('.behavior-board__footer button',buttons=>buttons.some(button=>button.textContent==='存为教导')),false,
        'The base state machine has no save-as-teaching entry');
      await closeEditor();
      await page.click('[aria-label="展开教导导航"]');
      await page.click('[aria-label="新建教导"]');
      assert.equal(await page.$('.teaching-navigation-confirm'),null,'Local base edits do not produce an unsaved-teaching navigation prompt');
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===0);
      assert.equal(await page.$$eval('.behavior-board__footer button',buttons=>buttons.some(button=>button.textContent==='恢复草案')),false,
        'Temporary base edits never become a restorable teaching draft');
      await page.click('.teaching-library__base');
      await page.click('.teaching-navigation-confirm button:last-child');
      await page.waitForSelector(label);
      assert.equal(await page.$eval(label,node=>node.dataset.stepCount),'1','Returning to the base view restores the native capability projection');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Leaving a temporary base edit never saves it');
      // Saved teachings still update their original identity and revision.
      await page.evaluate(()=>{
        const {catalog}=__fixtures.go2;
        const step=action=>BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action && edge.src==='standing'));
        __records=[{unit_id:'go2',teaching_id:'existing',revision:3,name:'已有行为',capability_hash:catalog.hash,
          desired_status:'enabled',loaded_revision:3,load_status:'loaded',definition:BehaviorDraft.definitionFor([step('Hello')])}];
        __render('lamp');
      });
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===3);
      await page.evaluate(()=>__render('go2'));
      await page.waitForSelector('[data-teaching-library-item="existing"]');
      await page.click('[aria-label="展开教导导航"]');
      await page.click('[data-teaching-library-item="existing"]');
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      await page.$eval('[data-behavior-edge="behavior_main"]',node=>node.click());
      await page.select('[data-behavior-focus-edge="behavior_main"] [data-field="event"]','group:vision');
      await page.click('[aria-label="保存状态机"]');
      const update=await page.evaluate(()=>__writes.find(write=>write.url==='/api/training/board/save').body);
      assert.equal(update.operation,'update');assert.equal(update.teaching_id,'existing');assert.equal(update.expected_revision,3);
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.url.startsWith('/api/commands/'))),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: anchored desktop/mobile editors, readable dimming, blank/Escape dismissal, native action drop, base edits without new teachings, and saved-teaching updates.');
      return;
    }
    if(process.argv.includes('--control')) {
      await page.setViewport({width:1440,height:1000});
      const native=fixture.go2.card.state_machine.regions.flatMap(region=>region.transitions)
        .find(edge=>edge.velocity_control);
      const material='[data-behavior-capability="action:Move:{}"]';
      await page.waitForSelector(material);
      await page.$eval(`${material} [data-field="direction"]`,node=>{node.value='backward';node.dispatchEvent(new Event('change',{bubbles:true}));});
      await page.$eval(`${material} .behavior-capability__label`,node=>node.click());
      assert.equal(await page.evaluate(()=>__writes.length),0,'Selecting a capability never starts physical movement');
      const entryId=await page.$eval(`[data-direct-control="${native.id}"]`,node=>node.dataset.behaviorEdge);
      await page.$eval(`[data-behavior-edge="${entryId}"]`,node=>node.click());
      let entry=`[data-behavior-focus-edge="${entryId}"]`;
      await page.waitForSelector(entry,{visible:true});
      assert.equal(await page.$eval(`${entry} [data-field="direction"]`,node=>node.value),'backward');
      await page.select(`${entry} [data-field="direction"]`,'forward');
      await page.waitForSelector(entry);
      assert.equal(await page.$eval(`${entry} [data-field="action"]`,node=>node.selectedOptions[0].textContent),'移动');
      assert.deepEqual(await page.$$eval(`${entry} input`,nodes=>nodes.map(node=>node.dataset.field)),['speed']);
      assert.equal(await page.$('.device-joysticks'),null,'The state machine supplies basic movement without a joystick');
      assert.equal(await page.$eval(`${entry} [data-field="event"]`,node=>node.disabled),true,
        'Continuous manual movement cannot be converted into an event teaching');
      const velocities=()=>page.evaluate(()=>__writes.filter(write=>write.body?.action==='velocity').map(write=>write.body.params));
      const publishBody=body=>page.evaluate(value=>{
        __state.body_state=value;__state.revision++;
        for(const source of __sources)if(!source.closed && source.url.includes('connection/stream'))
          source.onmessage?.({data:JSON.stringify(__state)});
      },body);
      await page.evaluate(()=>{
        const request=apiClient.request.bind(apiClient);
        const counts=new Map();let lateRefresh=null;
        apiClient.request=async(url,options={})=>{
          const receipt=await request(url,options),params=options.body?.params;
          if(options.body?.action!=='velocity' || !params?.vx)return receipt;
          const count=(counts.get(params.controller_id) || 0)+1;counts.set(params.controller_id,count);
          if(count===1)await new Promise(resolve=>setTimeout(resolve,1800));
          if(count===2)return new Promise(resolve=>{lateRefresh=()=>resolve({result:{
            result:'accepted',ignored:true,reason:'superseded_velocity'}});});
          if(count>=3 && lateRefresh){lateRefresh();lateRefresh=null;}
          return receipt;
        };
      });
      await page.click(`${entry} [aria-label="开始持续移动"]`);
      await page.waitForFunction(()=>__writes.filter(write=>write.body?.action==='velocity').length>=3);
      const frames=await velocities();
      assert(frames.every(frame=>frame.vx===.3 && frame.vy===0 && frame.vyaw===0));
      assert(frames.every((frame,index)=>frame.controller_id===frames[0].controller_id
        && (index===0?frame.sequence===1:frame.sequence>frames[index-1].sequence)),
        'Slow admission coalesces refreshes while preserving increasing sequence order');
      assert(frames.every(frame=>frame.vx!==0),'Discarding an out-of-order refresh cannot stop movement');
      const actions=await page.evaluate(()=>__writes.map(write=>write.body?.action));
      assert.equal(actions[0],'EnterMoveControl','Preparation precedes the first basic velocity frame');
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior')),false,
        'Basic movement never creates a finite behavior task');
      assert.equal(await page.evaluate(()=>__state.body_state),'standing','Velocity acceptance cannot invent physical movement');
      await publishBody('moving');
      await page.waitForSelector(`${entry} [aria-label="停止移动"]:not([disabled])`);
      assert.equal(await page.$eval(`${entry} [data-field="speed"]`,node=>node.disabled),true);
      await page.keyboard.press('Escape');
      entry=`[data-behavior-edge="${entryId}"]`;
      const stop='[data-control-action="StopMove"][data-control-source="moving"][data-control-target="standing"]';
      await page.waitForSelector(`${stop} [data-behavior-play]:not([disabled])`);
      assert((await page.$eval(stop,node=>node.textContent)).includes('停止移动'));
      await page.click(`${stop} [data-behavior-play]`);
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='StopMove'));
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='velocity'
        && !write.body.params.vx && !write.body.params.vy && !write.body.params.vyaw));
      const stopped=await velocities(),last=stopped.at(-1);
      assert.equal(last.controller_id,frames[0].controller_id,'Stop stays on the same velocity generation');
      assert.equal(last.vx,0);assert.equal(last.vy,0);assert.equal(last.vyaw,0);
      assert.equal(await page.evaluate(()=>__state.body_state),'moving','Stop receipt still waits for measured stationary feedback');
      await publishBody(null);
      assert.equal(await page.$eval(`${stop} [data-behavior-play]`,node=>node.disabled),false,
        'The explicit stop remains usable while body state is pending.');
      await publishBody('standing');
      await page.waitForSelector(`${entry} [aria-label="开始持续移动"]:not([disabled])`);
      await page.$eval(entry,node=>node.click());
      entry=`[data-behavior-focus-edge="${entryId}"]`;
      await page.waitForSelector(entry,{visible:true});
      await page.select(`${entry} [data-field="direction"]`,'backward');
      await page.keyboard.press('Escape');
      entry=`[data-behavior-edge="${entryId}"]`;
      await page.click(`${entry} [aria-label="开始持续移动"]`);
      await page.waitForFunction(old=>__writes.some(write=>write.body?.action==='velocity' && write.body.params.vx<0
        && write.body.params.controller_id!==old),{},last.controller_id);
      await page.evaluate(()=>window.dispatchEvent(new Event('blur')));
      await page.waitForFunction(old=>{const writes=__writes.filter(write=>write.body?.action==='velocity');
        const frame=writes.at(-1)?.body.params;return frame && frame.controller_id!==old && !frame.vx && !frame.vy && !frame.vyaw;},{},last.controller_id);
      await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
      await page.waitForSelector(`${entry} [aria-label="开始持续移动"]:not([disabled])`);
      await page.$eval(entry,node=>node.click());
      entry=`[data-behavior-focus-edge="${entryId}"]`;
      await page.waitForSelector(entry,{visible:true});
      await page.click(`${entry} [data-field="speed"]`,{clickCount:3});await page.keyboard.press('Backspace');
      await page.type(`${entry} [data-field="speed"]`,'0.6');
      assert.equal(await page.$eval(`${entry} [aria-label="开始持续移动"]`,node=>node.disabled),true,
        'Forward speed is checked against its own Card axis limit');
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true');
      await page.evaluate(()=>{__records=[];__proposals=[];__render('lamp');});
      await page.waitForFunction(()=>__key==='lamp' && document.querySelectorAll('[data-behavior-node]').length===3);
      const color=fixture.lamp.card.state_machine.regions.flatMap(region=>region.transitions)
        .find(edge=>edge.action==='SET_STEADY' && edge.src==='OFF');
      const control=await page.evaluate(id=>{
        const graph=BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog);
        const edge=graph.edges.find(edge=>edge.alternatives?.some(option=>option.id===id));
        return edge.id;
      },color.id);
      await page.$eval(`[data-behavior-edge="${control}"]`,node=>node.click());
      const colorCard=`[data-behavior-focus-edge="${control}"]`;
      await page.waitForSelector(colorCard,{visible:true});
      await page.select(`${colorCard} [aria-label="第 1 步动作"]`,color.id);
      for(const [field,value] of [['r','10'],['g','20'],['b','30']]) {
        await page.click(`${colorCard} [data-field="${field}"]`,{clickCount:3});
        await page.keyboard.press('Backspace');await page.type(`${colorCard} [data-field="${field}"]`,value);
      }
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true',
        'Choosing a default control and its parameters does not create a teaching');
      assert.equal(await page.$eval(`${colorCard} .behavior-execute`,node=>node.disabled),false,
        JSON.stringify(await page.$eval(colorCard,node=>({title:node.querySelector('.behavior-execute').title,
          inputs:[...node.querySelectorAll('input')].map(input=>({field:input.dataset.field,value:input.value})),rect:node.getBoundingClientRect().toJSON()}))));
      await page.click(`${colorCard} .behavior-execute`);
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='SET_STEADY'));
      const params=await page.evaluate(()=>__writes.find(write=>write.body?.action==='SET_STEADY').body.params);
      assert.equal(params.r,10);assert.equal(params.g,20);assert.equal(params.b,30);
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior' || write.url.includes('/board/proposals'))),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: basic direction/speed movement prepares, renews one controller, stops explicitly/on blur, preserves measured state, and keeps lamp control intact.');
      return;
    }
    if(process.argv.includes('--layout')) {
      await page.setViewport({width:1440,height:1000});
      await page.click('[aria-label="适应完整状态机"]');
      const graph=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog));
      const standing=graph.nodes.find(node=>node.value==='standing'),moving=graph.nodes.find(node=>node.value==='moving');
      const movement=graph.edges.find(edge=>edge.alternatives?.some(choice=>choice.controlTransition.action==='MOVE'));
      assert.equal(movement.source,standing.id);assert.equal(movement.target,moving.id,
        'Finite movement starts at standing and enters the declared moving state');
      const stationary=graph.links.find(edge=>edge.source===moving.id && edge.target===standing.id);
      assert.ok(stationary,'Measured stationary feedback returns moving to standing');
      assert.equal(await page.$(`[data-behavior-edge="${stationary.id}"]`),null,'A return path is not a feedback card');
      assert.ok(await page.$(`[data-behavior-connection="${stationary.id}"] path`),'The passive return arrow remains visible');
      const snapshot=()=>page.evaluate(()=>({
        camera:document.querySelector('.behavior-board__world').style.transform,
        positions:Object.fromEntries([...document.querySelectorAll('[data-behavior-node],[data-behavior-edge]')]
          .map(node=>[node.dataset.behaviorNode || node.dataset.behaviorEdge,{left:node.style.left,top:node.style.top}])),
        routes:Object.fromEntries([...document.querySelectorAll('[data-behavior-connection]')]
          .map(group=>[group.dataset.behaviorConnection,[...group.querySelectorAll('path')].map(path=>path.getAttribute('d'))]))
      }));
      const initialLayoutRuns=await page.evaluate(()=>__layoutRuns);
      assert(initialLayoutRuns>0,'Opening the state machine runs ELK automatically');
      const geometry=await page.evaluate(()=>{
        const nodes=[...document.querySelectorAll('[data-behavior-node]')];
        const boxes=[...nodes,...document.querySelectorAll('[data-behavior-edge]')].map(element=>({
          id:element.dataset.behaviorNode || element.dataset.behaviorEdge,rect:element.getBoundingClientRect().toJSON()}));
        return {grid:nodes.every(node=>(parseFloat(node.style.left)+node.offsetWidth/2)%20===0 && (parseFloat(node.style.top)+node.offsetHeight/2)%20===0),
          overlaps:boxes.flatMap((box,index)=>boxes.slice(index+1).filter(other=>box.rect.left<other.rect.right && box.rect.right>other.rect.left && box.rect.top<other.rect.bottom && box.rect.bottom>other.rect.top).map(other=>[box.id,other.id]))};
      });
      const centered=await page.evaluate(()=>{
        const states=BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).nodes;
        return Object.fromEntries(states.map(state=>{const node=document.querySelector(`[data-behavior-node="${state.id}"]`);
          return [state.value,{x:parseFloat(node.style.left)+node.offsetWidth/2,y:parseFloat(node.style.top)+node.offsetHeight/2,height:node.offsetHeight}];}));
      });
      assert(centered.lying.x<centered.standing.x && centered.sitting.x>centered.standing.x,'Standing is the hub between lying and sitting');
      assert.equal(centered.lying.y,centered.standing.y,'Lying aligns with the hub on the left');
      assert.equal(centered.sitting.y,centered.standing.y,'Sitting aligns with the hub on the right');
      assert.equal(centered.moving.x,centered.standing.x,'Moving aligns below the hub');
      assert(centered.moving.y>centered.standing.y,'The motion state sits below standing');
      const selfLoop=graph.edges.find(edge=>edge.source===standing.id && edge.target===standing.id);
      const loopTop=await page.$eval(`[data-behavior-edge="${selfLoop.id}"]`,node=>parseFloat(node.style.top));
      assert(loopTop<centered.standing.y-centered.standing.height/2,'The standing self loop is arranged above its node');
      assert.equal(await page.$('.behavior-state > .behavior-port'),null,'State nodes no longer expose four fixed connection dots');
      assert.equal(await page.$$eval('.behavior-state__boundary',nodes=>nodes.length),graph.nodes.length,'Every state offers one continuous connection boundary');
      assert(geometry.grid,'Initial state centers align to the shared 20px grid');
      assert.deepEqual(geometry.overlaps,[],'Initial measured state nodes and event cards do not overlap');
      const before=await snapshot();
      await page.$eval(`[data-behavior-edge="${movement.id}"]`,node=>node.click());
      assert.deepEqual(await snapshot(),before,'Selecting a transition does not rearrange nodes, labels, routes or camera');
      await page.evaluate(()=>{
        __state.body_state='sitting';__state.revision++;
        for(const source of __sources)if(!source.closed && source.url.includes('connection/stream'))
          source.onmessage?.({data:JSON.stringify(__state)});
      });
      await page.waitForFunction(()=>document.querySelector('[data-behavior-node="'+BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).nodes.find(node=>node.value==='sitting').id+'"]')?.classList.contains('is-live'));
      assert.deepEqual(await snapshot(),before,'Telemetry changes only live state presentation');
      assert.equal(await page.evaluate(()=>__layoutRuns),initialLayoutRuns,'Telemetry and selection never invoke automatic layout');
      const dragged=graph.nodes.find(node=>node.value==='lying');
      const nodeSelector=`[data-behavior-node="${dragged.id}"]`;
      const point=await page.$eval(nodeSelector,node=>{const r=node.getBoundingClientRect();return{x:r.left+r.width/2,y:r.top+r.height/2};});
      await page.mouse.move(point.x,point.y);await page.mouse.down();
      await page.mouse.move(point.x-18,point.y+12,{steps:5});await page.mouse.up();
      const after=await snapshot();
      assert.equal(after.camera,before.camera,'Dragging never refits the camera');
      assert.notDeepEqual(after.positions[dragged.id],before.positions[dragged.id]);
      for(const [id,position] of Object.entries(before.positions))if(id!==dragged.id)
        assert.deepEqual(after.positions[id],position,`Dragging must not move unrelated state or event ${id}`);
      const connections=[...graph.edges,...graph.links];
      const unrelated=connections.filter(edge=>edge.source!==dragged.id && edge.target!==dragged.id);
      assert(unrelated.length>0 && Object.keys(before.routes).length===connections.length,'Every connection exposes a testable route');
      const clearRoutes=await page.evaluate(ids=>{
        const moved=document.querySelector('[data-behavior-node="'+ids.node+'"]');
        const r=moved.getBoundingClientRect(),padding=14;
        return ids.edges.filter(id=>[...document.querySelector('[data-behavior-connection="'+id+'"]')
          .querySelectorAll('path')].every(path=>{
            const matrix=path.getScreenCTM(),length=path.getTotalLength();
            for(let at=0;at<=length;at+=3){const point=path.getPointAtLength(at),p=new DOMPoint(point.x,point.y).matrixTransform(matrix);
              if(p.x>r.left-padding && p.x<r.right+padding && p.y>r.top-padding && p.y<r.bottom+padding)return false;}
            return true;
          }));
      },{node:dragged.id,edges:unrelated.map(edge=>edge.id)});
      assert(clearRoutes.length>0,'The sample includes unblocked unrelated routes');
      for(const id of clearRoutes)assert.deepEqual(after.routes[id],before.routes[id],`Unblocked unrelated route ${id} remains stable`);
      await page.click('[aria-label="自动整理白板"]');
      await page.waitForFunction(count=>__layoutRuns>count && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true',{},initialLayoutRuns);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Dragging and arranging never dispatch or save');
      assert.deepEqual(errors,[]);
      await page.evaluate(()=>{window.__delayLayout=true;});
      await page.click('[aria-label="自动整理白板"]');
      await page.waitForFunction(()=>typeof window.__releaseLayout==='function');
      const stalePoint=await page.$eval(nodeSelector,node=>{const r=node.getBoundingClientRect();return{x:r.left+r.width/2,y:r.top+r.height/2};});
      await page.mouse.move(stalePoint.x,stalePoint.y);await page.mouse.down();
      await page.mouse.move(stalePoint.x+18,stalePoint.y+12,{steps:4});await page.mouse.up();
      const manuallyChanged=await snapshot();
      await page.evaluate(()=>{__releaseLayout();delete window.__releaseLayout;});
      await page.evaluate(()=>new Promise(requestAnimationFrame));
      assert.deepEqual(await snapshot(),manuallyChanged,'A delayed ELK result cannot overwrite a newer manual drag');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'board-layout.png')});}
      const fromBoundary=await stateBoundaryPoint(standing.id,'bottom',.31),toBoundary=await stateBoundaryPoint(moving.id,'top',.72);
      await page.mouse.move(fromBoundary.x,fromBoundary.y);await page.mouse.down();
      await page.mouse.move(toBoundary.x,toBoundary.y,{steps:8});await page.mouse.up();
      await page.waitForSelector('[data-behavior-draft="true"]');
      assert.deepEqual(await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>node.dataset.behaviorNode)),graph.nodes.map(node=>node.id),
        'Connecting the base motion entrance retains its surrounding state machine');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Connecting motion ports never dispatches a task');
      console.log('PASS: motion round trip without feedback cards, stable layout and in-place motion port editing without execution.');
      const saved=await page.evaluate(()=>{
        const {card,catalog}=__fixtures.go2;
        const transition=catalog.transitions.find(item=>item.trainable && item.action==='Sit');
        const record={teaching_id:'saved-layout-check',revision:1,name:'保留布局',definition:BehaviorDraft.definitionFor([BehaviorDraft.stepFor(transition)])};
        const graph=BehaviorDraft.graphFromRecord(card,catalog,record);
        record.layout={nodes:graph.nodes.map((node,index)=>({id:node.id,field:node.field,value:node.value,x:160+index*820,y:240})),
          edges:[{id:'behavior_main',position:{x:340,y:380},sourcePort:'bottom',targetPort:'bottom',inputSide:'left',outputSide:'right'}]};
        const calls=__layoutRuns;
        __root.render(React.createElement(BehaviorWorkspace,{key:'saved-layout-check',card,catalog,record,liveState:__state,canEdit:true}));
        return {calls,nodes:record.layout.nodes};
      });
      await page.waitForFunction(()=>document.querySelector('[data-teaching-id="saved-layout-check"]'));
      const restored=await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>({id:node.dataset.behaviorNode,x:parseFloat(node.style.left)+node.offsetWidth/2,y:parseFloat(node.style.top)+node.offsetHeight/2})));
      assert.deepEqual(restored,saved.nodes.map(({id,x,y})=>({id,x,y})),'Opening a saved teaching restores exact manual state positions');
      assert.deepEqual(await page.$eval('[data-behavior-edge="behavior_main"]',node=>({x:parseFloat(node.style.left),y:parseFloat(node.style.top)})),{x:340,y:380},
        'Opening a saved teaching restores its event label position');
      assert.equal(await page.evaluate(()=>__layoutRuns),saved.calls,'Saved layouts do not invoke ELK on open');
      await page.evaluate(()=>{__records=[];__proposals=[];__render('lamp');});
      await page.waitForFunction(calls=>__layoutRuns>calls && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true' && document.querySelectorAll('[data-behavior-node]').length===3,{},saved.calls);
      assert.equal(await page.$$eval('[data-behavior-edge]',nodes=>nodes.length),9,'The lamp displays each ordered state pair with the same compact labels as Go2');
      assert.equal(await page.$$eval('[data-behavior-connection]',groups=>groups.filter(group=>!group.querySelector('path')).length),0,'Every arranged lamp transition retains its routes');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'lamp-layout.png')});
      assert.equal(await page.evaluate(()=>__writes.length),0,'Saved layout restoration and lamp navigation never dispatch or save');
      console.log('PASS: saved teaching state/label positions reopen exactly without ELK; ordered-pair lamp routes remain complete.');
      return;
    }
    if(process.argv.includes('--inline')) {
      await page.setViewport({width:1440,height:1000});
      const baseLoop=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).edges
        .find(edge=>edge.alternatives?.some(choice=>choice.controlTransition.action==='NAVIGATE')).id);
      await page.$eval(`[data-behavior-edge="${baseLoop}"]`,node=>node.click());
      const action=`[data-behavior-edge="${baseLoop}"] [aria-label="第 1 步动作"]`;
      assert.equal(await page.$eval(action,node=>[...node.options].filter(option=>option.textContent==='导航').length),1,
        'Navigation uses one action block, with a local destination variant');
      await page.select(action,'control:navigation');
      const main=`[data-behavior-edge="${baseLoop}"]`;
      const diagram=()=>page.evaluate(()=>({
        view:document.querySelector('.behavior-board__world').style.transform,
        nodes:[...document.querySelectorAll('[data-behavior-node]')].map(node=>[node.dataset.behaviorNode,node.style.left,node.style.top]),
        edges:[...document.querySelectorAll('[data-behavior-edge]')].map(node=>[node.dataset.behaviorEdge,node.style.left,node.style.top])}));
      const before=await diagram(),beforeParameterLayoutRuns=await page.evaluate(()=>__layoutRuns);
      await page.select(`[data-behavior-edge="${baseLoop}"] [aria-label="触发事件"]`,'group:vision');
      await page.waitForSelector(`[data-behavior-edge="${baseLoop}"][data-behavior-draft="true"]`);
      assert.deepEqual(await diagram(),before,'Choosing an event keeps the surrounding graph, positions, IDs and viewport');
      await page.select(`${main} [aria-label="事件目标"]`,'vision.target_presence');
      await page.type(`${main} [data-field="target"]`,'红色杯子');
      assert.deepEqual(await diagram(),before,'Changing concrete event parameters never rebuilds the diagram');
      assert.equal(await page.evaluate(()=>__layoutRuns),beforeParameterLayoutRuns,'Event and parameter edits never invoke ELK');
      await page.select(`${main} [aria-label="第 1 步动作"]`,'group:navigation');
      await page.waitForSelector(`${main} [aria-label="地点"]`);
      const emptyWidth=await page.$eval(`${main} [aria-label="地点"]`,node=>node.getBoundingClientRect().width);
      await page.type(`${main} [aria-label="地点"]`,'工作台');
      assert((await page.$eval(`${main} [aria-label="地点"]`,node=>node.getBoundingClientRect().width))>emptyWidth,
        'A text field grows with its entered text instead of keeping an oversized fixed width');
      const variants=await page.$$eval(`${main} [aria-label="第 1 步导航方式"] option`,nodes=>nodes.map(node=>({id:node.value,label:node.textContent})));
      const named=variants.find(option=>option.label==='地点').id,coordinate=variants.find(option=>option.label==='坐标').id;
      await page.select(`${main} [aria-label="第 1 步导航方式"]`,coordinate);
      await page.type(`${main} [data-field="x"]`,'1.5');await page.type(`${main} [data-field="y"]`,'2');
      await page.select(`${main} [aria-label="第 1 步导航方式"]`,named);
      assert.equal(await page.$eval(`${main} [aria-label="地点"]`,node=>node.value),'工作台',
        'Switching back to a named destination retains the user\'s value');
      await page.select(`${main} [aria-label="第 1 步导航方式"]`,coordinate);
      assert.equal(await page.$eval(`${main} [data-field="x"]`,node=>node.value),'1.5');
      assert.equal(await page.$eval(`${main} [data-field="y"]`,node=>node.value),'2');
      const move=await page.$eval(`${main} [aria-label="第 1 步动作"]`,node=>[...node.options].find(option=>option.textContent==='按距离移动').value);
      await page.select(`${main} [aria-label="第 1 步动作"]`,move);
      await page.type(`${main} [data-field="distance_m"]`,'0.5');
      await page.click('[aria-label="适应完整状态机"]');
      assert.equal(await page.$(`${main} .behavior-optional`),null);
      await page.type(`${main} [data-field="speed"]`,'0.2');
      assert.equal(await page.$eval(`${main} [data-field="speed"]`,node=>node.value),'0.2');
      assert.equal(await page.$eval(`${main} .behavior-step`,node=>getComputedStyle(node).flexWrap),'nowrap');
      assert.equal(await page.$('.behavior-collapse-event'),null);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Inline capability changes edit the draft without dispatching or saving');
      assert.deepEqual(errors,[]);
      console.log('PASS: event parameters edit in place, navigation variants retain values, and all parameters stay visible in a compact row.');
      return;
    }
    if(process.argv.includes('--surfaces')) {
      const directory=process.env.SCREENSHOT_DIR;
      if(directory)fs.mkdirSync(directory,{recursive:true});
      for(const [width,height] of [[1920,1080],[1440,1000],[1366,600],[1366,420],[1200,800],[1024,768],[390,844],[320,568]]) {
        await page.setViewport({width,height});
        const deviceFrames=[];
        for(const key of ['go2','lamp']) {
          await page.evaluate(key=>{__records=[];__proposals=[];__render(key);},key);
          await page.waitForFunction(count=>document.querySelectorAll('[data-behavior-node]').length===count,{},key==='go2'?4:3);
          try {
            await page.waitForFunction(()=>{const canvas=document.querySelector('.behavior-board__canvas').getBoundingClientRect();return [...document.querySelectorAll('[data-behavior-node],[data-behavior-edge]')].every(node=>{const r=node.getBoundingClientRect();return r.left>=canvas.left-1 && r.right<=canvas.right+1 && r.top>=canvas.top-1 && r.bottom<=canvas.bottom+1;});});
          } catch(error) {
            console.error(JSON.stringify(await page.evaluate(()=>({canvas:document.querySelector('.behavior-board__canvas').getBoundingClientRect().toJSON(),
              view:document.querySelector('.behavior-board__world').style.transform,
              nodes:[...document.querySelectorAll('[data-behavior-node],[data-behavior-edge]')].map(node=>({id:node.dataset.behaviorNode || node.dataset.behaviorEdge,rect:node.getBoundingClientRect().toJSON()}))}))));
            if(directory)await page.screenshot({path:path.join(directory,`clipped-${key}-${width}.png`)});
            throw error;
          }
          const frame=await page.evaluate(()=>{
            const rect=selector=>{const r=document.querySelector(selector).getBoundingClientRect();return {left:r.left,top:r.top,width:r.width,bottom:r.bottom,right:r.right};};
            const transform=new DOMMatrix(getComputedStyle(document.querySelector('.behavior-board__world')).transform);
            const eventCards=[...document.querySelectorAll('[data-behavior-edge]')];
            const ports=eventCards.map(card=>card.querySelectorAll('[data-behavior-event-port]').length);
            return {page:rect('.device-page'),body:rect('.device-page__body'),board:rect('.device-state-workspace'),chat:rect('.device-page__chat'),
              shelfPadding:parseFloat(getComputedStyle(document.querySelector('.behavior-shelf')).paddingLeft),
              banner:rect('.device-page__header'),header:parseFloat(getComputedStyle(document.querySelector('.device-page__header')).paddingLeft),
              input:rect('.chat-input'),inputPadding:parseFloat(getComputedStyle(document.querySelector('.chat-input')).paddingLeft),
              scale:transform.a,font:parseFloat(getComputedStyle(document.querySelector('.behavior-state__label')).fontSize)*transform.a,ports};
          });
          assert(frame.scale>0 && frame.scale<=1,'Initial view must fit the complete graph');
          assert.equal(await page.$('[aria-label="恢复可读尺寸"]'),null);
          assert.equal(await page.$('.behavior-board__hint'),null);
          assert.equal(await page.$eval('.behavior-state',node=>node.offsetWidth),150);
          assert.deepEqual(await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>node.querySelectorAll('.behavior-state__boundary [data-port-kind="state"],.behavior-state__boundary[data-port-kind="state"]').length)),Array(key==='go2'?4:3).fill(1));
          assert.equal(await page.$('.behavior-state > .behavior-port'),null,'State nodes expose a continuous boundary instead of four fixed ports');
          const writablePorts=await page.$$eval('[data-behavior-edge]:not(.behavior-transition--observation)',rows=>rows.map(row=>row.querySelectorAll('[data-behavior-event-port]').length));
          assert(writablePorts.every(count=>count===2),'Every editable event card must have two explicit connection ports');
          assert(frame.input.bottom<=height+1,`The shared input must stay inside the viewport (${key} ${width}x${height}, bottom=${frame.input.bottom})`);
          assert(Math.abs(frame.page.width-width)<1,'The device page must fill the available viewport');
          assert(frame.shelfPadding<=32,'Nested workspace gutters must not grow with outer page margins');
          if(width>=1024) {
            assert(Math.abs(frame.banner.width-frame.page.width)<1,'The desktop banner must span the complete page');
            assert(Math.abs(frame.chat.top-frame.banner.bottom)<1,'Desktop chat must start below the page banner');
            assert(Math.abs(frame.chat.bottom-frame.page.bottom)<1,'Desktop chat must reach the bottom of the device page');
            assert(Math.abs(frame.chat.width-width*.28)<1,'Desktop chat must occupy 28% of the page');
            assert(Math.abs(frame.board.right-frame.chat.left)<1,'Desktop device content and chat must be adjacent');
          } else {
            assert(frame.chat.top>=frame.board.bottom-1,'Mobile keeps the board above chat');
            assert(Math.abs(frame.chat.width-frame.body.width)<1,'Mobile chat keeps the full workspace width');
          }
          assert(Math.abs(frame.header-frame.inputPadding)<1,'Device content and composer must share the same gutter');
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
          deviceFrames.push(frame);
          if(directory)await page.screenshot({path:path.join(directory,`${key}-${width}.png`)});
        }
        // The actual shared conversation and page frame used by the home view.
        await page.evaluate(()=>__root.render(React.createElement('div',{className:'space-page',style:{display:'flex',flexDirection:'column'}},
          React.createElement('header',{className:'space-header'},'当前空间'),
          React.createElement(ChatPanel,{messages:[],onSend(){},inputAvatar:React.createElement(CompanionAvatar,{unitId:'steward',size:48})}))));
        await page.waitForSelector('.space-page > .chat-panel');
        const home=await page.evaluate(()=>({width:document.querySelector('.space-page > .chat-panel').getBoundingClientRect().width,
          content:document.querySelector('.chat-panel__content').getBoundingClientRect().width,
          input:document.querySelector('.chat-input').getBoundingClientRect().width,
          header:parseFloat(getComputedStyle(document.querySelector('.space-header')).paddingLeft),
          inputPadding:parseFloat(getComputedStyle(document.querySelector('.chat-input')).paddingLeft)}));
        assert.equal(home.width,width,'Home must fill the available viewport');
        assert.equal(home.content,home.width,'Home conversation must fill the workspace');
        assert.equal(home.input,home.content,'The home composer must align with conversation content');
        for(const frame of deviceFrames) {
          assert.equal(home.width,frame.page.width,'Home and device pages must share the same outer width');
          if(width<1024)assert.equal(home.input,frame.input.width,'Mobile home and device composers keep the same width');
          assert.equal(home.header,frame.header,'Home and device headers must share the same gutter');
          assert.equal(home.inputPadding,frame.inputPadding,'Home and device composers must share the same gutter');
        }
        if(directory)await page.screenshot({path:path.join(directory,`home-${width}.png`)});
      }
      assert.deepEqual(errors,[]);
      console.log('PASS: robot/lamp/home responsive frame, complete initial fit, continuous state boundaries and left/right event connections.');
      return;
    }
    if(process.argv.includes('--preview')) {
      const directory=process.env.SCREENSHOT_DIR || '/tmp/ssm-behavior-preview';
      fs.mkdirSync(directory,{recursive:true});
      for(const [label,width,height] of [['desktop',1440,1000],['mobile',390,844]]) {
        await page.setViewport({width,height});
        await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
        await page.screenshot({path:path.join(directory,'behavior-'+label+'.png')});
      }
      assert.deepEqual(errors,[]);
      return;
    }
    await page.setViewport({width:1440,height:1000});
    await page.click('[aria-label="适应完整状态机"]');
    // Editing a generic sequence uses the same native definition, with no
    // canned natural-language example or browser-only execution engine.
    const loopId=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog)
      .edges.find(edge=>edge.source===edge.target).id);
    let loop=`[data-behavior-edge="${loopId}"]`;
    const editor=`[data-behavior-edge="${loopId}"]`;
    const structure=()=>page.evaluate(()=>({view:document.querySelector('.behavior-board__world').style.transform,
      nodes:[...document.querySelectorAll('[data-behavior-node]')].map(node=>[node.dataset.behaviorNode,node.style.left,node.style.top]),
      edges:[...document.querySelectorAll('[data-behavior-edge]')].map(node=>node.dataset.behaviorEdge)}));
    const baseline=await structure();
    const cardFrame=()=>page.$eval(loop,node=>{const r=node.getBoundingClientRect();return {width:r.width,height:r.height,
      view:document.querySelector('.behavior-board__world').style.transform};});
    const unselected=await cardFrame();
    await page.$eval(loop,node=>node.click());
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert.deepEqual(await cardFrame(),unselected,'Selecting a transition must not expand its card or change the camera');
    assert.equal(await page.$('.behavior-collapse-event'),null);
    await page.select(`${editor} [aria-label="触发事件"]`,'group:vision');
    await page.waitForSelector(`${editor} [aria-label="事件目标"]`);
    assert.deepEqual(await structure(),baseline,'Editing a base relationship preserves the complete surrounding graph');
    await page.select(`${editor} [aria-label="事件目标"]`,'vision.owner_recognized');
    const stretch=await page.$eval(`${editor} [aria-label="第 1 步动作"]`,select=>[...select.options]
      .find(option=>option.textContent==='伸展').value);
    await page.select(`${editor} [aria-label="第 1 步动作"]`,stretch);
    await page.evaluate(()=>[...document.querySelectorAll('.behavior-shelf [data-behavior-capability]')]
      .find(card=>card.querySelector('.behavior-capability__label')?.textContent==='舞蹈2')
      .querySelector('.behavior-capability__label').click());
    await page.click(`${editor} .behavior-trigger .behavior-kind-icon`);
    await page.waitForFunction(selector=>document.querySelector(selector).querySelectorAll('[data-behavior-step]').length===2,{},editor);
    await page.click('[data-behavior-node] .behavior-state__label');
    assert.equal(await page.evaluate(()=>__writes.length),0,'Node selection and structural edits must not dispatch or save');
    const beforeSave=await structure();
    await page.click('.behavior-propose');
    await page.waitForSelector('.training-change--open');
    const proposed=await page.evaluate(()=>__writes.find(write=>write.url==='/api/training/board/proposals').body);
    assert.deepEqual(proposed.definition.steps.map(step=>fixture.go2.catalog.transitions.find(edge=>step.transition_ids.includes(edge.id)).action),['Stretch','Dance2']);
    assert.equal(proposed.definition.trigger.event_id,'vision.owner_recognized');
    assert.equal(proposed.expected_revision,0);
    assert.equal(proposed.operation,'create');
    assert.ok(proposed.layout.nodes.length>0,'Saving a teaching includes its complete board layout');
    assert.deepEqual(Object.keys(proposed.layout.nodes[0]).sort(),['field','id','value','x','y']);
    assert.equal(proposed.layout.edges.length,1);
    assert.equal(proposed.user_text,undefined,'A visual edit cannot manufacture a chat utterance');
    assert.equal(await page.evaluate(()=>__writes.some(write=>write.url.startsWith('/api/commands/'))),false);
    await page.click('.training-change--open .btn--accent');
    await page.waitForFunction(()=>document.querySelector('.training-change')?.textContent.includes('等待设备加载'));
    assert.equal(await page.evaluate(()=>__writes.some(write=>write.url.startsWith('/api/commands/'))),false,
      'Confirming training must save a definition without physically performing it');
    await page.evaluate(()=>{
      __records[0].loaded_revision=__records[0].revision;__records[0].load_status='loaded';
      __emit({type:'training.loaded',unit_id:'go2'});
    });
    await page.waitForSelector('.training-change--active');
    await page.waitForFunction(selector=>document.querySelector(selector)?.dataset.teachingId===__records[0].teaching_id,{},loop);
    assert.deepEqual(await structure(),beforeSave,'Saving and confirming keeps the current diagram and camera');
    await page.$eval(loop,node=>node.click());
    await page.waitForSelector(editor,{visible:true});
    await page.click(`${editor} .behavior-execute`);
    try {
      await page.waitForFunction(()=>__writes.some(write=>write.url==='/api/commands/go2'));
    } catch(error) {
      console.error(await page.evaluate(()=>({notice:document.querySelector('.behavior-notice')?.textContent,
        status:document.querySelector('.device-header__status')?.textContent,
        play:document.querySelector('.behavior-execute')?.disabled,writes:__writes.map(write=>write.url)})));
      throw error;
    }
    const played=await page.evaluate(()=>__writes.find(write=>write.url==='/api/commands/go2').body);
    assert.equal(played.action,'run_behavior');
    assert.deepEqual(played.params.definition.steps,proposed.definition.steps);
    assert.equal(played.params.definition.trigger.event_id,'vision.owner_recognized',
      'The API owns manual-trigger semantics; the editor does not rewrite the saved definition');
    assert.match(played.request_id,/^go2_/);
    assert.equal(await page.evaluate(()=>__state.body_state),'standing','An execution receipt cannot invent observed posture');
    // The complete pre-existing settings menu remains accessible.
    await page.click('.device-header__settings');
    await page.waitForSelector('.device-settings-panel');
    const settings=await page.$eval('.device-settings-body',node=>node.textContent);
    for(const label of ['人格、地点与记忆','设备能力与技能','Agent Card'])assert.ok(settings.includes(label));
    assert(!settings.includes('我的教导'));
    await page.keyboard.press('Escape');
    console.log('PASS: visual edits share the native definition, original confirmation/loading cards, and triangle execution without simulated device facts; settings entries remain.');
    // Saved card positions are editable content; a layout edit must offer save.
    const savedCard=await page.$eval(`${loop} .behavior-transition__summary`,node=>{const r=node.getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2};});
    await page.mouse.move(savedCard.x,savedCard.y);await page.mouse.down();
    await page.mouse.move(savedCard.x+18,savedCard.y+12,{steps:4});await page.mouse.up();
    await page.waitForSelector('.behavior-propose:not([disabled])');
    await page.focus('.behavior-board__canvas');await page.keyboard.down('Control');await page.keyboard.press('z');await page.keyboard.up('Control');
    // An unattached state cannot disappear silently when the teaching is saved.
    const savedCount=await page.$$eval('[data-behavior-node]',nodes=>nodes.length);
    await page.click('[data-capability-tab="states"]');
    await page.$eval('[data-behavior-capability="body_state:standing"] .behavior-capability__label',node=>node.click());
    const canvasCorner=await page.$eval('.behavior-board__canvas',node=>{const r=node.getBoundingClientRect();return {x:r.right-6,y:r.bottom-6};});
    await page.mouse.click(canvasCorner.x,canvasCorner.y);
    await page.waitForFunction(count=>document.querySelectorAll('[data-behavior-node]').length===count,{},savedCount+1);
    assert.equal(await page.evaluate(()=>{const save=document.querySelector('.behavior-propose');return !save || save.disabled;}),true,
      'An orphan state must not expose an actionable save');
    await page.focus('.behavior-board__canvas');await page.keyboard.down('Control');await page.keyboard.press('z');await page.keyboard.up('Control');
    await page.click('[data-capability-tab="actions"]');
    console.log('PASS: saved event-card moves become unsaved changes, and unconnected states block saving.');

    if(!process.argv.includes('--full')) {
      assert.deepEqual(errors,[]);
      return;
    }
    // Natural-language proposals and subsequent visual edits load the same
    // generic sequence rather than recognizing one special example sentence.
    await page.evaluate(()=>{
      const catalog=__fixtures.go2.catalog;
      const steps=['Hello','Stretch'].map(action=>({transition_ids:[catalog.transitions.find(edge=>edge.trainable&&edge.action===action).id],conditions:[],defaults:{},goal_state:null}));
      __nextDefinition={steps,origins:['user_delegated','agent_autonomous'],trigger:{event_id:'vision.target_presence',where:{target:'红色杯子',detected:true}},cooldown_s:null,situation:null,emotion:null};
    });
    await page.type('[aria-label="聊天消息"]','看到红色杯子时先挥手，然后伸展');
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>document.querySelectorAll('.training-change--open').length===1);
    const incoming=await page.$('.behavior-incoming button');
    if(incoming)await incoming.click();
    await page.$eval('[data-behavior-edge]',node=>node.click());
    await page.waitForFunction(()=>document.querySelector('[data-behavior-edge] input[data-field="target"]')?.value==='红色杯子');
    const latest=await page.evaluate(()=>__proposals.at(-1));
    assert.equal(latest.after.definition.steps.length,2);
    await page.click('.behavior-step [aria-label="前移第 2 步"]');
    await page.click('.behavior-propose');
    await page.waitForFunction(()=>__writes.filter(write=>write.url==='/api/training/board/proposals').length===2);
    const revised=await page.evaluate(()=>__writes.filter(write=>write.url==='/api/training/board/proposals').at(-1).body);
    assert.equal(revised.operation,'create','Editing an unconfirmed new proposal must remain a create operation');
    assert.equal(revised.teaching_id,undefined);
    assert.equal(revised.supersedes_proposal_id,latest.proposal_id);
    assert.equal(revised.definition.steps[0].transition_ids[0],latest.after.definition.steps[1].transition_ids[0]);
    console.log('PASS: natural-language proposal → visual step reorder → superseding proposal preserves native IDs, operation and trigger.');
    for(const [width,height] of [[1920,1080],[1440,900],[390,844],[360,640],[390,320]]) {
      await page.setViewport({width,height});
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      const layout=await page.evaluate(()=>{
        const input=document.querySelector('[aria-label="聊天消息"]').getBoundingClientRect();
        return {input:input.top>=0&&input.bottom<=innerHeight+1,overflow:document.documentElement.scrollWidth>innerWidth};
      });
      if(!layout.input){console.error(await page.evaluate(()=>Object.fromEntries(['.device-page__header','.device-overview','.device-page__body','.device-state-workspace','.behavior-shelf','.behavior-board','.behavior-board__canvas','.device-page__chat','.chat-input'].map(selector=>{const r=document.querySelector(selector).getBoundingClientRect();return[selector,{top:r.top,bottom:r.bottom,height:r.height}];}))));if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'clipped-input.png')});}
      assert.equal(layout.input,true,`Chat input clipped at ${width}×${height}`);
      assert.equal(layout.overflow,false,`Document overflow at ${width}×${height}`);
    }
    await page.evaluate(()=>{__records=[];__proposals=[];__render('lamp');});
    await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===3);
    assert.equal(await page.$('.device-overview__mode-options'),null,'Robot operating modes must not be copied onto the lamp');
    assert.deepEqual(await page.$$eval('[data-behavior-node] .behavior-state__label',nodes=>nodes.map(node=>node.textContent).sort()),
      fixture.lamp.catalog.state_fields.ism.enum.map(state=>fixture.lamp.catalog.state_fields.ism.labels[state]).sort());
    assert.deepEqual(errors,[]);
    console.log('PASS: responsive workspace retains chat input at desktop/mobile/keyboard heights, and lamp uses its own three-state capabilities.');
    if(process.env.SCREENSHOT_DIR) {
      fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
      for(const [label,width,height] of [['desktop',1440,1000],['mobile',390,844],['compact',360,640]]) {
        await page.setViewport({width,height});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'behavior-'+label+'.png')});
      }
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
