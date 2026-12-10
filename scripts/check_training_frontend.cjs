/* Current teaching transactions, using real React components and hook code.
 * NODE_PATH must expose React, React DOM and sucrase. No server/model/device is used.
 * Run: node scripts/check_training_frontend.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const React=require('react'),{renderToStaticMarkup}=require('react-dom/server'),{transform}=require('sucrase');
const {webcrypto}=require('node:crypto');
const context=vm.createContext({window:{},React,crypto:webcrypto,apiErrorText:(_e,fallback)=>fallback,
  getAgentDisplayName:agent=>typeof agent==='object'?agent.name:agent});
for(const file of ['app/src/utils/behaviorDraft.js','app/src/components/Icon.jsx','app/src/hooks/useTraining.js','app/src/components/TrainingPreview.jsx']) {
  vm.runInContext(transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code,context);
  Object.assign(context,context.window);
}
const definition={reusable:true,steps:[{transition_ids:['dance'],conditions:[],defaults:{}}],
  origins:['user_delegated','agent_autonomous'],trigger:null,situation:null,emotion:null,cooldown_s:null};
const behavior={teaching_id:'dance',unit_id:'go2',name:'跳舞',revision:1,definition,desired_status:'enabled',
  loaded_revision:null,load_status:'awaiting_load',capability_hash:'current'};
const waving={...behavior,teaching_id:'wave',name:'挥手'};
const catalog={hash:'current',events:[],state_fields:{},presentation:{actions:{Dance1:'舞蹈1'}},
  event_sources:[{unit_id:'lamp',name:'灯',state_fields:{ism:{label:'照明',labels:{BLINKING:'闪烁'}}}}],
  transitions:[{id:'dance',action:'Dance1',src:'standing',dst:'standing',source_label:'站立',destination_label:'站立'}]};
const policy={policy_id:'lamp-dance',unit_id:'go2',name:'灯闪烁时跳舞',revision:1,desired_status:'enabled',
  definition:{trigger:{event_id:'device.state_changed',where:{source_unit_id:'lamp',state_field:'ism',value:'BLINKING'}},
    mode:'fixed',instructions:'',candidates:[{teaching_id:'dance',revision:1,conditions:[],situation:''}]}};
const bundle=(behaviors,policies)=>({proposal_id:'proposal',unit_id:'go2',capability_hash:'current',expected_revision:0,
  behaviors:behaviors.map((after,index)=>({key:'behavior-'+index,operation:'create',expected_revision:0,before:null,after})),
  policies:policies.map(after=>({operation:'create',expected_revision:0,before:null,after})),
  confirmation_allowed:true,source_text:'灯闪烁时跳舞',created_at:1});
const render=(proposal,records=[])=>renderToStaticMarkup(React.createElement(context.TrainingPreview,{proposal,catalog,records,onConfirm(){},onCancel(){},onLocate(){}}));
const a=bundle([behavior],[]),b=bundle([behavior],[policy]);
const intelligent={...policy,policy_id:'smart',name:'灯闪烁时智能回应',definition:{...policy.definition,mode:'agent',
  instructions:'根据当前可信情境选择',candidates:[{teaching_id:'dance',revision:1,conditions:[],situation:'适合热闹互动'},
    {teaching_id:'wave',revision:1,conditions:[],situation:'适合简单招呼'}]}};
const c=bundle([],[intelligent]);
const aMarkup=render(a),bMarkup=render(b),cMarkup=render(c,[behavior,waving]);
assert(aMarkup.includes('行为：跳舞')&&!aMarkup.includes('自动响应设置：'),'A saves one independent behavior');
for(const text of ['行为：跳舞','自动响应设置：灯闪烁时跳舞','固定响应','灯照明变为闪烁','确认并保存','不执行动作'])
  assert(bMarkup.includes(text),'B exposes the complete transaction: '+text);
for(const text of ['自动响应设置：灯闪烁时智能回应','智能选择','跳舞','挥手','暂不行动','信息不足'])
  assert(cMarkup.includes(text),'C names existing candidates and skip: '+text);
assert(!cMarkup.includes('data-training-behavior='),'A policy-only teaching must not invent behavior copies');
assert(!aMarkup.includes('reusable'),'Backend-derived scope must not become a user choice');
assert.equal(render({proposal_id:'old',after:behavior}),'','Retired single-record drafts never regain confirmation actions');
assert.equal(context.trainingBundleReceipt(b,{saved:true,executed:false,proposal_id:b.proposal_id,behaviors:[],policies:[]}),false,'Partial receipts cannot confirm a bundle');
const saved=render({...b,confirmed:true},[{...behavior,load_status:'loaded',loaded_revision:1}]);
assert(saved.includes('行为已由设备加载')&&!saved.includes('确认并保存'));
const waiting=render({...b,confirmed:true},[behavior]);
assert(waiting.includes('等待设备加载')&&waiting.includes('保存不表示已执行'));
assert(render({...c,confirmed:true},[behavior,waving]).includes('自动响应设置已保存'));
assert.equal(context.trainingProposalBehavior(c),null,'A policy-only proposal has no canvas projection');
assert.equal(context.trainingProposalBehavior(bundle([behavior,waving],[]),'wave').after.name,'挥手');
const projected=context.trainingProposalBehavior(b,'dance');
assert.deepEqual(JSON.parse(JSON.stringify(projected.response_trigger)),policy.definition.trigger,
  'The behavior projection displays the unambiguous companion policy event');
assert.equal(projected.response_policy_pending_create,true);
assert.equal(projected.response_policy,undefined,'An allocated pending policy is not a persisted version zero');
const updateProjection=context.trainingProposalBehavior({...b,policies:[{...b.policies[0],operation:'update',expected_revision:1,
  after:{...policy,revision:2}}]},'dance');
assert.deepEqual(JSON.parse(JSON.stringify(updateProjection.response_policy)),{policy_id:'lamp-dance',revision:1});
assert.equal(updateProjection.response_policy_pending_create,undefined);
assert.equal(context.trainingProposalBehavior({...b,confirmed:true},'dance').response_policy.revision,1);
assert.equal(context.trainingProposalBehavior({...b,policies:[b.policies[0],{...b.policies[0],after:{...policy,policy_id:'another'}}]},'dance').response_trigger,
  undefined,'Multiple fixed relationships are not guessed');
assert.equal(context.trainingProposalBehavior({...b,policies:[{...b.policies[0],after:intelligent}]},'dance').response_trigger,
  undefined,'Complex policies are not projected as one editable event/action relationship');
assert.equal(context.trainingProposalBehavior({...b,policies:[{...b.policies[0],after:{...policy,definition:{...policy.definition,
  candidates:[{teaching_id:'dance',revision:2}]}}}]},'dance').response_trigger,
  undefined,'A relationship to another behavior version is not projected');
const normalized=JSON.parse(JSON.stringify(context.BehaviorDraft.authorDefinition(definition)));
assert.deepEqual(normalized,{steps:definition.steps,graph:null,origins:definition.origins});
const graphDefinition={...definition,steps:[],graph:{entry:'one',terminals:['two'],nodes:[],transitions:[{
  id:'wait',source:'one',target:'two',trigger:policy.definition.trigger,conditions:[],steps:definition.steps}]}};
assert.deepEqual(JSON.parse(JSON.stringify(context.BehaviorDraft.authorDefinition(graphDefinition))).graph.transitions[0].trigger,
  policy.definition.trigger,'Internal graph events remain part of the behavior');

// Follow executable references rather than names, list order or explanatory prose.
const relationMarkup=render(bundle([behavior,waving],[intelligent]));
assert(relationMarkup.indexOf('data-training-policy="smart"')<relationMarkup.indexOf('data-training-behavior="dance"'),
  'A response contains its behavior choices rather than following a disconnected behavior list');
assert.equal((relationMarkup.match(/data-training-behavior="dance"/g) || []).length,1,
  'A linked behavior is not repeated as a second standalone object');
assert(relationMarkup.includes('新建')&&cMarkup.includes('引用已有'),'Creation and reuse have distinct meanings');
const sameName={...waving,name:'跳舞',effect_text:'这段说明不能作为执行事实'};
const missingVersion={...policy,definition:{...policy.definition,candidates:[{teaching_id:'dance',revision:9,conditions:[],situation:''}]}};
const missingMarkup=render(bundle([],[missingVersion]),[behavior,sameName]);
assert(missingMarkup.includes('行为详情待同步')&&!missingMarkup.includes('舞蹈1'),
  'An unavailable exact revision must not borrow a differently versioned or similarly named definition');
assert(!render(bundle([sameName],[])).includes(sameName.effect_text),'Model-authored effect text cannot replace executable details');
catalog.state_fields={requester_is_owner:{type:'boolean'},body_state:{label:'身体',labels:{standing:'站立',sitting:'坐下'}}};
catalog.transitions[0].state_field='body_state';
catalog.presentation.parameters={Dance1:{count:'次数'}};
catalog.transitions[0].params_schema={type:'object',properties:{count:{type:'integer',title:'次数'}}};
const guarded={...behavior,definition:{...definition,steps:[{...definition.steps[0],defaults:{count:2},
  conditions:[{field:'requester_is_owner',op:'eq',value:true}],goal_state:'standing'}]}};
const conditional={...policy,definition:{...policy.definition,mode:'conditions',candidates:[{
  teaching_id:'dance',revision:1,conditions:[{field:'body_state',op:'eq',value:'sitting'}],situation:''}]}};
const guardedMarkup=render(bundle([guarded],[conditional]));
for(const text of ['按条件选择','身体为坐下','请求者是主人','次数 2','已经站立时跳过'])
  assert(guardedMarkup.includes(text),'Confirmation preserves branch and action semantics: '+text);
const graph={...behavior,teaching_id:'routine',name:'阶段互动',definition:{...definition,steps:[],graph:{
  entry:'ready',terminals:[],nodes:[{id:'ready',field:'body_state',value:'standing'},{id:'seated',field:'body_state',value:'sitting'}],
  transitions:[{id:'wait',source:'ready',target:'seated',trigger:policy.definition.trigger,
    conditions:[{field:'requester_is_owner',op:'eq',value:true}],steps:guarded.definition.steps},
  {id:'continue',source:'seated',target:'ready',trigger:null,conditions:[],steps:definition.steps}]}}};
const graphMarkup=render(bundle([graph],[]));
for(const text of ['从站立开始','持续等待内部事件','查看内部流程','等待：灯照明变为闪烁','条件：请求者是主人','到达后继续','次数 2'])
  assert(graphMarkup.includes(text),'Internal graph semantics remain inside their parent behavior: '+text);
assert(!graphMarkup.includes('自动响应设置：'),'An internal event is not presented as another external subscription');
const derivedGraph=bundle([graph],[{...policy,definition:{...policy.definition,
  candidates:[{teaching_id:graph.teaching_id,revision:graph.revision}]}}]);
derivedGraph.policies[0].graph_owner_id=graph.teaching_id;
const derivedMarkup=render(derivedGraph);
assert(derivedMarkup.includes('阶段互动') && derivedMarkup.includes('灯照明变为闪烁'),
  'A library graph and its visible first event remain in the preview after its derived listener is hidden.');
assert(!derivedMarkup.includes('data-training-policy='),
  'A compiled graph listener is never presented as an independent external-trigger configuration.');
assert.equal(context.trainingProposalBehavior(derivedGraph,graph.teaching_id).response_trigger,undefined,
  'Editing a graph proposal never projects its compiled listener into a second editable trigger.');
const nativeBoard=bundle([graph],[{...policy,definition:{...policy.definition,
  candidates:[{teaching_id:graph.teaching_id,revision:graph.revision}]}}]);
const board={board_id:'board-native',unit_id:'go2',name:'互动',revision:1,desired_status:'enabled',behavior_id:graph.teaching_id};
nativeBoard.boards=[{operation:'create',expected_revision:0,before:null,after:board}];
nativeBoard.behaviors[0].board_id=board.board_id;
nativeBoard.policies[0].board_id=board.board_id;
const boardMarkup=render(nativeBoard);
assert(boardMarkup.includes('任务编排：互动') && boardMarkup.includes('启动事件：'));
assert(!boardMarkup.includes('<h3 class="training-event-sentence">行为：'),
  'The board root is an internal statechart, not an independent library behavior');
const boardReceipt={saved:true,executed:false,proposal_id:'proposal',behaviors:[graph],
  policies:[nativeBoard.policies[0].after],boards:[board]};
assert(context.trainingBundleReceipt(nativeBoard,boardReceipt));
assert(!context.trainingBundleReceipt(nativeBoard,{...boardReceipt,boards:[]}),
  'A missing board receipt cannot claim an atomic teaching was saved');
const removed=bundle([behavior],[policy]);
removed.behaviors[0].operation='remove';removed.policies[0].operation='remove';
const removedMarkup=render(removed);
assert(removedMarkup.includes('删除行为：跳舞')&&removedMarkup.includes('删除自动响应设置：灯闪烁时跳舞'),
  'Response grouping cannot hide separately removed objects');
assert(render(bundle([],[{...policy,desired_status:'disabled'}]),[behavior]).includes('保存后保持停用'),
  'A disabled response must not look active in its confirmation');

async function hookCheck(){
  const cells=[];let cursor=0,writes=[],live=b,stored=[behavior],receiptOverride=null;
  const hooks={useState(initial){const at=cursor++;if(!(at in cells))cells[at]=typeof initial==='function'?initial():initial;
    return [cells[at],value=>{cells[at]=typeof value==='function'?value(cells[at]):value;}];},
    useRef(initial){const at=cursor++;return cells[at] || (cells[at]={current:initial});},useCallback:fn=>fn,useEffect(){}};
  context.React=hooks;
  context.apiClient={async request(path,options={}){
    if(options.method){writes.push({path,body:JSON.parse(JSON.stringify(options.body || {}))});
      if(path.endsWith('/confirm'))return receiptOverride || {saved:true,executed:false,behaviors:stored,policies:[policy],proposal_id:'proposal',cursor:1};
      if(path.endsWith('/cancel')){live={...live,cancelled:true};return live;}
      throw new Error('Unexpected write '+path);
    }
    if(path.split('?')[0]==='/api/training/proposals')return {proposals:[live]};
    if(path==='/api/training/proposals/proposal')return live;
    if(path==='/api/devices/go2/training')return {unit_id:'go2',catalog,behaviors:stored,records:stored,policies:[policy]};
    throw new Error('Unexpected read '+path);
  },addEventListener(){},removeEventListener(){}};
  const read=()=>{cursor=0;return context.useTraining('go2',{sessionId:'session',canEdit:true});};
  let hook=read();await hook.load();await hook.loadHistory();hook=read();
  assert.equal(hook.policies[0].policy_id,policy.policy_id,'Teaching snapshots retain policy identity');
  live={...b,confirmed:true};
  assert.equal(await hook.confirm(b),true);
  assert.deepEqual(writes[0],{path:'/api/training/proposals/proposal/confirm',body:{expected_revision:0,capability_hash:'current'}});
  assert.equal(read().proposals[0].behaviors[0].after.teaching_id,'dance');
  receiptOverride={saved:true,executed:false,proposal_id:'wrong',behaviors:[behavior],policies:[policy]};
  assert.equal(await read().confirm(b),false,'An incomplete or unrelated receipt must not claim success');
  assert(read().proposalErrors.proposal,'Receipt failures stay visible on the original proposal');
  live=b;
  assert.equal(await read().cancel(b),true);
  assert.equal(read().proposals[0].cancelled,true,'Cancellation applies to the entire teaching bundle');
  live={...b,request:{unit_id:'go2',capability_hash:'current',supersedes_proposal_id:null,
    behaviors:[{key:'behavior-0',operation:'create',expected_revision:0,name:'跳舞',definition:normalized,layout:null}],
    policies:[{operation:'create',expected_revision:0,name:policy.name,desired_status:'enabled',definition:{...policy.definition,
      candidates:[{behavior_key:'behavior-0',conditions:[],situation:''}]}}]}};
  await read().loadHistory();hook=read();
  assert.equal(context.trainingProposalOpen(hook.proposals[0]),true,JSON.stringify(hook.proposals));
  let next=null,confirmations=0;
  const regular=context.apiClient.request;
  context.apiClient.request=async(path,options={})=>{
    if(path==='/api/training/proposals' && options.method==='POST'){
      writes.push({path,body:JSON.parse(JSON.stringify(options.body))});
      const {user_text,...request}=options.body;
      next={...live,proposal_id:'replacement',request,
        behaviors:request.behaviors.map((item,index)=>({...live.behaviors[index],...item,
          after:{...(live.behaviors[index]?.after || behavior),name:item.name,revision:item.expected_revision+1}})),
        policies:request.policies.map((item,index)=>({...item,after:{...(live.policies[index]?.after || policy),
          policy_id:item.policy_id || live.policies[index]?.after?.policy_id || 'added-policy',revision:item.expected_revision+1,
          desired_status:item.operation==='remove'?'removed':item.desired_status || 'enabled',
          definition:item.definition || live.policies[index]?.after?.definition}}))};
      return next;
    }
    if(path==='/api/training/proposals/replacement/confirm'){
      confirmations++;
      if(confirmations===1)throw new Error('simulated lost confirmation response');
      return {saved:true,executed:false,proposal_id:'replacement',behaviors:next.behaviors.map(item=>item.after),policies:next.policies.map(item=>item.after)};
    }
    return regular(path,options);
  };
  const edit={proposal_id:'proposal',teaching_id:'dance',name:'新的跳舞',definition};
  await assert.rejects(()=>hook.saveDraft(edit),/lost confirmation/);
  assert.equal((await read().saveDraft(edit)).name,'新的跳舞');
  const replacements=writes.filter(item=>item.path==='/api/training/proposals');
  assert.equal(replacements.length,1,'A confirmation timeout must retain its original replacement proposal');
  assert.equal(replacements[0].body.policies[0].definition.candidates[0].behavior_key,'behavior-0',
    'Editing a pending behavior preserves the companion policy and its local reference');
  assert(!('reusable' in replacements[0].body.behaviors[0].definition));
  assert.equal(confirmations,2);
  const originalRequest=live.request;
  const complex={operation:'create',expected_revision:0,name:'保留智能策略',desired_status:'disabled',
    definition:{...intelligent.definition,candidates:[{behavior_key:'behavior-1',conditions:[],situation:'挥手'}]}};
  const complexPreview={operation:'create',expected_revision:0,after:{...intelligent,policy_id:'untouched-policy',desired_status:'disabled'}};
  live={...live,behaviors:[...live.behaviors,{key:'behavior-1',operation:'create',expected_revision:0,after:waving}],
    policies:[...live.policies,complexPreview],request:{...originalRequest,
      behaviors:[...originalRequest.behaviors,{key:'behavior-1',operation:'create',expected_revision:0,name:'挥手',definition:normalized,layout:null}],
      policies:[...originalRequest.policies,complex]}};
  await read().loadHistory();
  const changedTrigger={...policy.definition.trigger,where:{...policy.definition.trigger.where,value:'ON'}};
  const eventEdit={...edit,response_trigger:changedTrigger};
  const changed=await read().saveDraft(eventEdit);
  assert.equal(changed.response_policy.policy_id,'lamp-dance');
  assert.deepEqual(JSON.parse(JSON.stringify(next.request.policies[0].definition.trigger)),changedTrigger);
  assert.deepEqual(JSON.parse(JSON.stringify(next.request.policies[1])),complex,'Other policies survive event edits');
  assert.deepEqual(JSON.parse(JSON.stringify(next.request.behaviors[1])),live.request.behaviors[1],'Other behaviors survive event edits');
  await read().loadHistory();
  const beforeManual=writes.length;
  await assert.rejects(()=>read().saveDraft({...edit,response_trigger:null}),/不能在原草案中移除/);
  assert.equal(writes.length,beforeManual,'Clearing an allocated create policy must fail before any write');
  live={...live,request:{...live.request,policies:[{...originalRequest.policies[0],operation:'update',
    policy_id:'lamp-dance',expected_revision:1},complex]},policies:[{...live.policies[0],operation:'update',expected_revision:1,
      after:{...policy,revision:2}},complexPreview]};
  await read().loadHistory();
  const removed=await read().saveDraft({...edit,response_trigger:null,response_policy:{policy_id:'lamp-dance',revision:2}});
  assert.equal(next.request.policies[0].operation,'remove');
  assert.equal(next.request.policies[0].expected_revision,1);
  assert.equal(removed.response_policy,null);
  assert.deepEqual(JSON.parse(JSON.stringify(next.request.policies[1])),complex);
  live={...live,request:{...live.request,policies:[complex]},policies:[complexPreview]};
  await read().loadHistory();
  await read().saveDraft(eventEdit);
  assert.deepEqual(JSON.parse(JSON.stringify(next.request.policies[0])),complex,'A complex policy is not guessed as the event relationship');
  assert.equal(next.request.policies[1].definition.mode,'fixed');
  assert.equal(next.request.policies[1].definition.candidates[0].behavior_key,'behavior-0');
}
async function canvasResponseCheck(){
  const cells=[];let cursor=0,stored=[],policies=[],history=[],posts=0,confirmations=0,boardSaves=0;
  let loseProposal=true,loseConfirmation=true,partialReceipt=false;
  context.React={useState(initial){const at=cursor++;if(!(at in cells))cells[at]=typeof initial==='function'?initial():initial;
    return [cells[at],value=>{cells[at]=typeof value==='function'?value(cells[at]):value;}];},
    useRef(initial){const at=cursor++;return cells[at] || (cells[at]={current:initial});},useCallback:fn=>fn,useEffect(){}};
  context.apiClient={async request(path,options={}){
    if(path==='/api/devices/go2/training')return {unit_id:'go2',catalog,behaviors:stored,records:stored,policies};
    if(path.split('?')[0]==='/api/training/proposals' && !options.method)return {proposals:history};
    if(path==='/api/training/proposals' && options.method==='POST'){
      posts++;
      const {user_text,...request}=JSON.parse(JSON.stringify(options.body)),edit=request.behaviors[0],rule=request.policies[0];
      const after={...behavior,teaching_id:edit.teaching_id || 'canvas-dance',name:edit.name,
        revision:edit.expected_revision+1,definition:edit.definition};
      const afterPolicy={...policy,policy_id:rule.policy_id || 'canvas-policy',revision:rule.expected_revision+1,
        desired_status:rule.operation==='remove'?'removed':'enabled',definition:rule.definition || policies[0]?.definition};
      history.push({proposal_id:'canvas-'+posts,unit_id:'go2',capability_hash:'current',request,
        source_text:user_text,expected_revision:0,confirmation_allowed:true,
        behaviors:[{...edit,after}],policies:[{...rule,after:afterPolicy}]});
      if(loseProposal){loseProposal=false;throw new Error('lost proposal response');}
      return history.at(-1);
    }
    if(path.endsWith('/confirm')){
      confirmations++;
      const proposal=history.find(item=>path.includes('/'+item.proposal_id+'/'));
      if(loseConfirmation){loseConfirmation=false;throw new Error('lost canvas confirmation');}
      if(partialReceipt)return {saved:true,executed:false,proposal_id:proposal.proposal_id,behaviors:[],policies:[]};
      stored=proposal.behaviors.map(item=>item.after);policies=proposal.policies.map(item=>item.after);
      return {saved:true,executed:false,proposal_id:proposal.proposal_id,behaviors:stored,policies};
    }
    if(path==='/api/training/board/save'){
      boardSaves++;return {...behavior,teaching_id:'manual-behavior',revision:1};
    }
    throw new Error('Unexpected canvas request '+path);
  },addEventListener(){},removeEventListener(){}};
  const read=()=>{cursor=0;return context.useTraining('go2',{sessionId:'session',canEdit:true});};
  await read().load();
  await assert.rejects(()=>read().saveDraft({name:'设备定义',definition,workspace_kind:'base'}),/基础状态机由设备声明/);
  assert.equal(posts,0,'A base control cannot be saved as an editable definition');
  const draft={name:'跳舞',definition,response_trigger:policy.definition.trigger};
  await assert.rejects(()=>read().saveDraft(draft),/lost canvas confirmation/);
  assert.equal(posts,1,'A lost proposal response is recovered from its exact new session history entry');
  const first=await read().saveDraft(draft);
  assert.equal(posts,1,'A confirmation timeout must reuse its allocated proposal');
  assert.equal(confirmations,2);
  assert.equal(first.response_policy.policy_id,'canvas-policy');
  assert.deepEqual(JSON.parse(JSON.stringify(first.response_trigger)),policy.definition.trigger);
  const request=history[0].request;
  assert.equal(request.policies[0].definition.candidates[0].behavior_key,request.behaviors[0].key);
  assert.deepEqual(Object.keys(request.behaviors[0].definition).sort(),['graph','origins','steps']);
  assert.equal(boardSaves,0,'An event/action save cannot issue separate behavior and policy writes');
  const update={...first,expected_revision:first.revision,response_trigger:{...policy.definition.trigger,where:{...policy.definition.trigger.where,value:'ON'}}};
  const updated=await read().saveDraft(update);
  assert.equal(history[1].request.behaviors[0].operation,'update');
  assert.equal(history[1].request.policies[0].operation,'update');
  assert.equal(history[1].request.policies[0].policy_id,'canvas-policy');
  assert.equal(updated.response_policy.revision,2,'Editing an associated event retains its exact policy identity');
  const manual=await read().saveDraft({...updated,expected_revision:updated.revision,response_trigger:null});
  assert.equal(history[2].request.policies[0].operation,'remove');
  assert.equal(history[2].request.policies[0].expected_revision,2);
  assert.equal(manual.response_policy,null,'Switching to user request atomically removes only the associated policy');
  await read().saveDraft({name:'手动行为',definition});
  assert.equal(boardSaves,1,'A manual behavior needs no response policy');
  partialReceipt=true;
  await assert.rejects(()=>read().saveDraft({...draft,name:'不完整回执'}),/完整编排保存回执/);
}
hookCheck().then(canvasResponseCheck).then(()=>console.log('PASS: independent behavior, combined teaching, canvas event splitting/update/removal, lost-response recovery, existing candidate references, exact receipts, backend-derived scope, and retired draft rejection.'))
  .catch(error=>{console.error(error);process.exitCode=1;});
