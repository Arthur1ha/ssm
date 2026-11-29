/* Local-only prototype browser regression; no live API, model, or devices.
 * NODE_PATH must expose puppeteer; optionally set PUPPETEER_EXECUTABLE_PATH,
 * SSM_CHECK_FONT (a local CJK font), and SCREENSHOT_DIR. Run from repo root.
 */
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const puppeteer=require('puppeteer');
const root=path.resolve(__dirname,'..');
(async()=>{
 const browser=await puppeteer.launch({headless:true,pipe:true,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,args:['--no-sandbox','--disable-dev-shm-usage']});
 try{
  const page=await browser.newPage(),errors=[],unexpected=[];page.setDefaultTimeout(12000);
  page.on('pageerror',e=>errors.push(e.message));await page.setRequestInterception(true);
  // Serve only the HTML. The prototype must also work when opened/copied alone.
  const assets={'/training-prototype.html':['app/training-prototype.html','text/html']};
  page.on('request',request=>{
   const url=new URL(request.url()),asset=url.origin==='http://prototype.test'?assets[url.pathname]:null;
   if(asset)request.respond({status:200,contentType:asset[1],body:fs.readFileSync(path.join(root,asset[0]))});
   else if(url.origin==='http://prototype.test'&&url.pathname==='/review-font'&&process.env.SSM_CHECK_FONT)request.respond({status:200,contentType:'font/otf',body:fs.readFileSync(process.env.SSM_CHECK_FONT)});
   else if(url.origin==='http://prototype.test'&&url.pathname==='/favicon.ico')request.respond({status:204,body:''});
   else if(url.protocol==='data:')request.continue();
   else{unexpected.push(request.url());request.abort();}
  });
  const settle=()=>page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  const load=async(width=1440,height=1000,hasTouch=false)=>{await page.setViewport({width,height,hasTouch});await page.goto('http://prototype.test/training-prototype.html');if(process.env.SSM_CHECK_FONT)await page.addStyleTag({content:'@font-face{font-family:ReviewCJK;src:url(/review-font)}:root{--font-sans:ReviewCJK,system-ui,sans-serif}'});await page.evaluate(()=>document.fonts.ready);await settle();};
  const fill=async(selector,value)=>page.$eval(selector,(e,v)=>{e.value=String(v);e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},value);
  const chat=async(text)=>{await fill('#chat-input',text);await page.click('#chat-form .send');};
  const done=()=>page.waitForFunction(()=>experience.execution?.phase==='done');
  const menu=async id=>{if(!await page.$eval('#manage-dialog',e=>e.open))await page.click('#manage-button');await page.click(id);};
  const slot=(edge,index,key)=>`[data-inline-editor][data-edge-id="${edge}"][data-step-index="${index}"][data-inline-key="${key}"]`;
  const screenshot=async name=>{if(!process.env.SCREENSHOT_DIR)return;fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,name+'.png')});};
  const fit=async()=>{
   await page.click('#zoom-fit');await settle();const outside=await page.evaluate(()=>{const r=$('canvas-scroll').getBoundingClientRect();return [...document.querySelectorAll('#graph-content [data-node],#graph-content foreignObject,#graph-content .fsm-whiteboard__line')].filter(e=>{const b=e.getBoundingClientRect();return b.left<r.left-1||b.right>r.right+1||b.top<r.top-1||b.bottom>r.bottom+1;}).map(e=>e.tagName);});
   assert.deepEqual(outside,[],'All states, cards and routes must fit.');
   const clipped=await page.$$eval('.transition-label',es=>es.filter(e=>e.getBoundingClientRect().height>e.closest('foreignObject').getBoundingClientRect().height+1).map(e=>e.textContent));
   assert.deepEqual(clipped,[],'Inline parameters and outcomes must fit their SVG annotations.');
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  };
  assert.doesNotMatch(fs.readFileSync(path.join(root,'app/training-prototype.html'),'utf8'),/<script\b[^>]*\bsrc=|<link\b[^>]*\brel=["']stylesheet["']/i,'The standalone prototype must not depend on sibling scripts or styles.');
  await load();assert.equal(await page.evaluate(()=>experience.kind),'base');
  assert.deepEqual(await page.evaluate(()=>graphData().nodes.map(n=>n.state).sort()),['body:lying','body:sitting','body:standing']);
  assert.equal(await page.evaluate(()=>graphData().edges.length),5);assert.equal(await page.evaluate(()=>experience.library.length),0);
  assert.equal(await page.$('#demo-open'),null);assert.equal(await page.$('#flow-toolbar'),null);assert.equal(await page.$('#flow-status'),null);assert.equal(await page.$('#flow-examples'),null);
  assert.ok(await page.$eval('.capability-tray',e=>e.offsetHeight>0));assert.ok(await page.$eval('#device-overview',e=>e.offsetHeight>0));
  assert.equal(await page.$eval('.transition-label',e=>getComputedStyle(e).flexDirection),'row');
  assert.equal(await page.evaluate(()=>systemEvents().some(e=>e.id==='motion_stationary')),false);await fit();await screenshot('01-basic-controls');
  assert.equal(await page.evaluate(()=>graphData().edges.filter(e=>e.source===e.target).length),1);
  assert.equal(await page.$eval('#state-resources',e=>e.hidden),true);assert.equal(await page.$$eval('#state-resources [data-add-state]',es=>es.length),4);assert.ok(await page.evaluate(()=>executionActions().every(n=>n.group==='body'&&n.action!=='LIFE')));
  await menu('#resource-toggle');assert.deepEqual(await page.$$eval('.resource-tabs [data-tab]',es=>es.map(e=>e.textContent)),['状态','事件','动作','技能']);assert.equal(await page.evaluate(()=>resourceTab),'actions');await page.click('#resource-close');
  assert.equal(await page.evaluate(()=>graphData().edges.some(e=>native(e.native).skill)),false);
  assert.ok(await page.$$eval('[data-edge="basic_loop"] .inline-action option',es=>es.every(e=>!e.value.startsWith('skill:'))));
  for(const [width,height]of [[1920,1080],[1440,900],[1024,768],[1366,600],[1366,420]]){
   await page.setViewport({width,height});await settle();await fit();
   const layout=await page.evaluate(()=>{const header=document.querySelector('.device-page__header'),overview=$('device-overview'),shelf=document.querySelector('.capability-tray'),body=document.querySelector('.device-page__body'),composition=document.querySelector('.composition-heading'),left=e=>e.getBoundingClientRect().left+parseFloat(getComputedStyle(e).paddingLeft);return {header:left(header),overview:left(overview),shelf:left(shelf),board:left(composition),chat:left(document.querySelector('.chat-panel__content')),input:left($('chat-form')),inputRight:$('chat-form').getBoundingClientRect().right,boardRight:composition.getBoundingClientRect().right-parseFloat(getComputedStyle(composition).paddingRight),wrap:getComputedStyle($('event-resources')).flexWrap,modeFont:getComputedStyle(document.querySelector('[data-operating-mode]')).fontSize,bodyFont:getComputedStyle(document.body).fontSize,chatBottom:document.querySelector('.device-page__chat').getBoundingClientRect().bottom,height:innerHeight};});
   assert.ok(Math.abs(layout.header-layout.overview)<1&&Math.abs(layout.header-layout.shelf)<1&&Math.abs(layout.header-layout.board)<1,'Desktop sections share the same content alignment.');
   assert.ok(Math.abs(layout.board-layout.chat)<1&&Math.abs(layout.board-layout.input)<1&&Math.abs(layout.inputRight-layout.boardRight)<1,'Conversation and input row share the workspace boundaries.');assert.equal(layout.wrap,'wrap');assert.equal(layout.modeFont,layout.bodyFont);assert.ok(layout.chatBottom<=layout.height+1,'Compact desktop layouts keep chat inside the viewport.');
   await screenshot('desktop-'+width+'-'+height);
  }
  await page.setViewport({width:1440,height:1000});await settle();

  assert.deepEqual(await page.$$eval('.capability-tabs [role="tab"]',es=>es.map(e=>e.textContent)),['状态','事件','动作','技能']);
  const visiblePanels=()=>page.$$eval('.capability-panel',es=>es.filter(e=>!e.hidden).map(e=>e.id));
  assert.deepEqual(await visiblePanels(),['action-resources']);
  const beforeTabs=await page.evaluate(()=>JSON.stringify(graphData()));
  await page.click('[data-capability-tab="states"]');assert.deepEqual(await visiblePanels(),['state-resources']);assert.deepEqual(await page.$$eval('#state-resources [data-add-state]',es=>es.map(e=>e.dataset.addState)),['body:standing','body:lying','body:sitting','body:moving']);
  await page.keyboard.press('ArrowRight');assert.deepEqual(await visiblePanels(),['event-resources']);await page.keyboard.press('End');assert.deepEqual(await visiblePanels(),['skill-resources']);
  await fill('#skill-resources [data-capability-group="go2_move"][data-card-key="distance_m"]',2.25);
  await page.click('[data-capability-tab="actions"]');assert.deepEqual(await visiblePanels(),['action-resources']);
  await page.click('[data-capability-tab="skills"]');assert.equal(await page.$eval('#skill-resources [data-capability-group="go2_move"][data-card-key="distance_m"]',e=>Number(e.value)),2.25);
  await page.click('#tray-toggle');assert.equal(await page.$eval('#capability-content',e=>e.hidden),true);await page.click('#tray-toggle');assert.deepEqual(await visiblePanels(),['skill-resources']);
  assert.equal(await page.evaluate(()=>JSON.stringify(graphData())),beforeTabs,'Switching capability tabs must not edit the graph.');
  await screenshot('12-capability-tabs');await load();
  console.log('PASS four independent capability tabs, one visible panel, default actions, keyboard navigation, and retained parameter values.');
  // The single canned prompt creates a draft without running or enabling a device rule.
  assert.ok(await page.$eval('#composition-example',e=>!e.hidden));
  const examplesSaved=await page.evaluate(()=>experience.library.length);await page.click('#composition-example-button');await settle();
  assert.equal(await page.evaluate(()=>experience.kind),'draft');assert.equal(await page.evaluate(()=>experience.execution),null);
  assert.equal(await page.evaluate(()=>experience.library.length),examplesSaved);
  assert.deepEqual(await page.evaluate(()=>graphData().nodes.map(n=>n.state)),['body:standing','body:moving','body:standing']);
  assert.deepEqual(await page.evaluate(()=>visibleEdges().map(e=>e.exampleStage)),['greeting','navigation','arrival']);
  assert.deepEqual(await page.evaluate(()=>graphIssues()),[]);assert.equal(await page.evaluate(()=>ruleSteps(edgeById('flow_main'))[1].params.name),'桌子');
  await fit();await screenshot('13-greeting-table-example');
  await fill(slot('flow_main',1,'name'),'书桌');await page.click('#zoom-fit');await settle();assert.equal(await page.$eval('[data-node="example_destination"] .state-box-note',e=>e.textContent),'书桌旁');
  await load();await fill('#chat-input','以后看到人，要先打招呼，再走到桌子旁边。');await page.click('#chat-form .send');await settle();assert.equal(await page.evaluate(()=>graphData().presentation),'greeting-table-example');assert.equal(await page.evaluate(()=>experience.execution),null);
  await page.setViewport({width:390,height:844});await page.evaluate(()=>experienceBase());await page.click('#composition-example-button');await settle();await fit();await screenshot('14-greeting-table-mobile');assert.equal(await page.evaluate(()=>graphData().exampleLayout),'vertical');
  await load();console.log('PASS one canned chat example, ordered greeting/navigation plan, expanded state transitions, editable destination, and no automatic execution/save.');
  // Four cardinal handles connect directly; the state menu contains only deletion.
  assert.equal(await page.$$eval('[data-node-connect]',es=>es.length),12);
  await page.click('[data-node="g_stand"] .state-box');assert.equal(await page.$eval('#detail-dialog',e=>e.open),false);
  await page.click('[data-node-menu="g_stand"]');assert.deepEqual(await page.$$eval('#state-node-menu button',es=>es.map(e=>e.textContent)),['删除']);await page.keyboard.press('Escape');assert.equal(await page.$eval('#state-node-menu',e=>e.hidden),true);
  const port=(node,side)=>`[data-node-connect="${node}"][data-port-side="${side}"]`;
  const portCenter=selector=>page.$eval(selector,e=>{const r=e.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};});
  const connectPorts=async(from,fromSide,to,toSide)=>{const a=await portCenter(port(from,fromSide)),b=await portCenter(port(to,toSide));await page.mouse.move(a.x,a.y);await page.mouse.down();await page.mouse.move(b.x,b.y,{steps:12});assert.ok(await page.$('#connection-preview'));await page.mouse.up();await settle();};
  const nodePositions=await page.evaluate(()=>JSON.stringify(graphData().nodes));
  await connectPorts('g_lie','bottom','g_stand','top');assert.equal(await page.evaluate(()=>graphData().edges.length),5);assert.equal(await page.evaluate(()=>edgeById('basic_rise').sourcePort),'bottom');assert.equal(await page.evaluate(()=>edgeById('basic_rise').targetPort),'top');
  assert.equal(await page.evaluate(()=>JSON.stringify(graphData().nodes)),nodePositions,'Dragging a port must not move the state.');assert.equal(await page.$eval('#detail-dialog',e=>e.open),false);
  await fit();await screenshot('10-state-ports');
  const portEdges=await page.evaluate(()=>JSON.stringify(graphData().edges));await connectPorts('g_lie','top','g_sit','top');assert.equal(await page.evaluate(()=>JSON.stringify(graphData().edges)),portEdges,'Illegal direct transitions cannot create connections.');
  await page.click(port('g_stand','right'));await page.click(port('g_sit','left'));await settle();assert.equal(await page.evaluate(()=>edgeById('basic_sit').sourcePort),'right');assert.equal(await page.evaluate(()=>edgeById('basic_sit').targetPort),'left');
  await page.click('[data-node-menu="g_sit"]');await page.click('#state-node-menu [data-remove-node]');assert.equal(await page.evaluate(()=>graphData().nodes.length),2);assert.equal(await page.evaluate(()=>graphData().edges.length),3);assert.equal(await page.$eval('#state-node-menu',e=>e.hidden),true);
  assert.ok(await page.evaluate(()=>graphData().edges.every(e=>nodeById(e.source)&&nodeById(e.target))));
  await menu('#undo-button');if(await page.$eval('#manage-dialog',e=>e.open))await page.click('#manage-close');assert.equal(await page.evaluate(()=>graphData().nodes.length),3);assert.equal(await page.evaluate(()=>graphData().edges.length),5);
  await load();console.log('PASS cardinal port drag/click connections, unchanged node positions, invalid-route rejection, delete-only menu, and deletion undo.');
  // Environmental trigger variants are parameters, with the same controls in all locations.
  await page.click('[data-capability-tab="events"]');
  assert.equal(await page.$$eval('#event-resources [data-material-kind="event"]',es=>es.length),3);
  assert.equal(await page.$('[data-system-event="motion_stationary"]'),null);
  assert.equal(await page.$('[data-inline-results]'),null);assert.equal(await page.$('[data-edge="basic_stationary"]'),null);
  const colors=await page.evaluate(()=>[getComputedStyle(document.querySelector('.state-box')).fill,...['.capability-event','.capability-action'].map(s=>getComputedStyle(document.querySelector(s)).backgroundColor)]);assert.equal(new Set(colors).size,3);
  const shelf=(kind,group,key)=>`#${kind==='event'?'event':'skill'}-resources [data-capability-kind="${kind}"][data-capability-group="${group}"][data-card-key="${key}"]`;
  await page.select(shelf('event','detect','event'),'vision.target_presence');await fill(shelf('event','detect','target-observation'),'蓝色箱子');
  await page.select(shelf('event','identity','event'),'vision.stranger_recognized');
  const blank=()=>page.evaluate(()=>{const r=$('canvas-scroll').getBoundingClientRect();for(let y=r.top+18;y<r.bottom-18;y+=22)for(let x=r.left+18;x<r.right-18;x+=22)if(!document.elementFromPoint(x,y)?.closest('[data-edge],[data-node],[data-loose-material],button'))return {x,y};throw new Error('No blank canvas point');});
  const drag=async(selector,destination)=>{await page.$eval(selector,e=>e.scrollIntoView({block:'nearest',inline:'nearest'}));await settle();const b=await page.$eval(selector,e=>{const r=(e.querySelector('.functional-icon')||e).getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+Math.min(12,r.height/2)};});const to=typeof destination==='string'?await page.$eval(destination,e=>{const r=e.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};}):destination;await page.mouse.move(b.x,b.y);await page.mouse.down();await page.mouse.move(to.x,to.y,{steps:15});await page.mouse.up();await settle();};
  await drag('#event-resources [data-capability-group="detect"]',await blank());
  assert.equal(await page.evaluate(()=>graphData().materials[0].where.target),'蓝色箱子');
  let loose=await page.evaluate(()=>graphData().materials[0].id);
  await page.select('[data-material-owner="'+loose+'"][data-card-key="event"]','vision.person_presence');assert.equal(await page.$('[data-material-owner="'+loose+'"][data-card-key="target-observation"]'),null);
  await page.click('[data-material-remove]');assert.equal(await page.evaluate(()=>graphData().materials.length),0);
  await page.click('[data-capability-tab="skills"]');
  for(const id of ['go2_sport','go2_recognize_person','go2_status','go2_list_locations'])assert.equal(await page.$('#skill-resources [data-material-id="'+id+'"]'),null);
  assert.equal(await page.$$eval('#skill-resources [data-material-kind="skill"][data-capability-group="navigation"]',es=>es.length),1);
  assert.ok(await page.$$eval('#skill-resources .parameter-card',es=>es.every(e=>e.getBoundingClientRect().height<80)),'Collapsed skills stay compact.');await screenshot('11-compact-skills');
  await page.select(shelf('skill','navigation','navigation'),'go2_navigate_to_coordinate');await fill(shelf('skill','navigation','x'),0);await fill(shelf('skill','navigation','y'),1.25);
  await drag('#skill-resources [data-capability-group="navigation"]',await blank());
  assert.deepEqual(await page.evaluate(()=>graphData().materials[0].params),{x:0,y:1.25});
  await page.click('[data-material-remove]');
  await fill(shelf('skill','go2_move','distance_m'),1.75);await drag('#skill-resources [data-capability-group="go2_move"]',await blank());
  loose=await page.evaluate(()=>graphData().materials[0].id);assert.equal(await page.evaluate(()=>graphData().materials[0].params.distance_m),1.75);
  await page.select('[data-material-owner="'+loose+'"][data-card-key="direction"]','turn_left');await fill('[data-material-owner="'+loose+'"][data-card-key="angle_deg"]',45);
  assert.equal(await page.evaluate(()=>graphData().materials[0].params.distance_m),undefined);
  await page.click('[data-capability-tab="events"]');await drag('#event-resources [data-capability-group="manual"]','[data-loose-material="'+loose+'"]');assert.equal(await page.evaluate(()=>graphData().materials[0].trigger.id),'manual');
  const edgeCount=await page.evaluate(()=>graphData().edges.length);await drag('[data-loose-material="'+loose+'"]','[data-node="g_stand"]');
  assert.equal(await page.evaluate(()=>graphData().materials.length),0);assert.equal(await page.evaluate(()=>graphData().edges.length),edgeCount+1);assert.equal(await page.evaluate(()=>graphData().edges.at(-1).params.angle_deg),45);
  await fit();await screenshot('09-grouped-cards');await load();
  console.log('PASS grouped editable event/skill cards, retained drag parameters, movement variants, and removal of internal feedback/result cards.');
  const initial=await page.evaluate(()=>JSON.stringify(graphData().edges));await chat('你好');assert.equal(await page.evaluate(()=>JSON.stringify(graphData().edges)),initial);assert.equal(await page.evaluate(()=>experience.kind),'base');
  await page.select(slot('basic_loop',0,'native'),'body_standing_Dance1');assert.equal(await page.$eval('#block-dialog',e=>e.open),false);await page.click('[data-flow-run="basic_loop"]');await done();
  assert.equal(await page.evaluate(()=>experience.kind),'task');assert.equal(await page.evaluate(()=>experience.execution.receipts[0].action),'Dance1');assert.equal(await page.evaluate(()=>experience.execution.simulated),true);
  assert.equal(await page.evaluate(()=>experience.library.length),0);assert.equal(await page.$eval('#proposal-card',e=>e.hidden),true);await screenshot('02-direct-dance');
  console.log('PASS basic state machine, direct loop editing/execution, ordinary chat, and single-task isolation.');

  await chat('到前面那个蓝色箱子那里');assert.equal(await page.evaluate(()=>experience.kind),'task');
  assert.equal(await page.evaluate(()=>native(edgeById('flow_main').native).skill),'go2_visual_navigate');
  assert.deepEqual(await page.evaluate(()=>edgeById('flow_main').params),{target:'前面那个蓝色箱子'});await screenshot('03-blue-box-running');await done();
  assert.equal(await page.evaluate(()=>experience.execution.receipts.length),1);assert.equal(await page.evaluate(()=>experience.library.length),0);await fit();
  await page.select(slot('flow_main',0,'native'),'skill:go2_navigate');await page.select(slot('flow_main',0,'navigation'),'go2_navigate_to_coordinate');
  await fill(slot('flow_main',0,'x'),0);await fill(slot('flow_main',0,'y'),-1.25);
  assert.deepEqual(await page.evaluate(()=>edgeById('flow_main').params),{x:0,y:-1.25});assert.equal(await page.$eval('#block-dialog',e=>e.open),false);
  await page.click(slot('flow_main',0,'y'));await page.keyboard.down('Control');await page.keyboard.press('KeyA');await page.keyboard.up('Control');await page.keyboard.type('0.75');
  assert.equal(await page.evaluate(()=>document.activeElement.dataset.inlineKey),'y');assert.equal(await page.evaluate(()=>edgeById('flow_main').params.y),.75);
  await page.click('#zoom-fit');await fit();
  await page.select(slot('flow_main',0,'native'),'skill:go2_visual_navigate');await fill(slot('flow_main',0,'target'),'前面那个蓝色箱子');
  await page.click('[data-inline-optional="flow_main:0"] summary');await page.waitForSelector(slot('flow_main',0,'max_advance_m'),{visible:true});
  assert.equal(await page.$eval('#block-dialog',e=>e.open),false);assert.equal(await page.$eval('#detail-dialog',e=>e.open),false);await fill(slot('flow_main',0,'max_advance_m'),2);await fit();
  console.log('PASS natural-language visible-target navigation keeps the exact target and remains a single task.');

  await menu('#flow-new');assert.equal(await page.evaluate(()=>experience.kind),'draft');await page.click('#manage-button');await fill('#behavior-name','手动编排');await page.click('#manage-close');
  await page.select(slot('flow_main',0,'native'),'body_standing_Stretch');await page.click('[data-inline-operation="add"]');await page.select(slot('flow_main',1,'native'),'body_standing_Dance1');
  assert.deepEqual(await page.evaluate(()=>ruleSteps(edgeById('flow_main')).map(s=>native(s.native).action)),['Stretch','Dance1']);
  await page.click('#save-button');assert.equal(await page.evaluate(()=>experience.library.length),1);assert.equal(await page.evaluate(()=>experience.kind),'saved');
  const manualId=await page.evaluate(()=>experience.savedId),stored=await page.evaluate(()=>JSON.stringify(experience.library));
  await page.click('[data-flow-run="flow_main"]');await done();assert.equal(await page.evaluate(()=>experience.execution.receipts.length),2);assert.equal(await page.evaluate(()=>JSON.stringify(experience.library)),stored);
  console.log('PASS manual multistep composition, explicit saving, and execution without rewriting the saved behavior.');

  await chat('教你一个热身行为，先伸个懒腰，再跳个舞，叫热身');assert.equal(await page.evaluate(()=>experience.kind),'draft');assert.equal(await page.evaluate(()=>graphData().name),'热身');
  assert.deepEqual(await page.evaluate(()=>ruleSteps(edgeById('flow_main')).map(s=>native(s.native).action)),['Stretch','Dance1']);assert.equal(await page.evaluate(()=>experience.library.length),1);
  await screenshot('04-warmup-draft');await page.click('#save-button');assert.equal(await page.evaluate(()=>experience.library.length),2);
  await chat('以后看到主人就挥手，叫主人问好');assert.equal(await page.evaluate(()=>edgeById('flow_main').event),'vision.owner_recognized');assert.equal(await page.evaluate(()=>experience.execution),null);
  await page.click('#save-button');assert.equal(await page.evaluate(()=>experience.library.length),3);const ownerId=await page.evaluate(()=>experience.savedId);
  await menu('#control-button');await menu('#flow-library');await page.click('[data-flow-use="'+ownerId+'"]');await done();assert.equal(await page.evaluate(()=>experience.execution.triggered),true);assert.equal(await page.evaluate(()=>experience.kind),'saved');
  await menu('#flow-library');await screenshot('05-saved-behaviors');await page.click('[data-flow-use="'+manualId+'"]');await done();
  const beforeReload=await page.evaluate(()=>JSON.stringify(experience.library));await load();assert.equal(await page.evaluate(()=>experience.kind),'base');assert.equal(await page.evaluate(()=>experience.execution),null);assert.equal(await page.evaluate(()=>JSON.stringify(experience.library)),beforeReload);
  await chat('执行热身');await done();assert.equal(await page.evaluate(()=>experience.execution.receipts.length),2);
  console.log('PASS language-authored flow, observation rule, library reuse, natural-language reuse, and refresh without replay.');

  await menu('#flow-library');await page.click('[data-flow-edit="'+ownerId+'"]');await page.select(slot('flow_main',0,'native'),'body_standing_FingerHeart');
  assert.equal(await page.evaluate(()=>native(experience.library.find(x=>x.id===experience.savedId).graph.edges[0].native).action),'Hello');
  await page.click('#save-button');assert.equal(await page.evaluate(()=>experience.library.find(x=>x.id===experience.savedId).revision),2);assert.equal(await page.evaluate(()=>experience.library.length),3);
  console.log('PASS editing a saved behavior remains a draft until explicit confirmation and increments its revision.');

  await menu('#control-button');await page.click('[data-flow-run="basic_sit"]');await done();assert.equal(await page.evaluate(()=>experience.pose),'sitting');
  await menu('#control-button');await page.click('[data-flow-run="basic_rise_sit"]');await done();assert.equal(await page.evaluate(()=>experience.pose),'standing');
  await menu('#control-button');await chat('前进 1.25 米');await done();
  assert.equal(await page.evaluate(()=>experience.execution.receipts[0].params.distance_m),1.25);assert.equal(await page.evaluate(()=>experience.pose),'standing');
  await chat('先伸个懒腰，再跳个舞');await page.evaluate(()=>experienceResult('unknown'));const pending=await page.evaluate(()=>experience.execution.id);assert.equal(await page.evaluate(()=>experience.execution.receipts.length),0);
  await page.click('[data-flow-result="success"]');await done();assert.equal(await page.evaluate(()=>experience.execution.id),pending);assert.equal(await page.evaluate(()=>experience.execution.receipts.length),2);
  await chat('到前面那个蓝色箱子那里');await page.waitForFunction(()=>experience.execution?.stage===1);await menu('#control-button');await page.waitForFunction(()=>experience.execution===null);await new Promise(r=>setTimeout(r,1600));assert.equal(await page.evaluate(()=>experience.kind),'base');assert.equal(await page.evaluate(()=>experience.execution),null);assert.equal(await page.evaluate(()=>experience.pose),null);await page.click('[data-flow-reset]');
  console.log('PASS posture controls, movement parameters, unknown-result pause/resume on the same run, and stale-task cancellation.');

  await chat('教你一个热身行为，先伸个懒腰，再跳个舞，叫未保存草案');await menu('#control-button');assert.ok(await page.evaluate(()=>experience.draftCache));await menu('#flow-new');assert.equal(await page.evaluate(()=>graphData().name),'未保存草案');
  const count=await page.evaluate(()=>experience.library.length);await page.evaluate(()=>{window.originalStorageWrite=Storage.prototype.setItem;Storage.prototype.setItem=function(){throw new Error('quota');};});await page.click('#save-button');assert.equal(await page.evaluate(()=>experience.library.length),count);assert.equal(await page.evaluate(()=>experience.kind),'draft');await page.evaluate(()=>{Storage.prototype.setItem=window.originalStorageWrite;});
  await page.click('#save-button');await menu('#control-button');await page.setViewport({width:390,height:844});await settle();await fit();await screenshot('06-basic-mobile');
  await load(390,844,true);await fit();const touchA=await portCenter(port('g_lie','bottom')),touchB=await portCenter(port('g_stand','top'));const touch=await page.touchscreen.touchStart(touchA.x,touchA.y);await touch.move(touchB.x,touchB.y);await touch.end();await settle();assert.equal(await page.evaluate(()=>edgeById('basic_rise').sourcePort),'bottom');assert.equal(await page.evaluate(()=>edgeById('basic_rise').targetPort),'top');
  await page.select(slot('basic_loop',0,'native'),'body_standing_Stretch');assert.equal(await page.$eval('#block-dialog',e=>e.open),false);await screenshot('07-control-editor-mobile');
  await chat('到前面那个蓝色箱子那里');await done();await fit();await screenshot('08-navigation-mobile');
  await page.evaluate(()=>switchDevice('lamp'));assert.equal(await page.evaluate(()=>executionActions().length),4);assert.deepEqual(await page.evaluate(()=>graphIssues()),[]);
  assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
  console.log('PASS draft recovery, storage-failure handling, mobile inline flow, lamp regression, and no device/network calls.');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
