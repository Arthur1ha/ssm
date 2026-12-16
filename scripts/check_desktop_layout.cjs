/* Real-component responsive layout checks, with simulated API/SSE only.
 * Run from the repository root. NODE_PATH must expose puppeteer and sucrase;
 * SSM_CHECK_REACT / SSM_CHECK_REACT_DOM point to local React 18 UMD scripts.
 * Optional: PUPPETEER_EXECUTABLE_PATH, SCREENSHOT_DIR, SSM_CHECK_METRICS (JSON),
 * SSM_CHECK_FONT (local CJK font for readable screenshots).
 * To compare exact mobile geometry across an edit, first run with
 * SSM_CHECK_CAPTURE_MOBILE=/tmp/mobile-before.json, then run normally with
 * SSM_CHECK_MOBILE_BASELINE=/tmp/mobile-before.json. No baseline is required
 * for the standalone structural checks. SSM_CHECK_STYLE_DIR can supply a
 * directory of pre-edit CSS snapshots (missing files use the current CSS).
 * Fixtures derive from current Card builders; no running API/device is used.
 */
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {transform} = require('sucrase');
const puppeteer = require('puppeteer');
const compile = file => transform(fs.readFileSync(file, 'utf8'), {transforms:['jsx'], production:true}).code;
const fixture = JSON.parse(execFileSync('uv', ['run', 'python', '-c', `
import json
from cloud.go2.card import _build_go2_card
from cloud.cards.builder import build_card_from_manifest
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.go2.personality.profile import TRAIT_SPECS as GO2_TRAITS
from cloud.agents.lamp.personality.profile import TRAIT_SPECS as LAMP_TRAITS
from cloud.agents.go2.personality.profile import MOTIVATION_SPECS as GO2_MOTIVATIONS
from cloud.agents.lamp.personality.profile import MOTIVATION_SPECS as LAMP_MOTIVATIONS
from cloud.personality.preferences import AUTONOMY_SPECS, MOTIVATION_OPTIONS
from edge.lamp_contract import FSM_VERSION
dog = _build_go2_card()
lamp = build_card_from_manifest({'unit_id':'esp32_desk_led','name':'ws2812_ring',
    'firmware_ver':'0.3.0','agent_type':'actuator','fsm_version':FSM_VERSION,
    'capabilities':[{'action':'SET_STEADY'},{'action':'TURN_OFF'},{'action':'BLINK'}]})
print(json.dumps({key:{'card':card,'catalog':catalog_for(card),
    'profile': {'name':'呆呆狗' if key=='go2' else '皮皮灯','prompt':'友好地回应。',
        'autonomy_prompt':'多留意空间中的新变化。','revision':1,
        'cognition_supported':True,
        'motivations':{name:'balanced' for name in motives},
        'motivation_specs':{name:{**spec,'default':'balanced','options':MOTIVATION_OPTIONS} for name,spec in motives.items()},
        'autonomy_preferences':{name:spec['default'] for name,spec in AUTONOMY_SPECS.items()},'autonomy_specs':AUTONOMY_SPECS,
        'growth_supported':key=='go2','growth':{'enabled':key=='go2','locked_traits':[]},
        'traits':{name:spec['default'] for name,spec in traits.items()},'trait_specs':traits}}
    for key,card,traits,motives in [('go2',dog,GO2_TRAITS,GO2_MOTIVATIONS),('lamp',lamp,LAMP_TRAITS,LAMP_MOTIVATIONS)]}))
`], {encoding:'utf8', maxBuffer:2 * 1024 * 1024,
  env:{...process.env, UV_CACHE_DIR:process.env.UV_CACHE_DIR || path.join(os.tmpdir(), 'ssm-uv-cache')}}));
const html = fs.readFileSync('app/index.html', 'utf8');
const mobileSizes = [[320,568], [390,844], [844,390], [1023,768]];
const desktopSizes = [[1024,768], [1440,900], [1920,1080], [2560,1440], [1024,600], [1440,450]];
const closeEnough = (a, b, message) => assert(Math.abs(a-b) <= 1, `${message}: ${a} != ${b}`);

(async () => {
  const browser = await puppeteer.launch({headless:true, pipe:true,
    executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox', '--disable-dev-shm-usage']});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on('pageerror', error => { errors.push(error.message); console.error('Layout page error:', error.message); });
    await page.setRequestInterception(true);
    page.on('request', request => {
      if (request.url().startsWith('data:')) return request.continue();
      return request.respond(request.isNavigationRequest()
        ? {status:200, contentType:'text/html', body:'<html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body><div id="root"></div></body></html>'}
        : {status:503, body:''});
    });
    await page.goto('http://ssm.test/');
    await page.emulateMediaFeatures([{name:'prefers-reduced-motion',value:'reduce'}]);
    for (const file of [process.env.SSM_CHECK_REACT, process.env.SSM_CHECK_REACT_DOM]) {
      assert(file, 'Set SSM_CHECK_REACT and SSM_CHECK_REACT_DOM');
      await page.addScriptTag({path:file});
    }
    for (const match of html.matchAll(/<link[^>]+href="(styles\/[^\"]+\.css)"/g)) {
      const before = process.env.SSM_CHECK_STYLE_DIR && path.join(process.env.SSM_CHECK_STYLE_DIR, path.basename(match[1]));
      await page.addStyleTag({path:before && fs.existsSync(before) ? before : 'app/' + match[1]});
    }
    await page.addStyleTag({content:'html,body,#root{height:100%;overflow:hidden}'});
    if (process.env.SSM_CHECK_FONT) {
      await page.evaluate(async data => {
        const font = new FontFace('DesktopCheckCJK', `url(data:font/otf;base64,${data})`);
        await font.load(); document.fonts.add(font);
      }, fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:DesktopCheckCJK,system-ui,sans-serif}'});
    }
    await page.evaluate(() => {
      window.__sources = [];
      window.EventSource = class {
        constructor(url) {this.url=url; __sources.push(this);}
        addEventListener() {} close() {this.closed=true;}
      };
    });
    for (const match of html.matchAll(/<script[^>]+src="((?:src|vendor)\/[^\"]+)"/g)) {
      if (match[1] === 'src/boot.js') continue;
      await page.addScriptTag(match[1].endsWith('.jsx')
        ? {content:compile('app/' + match[1])} : {path:'app/' + match[1]});
    }
    await page.evaluate(fixture => {
      window.__fixtures = fixture;
      window.__writes = [];
      window.__state = {epoch:'layout-test', revision:1, connected:true, connection_state:'online',
        activity_state:'active',life_state:'idle',body_state:'standing',body_confirmation:'observed',
        body_telemetry_fresh:true,control_mode:'normal',ts:Date.now()/1000,
        available_actions:['StandUp','StandDown','Hello','Move','StopMove'],
        available_manual_actions:['StandUp','StandDown','Hello'],available_life_actions:['request_rest','start_explore']};
      window.__agents = Object.values(fixture).map(row => ({...row.card, _online:true, online:true}));
      apiClient.eventsConnected=true; apiClient.devicesSynced=true;
      apiClient.request = async (url, options={}) => {
        // Viewer negotiation/cleanup is expected while displaying live video.
        const viewerRequest=/^\/api\/go2\/video\/(?:offer|viewers\/[^/]+)$/.test(url);
        if (options.method && options.method !== 'GET' && !viewerRequest) __writes.push({url, method:options.method});
        if (url.endsWith('/training')) {
          const current=Object.values(__fixtures).find(row=>url.includes('/'+row.card.unit_id+'/'));
          return {records:[],catalog:current?.catalog};
        }
        if (url.includes('/training/proposals')) return {proposals:[]};
        if (url === '/api/admin/space') return {name:'测试空间',device_ids:['go2','esp32_desk']};
        if (url === '/api/admin/device-candidates') return [];
        if (url === '/api/people' || url.endsWith('/navigation/locations')) return [];
        if (url === '/api/admin/invite') return {enabled:true,version:1,share_id:'simulated-space'};
        if (url.endsWith('/personality')) {
          const unitId=decodeURIComponent(url.split('/')[3]);
          const entry=Object.values(__fixtures).find(row=>row.card.unit_id===unitId);
          return entry?structuredClone(entry.profile):{name:'空间管家',prompt:'友好回应。',autonomy_prompt:'',
            revision:1,growth_supported:false,traits:{},trait_specs:{}};
        }
        if (url.endsWith('/cognition')) return {revision:0,entities:[],relationships:{status:'empty',entries:[],interactions:{kind:'history',events:[]}},
          environment:{status:'empty',known:[],observations:[],history:{kind:'history',observations:[],discoveries:[],summary:''}}};
        return {};
      };
      window.useSsmCore=()=>({connected:true,agents:__agents,loadingAgents:false,hasLoadedAgents:true,
        agentsError:null,unitData:{},refreshAgents(){}});
      window.useSpaceActivity=()=>[];
      window.useActivityTimeline=()=>({activity:null,displayActivity:null,events:[],ending:false,error:null,endActivity(){}});
      window.useSendIntent=()=>({thinking:false,send(){}});
      window.__root=ReactDOM.createRoot(document.getElementById('root'));
      const settingsReference=document.createElement('div');settingsReference.id='settings-layout-reference';document.body.append(settingsReference);
      window.__settingsReferenceRoot=ReactDOM.createRoot(settingsReference);
      window.__renderSettingsReference=()=>__settingsReferenceRoot.render(React.createElement(SpaceSettingsDialog,
        {open:true,onClose(){},spaceName:'测试空间',onExit:async()=>{},onAddDevice(){}}));
      window.__render=kind=>{
        location.hash='';
        if (kind==='home') return __root.render(React.createElement(App,{key:kind,
          session:{actor:'admin',session_id:'layout-test',space_name:'测试空间'},logout(){},refreshSession(){return Promise.resolve();}}));
        const card={...__fixtures[kind].card,_online:true};
        __root.render(React.createElement(FsmDevicePage,{key:kind,unitId:card.unit_id,device:card,
          liveState:{state:kind==='go2'?__state:{ism:'OFF',ts:Date.now()/1000}},
          actor:'admin',sessionId:'layout-test',onBack(){}}));
      };
      setInterval(()=>{
        __state.ts=Date.now()/1000; __state.revision++;
        for (const source of __sources) if (!source.closed && source.url.includes('connection/stream')) {
          source.onopen?.(); source.onmessage?.({data:JSON.stringify(__state)});
        }
      },500);
    }, fixture);
    const settle = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const measure = async () => {
      await settle();
      return page.evaluate(() => {
        const selectors=['.space-header','.home-space','.space-page > .chat-panel','.device-page','.device-page__header',
          '.device-overview','.device-page__body','.device-state-workspace','.behavior-shelf',
          '.behavior-board__canvas','.device-page__chat','.chat-panel__scroll','.chat-panel__footer',
          '.chat-input','#space-settings-dialog','#device-agent-settings-dialog','.agent-workspace','.space-drawer.is-open',
          '.invite-drawer.is-open','.training-drawer'];
        return Object.fromEntries(selectors.map(selector=>{
          const node=document.querySelector(selector);
          if (!node) return [selector,null];
          const r=node.getBoundingClientRect(), style=getComputedStyle(node);
          return [selector,{x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,bottom:r.bottom,
            paddingLeft:style.paddingLeft,paddingRight:style.paddingRight,display:style.display,
            scrollWidth:node.scrollWidth,clientWidth:node.clientWidth}];
        }));
      });
    };
    const snapshots = {};
    const save = async (name, metrics) => {
      snapshots[name]=metrics;
      if (process.env.SCREENSHOT_DIR) {
        fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,name+'.png')});
      }
    };
    const panelCheck = (panel, desktop, label, height) => {
      assert(panel && panel.w>0 && panel.h>0, label+' must be visible');
      assert(panel.scrollWidth<=panel.clientWidth+1,label+' has horizontal overflow');
      if (desktop) assert(panel.y>0 && panel.bottom<height, label+' must leave space above and below on desktop');
      else closeEnough(panel.bottom,height,label+' keeps the mobile bottom sheet');
    };
    const sizes=process.env.SSM_CHECK_CAPTURE_MOBILE ? mobileSizes : [...mobileSizes,...desktopSizes];
    for (const [width,height] of sizes) {
      await page.setViewport({width,height});
      const desktop=width>=1024;
      await page.evaluate(()=>__renderSettingsReference());
      await page.waitForSelector('#space-settings-dialog',{visible:true});
      const homeSettings=await page.$eval('#space-settings-dialog',node=>{
        const rect=node.getBoundingClientRect(),style=getComputedStyle(node);
        return {x:rect.x,y:rect.y,w:rect.width,h:rect.height,borderRadius:style.borderRadius,
          background:style.backgroundColor,border:style.borderColor,shadow:style.boxShadow,
          sharedFrame:node.matches('.management-dialog.settings-dialog')};
      });
      assert(homeSettings.sharedFrame,'Home settings must use the shared dialog frame');
      await page.evaluate(()=>__settingsReferenceRoot.render(null));
      await page.waitForSelector('#space-settings-dialog',{hidden:true});
      assert.equal(await page.$eval('#root',node=>node.inert),false,'Closing the reference dialog left the page inert');
      for (const kind of (process.argv.includes('--devices-only')?['lamp','go2']:['home','lamp','go2'])) {
        const name=`${kind}-${width}x${height}`;
        await page.evaluate(kind=>__render(kind),kind);
        await page.waitForSelector(kind==='home'?'.home-space':'.behavior-workspace');
        if (kind!=='home') await page.waitForSelector('[data-behavior-node]');
        if (kind==='go2') await page.evaluate(()=>{
          for (const source of __sources) if (!source.closed && source.url.includes('connection/stream')) {
            source.onopen?.(); source.onmessage?.({data:JSON.stringify(__state)});
          }
        });
        if (process.env.SSM_CHECK_VERBOSE) console.log('Checking '+name);
        const m=await measure();
        await save(name,m);
        const composer=await page.evaluate(kind=>{
          const rect=node=>{
            const r=node.getBoundingClientRect();
            return {x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,bottom:r.bottom};
          };
          const strip=document.querySelector('.chat-suggestions,.chat-welcome-suggestions');
          return {
            expected:kind==='home'?SUGGESTIONS:(__fixtures[kind].card.suggestions || []),
            questions:[...document.querySelectorAll('.chat-suggestions button,.chat-welcome-suggestions button')].map(button=>({text:button.textContent,...rect(button)})),
            welcome:!!document.querySelector('.chat-welcome-suggestions'),
            strip:strip?{scrollWidth:strip.scrollWidth,clientWidth:strip.clientWidth}:null,
            textbox:rect(document.querySelector('[aria-label="聊天消息"]')),
            send:rect(document.querySelector('[aria-label="发送消息"]')),
          };
        },kind);
        assert.deepEqual(composer.questions.map(question=>question.text),composer.expected,name+' keeps the original suggested questions');
        if (desktop) {
          const footer=m['.chat-panel__footer'], input=m['.chat-input'];
          const suggestionsFrame=composer.welcome?m['.chat-panel__scroll']:footer;
          for (const question of composer.questions) {
            assert(question.x>=suggestionsFrame.x-1 && question.right<=suggestionsFrame.right+1
              && question.x>=-1 && question.right<=width+1,name+' suggested question overflows its conversation column: '+question.text);
            if(!composer.welcome)assert(question.y>=footer.y-1 && question.bottom<=footer.bottom+1
              && question.y>=-1 && question.bottom<=height+1,name+' footer question is clipped: '+question.text);
          }
          if (kind!=='home' && composer.strip) assert(composer.strip.scrollWidth<=composer.strip.clientWidth+1,name+' suggestions overflow horizontally');
          assert(input.h<68,name+' desktop input should be more compact than the original 68px');
          for (const control of [composer.textbox,composer.send]) {
            assert(control.w>0 && control.h>0 && control.x>=input.x-1 && control.right<=input.right+1
              && control.y>=input.y-1 && control.bottom<=input.bottom+1,name+' input control is clipped');
          }
        }
        const header=m[kind==='home'?'.space-header':'.device-page__header'];
        const body=m[kind==='home'?'.space-page > .chat-panel':'.device-page__body'];
        if (!desktop || kind==='home') {
          closeEnough(header.x,body.x,name+' header/body left');
          closeEnough(header.right,body.right,name+' header/body right');
        }
        if (desktop && kind==='home') {
          closeEnough(header.x,0,name+' header must reach the viewport left edge');
          closeEnough(header.right,width,name+' header must reach the viewport right edge');
          closeEnough(body.x,0,name+' body must reach the viewport left edge');
          closeEnough(body.right,width,name+' body must reach the viewport right edge');
        }
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name+' has document overflow');
        if (kind!=='home') {
          const board=m['.device-state-workspace'], chat=m['.device-page__chat'],canvas=m['.behavior-board__canvas'];
          if (desktop) {
            const frame=m['.device-page'];
            closeEnough(frame.x,0,name+' frame must reach the viewport left edge');
            closeEnough(frame.right,width,name+' frame must reach the viewport right edge');
            closeEnough(header.x,frame.x,name+' header starts at the frame left');
            closeEnough(header.right,frame.right,name+' banner spans the full frame');
            closeEnough(chat.right,frame.right,name+' chat reaches the frame right');
            closeEnough(chat.y,kind==='go2'?m['.device-overview'].bottom:header.bottom,
              name+' chat starts below '+(kind==='go2'?'live media':'the banner'));
            closeEnough(chat.bottom,frame.bottom,name+' chat reaches the frame bottom');
            closeEnough(chat.w,Math.min(440,Math.max(320,frame.w*.28)),name+' auxiliary column stays readable without growing beyond 440px');
            closeEnough(board.x,header.x,name+' workspace starts at the header left');
            closeEnough(board.right,chat.x,name+' workspace and chat columns join');
            closeEnough(board.bottom,frame.bottom,name+' workspace reaches the frame bottom');
            assert(canvas.h>0 && canvas.y>=board.y-1 && canvas.bottom<=board.bottom+1,name+' canvas is clipped');
            assert(m['.chat-panel__scroll'].h>0,name+' chat history is clipped');
            if (m['.device-overview']) {
              closeEnough(m['.device-overview'].x,kind==='go2'?chat.x:header.x,name+' overview left');
              closeEnough(m['.device-overview'].right,kind==='go2'?chat.right:chat.x,
                name+' overview stays in the '+(kind==='go2'?'chat':'left')+' column');
              closeEnough(m['.device-overview'].y,header.bottom,name+' overview starts below the banner');
            }
            if (kind==='go2') {
              closeEnough(board.y,header.bottom,name+' workspace uses the space below the banner');
              const media=await page.evaluate(()=>{
                const boxes=[...document.querySelectorAll('.device-overview__media-viewport > [role="region"]')]
                  .map(node=>{const r=node.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,
                    hidden:node.hidden,label:node.getAttribute('aria-label')};});
                return {boxes,tabs:!!document.querySelector('.device-overview__media-tabs'),
                  modes:!!document.querySelector('.device-overview__operation')};
              });
              assert.equal(media.tabs,false,name+' desktop media do not require tab switching');
              assert.equal(media.modes,false,name+' desktop running mode block is removed');
              assert.deepEqual(media.boxes.map(box=>box.label),['视频','地图'],name+' both media are present');
              const [video,map]=media.boxes;
              closeEnough(video.y,map.y,name+' media align horizontally');
              closeEnough(video.w,map.w,name+' media share the chat width equally');
              assert(video.w>0 && video.right<=map.x && map.right<=chat.right
                && media.boxes.every(box=>!box.hidden && box.h>=120 && box.h<=150),
                name+' both media remain visible and compact');
            }
          } else assert(board.bottom<=chat.y+1,name+' keeps mobile stacked board/chat');
        }
        if (kind==='home') {
          await page.click('.space-menu__trigger');
          await page.waitForSelector('#space-settings-dialog',{visible:true});
          const settings=await measure();
          panelCheck(settings['#space-settings-dialog'],desktop,name+' settings',height);
          await save(name+'-settings',settings);
          await page.keyboard.press('Escape');
          await page.waitForSelector('#space-settings-dialog',{hidden:true});
        } else {
          assert.equal(await page.$('.device-header__settings,.device-settings-panel'),null,name+' retired settings must be absent');
          assert.equal(await page.$('a[href$="/agent"]'),null,name+' raw Agent Card has no user-facing link');
          assert.equal(await page.$('[data-device-view],.device-agent-workspace'),null,name+' retired split intelligence view must be absent');
          assert.equal(await page.$('.device-page__chat .chat-input__avatar'),null,name+' composer must not duplicate the device avatar');
          await page.waitForFunction(()=>document.querySelector('.behavior-board')?.getAttribute('aria-busy')==='false');
          // Preserve an actual user-selected view after the initial layout.
          await page.click('[aria-label="缩小画布"]');
          await settle();
          await page.evaluate(()=>{window.__originalLayoutGraph=document.querySelector('.behavior-board__world');});
          const transform=await page.$eval('.behavior-board__world',node=>node.style.transform);
          const sourceCount=await page.evaluate(()=>__sources.length);
          const trigger=await page.$('[data-device-agent-settings]');
          assert(trigger,name+' must expose the device avatar settings entry');
          assert.equal(await page.$eval('[data-device-agent-settings]',node=>Boolean(node.querySelector('.companion-avatar'))),true,name+' entry must display the actual device avatar');
          await page.click('[data-device-agent-settings]');
          await page.waitForSelector('#device-agent-settings-dialog .agent-workspace',{visible:true});
          await page.waitForSelector('[id^="agent-name-"]',{visible:true});
          const intelligence=await measure(),frame=intelligence['#device-agent-settings-dialog'],editor=intelligence['.agent-workspace'];
          assert(frame && frame.w>0 && frame.h>0,name+' settings dialog must be visible');
          closeEnough(frame.x,homeSettings.x,name+' settings share the home dialog x');
          closeEnough(frame.y,homeSettings.y,name+' settings share the home dialog y');
          closeEnough(frame.w,homeSettings.w,name+' settings share the home dialog width');
          closeEnough(frame.h,homeSettings.h,name+' settings share the home dialog height');
          const dialog=await page.$eval('#device-agent-settings-dialog',node=>{
            const style=getComputedStyle(node);
            return {sharedFrame:node.matches('.management-dialog.settings-dialog'),borderRadius:style.borderRadius,
              background:style.backgroundColor,border:style.borderColor,shadow:style.boxShadow,
              portal:node.closest('#root')===null,identity:!!node.querySelector('.companion-avatar'),
              title:node.querySelector('#device-agent-settings-title')?.textContent};
          });
          assert(dialog.sharedFrame && dialog.portal,name+' settings must reuse the global shared frame');
          assert(dialog.identity,name+' settings identity must show its device avatar');
          assert.equal(dialog.title,'智能体设定');
          for(const property of ['borderRadius','background','border','shadow'])assert.equal(dialog[property],homeSettings[property],name+' settings share the home '+property);
          assert.equal(await page.$eval('#root',node=>node.inert),true,name+' settings must make background controls inert');
          assert(editor.scrollWidth<=editor.clientWidth+1,name+' settings editor overflows horizontally');
          assert(frame.x>=0 && frame.right<=width+1 && frame.bottom<=height+1,name+' settings leave the viewport');
          if(desktop)assert(frame.w>intelligence['.device-page__chat'].w,name+' settings must not inherit the chat-column width');
          assert(await page.$eval('.agent-workspace__content',node=>node.clientHeight>=100),name+' settings must leave usable space for editing');
          assert.equal(await page.$$eval('#device-agent-settings-dialog .agent-workspace__nav button',nodes=>nodes.some(node=>node.textContent.trim()==='成长')),kind==='go2',name+' growth remains specific to Go2');
          await page.click('.agent-workspace__nav button[aria-controls$="-cognition"]');
          await page.waitForSelector('.agent-cognition-panel',{visible:true});
          assert.equal(await page.$$eval('.agent-places-panel',nodes=>nodes.some(node=>node.getClientRects().length)),kind==='go2',name+' named locations remain specific to Go2');
          await save(name+'-agent',intelligence);
          await page.keyboard.press('Escape');
          await page.waitForSelector('#device-agent-settings-dialog',{hidden:true});
          assert.equal(await page.$eval('#root',node=>node.inert),false,name+' settings left background controls inert');
          assert.equal(await page.$eval('[data-device-agent-settings]',node=>node===document.activeElement),true,name+' closing settings must restore focus to the avatar entry');
          assert.equal(await page.evaluate(()=>document.querySelector('.behavior-board__world')===__originalLayoutGraph),true,name+' settings remounted the graph');
          assert.equal(await page.$eval('.behavior-board__world',node=>node.style.transform),transform,name+' settings lost graph zoom or pan');
          assert.equal(await page.evaluate(()=>__sources.length),sourceCount,name+' settings recreated device state/media streams');
        }
      }
    }
    if (process.env.SSM_CHECK_CAPTURE_MOBILE) fs.writeFileSync(process.env.SSM_CHECK_CAPTURE_MOBILE,JSON.stringify(snapshots,null,2));
    if (process.env.SSM_CHECK_METRICS) fs.writeFileSync(process.env.SSM_CHECK_METRICS,JSON.stringify(snapshots,null,2));
    if (process.env.SSM_CHECK_MOBILE_BASELINE) {
      const before=JSON.parse(fs.readFileSync(process.env.SSM_CHECK_MOBILE_BASELINE,'utf8'));
      for (const [name,expected] of Object.entries(before)) {
        const actual=snapshots[name]; assert(actual,name+' baseline scenario missing');
        for (const [selector,rect] of Object.entries(expected)) {
          if (!rect) {assert.equal(actual[selector],null,name+' '+selector);continue;}
          assert(actual[selector],name+' '+selector+' missing');
          for (const [key,value] of Object.entries(rect)) {
            // The pannable graph may extend beyond its clipped canvas while
            // asynchronous layout settles; compare the visible frame instead.
            if (selector==='.behavior-board__canvas' && key==='scrollWidth') continue;
            if (typeof value==='number') closeEnough(actual[selector][key],value,name+' '+selector+' '+key);
            else assert.equal(actual[selector][key],value,name+' '+selector+' '+key);
          }
        }
      }
      console.log('PASS: exact pre-edit mobile geometry preserved at 320, 390, 844 and 1023px.');
    }
    assert.deepEqual(errors,[],'Browser errors');
    assert.deepEqual(await page.evaluate(()=>__writes),[],'Layout checks must never dispatch commands or save settings');
    console.log(`PASS: ${Object.keys(snapshots).length} responsive page/settings scenarios; simulated API only.`);
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
