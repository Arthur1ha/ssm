/* Device workspace integration with real React components and simulated APIs.
 * No model or device is contacted. Run from the repository root; NODE_PATH must
 * expose puppeteer/sucrase. Set SSM_CHECK_REACT / SSM_CHECK_REACT_DOM to local
 * React 18 UMD files; optionally SSM_CHECK_FONT and SCREENSHOT_DIR.
 */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {execFileSync,spawnSync} = require('node:child_process');
const {transform} = require('sucrase');
const puppeteer = require('puppeteer');
const scenarios=['--creation','--base-edit','--editor-placement','--statechart-visual','--teaching-bundle','--behavior-graph','--control','--lamp','--library','--editing','--layout','--board-layout','--routing','--inline','--ports','--visual-events','--recognition-events','--peer-colors','--chat-context','--library-chat-context','--surfaces','--preview'];
scenarios.push('--capabilities','--orthogonal','--runtime-visual','--lamp-native-feedback','--trigger-labels','--agent-settings','--execution-events','--saved-execution','--peer-messages');
if(process.argv.includes('--full')) {
  for(const scenario of scenarios.filter(value=>!['--preview','--surfaces','--editor-placement'].includes(value))) {
    const result=spawnSync(process.execPath,[__filename,scenario],{stdio:'inherit',env:process.env});
    if(result.error)throw result.error;
    if(result.status!==0)process.exit(result.status || 1);
  }
  process.exit(0);
}
if(!scenarios.some(scenario=>process.argv.includes(scenario)))process.argv.push('--behavior-graph');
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
print(json.dumps({key:{'card':card,'catalog':catalog_for(card,source_cards=[dog,lamp])} for key,card in [('go2',dog),('lamp',lamp)]}))
`],{encoding:'utf8',env:{...process.env,UV_CACHE_DIR:process.env.UV_CACHE_DIR || '/tmp/ssm-uv-cache'}}));
if(process.argv.includes('--execution-events')) {
  const event={id:'device.execution',name:'执行过程',fields:{source_unit_id:'string',execution_kind:'string',execution_id:'string',phase:'string'}};
  fixture.lamp.catalog.events=[...fixture.lamp.catalog.events.filter(row=>row.id!==event.id),event];
  fixture.lamp.catalog.event_sources=[{unit_id:'go2',name:'皮皮狗',online:true,executions:[
    {execution_kind:'behavior',execution_id:'welcome',name:'迎宾',revision:2},
    {execution_kind:'task',execution_id:'patrol',name:'巡逻',revision:3}]},
    {unit_id:'other_go2',name:'备用狗',online:false,executions:[
      {execution_kind:'task',execution_id:'other-welcome',name:'门口接待',revision:1}]}];
}
const compile = file => transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code;
const html = fs.readFileSync('app/index.html','utf8');

(async()=>{
  const verbose=message=>{if(process.env.SSM_CHECK_VERBOSE)console.log(message);};
  const browser = await puppeteer.launch({headless:true,pipe:process.env.SSM_CHECK_BROWSER_PIPE==='1',timeout:15000,protocolTimeout:30000,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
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
    const openDecisionForSource=async source=>{
      if(await page.$('[data-behavior-focus-edge],[data-behavior-focus-decision]'))await page.keyboard.press('Escape');
      await page.waitForFunction(()=>!document.querySelector('[data-behavior-focus-edge],[data-behavior-focus-decision]'));
      await page.$$eval('[data-behavior-decision]',(nodes,source)=>{
        const matches=nodes.filter(node=>node.dataset.behaviorDecision.startsWith(source+':'));
        if(matches.length!==1)throw new Error('Expected one visible decision for '+source);
        matches[0].click();
      },source);
      await page.waitForSelector('[data-behavior-focus-decision]',{visible:true});
    };
    const openBaseAction=async(key,action,source)=>{
      const id=await page.evaluate(({key,action,source})=>{
        const {card,catalog}=__fixtures[key],graph=BehaviorDraft.baseGraph(card,catalog);
        return graph.edges.find(edge=>edge.alternatives?.some(choice=>choice.controlTransition.action===action && choice.controlSpec.src===source)).id;
      },{key,action,source});
      await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
      await page.waitForSelector(`[data-behavior-focus-edge="${id}"]`,{visible:true});
      return `[data-behavior-focus-edge="${id}"]`;
    };
    const openBehaviorAction=async(key,action,source)=>{
      await page.evaluate(({key,action,source})=>{
        const {card,catalog}=__fixtures[key];
        const transition=catalog.transitions.find(item=>item.trainable && item.action===action && item.src===source);
        if(!transition)throw new Error(`No composable ${action} capability from ${source}`);
        const record={unit_id:card.unit_id,teaching_id:'independent-edit',revision:1,name:'独立行为',
          capability_hash:catalog.hash,desired_status:'enabled',loaded_revision:1,load_status:'loaded',
          definition:{...BehaviorDraft.definitionFor([BehaviorDraft.stepFor(transition)]),reusable:true}};
        __records=[record];__emit({type:'training.updated',unit_id:card.unit_id});
      },{key,action,source});
      await page.waitForSelector('[data-teaching-library-item="independent-edit"]');
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      await page.click('[data-teaching-library-item="independent-edit"]');
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      await page.$eval('[data-behavior-edge="behavior_main"]',node=>node.click());
      await page.waitForSelector('[data-behavior-focus-edge="behavior_main"]');
      return '[data-behavior-focus-edge="behavior_main"]';
    };
    const errors=[];
    const checkConnectionAvailability=async()=>{
      const connections=await page.$$eval('[data-behavior-connection]',nodes=>nodes.map(node=>{
        const id=node.dataset.behaviorConnection,workspace=node.closest('.behavior-workspace');
        const button=workspace.querySelector(`[data-behavior-edge="${id}"] [data-behavior-play]`);
        const line=node.querySelector('.behavior-connection-line'),style=line?getComputedStyle(line):null;
        const markerId=line?.getAttribute('marker-end')?.match(/#([^)]*)/)?.[1];
        const arrow=markerId?document.getElementById(markerId)?.querySelector('path'):null;
        return {id,available:node.dataset.transitionAvailable==='true',
          expected:!!button && !button.disabled && button.textContent.trim()!=='■',
          selected:node.classList.contains('is-selected'),width:style?.strokeWidth,stroke:style?.stroke,
          arrowFill:arrow?getComputedStyle(arrow).fill:null};
      }));
      assert(connections.length,'A base canvas exposes its routed connections');
      for(const item of connections){
        assert.equal(item.available,item.expected,`${item.id} follows its complete play-button gate; feedback and active stop controls stay neutral`);
        assert.equal(item.arrowFill,item.stroke,'Arrow emphasis follows its line, including selection');
        if(item.selected)assert.equal(item.width,'2.2px','Editing selection keeps priority over availability');
        else assert.equal(item.width,item.available?'2px':'1.2px','Available manual paths remain visibly distinct');
      }
      return connections;
    };
    const checkStateVisuals=async key=>{
      const appearance=await page.evaluate(key=>{
        const {card,catalog}=__fixtures[key],graph=BehaviorDraft.baseGraph(card,catalog);
        const read=node=>{
          if(!node)return null;
          const style=getComputedStyle(node),mark=node.querySelector('[data-state-icon]'),svg=mark?.querySelector('svg');
          return {borders:['Top','Right','Bottom','Left'].map(side=>style[`border${side}Width`]),
            radii:['TopLeft','TopRight','BottomRight','BottomLeft'].map(corner=>style[`border${corner}Radius`]),
            shadow:style.boxShadow,color:style.color,icon:mark?.dataset.stateIcon,svg:svg?.outerHTML,
            iconSize:svg?getComputedStyle(svg).width:null};
        };
        return BehaviorDraft.capabilities(card,catalog).states.map(state=>({key:state.key,
          shelf:read(document.querySelector(`.behavior-shelf [data-behavior-capability="${state.key}"]`)),
          board:read(document.querySelector(`[data-behavior-node="${graph.nodes.find(node=>node.field===state.field&&node.value===state.value)?.id}"]`))}));
      },key);
      assert.equal(appearance.length,key==='go2'?8:3,'The visual check covers every declared base state');
      for(const state of appearance){
        assert(state.shelf && state.board,`Both presentations exist for ${state.key}`);
        assert(state.shelf.icon && state.shelf.icon!=='generic',`${state.key} has a semantic glyph`);
        assert.equal(state.shelf.svg,state.board.svg,`${state.key} keeps the same SVG across shelf and canvas`);
        assert.deepEqual(state.shelf.radii,state.board.radii,`${state.key} shares the state-card corner treatment`);
        assert.equal(state.shelf.color,state.board.color,`${state.key} shares the state foreground`);
        for(const variant of [state.shelf,state.board]){
          assert.deepEqual(variant.borders,['1px','1px','1px','1px'],`${state.key} has no directional heavy edge`);
          assert.equal(new Set(variant.radii).size,1,`${state.key} has symmetric corners`);
          assert.equal(variant.shadow,'none',`${state.key} is a resting card rather than a floating popover`);
        }
        assert.equal(state.shelf.iconSize,'16px','Compact shelf glyphs have a consistent size');
        assert.equal(state.board.iconSize,'20px','Standard canvas glyphs retain a readable size');
      }
      assert.equal(new Set(appearance.map(state=>state.shelf.svg)).size,appearance.length,
        'State differences are readable without relying on color or animation');
    };
    const checkMaterialEdges=async()=>{
      const shapes=await page.$$eval('.behavior-shelf [role="tabpanel"]:not([hidden]) [data-behavior-capability]',nodes=>nodes.map(node=>{
        const style=getComputedStyle(node);
        return {id:node.dataset.behaviorCapability,borders:['Top','Right','Bottom','Left'].map(side=>style[`border${side}Width`]),
          radii:['TopLeft','TopRight','BottomRight','BottomLeft'].map(corner=>style[`border${corner}Radius`]),shadow:style.boxShadow};
      }));
      assert(shapes.length,'The category contains materials to inspect');
      for(const shape of shapes){
        assert.deepEqual(shape.borders,['1px','1px','1px','1px'],`${shape.id} has a uniform border`);
        assert.equal(new Set(shape.radii).size,1,`${shape.id} has symmetric corners`);
        assert.equal(shape.shadow,'none',`${shape.id} has no resting directional shadow`);
      }
    };
    const checkActionRows=async selector=>{
      const layout=await page.$eval(selector,node=>{
        const sequence=node.querySelector('.behavior-sequence'),box=sequence.getBoundingClientRect();
        return {overflow:getComputedStyle(sequence).overflowX,width:box.width,parent:sequence.parentElement.clientWidth,
          rows:[...sequence.querySelectorAll('.behavior-step')].map(row=>{
            const rect=row.getBoundingClientRect(),controls=[...row.querySelectorAll(':scope > select,.behavior-step__parameters input,.behavior-step__parameters select,.behavior-color-field > button')];
            return {wrap:getComputedStyle(row).flexWrap,height:rect.height,
              controls:controls.map(control=>{const r=control.getBoundingClientRect();return {center:r.top+r.height/2,inside:r.top>=rect.top && r.bottom<=rect.bottom};})};
          })};
      });
      assert.equal(layout.overflow,'auto','A long action scrolls within the execution sequence');
      assert(layout.width<=layout.parent+1,'The execution sequence stays inside its editor');
      assert(layout.rows.length,'The editor exposes at least one action row');
      for(const row of layout.rows){
        assert.equal(row.wrap,'nowrap','Each action and its parameters remain on one row');
        assert(row.height<=52,'An action does not become a multirow parameter form');
        assert(row.controls.every(control=>control.inside),'Controls fit within their action row');
        assert(Math.max(...row.controls.map(control=>control.center))-Math.min(...row.controls.map(control=>control.center))<=1,
          'The action selector and all parameter controls share one baseline');
      }
    };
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
      window.WebSocket=class {static OPEN=1;static CLOSED=3;constructor(){this.readyState=3;}close(){}send(){}};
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
      window.__fixtures=fixture;window.__writes=[];window.__proposals=[];window.__records=[];window.__policies=[];window.__boards=[];window.__agentProfiles={};
      window.__state={epoch:'editor-test',revision:1,connected:true,connection_state:'online',
        life_state:'idle',body_state:'standing',body_confirmation:'observed',body_telemetry_fresh:true,
        available_actions:['StandUp','StandDown','Sit','RiseSit','Hello','Stretch','Dance1','Dance2','Move','EnterMoveControl','StopMove'],
        available_manual_actions:['StandUp','StandDown','Sit','RiseSit','Hello','Stretch','Dance1','Dance2'],
        available_life_actions:['request_rest','start_explore'],control_mode:'normal',ts:Date.now()/1000};
      window.__key='go2';
      apiClient.eventsConnected=true;apiClient.devicesSynced=true;
      window.__emit=detail=>apiClient.dispatchEvent(new CustomEvent('server-event',{detail}));
      window.__preview=(definition,source_kind='conversation',source_run_id=null,body={})=>{
        const unit_id=__fixtures[__key].card.unit_id,capability_hash=__fixtures[__key].catalog.hash;
        const record={unit_id,teaching_id:body.teaching_id || 'behavior_'+(__proposals.length+1),
          definition:{...BehaviorDraft.authorDefinition(definition),reusable:true,trigger:null,situation:null,emotion:null,cooldown_s:null},
          name:body.name || '有序回应',revision:(body.expected_revision || 0)+1,desired_status:'enabled',
          loaded_revision:null,load_status:'awaiting_load',capability_hash,...(body.layout?{layout:structuredClone(body.layout)}:{})};
        const behavior={key:'behavior',operation:body.operation || 'create',expected_revision:body.expected_revision || 0,
          before:__records.find(item=>item.teaching_id===record.teaching_id) || null,after:record};
        const item={proposal_id:'proposal_'+(__proposals.length+1),unit_id,expected_revision:0,capability_hash,
          source_kind,source_run_id,source_text:'教会你先打招呼再跳舞',created_at:Date.now()/1000,confirmation_allowed:true,
          behaviors:[behavior],policies:[],request:{unit_id,capability_hash,behaviors:[{key:'behavior',operation:behavior.operation,
            teaching_id:behavior.operation==='update'?record.teaching_id:null,expected_revision:behavior.expected_revision,
            name:record.name,definition:BehaviorDraft.authorDefinition(definition),layout:record.layout || null}],policies:[]}};
        __proposals.push(item);return structuredClone(item);
      };
      apiClient.request=async(url,options={})=>{
        // Authoring scenarios deliberately disconnect media. Real video
        // negotiation is exercised by check_go2_media_frontend.cjs.
        if(url.split('?')[0]==='/api/go2/video/config')return {enabled:false,ice_servers:[]};
        if(url.endsWith('/personality')) {
          const id=decodeURIComponent(url.split('/')[3]);
          const profile=__agentProfiles[id] ||= {agent_id:id,name:id==='go2'?'呆呆狗':'皮皮灯',prompt:'热情而简短地回应。',autonomy_prompt:'',revision:1,
            traits:{curiosity:70},trait_specs:{curiosity:{label:'好奇心',description:'影响空闲探索评估。',category:'autonomy',min:0,max:100}}};
          if(options.method==='PUT') {
            __writes.push({url,body:structuredClone(options.body)});
            if(options.body.revision!==profile.revision)throw Object.assign(new Error('stale'),{status:409});
            if(window.__holdAgentSave)await new Promise(resolve=>{window.__finishAgentSave=resolve;});
            Object.assign(profile,structuredClone(options.body),{revision:profile.revision+1});
          }
          return structuredClone(profile);
        }
        if(options.method && options.method!=='GET') __writes.push({url,body:structuredClone(options.body)});
        if(url.endsWith('/workboards'))return {unit_id:__fixtures[__key].card.unit_id,space_id:'main',
          boards:structuredClone(__boards.filter(item=>item.desired_status!=='removed')),owned_behavior_ids:[...new Set(__boards.map(item=>item.behavior_id).filter(Boolean))],cursor:__boards.reduce((sum,item)=>sum+item.revision,0)};
        if(url==='/api/training/workboards/save') {
          const body=options.body,previous=__boards.find(item=>item.board_id===body.board_id);
          if(body.board_id && previous?.revision!==body.expected_revision)throw new Error('revision_conflict');
          const boardId=body.board_id || 'workboard_'+(__boards.length+1),request=body.behavior;
          const oldBehavior=__records.find(item=>item.teaching_id===request?.teaching_id);
          if(request?.teaching_id && oldBehavior?.revision!==request.expected_revision)throw new Error('revision_conflict');
          const behavior=request?{...oldBehavior,unit_id:body.unit_id,space_id:'main',
            teaching_id:request.teaching_id || 'workboard_root_'+(__records.length+1),name:request.name,
            revision:request.expected_revision+1,desired_status:'enabled',loaded_revision:null,load_status:'awaiting_load',
            capability_hash:body.capability_hash,definition:{...structuredClone(request.definition),reusable:true,
              trigger:null,situation:null,emotion:null,cooldown_s:null},layout:structuredClone(request.layout)}:null;
          if(behavior)__records=[...__records.filter(item=>item.teaching_id!==behavior.teaching_id),behavior];
          const removed_policies=(body.policy_removals || []).map(removal=>{
            const policy=__policies.find(item=>item.policy_id===removal.policy_id);
            if(policy?.revision!==removal.expected_revision)throw new Error('revision_conflict');
            Object.assign(policy,{revision:policy.revision+1,desired_status:'removed'});return structuredClone(policy);
          });
          const savedPolicies=(body.entries || []).map(entry=>{
            const prior=__policies.find(item=>item.policy_id===entry.policy_id);
            if(entry.policy_id && prior?.revision!==entry.expected_revision)throw new Error('revision_conflict');
            const policy={unit_id:body.unit_id,space_id:'main',policy_id:entry.policy_id || 'workboard_entry_'+(__policies.length+1),
              revision:entry.expected_revision+1,name:entry.name,desired_status:entry.desired_status || 'enabled',valid:true,
              definition:{mode:'fixed',instructions:'',trigger:structuredClone(entry.trigger),
                candidates:[{teaching_id:behavior?.teaching_id || previous.behavior_id,revision:behavior?.revision || oldBehavior.revision,
                  entry_node:entry.entry_node,conditions:[],situation:''}]}};
            __policies=[...__policies.filter(item=>item.policy_id!==policy.policy_id),policy];return structuredClone(policy);
          });
          const board={...previous,board_id:boardId,unit_id:body.unit_id,space_id:'main',name:body.name,
            revision:body.expected_revision+1,desired_status:'enabled',source_transition_id:body.source_transition_id || null,
            behavior_id:behavior?.teaching_id || previous?.behavior_id || null,
            policy_ids:body.entries?savedPolicies.map(item=>item.policy_id):body.policy_ids,
            layout:structuredClone(body.layout),created_at:previous?.created_at || Date.now()/1000,updated_at:Date.now()/1000};
          __boards=[...__boards.filter(item=>item.board_id!==boardId),board];
          return {saved:true,executed:false,board:structuredClone(board),behavior:structuredClone(behavior),
            policies:savedPolicies,removed_policies,cursor:__boards.reduce((sum,item)=>sum+item.revision,0)};
        }
        if(url==='/api/response-policies/save') {
          const body=options.body,policy={policy_id:body.policy_id || 'response_'+(__policies.length+1),
            unit_id:body.unit_id,revision:body.expected_revision+1,name:body.name,desired_status:body.desired_status,
            definition:structuredClone(body.definition),valid:true};
          __policies=[...__policies.filter(item=>item.policy_id!==policy.policy_id),policy];
          return {saved:true,executed:false,policy:structuredClone(policy),cursor:__policies.reduce((sum,item)=>sum+item.revision,0)};
        }
        if(url.startsWith('/api/response-policies/') && options.method==='DELETE') {
          const policy=__policies.find(item=>item.policy_id===decodeURIComponent(url.split('/').at(-1)));
          if(!policy || policy.revision!==options.body.expected_revision)throw Object.assign(new Error('revision_conflict'),{status:409});
          Object.assign(policy,{revision:policy.revision+1,desired_status:'removed'});
          return {saved:true,executed:false,policy:structuredClone(policy),cursor:policy.revision};
        }
        if(url==='/api/response-policies/preview')return {simulation:true,executed:false,
          decision:{choice:'select',teaching_id:options.body.definition.candidates[0].teaching_id,reason:'response_fixed'}};
        if(url==='/api/training/board/save') {
          window.__savedRequests ||= {};
          if(__savedRequests[options.body.save_id])return structuredClone(__savedRequests[options.body.save_id]);
          if(window.__holdSave)await new Promise(resolve=>{window.__releaseSave=()=>{window.__holdSave=false;resolve();};});
          const body=options.body,current=__records.find(row=>row.teaching_id===body.teaching_id);
          if(body.operation==='update' && current?.revision!==body.expected_revision)throw Object.assign(new Error('revision_conflict'),{status:409});
          const record={...current,unit_id:body.unit_id,teaching_id:body.teaching_id || 'saved_'+(Object.keys(__savedRequests).length+1),
            name:body.name,definition:{...structuredClone(body.definition),reusable:true,trigger:null,situation:null,emotion:null,cooldown_s:null},layout:structuredClone(body.layout),capability_hash:body.capability_hash,
            revision:body.expected_revision+1,desired_status:current?.desired_status || 'enabled',loaded_revision:null,load_status:'awaiting_load',updated_at:Date.now()/1000};
          if(body.connections)throw new Error('Retired board connections are not an authoring contract');
          __records=[...__records.filter(row=>row.teaching_id!==record.teaching_id),record];
          __savedRequests[body.save_id]=structuredClone(record);
          if(window.__loseSave){window.__loseSave=false;throw new Error('模拟保存回执丢失');}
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
          const behaviors=proposal.behaviors.map(change=>structuredClone(change.after));
          const policies=proposal.policies.map(change=>structuredClone(change.after));
          __records=[...__records.filter(record=>!behaviors.some(item=>item.teaching_id===record.teaching_id)),...behaviors];
          __policies=[...__policies.filter(policy=>!policies.some(item=>item.policy_id===policy.policy_id)),...policies];
          return {saved:true,executed:false,proposal_id:proposal.proposal_id,behaviors,policies};
        }
        if(url.startsWith('/api/training/proposals/')) return structuredClone(__proposals.find(p=>url.endsWith('/'+p.proposal_id)) || {});
        if(url.startsWith('/api/training/proposals')) return {proposals:structuredClone(__proposals)};
        if(url.endsWith('/training')) return {unit_id:__fixtures[__key].card.unit_id,
          catalog:structuredClone(__fixtures[__key].catalog),records:structuredClone(__records),behaviors:structuredClone(__records),policies:structuredClone(__policies)};
        if(url.endsWith('/response-policies'))return {unit_id:__fixtures[__key].card.unit_id,catalog:structuredClone(__fixtures[__key].catalog),policies:structuredClone(__policies)};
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
        const card={...__fixtures[key].card,_online:window.__deviceOnline!==false};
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
    assert(await page.$('.behavior-shelf'),'The base state machine displays Card-derived device capabilities');
    assert.equal(await page.$('.behavior-shelf .behavior-rule-scope'),null,'The capability shelf has no introductory copy');
    await page.waitForSelector('.teaching-library');
    await page.waitForFunction(()=>__layoutRuns>0 && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
    assert.equal(await page.$('.behavior-state__connect,[data-behavior-port],.behavior-state__menu'),null,
      'Native states and transitions cannot be deleted or rewired');
    assert.equal(await page.$eval('.behavior-board__heading .workspace-title--readonly',node=>node.textContent),'基础状态机');
    assert.equal(await page.$('.behavior-board__context,[aria-label="撤销修改"]'),null);
    assert.equal(await page.evaluate(()=>__writes.length),0,'Entering the editor must not dispatch or save anything');
    assert.equal(await page.$('[data-capability-tab="skills"]'),null,'Skills share the Actions category');
    assert.equal(await page.$eval('[data-capability-tab][aria-selected="true"]',node=>node.dataset.capabilityTab),'states',
      'First entry displays the device states');
    if(process.argv.includes('--agent-settings')) {
      assert.equal(await page.$('.device-header__settings,.device-settings-panel'),null);
      assert.equal(await page.$('a[href$="/agent"]'),null,'Agent Card is API-only');
      assert.equal(await page.$('[data-device-view],#device-agent-workspace'),null,'Retired split intelligence view remains');
      assert.equal(await page.$('.device-page__chat .chat-input__avatar'),null,'Device chat repeats the header companion');
      assert(await page.$('[data-device-agent-settings] .companion-avatar'),'Settings entry uses the device companion');
      await page.evaluate(()=>{window.__originalGraph=document.querySelector('.behavior-board__world');});
      const before=await page.$eval('.behavior-board__world',node=>node.style.transform);
      await page.click('[data-device-agent-settings]');
      await page.waitForSelector('#device-agent-settings-dialog',{visible:true});
      await page.waitForSelector('#agent-name-go2',{visible:true});
      assert.equal(await page.$eval('#root',node=>node.inert),true,'Background remains interactive behind settings');
      assert.equal(await page.$eval('#device-orchestration-workspace',node=>node.getClientRects().length>0),true,'Opening settings hides the behavior workspace');
      assert.equal(await page.$eval('#device-agent-settings-title',node=>node.textContent),'智能体设定');
      assert(await page.$('#device-agent-settings-dialog .companion-avatar'),'Settings includes the device identity');
      await page.click('.agent-workspace__nav button[aria-controls$="-autonomy"]');
      await page.type('#agent-autonomy-go2','有真实发现时再分享。');
      await page.click('.agent-workspace__nav button[aria-controls$="-profile"]');
      await page.type('#agent-name-go2','同伴');
      const draftName=await page.$eval('#agent-name-go2',node=>node.value);
      await page.click('[aria-label="关闭智能体设定"]');
      await page.waitForSelector('.confirmation-dialog',{visible:true});
      await page.click('.confirmation-dialog__actions button:first-child');
      assert.equal(await page.$eval('#agent-name-go2',node=>node.value),draftName,'Cancelling close discarded the draft');
      await page.click('[aria-label="关闭智能体设定"]');
      await page.waitForSelector('.confirmation-dialog',{visible:true});
      await page.click('.confirmation-dialog__actions button:last-child');
      await page.waitForSelector('#device-agent-settings-dialog',{hidden:true});
      assert.equal(await page.$eval('#root',node=>node.inert),false);
      assert.equal(await page.$eval('[data-device-agent-settings]',node=>node===document.activeElement),true,'Close did not restore the companion button focus');
      assert.equal(await page.evaluate(()=>document.querySelector('.behavior-board__world')===__originalGraph),true,'Settings remounted the graph');
      assert.equal(await page.$eval('.behavior-board__world',node=>node.style.transform),before,'Settings lost graph zoom or pan');
      await page.click('[data-device-agent-settings]');
      await page.waitForSelector('#agent-name-go2',{visible:true});
      assert.equal(await page.$eval('#agent-name-go2',node=>node.value),draftName,'Reopening settings lost its unsaved draft');
      assert.equal(await page.$eval('#agent-autonomy-go2',node=>node.value),'有真实发现时再分享。','Category switching lost autonomous guidance');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Browsing or drafting settings saved without consent');
      await page.evaluate(()=>{window.__holdAgentSave=true;});
      await page.click('#device-agent-settings-dialog .agent-workspace__footer button[type="submit"]');
      await page.waitForFunction(()=>typeof __finishAgentSave==='function');
      assert.equal(await page.$eval('[aria-label="关闭智能体设定"]',node=>node.disabled),true,'Pending save permits closing');
      await page.keyboard.press('Escape');
      assert.equal(await page.$eval('#device-agent-settings-dialog',node=>node.getClientRects().length>0),true,'Escape closed during a pending save');
      await page.evaluate(()=>{__holdAgentSave=false;__finishAgentSave();});
      await page.waitForFunction(()=>document.querySelector('#device-agent-settings-dialog .agent-workspace__footer [role="status"]')?.textContent==='已保存');
      await page.click('[aria-label="关闭智能体设定"]');
      await page.waitForSelector('#device-agent-settings-dialog',{hidden:true});
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action)),false,'Settings invoked a physical command');
      assert.deepEqual(errors,[]);
      console.log('PASS: companion settings entry, shared modal identity, draft retention, close/save guards, focus restoration and mounted behavior canvas; retired split view and chat companion are absent.');
      return;
    }
    if(process.argv.includes('--trigger-labels')) {
      await page.setViewport({width:1440,height:1000});
      const summary=id=>page.$eval(`[data-behavior-edge="${id}"] .behavior-transition__event`,node=>node.textContent);
      const selectedEvent=()=>page.$eval('[data-behavior-focus-edge] [data-field="event"]',node=>({value:node.value,label:node.selectedOptions[0].textContent}));
      for(const [key,action,source] of [['go2','Sit','standing'],['lamp','SET_STEADY','OFF']]){
        if(key==='lamp'){
          await page.evaluate(()=>{__records=[];__proposals=[];__render('lamp');});
          await page.waitForFunction(()=>__key==='lamp' && document.querySelectorAll('[data-behavior-edge]').length===9
            && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
        }
        const labels=await page.$$eval('[data-behavior-edge] .behavior-transition__event',nodes=>nodes.map(node=>node.textContent));
        assert(labels.length && labels.every(label=>label==='用户请求'),`${key}: all untouched base controls show their manual request`);
        const editor=await openBaseAction(key,action,source),id=await page.$eval(editor,node=>node.dataset.behaviorFocusEdge);
        assert.deepEqual(await selectedEvent(),{value:'user.request',label:'用户请求'});
        await page.keyboard.press('Escape');
        assert.equal(await summary(id),'用户请求','Opening an editable native control cannot change its trigger summary');
        if(key==='lamp'){
          for(const [value,label] of [['','自动继续'],['user.request','用户请求'],['sensor.sound_detected',null]]){
            await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
            await page.waitForSelector(editor,{visible:true});
            await page.select(`${editor} [data-field="event"]`,value);
            const event=await selectedEvent();
            assert.equal(event.value,value);
            if(label)assert.equal(event.label,label);
            await page.keyboard.press('Escape');
            assert.equal(await summary(id),event.label,'Explicit continuation, user requests and sensor events share the same compact/editor meaning');
          }
        }
      }
      assert.equal(await page.evaluate(()=>__writes.length),0,'Trigger presentation and local edits never dispatch or save a command');
      await page.evaluate(()=>{
        const {card,catalog}=__fixtures.go2;
        window.__triggerRecord={teaching_id:'trigger-check',revision:1,name:'内部继续',definition:{steps:[],graph:{
          entry:'ready',terminals:['done'],nodes:[{id:'ready',field:'body_state',value:'standing'},{id:'done',field:'body_state',value:'sitting'}],
          transitions:[{id:'sit',source:'ready',target:'done',trigger:null,
            steps:[BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action==='Sit' && edge.src==='standing'))]}]}}};
        window.__triggerOriginal=JSON.stringify(__triggerRecord);
        __root.render(React.createElement('div',{style:{display:'flex',height:'100vh'}},React.createElement(BehaviorWorkspace,{
          card,catalog,record:__triggerRecord,liveState:__state,canEdit:true,onExecute:async()=>({result:'ok'})})));
      });
      await page.waitForSelector('[data-behavior-decision]');
      await page.$eval('[data-behavior-decision]',node=>node.click());
      await page.waitForSelector('[data-behavior-focus-decision] [data-field="event"]');
      assert.equal(await page.$eval('[data-behavior-focus-decision] [data-field="event"]',node=>node.value),'',
        'An internal null graph trigger keeps its automatic continuation meaning');
      assert.equal(await page.evaluate(()=>JSON.stringify(__triggerRecord)),await page.evaluate(()=>__triggerOriginal),
        'Display defaults never rewrite stored triggers');
      assert.deepEqual(errors,[]);
      console.log('PASS: native Go2/lamp trigger summaries and editors agree; explicit continuation/manual/sensor events remain distinct; stored and internal graph triggers are unchanged.');
      return;
    }
    if(process.argv.includes('--lamp-native-feedback')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{__records=[];__proposals=[];__lampState={ism:'OFF',ts:Date.now()/1000};__render('lamp');});
      await page.waitForFunction(()=>__key==='lamp' && document.querySelectorAll('[data-behavior-edge]').length===9
        && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
      await page.evaluate(()=>{
        const original=apiClient.request.bind(apiClient),notify=commandBus._presentReceipt.bind(commandBus);
        window.__nativeMode='held';window.__nativePosts=[];window.__nativeQueries=[];window.__nativeCallbacks={};
        commandBus._presentReceipt=(receipt,onReceipt)=>{
          if(receipt.task_id && onReceipt)__nativeCallbacks[receipt.task_id]=onReceipt;
          notify(receipt,onReceipt);
        };
        apiClient.request=async(url,options={})=>{
          const unit=__fixtures.lamp.card.unit_id;
          if(url===`/api/commands/${unit}`){
            const task_id='task_'+String(__nativePosts.length+1).padStart(32,'0');
            const task={task_id,mode:__nativeMode,body:structuredClone(options.body),queries:0};
            __nativePosts.push(task);
            const accepted={result:'accepted',status:'dispatched',accepted:true,task_id};
            if(task.mode==='held')return new Promise(resolve=>{window.__nativeAdmit=()=>resolve(accepted);});
            if(task.mode==='blocked')return {result:'blocked',task_id};
            return accepted;
          }
          if(url.startsWith(`/api/commands/${unit}/tasks/`)){
            const task_id=url.split('/').at(-1),task=__nativePosts.find(task=>task.task_id===task_id);
            if(!task)throw new Error('Unexpected task query '+task_id);
            __nativeQueries.push(task_id);task.queries++;
            if(task.mode==='held'){
              if(task.queries===1)return {result:'executing',task_id};
              return new Promise(resolve=>{window.__nativeFinish=()=>resolve({result:'ok',task_id});});
            }
            return task.mode==='unknown'?{result:'unknown',task_id,error:'receipt_unavailable',execution_active:false}
              :{result:'ok',task_id};
          }
          return original(url,options);
        };
        window.__nativeEdge=(action,source)=>BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog).edges
          .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action===action && choice.controlTransition.src===source)).id;
        window.__observeLamp=value=>{__lampState={ism:value,ts:Date.now()/1000};__render('lamp');};
      });
      const steady=await page.evaluate(()=>__nativeEdge('SET_STEADY','OFF'));
      const connection=id=>`[data-behavior-connection="${id}"]`;
      const play=id=>`[data-behavior-edge="${id}"] [data-behavior-play]`;
      await page.click(play(steady));
      await page.waitForSelector(`${connection(steady)}[data-transition-requested="true"]`);
      assert.equal(await page.$(`${connection(steady)} .behavior-connection-flow`),null,'Clicking or waiting for admission cannot claim execution');
      assert.equal(await page.$eval(`${connection(steady)} .behavior-connection-line`,node=>getComputedStyle(node).strokeWidth),'2px',
        'The requested conversion remains distinct while other controls are temporarily disabled');
      await page.evaluate(()=>__nativeAdmit());
      await page.waitForSelector(`${connection(steady)}[data-transition-running="true"] .behavior-connection-flow`);
      assert.equal(await page.$(`${connection(steady)} .behavior-connection-flow--completed`),null);
      await page.evaluate(()=>__nativeCallbacks[__nativePosts[0].task_id]({result:'ok',task_id:'task_'+'f'.repeat(32)}));
      assert.equal(await page.$(`${connection(steady)} .behavior-connection-flow--completed`),null,
        'A receipt for another physical task cannot complete this conversion');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'native-lamp-executing.png')});}
      await page.waitForFunction(()=>typeof __nativeFinish==='function');
      await page.evaluate(()=>{__observeLamp('ON');__nativeFinish();});
      await page.waitForSelector(`${connection(steady)}[data-transition-running="false"] .behavior-connection-flow--completed`);
      assert.equal(await page.$eval(`${connection(steady)} .behavior-connection-flow--completed`,node=>getComputedStyle(node).animationIterationCount),'1');
      await page.waitForFunction(()=>{
        const graph=BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog),id=graph.nodes.find(node=>node.value==='ON').id;
        return document.querySelector(`[data-behavior-node="${id}"]`)?.dataset.nodePhysical==='true';
      });
      assert.deepEqual(await page.evaluate(()=>[...new Set(__nativeQueries)]),await page.evaluate(()=>[__nativePosts[0].task_id]),
        'Progress queries retain the original server task ID');
      await page.waitForFunction(()=>!document.querySelector('.behavior-connection-flow--completed'));
      await page.evaluate(()=>__nativeCallbacks[__nativePosts[0].task_id]({result:'ok',task_id:__nativePosts[0].task_id}));
      assert.equal(await page.$('.behavior-connection-flow--completed'),null,'Duplicate successful receipts never replay completion');
      const off=await page.evaluate(()=>__nativeEdge('TURN_OFF','ON'));
      await page.evaluate(()=>{__nativeMode='instant';});
      await page.click(play(off));
      await page.waitForSelector(`${connection(off)}[data-transition-running="false"] .behavior-connection-flow--completed`);
      await page.evaluate(()=>__observeLamp('OFF'));
      assert.equal(await page.$eval(`${connection(off)} .behavior-connection-flow--completed`,node=>getComputedStyle(node).animationIterationCount),'1',
        'An action completing between browser frames still has a finite receipt trace');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'native-lamp-completed.png')});
      await page.waitForSelector(`${play(steady)}:not([disabled])`);
      await page.evaluate(()=>{__nativeMode='unknown';});
      await page.click(play(steady));
      await page.waitForSelector(`${connection(steady)}[data-transition-requested="false"]`);
      await page.waitForFunction(()=>__nativePosts.length===3 && !document.querySelector('.behavior-connection-flow'));
      await page.evaluate(()=>__nativeCallbacks[__nativePosts[0].task_id]({result:'executing',task_id:__nativePosts[0].task_id}));
      assert.equal(await page.$('[data-transition-running="true"]'),null,'A late old-task receipt cannot revive a newer control');
      await page.waitForSelector(`${play(steady)}:not([disabled])`);
      await page.evaluate(()=>{__nativeMode='blocked';});
      await page.click(play(steady));
      await page.waitForFunction(()=>__nativePosts.length===4 && !document.querySelector('.behavior-connection-flow')
        && !document.querySelector('[data-transition-requested="true"]'));
      assert.deepEqual(await page.evaluate(()=>__nativePosts.map(task=>task.body.action)),['SET_STEADY','TURN_OFF','SET_STEADY','SET_STEADY'],
        'Native feedback does not replace controls with Graph calls or issue an extra command');
      assert.deepEqual(errors,[]);
      console.log('PASS: native lamp command → admitted task → executing receipt → finite completion, instant results, unchanged observed state, original task IDs and no unknown/failed/duplicate/late animation.');
      return;
    }
    if(process.argv.includes('--runtime-visual')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{
        const {card,catalog}=__fixtures.go2,step=action=>BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action));
        window.__runtimeRecord={teaching_id:'runtime-board',revision:1,name:'坐下再起身',definition:{steps:[],graph:{
          entry:'ready',terminals:['done'],nodes:[{id:'ready',field:'body_state',value:'standing'},
            {id:'seated',field:'body_state',value:'sitting'},{id:'done',field:'body_state',value:'standing'}],
          transitions:[{id:'sit',source:'ready',target:'seated',steps:[step('Sit')]},
            {id:'rise',source:'seated',target:'done',steps:[step('RiseSit')]}]}}};
        window.__runtimeCall={agent_id:card.unit_id,device_epoch:'runtime-epoch',teaching_id:'runtime-board',revision:1,
          run_id:'runtime-run',training_graph_run_id:'runtime-run',training_transition_id:'sit',step_id:'runtime-run:sit:0:0',
          sequence:1,ts:10,fact_kind:'call',result_kind:'training',status:'executing'};
        window.__runtimeInitial={...__state,epoch:'runtime-epoch',connected:true,body_telemetry_fresh:true,
          body_state:'standing',life_state:'play',pending_action:null,velocity_requested:false};
        function RuntimeHarness(){
          const [value,setValue]=React.useState({mode:'base',state:__runtimeInitial,facts:[],context:{}});
          window.__setRuntime=patch=>setValue(previous=>({...previous,...patch}));
          const props={card,catalog,liveState:value.state,runFacts:value.facts,controlContext:value.context,
            canEdit:true,onControl:async()=>({result:'ok'}),onExecute:async()=>({result:'ok'}),
            velocityControl:{phase:'idle',start:async()=>({result:'accepted'}),stop:async()=>({result:'ok'})}};
          return React.createElement('div',{style:{display:'flex',height:'100vh',width:'100%'}},
            value.mode==='parent'?React.createElement('section',{className:'behavior-workspace'},React.createElement(StatechartParentScene,{
              ...props,records:[__runtimeRecord],path:[__runtimeRecord],onBack(){},
              layout:statechartParentLayout(__runtimeRecord,'sit',{x:0,y:0,width:400,height:180})}))
            :React.createElement(BehaviorWorkspace,{...props,key:value.mode,record:value.mode==='graph'?__runtimeRecord:null}));
        }
        __root.render(React.createElement(RuntimeHarness));
      });
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node].is-live').length===2
        && document.querySelector('.behavior-board')?.getAttribute('aria-busy')!=='true');
      const current=await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>({current:node.dataset.nodePhysical==='true',
        border:getComputedStyle(node).borderColor,background:getComputedStyle(node).backgroundColor,
        badge:getComputedStyle(node,'::after').content})));
      assert(current.filter(node=>node.current).every(node=>node.badge.includes('当前')));
      assert.notEqual(current.find(node=>node.current).background,current.find(node=>!node.current).background);
      assert.notEqual(current.find(node=>node.current).border,current.find(node=>!node.current).border);
      await checkConnectionAvailability();
      const available=await page.$$eval('[data-behavior-edge].is-available',nodes=>nodes.map(node=>getComputedStyle(node).borderColor));
      assert(available.length,'Usable conversions emphasize their action cards as well as their paths');
      const sitId=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).edges
        .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action==='Sit' && choice.controlTransition.src==='standing')).id);
      const pending={request_id:'physical-action',command:'Sit',source_state:'standing',phase:'executing'};
      await page.evaluate(pending=>__setRuntime({state:{...__runtimeInitial,body_state:null,pending_action:pending}}),pending);
      await page.waitForSelector(`[data-behavior-connection="${sitId}"] .behavior-connection-flow`);
      const flow=await page.$eval(`[data-behavior-connection="${sitId}"]`,node=>({
        paths:[...node.querySelectorAll('.behavior-connection-flow')].map(path=>path.getAttribute('d')),
        routes:[...node.querySelectorAll('.behavior-connection-line')].map(path=>path.getAttribute('d')),
        animation:getComputedStyle(node.querySelector('.behavior-connection-flow')).animationName,
        offset:getComputedStyle(node.querySelector('.behavior-connection-flow')).strokeDashoffset}));
      assert.deepEqual(flow.paths,flow.routes,'Running overlays follow the existing orthogonal paths exactly');
      assert.equal(flow.animation,'behavior-connection-travel');
      await page.waitForFunction(({sitId,offset})=>getComputedStyle(document.querySelector(`[data-behavior-connection="${sitId}"] .behavior-connection-flow`)).strokeDashoffset!==offset,{}, {sitId,offset:flow.offset});
      assert.equal(await page.$$eval('[data-behavior-node][data-node-physical="true"]',nodes=>nodes.length),1,
        'A moving transition never fabricates a body posture');
      assert.equal(await page.$$eval('[data-behavior-connection] .behavior-connection-flow',nodes=>nodes.some(node=>node.textContent.trim())),false,
        'Execution adds directional color only, without a text label');
      for(const phase of ['accepted','timeout','stop_requested_unconfirmed']){
        await page.evaluate(({pending,phase})=>__setRuntime({state:{...__runtimeInitial,body_state:null,pending_action:{...pending,phase}}}),{pending,phase});
        await page.waitForFunction(()=>!document.querySelector('.behavior-connection-flow'));
      }
      await page.evaluate(pending=>__setRuntime({state:{...__runtimeInitial,pending_action:pending},context:{offline:true}}),pending);
      await page.waitForFunction(()=>!document.querySelector('.behavior-connection-flow') && !document.querySelector('[data-node-physical="true"]'));
      await page.evaluate(()=>__setRuntime({mode:'graph',context:{},state:__runtimeInitial,facts:[__runtimeCall]}));
      await page.waitForSelector('[data-behavior-connection="sit"] .behavior-connection-flow');
      assert.equal(await page.$$eval('.behavior-decision-input[data-transition-running="true"] .behavior-connection-flow',nodes=>nodes.length),1,
        'Only the shared input of the executing branch carries the same directional cue');
      assert.equal(await page.$eval('[data-behavior-node="seated"]',node=>node.dataset.nodePhysical),'false');
      await page.$eval('[data-behavior-edge="sit"]',node=>node.click());
      await page.keyboard.press('Escape');
      await page.waitForSelector('[data-behavior-connection="sit"].is-selected .behavior-connection-flow');
      await page.emulateMediaFeatures([{name:'prefers-reduced-motion',value:'reduce'}]);
      assert.equal(await page.$eval('.behavior-connection-flow',node=>getComputedStyle(node).animationName),'none');
      assert(await page.$('.behavior-connection-flow'),'Reduced motion retains a static running-path cue');
      await page.emulateMediaFeatures([{name:'prefers-reduced-motion',value:'no-preference'}]);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'runtime-graph-desktop.png')});}
      await page.evaluate(()=>__setRuntime({facts:[__runtimeCall,{...__runtimeCall,fact_kind:'result',status:'ok',sequence:2,ts:11}]}));
      await page.waitForFunction(()=>!document.querySelector('.behavior-connection-flow') && document.querySelector('[data-behavior-node="seated"].is-flow-current'));
      assert.equal(await page.$$eval('[data-behavior-node].is-flow-current',nodes=>nodes.length),1,
        'Repeated physical states never turn into multiple logical flow positions');
      assert.equal(await page.$eval('[data-behavior-node="seated"]',node=>node.dataset.nodePhysical),'false');
      await page.evaluate(()=>__setRuntime({mode:'parent',facts:[__runtimeCall]}));
      await page.waitForSelector('[data-parent-transition="sit"] .behavior-connection-flow');
      assert.equal(await page.$$eval('[data-parent-state][data-node-physical="true"]',nodes=>nodes.length),2,
        'Expanded parents retain the same observed-state decoration');
      await page.evaluate(()=>__setRuntime({mode:'base',facts:[],state:__runtimeInitial}));
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node].is-live').length===2 && document.querySelector('.behavior-board')?.getAttribute('aria-busy')!=='true');
      await page.click('[aria-label="适应完整状态机"]');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'runtime-current-desktop.png')});
      await page.setViewport({width:390,height:844});
      await page.waitForFunction(()=>document.documentElement.scrollWidth<=innerWidth);
      assert.equal(await page.$$eval('[data-behavior-node].is-live',nodes=>nodes.length),2);
      assert.deepEqual(errors,[]);
      console.log('PASS: observed-state hierarchy, paired card/path availability, directional execution without text, receipts/unknown/offline, selection, reduced motion and nested parents.');
      return;
    }
    if(process.argv.includes('--capabilities')) {
      for(const width of [1440,390])for(const key of ['go2','lamp']) {
        await page.setViewport({width,height:1000});
        await page.evaluate(key=>__render(key),key);
        await page.waitForFunction(()=>document.querySelector('[data-capability-tab="states"][aria-selected="true"]'));
        const toggle='.behavior-shelf__heading button';
        if(await page.$eval(toggle,node=>node.getAttribute('aria-expanded')==='false'))await page.click(toggle);
        await checkStateVisuals(key);
        const stateGroups=await page.$$eval('.behavior-state-group',nodes=>nodes.map(node=>({
          region:node.dataset.stateRegion,label:node.getAttribute('aria-label'),separator:getComputedStyle(node).borderLeftStyle,
          top:node.getBoundingClientRect().top,
          cardTops:[...node.querySelectorAll('[data-behavior-capability]')].map(item=>item.getBoundingClientRect().top),
          fields:[...node.querySelectorAll('[data-behavior-capability]')].map(item=>item.dataset.behaviorCapability.split(':')[0])})));
        if(key==='go2'){
          assert.deepEqual(stateGroups.map(group=>group.region),['body','life']);
          assert.deepEqual(stateGroups.map(group=>group.label),['身体','行为']);
          assert.equal(stateGroups[1].separator,'dashed','Parallel state dimensions have a quiet dashed boundary');
          assert(Math.abs(stateGroups[0].top-stateGroups[1].top)<1,'State groups share one row with a vertical divider');
          const cardTops=stateGroups.flatMap(group=>group.cardTops);
          assert(Math.max(...cardTops)-Math.min(...cardTops)<1,'All state cards stay on the same row at desktop and mobile widths');
          assert(stateGroups.every(group=>new Set(group.fields).size===1),'A state group never mixes physical and behavior facts');
        }else assert.deepEqual(stateGroups,[],'A single device state dimension needs no extra group divider');
        await checkMaterialEdges();
        if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
          await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`capabilities-${key}-${width}.png`)});}
        await page.click('[data-capability-tab="events"]');
        const target=key==='go2'?'.behavior-shelf [data-behavior-capability="group:vision"] select'
          :'.behavior-shelf [data-behavior-capability="system.timer"] select[data-field="kind"]';
        await page.waitForSelector(target,{visible:true});
        await checkMaterialEdges();
        assert.deepEqual(await page.$$eval('.behavior-shelf [role="tabpanel"]:not([hidden]) select',nodes=>
          nodes.filter(node=>node.disabled).map(node=>node.getAttribute('aria-label'))),[],
          'Base event parameters stay editable before selecting a transition');
        const before=await page.$eval(target,node=>node.value);
        // Use real pointer/keyboard events: page.select would also change a disabled select.
        await page.click(target);
        await page.keyboard.press('ArrowDown');await page.keyboard.press('Enter');
        await page.waitForFunction(({target,before})=>document.querySelector(target).value!==before,{}, {target,before});
        assert.equal(await page.$('[aria-label="保存状态机"],.behavior-notice--error'),null,
          'Preparing event parameters does not modify the base state machine');
        await page.click('[data-capability-tab="actions"]');
        await checkMaterialEdges();
        assert.deepEqual(await page.$$eval('.behavior-shelf [role="tabpanel"]:not([hidden]) select',nodes=>
          nodes.filter(node=>node.disabled).map(node=>node.getAttribute('aria-label'))),[]);
        assert.equal(await page.evaluate(()=>__writes.length),0,'Browsing capabilities never saves or executes');
      }
      assert.deepEqual(errors,[]);
      console.log('PASS: robot/lamp state glyphs match shelf and canvas; desktop/mobile materials have uniform borders/corners without resting shadows; event dropdowns respond without writes.');
      return;
    }
    await page.click('[data-capability-tab="actions"]');
    const actionShelf=await page.evaluate(()=>{
      const {card,catalog}=__fixtures[__key],capabilities=BehaviorDraft.capabilities(card,catalog);
      return {expected:[...capabilities.actions,...capabilities.skills].map(item=>({id:item.id,kind:item.kind})),
        actual:[...document.querySelectorAll('[role="tabpanel"]:not([hidden]) [data-behavior-capability]')]
          .map(node=>({id:node.dataset.behaviorCapability,kind:node.classList.contains('behavior-capability--skill')?'skill':'action'}))};
    });
    assert.deepEqual(actionShelf.actual,actionShelf.expected,'The Actions category retains every native action and skill with its original kind');
    const actionRow=await page.$eval('.behavior-shelf__items--actions',node=>({wrap:getComputedStyle(node).flexWrap,
      overflow:getComputedStyle(node).overflowX,rows:[...new Set([...node.children].map(child=>child.offsetTop))]}));
    assert.equal(actionRow.wrap,'nowrap');assert.equal(actionRow.overflow,'auto');
    assert.equal(actionRow.rows.length,1,'Actions remain on one horizontally scrollable row');
    const previousCapabilityTab=await page.$eval('[data-capability-tab][aria-selected="true"]',node=>node.dataset.capabilityTab);
    await page.click('[data-capability-tab="events"]');
    await page.waitForSelector('.behavior-shelf [data-behavior-capability="manual"]',{visible:true});
    assert.equal(await page.$eval('.behavior-shelf [data-behavior-capability="manual"] .behavior-capability__label',node=>node.textContent),'用户请求',
      'User requests remain available in the device capability shelf');
    await page.click(`[data-capability-tab="${previousCapabilityTab}"]`);
    assert.equal(await page.$('.behavior-transition--observation,[data-behavior-observation]'),null,
      'Device feedback must not appear as an authoring card');
    assert.equal(await page.$('.behavior-optional'),null,'All editable parameters are directly visible');
    const nativeCompactStyle=await page.$eval('[data-behavior-edge].behavior-transition--compact:not(.is-selected)',node=>{
      const style=getComputedStyle(node);
      return Object.fromEntries(['height','minHeight','borderRadius','borderTopWidth','paddingTop','paddingBottom'].map(key=>[key,style[key]]));
    });
    assert.equal(await page.$eval('.teaching-library__toggle',node=>node.getAttribute('aria-expanded')),'true');
    assert.equal(await page.$('.device-overview__stop'),null,'The retired custom stop button is absent');
    assert.equal(await page.$$eval('[data-direct-control]',nodes=>nodes.some(node=>node.textContent.includes('紧急制停'))),false,
      'Safety commands must not enter the board action groups');
    const lifeTopology=await page.evaluate(()=>{
      const machine=__fixtures.go2.card.state_machine;
      const snapshots=['idle','rest','explore','play'];
      return snapshots.map(life_state=>{
        const state={...__state,life_state,available_life_actions:['request_rest','wake','start_explore','stop_explore']};
        const graph=stateBoardTopology(machine,state);
        const modeRegions=machine.regions.filter(region=>region.transitions.some(edge=>edge.action==='LIFE'));
        const ids=new Set(modeRegions.map(region=>region.id));
        const edges=graph.edges.filter(edge=>edge.transition.action==='LIFE');
        return {life_state,nodes:graph.nodes.filter(node=>ids.has(node.region.id)).map(node=>node.id).sort(),
          edges:edges.filter(edge=>edge.active).map(edge=>({action:edge.transition.params.action,src:edge.src,dst:edge.dst}))};
      });
    });
    for(const snapshot of lifeTopology){
      assert.deepEqual(snapshot.nodes,['life:explore','life:idle','life:play','life:rest']);
      for(const edge of snapshot.edges)assert(!edge.src.startsWith('body:')&&!edge.dst.startsWith('body:'),
        'Behavior transitions stay within their own parallel region');
    }
    const activeIdle=lifeTopology[0].edges;
    assert(activeIdle.some(edge=>edge.action==='request_rest'&&edge.src==='life:idle'&&edge.dst==='life:rest'));
    assert(activeIdle.some(edge=>edge.action==='start_explore'&&edge.src==='life:idle'&&edge.dst==='life:explore'));
    assert(lifeTopology[1].edges.some(edge=>edge.action==='wake'&&edge.src==='life:rest'&&edge.dst==='life:idle'));
    assert(lifeTopology[2].edges.some(edge=>edge.action==='stop_explore'&&edge.src==='life:explore'&&edge.dst==='life:idle'));
    assert.equal(await page.$('.device-overview__mode-options'),null,'Behavior controls live only inside the base state machine');
    assert.deepEqual(await page.$$eval('[data-behavior-region]',nodes=>nodes.map(node=>node.dataset.behaviorRegion).sort()),['body','life']);
    assert.equal(await page.$$eval('[data-behavior-node]',nodes=>nodes.length),8,'The base board contains exactly eight states');
    assert.equal(await page.$$eval('[data-behavior-node].is-live',nodes=>nodes.length),2,'Both parallel regions have an independently highlighted current state');
    console.log('PASS: real product loader, no feedback cards or collapsed parameters, no custom stop and no entry side effects.');
    if(process.argv.includes('--orthogonal')) {
      const summaries=await page.evaluate(()=>{
        const graph=BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog);
        return graph.edges.map(edge=>{
          const element=document.querySelector(`[data-behavior-edge="${edge.id}"]`);
          const control=edge.controlTransition;
          return {action:control.action==='LIFE'?control.params.action:control.action,
            event:element?.querySelector('.behavior-transition__event')?.textContent,
            actionLabel:element?.querySelector('.behavior-transition__action')?.textContent,
            separators:element?.querySelectorAll('.behavior-transition__divider').length};
        });
      });
      for(const summary of summaries){
        assert.equal(summary.event,'用户请求','Every executable base transition shows its manual trigger: '+summary.action);
        assert(summary.actionLabel?.trim(),'Every executable base transition shows its action');
        assert.equal(summary.separators,1,'Every base control uses the same event/action format');
      }
      for(const action of ['Move','StopMove','start_explore','stop_explore','Hello','request_rest'])
        assert(summaries.some(summary=>summary.action===action),'The summary check covers '+action);
      for(const width of [1440,390]){
        await page.setViewport({width,height:width===1440?1000:844});
        const arrangement=await page.evaluate(()=>{
          const graph=BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog),measured={};
          for(const edge of graph.edges){const element=document.querySelector(`[data-behavior-edge="${edge.id}"]`);
            measured[edge.id]={width:element.offsetWidth,height:element.offsetHeight};}
          const regions=Object.fromEntries(['body_state','life_state'].map(field=>{
            const nodes=graph.nodes.filter(node=>node.field===field),ids=new Set(nodes.map(node=>node.id));
            const relations=graph.edges.concat(graph.links).filter(edge=>ids.has(edge.source));
            const boxes=nodes.map(node=>{const el=document.querySelector(`[data-behavior-node="${node.id}"]`);
              return {value:node.value,x:parseFloat(el.style.left),y:parseFloat(el.style.top),width:el.offsetWidth,height:el.offsetHeight};});
            const states=boxes.map(box=>({value:box.value,x:box.x+box.width/2,y:box.y+box.height/2}));
            for(const edge of graph.edges.filter(edge=>ids.has(edge.source))){const el=document.querySelector(`[data-behavior-edge="${edge.id}"]`);
              boxes.push({x:parseFloat(el.style.left),y:parseFloat(el.style.top),...measured[edge.id]});}
            for(const edge of relations){const box=document.querySelector(`[data-behavior-connection="${edge.id}"]`).getBBox();
              boxes.push({x:box.x,y:box.y,width:box.width,height:box.height});}
            const x=Math.min(...boxes.map(box=>box.x)),y=Math.min(...boxes.map(box=>box.y));
            return [field,{nodes:states,relations:relations.length,bounds:{x,y,
              width:Math.max(...boxes.map(box=>box.x+box.width))-x,height:Math.max(...boxes.map(box=>box.y+box.height))-y}}];
          }));return {regions,measured};
        });
        const life=arrangement.regions.life_state,body=arrangement.regions.body_state;
        const state=value=>life.nodes.find(node=>node.value===value),hub=state('play');
        assert.equal(state('idle').y,hub.y);assert.equal(state('explore').y,hub.y);
        assert(state('idle').x<hub.x && state('explore').x>hub.x,'Interaction is the center between standby and exploration');
        assert.equal(state('rest').x,hub.x);assert(state('rest').y>hub.y,'Rest stays below the interaction hub');
        assert.equal(life.relations,11,'The complete current Card retains every behavior conversion and observation link');
        assert(life.bounds.height<=650 && life.bounds.width*life.bounds.height<=body.bounds.width*body.bounds.height*1.8,
          'The measured behavior region remains comparable in size to the original body region');
        if(width===1440 && process.env.SSM_LAYOUT_METRICS)fs.writeFileSync(process.env.SSM_LAYOUT_METRICS,JSON.stringify(arrangement,null,2));
        const publish=async(life,body)=>{
          await page.evaluate(({life,body})=>{
            Object.assign(__state,{life_state:life,body_state:body,body_telemetry_fresh:true});__state.revision++;
            for(const source of __sources)if(!source.closed && source.url.includes('connection/stream'))
              source.onmessage?.({data:JSON.stringify(__state)});
          },{life,body});
          await page.waitForFunction(({life,body})=>{
            const graph=BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog);
            return [[life,'life_state'],[body,'body_state']].every(([value,field])=>{
              const node=graph.nodes.find(node=>node.field===field&&node.value===value);
              return document.querySelector(`[data-behavior-node="${node.id}"]`)?.classList.contains('is-live');
            });
          },{},{life,body});
        };
        await publish('rest','standing');
        await publish('explore','sitting');
        await publish('play','lying');
        await publish('idle','standing');
        assert.equal(await page.$('.device-overview__mode-options'),null);
        assert.equal(await page.$$eval('[data-behavior-node]',nodes=>nodes.length),8);
        assert(await page.$$eval('[data-behavior-region]',nodes=>nodes.length===2 && nodes.every(node=>{
          const style=getComputedStyle(node);return style.whiteSpace==='nowrap' && node.getBoundingClientRect().height
            <=parseFloat(style.lineHeight)*Number(node.closest('.behavior-board__world').style.transform.match(/scale\(([^)]+)\)/)?.[1] || 1)+1;
        })),'Parallel-region labels stay on one horizontal line inside the narrow transformed world');
        assert.equal(await page.evaluate(()=>__writes.length),0,'Changing either observed region never issues a command');
        if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
          await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`orthogonal-${width}.png`)});}
      }
      const id=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).edges
        .find(edge=>edge.controlTransition.params?.action==='start_explore').id);
      await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
      const execute=`.behavior-board__focus-content:has([data-behavior-focus-edge="${id}"]) [data-behavior-play]`;
      await page.waitForSelector(`${execute}:not([disabled])`);
      await page.$eval(execute,node=>node.click());
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='LIFE'&&write.body.params.action==='start_explore'));
      assert.deepEqual(errors,[]);
      console.log('PASS: desktop/mobile eight-state canvas, simultaneous rest/exploration/interaction body observations, and exploration control through the existing command boundary.');
      return;
    }
    if(process.argv.includes('--statechart-visual')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{
        const catalog=__fixtures.go2.catalog;
        __records=[['wave','礼貌致意','Hello'],['sit','安静陪伴','Sit']].map(([teaching_id,name,action])=>{
          const edge=catalog.transitions.find(item=>item.action===action&&item.src==='standing');
          const before=catalog.transitions.find(item=>item.action==='Stretch'&&item.src==='standing');
          return {teaching_id,name,unit_id:'go2',revision:1,desired_status:'enabled',loaded_revision:1,load_status:'loaded',
            capability_hash:catalog.hash,definition:BehaviorDraft.reusableDefinition(BehaviorDraft.definitionFor([BehaviorDraft.stepFor(before),BehaviorDraft.stepFor(edge)]))};
        });
        __policies=[{policy_id:'greeting',unit_id:'go2',revision:1,name:'主人互动',desired_status:'enabled',valid:true,
          definition:{trigger:{event_id:'vision.person_presence',where:{detected:true}},mode:'agent',instructions:'根据当次观察选择互动方式',
            candidates:__records.map((record,index)=>({teaching_id:record.teaching_id,revision:1,conditions:[],situation:index?'需要安静陪伴时':'适合主动致意时'}))}}];
        __emit({type:'training.updated',unit_id:'go2'});
      });
      await page.waitForSelector('[data-workboard-policy-projection="greeting"]');
      await page.click('[data-workboard-policy-projection="greeting"]');
      const canvas='.device-workspace-panel:not([hidden])';
      await page.waitForFunction(()=>document.querySelectorAll('.device-workspace-panel:not([hidden]) [data-behavior-node]').length>=3);
      assert.equal(await page.$(`${canvas} [aria-label="保存编排"]`),null,'Opening an unchanged board does not show Save');
      const rename=async(label,name)=>{
        await page.click(`${canvas} [aria-label="${label}"]`);
        await page.keyboard.down('Control');await page.keyboard.press('KeyA');await page.keyboard.up('Control');
        await page.keyboard.type(name);await page.keyboard.press('Enter');
      };
      await rename('编排名称','新的互动白板');
      await page.waitForSelector(`${canvas} [aria-label="保存编排"]`);
      await rename('编排名称','主人互动');
      await page.waitForFunction(()=>!document.querySelector('.device-workspace-panel:not([hidden]) [aria-label="保存编排"]'));
      assert.deepEqual(await page.$$eval('[data-workboard-library-row="policy:greeting"] [data-workboard-behavior-link]',nodes=>nodes.map(node=>node.textContent)),['礼貌致意','安静陪伴']);
      assert.equal(await page.$('[aria-label="行为资源"] .teaching-library__relations'),null);
      assert.equal(await page.$(`${canvas} .response-eyebrow,${canvas} .statechart-save-first`),null);
      assert.equal(await page.$(`${canvas} [data-response-candidate]`),null,'Statechart branches are transitions and composite regions rather than candidate cards');
      assert.equal(await page.$(`${canvas} [data-response-node="event"]`),null,'Triggers are attached to state transitions');
      const boardTransitions=await page.$$eval(`${canvas} [data-behavior-edge].behavior-transition--compact`,nodes=>nodes.map(node=>{
        const style=getComputedStyle(node);
        return {style:Object.fromEntries(['height','minHeight','borderRadius','borderTopWidth','paddingTop','paddingBottom'].map(key=>[key,style[key]])),
          text:node.textContent,extra:!!node.querySelector('.behavior-entry-status,.behavior-flow-marker,.behavior-branch-condition')};
      }));
      assert.equal(boardTransitions.length,2);
      for(const card of boardTransitions){
        assert.deepEqual(card.style,nativeCompactStyle,'Whiteboard transitions use the native compact card dimensions and border treatment');
        assert.equal(card.extra,false,'Whiteboard transitions do not stack entry, completion or branch explanation rows');
        assert(!card.text.includes('自动启动入口') && !card.text.includes('行为：'),'Whiteboard labels omit internal entry wording and redundant prefixes');
      }
      assert.equal(await page.evaluate(()=>__writes.length),0,'Opening an existing statechart never executes or rewrites it');
      await page.waitForFunction(()=>!document.querySelector('.device-workspace-panel:not([hidden]) .behavior-board[aria-busy="true"]'));
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'statechart-desktop.png')});}
      await page.setViewport({width:390,height:844});
      await rename('编排名称','一个比较长的互动编排名称');
      await page.waitForSelector(`${canvas} [aria-label="保存编排"]`);
      const mobileHeader=await page.$eval(`${canvas} .behavior-board__heading`,node=>{
        const input=node.querySelector('input').getBoundingClientRect(),save=node.querySelector('button').getBoundingClientRect();
        return {inputRight:input.right,saveLeft:save.left,saveRight:save.right};
      });
      assert(mobileHeader.inputRight<=mobileHeader.saveLeft && mobileHeader.saveRight<=390,'The mobile header keeps the name and save button separate and visible');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'statechart-mobile.png')});
      await rename('编排名称','主人互动');
      await page.waitForFunction(()=>!document.querySelector('.device-workspace-panel:not([hidden]) [aria-label="保存编排"]'));
      await page.setViewport({width:1440,height:1000});
      await page.$eval(`${canvas} button[data-behavior-call="wave"],${canvas} [data-behavior-call="wave"] button`,node=>node.click());
      await page.waitForSelector(`${canvas} [data-statechart-composite="wave"]`);
      assert((await page.$$(`${canvas} [data-parent-state]`)).length>=3,
        'Expanding a shared child retains its outer states and connections in the same canvas');
      const parentIcons=await page.$$eval(`${canvas} [data-parent-state]`,nodes=>nodes.map(node=>({
        id:node.dataset.parentState,icon:node.querySelector('[data-state-icon]')?.dataset.stateIcon,
        borders:['Top','Right','Bottom','Left'].map(side=>getComputedStyle(node)[`border${side}Width`]),
        shadow:getComputedStyle(node).boxShadow})));
      for(const node of parentIcons){
        assert(node.icon && node.icon!=='generic',`The nested parent retains the declared state icon: ${node.id}`);
        assert.deepEqual(node.borders,['1px','1px','1px','1px']);
        assert.equal(node.shadow,'none');
      }
      await page.waitForFunction(()=>!document.querySelector('.device-workspace-panel:not([hidden]) .behavior-board[aria-busy="true"]'));
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'statechart-child.png')});
      assert.equal(await page.evaluate(()=>__writes.length),0,'Expanding a child never executes or rewrites it');
      assert.equal(await page.$(`${canvas} .behavior-save`),null,'Opening an unchanged shared behavior does not show Save');
      await rename('行为名称','新的礼貌致意');
      await page.waitForSelector(`${canvas} .behavior-save`);
      assert.equal(await page.$$eval(`${canvas} .behavior-save`,nodes=>nodes.length),1,'Editing a shared behavior shows one save button');
      assert.equal(await page.$(`${canvas} .statechart-composite-frame footer,${canvas} .behavior-call-boundary`),null);
      await page.click(`${canvas} .behavior-save`);
      await page.waitForFunction(()=>__writes.some(write=>write.url==='/api/training/board/save'));
      assert.equal(await page.evaluate(()=>__writes.find(write=>write.url==='/api/training/board/save').body.teaching_id),'wave',
        'The visible save button saves the edited shared behavior');
      await page.waitForFunction(()=>!document.querySelector('.device-workspace-panel:not([hidden]) .behavior-save'));
      await page.click(`${canvas} .workspace-heading-path button`);
      await page.waitForSelector(`${canvas} [aria-label="编排名称"]`);
      await page.$eval(`${canvas} [data-behavior-decision]`,node=>node.click());
      // Editors may attach to the viewport when the canvas is short.
      const focus='[data-behavior-focus-edge]';
      const decision='[data-behavior-focus-decision]';
      await page.waitForSelector(`${decision} [aria-label="响应决策"]`,{visible:true});
      assert.equal(await page.$(focus),null,'Selecting a decision never opens its first candidate');
      assert.equal(await page.$(`${decision} .behavior-execution`),null,'Shared decisions do not edit candidate actions');
      assert.equal((await page.$$(`${decision} [data-behavior-branch]`)).length,2);
      const oldDecision=await page.$eval(decision,node=>node.dataset.behaviorFocusDecision);
      const decisionSource=oldDecision.slice(0,oldDecision.indexOf(':'));
      await page.select(`${decision} [aria-label="触发事件"]`,'sensor.sound_detected');
      await page.waitForFunction(old=>document.querySelector('[data-behavior-focus-decision]')?.dataset.behaviorFocusDecision!==old,{},oldDecision);
      assert.equal((await page.$$(`${decision} [data-behavior-branch]`)).length,2,'Changing a shared trigger retains the whole candidate group');
      assert.equal((await page.$$(`${canvas} [data-behavior-decision][data-decision-selected="true"]`)).length,1,
        'The decision remains selected after its trigger changes its group key');
      await page.select(`${decision} [aria-label="触发事件"]`,'group:vision');
      await page.$eval(`${decision} [data-behavior-branch="transition_0_1_0"]`,node=>node.click());
      await page.waitForSelector('[data-behavior-focus-edge="transition_0_1_0"]');
      assert.equal(await page.$(`${focus} [aria-label="触发事件"]`),null,'A candidate cannot edit the shared trigger');
      assert.equal(await page.$(`${focus} [aria-label="响应决策"]`),null,'A candidate cannot edit shared selection settings');
      assert.equal(await page.$eval('.workspace-transition-heading .behavior-execute',node=>node.disabled),true,'Referenced behavior tests retain parent execution ownership');
      const writesBeforeBranch=await page.evaluate(()=>__writes.length);
      assert.equal(await page.$(`${focus} [aria-label="编辑共享触发与决策"]`),null,'Execution cards provide no reverse navigation to decisions');
      await openDecisionForSource(decisionSource);
      await page.click(`${decision} [aria-label="添加响应"]`);
      await page.waitForSelector(`${focus} [aria-label="响应动作"]`);
      const action=await page.$$eval(`${focus} [aria-label="响应动作"] option`,nodes=>nodes.find(node=>node.textContent==='挥手').value);
      await page.select(`${focus} [aria-label="响应动作"]`,action);
      await page.waitForFunction(()=>document.querySelector('[data-behavior-focus-edge]')?.getAttribute('data-step-count')==='1');
      const newBranch=await page.$eval(focus,node=>node.dataset.behaviorFocusEdge);
      await openDecisionForSource(decisionSource);
      assert.equal((await page.$$(`${decision} [data-behavior-branch]`)).length,3);
      await page.select(`${decision} [aria-label="响应决策"]`,'conditions');
      await page.$eval(`${decision} [data-behavior-branch="${newBranch}"]`,node=>node.click());
      await page.waitForFunction(()=>document.querySelector('[data-behavior-focus-edge] .response-conditions')?.textContent.includes('本响应的条件'));
      const addCondition=await page.$(`${focus} .response-conditions button`);await addCondition.click();
      await page.waitForSelector(`${focus} [aria-label="条件 1 的状态"]`);
      assert.equal(await page.evaluate(()=>__writes.length),writesBeforeBranch,'Branch editing never saves or executes physical actions');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'statechart-branch-editor.png')});
      await page.setViewport({width:390,height:844});
      await page.waitForSelector('.workbench-modal-portal [data-behavior-focus-edge]');
      const branchEditor=await page.$eval('.workbench-modal-portal [data-behavior-focus-edge]',node=>{const rect=node.getBoundingClientRect();return {left:rect.left,right:rect.right};});
      assert(branchEditor.left>=0 && branchEditor.right<=390,'Branch controls remain inside the mobile viewport');
      assert.equal(await page.$('.workbench-modal-portal [aria-label="触发事件"]'),null,'Mobile candidates also keep shared events outside their editor');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'statechart-branch-editor-mobile.png')});
      await openDecisionForSource(decisionSource);
      const eventControl=await page.$eval('.workbench-modal-portal [aria-label="触发事件"]',node=>{const rect=node.getBoundingClientRect();return {left:rect.left,right:rect.right,fontSize:getComputedStyle(node).fontSize};});
      assert(eventControl.left>=0 && eventControl.right<=390,'The shared event selector fits the mobile decision sheet');
      assert.equal(eventControl.fontSize,'16px','Mobile event controls retain readable touch sizing');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'statechart-decision-editor-mobile.png')});
      await page.setViewport({width:1440,height:1000});
      await page.waitForSelector(decision);
      await page.keyboard.press('Escape');
      await page.waitForFunction(()=>!document.querySelector('[data-behavior-focus-edge],[data-behavior-focus-decision]'));
      assert.equal((await page.$$(`${canvas} .behavior-transition--branch`)).length,3,'Every candidate remains visible as an actual canvas branch');
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'statechart-three-branches.png')});
      await page.focus('[data-workboard-library-item="policy:greeting"]');await page.keyboard.press('ArrowLeft');
      await page.waitForFunction(()=>{
        const button=document.querySelector('[data-workboard-delete="policy:greeting"]'),rect=button.getBoundingClientRect();
        return document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2)===button;
      });
      await page.click('[data-workboard-delete="policy:greeting"]');
      await page.waitForSelector('[role="dialog"][aria-labelledby="teaching-navigation-title"]');
      await page.$$eval('[role="dialog"][aria-labelledby="teaching-navigation-title"] button',nodes=>nodes.find(node=>node.textContent==='放弃').click());
      await page.waitForSelector('[role="dialog"][aria-label="删除编排"]');
      assert.equal(await page.evaluate(()=>__writes.filter(write=>write.url.startsWith('/api/response-policies/')).length),0,
        'Opening the deletion confirmation does not delete anything');
      await page.click('[role="dialog"][aria-label="删除编排"] .btn--danger');
      await page.waitForFunction(()=>!document.querySelector('[data-workboard-library-item="policy:greeting"]'));
      assert.equal(await page.evaluate(()=>__writes.find(write=>write.url==='/api/response-policies/greeting').body.expected_revision),1);
      assert.equal(await page.evaluate(()=>__records.some(record=>record.teaching_id==='wave' && record.desired_status!=='removed')),true,
        'Removing a board projection retains shared behaviors');
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior')),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: desktop/mobile statecharts, visible branch lists, branch switching and creation, inline conditions, shared-behavior save and board deletion without execution.');
      return;
    }
    if(process.argv.includes('--teaching-bundle')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{
        const catalog=__fixtures.go2.catalog;
        const definition=action=>BehaviorDraft.definitionFor([BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action && edge.src==='standing'))]);
        const pending=__preview(definition('Dance1'));
        const bundle=__proposals.find(item=>item.proposal_id===pending.proposal_id);
        bundle.source_text='灯闪烁时选择跳舞或挥手';
        bundle.behaviors[0].after.name='跳舞';bundle.request.behaviors[0].name='跳舞';
        const wave={...structuredClone(bundle.behaviors[0].after),teaching_id:'wave',name:'挥手',definition:{...definition('Hello'),reusable:true}};
        bundle.behaviors.push({key:'wave',operation:'create',expected_revision:0,before:null,after:wave});
        bundle.request.behaviors.push({key:'wave',operation:'create',expected_revision:0,name:'挥手',definition:BehaviorDraft.authorDefinition(wave.definition)});
        const policy={policy_id:'response',unit_id:'go2',revision:1,name:'灯闪烁时智能回应',desired_status:'enabled',
          definition:{trigger:{event_id:'device.state_changed',where:{source_unit_id:__fixtures.lamp.card.unit_id,state_field:'ism',value:'BLINKING'}},
            mode:'agent',instructions:'按当前可信情境选择',candidates:bundle.behaviors.map(change=>({
              teaching_id:change.after.teaching_id,revision:1,conditions:[],situation:''}))}};
        bundle.policies=[{operation:'create',expected_revision:0,before:null,after:policy}];
        bundle.request.policies=[{operation:'create',expected_revision:0,name:policy.name,desired_status:'enabled',
          definition:{...structuredClone(policy.definition),candidates:bundle.behaviors.map(change=>({behavior_key:change.key,conditions:[],situation:''}))}}];
        __emit({type:'training.proposed',unit_id:'go2',proposal_id:bundle.proposal_id});
      });
      await page.waitForSelector('[data-training-bundle="proposal_1"] [data-training-policy="response"]');
      const text=await page.$eval('[data-training-bundle="proposal_1"]',node=>node.textContent);
      for(const label of ['行为：跳舞','行为：挥手','响应策略：灯闪烁时智能回应','暂不行动','确认并保存'])assert(text.includes(label),label);
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      await page.click('[data-teaching-library-item="wave"]');
      await page.waitForFunction(()=>document.querySelector('.behavior-board__heading .workspace-title input').value==='挥手');
      await page.type('[aria-label="聊天消息"]','保留当前挥手行为');await page.keyboard.press('Enter');
      await page.waitForFunction(()=>__writes.some(item=>item.body?.params?.message==='保留当前挥手行为'));
      const selection=await page.evaluate(()=>__writes.find(item=>item.body?.params?.message==='保留当前挥手行为').body.params.selection);
      assert.equal(selection.proposal_id,'proposal_1');assert.equal(selection.teaching_id,'wave');
      const helloId=await page.evaluate(()=>__fixtures.go2.catalog.transitions.find(edge=>edge.action==='Hello' && edge.src==='standing').id);
      assert.equal(selection.transition_id,helloId,'The selected pending behavior carries its exact transition alongside both identities');
      await page.click('[data-training-bundle="proposal_1"] .btn--accent');
      await page.waitForFunction(()=>__records.length===2 && __policies.length===1);
      await page.waitForFunction(()=>document.querySelector('[data-training-bundle="proposal_1"]').textContent.includes('等待设备加载'));
      assert.equal(await page.evaluate(()=>__writes.filter(item=>item.url.endsWith('/confirm')).length),1);
      assert.equal(await page.evaluate(()=>__writes.some(item=>item.body?.action==='run_behavior')),false,'Confirming authoring never dispatches actions');
      await page.evaluate(()=>{
        const prior=__proposals[0],policy=structuredClone(prior.policies[0].after);
        policy.policy_id='response-only';policy.name='另一条智能回应';
        const proposal={...structuredClone(prior),proposal_id:'policy-only',confirmed:false,behaviors:[],
          source_text:'再教一条智能回应',created_at:Date.now()/1000,policies:[{operation:'create',expected_revision:0,before:null,after:policy}],
          request:{unit_id:'go2',capability_hash:prior.capability_hash,behaviors:[],policies:[{operation:'create',expected_revision:0,name:policy.name,desired_status:'enabled',definition:structuredClone(policy.definition)}]}};
        __proposals.push(proposal);__emit({type:'training.proposed',unit_id:'go2',proposal_id:proposal.proposal_id});
      });
      await page.waitForSelector('[data-training-bundle="policy-only"] .btn--accent');
      assert.equal(await page.$('[data-training-bundle="policy-only"] [data-training-behavior]'),null);
      assert.equal(await page.$eval('.behavior-board__heading .workspace-title input',node=>node.value),'挥手',
        'A policy-only teaching does not replace the opened behavior with an empty canvas');
      await page.click('[data-training-bundle="policy-only"] .btn--accent');
      await page.waitForFunction(()=>__policies.length===2);
      assert.equal(await page.evaluate(()=>__records.length),2,'Policy-only confirmation reuses saved behaviors');
      assert.deepEqual(errors,[]);
      console.log('PASS: combined teaching renders all objects, navigates separate behaviors, confirms once without execution, and keeps policy-only teaching independent.');
      return;
    }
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
      const editor=await openBehaviorAction('lamp','BLINK','OFF');
      await page.type(`${editor} [data-field="count"]`,'2');
      await page.keyboard.press('Escape');
      const edited=await send('将这个闪烁改成紫色');
      assert(edited.selection?.transition_id,'A real relationship edit retains its exact transition');
      assert.equal(edited.behavior_draft.definition.trigger,undefined);
      assert.equal(edited.behavior_draft.definition.reusable,undefined,'The backend owns callable behavior scope');
      assert.equal(edited.behavior_draft.definition.steps.length,1,'Independent base controls never become an action sequence');
      assert.equal(edited.behavior_draft.layout.edges.length,1,'Draft geometry contains only the edited relationship');
      assert.equal(await page.evaluate(()=>__writes.some(row=>row.body?.action && row.body.action!=='chat')),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: protected base control focus leaves chat goals unrestricted; independent behavior edits retain their exact definition and layout.');
      return;
    }
    if(process.argv.includes('--saved-execution')) {
      await page.evaluate(()=>{
        const catalog=__fixtures.go2.catalog,step=action=>BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action && edge.src==='standing'));
        __records=[{unit_id:'go2',teaching_id:'formal-welcome',revision:4,name:'迎宾',desired_status:'enabled',loaded_revision:4,
          capability_hash:catalog.hash,definition:{...BehaviorDraft.reusableDefinition(BehaviorDraft.definitionFor([])),graph:{
            entry:'ready',terminals:['done'],nodes:[{id:'ready',field:'body_state',value:'standing'},
              {id:'done',field:'body_state',value:'standing'}],transitions:[{id:'welcome',source:'ready',target:'done',
                trigger:{event_id:'vision.person_presence',where:{detected:true}},conditions:[],steps:[step('Hello'),step('Dance1')]}]}}}];
        __render('go2');__emit({type:'training.updated',unit_id:'go2'});
      });
      await page.waitForSelector('[data-teaching-library-item="formal-welcome"]');
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      await page.click('[data-teaching-library-item="formal-welcome"]');
      await page.waitForSelector('[data-behavior-edge="welcome"]');
      await page.$eval('[data-behavior-edge="welcome"]',node=>node.click());
      const play='.behavior-board__focus-content [data-behavior-play="welcome"]';
      await page.waitForSelector(play,{visible:true});
      assert.match(await page.$eval(play,node=>node.title),/整个已保存编排/);
      await page.click(play);
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='run_behavior'));
      assert.deepEqual(await page.evaluate(()=>__writes.find(write=>write.body?.action==='run_behavior').body.params),
        {teaching_id:'formal-welcome',revision:4},'Play sends only the exact saved identity, without a detached action definition or fake sensor occurrence.');
      await openDecisionForSource('ready');
      await page.select('[data-behavior-focus-decision] [aria-label="触发事件"]','');
      await page.keyboard.press('Escape');
      await page.$eval('[data-behavior-edge="welcome"]',node=>node.click());
      assert.equal(await page.$eval(play,node=>node.disabled),true,'Unsaved graph changes cannot execute with an old saved identity.');
      assert.match(await page.$eval(play,node=>node.title),/请先保存/);
      await page.keyboard.press('Escape');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>__records.find(row=>row.teaching_id==='formal-welcome')?.revision===5);
      await page.$eval('[data-behavior-edge="welcome"]',node=>node.click());
      await page.waitForSelector(play+':not([disabled])');
      await page.click(play);
      await page.waitForFunction(()=>__writes.filter(write=>write.body?.action==='run_behavior').length===2);
      assert.deepEqual(await page.evaluate(()=>__writes.filter(write=>write.body?.action==='run_behavior').at(-1).body.params),
        {teaching_id:'formal-welcome',revision:5});
      await page.evaluate(()=>{__writes=[];__records=[];__render('lamp');});
      await page.waitForFunction(()=>__key==='lamp' && document.querySelector('.behavior-board')?.getAttribute('aria-busy')!=='true');
      const native=await openBaseAction('lamp','SET_STEADY','OFF');
      await page.click(`${native} .behavior-color-swatch`);
      await page.focus('[aria-label="灯光色谱"]');await page.keyboard.press('End');
      await page.click('[aria-label="关闭调色板"]');
      await page.click('.behavior-board__focus-content [data-behavior-play]');
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='SET_STEADY'));
      assert.deepEqual(await page.evaluate(()=>__writes.find(write=>write.body?.action==='SET_STEADY').body.params),{r:255,g:0,b:0});
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior' || write.url==='/api/training/board/save')),false,
        'One native command with edited parameters stays direct control without creating a draft execution channel.');
      assert.deepEqual(errors,[]);
      console.log('PASS: saved graph play uses exact persisted ID/version; editing requires saving before the next formal execution.');
      return;
    }
    if(process.argv.includes('--peer-messages')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{__records=[];__proposals=[];__render('lamp');});
      await page.waitForFunction(()=>__key==='lamp' && document.querySelectorAll('[data-behavior-edge]').length===9 && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
      const editor=await openBaseAction('lamp','SET_STEADY','OFF');
      await page.select(editor+' [data-field="event"]','peer.message');
      const body=editor+' .behavior-trigger-inline [data-field="content"]';
      await page.waitForSelector(body);
      assert.equal(await page.$eval(body,node=>node.placeholder),'留空不限');
      await page.type(body,' 准备 好了 ');
      await page.keyboard.press('Tab');
      assert.equal(await page.$eval(body,node=>node.value),'准备 好了');
      await page.click(editor+' [aria-label="接续动作"]');
      const add=editor+' [data-field="pending_action"]';
      const send=await page.$eval(add,node=>[...node.options].find(option=>option.text==='发送消息').value);
      await page.select(add,send);
      const reply=editor+' [data-behavior-step="1"]';
      await page.waitForSelector(reply+' [data-field="content"]');
      assert.equal(await page.$eval(reply+' [data-field="target"]',node=>node.value),'go2');
      assert.equal(await page.$('[aria-label="保存状态机"]:not([disabled])'),null);
      await page.type(reply+' [data-field="content"]','收到！');
      await checkActionRows(editor);
      await page.setViewport({width:390,height:844});
      await checkActionRows(editor);
      await page.keyboard.press('Escape');
      await page.waitForSelector(editor,{hidden:true});
      assert.equal(await page.evaluate(()=>__writes.length),0);
      await page.waitForSelector('[aria-label="保存状态机"]:not([disabled])',{visible:true});
      await page.click('[aria-label="保存状态机"]:not([disabled])');
      await page.waitForFunction(()=>__writes.some(row=>row.url==='/api/training/workboards/save'));
      const request=await page.evaluate(()=>__writes.find(row=>row.url==='/api/training/workboards/save').body);
      const edge=request.behavior.definition.graph.transitions[0];
      assert.equal(edge.source,request.behavior.definition.graph.entry);
      assert.deepEqual(edge.trigger,{event_id:'peer.message',where:{source_unit_id:'go2',content:'准备 好了'}});
      assert.deepEqual(edge.steps[1].defaults,{target:'go2',content:'收到！'});
      assert.equal(fixture.lamp.catalog.transitions.find(row=>row.id===edge.steps[1].transition_ids[0]).action,'send_message');
      assert.deepEqual(errors,[]);
      console.log('PASS: exact peer text, ordered light and reply steps, desktop/mobile controls and fixture-only save.');
      return;
    }
    if(process.argv.includes('--execution-events')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{__records=[];__proposals=[];__render('lamp');});
      await page.waitForFunction(()=>__key==='lamp' && document.querySelector('.behavior-board')?.getAttribute('aria-busy')!=='true');
      await page.click('[aria-label="新建行为"]');
      await page.click('[data-capability-tab="events"]');
      const material='.behavior-shelf [data-behavior-capability="device.execution"]';
      await page.waitForSelector(`${material} [data-field="execution_ref"]`);
      assert.equal(await page.$eval(`${material} .behavior-capability__label`,node=>node.textContent),'执行过程');
      assert.equal(await page.$eval(material,node=>node.closest('.behavior-event-group').getAttribute('aria-label')),'同伴事件');
      assert.deepEqual(await page.$$eval(`${material} select`,nodes=>nodes.map(node=>node.getAttribute('aria-label'))),['来源设备','行为／任务','阶段']);
      assert.deepEqual(await page.$$eval(`${material} [data-field="execution_ref"] optgroup`,nodes=>nodes.map(node=>({
        label:node.label,values:[...node.querySelectorAll('option')].map(option=>option.value)}))),[
        {label:'行为',values:['behavior:welcome']},{label:'任务',values:['task:patrol']}]);
      assert.deepEqual(await page.$$eval(`${material} [data-field="phase"] option`,nodes=>nodes.map(node=>node.textContent)),['开始','结束','失败','取消']);
      for(const phase of ['started','ended','failed','cancelled']){
        await page.select(`${material} [data-field="phase"]`,phase);
        assert.equal(await page.$eval(`${material} [data-field="phase"]`,node=>node.value),phase);
      }
      await page.select(`${material} [data-field="execution_ref"]`,'task:patrol');
      await page.select(`${material} [data-field="source_unit_id"]`,'other_go2');
      assert.equal(await page.$eval(`${material} [data-field="execution_ref"]`,node=>node.value),'task:other-welcome');
      assert.equal(await page.$eval(`${material} [data-field="phase"]`,node=>node.value),'cancelled');
      await page.focus(`${material} [data-field="phase"]`);
      await page.keyboard.press('Home');
      await page.keyboard.press('ArrowDown');
      assert.equal(await page.$eval(`${material} [data-field="phase"]`,node=>node.value),'ended','The native phase selector works with the keyboard.');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'execution-events-desktop.png')});}
      await page.setViewport({width:390,height:844});
      assert.deepEqual(await page.$$eval(`${material} select`,nodes=>nodes.map(node=>node.disabled)),[false,false,false]);
      if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'execution-events-mobile.png')});
      assert.equal(await page.evaluate(()=>__writes.length),0,'Lifecycle condition editing never saves or dispatches a device action.');
      assert.deepEqual(errors,[]);
      console.log('PASS: execution event shelf, three labeled controls, behavior/task optgroups, phases, source reset, keyboard selection and mobile controls with fixture-only APIs.');
      return;
    }
    if(process.argv.includes('--peer-colors')) {
      await page.setViewport({width:1440,height:1000});
      await page.click('[aria-label="新建行为"]');
      await page.click('[data-capability-tab="events"]');
      const parameter='.behavior-shelf [data-behavior-capability="device.parameter_changed"]';
      const action='.behavior-shelf [data-behavior-capability="device.action_started"]';
      await page.waitForSelector(`${parameter} [data-field="color"]`);
      assert.deepEqual(await page.$$eval(`${parameter} [data-field="color"] option`,nodes=>nodes.map(node=>node.textContent)),
        ['红色','橙色','黄色','绿色','青色','蓝色','紫色','白色']);
      assert.equal(await page.$(`${parameter} [data-field="r"], ${parameter} [data-field="g"], ${parameter} [data-field="b"]`),null);
      await page.select(`${parameter} [data-field="color"]`,'orange');
      assert.equal(await page.$eval(`${parameter} .behavior-event-color`,node=>getComputedStyle(node).backgroundColor),'rgb(255, 128, 0)');
      await page.select(`${parameter} [data-field="parameter"]`,'brightness');
      assert.equal(await page.$(`${parameter} [data-field="color"]`),null);
      await page.select(`${parameter} [data-field="parameter"]`,'color');
      assert.equal(await page.$eval(`${parameter} [data-field="color"]`,node=>node.value),'red');
      await page.select(`${action} [data-field="action"]`,'BLINK');
      await page.select(`${action} [data-field="color"]`,'blue');
      assert.equal(await page.$(`${action} [data-field="params.r"], ${action} [data-field="params.g"], ${action} [data-field="params.b"]`),null);
      await page.select(`${action} [data-field="action"]`,'TURN_OFF');
      assert.equal(await page.$(`${action} [data-field="color"]`),null);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'peer-colors-desktop.png')});}
      await page.setViewport({width:390,height:844});
      await page.waitForSelector(`${parameter} [data-field="color"]`);
      await page.select(`${parameter} [data-field="color"]`,'purple');
      assert.equal(await page.$eval(`${parameter} [data-field="color"]`,node=>node.value),'purple');
      await page.$eval(`${parameter} [data-field="color"]`,node=>node.scrollIntoView({block:'nearest',inline:'center'}));
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'peer-colors-mobile.png')});}
      assert.equal(await page.evaluate(()=>__writes.length),0,'Editing colors cannot save a rule or dispatch a physical command.');
      assert.deepEqual(errors,[]);
      console.log('PASS: peer parameter/action colors use named categories, swatches and mobile selectors without RGB inputs or edit side effects.');
      return;
    }
    if(process.argv.includes('--base-edit')) {
      await page.setViewport({width:1440,height:1000});
      const original=await page.evaluate(()=>JSON.stringify(__fixtures));
      await page.evaluate(()=>{
        clearInterval(__heartbeat);window.__deviceOnline=false;apiClient.eventsConnected=false;
        Object.assign(__state,{connected:false,connection_state:'offline',body_state:null,body_confirmation:null,body_telemetry_fresh:false});
        __render('lamp');
      });
      await page.waitForFunction(()=>__key==='lamp' && document.querySelectorAll('[data-behavior-edge]').length===9 && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
      const editor=await openBaseAction('lamp','BLINK','OFF'),id=editor.match(/="([^"]+)"/)[1];
      await page.waitForSelector(`${editor} [data-field="event"]:not([disabled])`);
      const source=await page.$eval(editor,node=>node.dataset.directControl);
      const shell=()=>page.$eval('.behavior-board__focus-content',node=>({
        heading:node.querySelector('header').className,
        eyebrow:!!node.querySelector('.workspace-transition-heading__eyebrow'),
        body:node.querySelector('.behavior-editor-body').className,
        footer:!!node.querySelector('.behavior-editor-footer'),
        event:!!node.querySelector('[data-field="event"]'),action:!!node.querySelector('[data-field="action"]'),
        play:!!node.querySelector('header .behavior-execute'),
      }));
      const baseShell=await shell();
      assert(baseShell.event && baseShell.action && baseShell.play,'Base editing uses the same event/action card and play control');
      assert.equal(baseShell.footer,false,'The editor has no redundant bottom action bar');
      assert.equal(baseShell.eyebrow,false,'The heading shows only the state route');
      assert.equal(await page.$eval(`${editor} [data-field="event"]`,node=>node.value),'user.request',
        'An untouched base conversion opens with the same manual request shown on the canvas');
      assert.equal(await page.$eval(`${editor} [data-field="event"]`,node=>node.disabled),false,'Offline devices can author future events');
      assert.equal(await page.$('.behavior-compose-control'),null,'The original canvas does not redirect authoring to another board');
      await page.select(`${editor} [data-field="event"]`,'sensor.sound_detected');
      const steady=await page.$$eval(`${editor} [data-field="action"] option`,nodes=>nodes.find(node=>node.textContent==='常亮').value);
      await page.select(`${editor} [data-field="action"]`,steady);
      assert.equal(await page.$eval(editor,node=>node.dataset.directControl),source,'Changing execution retains its original source association');
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true');
      assert.equal(await page.$('[data-workboard-id="draft"],[data-teaching-library-draft]'),null);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Editing while disconnected cannot save implicitly or dispatch');
      await page.waitForSelector('[aria-label="保存状态机"]:not([disabled])');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>__writes.some(write=>write.url==='/api/training/workboards/save'));
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      const saved=await page.evaluate(()=>({request:__writes.find(write=>write.url==='/api/training/workboards/save').body,
        board:structuredClone(__boards[0]),record:structuredClone(__records[0])}));
      assert.equal(saved.request.source_transition_id,source);
      assert.equal(saved.request.entries[0].trigger.event_id,'sensor.sound_detected');
      const edge=saved.record.definition.graph.transitions[0];
      assert.equal(edge.trigger.event_id,'sensor.sound_detected');
      assert(edge.steps[0].transition_ids.every(id=>fixture.lamp.catalog.transitions.find(row=>row.id===id)?.action==='SET_STEADY'));
      assert.equal(await page.$(`[data-workboard-library-item="${saved.board.board_id}"],[data-teaching-library-item="${saved.record.teaching_id}"]`),null,
        'Native-associated user records stay on their original canvas instead of becoming duplicate resources');
      await page.keyboard.press('Escape');
      await page.evaluate(()=>__root.render(null));
      await page.waitForFunction(()=>!document.querySelector('.behavior-workspace'));
      await page.evaluate(()=>__render('lamp'));
      await page.waitForFunction(({id,source})=>{const node=document.querySelector(`[data-behavior-edge="${id}"][data-direct-control="${source}"]`);
        return node?.querySelector('.behavior-transition__action')?.textContent==='常亮';},{},{id,source});
      await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
      await page.waitForSelector(editor);
      assert.equal(await page.$eval(`${editor} [data-field="event"]`,node=>node.value),'sensor.sound_detected','Reloaded state reads the stored event');
      assert.equal(await page.$eval(`${editor} [data-field="action"]`,node=>node.selectedOptions[0].textContent),'常亮','Reloaded state reads the stored action');
      assert.deepEqual(await shell(),baseShell,'Reopening keeps the same shared editor');
      for(const viewport of [{width:390,height:844},{width:1440,height:1000}]){
        await page.keyboard.press('Escape');await page.setViewport(viewport);
        await page.click('[aria-label="适应完整状态机"]');
        await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
        await page.waitForSelector(editor,{visible:true});
        const geometry=await page.$eval('.behavior-board__focus-content',node=>{
          const panel=node.getBoundingClientRect(),header=node.querySelector('header').getBoundingClientRect(),play=node.querySelector('header .behavior-execute').getBoundingClientRect();
          return {overflow:node.scrollWidth>node.clientWidth+1,headerTop:header.top,playRight:play.right,playBottom:play.bottom,
            top:panel.top,bottom:panel.bottom,width:panel.width,viewport:innerWidth};
        });
        assert.equal(geometry.overflow,false,'The shared base editor has no horizontal overflow');
        assert(geometry.width<=geometry.viewport && geometry.headerTop>=geometry.top-1 && geometry.playBottom<=geometry.bottom+1 && geometry.playRight<=geometry.viewport,
          'Desktop and mobile keep the route and test icon inside the compact header');
        if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
          await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`base-edit-${viewport.width}.png`)});}
      }
      await page.select(`${editor} [data-field="event"]`,'');
      assert.equal(await page.$(`${editor} .behavior-event-parameters`),null,'No event hides its parameters');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>__writes.filter(write=>write.url==='/api/training/workboards/save').length===2);
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      const cleared=await page.evaluate(()=>({request:__writes.filter(write=>write.url==='/api/training/workboards/save').at(-1).body,
        board:structuredClone(__boards[0]),record:structuredClone(__records.find(row=>row.teaching_id===__boards[0].behavior_id)),
        policies:structuredClone(__policies)}));
      assert.equal(cleared.request.board_id,saved.board.board_id);assert.equal(cleared.request.expected_revision,1);
      assert.equal(cleared.request.behavior.teaching_id,saved.record.teaching_id);assert.equal(cleared.request.behavior.expected_revision,1);
      assert.deepEqual(cleared.request.entries,[]);assert.equal(cleared.request.policy_removals.length,1);
      assert.equal(cleared.record.definition.graph.transitions[0].trigger,null);
      assert(cleared.policies.every(policy=>policy.desired_status==='removed'),'Clearing the event removes its stored admission policy');
      await page.keyboard.press('Escape');
      await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
      assert.equal(await page.$eval(`${editor} [data-field="event"]`,node=>node.value),'');
      await page.keyboard.press('Escape');
      assert.equal(await page.$eval(`[data-behavior-edge="${id}"] .behavior-transition__event`,node=>node.textContent),'自动继续',
        'An explicitly cleared event keeps the same continuation meaning in the saved summary and editor');
      // Compare actual library and workboard cards with the same base editor shell.
      await page.evaluate(()=>{
        const {card,catalog}=__fixtures.lamp;
        const step=(action,src)=>BehaviorDraft.stepFor(catalog.transitions.find(row=>row.action===action&&row.src===src));
        __records.push({unit_id:card.unit_id,teaching_id:'library-compare',name:'闪烁再关灯',revision:1,desired_status:'enabled',
          loaded_revision:1,load_status:'loaded',capability_hash:catalog.hash,
          definition:BehaviorDraft.reusableDefinition(BehaviorDraft.definitionFor([step('BLINK','OFF'),step('TURN_OFF','BLINKING')]))});
        const stored=__records.find(row=>row.teaching_id===__boards[0].behavior_id);
        __records.push({...structuredClone(stored),teaching_id:'board-compare-root',name:'对照白板'});
        __boards.push({...structuredClone(__boards[0]),board_id:'board-compare',behavior_id:'board-compare-root',name:'对照白板',source_transition_id:null,policy_ids:[]});
        __emit({type:'training.updated',unit_id:card.unit_id});
      });
      await page.waitForSelector('[data-teaching-library-item="library-compare"]');
      await page.click('[data-teaching-library-item="library-compare"]');
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      await page.$eval('[data-behavior-edge="behavior_main"]',node=>node.click());
      await page.waitForSelector('[data-behavior-focus-edge="behavior_main"]');
      assert.deepEqual(await shell(),baseShell,'Library and base controls share the existing card structure');
      await page.keyboard.press('Escape');
      await page.waitForSelector('[data-workboard-library-item="board-compare"]');
      await page.click('[data-workboard-library-item="board-compare"]');
      await page.waitForSelector('[data-workboard-id="board-compare"] [data-behavior-edge]');
      await page.$eval('[data-workboard-id="board-compare"] [data-behavior-edge]',node=>node.click());
      await page.waitForSelector('[data-workboard-id="board-compare"] [data-behavior-focus-edge]');
      assert.deepEqual(await shell(),{...baseShell,event:false},'Workboards share the editor shell while shared triggers stay in their decision editor');
      assert.equal(await page.$('[data-workboard-id="board-compare"] [aria-label="编辑共享触发与决策"]'),null,
        'A fixed candidate does not add reverse navigation inside its execution card');
      assert(await page.$('[data-workboard-id="board-compare"] [data-behavior-decision]'),
        'A fixed single candidate retains shared-trigger editing through its decision diamond');
      await page.keyboard.press('Escape');
      assert.deepEqual(await page.evaluate(()=>__writes.filter(write=>write.url.startsWith('/api/commands/'))),[],
        'Offline base editing, saving and reopening issue no device commands');
      await page.evaluate(()=>__render('go2'));
      await page.waitForSelector('[data-native-velocity]');
      const native=fixture.go2.card.state_machine.regions.flatMap(region=>region.transitions).find(row=>row.velocity_control);
      const nativeEditor=await openBaseAction('go2',native.action,native.src);
      assert.equal(await page.$(`${nativeEditor} [data-field="event"]`),null,'Unbounded velocity remains a manual control');
      assert.equal(await page.$('.behavior-compose-control'),null);
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      const beforeNativeEdit=await page.evaluate(()=>__writes.length);
      await page.select(`${nativeEditor} [data-field="direction"]`,'backward');
      assert.equal(await page.evaluate(()=>__writes.length),beforeNativeEdit,'Editing manual velocity never creates a request');
      assert.equal(await page.$('[aria-label="保存状态机"]'),null,'Changing manual velocity cannot create a saved automatic action');
      assert.equal(await page.evaluate(()=>__writes.filter(write=>write.url==='/api/training/workboards/save').length),2);
      // An offline Go2 page may attempt its existing automatic transport connection on mount.
      const physicalWrites=await page.evaluate(()=>__writes.filter(write=>write.url.startsWith('/api/commands/') && write.body.action!=='connect'));
      assert.deepEqual(physicalWrites,[],
        'Authoring, saving, reopening and inspecting manual motion never dispatch physical actions');
      assert.equal(await page.evaluate(()=>JSON.stringify(__fixtures)),original,'User control records never rewrite Card declarations');
      assert.deepEqual(errors,[]);
      console.log('PASS: offline base event/action editing saves and reopens on the original canvas, none removes event admission, all three editors share their shell, declarations remain protected and continuous motion stays manual.');
      return;
    }
    if(process.argv.includes('--board-layout')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{
        const sceneLayout=behaviorBoardSceneLayout;
        behaviorBoardSceneLayout=(...args)=>{const scene=sceneLayout(...args);window.__lastBoardScene=scene;return scene;};
        const {card,catalog}=__fixtures.go2;
        const step=(action,src)=>BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action && edge.src===src));
        const graph={entry:'a',terminals:['c'],
          nodes:[{id:'a',field:'body_state',value:'standing'},{id:'b',field:'body_state',value:'sitting'},
            {id:'c',field:'body_state',value:'standing'}],
          transitions:[{id:'aa',source:'a',target:'a',trigger:null,conditions:[],steps:[step('Hello','standing')]},
            {id:'ab',source:'a',target:'b',trigger:null,conditions:[],steps:[step('Sit','standing')]},
            {id:'bc',source:'b',target:'c',trigger:{event_id:'vision.hand_gesture',where:{gesture:'Closed_Fist'}},
              conditions:[],steps:[step('RiseSit','sitting')]}]};
        window.__mixedBoardLayoutDefinition=graph;
        window.__boardLayoutProps={key:'complete-board-layout',card,catalog,canEdit:true,
          proposal:{proposal_id:'complete-board-layout',after:{name:'完整白板布局',definition:{steps:[],reusable:true,
            graph:{entry:'a',terminals:[],nodes:graph.nodes.slice(0,1),transitions:[]}}}},
          liveState:{...__state},onDraftChange:draft=>{window.__boardLayoutDraft=draft;}};
        __root.render(React.createElement(BehaviorWorkspace,__boardLayoutProps));
      });
      const settled=async previous=>{
        if(previous!==undefined)await page.waitForFunction(previous=>__layoutRuns>previous,{},previous);
        await page.waitForFunction(()=>document.querySelector('.behavior-board')?.getAttribute('aria-busy')==='false');
        await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      };
      await page.waitForSelector('[data-behavior-node="a"]');
      await settled();
      const beforeLoop=await page.evaluate(()=>__layoutRuns);
      await page.evaluate(()=>{
        const {card,catalog}=__fixtures.go2;
        const action=BehaviorDraft.capabilities(card,catalog).actions.flatMap(item=>item.variants || [item]).find(item=>item.action==='Hello');
        const material={...action,kind:'action',params:BehaviorDraft.schemaDefaults(action.schema)},dataTransfer=new DataTransfer();
        dataTransfer.setData('application/ssm-behavior',JSON.stringify(material));
        const node=document.querySelector('[data-behavior-node="a"]'),rect=node.getBoundingClientRect();
        node.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer,clientX:rect.left+rect.width/2,clientY:rect.top+rect.height/2}));
      });
      await page.waitForSelector('[data-behavior-edge]');await settled(beforeLoop);
      assert.equal(await page.$$eval('[data-behavior-node]',nodes=>nodes.length),1);
      assert.equal(await page.$$eval('[data-behavior-decision]',nodes=>nodes.length),1,'A fixed response retains its independent decision node');
      assert.equal(await page.$$eval('[data-behavior-edge]',nodes=>nodes.length),1);
      const spatialIntegrity=async()=>{
        await page.keyboard.press('Escape');await settled();
        const result=await page.evaluate(()=>{
          const selector='[data-behavior-node],[data-behavior-edge],[data-behavior-decision],[data-behavior-material]';
          const boxes=[...document.querySelectorAll('.behavior-board__world '+selector.split(',').join(',.behavior-board__world '))]
            .map(node=>({id:node.dataset.behaviorNode || node.dataset.behaviorEdge || node.dataset.behaviorDecision
              || node.dataset.behaviorMaterial,rect:node.getBoundingClientRect()}));
          const overlaps=boxes.flatMap((box,index)=>boxes.slice(index+1)
            .filter(other=>box.rect.left<other.rect.right-1 && box.rect.right>other.rect.left+1
              && box.rect.top<other.rect.bottom-1 && box.rect.bottom>other.rect.top+1).map(other=>[box.id,other.id]));
          const penetrations=[],wrongInputs=[],curves=[],missingRoutes=[],semanticErrors=[];
          const decisions=[...document.querySelectorAll('[data-behavior-decision]')];
          const shared=[...document.querySelectorAll('.behavior-decision-input')];
          if(shared.length!==decisions.length)missingRoutes.push('shared-input-count');
          if(document.querySelector('.behavior-board__connections foreignObject,[data-behavior-event-label]'))semanticErrors.push({error:'floating-event-label'});
          for(const input of shared){
            const paths=[...input.querySelectorAll('.behavior-connection-line')];
            if(paths.length!==1 || paths.some(path=>!path.getTotalLength() || !path.getAttribute('marker-end')))
              missingRoutes.push(input.dataset.behaviorDecisionInput || 'shared-input');
          }
          for(const card of document.querySelectorAll('[data-behavior-edge]')){
            const id=card.dataset.behaviorEdge,group=document.querySelector(`[data-behavior-connection="${id}"]`);
            if(!group || group.querySelectorAll('.behavior-connection-line').length!==2)missingRoutes.push(id);
            const summary=card.querySelector('.behavior-transition__summary');
            if(!summary?.querySelector('.behavior-transition__action'))semanticErrors.push({edge:id,error:'missing-original-action-summary'});
            if(summary?.querySelector('.behavior-transition__event,.behavior-transition__divider'))semanticErrors.push({edge:id,error:'added-inline-event-summary'});
          }
          for(const path of document.querySelectorAll('.behavior-board__connections .behavior-connection-line')){
            const id=path.closest('[data-behavior-connection]')?.dataset.behaviorConnection || 'shared-decision-input';
            if(path.getAttribute('d').includes(' C '))curves.push(id);
            const matrix=path.getScreenCTM(),length=path.getTotalLength(),hit=new Set();
            for(let at=0;at<=length;at+=Math.max(1,length/1200)){
              const point=path.getPointAtLength(at),p=new DOMPoint(point.x,point.y).matrixTransform(matrix);
              for(const {id,rect} of boxes)if(p.x>rect.left+1.5 && p.x<rect.right-1.5 && p.y>rect.top+1.5 && p.y<rect.bottom-1.5)hit.add(id);
            }
            if(hit.size)penetrations.push({id,through:[...hit]});
          }
          for(const group of document.querySelectorAll('[data-behavior-connection]')){
            const id=group.dataset.behaviorConnection,card=document.querySelector(`[data-behavior-edge="${id}"]`);
            if(!card)continue;
            const path=group.querySelector('.behavior-connection-line'),port=card.querySelector('[data-port-role="input"]');
            if(!path || !port)continue;
            const endpoint=path.getPointAtLength(path.getTotalLength()),p=new DOMPoint(endpoint.x,endpoint.y).matrixTransform(path.getScreenCTM());
            const r=port.getBoundingClientRect();
            if(Math.hypot(p.x-r.left-r.width/2,p.y-r.top-r.height/2)>2)wrongInputs.push(id);
          }
          const endPoint=(path,end)=>{
            const point=path.getPointAtLength(end?path.getTotalLength():0);
            return new DOMPoint(point.x,point.y).matrixTransform(path.getScreenCTM());
          };
          const side=(point,rect)=>Math.abs(point.x-rect.left)<2?'left':Math.abs(point.x-rect.right)<2?'right'
            :Math.abs(point.y-rect.top)<2?'top':Math.abs(point.y-rect.bottom)<2?'bottom':null;
          for(const decision of __lastBoardScene.decisions){
            const input=document.querySelector(`[data-behavior-decision-input="${CSS.escape(decision.key)}"] .behavior-connection-line`);
            const source=document.querySelector(`[data-behavior-node="${decision.source.id}"]`);
            const button=[...document.querySelectorAll('[data-behavior-decision]')].find(node=>node.dataset.behaviorDecision===decision.key);
            if(!input || !source || !button){semanticErrors.push({decision:decision.key,error:'missing-state-decision-relation'});continue;}
            const sourceBox=source.getBoundingClientRect(),decisionBox=button.getBoundingClientRect();
            const departure=endPoint(input,false),arrival=endPoint(input,true),arrivalSide=side(arrival,decisionBox);
            if(!side(departure,sourceBox) || !arrivalSide)semanticErrors.push({decision:decision.key,error:'shared-input-endpoints'});
            for(const branch of decision.branches){
              const paths=[...document.querySelectorAll(`[data-behavior-connection="${branch.id}"] .behavior-connection-line`)];
              const target=document.querySelector(`[data-behavior-node="${branch.target}"]`);
              if(paths.length!==2 || !target){semanticErrors.push({edge:branch.id,error:'incomplete-action-relation'});continue;}
              const candidateDeparture=endPoint(paths[0],false),returnPoint=endPoint(paths[1],true);
              if(side(candidateDeparture,decisionBox)===arrivalSide)semanticErrors.push({edge:branch.id,error:'same-decision-input-output-face'});
              if(!side(returnPoint,target.getBoundingClientRect()))semanticErrors.push({edge:branch.id,error:'wrong-target'});
              if(branch.source===branch.target){
                const action=document.querySelector(`[data-behavior-edge="${branch.id}"]`).getBoundingClientRect();
                if(!(sourceBox.right<decisionBox.left && decisionBox.right<action.left))semanticErrors.push({edge:branch.id,error:'reversed-forward-chain'});
                if(side(departure,sourceBox)===side(returnPoint,sourceBox))semanticErrors.push({edge:branch.id,error:'same-state-departure-return-face'});
              }
            }
          }
          return {overlaps,penetrations,wrongInputs,curves,missingRoutes,semanticErrors};
        });
        assert.deepEqual(result,{overlaps:[],penetrations:[],wrongInputs:[],curves:[],missingRoutes:[],semanticErrors:[]},
          'Final rendered geometry preserves continuous semantic flow, directional ports, every visible node and every connection');
      };
      await spatialIntegrity();
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'single-loop-incremental.png')});}
      await page.evaluate(()=>{
        const {proposal,...props}=__boardLayoutProps;
        __boardLayoutProps={...props,key:'reopened-loop-layout',record:{teaching_id:'reopened-loop-layout',revision:1,name:'恢复自环任务编排',
          definition:structuredClone(__boardLayoutDraft.definition),layout:structuredClone(__boardLayoutDraft.layout)}};
        __root.render(React.createElement(BehaviorWorkspace,__boardLayoutProps));
      });
      await page.waitForSelector('[data-teaching-id="reopened-loop-layout"]');await settled();await spatialIntegrity();
      const beforeMixed=await page.evaluate(()=>{
        const {record,...props}=__boardLayoutProps;
        __boardLayoutProps={...props,key:'complete-board-layout-mixed',proposal:{proposal_id:'complete-board-layout-mixed',after:{name:'完整白板布局',
          definition:{steps:[],reusable:true,graph:__mixedBoardLayoutDefinition}}}};
        const count=__layoutRuns;__root.render(React.createElement(BehaviorWorkspace,__boardLayoutProps));return count;
      });
      await page.waitForSelector('[data-behavior-edge="aa"]');await settled(beforeMixed);await spatialIntegrity();
      const snapshot=()=>page.$$eval('[data-behavior-node],[data-behavior-edge],[data-behavior-decision]',nodes=>
        nodes.map(node=>({id:node.dataset.behaviorNode || node.dataset.behaviorEdge || node.dataset.behaviorDecision,
          left:node.style.left,top:node.style.top})).sort((a,b)=>a.id.localeCompare(b.id)));
      const beforeSelection=await snapshot(),beforeRuns=await page.evaluate(()=>__layoutRuns);
      await page.$eval('[data-behavior-node="a"] .behavior-state__content',node=>node.click());
      await page.evaluate(()=>{
        __boardLayoutProps={...__boardLayoutProps,liveState:{...__boardLayoutProps.liveState,body_state:'sitting',revision:2}};
        __root.render(React.createElement(BehaviorWorkspace,__boardLayoutProps));
      });
      await settled();
      assert.deepEqual(await snapshot(),beforeSelection,'Selection and telemetry preserve the entire visible layout');
      assert.equal(await page.evaluate(()=>__layoutRuns),beforeRuns,'Selection and telemetry never request a whole-board arrangement');
      const drop=async kind=>{
        await page.evaluate(kind=>{
          const {card,catalog}=__fixtures.go2,capabilities=BehaviorDraft.capabilities(card,catalog);
          const value=kind==='state'?capabilities.states.find(item=>item.value==='lying')
            :capabilities.actions.flatMap(item=>item.variants || [item]).find(item=>item.action==='Hello');
          if(!value)throw new Error('Missing fixture material '+kind);
          const material={...value,id:value.key || value.id,kind,params:BehaviorDraft.schemaDefaults(value.schema)};
          const node=document.querySelector('.behavior-board__canvas'),rect=node.getBoundingClientRect(),dataTransfer=new DataTransfer();
          dataTransfer.setData('application/ssm-behavior',JSON.stringify(material));
          node.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer,clientX:rect.left+rect.width*.7,clientY:rect.top+rect.height*.7}));
        },kind);
      };
      let previous=await page.evaluate(()=>__layoutRuns);
      await drop('state');await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===4);
      await settled(previous);await spatialIntegrity();
      const addedState=await page.$$eval('[data-behavior-node]',nodes=>nodes.find(node=>!['a','b','c'].includes(node.dataset.behaviorNode)).dataset.behaviorNode);
      previous=await page.evaluate(()=>__layoutRuns);
      await page.$eval(`[data-behavior-node="${addedState}"] .behavior-state__menu`,node=>node.click());
      await page.$eval(`[data-behavior-node="${addedState}"] .behavior-state__popover button:last-child`,node=>node.click());
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===3);
      await settled(previous);await spatialIntegrity();
      previous=await page.evaluate(()=>__layoutRuns);
      await drop('action');await page.waitForSelector('[data-behavior-material]');
      await settled(previous);await spatialIntegrity();
      const relocate=occupied=>page.evaluate(occupied=>{
        const {card,catalog}=__fixtures.go2;
        const value=BehaviorDraft.capabilities(card,catalog).actions.flatMap(item=>item.variants || [item]).find(item=>item.action==='Hello');
        const element=document.querySelector('[data-behavior-material]'),canvas=document.querySelector('.behavior-board__canvas'),rect=canvas.getBoundingClientRect();
        const target=occupied?document.querySelector('[data-behavior-node="a"]').getBoundingClientRect():null;
        const matrix=new DOMMatrix(getComputedStyle(document.querySelector('.behavior-board__world')).transform);
        const free={x:__lastBoardScene.bounds.x+__lastBoardScene.bounds.width+100,y:__lastBoardScene.bounds.y+__lastBoardScene.bounds.height+100};
        const clientX=target?target.left+target.width/2:rect.left+matrix.e+matrix.a*free.x;
        const clientY=target?target.top+target.height/2:rect.top+matrix.f+matrix.d*free.y;
        const material={...value,id:value.id,kind:'action',material_id:element.dataset.behaviorMaterial,params:BehaviorDraft.schemaDefaults(value.schema)};
        const dataTransfer=new DataTransfer();dataTransfer.setData('application/ssm-behavior',JSON.stringify(material));
        const event=new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer,clientX,clientY});
        canvas.dispatchEvent(event);
        return {x:(event.clientX-rect.left-matrix.e)/matrix.a,y:(event.clientY-rect.top-matrix.f)/matrix.d};
      },occupied);
      const beforeRelocation=await snapshot(),freePosition=await relocate(false);
      await page.waitForFunction(point=>{
        const node=document.querySelector('[data-behavior-material]');
        return Math.abs(parseFloat(node.style.left)-point.x)<1 && Math.abs(parseFloat(node.style.top)-point.y)<1;
      },{timeout:5000},freePosition).catch(async error=>{
        console.error('Material relocation',freePosition,await page.evaluate(()=>({
          positions:[...document.querySelectorAll('[data-behavior-material]')].map(node=>({id:node.dataset.behaviorMaterial,left:node.style.left,top:node.style.top})),
          scene:__lastBoardScene.materials,notices:[...document.querySelectorAll('.behavior-notice')].map(node=>node.textContent),
        })));throw error;
      });
      await settled();await spatialIntegrity();
      assert.deepEqual(await snapshot(),beforeRelocation,'Moving an existing material into free space preserves all previously placed nodes');
      previous=await page.evaluate(()=>__layoutRuns);
      await relocate(true);await settled(previous);await spatialIntegrity();
      const statePositions=items=>items.filter(item=>['a','b','c','aa','ab','bc'].includes(item.id));
      assert.deepEqual(statePositions(await snapshot()),statePositions(beforeRelocation),'Repairing a material collision retains clear state and action positions');
      const materialSize=await page.$eval('[data-behavior-material]',node=>{
        node.style.width='350px';node.style.minHeight='125px';return {width:node.offsetWidth,height:node.offsetHeight};
      });
      await page.waitForFunction(size=>__lastBoardScene.materials.some(material=>material.width===size.width && material.height===size.height),{},materialSize);
      await settled();await spatialIntegrity();
      previous=await page.evaluate(()=>__layoutRuns);
      await page.$eval('[data-behavior-material] [aria-label="删除未连接组件"]',node=>node.click());
      await page.waitForFunction(()=>!document.querySelector('[data-behavior-material]'));
      await settled(previous);await spatialIntegrity();
      await openDecisionForSource('a');
      previous=await page.evaluate(()=>__layoutRuns);
      await page.select('[data-behavior-focus-decision] [aria-label="响应决策"]','fixed');
      await page.$eval('.behavior-response-choice button',node=>node.click());
      await settled(previous);await spatialIntegrity();
      assert.equal(await page.$$eval('[data-behavior-edge]',nodes=>nodes.length),1,'Fixed selection removes inactive branches from the spatial graph');
      await openDecisionForSource('a');
      previous=await page.evaluate(()=>__layoutRuns);
      await page.select('[data-behavior-focus-decision] [aria-label="响应决策"]','conditions');
      await settled(previous);await spatialIntegrity();
      assert.equal(await page.$$eval('[data-behavior-edge]',nodes=>nodes.length),3,'Restored branches automatically rejoin the same layout');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Automatic arrangement across edits, resizes and branch restoration never saves or executes');
      assert.deepEqual(errors,[]);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'complete-board-layout.png')});}
      console.log('PASS: final rendered routes and occupied space, centralized additions/deletions/resizing/branch restoration, telemetry stability and no execution side effects.');
      return;
    }
    if(process.argv.includes('--routing')) {
      await page.setViewport({width:1440,height:1000});
      const initialRuns=await page.evaluate(()=>{
        const {card,catalog}=__fixtures.go2;
        const step=(action,src)=>BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action && edge.src===src));
        const nodes=[{id:'start',field:'body_state',value:'standing'},
          {id:'seated',field:'body_state',value:'sitting'},{id:'done',field:'body_state',value:'standing'}];
        const proposal={proposal_id:'natural-language-states',after:{name:'坐下后再起立',
          definition:{...BehaviorDraft.reusableDefinition(BehaviorDraft.definitionFor([])),graph:{entry:'start',terminals:['done'],nodes,
            transitions:[{id:'sit',source:'start',target:'seated',steps:[step('Sit','standing')]},
              {id:'rise',source:'seated',target:'done',steps:[step('RiseSit','sitting')]}]}},
          layout:{nodes:nodes.slice(0,2).map((node,index)=>({...node,x:120+index*600,y:200})),
            edges:[{id:'sit',position:{x:300,y:179}}]}}};
        const calls=__layoutRuns;
        __root.render(React.createElement(BehaviorWorkspace,{key:'natural-language-routing',card,catalog,proposal,canEdit:true,
          onDraftChange:draft=>{window.__routingDraft=draft;}}));
        return calls;
      });
      await page.waitForFunction(calls=>__layoutRuns>calls && document.querySelectorAll('[data-behavior-node]').length===3
        && document.querySelector('.behavior-board').getAttribute('aria-busy')==='false',{},initialRuns);
      assert.equal(await page.$$eval('[data-behavior-connection]',groups=>groups.filter(group=>group.querySelectorAll('.behavior-connection-line').length!==2).length),0,
        'A generated graph with stale partial layout arranges every new state and transition');
      const overlaps=await page.$$eval('[data-behavior-node],[data-behavior-edge]',elements=>{
        const boxes=elements.map(node=>node.getBoundingClientRect());
        return boxes.some((a,index)=>boxes.slice(index+1).some(b=>a.left<b.right && a.right>b.left && a.top<b.bottom && a.bottom>b.top));
      });
      assert.equal(overlaps,false,'Generated states and action labels reserve independent space');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'behavior-generated-routing.png')});}
      await page.evaluate(()=>{
        const {card,catalog}=__fixtures.go2;
        const edge=catalog.transitions.find(edge=>edge.trainable && edge.action==='Sit' && edge.src==='standing');
        const record={teaching_id:'drag-routing',revision:1,name:'坐下',definition:BehaviorDraft.definitionFor([BehaviorDraft.stepFor(edge)]),
          layout:{nodes:[{id:'behavior_start',field:edge.state_field,value:edge.src,x:140,y:200},
            {id:'behavior_step_0',field:edge.state_field,value:edge.dst,x:820,y:200}],
            edges:[{id:'behavior_main',position:{x:360,y:179},sourcePort:'right',targetPort:'left',inputSide:'left',outputSide:'right'}]}};
        __root.render(React.createElement(BehaviorWorkspace,{key:'drag-routing',card,catalog,record,canEdit:true,
          onDraftChange:draft=>{window.__routingDraft=draft;}}));
      });
      await page.waitForSelector('[data-teaching-id="drag-routing"]');
      const edgeSelector='[data-behavior-edge="behavior_main"]';
      const actionPosition=await page.$eval(edgeSelector,node=>({x:parseFloat(node.style.left),y:parseFloat(node.style.top),
        center:parseFloat(node.style.left)+node.offsetWidth/2}));
      const dragTo=async(selector,x,y)=>{
        const move=await page.$eval(selector,(node,{x,y})=>{
          const r=node.getBoundingClientRect(),scale=new DOMMatrix(getComputedStyle(node.closest('.behavior-board__world')).transform).a;
          const worldX=parseFloat(node.style.left)+node.offsetWidth/2,worldY=parseFloat(node.style.top)+node.offsetHeight/2;
          return {x:r.left+r.width/2,y:r.top+r.height/2,dx:(x-worldX)*scale,dy:(y-worldY)*scale};
        },{x,y});
        await page.mouse.move(move.x,move.y);await page.mouse.down();
        await page.mouse.move(move.x+move.dx,move.y+move.dy,{steps:8});await page.mouse.up();
      };
      const calls=await page.evaluate(()=>__layoutRuns);
      await dragTo('[data-behavior-node="behavior_step_0"]',actionPosition.center,480);
      await page.waitForFunction(()=>document.querySelector('[data-behavior-edge="behavior_main"] [data-port-role="output"]').dataset.portSide==='bottom');
      assert.deepEqual(await page.$eval(edgeSelector,node=>({x:parseFloat(node.style.left),y:parseFloat(node.style.top)})),
        {x:actionPosition.x,y:actionPosition.y},'Dragging a state leaves the action card in place');
      await dragTo(edgeSelector,140,360);
      await page.waitForFunction(()=>document.querySelector('[data-behavior-edge="behavior_main"] [data-port-role="input"]').dataset.portSide==='top');
      assert(await page.$eval(edgeSelector,node=>(parseFloat(node.style.left)+node.offsetWidth/2)%20===0
        && (parseFloat(node.style.top)+node.offsetHeight/2)%20===0),
        'Dragging an action aligns its connector center with the state grid');
      assert.equal(await page.evaluate(()=>__layoutRuns),calls,'Dragging repairs local geometry without a whole-board rearrangement');
      const saved=await page.evaluate(()=>__routingDraft.layout.edges[0]);
      assert.equal(saved.inputSide,'top','Draft geometry records the new automatic side rather than the restored stale hint');
      assert.equal(await page.$$eval('[data-behavior-connection="behavior_main"] .behavior-connection-line',paths=>paths.length),2);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Generated-state layout and dragging never save or dispatch');
      assert.deepEqual(errors,[]);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.click('[aria-label="适应完整状态机"]');
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'behavior-drag-routing.png')});}
      console.log('PASS: generated state graphs with partial prior layouts, reserved action space, real state/action dragging, automatic side updates and no device side effects.');
      return;
    }
    if(process.argv.includes('--creation')) {
      await page.setViewport({width:1440,height:1000});
      for(const kind of ['编排','行为']) {
        const board=kind==='编排',draft=board?'[data-workboard-library-draft="true"]':'[data-teaching-library-draft="true"]';
        const save=board?'[aria-label="保存编排"]':'[aria-label="保存状态机"]';
        const panel=board?'.statechart-workspace':'.device-workspace-panel:not([hidden])';
        const before=await page.evaluate(()=>__writes.length);
        await page.click(`[aria-label="新建${kind}"]`);
        await page.waitForSelector(draft);await page.waitForSelector(save,{visible:true});
        assert.equal(await page.$('.behavior-start-sources,[aria-label="启动完整行为"]'),null,'New editors omit fixed startup explanations and the whole-behavior run button');
        assert.equal(await page.$eval(save,node=>node.disabled),true,'An empty '+kind+' draft cannot be saved');
        assert.equal(await page.$(draft+' small'),null,'Draft entries keep their original name-only appearance');
        await page.click('.teaching-library__base');await page.waitForSelector('.confirmation-dialog[open]');
        await page.click('.confirmation-dialog__actions button:first-child');
        assert(await page.$(draft),'Even an untouched new '+kind+' is an unsaved draft');
        await page.click(`${panel} [aria-label="${kind}名称"]`,{clickCount:3});
        await page.type(`${panel} [aria-label="${kind}名称"]`,'草稿'+kind);await page.keyboard.press('Enter');
        await page.waitForFunction(({draft,kind})=>document.querySelector(draft).textContent.includes('草稿'+kind),{},{draft,kind});
        await page.click('.teaching-library__base');await page.waitForSelector('.confirmation-dialog[open]');
        await page.click('.confirmation-dialog__actions button:first-child');
        assert(await page.$(draft),'Canceling navigation retains the '+kind+' draft');
        await page.click('.teaching-library__base');await page.click('.confirmation-dialog__actions button:last-child');
        await page.waitForFunction(draft=>!document.querySelector(draft),{},draft);
        await page.click(`[aria-label="新建${kind}"]`);await page.waitForSelector(draft);
        await page.click(`[aria-label="新建${board?'行为':'编排'}"]`);await page.waitForSelector('.confirmation-dialog[open]');
        await page.click('.confirmation-dialog__actions button:last-child');
        const otherDraft=board?'[data-teaching-library-draft="true"]':'[data-workboard-library-draft="true"]';
        await page.waitForSelector(otherDraft);
        assert.equal(await page.$(draft),null,'Switching authoring type removes the discarded draft');
        await page.click('.teaching-library__base');await page.waitForSelector('.confirmation-dialog[open]');
        await page.click('.confirmation-dialog__actions button:last-child');
        await page.waitForFunction(()=>!document.querySelector('[data-workboard-library-draft],[data-teaching-library-draft]'));
        await page.click(`[aria-label="新建${kind}"]`);await page.waitForSelector(draft);
        assert.match(await page.$eval(draft,node=>node.textContent),new RegExp('新的'+kind),'A discarded draft does not leak into the next creation');
        await page.click(draft);
        assert.equal(await page.$('.confirmation-dialog'),null,'Selecting the active draft simply continues editing');
        const point=await page.$eval(draft,node=>{const r=node.getBoundingClientRect();return {x:r.right-15,y:r.top+r.height/2};});
        await page.mouse.move(point.x,point.y);await page.mouse.down();
        await page.mouse.move(point.x-70,point.y,{steps:8});await page.mouse.up();
        const row=board?'[data-workboard-library-row="draft"]':'[data-teaching-library-row="draft"]';
        await page.waitForSelector(row+'.is-open');
        await page.focus(`${row} .teaching-library__delete`);await page.keyboard.press('Enter');
        await page.waitForSelector('.confirmation-dialog[open]');
        assert.equal(await page.$eval('.confirmation-dialog',node=>node.getAttribute('aria-label')),'删除'+kind);
        await page.click('.confirmation-dialog__actions button:first-child');
        assert(await page.$(draft),'Canceling deletion preserves the draft');
        await page.focus(`${row} .teaching-library__entry`);await page.keyboard.press('Delete');
        await page.focus(`${row} .teaching-library__delete`);await page.keyboard.press('Enter');
        await page.click('.confirmation-dialog .btn--danger');
        await page.waitForFunction(draft=>!document.querySelector(draft),{},draft);
        assert.equal(await page.evaluate(()=>__writes.length),before,'Creating, renaming, discarding and deleting drafts never writes');

        await page.click(`[aria-label="新建${kind}"]`);await page.waitForSelector(draft);
        await page.click(`${panel} [data-capability-tab="states"]`);
        await page.$eval(`${panel} [data-behavior-capability="body_state:standing"]`,node=>node.click());
        const position=await page.$eval(`${panel} .behavior-board__canvas`,node=>{const r=node.getBoundingClientRect();return {x:r.left+180,y:r.top+150};});
        await page.mouse.click(position.x,position.y);
        await page.waitForSelector(`${panel} [data-behavior-node]`);
        await page.click(`${panel} [data-capability-tab="actions"]`);
        const hello=await page.evaluate(()=>BehaviorDraft.capabilities(__fixtures.go2.card,__fixtures.go2.catalog).actions
          .flatMap(item=>item.variants || [item]).find(item=>item.action==='Hello').id);
        await page.$eval(`${panel} [data-behavior-capability="${hello}"]`,node=>node.click());
        await page.$eval(`${panel} [data-behavior-node] .behavior-state__content`,node=>node.click());
        await page.waitForSelector(`${panel} [data-behavior-edge]`);
        await page.$eval(`${panel} [data-behavior-edge]`,node=>node.click());
        const editor=`${panel} [data-behavior-focus-edge]`;
        await page.waitForSelector(editor,{visible:true});
        await page.click(`${editor} .behavior-add-step`);
        const action=await page.$$eval(`${editor} [data-field="pending_action"] option`,nodes=>nodes.find(node=>node.textContent==='挥手').value);
        await page.select(`${editor} [data-field="pending_action"]`,action);await page.keyboard.press('Escape');
        await page.waitForSelector(save+':not([disabled])');
        assert.equal(await page.evaluate(()=>__writes.length),before,'Completing the graph still requires an explicit save');
        await page.click(save);
        const saved=board?'[data-workboard-library-item="workboard_1"]':'[data-teaching-library-item="saved_1"]';
        await page.waitForSelector(saved);
        await page.waitForFunction(draft=>!document.querySelector(draft),{},draft);
        await page.waitForFunction(save=>!document.querySelector(save),{},save);
        const writes=await page.evaluate(before=>__writes.slice(before),before);
        assert.equal(writes.length,1,'One explicit save creates one '+kind);
        assert.equal(writes[0].url,board?'/api/training/workboards/save':'/api/training/board/save');
      }
      assert.deepEqual(errors,[]);
      console.log('PASS: consistent board/behavior drafts, disabled empty saves, renaming, navigation guards, swipe deletion, cancellation and explicit one-time fixture saves without execution.');
      return;
    }
    if(process.argv.includes('--behavior-graph')) {
      await page.setViewport({width:1440,height:1000});
      await page.evaluate(()=>{
        const catalog=__fixtures.go2.catalog,step=(action,src)=>BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action && edge.src===src));
        __records=[{teaching_id:'graph_interaction',revision:1,name:'坐下互动',desired_status:'enabled',loaded_revision:1,
          capability_hash:catalog.hash,definition:{...BehaviorDraft.reusableDefinition(BehaviorDraft.definitionFor([])),graph:{
            entry:'start',terminals:['done'],nodes:[{id:'start',field:'body_state',value:'standing'},
              {id:'seated',field:'body_state',value:'sitting'},{id:'done',field:'body_state',value:'standing'}],
            transitions:[{id:'sit',source:'start',target:'seated',trigger:null,conditions:[],steps:[step('Sit','standing')]},
              {id:'rise',source:'seated',target:'done',trigger:{event_id:'vision.hand_gesture',where:{gesture:'Closed_Fist'}},conditions:[],steps:[step('RiseSit','sitting')]}],
          }}}];
        const card={...__fixtures.go2.card,_online:true};
        __root.render(React.createElement(FsmDevicePage,{key:'graph-check',unitId:card.unit_id,device:card,
          liveState:{state:__state},actor:'admin',sessionId:'workspace-test',onBack(){}}));
      });
      await page.waitForSelector('[data-teaching-library-item="graph_interaction"]');
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      await page.click('[data-teaching-library-item="graph_interaction"]');
      await page.waitForSelector('[data-behavior-edge="rise"]');
      assert.equal(await page.$$eval('.device-workspace-panel:not([hidden]) [data-transition-available="true"],.device-workspace-panel:not([hidden]) .behavior-decision-input.is-available',nodes=>nodes.length),0,'Testing an isolated action never marks a graph branch or shared event as currently eligible');
      assert.equal(await page.$('.behavior-start-sources,[aria-label="启动完整行为"]'),null,'Saved behavior editors omit fixed startup explanations and the whole-behavior run button');
      assert.equal(await page.$('[aria-label="保存状态机"]'),null,'Opening an unchanged library behavior does not show Save');
      assert.equal(await page.$$eval('[data-behavior-node]',nodes=>nodes.length),3,'Repeated standing states retain independent node identities.');
      assert.equal(await page.$eval('[data-behavior-node="start"] [data-behavior-node-role]',node=>node.textContent),'起点');
      assert.equal(await page.$eval('[data-behavior-node="done"] [data-behavior-node-role]',node=>node.textContent),'结束');
      assert.equal(await page.$$eval('[data-behavior-decision]',nodes=>nodes.length),2,
        'Fixed single-candidate transitions retain their decision diamonds');
      await page.$eval('[data-behavior-edge="rise"]',node=>node.click());
      const editor='[data-behavior-focus-edge="rise"]';
      await page.waitForSelector(editor,{visible:true});
      const executionHeading=await page.$eval(`${editor} .behavior-execution-type`,node=>{
        const plus=node.querySelector('button.behavior-add-step'),label=node.querySelector('.behavior-execution-label'),range=document.createRange();
        if(label?.firstChild)range.selectNodeContents(label.firstChild);
        const a=plus?.getBoundingClientRect(),b=label?.firstChild?range.getBoundingClientRect():null;
        return {hasPlus:!!plus,sameRow:!!a && !!b && a.top<b.bottom && b.top<a.bottom,afterLabel:!!a && !!b && a.left>=b.right};
      });
      assert(executionHeading.hasPlus && executionHeading.sameRow && executionHeading.afterLabel,
        'The add-action plus sits beside the execution label rather than on a separate row');
      assert.equal(await page.$(`${editor} .behavior-sequence button.behavior-add-step`),null,'The action list has no redundant bottom plus row');
      assert.equal(await page.$('.behavior-board__focus-content footer'),null,'Response cards have no bottom action bar');
      assert.equal(await page.$(`${editor} .behavior-decision-membership`),null,'Execution cards omit decision summaries');
      assert.equal(await page.$(`${editor} .behavior-flow-outcome`),null,'Execution cards omit completion controls');
      assert.equal(await page.$('.workspace-transition-heading__eyebrow'),null,'Only the state route appears in the header');
      assert.equal(await page.$eval('.workspace-transition-heading__route',node=>node.textContent),'坐下站立');
      await page.click(`${editor} button.behavior-add-step`);
      await page.waitForSelector(`${editor} [data-pending-step="rise"]`);
      assert.equal(await page.$eval(`${editor} [data-field="pending_action"]`,node=>node.value),'',
        'The plus creates an empty selectable action rather than silently choosing an action');
      assert.equal(await page.$('[aria-label="保存状态机"]:not([disabled])'),null,'An unfinished action cannot be saved');
      assert.equal(await page.$eval('.workspace-transition-heading .behavior-execute',node=>node.disabled),true,
        'An unfinished action cannot be tested');
      await page.keyboard.press('Escape');
      await page.$eval('[data-behavior-edge="rise"]',node=>node.click());
      await page.waitForSelector(`${editor} [data-pending-step="rise"]`);
      await page.click(`${editor} [aria-label="移除待选动作"]`);
      assert.equal(await page.$(`${editor} [data-pending-step]`),null,'A blank action can be removed without changing saved steps');
      await page.click(`${editor} button.behavior-add-step`);
      const appendedAction=await page.$$eval(`${editor} [data-field="pending_action"] option`,nodes=>nodes.find(node=>node.textContent==='挥手').value);
      await page.select(`${editor} [data-field="pending_action"]`,appendedAction);
      await page.waitForSelector(`${editor} [data-behavior-step="1"]`);
      assert.equal(await page.$(`${editor} [data-pending-step]`),null,'Choosing the action replaces the blank with a real step');
      assert.equal(await page.$eval(`${editor} [aria-label="第 2 步动作"]`,node=>node.selectedOptions[0].textContent),'挥手');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Adding and selecting an action only edits the draft');
      assert.equal(await page.$(`${editor} [aria-label="触发事件"]`),null,'Internal candidates only display their shared trigger summary');
      assert.equal(await page.$(`${editor} .behavior-transition-options`),null,'No hidden advanced settings');
      assert.equal(await page.$(`${editor} [aria-label="动作完成方式"]`),null,'Completion follows visible graph markers');
      await openDecisionForSource('seated');
      const decision='[data-behavior-focus-decision]';
      await page.waitForSelector(`${decision} [aria-label="触发事件"]`);
      assert.equal(await page.$eval(`${decision} [data-field="gesture"]`,node=>node.value),'Closed_Fist');
      assert.equal(await page.$$eval(`${decision} [aria-label="触发事件"] option`,nodes=>nodes.some(node=>node.value==='system.timer')),false);
      assert.deepEqual(await page.$$eval(`${decision} [aria-label="响应决策"] option`,nodes=>nodes.map(node=>node.value)),['fixed','conditions','agent']);
      await page.select(`${decision} [aria-label="触发事件"]`,'');
      assert.equal(await page.$(`${decision} [data-field="gesture"]`),null,'Automatic continuation hides event parameters');
      assert.equal(await page.$$eval('.behavior-decision-event,[data-behavior-event-label]',nodes=>nodes.length),0,
        'Event editing remains in the decision editor without floating canvas text');
      await page.select(`${decision} [aria-label="触发事件"]`,'group:vision');
      await page.select(`${decision} .behavior-material__variant`,'vision.target_presence');
      await page.waitForSelector(`${decision} [data-field="target"]`);
      await page.type(`${decision} [data-field="target"]`,'blue cup');
      assert.equal(await page.$eval(`${decision} [data-field="target"]`,node=>node.value),'blue cup',
        'Editing event parameters continuously preserves input focus while the decision key changes');
      await page.select(`${decision} [aria-label="触发事件"]`,'vision.hand_gesture');
      await page.select(`${decision} [data-field="gesture"]`,'Open_Palm');
      await page.keyboard.press('Escape');
      assert.equal(await page.$eval('[aria-label="保存状态机"]',node=>node.disabled),false,
        await page.$eval('[aria-label="保存状态机"]',node=>node.title));
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>__records[0].revision===2 && !document.querySelector('.behavior-save'));
      const save=await page.evaluate(()=>__writes.find(write=>write.url==='/api/training/board/save'));
      assert.equal(save.body.teaching_id,'graph_interaction');assert.equal(save.body.expected_revision,1);
      assert.equal(save.body.connections,undefined);
      assert.equal(save.body.definition.graph.transitions.length,2);
      assert.equal(save.body.definition.graph.transitions[1].steps.length,2,'The selected appended action is saved exactly once');
      assert.deepEqual(save.body.definition.graph.transitions[1].trigger.where,{gesture:'Open_Palm'});
      assert.equal(await page.evaluate(()=>__records.length),1);
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior')),false);
      await page.click('[aria-label="新建行为"]');
      await page.waitForFunction(()=>!document.querySelector('[data-behavior-node]'));
      await page.click('[data-capability-tab="states"]');
      await page.$eval('[data-behavior-capability="body_state:standing"]',node=>node.click());
      const point=await page.$eval('.behavior-board__canvas',node=>{const rect=node.getBoundingClientRect();return{x:rect.left+180,y:rect.top+150};});
      await page.mouse.click(point.x,point.y);
      await page.waitForSelector('[data-behavior-node]');
      await page.click('[data-capability-tab="actions"]');
      const hello=await page.evaluate(()=>BehaviorDraft.capabilities(__fixtures.go2.card,__fixtures.go2.catalog).actions.flatMap(item=>item.variants || [item]).find(item=>item.action==='Hello').id);
      await page.$eval(`[data-behavior-capability="${hello}"]`,node=>node.click());
      await page.$eval('[data-behavior-node] .behavior-state__content',node=>node.click());
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===1 && document.querySelectorAll('[data-behavior-edge]').length===1);
      await page.keyboard.press('Escape');
      assert.equal(await page.$$eval('[data-behavior-node-role]',nodes=>nodes.length),1,
        'A same-pose action reuses one state node and finishes after one self-loop.');

      assert.equal(await page.$eval('[aria-label="保存状态机"]',node=>node.disabled),true,
        'A single native action cannot be saved as an independent library behavior.');
      assert.deepEqual(errors,[]);
      console.log('PASS: one behavior Record, repeated physical states, internal event editing, explicit entry/terminal markers and whole-graph save without startup explanations or a whole-behavior run button.');
      return;
    }
    if(process.argv.includes('--recognition-events')) {
      await page.setViewport({width:1440,height:1000});
      await page.click('[aria-label="新建行为"]');
      await page.click('[data-capability-tab="events"]');
      const hand='.behavior-shelf [data-behavior-capability="vision.hand_gesture"]';
      const body='.behavior-shelf [data-behavior-capability="vision.body_posture"]';
      await page.waitForSelector(hand);
      await page.waitForSelector(body);
      assert.equal(await page.$eval(`${hand} .behavior-capability__label`,node=>node.textContent),'手势识别');
      assert.equal(await page.$eval(`${body} .behavior-capability__label`,node=>node.textContent),'姿态识别');
      assert.equal(await page.$$eval(`${body} select`,nodes=>nodes.length),1,
        'Posture recognition directly selects the concrete posture without a category selector.');
      for(const selector of [hand,body])
        assert.equal(await page.$eval(selector,node=>node.closest('.behavior-event-group').getAttribute('aria-label')),'本机感知');
      assert.deepEqual(await page.$$eval(`${hand} [data-field="gesture"] option`,nodes=>nodes.map(node=>node.textContent)),
        ['握拳','张掌','食指朝上','点赞','拇指朝下','V 手势','我爱你手势']);
      await page.select(`${hand} [data-field="gesture"]`,'Thumb_Up');
      assert.equal(await page.$eval(`${hand} [data-field="gesture"]`,node=>node.value),'Thumb_Up');
      await page.select(`${body} [data-field="posture"]`,'both_hands_raised');
      assert.equal(await page.$eval(`${body} [data-field="posture"]`,node=>node.value),'both_hands_raised');
      assert.equal(await page.$(`${body} .behavior-material__variant`),null);
      assert.deepEqual(await page.$$eval(`${body} [data-field="posture"] option`,nodes=>nodes.map(node=>node.textContent)),
        ['站立','下蹲','单手举起','双手举起','双臂平举','蹲后站起']);
      await page.select(`${body} [data-field="posture"]`,'crouch_to_stand');
      assert.equal(await page.$eval(`${body} [data-field="posture"]`,node=>node.value),'crouch_to_stand');
      assert.equal(await page.$(`${body} [data-field="from"], ${body} [data-field="to"]`),null);
      assert.doesNotMatch(await page.$eval(body,node=>node.textContent),/原动作|新动作|原姿态/);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'recognition-events.png')});
        await (await page.$('.behavior-event-group[aria-label="本机感知"]'))
          .screenshot({path:path.join(process.env.SCREENSHOT_DIR,'recognition-materials.png')});}
      assert.equal(await page.evaluate(()=>__writes.length),0,'Recognition condition editing cannot save or dispatch a behavior.');
      assert.deepEqual(errors,[]);
      console.log('PASS: Card-derived gesture/action materials, Chinese conditions, exact variants and no edit side effects.');
      return;
    }
    if(process.argv.includes('--visual-events')) {
      await page.click('[aria-label="新建行为"]');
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
      assert(await page.$('.behavior-shelf'),'Native lamp controls retain the Card-derived capability shelf');
      await checkStateVisuals('lamp');
      const lampConnections=await checkConnectionAvailability();
      assert(lampConnections.some(item=>item.available) && lampConnections.some(item=>!item.available),'Lamp paths distinguish current usable conversions from other source states');
      assert.notEqual(lampConnections.find(item=>item.available).stroke,lampConnections.find(item=>!item.available).stroke,'Available paths add a neutral brightness distinction');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'lamp-availability-desktop.png')});}
      assert.equal(await page.$('.behavior-state__menu'),null,'Native lamp state definitions stay protected from editing');
      const lampMaterials=await page.evaluate(()=>{
        const capabilities=BehaviorDraft.capabilities(__fixtures.lamp.card,__fixtures.lamp.catalog);
        return {expected:[...capabilities.actions,...capabilities.skills].map(item=>item.id),
          actual:[...document.querySelectorAll('.behavior-shelf__items--actions [data-behavior-capability]')].map(node=>node.dataset.behaviorCapability)};
      });
      assert.deepEqual(lampMaterials.actual,lampMaterials.expected,'Lamp action materials come from the current Card capabilities');
      assert.deepEqual(await page.evaluate(()=>{
        const graph=BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog);
        return [...new Set(graph.edges.flatMap(edge=>edge.alternatives.map(choice=>choice.label)))].sort();
      }),['关灯','常亮','闪烁'].sort());
      const steady=await openBaseAction('lamp','SET_STEADY','OFF');
      await checkActionRows(steady);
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
      assert.equal(await page.$eval('.behavior-board__focus-content .behavior-execute',node=>node.disabled),false);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'lamp-color-picker.png')});}
      await page.keyboard.press('Escape');
      assert.equal(await page.$('[data-behavior-color-panel]'),null,'Escape closes the picker without closing the transition.');
      assert.equal(await page.$eval(swatch,node=>document.activeElement===node),true);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Color editing cannot emit a command');
      await page.click('.behavior-board__focus-content .behavior-execute');
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='SET_STEADY'));
      const chosen=await page.evaluate(()=>__writes.at(-1).body);
      assert.equal(chosen.action,'SET_STEADY','Editing native color parameters retains the direct Card command');
      assert.equal(chosen.params.brightness,180);
      assert.deepEqual(Object.keys(chosen.params).sort(),['b','brightness','g','r']);
      assert(chosen.params.b>chosen.params.r && chosen.params.b>chosen.params.g,
        'The chosen blue hue reaches the native command parameters.');
      await page.click(swatch);
      await page.click('.behavior-color-panel__inherit');
      await page.click('.behavior-color-panel__brightness .behavior-color-panel__inherit');
      await page.click('[aria-label="关闭调色板"]');
      assert.equal(await page.$eval(swatch,node=>node.classList.contains('is-inherited')),true);
      // Remount to discard the unsaved edited transition before testing native controls.
      await page.evaluate(()=>__render('go2'));
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===8);
      await page.evaluate(()=>__render('lamp'));
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-edge]').length===9 && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true');
      for(const value of ['OFF','ON','BLINKING']) {
        await page.evaluate(value=>{window.__lampState={ism:value,ts:Date.now()/1000};__render('lamp');},value);
        await page.waitForFunction(value=>{const graph=BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog),id=graph.nodes.find(node=>node.value===value).id;return document.querySelector(`[data-behavior-node="${id}"]`)?.classList.contains('is-live');},{},value);
        for(const action of ['SET_STEADY','TURN_OFF','BLINK']) {
          const selector=await openBaseAction('lamp',action,value);
          await checkActionRows(selector);
          const before=await page.evaluate(()=>__writes.length);
          await page.waitForSelector('.behavior-board__focus-content .behavior-execute:not([disabled])');
          await page.click('.behavior-board__focus-content .behavior-execute');
          await page.waitForFunction(before=>__writes.length>before,{},before);
          assert.deepEqual(await page.evaluate(()=>__writes.at(-1).body),{action,params:action==='BLINK'?{count:0}:{}},'The UI sends only the three canonical physical actions');
          const measured=await page.evaluate(value=>({
            expected:BehaviorDraft.baseGraph(__fixtures.lamp.card,__fixtures.lamp.catalog).nodes.find(node=>node.value===value).id,
            actual:[...document.querySelectorAll('.behavior-state.is-live')].map(node=>node.dataset.behaviorNode),
          }),value);
          assert.deepEqual(measured.actual,[measured.expected],'An accepted command cannot invent the measured state');
        }
      }
      await page.setViewport({width:390,height:844});
      const mobile=await openBaseAction('lamp','SET_STEADY','BLINKING');
      await checkActionRows(mobile);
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
      console.log('PASS: three canonical lamp actions across nine ordered state pairs, inherited values, exact edited behavior steps and unchanged native dispatch.');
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
          origins:['user_delegated','agent_autonomous'],reusable:true,trigger:null,situation:null,emotion:null,cooldown_s:null};
        const record={teaching_id:'person_greeting',unit_id:'go2',name:'看到人站起来并打招呼',revision:1,
          capability_hash:catalog.hash,definition,desired_status:'enabled',loaded_revision:1,load_status:'loaded',
          created_at:1,updated_at:2};
        __records=[record,{...structuredClone(record),teaching_id:'paused_greeting',name:'夜间见面教导',desired_status:'disabled'}];
        __emit({type:'training.updated',unit_id:'go2'});
      });
      await page.waitForSelector('[data-teaching-library-item="paused_greeting"]');
      assert.equal(await page.$$eval('[data-teaching-library-item]',rows=>rows.length),2);
      assert.equal(await page.$eval('.teaching-library__toggle',node=>node.getAttribute('aria-expanded')),'true');
      const beforeExpand=await page.$eval('.behavior-board__world',node=>node.innerHTML);
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      assert.equal(await page.$eval('.teaching-library__toggle',node=>node.getAttribute('aria-expanded')),'true');
      assert.equal(await page.$eval('.behavior-board__world',node=>node.innerHTML),beforeExpand,
        'Expanding navigation does not change the current graph');
      assert.equal(await page.$('.teaching-library input,.teaching-library select,.teaching-library__scrim'),null);
      const railText=await page.$eval('.teaching-library',node=>node.textContent);
      assert.doesNotMatch(railText,/等待加载|已加载|筛选|搜索|自动应用|v1/);
      assert.match(railText,/已停用/,'Disabled behavior status remains visible beside its name');
      await page.click('[aria-label="打开行为：夜间见面教导"]');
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
      await page.click('[aria-label="新建行为"]');
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===0);
      await page.click('[aria-label="打开行为：看到人站起来并打招呼"]');
      await page.waitForSelector('.confirmation-dialog');
      await page.click('.confirmation-dialog__actions button:first-child');
      assert.equal(await page.$$eval('[data-behavior-node]',nodes=>nodes.length),0,'Cancel switching preserves the current unsaved draft');
      await page.click('[aria-label="打开行为：看到人站起来并打招呼"]');
      await page.click('.confirmation-dialog__actions button:last-child');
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
          assert(rail.top<=rail.boardTop && Math.abs(rail.bottom-rail.boardBottom)<1,'The resource rail spans the complete editor');
          assert(rail.width<=190 && rail.width>=100,'Resource names remain readable on desktop and mobile');
          assert(Math.abs(rail.shelfWidth-rail.rowWidth)<1,'The capability shelf keeps its full width');
          await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`teaching-${label}.png`)});
        }
      }
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior')),false,
        'Opening and switching state machines never dispatch physical actions');
      assert.deepEqual(errors,[]);
      await page.click('[aria-label="收起编排目录"]');
      assert.equal(await page.$eval('.teaching-library',node=>node.getBoundingClientRect().width),32);
      assert.equal(await page.$$eval('[data-behavior-edge]',nodes=>nodes.length),1,'Collapsing preserves the opened teaching');
      assert.equal(await page.$('.device-header__settings,.device-settings-panel'),null,'Retired device settings must not remain');
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      const opened=await page.$eval('.behavior-board__world',node=>node.innerHTML);
      await page.focus('[data-teaching-library-item="paused_greeting"]');await page.keyboard.press('ArrowLeft');
      await page.waitForSelector('[data-teaching-delete="paused_greeting"]');
      assert.equal(await page.$eval('.behavior-board__world',node=>node.innerHTML),opened,'Revealing deletion must not open its behavior');
      await page.evaluate(()=>{window.__deleteFailure=true;});
      await page.click('[data-teaching-delete="paused_greeting"]');
      await page.waitForSelector('.confirmation-dialog[open]');
      assert.ok(await page.$('[data-teaching-library-item="paused_greeting"]'),'An unconfirmed deletion retains the record');
      await page.click('.confirmation-dialog .btn--danger');
      await page.waitForSelector('.confirmation-dialog__error');
      assert.ok(await page.$('[data-teaching-library-item="paused_greeting"]'),'A failed deletion retains the record');
      await page.evaluate(()=>{window.__deleteFailure=false;});
      await page.click('.confirmation-dialog .btn--danger');
      await page.waitForFunction(()=>!document.querySelector('[data-teaching-library-item="paused_greeting"]'));
      assert.equal(await page.$eval('.behavior-board__world',node=>node.innerHTML),opened,'Deleting another record preserves the opened graph');
      const deletes=await page.evaluate(()=>__writes.filter(write=>write.options?.method==='DELETE' || write.url==='/api/training/paused_greeting'));
      assert.equal(deletes.length,2);
      assert(deletes.every(write=>write.body.expected_revision===1 && write.body.capability_hash===fixture.go2.catalog.hash),
        'Swipe removal retains exact revision and capability validation');
      const currentNode=await page.$eval('[data-behavior-node]',node=>{const r=node.getBoundingClientRect();return{x:r.left+r.width/2,y:r.top+r.height/2};});
      await page.mouse.move(currentNode.x,currentNode.y);await page.mouse.down();
      await page.mouse.move(currentNode.x+10,currentNode.y+10,{steps:4});await page.mouse.up();
      await page.focus('[data-teaching-library-item="person_greeting"]');await page.keyboard.press('ArrowLeft');
      await page.waitForSelector('[data-teaching-delete="person_greeting"]');
      await page.click('[data-teaching-delete="person_greeting"]');
      await page.waitForSelector('.confirmation-dialog[open]');
      await page.click('.confirmation-dialog .btn--danger');
      await page.waitForFunction(()=>document.querySelector('.workspace-title--readonly')?.textContent==='基础状态机'
        && !document.querySelector('[data-teaching-library-item="person_greeting"]'));
      assert.equal(await page.$('.behavior-board__footer .behavior-text-button'),null,
        'Removing the opened teaching discards its unsaved copy rather than offering to restore it');
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.body?.action==='run_behavior')),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: resource navigation, swipe removal with real receipts, failure retention, exact versions, current-selection cleanup and no settings duplication.');
      return;
    }
    if(process.argv.includes('--ports')) {
      await page.setViewport({width:1440,height:1000});
      await page.click('[aria-label="适应完整状态机"]');
      await page.evaluate(()=>{
        const {card,catalog}=__fixtures.go2;
        const edge=catalog.transitions.find(edge=>edge.trainable&&edge.action==='StandDown'&&edge.src==='standing');
        const definition=BehaviorDraft.definitionFor([BehaviorDraft.stepFor(edge)]);
        const record={unit_id:'go2',teaching_id:'port-layout',name:'锚点教导',revision:1,
          capability_hash:catalog.hash,definition,desired_status:'enabled',loaded_revision:1,load_status:'loaded',
          layout:{nodes:[{id:'behavior_start',field:edge.state_field,value:edge.src,x:530,y:230},
            {id:'behavior_step_0',field:edge.state_field,value:edge.dst,x:110,y:230}],
            edges:[{id:'behavior_main',position:{x:290,y:220},inputSide:'right',outputSide:'left'}]}};
        __records=[record];__emit({type:'training.updated',unit_id:'go2'});
      });
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      await page.waitForSelector('[data-teaching-library-item="port-layout"]');
      verbose('Ports: opening saved teaching');
      await page.click('[data-teaching-library-item="port-layout"]');
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      verbose('Ports: saved teaching opened');
      const relation=await page.evaluate(()=>BehaviorDraft.graphFromRecord(__fixtures.go2.card,__fixtures.go2.catalog,__records[0]).edges[0]);
      const card=`[data-behavior-edge="${relation.id}"]`;
      await page.$eval(card,node=>node.click());
      const input=`${card} [data-port-role="input"]`,output=`${card} [data-port-role="output"]`;
      assert.equal(await page.$eval(input,node=>node.dataset.portSide),'right','Standing to lying enters the nearer right side');
      assert.equal(await page.$eval(output,node=>node.dataset.portSide),'left');
      const endpoints=await page.evaluate(id=>{
        const group=document.querySelector(`[data-behavior-connection="${id}"]`);
        return [...group.querySelectorAll('.behavior-connection-line')].map(path=>{
          const p=path.getPointAtLength(path.getTotalLength()),m=path.getScreenCTM(),q=new DOMPoint(p.x,p.y).matrixTransform(m);
          return {x:q.x,y:q.y,marker:path.getAttribute('marker-end')};
        });
      },relation.id);
      const inputPoint=await page.$eval(input,node=>{const r=node.getBoundingClientRect();return{x:r.left+r.width/2,y:r.top+r.height/2};});
      assert(Math.hypot(endpoints[0].x-inputPoint.x,endpoints[0].y-inputPoint.y)<2,'The input arrow ends on the physical right port');
      assert(endpoints.every(point=>point.marker?.startsWith('url(')),'Each segment retains its logical arrow direction');
      await page.keyboard.press('Escape');
      await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      verbose('Ports: reconnecting input');
      await page.click(input);
      await clickStateBoundary(relation.source,'top',.23);
      await page.waitForSelector(`${card}[data-behavior-draft="true"]`);
      assert.equal(await page.$eval(input,node=>node.dataset.portSide),'right','Reconnect keeps input role independent of the right side');
      assert.equal(await page.$eval(output,node=>node.dataset.portSide),'left');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>!document.querySelector('.behavior-save'));
      verbose('Ports: saved');
      const saved=await page.evaluate(()=>__writes.find(write=>write.url==='/api/training/board/save').body.layout);
      assert.equal(saved.edges[0].sourcePort,'top');
      assert(Math.abs(saved.edges[0].sourceAnchor.x-.23)<.02,'A non-midpoint source attachment is saved at the chosen boundary location');
      assert.equal(saved.edges[0].sourceAnchor.y,0);
      assert.equal(saved.edges[0].inputSide,'right');assert.equal(saved.edges[0].outputSide,'left');
      await page.click('.teaching-library__base');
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
    if(process.argv.includes('--editing') || process.argv.includes('--editor-placement')) {
      const directory=process.env.SCREENSHOT_DIR;
      if(directory)fs.mkdirSync(directory,{recursive:true});
      const closeEditor=async()=>{
        const point=await page.$eval('.behavior-board__focus-backdrop',node=>{
          const r=node.getBoundingClientRect(),p=document.querySelector('.behavior-board__focus-content').getBoundingClientRect();
          return [{x:r.left+3,y:r.top+3},{x:r.right-3,y:r.top+3},{x:r.left+3,y:r.bottom-3},{x:r.right-3,y:r.bottom-3}]
            .find(point=>point.x<p.left || point.x>p.right || point.y<p.top || point.y>p.bottom);
        });
        await page.mouse.click(point.x,point.y);
        await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      };
      const snapshot=()=>page.evaluate(()=>({
        view:document.querySelector('.behavior-board__world').style.transform,
        nodes:[...document.querySelectorAll('[data-behavior-node]')].map(node=>[node.dataset.behaviorNode,node.style.left,node.style.top]),
        edges:[...document.querySelectorAll('[data-behavior-edge]')].map(node=>[node.dataset.behaviorEdge,node.style.left,node.style.top])}));
      for(const [width,height] of [[1440,1000],[390,844],...(process.argv.includes('--editor-placement')?[[1024,600],[700,360]]:[])]) {
        await page.setViewport({width,height});
        await page.click('[aria-label="适应完整状态机"]');
        const id=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).edges
          .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action==='Hello')).id);
        const label=`[data-behavior-edge="${id}"]`,editor=`[data-behavior-focus-edge="${id}"]`;
        const before=await snapshot();
        await page.$eval(label,node=>node.click());
        await page.waitForSelector(editor,{visible:true});
        await page.waitForFunction(()=>{const r=document.querySelector('.behavior-board__focus-content').getBoundingClientRect();
          const c=document.querySelector('.workbench-modal-portal .behavior-board__focus-content')?{left:0,top:0,right:innerWidth,bottom:innerHeight}:document.querySelector('.behavior-board__canvas').getBoundingClientRect();
          return r.left>=c.left && r.top>=c.top && r.right<=c.right+1 && r.bottom<=c.bottom+1;});
        const geometry=await page.evaluate(id=>{
          const label=document.querySelector(`[data-behavior-edge="${id}"]`).getBoundingClientRect();
          const element=document.querySelector('.behavior-board__focus-content'),card=element.getBoundingClientRect();
          const mask=getComputedStyle(document.querySelector('.behavior-board__focus-backdrop'));
          const gap=Math.max(card.left-label.right,label.left-card.right,card.top-label.bottom,label.top-card.bottom);
          return {gap,placement:element.dataset.placement,top:card.top,bottom:card.bottom,height:card.height,
            blur:mask.backdropFilter,background:mask.backgroundColor};
        },id);
        assert(geometry.gap>=11,'The editor leaves the original transition label visible with a gap');
        if(width<=700){
          assert(geometry.placement==='top'?geometry.top<2:Math.abs(geometry.bottom-height)<2,'The mobile sheet chooses a viewport edge clear of its label');
          assert(geometry.height<=height*.83+2,'The mobile editor leaves room above or below the sheet');
        }
        assert.equal(geometry.blur,'none','Canvas labels remain sharp while editing');
        assert.equal(geometry.background,'rgba(0, 0, 0, 0)','The canvas remains readable behind the contextual editor');
        if(await page.$('.behavior-board__focus-content[data-constrained="true"]')){
          await page.$eval('.behavior-board__focus-content',node=>{node.scrollTop=node.scrollHeight;});
          assert(await page.$eval('.behavior-board__focus-content',node=>{const p=node.getBoundingClientRect(),f=node.querySelector('footer').getBoundingClientRect();return f.top>=p.top && f.bottom<=p.bottom+1;}),'A short viewport still permits reaching the action bar by scrolling');
        }
        assert.equal(await page.$('.behavior-collapse'),null,'There is no redundant collapse button');
        assert.deepEqual(await snapshot(),before,'Opening a card does not change the graph or camera');
        if(directory)await page.screenshot({path:path.join(directory,`event-editor-${width}.png`)});
        await closeEditor();
        assert.equal(await page.$eval(label,node=>node.dataset.transitionSelected),'true','Clicking blank space preserves selection');
        await page.$eval(label,node=>node.click());
        await page.keyboard.press('Escape');
        await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      }
      if(process.argv.includes('--editor-placement')){
        assert.equal(await page.evaluate(()=>__writes.length),0,'Repositioning and dismissing the editor cannot save or dispatch');
        assert.deepEqual(errors,[]);
        console.log('PASS: desktop/mobile editors avoid their transition labels, stay in bounds, keep the canvas sharp, preserve the camera and dismiss with outside click/Escape.');
        return;
      }
      await page.setViewport({width:1440,height:1000});
      const id=await page.evaluate(()=>BehaviorDraft.baseGraph(__fixtures.go2.card,__fixtures.go2.catalog).edges
        .find(edge=>edge.alternatives.some(choice=>choice.controlTransition.action==='Hello')).id);
      const label=`[data-behavior-edge="${id}"]`,editor=`[data-behavior-focus-edge="${id}"]`;
      await page.$eval(label,node=>node.click());
      const before=await snapshot();
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true',
        'Viewing a base action does not navigate to a new behavior');
      assert.equal(await page.$('.behavior-name,.behavior-propose,[data-teaching-library-draft]'),null,
        'Opening an unchanged base transition does not create a separate teaching');
      assert.deepEqual(await snapshot(),before,'Opening the base action preserves the entire diagram');
      assert(await page.$('.behavior-shelf'),'Inspecting native controls retains the Card-derived capability shelf');
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true');
      assert.equal(await page.$('.behavior-name,.behavior-propose,[data-teaching-library-draft]'),null);
      await closeEditor();
      await page.$eval(label,node=>node.click());
      assert.equal(await page.$eval(editor,node=>node.dataset.stepCount),'1','Closing and reopening retains the native definition');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Inspecting native controls never saves or dispatches');
      assert.equal(await page.$$eval('.behavior-board__footer button',buttons=>buttons.some(button=>button.textContent==='存为教导')),false,
        'The base state machine has no save-as-teaching entry');
      await closeEditor();
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      await page.click('[aria-label="新建行为"]');
      assert.equal(await page.$('.confirmation-dialog'),null,'Viewing unchanged base transitions does not produce an unsaved-teaching navigation prompt');
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===0);
      assert.equal(await page.$$eval('.behavior-board__footer button',buttons=>buttons.some(button=>button.textContent==='恢复草案')),false,
        'An unchanged base transition is not an independent restorable teaching draft');
      await page.click('.teaching-library__base');
      await page.click('.confirmation-dialog__actions button:last-child');
      await page.waitForSelector(label);
      assert.equal(await page.$eval(label,node=>node.dataset.stepCount),'1','Returning to the unchanged base view keeps its declared topology');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Leaving an unchanged base transition never saves it');
      // Saved teachings still update their original identity and revision.
      await page.evaluate(()=>{
        const {catalog}=__fixtures.go2;
        const step=action=>BehaviorDraft.stepFor(catalog.transitions.find(edge=>edge.action===action && edge.src==='standing'));
        __records=[{unit_id:'go2',teaching_id:'existing',revision:3,name:'已有行为',capability_hash:catalog.hash,
          desired_status:'enabled',loaded_revision:3,load_status:'loaded',
          definition:BehaviorDraft.reusableDefinition(BehaviorDraft.definitionFor([step('Stretch'),step('Hello')]))}];
        __render('lamp');
      });
      await page.waitForFunction(()=>document.querySelectorAll('[data-behavior-node]').length===3);
      await page.evaluate(()=>__render('go2'));
      await page.waitForSelector('[data-teaching-library-item="existing"]');
      if(await page.$('[aria-label="展开编排目录"]'))await page.click('[aria-label="展开编排目录"]');
      await page.click('[data-teaching-library-item="existing"]');
      await page.waitForSelector('[data-behavior-edge="behavior_main"]');
      await page.$eval('[data-behavior-edge="behavior_main"]',node=>node.click());
      const dance=await page.$$eval('[data-behavior-focus-edge="behavior_main"] [data-field="action"] option',nodes=>nodes.find(node=>node.textContent==='舞蹈1').value);
      await page.select('[data-behavior-focus-edge="behavior_main"] [data-field="action"]',dance);
      await page.waitForSelector('[aria-label="保存状态机"]:not([disabled])');
      await page.click('[aria-label="保存状态机"]');
      await page.waitForFunction(()=>__writes.some(write=>write.url==='/api/training/board/save'));
      const update=await page.evaluate(()=>__writes.find(write=>write.url==='/api/training/board/save').body);
      assert.equal(update.operation,'update');assert.equal(update.teaching_id,'existing');assert.equal(update.expected_revision,3);
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.url.startsWith('/api/commands/'))),false);
      assert.deepEqual(errors,[]);
      console.log('PASS: desktop/mobile controls avoid labels, keep the canvas clear, support blank/Escape dismissal, protect native definitions and update independent saved behaviors.');
      return;
    }
    if(process.argv.includes('--control')) {
      await page.setViewport({width:1440,height:1000});
      await checkConnectionAvailability();
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'go2-availability-desktop.png')});}
      const greeting=await page.evaluate(()=>BehaviorDraft.capabilities(__fixtures.go2.card,__fixtures.go2.catalog).actions.find(item=>item.action==='Hello').id);
      await page.$eval(`[data-behavior-capability="${greeting}"]`,node=>node.click());
      await page.waitForSelector('[data-behavior-focus-edge]',{visible:true});
      assert.equal(await page.$eval('[data-behavior-focus-edge] [data-field="action"]',node=>node.selectedOptions[0].textContent),'挥手');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Selecting a native capability only opens manual controls');
      await page.keyboard.press('Escape');
      const native=fixture.go2.card.state_machine.regions.flatMap(region=>region.transitions)
        .find(edge=>edge.velocity_control);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Opening controls never starts physical movement');
      const entryId=await page.$eval(`[data-direct-control="${native.id}"]`,node=>node.dataset.behaviorEdge);
      await page.$eval(`[data-behavior-edge="${entryId}"]`,node=>node.click());
      let entry=`[data-behavior-focus-edge="${entryId}"]`;
      const executeEntry=()=>entry.includes("data-behavior-focus-edge")?`.behavior-board__focus-content:has(${entry})`:entry;
      await page.waitForSelector(entry,{visible:true});
      await page.select(`${entry} [data-field="direction"]`,'backward');
      assert.equal(await page.$eval(`${entry} [data-field="direction"]`,node=>node.value),'backward');
      await page.select(`${entry} [data-field="direction"]`,'forward');
      await page.waitForSelector(entry);
      assert.equal(await page.$eval(`${entry} [data-field="action"]`,node=>node.selectedOptions[0].textContent),'移动');
      assert.deepEqual(await page.$$eval(`${entry} input`,nodes=>nodes.map(node=>node.dataset.field)),['speed']);
      assert.equal(await page.$('.device-joysticks'),null,'The state machine supplies basic movement without a joystick');
      assert.equal(await page.$(`${entry} [data-field="event"]`),null,
        'Continuous manual movement cannot acquire event triggers');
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
      await page.click(`${executeEntry()} [aria-label="开始持续移动"]`);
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
      await page.waitForSelector(`${executeEntry()} [aria-label="停止移动"]:not([disabled])`);
      await checkConnectionAvailability();
      assert.equal(await page.$eval(`[data-behavior-connection="${entryId}"]`,node=>node.dataset.transitionAvailable),'false','An enabled movement stop button does not highlight a new movement transition');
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
      await page.waitForSelector(`${executeEntry()} [aria-label="开始持续移动"]:not([disabled])`);
      await page.$eval(entry,node=>node.click());
      entry=`[data-behavior-focus-edge="${entryId}"]`;
      await page.waitForSelector(entry,{visible:true});
      await page.select(`${entry} [data-field="direction"]`,'backward');
      await page.keyboard.press('Escape');
      entry=`[data-behavior-edge="${entryId}"]`;
      await page.click(`${executeEntry()} [aria-label="开始持续移动"]`);
      await page.waitForFunction(old=>__writes.some(write=>write.body?.action==='velocity' && write.body.params.vx<0
        && write.body.params.controller_id!==old),{},last.controller_id);
      await page.evaluate(()=>window.dispatchEvent(new Event('blur')));
      await page.waitForFunction(old=>{const writes=__writes.filter(write=>write.body?.action==='velocity');
        const frame=writes.at(-1)?.body.params;return frame && frame.controller_id!==old && !frame.vx && !frame.vy && !frame.vyaw;},{},last.controller_id);
      await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
      await page.waitForSelector(`${executeEntry()} [aria-label="开始持续移动"]:not([disabled])`);
      await page.$eval(entry,node=>node.click());
      entry=`[data-behavior-focus-edge="${entryId}"]`;
      await page.waitForSelector(entry,{visible:true});
      await page.click(`${entry} [data-field="speed"]`,{clickCount:3});await page.keyboard.press('Backspace');
      await page.type(`${entry} [data-field="speed"]`,'0.6');
      assert.equal(await page.$eval(`${executeEntry()} [aria-label="开始持续移动"]`,node=>node.disabled),true,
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
      assert.equal(await page.$eval(`${colorCard} [aria-label="第 1 步动作"]`,node=>node.selectedOptions[0].textContent),'常亮',
        'Opening the canonical steady control already selects its current action group');
      await page.waitForSelector(`${colorCard} .behavior-color-swatch`,{visible:true});
      await page.click(`${colorCard} .behavior-color-swatch`);
      await page.focus('[aria-label="灯光色谱"]');await page.keyboard.press('End');
      await page.click('[aria-label="关闭调色板"]');
      assert.equal(await page.$eval('.teaching-library__base',node=>node.getAttribute('aria-pressed')),'true',
        'Choosing a default control and its parameters does not create a teaching');
      assert.equal(await page.$eval(`.behavior-board__focus-content:has(${colorCard}) .behavior-execute`,node=>node.disabled),false,
        JSON.stringify(await page.$eval(colorCard,node=>({title:node.closest('.behavior-board__focus-content').querySelector('.behavior-execute').title,
          inputs:[...node.querySelectorAll('input')].map(input=>({field:input.dataset.field,value:input.value})),rect:node.getBoundingClientRect().toJSON()}))));
      await page.click(`.behavior-board__focus-content:has(${colorCard}) .behavior-execute`);
      await page.waitForFunction(()=>__writes.some(write=>write.body?.action==='SET_STEADY'));
      const params=await page.evaluate(()=>__writes.find(write=>write.body?.action==='SET_STEADY').body.params);
      assert.equal(params.r,255);assert.equal(params.g,0);assert.equal(params.b,0);
      assert.equal(await page.evaluate(()=>__writes.some(write=>write.url==='/api/training/board/save' || write.url==='/api/training/workboards/save')),false,
        'Native parameter controls do not save a teaching');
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
      const stationary=graph.links.find(edge=>edge.source===moving.id && edge.target===standing.id)
        || graph.edges.find(edge=>edge.source===moving.id && edge.target===standing.id);
      assert.ok(stationary,'The Card-declared return from moving to standing remains visible');
      if(graph.links.includes(stationary))
        assert.equal(await page.$(`[data-behavior-edge="${stationary.id}"]`),null,'A passive return path is not a feedback card');
      assert.ok(await page.$(`[data-behavior-connection="${stationary.id}"] path`),'The declared return arrow remains visible');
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
      assert.equal(await page.$$eval('.behavior-state__boundary',nodes=>nodes.length),0,'Protected base states do not expose authoring boundaries');
      assert(geometry.grid,'Initial state centers align to the shared 20px grid');
      assert.deepEqual(geometry.overlaps,[],'Initial measured state nodes and event cards do not overlap');
      const before=await snapshot();
      await page.$eval(`[data-behavior-edge="${movement.id}"]`,node=>node.click());
      assert.deepEqual(await snapshot(),before,'Selecting a transition does not rearrange nodes, labels, routes or camera');
      await page.keyboard.press('Escape');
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
      await page.click('[aria-label="自动整理画布"]');
      await page.waitForFunction(count=>__layoutRuns>count && document.querySelector('.behavior-board').getAttribute('aria-busy')!=='true',{},initialLayoutRuns);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Dragging and arranging never dispatch or save');
      assert.deepEqual(errors,[]);
      await page.evaluate(()=>{window.__delayLayout=true;});
      await page.click('[aria-label="自动整理画布"]');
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
      assert.equal(await page.$('[data-behavior-draft="true"]'),null,'Base state boundaries cannot create editable transitions');
      assert.deepEqual(await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>node.dataset.behaviorNode)),graph.nodes.map(node=>node.id),
        'Dragging base state boundaries preserves the device-declared state machine');
      assert.equal(await page.evaluate(()=>__writes.length),0,'Connecting motion ports never dispatches a task');
      console.log('PASS: motion round trip without feedback cards, stable layout and protected base state boundaries.');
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
      const main=await openBehaviorAction('go2','NAVIGATE','standing');
      assert.equal(await page.$$eval(`${main} [aria-label="第 1 步动作"] option`,nodes=>nodes.filter(node=>node.textContent==='导航到目标').length),1,
        'Navigation uses the single Card-declared skill and its destination schema');
      const diagram=()=>page.evaluate(()=>({
        view:document.querySelector('.behavior-board__world').style.transform,
        nodes:[...document.querySelectorAll('[data-behavior-node]')].map(node=>[node.dataset.behaviorNode,node.style.left,node.style.top]),
        edges:[...document.querySelectorAll('[data-behavior-edge]')].map(node=>[node.dataset.behaviorEdge,node.style.left,node.style.top])}));
      const before=await diagram(),beforeParameterLayoutRuns=await page.evaluate(()=>__layoutRuns);
      const timingOptions=await page.$$eval(`${main} [aria-label="触发事件"] option`,nodes=>nodes.map(node=>node.textContent));
      assert(timingOptions.includes('用户请求') && timingOptions.includes('自动继续'),
        'The transition keeps both user requests and automatic continuation available');
      assert.deepEqual(await diagram(),before,'Inspecting behavior parameters preserves graph geometry');
      assert.equal(await page.evaluate(()=>__layoutRuns),beforeParameterLayoutRuns,'Inspection never invokes layout');
      assert.deepEqual(await page.$$eval(`${main} [data-field="target_type"] option`,nodes=>nodes.filter(node=>node.value).map(node=>node.value)),
        ['visual','location','coordinate'],'Destination choices come from the current navigation schema');
      await page.select(`${main} [data-field="target_type"]`,'location');
      await page.waitForSelector(`${main} [data-field="target"]`);
      const emptyWidth=await page.$eval(`${main} [data-field="target"]`,node=>node.getBoundingClientRect().width);
      await page.type(`${main} [data-field="target"]`,'工作台');
      assert((await page.$eval(`${main} [data-field="target"]`,node=>node.getBoundingClientRect().width))>emptyWidth,
        'A text field grows with its entered text instead of keeping an oversized fixed width');
      await page.select(`${main} [data-field="target_type"]`,'coordinate');
      assert.equal(await page.$(`${main} [data-field="target"]`),null,'Coordinates do not retain an inapplicable text target');
      await page.type(`${main} [data-field="x"]`,'1.5');await page.type(`${main} [data-field="y"]`,'2');
      assert.equal(await page.$eval(`${main} [data-field="x"]`,node=>node.value),'1.5');
      assert.equal(await page.$eval(`${main} [data-field="y"]`,node=>node.value),'2');
      await checkActionRows(main);
      await page.setViewport({width:390,height:844});
      const scrollable=`${main} .behavior-sequence`;
      assert(await page.$eval(scrollable,node=>node.scrollWidth>node.clientWidth),'Coordinate controls remain fully available through local horizontal scrolling');
      await page.focus(`${main} [aria-label="第 1 步动作"]`);
      await page.keyboard.press('Tab');await page.keyboard.press('Tab');await page.keyboard.press('Tab');
      assert.equal(await page.evaluate(()=>document.activeElement?.dataset.field),'y','Tab visits every coordinate input on the same row');
      assert(await page.$eval(scrollable,node=>node.scrollLeft>0),'Keyboard navigation scrolls the focused coordinate into view');
      await checkActionRows(main);
      await page.select(`${main} [data-field="target_type"]`,'visual');
      assert.equal(await page.$(`${main} [data-field="x"],${main} [data-field="y"]`),null,'Visual targets omit coordinate-only fields');
      await page.type(`${main} [data-field="target"]`,'放在窗边工作台最右侧的蓝色杯子');
      await checkActionRows(main);
      assert(await page.$eval(scrollable,node=>node.scrollWidth>node.clientWidth),'A long visual target never wraps the action into extra rows');
      await page.focus(scrollable);await page.keyboard.press('ArrowRight');
      await page.waitForFunction(selector=>document.querySelector(selector).scrollLeft>0,{},scrollable);
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'compact-navigation-mobile.png')});}
      const move=await page.$eval(`${main} [aria-label="第 1 步动作"]`,node=>[...node.options].find(option=>option.textContent==='按距离移动').value);
      await page.select(`${main} [aria-label="第 1 步动作"]`,move);
      await page.type(`${main} [data-field="distance_m"]`,'0.5');
      assert.equal(await page.$(`${main} .behavior-optional`),null);
      await page.type(`${main} [data-field="speed"]`,'0.2');
      assert.equal(await page.$eval(`${main} [data-field="speed"]`,node=>node.value),'0.2');
      assert.equal(await page.$eval(`${main} .behavior-step`,node=>getComputedStyle(node).flexWrap),'nowrap');
      await checkActionRows(main);
      await page.click(`${main} [aria-label="接续动作"]`);
      const hello=await page.evaluate(()=>BehaviorDraft.capabilities(__fixtures.go2.card,__fixtures.go2.catalog).actions.find(item=>item.action==='Hello').id);
      await page.select(`${main} [data-field="pending_action"]`,hello);
      await checkActionRows(main);
      const rows=await page.$$eval(`${main} .behavior-step`,nodes=>nodes.map(node=>node.getBoundingClientRect().top));
      assert.equal(rows.length,2);assert(rows[1]>rows[0],'Several actions occupy separate single rows');
      assert.equal(await page.$('.behavior-collapse-event'),null);
      assert.equal(await page.evaluate(()=>__writes.length),0,'Inline capability changes edit the draft without dispatching or saving');
      assert.deepEqual(errors,[]);
      console.log('PASS: Card navigation fields, compact action rows, local scrolling, mobile Tab navigation and multiple action rows without dispatch.');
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
              shelfPadding:document.querySelector('.behavior-shelf')?parseFloat(getComputedStyle(document.querySelector('.behavior-shelf')).paddingLeft):0,
              banner:rect('.device-page__header'),header:parseFloat(getComputedStyle(document.querySelector('.device-page__header')).paddingLeft),
              input:rect('.chat-input'),inputPadding:parseFloat(getComputedStyle(document.querySelector('.chat-input')).paddingLeft),
              scale:transform.a,font:parseFloat(getComputedStyle(document.querySelector('.behavior-state__label')).fontSize)*transform.a,ports};
          });
          assert(frame.scale>0 && frame.scale<=1,'Initial view must fit the complete graph');
          assert.equal(await page.$('[aria-label="恢复可读尺寸"]'),null);
          assert.equal(await page.$('.behavior-board__hint'),null);
          assert.equal(await page.$eval('.behavior-state',node=>node.offsetWidth),150);
          assert.deepEqual(await page.$$eval('[data-behavior-node]',nodes=>nodes.map(node=>node.querySelectorAll('.behavior-state__boundary [data-port-kind="state"],.behavior-state__boundary[data-port-kind="state"]').length)),Array(key==='go2'?4:3).fill(0));
          assert.equal(await page.$('.behavior-state > .behavior-port'),null,'State nodes expose a continuous boundary instead of four fixed ports');
          const writablePorts=await page.$$eval('[data-behavior-edge]:not(.behavior-transition--observation)',rows=>rows.map(row=>row.querySelectorAll('[data-behavior-event-port]').length));
          assert(writablePorts.every(count=>count===0),'Protected native controls expose no editable connection ports');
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
      console.log('PASS: robot/lamp/home responsive frame, complete initial fit, and protected native state connections.');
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
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
