/* Names-only teaching navigation, with no API, model or physical device. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const React=require('react'),{renderToStaticMarkup}=require('react-dom/server'),{transform}=require('sucrase');
const context=vm.createContext({window:{},React});
for(const file of ['app/src/hooks/useTraining.js','app/src/components/TeachingLibrary.jsx']){
  vm.runInContext(transform(fs.readFileSync(file,'utf8'),{transforms:['jsx'],production:true}).code,context);
  Object.assign(context,context.window);
}
const training={records:[
  {teaching_id:'greeting',name:'看到人起立并打招呼',desired_status:'enabled',revision:3,updated_at:2},
  {teaching_id:'paused',name:'备用问候',desired_status:'disabled',revision:2},
  {teaching_id:'removed',name:'删除教导',desired_status:'removed'}],
  proposals:[{proposal_id:'draft',behaviors:[{key:'new',operation:'create',expected_revision:0,after:{teaching_id:'new',name:'新行为'}}],policies:[],created_at:20},
    {proposal_id:'other',behaviors:[{key:'other',operation:'create',expected_revision:0,after:{teaching_id:'other',name:'其他待确认内容'}}],policies:[]}]};
const render=props=>renderToStaticMarkup(React.createElement(context.window.TeachingLibrary,{
  training,canEdit:true,onNavigate(){},...props}));
const markup=render({target:{teaching_id:'greeting'}});
for(const text of ['基础状态机','新建','看到人起立并打招呼','备用问候'])assert(markup.includes(text),text+' must remain accessible');
assert(!markup.includes('data-teaching-library-item="removed"'),'Removed definitions must not crowd the daily navigation');
assert(markup.includes('data-teaching-library-item="paused"'),'Disabled teachings remain available by name');
assert(markup.includes('aria-pressed="true"'),'The opened teaching has an explicit selected state');
assert(markup.includes('teaching-library is-collapsed'),'The navigation starts collapsed');
assert(markup.includes('aria-expanded="false"'),'The toggle exposes the collapsed state');
assert(markup.includes('aria-label="展开教导导航"'),'The arrow has an accessible expand label');
assert(markup.includes('aria-label="管理教导：备用问候"'),'Every saved teaching exposes an explicit management menu');
assert(!markup.includes('data-teaching-delete='),'Deletion appears only after opening the menu');
assert(/aria-controls="([^"]+)"/.test(markup),'The toggle references its navigation content');
const contentId=markup.match(/aria-controls="([^"]+)"/)[1];
assert(markup.includes(`id="${contentId}" class="teaching-library__content" hidden=""`),
  'Collapsed navigation content remains mounted and hidden');
for(const noise of ['<input','<select','待确认','等待加载','停用</','启用</','教导列表','__summary','__meta','__scrim','__footer'])
  assert(!markup.includes(noise),'Navigation must not include '+noise);
assert(!markup.includes('其他待确认内容'),'Only the current new draft belongs beside the saved names');
const proposal=render({target:{proposal_id:'draft',behavior_id:'new'}});
assert(proposal.includes('新行为')&&!proposal.includes('其他待确认内容'));
training.proposals[0].behaviors.push({key:'wave',operation:'create',expected_revision:0,after:{teaching_id:'wave',name:'挥手'}});
const combined=render({target:{proposal_id:'draft',behavior_id:'wave'},draftName:'新的挥手'});
assert(combined.includes('data-teaching-library-item="new"')&&combined.includes('data-teaching-library-item="wave"'),
  'Every behavior in the same teaching bundle has its own navigation identity');
assert(combined.includes('新的挥手')&&!combined.includes('已有教导'),'Only the selected behavior takes the current draft name');
const draft=render({target:{draft:true},draftName:'新的问候动作'});
assert(draft.includes('新的问候动作')&&draft.includes('data-teaching-library-draft="true"'));
const visitor=render({canEdit:false});
assert(!visitor.includes('新建')&&visitor.includes('备用问候'),'Read-only navigation preserves names without authoring');
assert(!visitor.includes('data-teaching-delete='),'Read-only navigation never offers deletion');
const base=render();
assert(/teaching-library__base is-selected/.test(base),'The default state machine stays selected until another teaching opens');
console.log('PASS: default-collapsed names-only navigation preserves saved/disabled teachings, current draft, base selection and authoring permissions, with an accessible expansion arrow.');
