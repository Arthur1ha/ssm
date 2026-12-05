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
assert(aMarkup.includes('行为：跳舞')&&!aMarkup.includes('响应策略：'),'A saves one independent behavior');
for(const text of ['行为：跳舞','响应策略：灯闪烁时跳舞','固定响应','灯照明变为闪烁','确认并保存','不执行动作'])
  assert(bMarkup.includes(text),'B exposes the complete transaction: '+text);
for(const text of ['响应策略：灯闪烁时智能回应','智能选择','跳舞','挥手','暂不行动','信息不足'])
  assert(cMarkup.includes(text),'C names existing candidates and skip: '+text);
assert(!cMarkup.includes('data-training-behavior='),'A policy-only teaching must not invent behavior copies');
assert(!aMarkup.includes('reusable'),'Backend-derived scope must not become a user choice');
assert.equal(render({proposal_id:'old',after:behavior}),'','Retired single-record drafts never regain confirmation actions');
assert.equal(context.trainingBundleReceipt(b,{saved:true,executed:false,proposal_id:b.proposal_id,behaviors:[],policies:[]}),false,'Partial receipts cannot confirm a bundle');
const saved=render({...b,confirmed:true},[{...behavior,load_status:'loaded',loaded_revision:1}]);
assert(saved.includes('行为已由设备加载')&&!saved.includes('确认并保存'));
const waiting=render({...b,confirmed:true},[behavior]);
assert(waiting.includes('等待设备加载')&&waiting.includes('保存不表示已执行'));
assert(render({...c,confirmed:true},[behavior,waving]).includes('响应策略已保存'));
assert.equal(context.trainingProposalBehavior(c),null,'A policy-only proposal has no canvas projection');
assert.equal(context.trainingProposalBehavior(bundle([behavior,waving],[]),'wave').after.name,'挥手');
const normalized=JSON.parse(JSON.stringify(context.BehaviorDraft.authorDefinition(definition)));
assert.deepEqual(normalized,{steps:definition.steps,graph:null,origins:definition.origins});
const graphDefinition={...definition,steps:[],graph:{entry:'one',terminals:['two'],nodes:[],transitions:[{
  id:'wait',source:'one',target:'two',trigger:policy.definition.trigger,conditions:[],steps:definition.steps}]}};
assert.deepEqual(JSON.parse(JSON.stringify(context.BehaviorDraft.authorDefinition(graphDefinition))).graph.transitions[0].trigger,
  policy.definition.trigger,'Internal graph events remain part of the behavior');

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
      next={...live,proposal_id:'replacement',request,behaviors:[{...live.behaviors[0],after:{...behavior,name:'新的跳舞'}}]};
      return next;
    }
    if(path==='/api/training/proposals/replacement/confirm'){
      confirmations++;
      if(confirmations===1)throw new Error('simulated lost confirmation response');
      return {saved:true,executed:false,proposal_id:'replacement',behaviors:[next.behaviors[0].after],policies:[policy]};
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
}
hookCheck().then(()=>console.log('PASS: independent behavior, combined teaching, existing candidate references, skip, exact receipts, backend-derived scope, and retired draft rejection.'))
  .catch(error=>{console.error(error);process.exitCode=1;});
