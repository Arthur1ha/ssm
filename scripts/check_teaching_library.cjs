/* Linked teaching navigation with real React rendering and isolated interactions.
 * NODE_PATH must expose React, React DOM and sucrase. No API/model/device is used.
 * Run: node scripts/check_teaching_library.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const React=require('react'),{renderToStaticMarkup}=require('react-dom/server'),{transform}=require('sucrase');
const context=vm.createContext({window:{innerWidth:900,innerHeight:600},document:{body:{}},React,
  ReactDOM:{createPortal:child=>child}});
for(const file of ['app/src/utils/responsePolicies.js','app/src/hooks/useTraining.js','app/src/components/TeachingLibrary.jsx']){
  vm.runInContext(transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code,context);
  Object.assign(context,context.window);
}
const catalog={events:[],state_fields:{},presentation:{actions:{Hello:'挥手',Dance1:'跳舞'}},
  event_sources:[{unit_id:'lamp',name:'台灯',state_fields:{ism:{label:'照明',labels:{ON:'常亮'}}}}],
  transitions:[{id:'hello',action:'Hello',destination_label:'站立'},
    {id:'dance',action:'Dance1',destination_label:'站立'}]};
const behavior=(id,name,transition)=>({teaching_id:id,name,desired_status:'enabled',revision:3,
  definition:{reusable:true,origins:['user_delegated','agent_autonomous'],steps:[{transition_ids:[transition],defaults:{},conditions:[]}]}});
const greeting=behavior('greeting','日常问候','hello'),dance=behavior('dance','热闹互动','dance');
const training={catalog,records:[{...greeting,updated_at:2},dance,
  {...greeting,teaching_id:'same-name'},
  {...behavior('paused','备用问候','hello'),desired_status:'disabled'},
  {...greeting,teaching_id:'removed',name:'删除教导',desired_status:'removed'}],
  proposals:[{proposal_id:'draft',behaviors:[{key:'new',operation:'create',expected_revision:0,
    after:behavior('new','新行为','hello')}],policies:[],created_at:20},
    {proposal_id:'other',behaviors:[{key:'other',operation:'create',expected_revision:0,
      after:behavior('other','其他待确认内容','hello')}],policies:[]}]};
const policy=(id,name,ids,mode='fixed')=>({policy_id:id,name,desired_status:'enabled',definition:{mode,
  trigger:{event_id:'device.state_changed',where:{source_unit_id:'lamp',state_field:'ism',value:'ON'}},
  candidates:ids.map(teaching_id=>({teaching_id,revision:1,conditions:[],situation:''}))}});
const policies={catalog,policies:[policy('welcome','欢迎响应',['greeting']),
  {...policy('smart','按场景回应',['greeting','dance'],'agent'),desired_status:'disabled'},
  policy('missing','缺失引用',['absent']),
  policy('paused-link','备用响应',['paused']),
  {...policy('retired','退役响应',['greeting']),desired_status:'removed'}]};
const props={training,policies,canEdit:true,onNavigate(){}};
const render=extra=>renderToStaticMarkup(React.createElement(context.window.TeachingLibrary,{...props,...extra}));
const markup=render({target:{teaching_id:'greeting'}});
for(const text of ['基础状态机','新建事件响应','新建行为','日常问候','备用问候','台灯照明变为常亮','用于 2 条响应','跳舞'])
  assert(markup.includes(text),'The resource rail exposes '+text);
assert(!markup.includes('data-teaching-library-item="removed"'));
assert(!markup.includes('data-response-library-item="retired"'));
assert(markup.includes('data-teaching-library-item="paused"'),'Disabled behaviors stay manageable');
assert(markup.includes('data-response-behavior-link="greeting"'),'Responses link to behavior identities');
assert(markup.includes('data-behavior-response-link="smart"'),'Disabled policies remain visible references');
assert(markup.includes('关联行为不可用'),'Missing references are shown without inventing behavior names');
assert(markup.includes('查看关联行为：备用问候（已停用）'),'Unavailable candidate status stays visible while its definition remains inspectable');
assert(!markup.includes('>absent<'),'Internal identifiers do not replace unavailable descriptions');
assert(markup.includes('teaching-library is-expanded')&&markup.includes('aria-label="收起编排资源"'));
assert(!markup.includes('data-teaching-delete='),'Deletion stays behind an explicit management menu');
assert(!markup.includes('其他待确认内容'),'Unrelated proposals are not mixed into this view');
const proposal=render({target:{proposal_id:'draft',behavior_id:'new'}});
assert(proposal.includes('新行为')&&!proposal.includes('其他待确认内容'));
training.proposals[0].behaviors.push({key:'wave',operation:'create',expected_revision:0,
  after:behavior('wave','挥手','hello')});
const combined=render({target:{proposal_id:'draft',behavior_id:'wave'},draftName:'新的挥手'});
assert(combined.includes('data-teaching-library-item="new"')&&combined.includes('data-teaching-library-item="wave"'));
assert(combined.includes('新的挥手'),'Only the selected pending behavior uses the current draft name');
const draft=render({target:{draft:true},draftName:'新的问候动作'});
assert(draft.includes('新的问候动作')&&draft.includes('data-teaching-library-draft="true"'));
const visitor=render({canEdit:false});
assert(!visitor.includes('新建')&&!visitor.includes('teaching-library__more')&&visitor.includes('备用问候'));
assert(visitor.includes('data-behavior-response-link="welcome"'),'Visitors can inspect relationships');
assert(/teaching-library__base is-selected/.test(render()),'Base selection remains independent of linked resources');
assert(!/teaching-library__base is-selected/.test(render({activeView:'response',responseSelection:{policy_id:'welcome'}})));
const savedBefore=JSON.stringify(training.records);
const pendingGreeting={...greeting,name:'更新后的问候',revision:4,definition:{...greeting.definition,
  steps:[{...greeting.definition.steps[0],defaults:{count:3}}]}};
const pendingNew={...behavior('new','新的组合','hello'),definition:{...greeting.definition,
  steps:[{...greeting.definition.steps[0],defaults:{count:5}}]}};
const pendingTraining={...training,proposals:[{...training.proposals[0],behaviors:[
  {key:'updated',operation:'update',expected_revision:3,before:greeting,after:pendingGreeting},
  {key:'new',operation:'create',expected_revision:0,after:pendingNew}]}]};
const pendingProps={training:pendingTraining,target:{proposal_id:'draft',behavior_id:'greeting'}};
const pendingMarkup=render(pendingProps);
assert(pendingMarkup.includes('次数 3'),'A pending update summarizes its new parameters');
assert(pendingMarkup.includes('次数 5'),'A pending create summarizes its definition before saving');
assert.equal(JSON.stringify(training.records),savedBefore,'Draft summaries never mutate saved records');

// Exercise actual callback navigation and menu actions with isolated hook state.
const cells=[];let cursor=0,navigation=[],removed=[],removedRevisions=[],removedDrafts=[];
context.React={...React,useState(initial){const at=cursor++;if(!(at in cells))cells[at]=typeof initial==='function'?initial():initial;
  return [cells[at],value=>{cells[at]=typeof value==='function'?value(cells[at]):value;}];},
  useRef(initial){const at=cursor++;return cells[at] || (cells[at]={current:initial});},useId:()=> 'rail',useEffect(){}};
const read=extra=>{cursor=0;return context.TeachingLibrary({...props,onNavigate:value=>navigation.push(value),
  onRemove:async entry=>{removed.push(entry.teaching_id);removedRevisions.push(entry.revision);},
  onRemoveDraft:async value=>removedDrafts.push(value),onRemoveResponse:async entry=>removed.push(entry.policy_id),...extra});};
const elements=node=>!node || typeof node!=='object'?[]:Array.isArray(node)?node.flatMap(elements)
  :[node,...elements(node.props?.children)];
const find=(tree,test)=>elements(tree).find(node=>test(node.props || {}));
const normalize=value=>JSON.parse(JSON.stringify(value));
let tree=read();
assert(!find(find(tree,p=>p['data-teaching-library-row']==='same-name'),p=>p['data-behavior-response-link']),
  'Identical behavior names never create inferred relationships');
find(tree,p=>p['data-response-behavior-link']==='greeting').props.onClick();
assert.deepEqual(normalize(navigation.pop()),{kind:'record',id:'greeting'});
find(tree,p=>p['data-behavior-response-link']==='smart').props.onClick();
assert.deepEqual(normalize(navigation.pop()),{kind:'response',id:'smart'});
assert(find(tree,p=>p['data-response-behavior-link']==='absent').props.disabled);
tree=read({target:{proposal_id:'draft',behavior_id:'new'}});
find(tree,p=>p['data-response-behavior-link']==='greeting').props.onClick();
assert.equal(navigation.pop().id,'greeting','A different open proposal never changes an unrelated identity');
const clickMenu=label=>find(tree,p=>p['aria-label']===label).props.onClick({currentTarget:{getBoundingClientRect:()=>({right:170,top:100})}});
clickMenu('管理教导：日常问候');tree=read();
assert(find(tree,p=>p.className==='teaching-library__menu-note').props.children.includes(2));
find(tree,p=>p['data-teaching-delete']==='greeting').props.onClick();
setImmediate(()=>{
  assert.deepEqual(removed,['greeting'],'Deleting a behavior preserves its own identity');
  tree=read();clickMenu('管理事件响应：欢迎响应');tree=read();
  assert(elements(tree).some(node=>node.props?.children==='删除此响应会保留关联行为。'));
  find(tree,p=>p['data-response-delete']==='welcome').props.onClick();
  setImmediate(async()=>{
    assert.deepEqual(removed,['greeting','welcome'],'Response deletion never deletes referenced behaviors');
    tree=read(pendingProps);clickMenu('管理教导：更新后的问候');tree=read(pendingProps);
    await find(tree,p=>p['data-teaching-delete']==='greeting').props.onClick();
    assert.equal(removedRevisions.at(-1),3,'Deleting a saved behavior uses its confirmed revision even while an update is displayed');
    tree=read(pendingProps);clickMenu('管理教导：新的组合');tree=read(pendingProps);
    await find(tree,p=>p['data-teaching-delete']==='new').props.onClick();
    assert.deepEqual(normalize(removedDrafts.at(-1)),{kind:'proposal',id:'draft',behaviorId:'new'},
      'Deleting a pending create removes its proposal entry rather than dispatching saved-behavior deletion');
    assert.equal(removed.filter(id=>id==='new').length,0);
    assert.equal(JSON.stringify(training.records),savedBefore);
    tree=read();find(tree,p=>p.className==='teaching-library__toggle').props.onClick();tree=read();
    assert(find(tree,p=>p.className==='teaching-library__content').props.hidden,'Collapsing retains mounted content');
    console.log('PASS: exact-ID bidirectional relationships, real trigger/action summaries, shared/disabled/missing references, independent drafts, permissions, and isolated deletion/navigation.');
  });
});
