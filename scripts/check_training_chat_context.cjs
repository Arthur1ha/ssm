/* Exercise the real chat handler and draft projection without a browser,
 * API, model, runtime data, or device. Run: node scripts/check_training_chat_context.cjs */
const fs=require('node:fs'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const BehaviorDraft=require('../app/src/utils/behaviorDraft.js');
const page=fs.readFileSync('app/src/pages/FsmDevicePage.jsx','utf8');
const handler=page.slice(page.indexOf('  const handleSend = async (text, options = {}) => {'),page.indexOf('  const isGo2 ='));
async function chat(selection,draft,{pendingRunId=null,resume=false,unitId='esp32_desk_led'}={}){
  const writes=[],clears=[];
  const scope={offline:false,agentSettingsOpen:false,agentBusy:false,continuousVelocity:{stop:async()=>{}},activeRun:{current:null},pendingRuns:{current:new Map()},
    stoppingRef:{current:false},BehaviorDraft,
    pendingRunId,unitId,crypto,forgetRun(){},retainRun(){},nextRequestId:{current:0},
    setMessages(){},setSending(){},setBusyProgress(){},setPendingRunId(){},setPendingQuestion(){},activityQuestion:null,
    behaviorDraftRef:{current:draft},training:{catalog:{hash:'catalog-current'}},trainingSelection:selection,
    setTrainingSelection:value=>clears.push(value),commandBus:{command:(...args)=>{
      writes.push(args);return {then:()=>({catch(){}})};
    }}};
  const send=new Function(...Object.keys(scope),handler+';return handleSend;')(...Object.values(scope));
  await send('以后狗打招呼就闪烁',{resume});
  assert.equal(writes.length,1);assert.deepEqual(writes[0].slice(0,2),[unitId,'chat']);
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
  const parentFocus={unit_id:'esp32_desk_led',teaching_id:'parent-calls-only'};
  assert.deepEqual((await chat(parentFocus,null)).params.selection,parentFocus,
    'A parent composed only of child calls retains behavior-level chat context without inventing a native transition');
  assert.equal((await chat(focus,{...draft,complete:false})).params.selection,undefined,'Incomplete edits cannot become partial teaching context');
  for(const unitId of ['esp32_desk_led','go2']){
    const fresh=(await chat(null,null,{unitId,pendingRunId:'old-question'})).params;
    assert.equal(fresh.resume_run_id,undefined);assert.equal(fresh.resume,undefined);
    assert.notEqual(fresh.run_id || fresh.task_id,'old-question','A new device requirement reused a paused run');
    const answer=(await chat(null,null,{unitId,pendingRunId:'old-question',resume:true})).params;
    assert.equal(unitId==='go2' ? answer.resume_run_id : answer.run_id,'old-question');
    if(unitId!=='go2')assert.equal(answer.resume,true);
  }
  // Browser scenarios --teaching-bundle/--statechart-visual exercise the actual
  // selection callbacks and embedded editor. Do not extract JSX fragments by
  // indentation: their layout is not the selection or draft contract.
  console.log('PASS: actual chat handler scopes opened teachings and complete edits, ignores control focus, and rejects incomplete draft context.');
})().catch(error=>{console.error(error);process.exitCode=1;});
