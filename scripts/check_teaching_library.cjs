/* Linked teaching navigation with real React rendering and isolated interactions.
 * NODE_PATH must expose React, React DOM and sucrase. No API/model/device is used.
 * Run: node scripts/check_teaching_library.cjs
 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const React=require('react'),{renderToStaticMarkup}=require('react-dom/server'),{transform}=require('sucrase');
const context=vm.createContext({window:{innerWidth:900,innerHeight:600},document:{body:{}},React,
  ReactDOM:{createPortal:child=>child}});
for(const file of ['app/src/utils/responsePolicies.js','app/src/hooks/useTraining.js','app/src/components/ConfirmationDialog.jsx', 'app/src/components/TeachingLibrary.jsx']){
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
training.records.push({...behavior('root','白板内部主图','hello'),definition:{graph:{transitions:[
  {behavior:{teaching_id:'greeting'}},{behavior:{teaching_id:'greeting'}},
  {behavior:{teaching_id:'dance'}},{behavior:{teaching_id:'absent'}},{behavior:{teaching_id:'removed'}}]}}});
const workboards={loaded:true,ownedBehaviorIds:['root'],boards:[
  {board_id:'board-main',name:'主人互动',policy_ids:['welcome']},
  {board_id:'board-graph',name:'互动流程',behavior_id:'root',policy_ids:[]}]};
const props={training,policies,workboards,canEdit:true,onNavigate(){}};
const render=extra=>renderToStaticMarkup(React.createElement(context.window.TeachingLibrary,{...props,...extra}));
const markup=render({target:{teaching_id:'greeting'}});
for(const text of ['基础状态机','任务编排','新建编排','行为库','新建行为','日常问候','备用问候','互动流程'])
  assert(markup.includes(text),'The resource rail exposes '+text);
assert(!markup.includes('data-teaching-library-item="removed"'));
assert(!markup.includes('data-workboard-policy-projection="retired"'));
assert(!markup.includes('事件响应资源') && !markup.includes('新建事件响应'));
assert(!markup.includes('data-workboard-policy-projection="welcome"'),
  'A policy already organized in a board does not appear a second time');
assert(markup.includes('data-workboard-library-item="board-main"'));
assert(markup.includes('data-workboard-policy-projection="smart"'),
  'Existing unassigned policies appear as read-only single-entry board projections');
assert(markup.includes('data-teaching-library-item="paused"'),'Disabled behaviors stay manageable');
assert(markup.includes('data-workboard-behavior-link="greeting"'),'Boards list their referenced behaviors');
assert(!markup.includes('data-teaching-library-item="root"'),'Board roots remain internal resources');
assert(!markup.includes('data-behavior-workboard-link') && !markup.includes('用于 '),'Behavior rows do not list boards');
const boardMarkup=markup.split('data-workboard-library-row="board-graph"')[1].split('data-workboard-library-row=')[0];
assert.equal((boardMarkup.match(/data-workboard-behavior-link="greeting"/g) || []).length,1,'Repeated calls show one behavior');
assert(boardMarkup.includes('data-workboard-behavior-link="dance"'),'Statechart references are listed even without event policies');
const libraryMarkup=markup.split('aria-label="行为库"')[1];
assert(!libraryMarkup.includes('teaching-library__relations') && !libraryMarkup.includes('teaching-library__summary'),
  'The behavior library contains plain behavior entries');
assert(!markup.includes('>absent<'),'Internal identifiers do not replace unavailable descriptions');
assert(markup.includes('teaching-library is-expanded')&&markup.includes('aria-label="收起编排目录"'));
assert(markup.includes('data-teaching-delete=') && markup.includes('aria-hidden="true" tabindex="-1"'), 'Deletion begins hidden until a swipe or keyboard reveal');
assert(!markup.includes('teaching-library__more') && !markup.includes('role="menu"'), 'Resource entries have no management menu');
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
const automaticRecord={...behavior('library-event','见人问候','hello'),entry_policy_ids:['library-event-listener']};
const automaticMarkup=render({training:{...training,records:[...training.records,automaticRecord]},
  policies:{...policies,policies:[...policies.policies,policy('library-event-listener','见人监听',['library-event'])]}});
assert(automaticMarkup.includes('data-teaching-library-item="library-event"'));
assert(!automaticMarkup.includes('data-workboard-policy-projection="library-event-listener"'),
  'A graph-owned listener never appears as an extra task board.');
const visitor=render({canEdit:false});
assert(!visitor.includes('新建')&&!visitor.includes('data-teaching-delete=') && !visitor.includes('data-workboard-delete=')&&visitor.includes('备用问候'));
assert(visitor.includes('data-workboard-behavior-link="greeting"'),'Visitors can inspect board behaviors');
assert(/teaching-library__base is-selected/.test(render()),'Base selection remains independent of linked resources');
assert(!/teaching-library__base is-selected/.test(render({activeView:'response',responseSelection:{workboard:true,board_id:'board-main'}})));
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
assert(pendingMarkup.includes('更新后的问候') && pendingMarkup.includes('新的组合'),'Pending behavior names remain visible');
assert(!pendingMarkup.includes('次数 3') && !pendingMarkup.includes('次数 5'),'The library omits action descriptions');
assert.equal(JSON.stringify(training.records),savedBefore,'Rendering never mutates saved records');

// Exercise exact-ID navigation without API or persistence side effects.
const cells=[];let cursor=0,navigation=[];
context.React={...React,useState(initial){const at=cursor++;if(!(at in cells))cells[at]=typeof initial==='function'?initial():initial;
  return [cells[at],value=>{cells[at]=typeof value==='function'?value(cells[at]):value;}];},
  useRef(initial){const at=cursor++;return cells[at] || (cells[at]={current:initial});},useId:()=> 'rail',useEffect(){}};
const elements=node=>!node || typeof node!=='object'?[]:Array.isArray(node)?node.flatMap(elements)
  :[node,...elements(node.props?.children),...elements(node.props?.relations)];
const find=(tree,test)=>elements(tree).find(node=>test(node.props || {}));
const normalize=value=>JSON.parse(JSON.stringify(value));
const read=()=>{cursor=0;return context.TeachingLibrary({...props,onNavigate:value=>navigation.push(value)});};
const original=JSON.stringify({training,policies,workboards});
let tree=read();
find(tree,p=>p['data-workboard-policy-projection']==='smart').props.onClick();
assert.deepEqual(normalize(navigation.pop()),{kind:'board',policyId:'smart',projection:true});
find(tree,p=>p['data-workboard-library-item']==='board-main').props.onClick();
assert.deepEqual(normalize(navigation.pop()),{kind:'board',id:'board-main'});
find(tree,p=>p['data-teaching-library-item']==='greeting').props.onClick();
assert.deepEqual(normalize(navigation.pop()),{kind:'record',id:'greeting'});
find(tree,p=>p['data-workboard-behavior-link']==='dance').props.onClick();
assert.deepEqual(normalize(navigation.pop()),{kind:'record',id:'dance'});
find(tree,p=>p['data-workboard-library-row']==='board-main').props.onRemove();
assert.deepEqual(normalize(navigation.pop()),{kind:'board',id:'board-main',action:'delete'});
find(tree,p=>p['data-workboard-library-row']==='policy:smart').props.onRemove();
assert.deepEqual(normalize(navigation.pop()),{kind:'board',policyId:'smart',projection:true,action:'delete'});
assert.equal(JSON.stringify({training,policies,workboards}),original,'Reading and navigating never migrates or duplicates records');
console.log('PASS: board behavior lists, plain behavior library, hidden swipe deletion, exact navigation, drafts and read-only organization.');
