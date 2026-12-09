/* Browser checks for shared canvas titles, compact labels and real editors. NODE_PATH exposes sucrase/puppeteer;
 * SSM_CHECK_REACT and SSM_CHECK_REACT_DOM point to local React 18 UMD files.
 * SSM_CHECK_FIXTURE optionally supplies {card,catalog} or {go2:{card,catalog}} JSON.
 * SSM_CHECK_FONT optionally supplies a local CJK font for screenshots.
 * SCREENSHOT_DIR optionally captures decision editors. Only fixture content is
 * rendered; no API, model, runtime assets or device is used. */
const fs=require('node:fs'),assert=require('node:assert/strict');
const path=require('node:path');
const {execFileSync}=require('node:child_process');
const {transform}=require('sucrase'),puppeteer=require('puppeteer');
(async()=>{
  const browser=await puppeteer.launch({headless:true,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    const page=await browser.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.setViewport({width:1100,height:750});
    await page.setContent('<html><body><div id="root"></div></body></html>');
    for(const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]){
      assert(file,'Set local React UMD paths');await page.addScriptTag({path:file});
    }
    const html=fs.readFileSync('app/index.html','utf8');
    if(process.env.SSM_CHECK_STYLE_SNAPSHOT){
      for(const sheet of JSON.parse(fs.readFileSync(process.env.SSM_CHECK_STYLE_SNAPSHOT,'utf8')))await page.addStyleTag({content:sheet.content});
    }else for(const match of html.matchAll(/<link[^>]+href="(styles\/[^\"]+\.css)"/g))await page.addStyleTag({path:'app/'+match[1]});
    if(process.env.SSM_CHECK_FONT){
      await page.evaluate(async data=>{
        const font=new FontFace('SSMFixture',`url(data:font/otf;base64,${data})`);
        await font.load();document.fonts.add(font);
      },fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:SSMFixture,sans-serif}'});
    }
    await page.addScriptTag({content:transform(fs.readFileSync('app/src/components/BehaviorWorkspace.jsx','utf8'),{transforms:['jsx'],production:true}).code});
    if(!process.argv.includes('--labels-only')){
    await page.evaluate(()=>{
      window.__renames=[];
      window.__name='问候';window.__disabled=false;
      function App(){
        const [name,setName]=React.useState(__name),[disabled,setDisabled]=React.useState(false);
        window.__setName=setName;window.__setDisabled=setDisabled;
        return React.createElement('section',{className:'behavior-workspace',style:{width:'100%',maxWidth:800}},
          React.createElement('header',{className:'behavior-board__heading'},
            React.createElement('div',{className:'workspace-heading-title'},
              React.createElement(WorkspaceTitle,{name,disabled,onRename:value=>{__renames.push(value);setName(value);}}),
              React.createElement('span',{className:'behavior-board__count'},'3 个状态 · 2 条转换')),
            React.createElement('div',{className:'workspace-heading-actions'},
              React.createElement('button',{className:'btn behavior-save'},'保存'))));
      }
      window.__workspaceRoot=ReactDOM.createRoot(document.getElementById('root'));__workspaceRoot.render(React.createElement(App));
    });
    await page.waitForSelector('[aria-label="行为名称"]');
    const width=()=>page.$eval('.workspace-title',node=>node.getBoundingClientRect().width);
    const short=await width();
    await page.evaluate(()=>__setName('I'));
    await page.waitForFunction(()=>document.querySelector('input').value==='I');
    const narrow=await width();assert(narrow<short && narrow<40,'Short names must not retain a fixed minimum width');
    await page.evaluate(()=>__setName('WWW'));
    await page.waitForFunction(()=>document.querySelector('input').value==='WWW');
    assert(await width()>narrow+12,'Title width follows glyph widths rather than character counts');
    await page.evaluate(()=>__setName('这是一个包含 English 的长行为名称'));
    await page.waitForFunction(()=>document.querySelector('input').value.includes('English'));
    const medium=await width();assert(medium>short+70,'Title must grow with actual mixed-language content');
    const edit=async value=>{
      await page.click('input');await page.keyboard.down('Control');await page.keyboard.press('KeyA');await page.keyboard.up('Control');await page.keyboard.type(value);
    };
    await edit('I');assert(await width()<40,'The title must shrink immediately while editing');
    await edit('A much longer title');assert(await width()>100,'The title must grow immediately while editing');
    await edit('  新的名称  ');await page.keyboard.press('Enter');
    await page.waitForFunction(()=>__renames.length===1);
    assert.equal(await page.$eval('input',node=>node.value),'新的名称');
    await edit('取消修改');await page.keyboard.press('Escape');
    assert.equal(await page.$eval('input',node=>node.value),'新的名称');
    assert.equal(await page.evaluate(()=>__renames.length),1,'Escape must not rename');
    await edit('   ');await page.keyboard.press('Enter');
    assert.equal(await page.$eval('input',node=>node.value),'新的名称','Blank names restore the saved title');
    await page.evaluate(()=>__setName('非常长的名称'.repeat(20)));
    await page.waitForFunction(()=>document.querySelector('input').value.length>100);
    for(const viewport of [{width:1100,height:750},{width:390,height:844}]){
      await page.setViewport(viewport);
      const geometry=await page.evaluate(()=>{
        const input=document.querySelector('input').getBoundingClientRect(),button=document.querySelector('button').getBoundingClientRect();
        return {left:input.left,right:input.right,buttonLeft:button.left,buttonRight:button.right,width:innerWidth};
      });
      assert(geometry.left>=0 && geometry.right<geometry.buttonLeft,'Long title must fit before the save action');
      assert(geometry.buttonRight<=geometry.width,'Save action must remain in the viewport');
    }
    await page.evaluate(()=>__setDisabled(true));
    await page.waitForFunction(()=>document.querySelector('input').disabled);
    assert.equal(await page.$eval('input',node=>node.maxLength),120);
    }
    await page.addScriptTag({content:transform(fs.readFileSync('app/src/components/BehaviorBoardVisuals.jsx','utf8'),{transforms:['jsx'],production:true}).code});
    await page.evaluate(()=>{
      window.__workspaceRoot ||= ReactDOM.createRoot(document.getElementById('root'));
      window.__executeLog=[];
      window.__labelCases=[
        {id:'short',actionLabel:'挥手',showEvent:false},
        {id:'long',actionLabel:'向窗台旁边的蓝色杯子移动并确认目标位置',showEvent:false},
        {id:'event',eventLabel:'看到主人',actionLabel:'挥手',showEvent:true},
        {id:'event-long',eventLabel:'看到窗台旁边指定的蓝色杯子',actionLabel:'向目标物体移动并确认位置',showEvent:true},
        {id:'sequence',eventLabel:'看到主人',actionLabel:'挥手',remainingCount:12,showEvent:true},
        {id:'entry-end',eventLabel:'看到主人',actionLabel:'挥手',showEvent:true,entry:'自动启动入口',end:'结束本次流程'},
        {id:'paused-end',eventLabel:'看到窗台旁边指定的蓝色杯子',actionLabel:'向目标物体移动并确认位置',showEvent:true,entry:'自动启动已暂停',end:'结束本次响应'},
        {id:'branch',actionLabel:'根据来访人员当前状态选择问候动作',showEvent:false,branch:true},
        {id:'call',actionLabel:'行为：礼貌问候',showEvent:false,call:true},
        {id:'call-long',eventLabel:'看到窗台旁边指定的蓝色杯子',actionLabel:'行为：和来访朋友进行礼貌问候再安静陪伴',showEvent:true,call:true,branch:true},
        {id:'single-call',actionLabel:'行为：伸懒腰',showEvent:false,call:true,singleCall:true},
        {id:'control',eventLabel:'用户请求',actionLabel:'站起来',showEvent:true,control:true},
        {id:'native',eventLabel:'用户请求',actionLabel:'向左原地旋转',showEvent:true,control:true,native:true},
        {id:'native-active',eventLabel:'用户请求',actionLabel:'持续沿指定方向向前移动',showEvent:true,control:true,native:true,active:true}
      ];
      window.__renderLabels=scale=>__workspaceRoot.render(React.createElement('section',{className:'behavior-workspace'},
        __labelCases.map(item=>React.createElement('div',{key:item.id,style:{position:'relative',height:180*scale,width:'100%'}},
          React.createElement('div',{style:{position:'absolute',left:8,top:8,transform:`scale(${scale})`,transformOrigin:'0 0'}},
            React.createElement('div',{'data-label-case':item.id,
              'data-direct-control':item.control?'fixture-control':undefined,'data-native-velocity':item.native?'true':undefined,
              className:'behavior-transition behavior-transition--compact'+(item.branch?' behavior-transition--branch':'')+(item.call?' behavior-transition--call':'')+(item.singleCall?' behavior-transition--single-call':''),
              style:{left:0,top:0}},
              React.createElement(BehaviorTransitionLabel,item),
              item.entry&&React.createElement('span',{className:'behavior-entry-status','data-entry-status':item.id==='paused-end'?'paused':undefined},item.entry),
              item.end&&React.createElement('span',{className:'behavior-flow-marker','data-behavior-end':'behavior'},'◎ '+item.end),
              item.branch&&React.createElement('span',{className:'behavior-branch-condition'},'适合主动打招呼并进行温和互动时'),
              item.call&&React.createElement('div',{className:'behavior-call-summary'},React.createElement('button',null,'展开子行为 ↘')),
              React.createElement('button',{className:'behavior-execute','aria-label':'执行一次',onClick:()=>__executeLog.push(item.id)},item.active?'■':'▶')))))));
    });
    const measurements=[];
    for(const viewport of [{width:1100,height:750},{width:390,height:844}]){
      await page.setViewport(viewport);
      for(const scale of [.6,1,1.6]){
        await page.evaluate(scale=>__renderLabels(scale),scale);
        await page.waitForSelector('[data-label-case="native-active"]');
        const rows=await page.evaluate(()=>[...document.querySelectorAll('[data-label-case]')].map(card=>{
          const play=card.querySelector('.behavior-execute').getBoundingClientRect(),summary=card.querySelector('.behavior-transition__summary').getBoundingClientRect();
          const bounds=selector=>[...card.querySelectorAll(selector)].map(node=>{const r=node.getBoundingClientRect();return {right:r.right,bottom:r.bottom,left:r.left,top:r.top};});
          const text=bounds('.behavior-transition__summary,.behavior-branch-condition,.behavior-call-summary button,.behavior-entry-status,.behavior-flow-marker');
          const overlaps=text.filter(r=>r.left<play.right-.1&&r.right>play.left+.1&&r.top<play.bottom-.1&&r.bottom>play.top+.1);
          return {id:card.dataset.labelCase,paddingRight:getComputedStyle(card).paddingRight,gap:+(play.left-summary.right).toFixed(2),
            playWidth:+play.width.toFixed(2),overlaps:overlaps.length,fullTitle:card.querySelector('.behavior-transition__summary').title};
        }));
        const executed=await page.evaluate(()=>{
          __executeLog=[];document.querySelectorAll('[data-label-case] > .behavior-execute').forEach(button=>button.click());return __executeLog;
        });
        assert.deepEqual(executed,rows.map(row=>row.id),'Play and native-stop buttons still dispatch their local fixture callbacks');
        measurements.push({viewport:viewport.width,scale,rows});
      }
    }
    const failed=measurements.flatMap(({viewport,scale,rows})=>rows.filter(row=>row.overlaps).map(row=>({viewport,scale,...row})));
    if(process.argv.includes('--audit'))console.log(JSON.stringify({measurements,failed},null,2));
    else assert.deepEqual(failed,[],'Every compact label, branch condition and behavior reference must remain clear of its play/stop button');
    assert(measurements.every(run=>run.rows.find(row=>row.id==='event-long').fullTitle.includes('向目标物体移动并确认位置')),'Ellipsized labels preserve complete text in the title');
    await page.evaluate(()=>{
      const E=React.createElement;
      __workspaceRoot.render(E('section',{className:'behavior-workspace'},
        ...[false,true].flatMap(selected=>[
          E('div',{key:'action'+selected,'data-tone':'action'+selected,className:'behavior-transition behavior-transition--compact'+(selected?' is-selected':'')}),
          E('div',{key:'call'+selected,'data-tone':'call'+selected,className:'behavior-transition behavior-transition--compact behavior-transition--call'+(selected?' is-selected':'')}),
          E('button',{key:'decision'+selected,'data-tone':'decision'+selected,className:'behavior-shared-decision'+(selected?' is-selected':'')})]),
        E('div',{'data-tone':'running',className:'behavior-state is-flow-current is-physical'}),
        E('div',{'data-tone':'idle',className:'behavior-state'})));
    });
    await page.waitForSelector('[data-tone="running"]');
    const tones=await page.evaluate(()=>Object.fromEntries([...document.querySelectorAll('[data-tone]')].map(node=>{
      const style=getComputedStyle(node);return [node.dataset.tone,{border:style.borderColor,background:style.backgroundColor,
        shadow:style.boxShadow,running:getComputedStyle(node,'::before').content,physical:getComputedStyle(node,'::after').content}];
    })));
    assert.equal(tones.callfalse.border,tones.actionfalse.border,'Behavior references share the neutral border of idle actions');
    assert.equal(tones.calltrue.border,tones.actiontrue.border,'Selected behavior references retain the same emphasis as selected actions');
    assert.notEqual(tones.calltrue.border,tones.callfalse.border,'Selection must remain distinct from a behavior reference identity');
    assert.notEqual(tones.decisiontrue.border,tones.decisionfalse.border,'Decision identity and decision selection have different emphasis');
    assert.notEqual(tones.decisiontrue.shadow,tones.decisionfalse.shadow,'Selected decisions have an independent visible focus');
    assert.notEqual(tones.running.border,tones.idle.border,'Observed current states stand out from resting states');
    assert.notEqual(tones.running.border,tones.calltrue.border,'Observed current states do not reuse editing-selection color');
    assert(tones.running.running.includes('流程位置') && tones.running.physical.includes('实测'),'Flow position and physical evidence keep separate markers');
    if(!process.argv.includes('--labels-only') && !process.argv.includes('--audit')){
      const suppliedFixture=process.env.SSM_CHECK_FIXTURE && JSON.parse(fs.readFileSync(process.env.SSM_CHECK_FIXTURE,'utf8'));
      const fixture=suppliedFixture?(suppliedFixture.go2 || suppliedFixture):JSON.parse(execFileSync('uv',['run','python','-c',`
import json
from cloud.go2.card import _build_go2_card
from cloud.agents.common.training.catalog import catalog_for
card = _build_go2_card()
print(json.dumps({'card': card, 'catalog': catalog_for(card)}))
`],{encoding:'utf8',env:{...process.env,UV_CACHE_DIR:process.env.UV_CACHE_DIR || '/tmp/ssm-uv-cache'}}));
      await page.addScriptTag({path:'app/vendor/elk.bundled.js'});
      for(const file of ['app/src/utils/stateMachine.js','app/src/utils/behaviorDraft.js','app/src/utils/behaviorLayout.js',
        'app/src/utils/statechart.js','app/src/utils/responsePolicies.js','app/src/components/BehaviorMaterials.jsx',
        'app/src/components/BehaviorConditions.jsx','app/src/components/Icon.jsx','app/src/components/ConfirmationDialog.jsx','app/src/components/WorkboardWorkspace.jsx'])
        await page.addScriptTag({content:transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code});
      await page.addStyleTag({content:'html,body,#root{height:100%;overflow:hidden}'});
      await page.evaluate(fixture=>{
        window.__modalFixture=fixture;window.__modalDispatches=[];
        const {card,catalog}=fixture;
        const action=catalog.transitions.find(edge=>edge.action==='Hello' && edge.src==='standing');
        const step=BehaviorDraft.stepFor(action);
        const record={teaching_id:'style-behavior',revision:1,name:'问候流程',desired_status:'enabled',loaded_revision:1,
          capability_hash:catalog.hash,definition:{steps:[],origins:['user_delegated','agent_autonomous'],reusable:true,
            graph:{entry:'ready',terminals:['done'],nodes:[{id:'ready',field:action.state_field,value:'standing'},
              {id:'done',field:action.state_field,value:'standing'}],transitions:[{id:'greet',source:'ready',target:'done',
                trigger:null,conditions:[],steps:Array.from({length:8},()=>structuredClone(step)),completion:'continue'}]}}};
        window.__modalRecord=record;
        window.__renderDecisionEditor=(timer=false)=>{
          const decisionRecord=structuredClone(record);
          const trigger=timer?{event_id:'system.timer',where:{kind:'delay',minutes:5,timezone:'Asia/Shanghai'}}:null;
          decisionRecord.definition.graph.decisions=[{source:'ready',trigger,mode:'agent',instructions:'根据眼前来访者的反应选择问候方式。'}];
          decisionRecord.definition.graph.transitions=Array.from({length:8},(_,index)=>({...structuredClone(record.definition.graph.transitions[0]),
            id:'greet-'+index,trigger,situation:'来访者主动互动时，执行第 '+(index+1)+' 种问候',steps:[structuredClone(step)]}));
          __workspaceRoot.render(React.createElement('div',{key:'decisions-'+timer,className:'device-workspace-content',style:{height:'100%'}},
            React.createElement(BehaviorWorkspace,{card,catalog,record:decisionRecord,canEdit:true,workboardRoot:true,
              onExecute:()=>__modalDispatches.push('execute')})));
        };
        window.__renderEditor=mode=>{
          const props={card,catalog,canEdit:true,liveState:{body_state:'standing',available_actions:['Hello'],available_manual_actions:['Hello']},
            onControl:()=>__modalDispatches.push('control'),onExecute:()=>__modalDispatches.push('execute')};
          const board={board_id:'style-board',revision:1,name:'问候白板',behavior_id:record.teaching_id,policy_ids:[],layout:{positions:{}}};
          __workspaceRoot.render(React.createElement('div',{key:mode,className:'device-workspace-content',style:{height:'100%'}},
            mode==='board'?React.createElement(WorkboardWorkspace,{unitId:card.unit_id,sessionId:'style',card,canEdit:true,
              training:{catalog,records:[record]},policies:{catalog,loaded:true,policies:[]},
              workboards:{loaded:true,busy:false,boards:[board],ownedBehaviorIds:[]},selection:{board_id:board.board_id},liveState:props.liveState,
              onExecuteBehavior:props.onExecute})
              :React.createElement(BehaviorWorkspace,{...props,record:mode==='behavior'?record:undefined})));
        };
        window.__renderCompact=(mode,variant='plain')=>{
          const root=structuredClone(record),child={...structuredClone(record),teaching_id:'compact-child',name:'礼貌问候',
            definition:{steps:[structuredClone(step)],origins:['user_delegated','agent_autonomous'],reusable:true}};
          root.definition.graph.terminals=variant==='terminal' || variant==='mixed'?['done']:[];
          root.definition.graph.transitions[0].steps=[structuredClone(step)];
          if(variant==='branch' || variant==='mixed'){
            root.definition.graph.decisions=[{source:'ready',trigger:null,mode:'agent',instructions:''}];
            root.definition.graph.transitions.push({...structuredClone(root.definition.graph.transitions[0]),id:'second',situation:'来访者愿意互动时'});
          }
          if(variant==='call')Object.assign(root.definition.graph.transitions[0],{steps:[],behavior:{teaching_id:child.teaching_id,completion:'return'}});
          if(variant==='mixed'){
            root.definition.graph.transitions[1].steps=Array.from({length:3},()=>structuredClone(step));
            root.definition.graph.transitions.push({...structuredClone(root.definition.graph.transitions[0]),id:'call',steps:[],behavior:{teaching_id:child.teaching_id,completion:'return'}});
          }
          const props={card,catalog,canEdit:true,behaviorRecords:[child],onOpenBehavior:()=>{},
            liveState:{body_state:'standing',available_actions:['Hello'],available_manual_actions:['Hello']},onControl:()=>{},onExecute:()=>{}};
          const board={board_id:'compact-board',revision:1,name:'转换展示',behavior_id:root.teaching_id,policy_ids:[],layout:{positions:{}}};
          __workspaceRoot.render(React.createElement('div',{key:mode+'-'+variant,className:'device-workspace-content',style:{height:'100%'}},
            mode==='board'?React.createElement(WorkboardWorkspace,{unitId:card.unit_id,sessionId:'compact',card,canEdit:true,onOpenBehavior:()=>{},
              training:{catalog,records:[root,child]},policies:{catalog,loaded:true,policies:[]},workboards:{loaded:true,busy:false,boards:[board],ownedBehaviorIds:[]},
              selection:{board_id:board.board_id},onExecuteBehavior:()=>{}})
              :React.createElement(BehaviorWorkspace,{...props,record:mode==='behavior'?root:undefined})));
        };
      },fixture);
      for(const viewport of [{width:1440,height:1000},{width:390,height:844}]){
        await page.setViewport(viewport);
        let ordinary;
        for(const [mode,variant,expectedHeight] of [['base','plain',30],['behavior','plain',30],['behavior','branch',56],['behavior','call',76],['behavior','terminal',48],
          ['board','plain',30],['board','branch',30],['board','call',30],['board','terminal',30],['board','mixed',30]]){
          await page.evaluate(({mode,variant})=>__renderCompact(mode,variant),{mode,variant});
          await page.waitForSelector('[data-behavior-edge]');
          await page.waitForFunction(()=>!document.querySelector('[aria-label="自动整理画布"]').disabled);
          const id=mode==='base'?await page.evaluate(()=>BehaviorDraft.baseGraph(__modalFixture.card,__modalFixture.catalog).edges.find(edge=>edge.alternatives?.some(choice=>choice.controlTransition.action==='Hello')).id):'greet';
          await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
          await page.waitForSelector('.behavior-board__focus-content');
          await page.keyboard.press('Escape');
          await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
          const value=await page.$eval(`[data-behavior-edge="${id}"]`,node=>{
            const s=getComputedStyle(node),summary=node.querySelector('.behavior-transition__summary');
            return {shape:{height:s.height,minHeight:s.minHeight,padding:s.padding,border:s.border,borderRadius:s.borderRadius,
              background:s.backgroundColor,display:s.display,direction:s.flexDirection,align:s.alignItems,gap:s.gap},
              width:s.width,text:summary.innerText,extraLines:node.querySelectorAll('.behavior-entry-status,.behavior-flow-marker,.behavior-branch-condition,.behavior-call-summary').length,
              workboard:node.dataset.workboardTransition || null};
          });
          assert.equal(parseFloat(value.shape.minHeight),expectedHeight,`${mode}/${variant} keeps its intended compact height`);
          if(mode==='base')ordinary=value.shape;
          if(mode==='board' || mode==='behavior' && variant==='plain')assert.deepEqual(value.shape,ordinary,`${mode}/${variant} uses the ordinary compact card shape`);
          if(mode==='board'){
            assert.equal(value.workboard,'true');assert.equal(value.extraLines,0,'Workboard summaries contain no entry, completion or branch-description rows');
            assert(!value.text.includes('行为：'),'Workboard references use the behavior name directly');
            assert.equal(await page.$('.behavior-start-sources'),null,'Workboard canvas has no startup explanation strip');
          }else assert.equal(value.workboard,null,'Base and library cards stay outside workboard styling');
          if(mode==='behavior' && variant==='call')assert(value.text.includes('行为：礼貌问候'),'Library reference labels retain their current presentation');
          if(mode==='board' && variant==='mixed'){
            const cards=await page.$$eval('[data-workboard-transition="true"][data-behavior-edge]',nodes=>nodes.map(node=>({height:getComputedStyle(node).height,
              rows:node.querySelectorAll('.behavior-entry-status,.behavior-flow-marker,.behavior-branch-condition,.behavior-call-summary').length})));
            assert(cards.length===3 && cards.every(card=>card.height==='30px' && !card.rows),'Actions, sequences and behavior references stay on the same row height');
            if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`workboard-compact-${viewport.width}x${viewport.height}.png`)});}
          }
        }
      }
      const styles=[];
      for(const viewport of [{width:1440,height:1000},{width:390,height:844},{width:700,height:360}]){
        await page.setViewport(viewport);
        for(const mode of ['base','board','behavior']){
          await page.evaluate(mode=>__renderEditor(mode),mode);
          await page.waitForSelector('[data-behavior-edge]');
          const id=await page.evaluate(mode=>mode==='base'
            ?BehaviorDraft.baseGraph(__modalFixture.card,__modalFixture.catalog).edges.find(edge=>edge.alternatives?.some(choice=>choice.controlTransition.action==='Hello')).id
            :'greet',mode);
          await page.$eval(`[data-behavior-edge="${id}"]`,node=>node.click());
          await page.waitForSelector('.behavior-board__focus-content',{visible:true});
          await page.waitForFunction(()=>document.querySelector('.behavior-board__focus-content').getBoundingClientRect().height>100);
          const result=await page.evaluate(()=>{
            const modal=document.querySelector('.behavior-board__focus-content'),body=modal.querySelector('.behavior-editor-body'),
              header=modal.querySelector('.workspace-transition-heading'),
              field=body.querySelector('select[data-field="action"]') || body.querySelector('select'),bounds=modal.getBoundingClientRect();
            const style=node=>getComputedStyle(node),s=style(modal),h=style(header),b=style(body),input=style(field);
            return {count:document.querySelectorAll('.behavior-board__focus-content').length,
              inBounds:bounds.left>=0 && bounds.right<=innerWidth+1 && bounds.top>=0 && bounds.bottom<=innerHeight+1,
              signature:{background:s.backgroundColor,border:s.borderTopWidth==='0px'?s.borderBottomColor:s.borderTopColor,radius:s.borderRadius,width:Math.round(bounds.width),
                headerPadding:h.padding,bodyPadding:b.padding,fieldFont:input.fontSize,fieldHeight:input.minHeight},
              footerCount:modal.querySelectorAll('footer,.behavior-editor-footer').length,
              titleCount:header.querySelectorAll('strong,.workspace-transition-heading__eyebrow').length,
              removedSections:modal.querySelectorAll('.behavior-decision-membership,.behavior-flow-outcome,[aria-label="所属决策"],[aria-label="后续流程"],[aria-label="编辑共享触发与决策"]').length,
              removedCopy:/所属决策|编辑决策|标记为结束|取消结束标记|结束当前流程|结束本次响应/.test(body.innerText),
              focus:document.querySelector('.behavior-board__focus-layer')===document.activeElement,
              scrollable:body.scrollHeight>body.clientHeight || modal.scrollHeight>modal.clientHeight};
          });
          assert.equal(result.count,1,`${mode} renders exactly one shared editor`);
          assert.equal(result.footerCount,0,`${mode} keeps actions in the header instead of a separate footer`);
          assert.equal(result.titleCount,0,`${mode} header identifies only the state route`);
          assert.equal(result.removedSections,0,`${mode} execution card has no decision membership or completion controls`);
          assert.equal(result.removedCopy,false,`${mode} execution card has no decision backlink or end-of-flow explanation`);
          assert(result.inBounds,`${mode} editor fits ${viewport.width} × ${viewport.height}`);
          assert(result.focus,`${mode} editor receives keyboard focus`);
          if(mode!=='base' && viewport.height<=844)assert(result.scrollable,`${mode} long action list remains scrollable`);
          if(viewport.width<=700)assert.equal(result.signature.fieldFont,'16px','Mobile inputs use the same readable 16px font');
          styles.push({mode,viewport:viewport.width,signature:result.signature});
          const reached=await page.$eval('.behavior-board__focus-content',modal=>{
            modal.scrollTop=modal.scrollHeight;
            const body=modal.querySelector('.behavior-editor-body');body.scrollTop=body.scrollHeight;
            const header=modal.querySelector('.workspace-transition-heading'),action=header.querySelector('.behavior-execute'),close=header.querySelector('[aria-label="关闭转换编辑"]');
            const m=modal.getBoundingClientRect(),h=header.getBoundingClientRect(),a=action.getBoundingClientRect(),c=close.getBoundingClientRect();
            return h.top>=m.top-1 && h.bottom<=m.bottom+1 && a.top>=h.top && a.bottom<=h.bottom && a.right<=c.left+1;
          });
          assert(reached,`${mode} test icon stays beside close after scrolling in ${viewport.height}px height`);
          if(process.env.SCREENSHOT_DIR && mode==='board'){
            await page.$eval('.behavior-board__focus-content .behavior-editor-body',body=>{body.scrollTop=0;});
            fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
            await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`response-editor-${viewport.width}x${viewport.height}.png`)});
          }
          await page.keyboard.press('Escape');
          await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
        }
      }
      for(const viewport of [1440,390,700]){
        const rows=styles.filter(row=>row.viewport===viewport);
        // Mobile attachment edges can differ with label positions; their corner
        // orientation follows that edge, while shell/controls share one design.
        const shared=signature=>{const {radius,...rest}=signature;return rest;};
        assert.deepEqual(shared(rows[0].signature),shared(rows[1].signature),`Base and board editor styles agree at ${viewport}px`);
        assert.deepEqual(shared(rows[1].signature),shared(rows[2].signature),`Board and behavior editor styles agree at ${viewport}px`);
      }
      assert.deepEqual(await page.evaluate(()=>__modalDispatches),[],'Opening, scrolling and closing editors never dispatches actions');
      for(const viewport of [{width:1440,height:1000},{width:390,height:844},{width:700,height:360}]){
        await page.setViewport(viewport);
        await page.evaluate(()=>__renderDecisionEditor());
        await page.waitForSelector('[data-behavior-decision]');
        await page.waitForFunction(()=>!document.querySelector('[aria-label="自动整理画布"]').disabled);
        assert.equal(await page.$('.behavior-notice--error'),null,'Decision screenshots use the real layout engine without layout errors');
        await page.$eval('[data-behavior-decision]',node=>node.click());
        await page.waitForSelector('[data-behavior-focus-decision]');
        const layout=await page.evaluate(()=>{
          const modal=document.querySelector('.behavior-board__focus-content'),body=modal.querySelector('.behavior-editor-body'),r=modal.getBoundingClientRect();
          return {inBounds:r.left>=0 && r.right<=innerWidth+1 && r.top>=0 && r.bottom<=innerHeight+1,
            scrollable:body.scrollHeight>body.clientHeight || modal.scrollHeight>modal.clientHeight,
            triggerHeight:body.querySelector('.behavior-trigger-inline').getBoundingClientRect().height,
            font:getComputedStyle(body.querySelector('select')).fontSize,
            selected:document.querySelectorAll('[data-decision-selected="true"]').length,
            selectedTransitions:document.querySelectorAll('[data-transition-selected="true"]').length};
        });
        assert(layout.inBounds,'Decision editor fits the viewport');
        assert(layout.triggerHeight<=48,'The automatic trigger occupies one compact row');
        assert.equal(layout.selected,1,'The edited decision owns its visible selection');
        assert.equal(layout.selectedTransitions,0,'Opening a decision does not select an arbitrary candidate');
        if(viewport.width<=700)assert.equal(layout.font,'16px','Decision inputs keep the mobile readable type scale');
        if(viewport.height<=844)assert(layout.scrollable,'Long candidate lists remain reachable in small viewports');
        if(process.env.SCREENSHOT_DIR){
          fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
          await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`decision-editor-${viewport.width}x${viewport.height}.png`)});
        }
        const lastCandidate=await page.$eval('.behavior-board__focus-content',modal=>{
          const body=modal.querySelector('.behavior-editor-body');body.scrollTop=body.scrollHeight;modal.scrollTop=modal.scrollHeight;
          const last=body.querySelector('.behavior-branches__item:last-child').getBoundingClientRect(),m=modal.getBoundingClientRect();
          return last.top>=m.top && last.bottom<=m.bottom+1;
        });
        assert(lastCandidate,'The final decision candidate remains reachable by scrolling');
        await page.click('[data-behavior-focus-decision] .behavior-branches__item:last-child');
        await page.waitForSelector('[data-behavior-focus-edge="greet-7"]');
        assert.equal(await page.$('[data-behavior-focus-decision]'),null,'Choosing a candidate opens its execution card');
        const execution=await page.$eval('.behavior-board__focus-content',modal=>({
          removed:modal.querySelectorAll('.behavior-decision-membership,.behavior-flow-outcome,[aria-label="所属决策"],[aria-label="后续流程"],[aria-label="编辑共享触发与决策"]').length,
          copy:/所属决策|编辑决策|标记为结束|取消结束标记|结束当前流程|结束本次响应/.test(modal.innerText),
          actions:modal.querySelectorAll('[data-behavior-step]').length
        }));
        assert.deepEqual(execution,{removed:0,copy:false,actions:1},'The candidate opens only its action editor without completion or decision navigation');
        if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`execution-from-decision-${viewport.width}x${viewport.height}.png`)});
        await page.keyboard.press('Escape');
        await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      }
      for(const viewport of [{width:1440,height:1000},{width:390,height:844}]){
        await page.setViewport(viewport);
        await page.evaluate(()=>__renderDecisionEditor(true));
        await page.waitForSelector('[data-behavior-decision]');
        await page.waitForFunction(()=>!document.querySelector('[aria-label="自动整理画布"]').disabled);
        await page.$eval('[data-behavior-decision]',node=>node.click());
        await page.waitForSelector('.behavior-trigger-inline [data-field="minutes"]');
        const compact=await page.$eval('.behavior-trigger-inline',row=>{
          const r=row.getBoundingClientRect();
          return {height:r.height,fieldsFit:[...row.querySelectorAll('input,select')].every(field=>{
            const f=field.getBoundingClientRect();return f.left>=r.left-1 && f.right<=r.right+1;
          }),parameterRows:[...row.querySelectorAll('.behavior-param')].every(label=>label.getBoundingClientRect().height<=42)};
        });
        assert(compact.fieldsFit && compact.parameterRows && compact.height<=96,'Event parameters stay inline and wrap within the card');
        if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`decision-timer-${viewport.width}x${viewport.height}.png`)});
        await page.keyboard.press('Escape');
        await page.waitForFunction(()=>!document.querySelector('.behavior-board__focus-layer'));
      }
      assert.deepEqual(await page.evaluate(()=>__modalDispatches),[],'Inspecting decisions never tests a physical response');
      console.log('Shared real editor browser checks passed (base/board/library behavior; desktop/mobile/short viewport; compact header, trigger row, focus, scrolling, test icon).');
    }
    assert.deepEqual(errors,[]);
    if(!process.argv.includes('--audit'))console.log('Compact transition browser checks passed (real labels; short/long/events/counts/branches/calls/controls/native; desktop/mobile; 60–160% canvas scale).');
    if(!process.argv.includes('--labels-only'))console.log('Shared workspace title browser checks passed (desktop/mobile sizing, confirm/cancel, blank names, readonly).');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
