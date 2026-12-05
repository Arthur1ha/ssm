/* Exercise the real chat handler and draft projection without a browser,
 * API, model, runtime data, or device. Run: node scripts/check_training_chat_context.cjs */
const fs=require('node:fs'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const BehaviorDraft=require('../app/src/utils/behaviorDraft.js');
const page=fs.readFileSync('app/src/pages/FsmDevicePage.jsx','utf8');
const handler=page.slice(page.indexOf('  const handleSend = async text => {'),page.indexOf('  const isGo2 ='));
async function chat(selection,draft){
  const writes=[],clears=[];
  const scope={continuousVelocity:{stop:async()=>{}},activeRun:{current:null},pendingRuns:{current:new Map()},
    stoppingRef:{current:false},BehaviorDraft,
    pendingRunId:null,unitId:'esp32_desk_led',crypto,forgetRun(){},retainRun(){},nextRequestId:{current:0},
    setMessages(){},setSending(){},setBusyProgress(){},setPendingRunId(){},activityQuestion:null,
    behaviorDraftRef:{current:draft},training:{catalog:{hash:'catalog-current'}},trainingSelection:selection,
    setTrainingSelection:value=>clears.push(value),commandBus:{command:(...args)=>{
      writes.push(args);return {then:()=>({catch(){}})};
    }}};
  const send=new Function(...Object.keys(scope),handler+';return handleSend;')(...Object.values(scope));
  await send('以后狗打招呼就闪烁');
  assert.equal(writes.length,1);assert.deepEqual(writes[0].slice(0,2),['esp32_desk_led','chat']);
  return {params:writes[0][2],clears};
}
(async()=>{
  const focus={unit_id:'esp32_desk_led',transition_id:'steady'};
  const plain=await chat(focus,null);
  assert.equal(plain.params.selection,undefined,'A viewed or executed control cannot bind a new chat teaching');
  assert.equal(plain.params.behavior_draft,undefined);
  const draft={dirty:true,complete:true,definition:{steps:[{transition_ids:['blink'],defaults:{count:0}}]},
    layout:{nodes:[],edges:[{id:'behavior_main'}]},name:'闪烁约定'};
  const edited=await chat({...focus,transition_id:'blink'},draft);
  assert.deepEqual(edited.params.selection,{...focus,transition_id:'blink'});
  assert.deepEqual(edited.params.behavior_draft,{definition:BehaviorDraft.authorDefinition(draft.definition),layout:draft.layout,name:draft.name,capability_hash:'catalog-current'});
  for(const identity of [{teaching_id:'saved'},{proposal_id:'pending'},{proposal_id:'bundle',teaching_id:'pending-behavior'}]){
    const opened=await chat({...focus,...identity},null);
    assert.deepEqual(opened.params.selection,{...focus,...identity});
    assert.deepEqual(opened.clears,[],'Opened teaching/proposal remains scoped for successive messages');
  }
  assert.equal((await chat(focus,{...draft,complete:false})).params.selection,undefined,'Incomplete edits cannot become partial teaching context');
  const selectionStart=page.indexOf('              const next=selection?.id ? {');
  const selectionBody=page.slice(selectionStart,page.indexOf('            })}',selectionStart));
  const projectSelection=new Function('selection','previous','unitId',selectionBody);
  const pendingSelection=projectSelection({id:'hello',teaching_id:'wave',proposal_id:'bundle'},null,'go2');
  assert.deepEqual(pendingSelection,{unit_id:'go2',transition_id:'hello',teaching_id:'wave',proposal_id:'bundle'},
    'Selecting one of several pending behaviors preserves its own ID together with the bundle ID');
  const workspace=fs.readFileSync('app/src/components/BehaviorWorkspace.jsx','utf8');
  const start=workspace.indexOf('    // Editing a base relationship');
  const projection=workspace.slice(start,workspace.indexOf('  },[graph,selected,catalog,sizes]);',start));
  const editedEdge={id:'blink',dirty:true,definition:draft.definition};
  let result;
  new Function('graph','editingEdge','saveEdge','payloadFor','issuesFor','callbacks',projection)(
    {kind:'base',materials:[]},editedEdge,null,item=>item,()=>[],{current:{onDraftChange:value=>{result=value;}}});
  assert.deepEqual(result.definition,draft.definition,'An actual base edit reaches the role Graph');
  assert.equal(result.complete,true);assert.equal(result.workspace_kind,'base');
  new Function('graph','editingEdge','saveEdge','payloadFor','issuesFor','callbacks',projection)(
    {kind:'base',materials:[]},null,null,()=>{throw Error('Unedited control exported');},()=>[],{current:{onDraftChange:value=>{result=value;}}});
  assert.equal(result,null);
  console.log('PASS: actual chat handler scopes opened teachings and complete edits, ignores control focus, and exports actual base drafts.');
})().catch(error=>{console.error(error);process.exitCode=1;});
