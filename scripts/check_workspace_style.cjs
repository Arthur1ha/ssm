/* Browser checks for shared canvas titles, compact labels and real editors. NODE_PATH exposes sucrase/puppeteer;
 * SSM_CHECK_REACT and SSM_CHECK_REACT_DOM point to local React 18 UMD files.
 * Only fixture content is rendered; no API, model, runtime assets or device is used. */
const fs=require('node:fs'),assert=require('node:assert/strict');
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
    if(!process.argv.includes('--labels-only') && !process.argv.includes('--audit')){
      const fixture=JSON.parse(execFileSync('uv',['run','python','-c',`
import json
from cloud.go2.card import _build_go2_card
from cloud.agents.common.training.catalog import catalog_for
card = _build_go2_card()
print(json.dumps({'card': card, 'catalog': catalog_for(card)}))
`],{encoding:'utf8',env:{...process.env,UV_CACHE_DIR:process.env.UV_CACHE_DIR || '/tmp/ssm-uv-cache'}}));
      for(const file of ['app/src/utils/stateMachine.js','app/src/utils/behaviorDraft.js','app/src/utils/behaviorLayout.js',
        'app/src/utils/statechart.js','app/src/utils/responsePolicies.js','app/src/components/BehaviorMaterials.jsx',
        'app/src/components/BehaviorConditions.jsx','app/src/components/WorkboardWorkspace.jsx'])
        await page.addScriptTag({content:transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code});
      await page.addStyleTag({content:'html,body,#root{height:100%;overflow:hidden}'});
      await page.evaluate(fixture=>{
        window.Icon=({size=16})=>React.createElement('svg',{width:size,height:size,'aria-hidden':true});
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
      },fixture);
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
              header=modal.querySelector('.workspace-transition-heading'),footer=modal.querySelector('.behavior-editor-footer'),
              field=body.querySelector('select'),bounds=modal.getBoundingClientRect();
            const style=node=>getComputedStyle(node),s=style(modal),h=style(header),b=style(body),f=style(footer),input=style(field);
            return {count:document.querySelectorAll('.behavior-board__focus-content').length,
              inBounds:bounds.left>=0 && bounds.right<=innerWidth+1 && bounds.top>=0 && bounds.bottom<=innerHeight+1,
              signature:{background:s.backgroundColor,border:s.borderTopWidth==='0px'?s.borderBottomColor:s.borderTopColor,radius:s.borderRadius,width:Math.round(bounds.width),
                headerPadding:h.padding,bodyPadding:b.padding,footerPadding:f.padding,fieldFont:input.fontSize,fieldHeight:input.minHeight},
              focus:document.querySelector('.behavior-board__focus-layer')===document.activeElement,
              scrollable:body.scrollHeight>body.clientHeight || modal.scrollHeight>modal.clientHeight};
          });
          assert.equal(result.count,1,`${mode} renders exactly one shared editor`);
          assert(result.inBounds,`${mode} editor fits ${viewport.width} × ${viewport.height}`);
          assert(result.focus,`${mode} editor receives keyboard focus`);
          if(mode!=='base' && viewport.height<=844)assert(result.scrollable,`${mode} long action list remains scrollable`);
          if(viewport.width<=700)assert.equal(result.signature.fieldFont,'16px','Mobile inputs use the same readable 16px font');
          styles.push({mode,viewport:viewport.width,signature:result.signature});
          const reached=await page.$eval('.behavior-board__focus-content',modal=>{
            modal.scrollTop=modal.scrollHeight;
            const body=modal.querySelector('.behavior-editor-body');body.scrollTop=body.scrollHeight;
            const m=modal.getBoundingClientRect(),f=modal.querySelector('footer').getBoundingClientRect();
            return f.top>=m.top-1 && f.bottom<=m.bottom+1;
          });
          assert(reached,`${mode} action bar can be reached in ${viewport.height}px height`);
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
      console.log('Shared real editor browser checks passed (base/board/library behavior; desktop/mobile/short viewport; layout, inputs, focus, scrolling, action bar).');
    }
    assert.deepEqual(errors,[]);
    if(!process.argv.includes('--audit'))console.log('Compact transition browser checks passed (real labels; short/long/events/counts/branches/calls/controls/native; desktop/mobile; 60–160% canvas scale).');
    if(!process.argv.includes('--labels-only'))console.log('Shared workspace title browser checks passed (desktop/mobile sizing, confirm/cancel, blank names, readonly).');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
