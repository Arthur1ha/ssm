/* Real workboard state and fixture saves. No API, model, device or runtime data.
 * NODE_PATH exposes sucrase/puppeteer; SSM_CHECK_REACT and SSM_CHECK_REACT_DOM
 * point to local React 18 UMD files. */
const fs=require('node:fs'),assert=require('node:assert/strict');
const {transform}=require('sucrase'),puppeteer=require('puppeteer');
(async()=>{
  const browser=await puppeteer.launch({headless:true,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try{
    const page=await browser.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.setContent('<div id="root"></div>');
    for(const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]){
      assert(file,'Set local React UMD paths');await page.addScriptTag({path:file});
    }
    for(const file of ['app/src/utils/behaviorDraft.js','app/src/utils/statechart.js','app/src/hooks/useTraining.js','app/src/components/ConfirmationDialog.jsx','app/src/components/WorkboardWorkspace.jsx'])
      await page.addScriptTag({content:transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code});
    await page.evaluate(()=>{
      const E=React.createElement,trigger={event_id:'sensor.signal',where:{detected:true}};
      window.WorkspaceTitle=({name})=>E('span',null,name);
      window.apiErrorText=(error,fallback)=>error.message || fallback;
      window.BehaviorWorkspace=function CanvasFixture(props){
        const [draft,setDraft]=React.useState(props.record);
        window.__canvasRecord=props.record;window.__canvasEditable=props.canEdit;
        window.__changeEntryTrigger=mode=>{
          const definition=JSON.parse(JSON.stringify(props.record.definition));
          const nextTrigger=mode==='sound'?trigger:mode==='user'?{event_id:'user.request',where:{}}:null;
          definition.graph.transitions[mode==='middle'?1:0].trigger=mode==='middle'?null:nextTrigger;
          const next={...props.record,definition,complete:true,dirty:true,edited_event_sources:[definition.graph.transitions[mode==='middle'?1:0].source],layout:{nodes:[],edges:[]}};
          setDraft(next);props.onDraftChange(next);
        };
        React.useEffect(()=>{props.onDraftChange({...props.record,complete:true,
          dirty:!!props.record.draft_dirty,layout:{nodes:[],edges:[]}});},[]);
        window.__entryComposition=props.composition;
        return E('div',null,props.composition.header({workspaceName:props.record.name,stateCount:null}),
          ...draft.definition.graph.transitions.map(edge=>E('div',{key:edge.id,'data-transition':edge.id})));
      };
      const definition={origins:['user_delegated','agent_autonomous'],steps:[],graph:{
        entry:'start',nodes:[{id:'start',field:'ism',value:'OFF'},{id:'middle',field:'ism',value:'ON'},
          {id:'done',field:'ism',value:'OFF'}],terminals:['done'],transitions:[
          {id:'entrance',source:'start',target:'middle',trigger,steps:[]},
          {id:'middle-wait',source:'middle',target:'done',trigger,steps:[]}]}};
      window.__saves=[];window.__fixtureRoot=ReactDOM.createRoot(document.getElementById('root'));
      window.__renderEntries=status=>{
        const timer=status.startsWith('timer-'),entranceTrigger=timer?{event_id:'system.timer',where:{kind:'delay',minutes:5}}:trigger;
        const recordDefinition=JSON.parse(JSON.stringify(definition));
        if(timer || status==='ambiguous')recordDefinition.graph.transitions[0].trigger=null;
        const board={board_id:'board-'+status,revision:1,name:'声音响应',behavior_id:'main-'+status,
          policy_ids:status==='missing'?[]:['signal-'+status],layout:{positions:{}}};
        if(status==='ambiguous')board.policy_ids.push('second-ambiguous');
        const record={teaching_id:board.behavior_id,revision:1,name:board.name,definition:recordDefinition};
        const policies=status==='missing'?[]:[{policy_id:board.policy_ids[0],revision:3,name:'声音入口',desired_status:status==='disabled'?'disabled':'enabled',
          definition:{trigger:entranceTrigger,candidates:[{teaching_id:record.teaching_id,entry_node:'start'}]}}];
        if(status==='ambiguous')policies.push({...policies[0],policy_id:'second-ambiguous',definition:{...policies[0].definition,trigger:{event_id:'other.signal',where:{detected:true}}}});
        const workboards={loaded:true,boards:[board],ownedBehaviorIds:[record.teaching_id],busy:false,
          async save(metadata,options){__saves.push({metadata,options});return null;}};
        __fixtureRoot.render(E(WorkboardWorkspace,{key:status,unitId:'lamp',sessionId:'fixture',canEdit:true,
          card:{},selection:status==='orphan-graph'?{projection:true,policy_id:board.policy_ids[0]}:{board_id:board.board_id},training:{catalog:{},records:[record]},
          policies:{loaded:true,policies},workboards}));
      };
      __renderEntries('disabled');
    });
    await page.waitForSelector('[data-automatic-status="paused"]');
    assert.equal(await page.$('.statechart-entry-settings'),null);
    assert.equal(await page.$('input[type="checkbox"]'),null,'No extra external-trigger control');
    assert.equal(await page.evaluate(()=>__entryComposition.transitionInspector),undefined);
    await page.click('.workspace-entry-toggle');
    await page.waitForSelector('[data-automatic-status="pending"]');
    assert.equal(await page.evaluate(()=>__saves.length),0,'Pause/resume is applied only on save');
    await page.click('.workboard-save');
    await page.waitForFunction(()=>__saves.length===1);
    const resumed=await page.evaluate(()=>__saves[0].options);
    assert.equal(resumed.responseEnabled,true);
    assert.deepEqual(resumed.entrySettings,[{policy_id:'signal-disabled',expected_revision:3,desired_status:'disabled'}]);
    assert.equal(resumed.behavior.definition.graph.transitions[0].trigger.event_id,'sensor.signal');
    assert(!('entries' in resumed) && !('policyRemovals' in resumed),'Start events are never submitted twice');
    await page.evaluate(()=>__renderEntries('missing'));
    await page.waitForSelector('[data-workboard-id="board-missing"] [data-automatic-status="pending"]');
    assert.equal(await page.$('[data-workboard-id="board-missing"] [data-automatic-status="enabled"]'),null,
      'A saved graph without actual listening cannot claim automatic response is enabled');
    await page.click('.workspace-entry-toggle');await page.click('.workboard-save');
    await page.waitForFunction(()=>__saves.length===2);
    const paused=await page.evaluate(()=>__saves[1].options);
    assert.equal(paused.responseEnabled,false);assert.deepEqual(paused.entrySettings,[]);
    await page.evaluate(()=>__renderEntries('ambiguous'));
    await page.waitForSelector('[data-workboard-id="board-ambiguous"] [role="alert"]');
    await page.evaluate(()=>__changeEntryTrigger('middle'));
    await page.waitForSelector('.workboard-save[disabled]');
    await page.evaluate(()=>__changeEntryTrigger('none'));
    await page.waitForSelector('.workboard-save:not([disabled])');
    await page.click('.workboard-save');
    await page.waitForFunction(()=>__saves.length===3);
    assert.equal((await page.evaluate(()=>__saves[2].options.behavior.definition.graph.transitions[0].trigger)),null,
      'An explicit automatic-continuation choice resolves hidden-start ambiguity instead of trapping the user.');
    assert.equal((await page.evaluate(()=>__saves[2].options.entrySettings)).length,2,
      'Both previous listener versions are included so the server can retire them atomically.');
    for(const mode of ['sound','none','user','middle']){
      const count=await page.evaluate(()=>__saves.length),status='timer-'+mode;
      await page.evaluate(status=>__renderEntries(status),status);
      await page.waitForSelector(`[data-workboard-id="board-${status}"] [data-automatic-status="pending"]`);
      assert.equal(await page.evaluate(()=>__canvasRecord.definition.graph.transitions[0].trigger.event_id),'system.timer',
        'A previously hidden timer is visible in the ordinary first-edge event field');
      await page.evaluate(mode=>__changeEntryTrigger(mode),mode);
      await page.waitForSelector('.workboard-save');await page.click('.workboard-save');
      await page.waitForFunction(count=>__saves.length===count+1,{},count);
      const options=await page.evaluate(()=>__saves.at(-1).options),first=options.behavior.definition.graph.transitions[0];
      assert.equal(options.entrySettings.length,1);
      assert.equal(options.entrySettings[0].policy_id,'signal-'+status);
      assert.equal(options.responseEnabled,null,'Editing an event preserves existing pause state');
      assert(!('entries' in options) && !('policyRemovals' in options));
      assert.equal(first.trigger?.event_id || null,mode==='sound'?'sensor.signal':mode==='user'?'user.request':mode==='middle'?'system.timer':null);
    }
    await page.evaluate(()=>__renderEntries('orphan-graph'));
    await page.waitForFunction(()=>document.body.textContent.includes('请在原行为中修改起始事件'));
    assert.equal(await page.evaluate(()=>__canvasEditable),false,
      'An old graph-policy projection directs editing to its original behavior instead of presenting an unsavable editable root.');
    assert.deepEqual(errors,[]);
    console.log('PASS: one graph event source, trigger-free settings, pause/resume, missing-listener status, visible timer replacement/removal, user requests and middle waits.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
