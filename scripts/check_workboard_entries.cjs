/* Workboard entry controls with real React state and fixture saves.
 * NODE_PATH exposes sucrase/puppeteer; SSM_CHECK_REACT and SSM_CHECK_REACT_DOM
 * point to local React 18 UMD files. No API, model, device or runtime data. */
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
    for(const file of ['app/src/utils/behaviorDraft.js','app/src/utils/statechart.js','app/src/hooks/useTraining.js','app/src/components/WorkboardWorkspace.jsx'])
      await page.addScriptTag({content:transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code});
    await page.evaluate(()=>{
      const E=React.createElement,trigger={event_id:'sensor.signal',where:{detected:true}};
      window.WorkspaceTitle=({name})=>E('span',null,name);
      window.apiErrorText=(error,fallback)=>error.message || fallback;
      // Keep the real workboard state/save/entry rendering; the canvas is an
      // adapter that supplies its ordinary draft and renders composition slots.
      window.BehaviorWorkspace=function CanvasFixture(props){
        const [draft,setDraft]=React.useState(props.record),graph=draft.definition.graph;
        window.__changeEntryTrigger=mode=>{
          const definition=JSON.parse(JSON.stringify(props.record.definition));
          if(mode!=='keep')definition.graph.transitions[0].trigger=mode==='sound'?trigger:null;
          const next={...props.record,definition,external_entries:mode==='keep'?props.record.external_entries:[],
            complete:true,dirty:true,layout:{nodes:[],edges:[]}};
          setDraft(next);props.onDraftChange(next);
        };
        React.useEffect(()=>{props.onDraftChange({...props.record,complete:true,dirty:false,layout:{nodes:[],edges:[]}});},[]);
        return E('div',null,
          props.composition.header({workspaceName:props.record.name,stateCount:null}),
          ...graph.transitions.map(edge=>E('div',{key:edge.id,'data-transition':edge.id},
            props.composition.transitionInspector({item:{...edge,definition:{trigger:edge.trigger}},graph}))));
      };
      const definition={origins:['user_delegated','agent_autonomous'],steps:[],graph:{
        entry:'start',nodes:[{id:'start',field:'ism',value:'OFF'},{id:'middle',field:'ism',value:'ON'},
          {id:'done',field:'ism',value:'OFF'}],terminals:['done'],transitions:[
          {id:'entrance',source:'start',target:'middle',trigger,steps:[]},
          {id:'middle-wait',source:'middle',target:'done',trigger,steps:[]}]}};
      window.__saves=[];window.__fixtureRoot=ReactDOM.createRoot(document.getElementById('root'));
      window.__renderEntries=status=>{
        const externalOnly=status.startsWith('timer-') || status==='external-signal';
        const entranceTrigger=status.startsWith('timer-')?{event_id:'system.timer',where:{kind:'delay',minutes:5}}:trigger;
        const recordDefinition=JSON.parse(JSON.stringify(definition));
        if(externalOnly)recordDefinition.graph.transitions[0].trigger=null;
        const board={board_id:'board-'+status,revision:1,name:'声音响应',behavior_id:'main-'+status,
          policy_ids:status==='new'?[]:['signal-'+status],layout:{positions:{}}};
        const record={teaching_id:board.behavior_id,revision:1,name:board.name,definition:recordDefinition};
        const policies=status==='new'?[]:[{policy_id:board.policy_ids[0],revision:3,name:'声音入口',desired_status:externalOnly?'enabled':status,
          definition:{trigger:entranceTrigger,candidates:[{teaching_id:record.teaching_id,entry_node:'start'}]}}];
        const workboards={loaded:true,boards:[board],ownedBehaviorIds:[record.teaching_id],busy:false,
          async save(metadata,options){__saves.push({metadata,options});return null;}};
        __fixtureRoot.render(E(WorkboardWorkspace,{key:status,unitId:'lamp',sessionId:'fixture',canEdit:true,
          card:{},selection:{board_id:board.board_id},training:{catalog:{},records:[record]},
          policies:{loaded:true,policies},workboards}));
      };
      __renderEntries('disabled');
    });
    await page.waitForSelector('[data-automatic-status="paused"]');
    assert.equal(await page.$eval('[data-transition="entrance"] [data-entry-status]',node=>node.dataset.entryStatus),'paused');
    assert.equal(await page.$eval('[data-transition="middle-wait"] [data-entry-status]',node=>node.dataset.entryStatus),'waiting',
      'The same event in the middle of a chain remains an internal wait');
    assert.equal(await page.$('input[type="checkbox"]'),null,'The redundant event-start checkbox is removed');
    await page.click('.workspace-entry-toggle');
    await page.waitForSelector('[data-automatic-status="enabled"]');
    assert.equal(await page.evaluate(()=>__saves.length),0,'Resuming does not write until the user saves');
    await page.click('.workboard-save');
    await page.waitForFunction(()=>__saves.length===1);
    const resumed=await page.evaluate(()=>__saves[0].options.entries);
    assert.equal(resumed.length,1,'An internal wait never creates an extra automatic admission');
    assert.equal(resumed[0].entry_node,'start');assert.equal(resumed[0].desired_status,'enabled');
    assert.equal(resumed[0].policy_id,'signal-disabled');assert.equal(resumed[0].expected_revision,3);
    await page.evaluate(()=>__renderEntries('new'));
    await page.waitForSelector('[data-workboard-id="board-new"] [data-automatic-status="enabled"]',{timeout:5000})
      .catch(async error=>{throw new Error(error.message+'\n'+JSON.stringify({errors,body:await page.$eval('body',node=>node.innerHTML)}));});
    assert.equal(await page.$eval('[data-transition="entrance"] [data-entry-status]',node=>node.dataset.entryStatus),'enabled',
      'A newly authored event entrance automatically defaults to enabled');
    await page.click('.workspace-entry-toggle');
    await page.waitForSelector('[data-automatic-status="paused"]');
    await page.click('.workboard-save');
    await page.waitForFunction(()=>__saves.length===2);
    const paused=await page.evaluate(()=>__saves[1].options.entries);
    assert.equal(paused.length,1);assert.equal(paused[0].desired_status,'disabled');
    assert.equal(paused[0].policy_id,null);assert.equal(paused[0].expected_revision,0);
    for(const [status,mode] of [['timer-sound','sound'],['timer-none','none'],['external-signal','keep']]){
      const count=await page.evaluate(()=>__saves.length);
      await page.evaluate(status=>__renderEntries(status),status);
      await page.waitForSelector(`[data-workboard-id="board-${status}"] [data-automatic-status="enabled"]`);
      await page.evaluate(mode=>__changeEntryTrigger(mode),mode);
      await page.waitForSelector('.workboard-save');
      await page.click('.workboard-save');
      await page.waitForFunction(count=>__saves.length===count+1,{},count);
      const options=await page.evaluate(()=>__saves.at(-1).options);
      if(mode==='sound'){
        assert.equal(options.entries.length,1);
        assert.equal(options.entries[0].trigger.event_id,'sensor.signal',
          'Replacing a timer with an event must never retain the previous timer admission');
        assert.equal(options.entries[0].policy_id,null);
      }else if(mode==='none')assert.deepEqual(options.entries,[],
        'An explicitly cleared external admission must not be reconstructed from saved bindings');
      else{
        assert.equal(options.entries.length,1,'An intentional unchanged external-only admission stays present');
        assert.equal(options.entries[0].policy_id,'signal-'+status);
      }
      assert.deepEqual(options.policyRemovals,mode==='keep'?[]:[{policy_id:'signal-'+status,expected_revision:3}],
        'Replacing or clearing an admission retires its exact original policy in the same save');
    }
    assert.deepEqual(errors,[]);
    console.log('PASS: workboard entry defaults, pause/resume versions, middle waits, timer replacement/removal and intentional external admissions.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
