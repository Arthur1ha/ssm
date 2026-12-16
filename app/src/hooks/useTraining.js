/* Rules are interpreted by the existing agent Graph. This hook only projects
 * authenticated API history and submits explicit user decisions. */
// Navigation can remount a device page; only this page load owns its history.
const chatTranscripts = new Map();
function useSessionTranscript(sessionId, scope, initialRows = []) {
  const key = `${sessionId || ''}:${scope}`;
  const read = () => chatTranscripts.get(key) || initialRows;
  const [stored, setStored] = React.useState(() => ({key, rows:read()}));
  const rows = stored.key === key ? stored.rows : read();
  const setRows = React.useCallback(update => setStored(previous => {
    const base = previous.key === key ? previous.rows : read();
    const next = typeof update === 'function' ? update(base) : update;
    return {key, rows:next.slice(-300)};
  }), [key]);
  React.useEffect(() => {
    if (stored.key === key) chatTranscripts.set(key, stored.rows);
  }, [key, stored]);
  return [rows, setRows];
}
function trainingRuleText(record) {
  return record?.summaryText || record?.name || record?.source_text || '编排与行为';
}
// A teaching proposal is one transaction. Canvas navigation projects one of
// its behaviors while the conversation card always owns the complete bundle.
function trainingProposalBehavior(proposal, teachingId) {
  const item=(proposal?.behaviors || []).find(item=>item.operation!=='remove'
    && (!teachingId || (item.after || item.before)?.teaching_id===teachingId));
  if(!item)return null;
  const record=item.after || item.before;
  const linked=(proposal.policies || []).filter(change=>{
    const policy=change.after || change.before,candidates=policy?.definition?.candidates || [];
    return change.operation!=='remove' && policy?.desired_status!=='removed'
      && policy?.definition?.mode==='fixed' && candidates.length===1
      && candidates[0].teaching_id===record.teaching_id && candidates[0].revision===record.revision;
  });
  const context={};
  if(!record.definition?.graph && linked.length===1) {
    const change=linked[0],policy=change.after || change.before;
    context.response_trigger=policy.definition.trigger;
    if(trainingProposalOpen(proposal) && change.operation==='create')context.response_policy_pending_create=true;
    else {
      const revision=trainingProposalOpen(proposal)?change.expected_revision:policy.revision;
      if(revision>0)context.response_policy={policy_id:policy.policy_id,revision};
    }
  }
  return {...proposal,...item,teaching_id:record.teaching_id,name:record.name,
    bundle_expected_revision:proposal.expected_revision,expected_revision:item.expected_revision,...context};
}
function trainingSnapshotRecords(snapshot,update) {
  if(!snapshot)return snapshot;
  const records=update(snapshot.behaviors || snapshot.records || []);
  return {...snapshot,records,behaviors:records};
}
function trainingEntrySettings(snapshot,teachingId) {
  if(!teachingId)return [];
  const record=(snapshot?.behaviors || snapshot?.records || []).find(item=>item.teaching_id===teachingId);
  const owned=new Set(record?.entry_policy_ids || []),assigned=new Set((snapshot?.boards || []).flatMap(board=>board.policy_ids || []));
  return (snapshot?.policies || []).filter(policy=>policy.desired_status!=='removed' && (owned.has(policy.policy_id)
    || !assigned.has(policy.policy_id) && policy.definition?.candidates?.length
      && policy.definition.candidates.every(candidate=>candidate.teaching_id===teachingId)))
    .map(policy=>({policy_id:policy.policy_id,expected_revision:policy.revision,desired_status:policy.desired_status}));
}
function trainingCanvasRecords(snapshot) {
  const owned=new Set((snapshot?.boards || []).map(board=>board.behavior_id));
  return (snapshot?.behaviors || snapshot?.records || []).map(record=>{
    const graph=record.definition?.graph;
    if(!graph || record.desired_status==='removed' || owned.has(record.teaching_id))return record;
    const starts=new Set([graph.entry,...(graph.entries || [])]),listeners=new Set(record.entry_policy_ids || []);
    const needsSync=(graph.transitions || []).some(edge=>starts.has(edge.source) && edge.trigger && edge.trigger.event_id!=='user.request'
      && !(snapshot?.policies || []).some(policy=>listeners.has(policy.policy_id) && policy.desired_status!=='removed'
        && BehaviorDraft.decisionKey('',policy.definition.trigger)===BehaviorDraft.decisionKey('',edge.trigger)
        && policy.definition.candidates.some(candidate=>candidate.teaching_id===record.teaching_id
          && (candidate.entry_node || graph.entry)===edge.source)));
    return needsSync?{...record,draft_dirty:true,entry_sync_required:true}:record;
  });
}
function trainingBundleReceipt(proposal,receipt) {
  if(receipt?.saved!==true || receipt.executed!==false || receipt.proposal_id!==proposal.proposal_id)return false;
  return [['behaviors','teaching_id'],['policies','policy_id'],['boards','board_id']].every(([kind,identity])=>{
    const changes=proposal[kind] || [],saved=receipt[kind] || (kind==='boards'?[]:null);
    return Array.isArray(saved) && saved.length===changes.length && changes.every(change=>{
      const expected=change.after || change.before;
      const found=saved.find(item=>item[identity]===expected?.[identity]);
      return found?.unit_id===proposal.unit_id && found.revision===change.expected_revision+1
        && found.desired_status===expected.desired_status;
    });
  });
}
// Request models may add defaults. Recovery must match every authored value
// while accepting only those extra server fields.
function trainingRequestMatches(actual,expected) {
  if(expected===null || typeof expected!=='object')return actual===expected;
  if(Array.isArray(expected))return Array.isArray(actual) && actual.length===expected.length
    && expected.every((value,index)=>trainingRequestMatches(actual[index],value));
  return actual!=null && Object.entries(expected).every(([key,value])=>trainingRequestMatches(actual[key],value));
}
function trainingDefinitionSteps(definition) {
  return definition?.graph ? (definition.graph.transitions || []).flatMap(edge=>edge.steps || []) : definition?.steps || [];
}
function trainingSteps(record) {
  const definition = record?.definition || record?.after?.definition || {};
  return trainingDefinitionSteps(definition).map((step, index) => {
    const summary = record?.stepSummaries?.find(item => item.step_index === index);
    return {...step, step_index:index, label:summary?.label || `第 ${index + 1} 步`,
      actionText:summary?.actionText,conditionText:summary?.conditionText || '', goalText:summary?.goalText || ''};
  });
}
function trainingTransitionIds(record) {
  const definition = record?.definition || record?.after?.definition || {};
  return [...new Set(trainingDefinitionSteps(definition).flatMap(step => step.transition_ids || []))];
}
function trainingPreviousRecord(record) {
  if (!record || record.revision === 1) return null;
  return record.history?.find(item => item.revision === record.revision - 1) || null;
}
function trainingRecordProjection(record, catalog) {
  if (!record || record.stepSummaries) return record;
  return {...record,stepSummaries:trainingDefinitionSteps(record.definition).map((step,index) => ({
    step_index:index,label:[...new Set((step.transition_ids || []).map(id => {
      const edge = catalog?.transitions?.find(item => item.id === id);
      return edge ? `${edge.source_label || edge.src} → ${edge.destination_label || edge.dst}` : '能力已变化';
    }))].join('、'),conditionText:trainingConditionsText(step.conditions,catalog),goalText:step.goal_state
      ? `已经${catalog?.state_fields?.[catalog?.transitions?.find(edge => step.transition_ids.includes(edge.id))?.state_field]?.labels?.[step.goal_state] || step.goal_state}时跳过` : null,
  }))};
}
function trainingNeedsConfirmation(record, catalog) {
  return !!(record.execution_reasons?.some(reason => reason.code === 'capability_changed')
    || record.capability_hash && catalog?.hash && record.capability_hash !== catalog.hash);
}
const trainingParameterLabels = {count:'次数',r:'红色分量',g:'绿色分量',b:'蓝色分量',brightness:'亮度',
  target:'目标',content:'消息内容',detected:'检测到',recognized:'识别到',situation:'适用情境'};
function trainingValueText(value, schema = {}) {
  return schema['x-enum-labels']?.[value] || (typeof value === 'boolean' ? value ? '是' : '否'
    : value != null && typeof value === 'object' ? JSON.stringify(value) : String(value ?? ''));
}
function trainingFieldInputValue(field) {
  return trainingValueText(field.value,field.schema);
}
function trainingConditionsText(conditions,catalog) {
  return (conditions || []).map(condition=>{
    if(condition.field==='requester_is_owner' && condition.op==='eq')return condition.value?'请求者是主人':'请求者不是主人';
    const spec=catalog?.state_fields?.[condition.field] || {};
    const values=condition.op==='in' && Array.isArray(condition.value)?condition.value:[condition.value];
    return `${spec.label || condition.field}为${values.map(value=>spec.labels?.[value] ?? trainingValueText(value,spec)).join('或')}`;
  }).join('且');
}
// Every surface reads the same saved predicate. Supplemental parameters must
// remain visible even when a short sentence describes the event's main field.
function trainingEventFields(trigger,catalog,omit=[]) {
  const event=catalog?.events?.find(item=>item.id===trigger?.event_id);
  let spec=event?.params_schema || {properties:Object.fromEntries(Object.entries(event?.fields || {}).map(([key,type])=>[key,{type}]))};
  let values=trigger?.where || {};
  if(typeof BehaviorDraft!=='undefined' && event) {
    const projected=BehaviorDraft.eventSpec({...event,schema:spec,sources:catalog?.event_sources || [],colorMatching:catalog?.color_matching},values);
    spec=projected?.schema || spec;
    values=BehaviorDraft.eventValues(projected,values);
  }
  const omitted=new Set(omit);
  const fields=(input,schema,prefix='')=>Object.entries(input || {}).flatMap(([key,value])=>{
    const path=prefix+key;
    if(omitted.has(path) || value===undefined || value===null)return [];
    const field=schema?.properties?.[key] || spec.properties?.[path] || {};
    if(value && typeof value==='object' && !Array.isArray(value))return fields(value,field,path+'.');
    const label=field.title || event?.parameter_labels?.[path] || event?.parameter_labels?.[key] || trainingParameterLabels[key] || key;
    const text=Array.isArray(value)?value.map(item=>trainingValueText(item,field.items || field)).join('、'):trainingValueText(value,field);
    return [`${label}：${text}`];
  });
  return fields(values,spec).join(' · ');
}
function trainingSharedEventText(trigger,catalog) {
  if(!trigger)return null;
  const detail=(text,omit=[])=>{
    const rest=trainingEventFields(trigger,catalog,omit);
    return rest?`${text}（${rest}）`:text;
  };
  if(trigger?.event_id==='system.timer') {
    const rule=trigger.where || {};
    const zone=rule.timezone?` · ${rule.timezone}`:'';
    if(rule.kind==='daily')return `每天 ${rule.time || '待选择时间'}${zone}`;
    if(rule.kind==='once')return (rule.at || '待选择日期时间').replace('T',' ')+zone;
    if(rule.kind==='delay')return `确认此版本后 ${rule.minutes ?? '待填写'} 分钟${zone}`;
    return '定时触发';
  }
  if(trigger.event_id==='device.execution')return BehaviorDraft.executionEventLabel(
    {sources:catalog?.event_sources || []},trigger.where || {});
  if(!['device.state_changed','device.parameter_changed','device.action_started','device.action_completed','peer.message'].includes(trigger.event_id)) {
    const event=catalog?.events?.find(item=>item.id===trigger.event_id);
    return detail(event?.name || event?.label || '事件待同步');
  }
  const where=trigger.where || {},source=catalog?.event_sources?.find(item=>item.unit_id===where.source_unit_id);
  const name=source?(typeof getAgentDisplayName==='function'?getAgentDisplayName({unit_id:source.unit_id,name:source.name}):source.name):'原设备';
  if(trigger.event_id==='peer.message')return detail(`收到${name}的消息`,['source_unit_id']);
  if(trigger.event_id==='device.state_changed') {
    const field=source?.state_fields?.[where.state_field];
    return detail(`${name}${field?.label || '状态'}变为${field?.labels?.[where.value] || '所选状态'}`,['source_unit_id','state_field','value']);
  }
  const params=trigger.event_id==='device.parameter_changed'?where:where.params || {};
  const category=catalog?.color_matching?.colors?.find(item=>item.id===where.color);
  const colors=category?category.label:['r','g','b'].every(key=>params[key]!==undefined)?'原精确颜色':'';
  if(trigger.event_id==='device.parameter_changed')return detail(`${name}${where.parameter==='color'?`颜色变为${colors || '所选颜色'}`:`亮度变为${where.brightness}`}`,
    ['source_unit_id','parameter','color',...(where.parameter==='brightness'?['brightness']:[])]);
  const action=source?.actions?.find(item=>item.action===where.action);
  const values=[colors,params.count!==undefined?(params.count===0?'持续':`${params.count}次`):''].filter(Boolean).join('、');
  return detail(`${name}${trigger.event_id==='device.action_started'?'开始执行':'完成'}${action?.label || '所选动作'}${values?`（${values}）`:''}`,
    ['source_unit_id','action','color','params.count']);
}
function trainingTransitionView(record,catalog) {
  const definition=record?.definition || record?.after?.definition || {};
  const event='调用行为',eventParams='',eventText=event;
  const paths=trainingDefinitionSteps(definition).flatMap((step,stepIndex)=>(step.transition_ids || []).map(id=>{
    const edge=catalog?.transitions?.find(item=>item.id===id);
    const source=edge?.source_label || catalog?.state_fields?.[edge?.state_field]?.labels?.[edge?.src] || '源状态待同步';
    const target=edge?.destination_label || catalog?.state_fields?.[edge?.state_field]?.labels?.[edge?.dst] || '目标状态待同步';
    const actionLabel=catalog?.presentation?.actions?.[edge?.action] || edge?.label;
    const pathEvent=stepIndex===0 ? eventText : edge?.event_label || (actionLabel ? `请求${actionLabel}` : '事件待同步');
    return {source,target,actionText:actionLabel || record?.stepSummaries?.find(item=>item.step_index===stepIndex)?.actionText || target,
      transitionId:id,stepIndex,eventText:pathEvent,chain:`${source} → ${pathEvent} → ${target}`};
  }));
  const labels=key=>[...new Set(paths.filter(path=>path.stepIndex===(key==='source' ? 0 : trainingDefinitionSteps(definition).length-1))
    .map(path=>path[key]))].join(' / ');
  return {source:labels('source') || '源状态待同步',target:labels('target') || '目标状态待同步',event,eventParams,eventText,
    chain:paths.length ? [...new Set(paths.map(path=>path.chain))].join('；') : `源状态待同步 → ${eventText} → 目标状态待同步`,
    transitionIds:trainingTransitionIds(record),paths};
}
function trainingRuleView(record, catalog) {
  const definition = record?.definition || record?.after?.definition || {};
  const simple = value => ['string','number','boolean'].includes(typeof value);
  const field = (key,value,schema,path,label) => ({key,value,schema:schema || {},path,
    label:label || schema?.title || trainingParameterLabels[key] || key,editable:!!schema && !schema.readOnly && !('const' in schema)
      && simple(value) && ['string','number','integer','boolean'].includes(schema.type)});
  const triggerGroup={label:'启动',value:'用户调用或自动响应',fields:[]};
  const steps = trainingSteps(record).map(step => {
    const edges = (step.transition_ids || []).map(id => catalog?.transitions?.find(edge => edge.id === id));
    const schemas = key => {
      if (!edges.length || edges.some(edge => !edge || edge.fixed_params?.includes(key) || !edge.params_schema?.properties?.[key])) return null;
      const specs = edges.map(edge => (edge.action==='send_message'?BehaviorDraft.actionSchema(edge,catalog):edge.params_schema).properties[key]);
      const result = {...specs[0]};
      if (specs.some(spec => spec.readOnly || 'const' in spec || spec.type !== result.type)) result.readOnly=true;
      for (const key of ['minimum','minLength']) {
        const values=specs.map(spec=>spec[key]).filter(Number.isFinite); if (values.length) result[key]=Math.max(...values);
      }
      for (const key of ['maximum','maxLength']) {
        const values=specs.map(spec=>spec[key]).filter(Number.isFinite); if (values.length) result[key]=Math.min(...values);
      }
      const enums=specs.filter(spec=>spec.enum).map(spec=>spec.enum);
      if (enums.length) result.enum=enums[0].filter(value=>enums.every(values=>values.includes(value)));
      return result;
    };
    const actions = [...new Set(edges.filter(Boolean).map(edge => catalog?.presentation?.actions?.[edge.action] || edge.label || edge.action))];
    return {label:trainingDefinitionSteps(definition).length > 1 ? `动作 ${step.step_index+1}` : '动作',
      value:step.actionText || actions.join(' / ') || (step.label.includes('→') ? '能力待同步' : step.label),
      fields:Object.entries(step.defaults || {}).map(([key,value]) => field(key,value,schemas(key),`step:${step.step_index}:${key}`,
        catalog?.presentation?.parameters?.[edges.find(Boolean)?.action]?.[key])),
      conditions:step.conditionText,goal:step.goalText};
  });
  return [triggerGroup,...steps];
}
function trainingRuleHeading(record,catalog) {
  const groups=trainingRuleView(record,catalog), trigger=groups[0];
  const argumentsText=trigger.fields.filter(field=>typeof field.value!=='boolean')
    .map(field=>trainingValueText(field.value,field.schema)).join('、');
  const cause=trigger.value+(argumentsText ? `（${argumentsText}）` : '');
  const actions=groups.filter(group=>group.label.startsWith('动作')).map(group=>group.value).join(' → ');
  return actions ? `${cause} → ${actions}` : cause;
}
// Only the saved definition and its current Card projection describe a rule.
// Alternatives in one step are not a sequence, and optional display summaries
// cannot replace an event, action parameter or condition from that definition.
function trainingRuleSentence(record,catalog) {
  const projected=trainingRecordProjection(record?.after && !record.definition ? {...record.after,stepSummaries:record.stepSummaries} : record,catalog);
  const definition=projected?.definition || {};
  const groups=trainingRuleView(projected,catalog);
  if(definition.graph)return `完整行为：${definition.graph.nodes.length} 个状态、${definition.graph.transitions.length} 条转换；内部转换按事件和条件继续。`;
  const cause='调用此行为时';
  const steps=trainingSteps(projected).map(step=>{
    const edges=(step.transition_ids || []).map(id=>catalog?.transitions?.find(edge=>edge.id===id)).filter(Boolean);
    const actions=[...new Set(edges.map(edge=>edge.action))];
    const group=groups[step.step_index+1];
    const defaults=step.defaults || {};
    const destinations=[...new Set(edges.map(edge=>edge.destination_label || catalog?.state_fields?.[edge.state_field]?.labels?.[edge.dst]).filter(Boolean))];
    const fallback=step.actionText || (step.label && !step.label.includes('→') && !/^第 \d+ 步$/.test(step.label) ? step.label : '') || '状态转移待同步';
    let action;
    const used=new Set();
    if(actions.includes('BLINK') || (!edges.length && /闪烁/.test(fallback))){
      action='count' in defaults ? defaults.count===0
        ? '持续闪烁'
        : `闪烁 ${trainingValueText(defaults.count)} 次` : '闪烁';
      used.add('count');
    }else if(destinations.length && step.goal_state){
      action=`切换到${destinations.join('或')}`;
    }else action=edges.length
      ? [...new Set(edges.map(edge=>catalog?.presentation?.actions?.[edge.action] || edge.label || edge.action).filter(Boolean))].join('或') || fallback
      : fallback;
    const params=Object.entries(defaults).filter(([key])=>!used.has(key)).map(([key,value])=>{
      const field=group?.fields?.find(item=>item.key===key);
      return `${field?.label || trainingParameterLabels[key] || key} ${trainingValueText(value,field?.schema)}`;
    });
    if(params.length)action+=`（${params.join('、')}）`;
    const conditionText=trainingConditionsText(step.conditions,catalog);
    if(conditionText)action=`满足${conditionText}时，${action}`;
    if(group?.goal)action+=`（${group.goal}）`;
    return action;
  });
  return `${cause}，${steps.join('，然后') || '状态转移待同步'}。`;
}
function trainingRuleChanges(before,after,catalog) {
  const flatten=record=>Object.fromEntries(trainingRuleView(trainingRecordProjection(record,catalog),catalog)
    .flatMap((group,index)=>[
      [`group:${index}`,{label:group.label,value:group.value}],
      ...(group.description ? [[`description:${index}`,{label:'情境',value:group.description}]] : []),
      ...(group.conditions ? [[`condition:${index}`,{label:'条件',value:group.conditions}]] : []),
      ...group.fields.map(field=>[field.path,{label:field.label,value:trainingValueText(field.value,field.schema)}])
    ]));
  const old=flatten(before), next=flatten(after);
  return [...new Set([...Object.keys(old),...Object.keys(next)])].flatMap(key=>
    old[key]?.value===next[key]?.value ? [] : [{key,label:(next[key] || old[key]).label,
      before:old[key]?.value ?? '无',after:next[key]?.value ?? '无'}]);
}
function trainingParameterPatch(record, catalog, values) {
  const patch = {steps:[]};
  for (const group of trainingRuleView(record,catalog)) for (const field of group.fields) {
    if (!field.editable || !(field.path in values)) continue;
    const raw=String(values[field.path]);
    const text=raw.trim();
    const schema=field.schema;
    let value;
    if(schema.enum){
      let legacy;
      try{legacy=JSON.parse(text);}catch(_){}
      const choices=schema.enum.filter(choice=>trainingValueText(choice,schema)===text || String(choice)===text || JSON.stringify(choice)===JSON.stringify(legacy));
      if(choices.length!==1)throw new Error(`${field.label}支持：${schema.enum.map(choice=>trainingValueText(choice,schema)).join('、')}`);
      value=choices[0];
    }else if(schema.type==='boolean'){
      if(['是','true'].includes(text))value=true;
      else if(['否','false'].includes(text))value=false;
      else throw new Error(`${field.label}请输入“是”或“否”`);
    }else if(['integer','number'].includes(schema.type)){
      value=text==='' ? NaN : Number(text);
    }else value=raw;
    if(typeof value==='number'){
      if(!Number.isFinite(value) || schema.type==='integer' && !Number.isInteger(value))throw new Error(`${field.label}请输入有效${schema.type==='integer'?'整数':'数字'}`);
      if(Number.isFinite(schema.minimum) && value<schema.minimum || Number.isFinite(schema.maximum) && value>schema.maximum)throw new Error(`${field.label}需在${schema.minimum ?? '不限'}至${schema.maximum ?? '不限'}之间`);
    }
    if(typeof value==='string'){
      const length=[...value].length;
      if(Number.isFinite(schema.minLength) && length<schema.minLength || Number.isFinite(schema.maxLength) && length>schema.maxLength)throw new Error(`${field.label}长度需在${schema.minLength ?? 0}至${schema.maxLength ?? '不限'}字之间`);
    }
    if (JSON.stringify(value) === JSON.stringify(field.value)) continue;
    if (field.path.startsWith('step:')) {
      const index=Number(field.path.split(':')[1]);
      let step=patch.steps.find(item=>item.step_index===index);
      if (!step) {step={step_index:index,params:{}};patch.steps.push(step);}
      step.params[field.key]=value;
    } else patch[field.path]=value;
  }
  return patch;
}
function trainingProposalOpen(proposal) {
  return !!proposal && !proposal.confirmed && !proposal.cancelled && !proposal.superseded
    && !proposal.superseded_by && !proposal.expired;
}
/* Attach each card to its originating request, including after reload. No rule
 * intent is inferred here: source text is used solely as a history anchor. */
function trainingTimeline(rows, proposals) {
  // Only the current authenticated proposal history owns rule cards. Clearing
  // training must not leave a stale, actionable card inside a cached transcript.
  const result = rows.filter(row => row.type !== 'rule');
  for (const proposal of proposals.filter(item => !['parameter_edit','visual_save'].includes(item.source_kind)).sort((a,b) => a.created_at - b.created_at)) {
    const sourceText = proposal.source_kind === 'visual_edit' ? null : proposal.source_text || proposal.after?.source_text;
    const id = `rule:${proposal.proposal_id}`;
    let anchor = proposal.source_run_id ? result.findIndex(row => row.type === 'user' && row.runId === proposal.source_run_id) : -1;
    if (anchor < 0 && sourceText) {
      for (let i = result.length - 1; i >= 0; i--) {
        if (result[i].type === 'user' && result[i].text === sourceText) { anchor = i; break; }
      }
    }
    if (anchor < 0 && sourceText) {
      result.push({id:`${id}:source`, type:'user', text:sourceText,
        requestId:id, runId:proposal.source_run_id});
      anchor = result.length - 1;
    }
    const owner = result[anchor];
    if (owner) {
      const request = owner.requestId;
      while (anchor + 1 < result.length && request != null
          && result[anchor + 1].requestId === request) anchor++;
    }
    const entry = {id, type:'rule', proposal, agent:proposal.unit_id,
      ...(owner ? {requestId:owner.requestId} : {})};
    result.splice(anchor < 0 ? result.length : anchor + 1, 0, entry);
  }
  return result;
}
function useTraining(unitId, {sessionId, canEdit = true} = {}) {
  const {useState, useEffect, useCallback, useRef} = React;
  const [snapshot, setSnapshot] = useState(null);
  const [allRecords, setAllRecords] = useState([]);
  const [catalogs,setCatalogs] = useState({});
  const [proposals, setProposals] = useState([]);
  const [error, setError] = useState('');
  const [readErrors, setReadErrors] = useState({});
  const [proposalErrors, setProposalErrors] = useState({});
  const [resetVersion, setResetVersion] = useState(0);
  const snapshotValue = useRef(null);
  const generation = useRef(0);
  const allUnits = useRef([]);
  const historyRequest = useRef(0);
  const snapshotRequest = useRef(0);
  const allRequest = useRef(0);
  const proposalRequests = useRef(new Map());
  const visualSave = useRef(null);
  const scope = `${sessionId || ''}:${unitId || ''}`;
  const activeScope = useRef(scope);
  if (activeScope.current !== scope) { activeScope.current = scope; generation.current++; }
  const current = token => token === generation.current && activeScope.current === scope;
  const load = useCallback(async () => {
    if (!unitId) return;
    const sequence = ++snapshotRequest.current;
    const token = generation.current;
    try {
      const data = await apiClient.request(`/api/devices/${encodeURIComponent(unitId)}/training`);
      if (!current(token) || sequence !== snapshotRequest.current) return;
      if(snapshotValue.current?.cursor!=null && data.cursor<snapshotValue.current.cursor)return;
      snapshotValue.current = data; setSnapshot(data);
      setCatalogs(previous=>({...previous,[unitId]:data.catalog}));
      setReadErrors(previous => ({...previous,snapshot:''})); return data;
    } catch (e) { if (current(token) && sequence === snapshotRequest.current) setReadErrors(previous => ({...previous,snapshot:apiErrorText(e, '编排与行为读取失败，请重试')})); }
  }, [unitId, sessionId]);
  const loadAll = useCallback(async agents => {
    if (agents) allUnits.current = agents.map(agent => typeof agent === 'string' ? agent : agent.unit_id);
    const sequence = ++allRequest.current;
    const token = generation.current;
    try {
      const data = await Promise.all(allUnits.current.map(uid => apiClient.request(`/api/devices/${encodeURIComponent(uid)}/training`)));
      if (current(token) && sequence === allRequest.current) {
        setAllRecords(data.flatMap(item => (item.behaviors || item.records || []).map(record => ({...record, unit_id:item.unit_id || record.unit_id}))));
        setCatalogs(previous=>({...previous,...Object.fromEntries(data.map((item,index)=>[item.unit_id || allUnits.current[index],item.catalog]))}));
        setReadErrors(previous => ({...previous,all:''}));
      }
    } catch (e) { if (current(token) && sequence === allRequest.current) setReadErrors(previous => ({...previous,all:apiErrorText(e, '编排与行为读取失败，请重试')})); }
  }, [unitId, sessionId]);
  const loadHistory = useCallback(async () => {
    if (!canEdit) return;
    const sequence = ++historyRequest.current;
    const token = generation.current;
    try {
      const data = await apiClient.request('/api/training/proposals' + (unitId ? `?unit_id=${encodeURIComponent(unitId)}` : ''));
      if (current(token) && sequence === historyRequest.current) {
        setProposals(data.proposals || []); setReadErrors(previous => ({...previous,history:''}));
      }
    } catch (e) { if (current(token) && sequence === historyRequest.current) setReadErrors(previous => ({...previous,history:apiErrorText(e, '对话中的编排建议暂时无法读取，请重试')})); }
  }, [unitId, sessionId, canEdit]);
  const getProposal = useCallback(async id => {
    if (!canEdit) return;
    const sequence = (proposalRequests.current.get(id) || 0) + 1;
    proposalRequests.current.set(id, sequence);
    const token = generation.current;
    try {
      const data = await apiClient.request(`/api/training/proposals/${encodeURIComponent(id)}`);
      if (!current(token) || sequence !== proposalRequests.current.get(id) || unitId && data.unit_id !== unitId) return;
      if (['parameter_edit','visual_save'].includes(data.source_kind)) return;
      setProposals(previous => [...previous.filter(p => p.proposal_id !== id),data]);
      setProposalErrors(previous => ({...previous,[id]:''}));
      return data;
    } catch (e) {
      if (current(token)) setProposalErrors(previous => ({...previous,[id]:apiErrorText(e, '这次修改暂时无法读取，请稍后重试')}));
    }
  }, [unitId, sessionId, canEdit]);
  useEffect(() => {
    setSnapshot(null); setAllRecords([]); setCatalogs({}); setProposals([]); setError(''); setReadErrors({}); setProposalErrors({});
    snapshotValue.current = null;
    load(); loadHistory();
    return () => { generation.current++; };
  }, [load, loadHistory]);
  useEffect(() => {
    const refresh = () => { load(); loadHistory(); if (allUnits.current.length) loadAll(); };
    const reconnected = refresh;
    const onEvent = event => {
      const item = event.detail?.payload || event.detail || {};
      if (!item.type?.startsWith('training.') || unitId && item.unit_id && item.unit_id !== unitId) return;
      if (item.type === 'training.reset') {
        generation.current++;
        snapshotRequest.current++; allRequest.current++; historyRequest.current++;
        proposalRequests.current.clear();
        setSnapshot(null); setProposals([]); setProposalErrors({}); setError('');
        snapshotValue.current = null;
        setAllRecords(previous => item.unit_id ? previous.filter(record => record.unit_id !== item.unit_id) : []);
        setResetVersion(previous => previous + 1);
      }
      if (item.proposal_id) getProposal(item.proposal_id);
      refresh();
    };
    apiClient.addEventListener('server-event', onEvent);
    apiClient.addEventListener('events-open', reconnected);
    apiClient.addEventListener('devices-synced', load);
    return () => { apiClient.removeEventListener('server-event', onEvent); apiClient.removeEventListener('events-open', reconnected);
      apiClient.removeEventListener('devices-synced', load); };
  }, [load, loadAll, loadHistory, getProposal, unitId]);
  const proposal = [...proposals].sort((a,b) => (b.created_at || 0) - (a.created_at || 0)).find(trainingProposalOpen) || null;
  const invalidateReads = () => { snapshotRequest.current++; allRequest.current++; historyRequest.current++; };
  const applyReceipt=(receipt,unit)=>{
    const replacements=new Set(receipt.behaviors.map(item=>item.teaching_id));
    const policies=new Set(receipt.policies.map(item=>item.policy_id));
    const apply=previous=>{
      if(!previous || previous.unit_id!==unit)return previous;
      const next=trainingSnapshotRecords(previous,records=>[...records.filter(item=>!replacements.has(item.teaching_id)),...receipt.behaviors]);
      return {...next,policies:[...(next.policies || []).filter(item=>!policies.has(item.policy_id)),...receipt.policies]};
    };
    snapshotValue.current=apply(snapshotValue.current);setSnapshot(apply);
    setAllRecords(previous=>[...previous.filter(item=>item.unit_id!==unit || !replacements.has(item.teaching_id)),...receipt.behaviors]);
  };
  const receiptGeneration=generation.current;
  const acceptReceipt=receipt=>{
    if(!current(receiptGeneration))return false;
    if(receipt?.saved!==true || receipt.executed!==false)return false;
    const behaviors=[...(receipt.behaviors || []),...(receipt.behavior?[receipt.behavior]:[]),
      ...(receipt.removed_behavior?[receipt.removed_behavior]:[])];
    const policies=[...(receipt.removed_policies || []),...(receipt.policies || [])];
    if([...behaviors,...policies].some(row=>row.unit_id!==unitId || !Number.isInteger(row.revision)))return false;
    if(snapshotValue.current?.cursor!=null && receipt.cursor<snapshotValue.current.cursor)return false;
    const records=snapshotValue.current?.behaviors || snapshotValue.current?.records || [];
    const currentPolicies=snapshotValue.current?.policies || [];
    invalidateReads();
    applyReceipt({behaviors:behaviors.filter(row=>(records.find(item=>item.teaching_id===row.teaching_id)?.revision || 0)<=row.revision),
      policies:policies.filter(row=>(currentPolicies.find(item=>item.policy_id===row.policy_id)?.revision || 0)<=row.revision)},unitId);
    if(Number.isInteger(receipt.cursor)){
      const advance=previous=>previous?{...previous,cursor:receipt.cursor}:previous;
      snapshotValue.current=advance(snapshotValue.current);setSnapshot(advance);
    }
    return true;
  };
  const act = async (selected, action) => {
    const target = selected || proposal;
    if (!target || !trainingProposalOpen(target)) return false;
    invalidateReads();
    proposalRequests.current.set(target.proposal_id,(proposalRequests.current.get(target.proposal_id) || 0) + 1);
    const token = generation.current;
    try {
      const result=await apiClient.request(`/api/training/proposals/${encodeURIComponent(target.proposal_id)}/${action}`, {
        method:'POST', ...(action === 'confirm' ? {body:{expected_revision:target.expected_revision,capability_hash:target.capability_hash}} : {}),
      });
      if (!current(token)) return false;
      // A successful write owns its feedback even if a following read fails.
      if(action==='confirm' && !trainingBundleReceipt(target,result))
        throw new Error('尚未取得完整编排保存回执，请重新读取后确认');
      if(action==='confirm')applyReceipt(result,target.unit_id);
      setProposals(previous=>previous.map(item=>item.proposal_id!==target.proposal_id ? item : {
        ...item,...(action==='confirm' ? {confirmed:true,behaviors:(item.behaviors || []).map(change=>({...change,
          after:result.behaviors.find(record=>record.teaching_id===(change.after || change.before)?.teaching_id) || change.after})),
          policies:(item.policies || []).map(change=>({...change,
            after:result.policies.find(policy=>policy.policy_id===(change.after || change.before)?.policy_id) || change.after})),
          boards:(item.boards || []).map(change=>({...change,
            after:result.boards?.find(board=>board.board_id===(change.after || change.before)?.board_id) || change.after}))} : {cancelled:true}),
      }));
      setProposalErrors(previous=>({...previous,[target.proposal_id]:''}));
      await getProposal(target.proposal_id); await loadHistory(); await load();
      if (allUnits.current.length) await loadAll();
      return true;
    } catch (e) {
      if (current(token)) setProposalErrors(previous => ({...previous,[target.proposal_id]:e.status === 409
        ? '编排内容已经变化，请继续在对话中说明新的要求。' : apiErrorText(e, '这次修改没有保存，请稍后重试')}));
      return false;
    }
  };
  const remove = async record => {
    if (!canEdit) throw new Error('需要管理员操作');
    invalidateReads();
    const token = generation.current;
    try {
      const uid=record.unit_id || unitId;
      const data=await apiClient.request(`/api/devices/${encodeURIComponent(uid)}/training`);
      if (!current(token)) return false;
      const removed=await apiClient.request(`/api/training/${encodeURIComponent(record.teaching_id)}`, {
        method:'DELETE',body:{expected_revision:record.revision,capability_hash:data.catalog.hash}});
      if (!current(token)) return true;
      if(removed?.teaching_id!==record.teaching_id || removed.desired_status!=='removed'
          || !Number.isInteger(removed.revision) || removed.revision<=record.revision)
        throw new Error('尚未取得行为删除回执，请重新读取后确认');
      // The DELETE receipt owns the view immediately. An earlier read must not
      // resurrect this version while the audit/history refresh is still slow.
      invalidateReads();
      const apply=previous=>trainingSnapshotRecords(previous,records=>records.map(item=>
        item.teaching_id===removed.teaching_id ? removed : item));
      snapshotValue.current=apply(snapshotValue.current);
      setSnapshot(apply);
      setAllRecords(previous=>previous.map(item=>item.teaching_id===removed.teaching_id ? removed : item));
      setError('');
      void load();void loadHistory();if(allUnits.current.length)void loadAll();
      return true;
    } catch (e) {
      const reason=e.status===409 ? '行为已变化，请重新载入后再删除' : apiErrorText(e,'未确认删除结果，请重新读取后重试');
      throw new Error(reason);
    }
  };
  const saveParameters = async (record, patch) => {
    if (!canEdit) throw new Error('需要管理员操作');
    const token=generation.current;
    invalidateReads();
    let saved;
    try {
      saved=await apiClient.request(`/api/training/${encodeURIComponent(record.teaching_id)}/parameters`,{
        method:'PATCH',body:{expected_revision:record.revision,capability_hash:record.capability_hash,...patch}});
    } catch (error) {
      const code=error.data?.detail?.code;
      if (error.status===409) {
        await load(); if (allUnits.current.length) await loadAll();
        throw new Error(code==='capability_changed' ? '设备能力已变化，请重新确认内容' : '内容已更新，请重新载入后再修改');
      }
      const reason={parameter_not_editable:'当前行为不支持修改此参数',invalid_parameter_value:'动作参数不符合设备能力要求，请检查后重试',
        teaching_removed:'此行为已删除，请重新打开行为'}[code];
      if (reason) throw new Error(reason);
      if (error.status===422) throw new Error('动作参数格式不正确，请检查文本长度和取值后重试');
      throw new Error(apiErrorText(error,'参数未保存，请检查取值后重试'));
    }
    if (!current(token)) return saved;
    const apply=previous=>trainingSnapshotRecords(previous,records=>records.map(item=>item.teaching_id===saved.teaching_id ? saved : item));
    snapshotValue.current=apply(snapshotValue.current);setSnapshot(apply);
    setAllRecords(previous=>previous.map(item=>item.teaching_id===saved.teaching_id ? saved : item));
    await load(); if (allUnits.current.length) await loadAll();
    return saved;
  };
  const saveDraft = async draft => {
    if (!canEdit) throw new Error('需要管理员操作');
    if(draft?.workspace_kind==='base')throw new Error('基础状态机由设备声明，请在独立行为中保存编排。');
    const catalog = snapshotValue.current?.catalog;
    if (!catalog?.hash) throw new Error('设备能力尚未读取，请稍后重试');
    if(draft?.definition?.graph){
      const issues=BehaviorDraft.definitionIssues(draft.definition,catalog);
      if(issues.length)throw new Error(issues.join('；'));
    }else if(!trainingDefinitionSteps(draft?.definition).length)throw new Error('请先连接行为的状态与动作');
    const token = generation.current;
    // Save is the user's confirmation of this exact complete visual definition.
    const pending = proposals.find(item => item.proposal_id === draft.proposal_id && trainingProposalOpen(item));
    if(pending) {
      invalidateReads();
      const request=pending.request;
      const change=pending.behaviors?.find(item=>(item.after || item.before)?.teaching_id===draft.teaching_id);
      if(!request || !change)throw new Error('请重新读取完整编排建议后再保存行为。');
      const body={...request,supersedes_proposal_id:pending.proposal_id,
        behaviors:request.behaviors.map(item=>item.key===change.key?{...item,
          name:draft.name?.trim() || '新的行为',definition:BehaviorDraft.authorDefinition(draft.definition),
          ...(draft.definition?.graph?{entry_settings:trainingEntrySettings(snapshotValue.current,draft.teaching_id),
            ...(typeof draft.response_enabled==='boolean'?{response_enabled:draft.response_enabled}:{})}:{}),
          layout:draft.layout || null}:item)};
      const editingTrigger=!draft.definition?.graph && Object.hasOwn(draft,'response_trigger');
      let linkedPolicy=-1;
      if(editingTrigger) {
        if(draft.response_policy) {
          linkedPolicy=(pending.policies || []).findIndex(item=>(item.after || item.before)?.policy_id===draft.response_policy.policy_id);
          if(linkedPolicy<0)throw new Error('关联自动响应设置已变化，请重新读取完整编排建议');
        } else {
          const related=request.policies.map((item,index)=>({item,index})).filter(({item})=>item.operation!=='remove'
            && item.definition?.mode==='fixed' && item.definition.candidates?.length===1
            && item.definition.candidates[0].behavior_key===change.key);
          if(related.length===1)linkedPolicy=related[0].index;
        }
        body.policies=[...request.policies];
        if(linkedPolicy>=0) {
          const policy=request.policies[linkedPolicy];
          if(!draft.response_trigger) {
            // A superseding bundle must retain all newly allocated members.
            // Never silently retain an event after the user selected manual.
            if(policy.operation==='create')throw new Error('这份编排建议包含新建自动响应设置，不能在原草案中移除；请取消原建议后创建手动行为');
            body.policies[linkedPolicy]={operation:'remove',policy_id:policy.policy_id,
              expected_revision:policy.expected_revision};
          } else {
            if(policy.operation==='remove')throw new Error('关联自动响应设置正在删除，请重新读取完整编排建议');
            body.policies[linkedPolicy]={...policy,definition:{...policy.definition,trigger:draft.response_trigger}};
          }
        } else if(draft.response_trigger) {
          linkedPolicy=body.policies.length;
          body.policies.push({operation:'create',expected_revision:0,name:('事件响应：'+(draft.name?.trim() || '新的行为')).slice(0,120),
            desired_status:'enabled',definition:{trigger:draft.response_trigger,mode:'fixed',instructions:'',
              candidates:[{behavior_key:change.key,conditions:[],situation:''}]}});
        }
      }
      const signature=JSON.stringify(['bundle',scope,body]);
      if(visualSave.current?.signature!==signature)visualSave.current={signature,proposal:null};
      const attempt=visualSave.current;
      if(!attempt.proposal) {
        try {
          attempt.proposal=await apiClient.request('/api/training/proposals',{method:'POST',body:{...body,
            user_text:'通过状态机画布修改行为：'+(draft.name?.trim() || '新的行为')}});
        } catch(error) {
          // A lost proposal response can still have superseded the original.
          // Recover that exact descendant instead of creating another bundle.
          const original=await apiClient.request(`/api/training/proposals/${encodeURIComponent(pending.proposal_id)}`);
          const descendant=original.superseded_by && await apiClient.request(`/api/training/proposals/${encodeURIComponent(original.superseded_by)}`);
          if(!descendant || !trainingRequestMatches(descendant.request,body))throw error;
          attempt.proposal=descendant;
        }
      }
      const proposal=attempt.proposal;
      const receipt=await apiClient.request(`/api/training/proposals/${encodeURIComponent(proposal.proposal_id)}/confirm`,{
        method:'POST',body:{expected_revision:0,capability_hash:catalog.hash}});
      if(!trainingBundleReceipt(proposal,receipt))
        throw new Error('尚未取得完整编排保存回执，请重新读取后确认');
      const saved=receipt.behaviors.find(item=>item.teaching_id===(proposal.behaviors.find(item=>item.key===change.key)?.after?.teaching_id));
      if(!saved)throw new Error('尚未取得行为保存回执，请重新读取后确认');
      if(current(token)){
        applyReceipt(receipt,pending.unit_id);
        setProposals(previous=>previous.map(item=>item.proposal_id===pending.proposal_id?{...item,superseded:true,superseded_by:proposal.proposal_id}:item));
        void load();void loadHistory();
      }
      if(!editingTrigger)return saved;
      const savedPolicy=linkedPolicy>=0 ? receipt.policies.find(item=>item.policy_id===
        (proposal.policies[linkedPolicy].after || proposal.policies[linkedPolicy].before)?.policy_id) : null;
      return {...saved,response_trigger:draft.response_trigger || null,
        response_policy:savedPolicy && savedPolicy.desired_status!=='removed'
          ? {policy_id:savedPolicy.policy_id,revision:savedPolicy.revision}:null};
    }
    const updating = !!draft.teaching_id && draft.expected_revision > 0;
    if(!draft.definition?.graph && (draft.response_trigger || draft.response_policy)) {
      // The base canvas edits one event/action relationship. Keep the event
      // outside the authored behavior and confirm both objects atomically.
      const linked=draft.response_policy,trigger=draft.response_trigger || null;
      if(linked && (!linked.policy_id || !Number.isInteger(linked.revision) || linked.revision<1))
        throw new Error('关联自动响应设置版本缺失，请重新读取后保存');
      const name=draft.name?.trim() || '新的行为',key='canvas_behavior';
      const body={unit_id:unitId,capability_hash:catalog.hash,supersedes_proposal_id:null,
        behaviors:[{key,operation:updating?'update':'create',teaching_id:updating?draft.teaching_id:null,
          expected_revision:updating?draft.expected_revision:0,name,effect_text:null,
          definition:BehaviorDraft.authorDefinition(draft.definition),layout:draft.layout || null}],
        policies:[trigger ? {operation:linked?'update':'create',policy_id:linked?.policy_id || null,
          expected_revision:linked?.revision || 0,name:('事件响应：'+name).slice(0,120),desired_status:'enabled',
          definition:{trigger,mode:'fixed',instructions:'',candidates:[{behavior_key:key,
            teaching_id:null,revision:null,conditions:[],situation:''}]}}
          : {operation:'remove',policy_id:linked.policy_id,expected_revision:linked.revision}]};
      const signature=JSON.stringify(['canvas_response',scope,body]);
      if(visualSave.current?.signature!==signature)visualSave.current={signature,proposal:null,started:false,baseline:null};
      const attempt=visualSave.current,sourceText='通过基础状态机保存：'+name;
      const recover=async()=>{
        const history=await apiClient.request(`/api/training/proposals?unit_id=${encodeURIComponent(unitId)}`);
        const found=(history.proposals || []).filter(item=>!attempt.baseline.has(item.proposal_id)
          && item.unit_id===unitId && item.source_text===sourceText && trainingRequestMatches(item.request,body));
        if(found.length!==1)throw new Error('编排建议创建结果尚未确认，请重新读取后重试');
        attempt.proposal=found[0];
      };
      invalidateReads();
      if(!attempt.proposal) {
        if(attempt.started)await recover();
        else {
          const history=await apiClient.request(`/api/training/proposals?unit_id=${encodeURIComponent(unitId)}`);
          attempt.baseline=new Set((history.proposals || []).map(item=>item.proposal_id));
          attempt.started=true;
          try {
            attempt.proposal=await apiClient.request('/api/training/proposals',{
              method:'POST',body:{...body,user_text:sourceText}});
          } catch(error) {
            if(error.status && error.status<500){attempt.started=false;throw error;}
            await recover();
          }
        }
      }
      const proposal=attempt.proposal;
      const receipt=await apiClient.request(`/api/training/proposals/${encodeURIComponent(proposal.proposal_id)}/confirm`,{
        method:'POST',body:{expected_revision:0,capability_hash:catalog.hash}});
      if(!trainingBundleReceipt(proposal,receipt))
        throw new Error('尚未取得完整编排保存回执，请重新读取后确认');
      const identity=proposal.behaviors.find(item=>item.key===key)?.after?.teaching_id;
      const saved=receipt.behaviors.find(item=>item.teaching_id===identity);
      const savedPolicy=receipt.policies.find(item=>item.policy_id===(proposal.policies[0].after || proposal.policies[0].before)?.policy_id);
      if(!saved || !savedPolicy)throw new Error('尚未取得行为与自动响应设置保存回执，请重新读取后确认');
      if(current(token)){
        applyReceipt(receipt,unitId);setError('');
        setProposals(previous=>[...previous.filter(item=>item.proposal_id!==proposal.proposal_id),{...proposal,confirmed:true}]);
        void load();void loadHistory();
      }
      return {...saved,response_trigger:trigger,response_policy:savedPolicy.desired_status==='removed'?null:
        {policy_id:savedPolicy.policy_id,revision:savedPolicy.revision}};
    }
    const body = {unit_id:unitId, operation:updating ? 'update' : 'create',
      name:draft.name?.trim() || '新的行为', definition:BehaviorDraft.authorDefinition(draft.definition),
      expected_revision:updating ? draft.expected_revision : 0,
      capability_hash:catalog.hash,
      ...(draft.definition?.graph?{entry_settings:trainingEntrySettings(snapshotValue.current,draft.teaching_id),
        ...(typeof draft.response_enabled==='boolean'?{response_enabled:draft.response_enabled}:{})}:{}),
      ...(draft.layout ? {layout:draft.layout} : {}),
      ...(updating ? {teaching_id:draft.teaching_id} : {})};
    const signature=JSON.stringify([scope,body]);
    if(visualSave.current?.signature!==signature)visualSave.current={signature,id:'save_'+crypto.randomUUID().replaceAll('-','')};
    invalidateReads();
    let saved;
    try {
      saved = await apiClient.request('/api/training/board/save', {method:'POST', body:{...body,save_id:visualSave.current.id}});
    } catch (error) {
      const code = error.data?.detail?.code;
      if (error.status === 409) {
        void load();
        throw new Error(code === 'capability_changed' ? '设备能力已变化，草案已保留，请重新读取能力后确认'
          : '行为已有新版本，草案已保留，请重新载入后修改');
      }
      if (error.status === 422) throw new Error('编排尚不符合设备能力，请检查事件、动作顺序与参数');
      throw new Error(apiErrorText(error, '保存失败，请重试'));
    }
    if (!current(token)) return saved;
    if (!saved?.teaching_id || saved.unit_id!==unitId || !Number.isInteger(saved.revision)
        || saved.revision!==body.expected_revision+1)throw new Error('尚未取得保存回执，请重试');
    invalidateReads();
    const apply=previous=>trainingSnapshotRecords(previous,records=>[...records.filter(item=>item.teaching_id!==saved.teaching_id),saved]);
    snapshotValue.current=apply(snapshotValue.current);setSnapshot(apply);
    setAllRecords(previous=>[...previous.filter(item=>item.teaching_id!==saved.teaching_id),saved]);
    setProposals(previous=>previous.map(item=>item.proposal_id===draft.proposal_id?{...item,superseded:true}:item));
    setError('');
    void load();void loadHistory();
    return saved;
  };
  return {catalog:snapshot?.catalog, records:trainingCanvasRecords(snapshot), policies:snapshot?.policies || [], allRecords,
    catalogs,saveParameters,saveDraft,acceptReceipt,
    proposals, proposal, proposalErrors,
    load, loadAll, loadHistory, resetVersion, confirm:selected => act(selected,'confirm'), cancel:selected => act(selected,'cancel'), remove, error:error || Object.values(readErrors).find(Boolean) || ''};
}
Object.assign(window, {useTraining,useSessionTranscript,trainingRuleText,trainingSteps,trainingTransitionIds,
  trainingRuleView,trainingValueText,trainingFieldInputValue,trainingParameterPatch,trainingRuleHeading,trainingRuleSentence,trainingRuleChanges,trainingTransitionView,
  trainingPreviousRecord,trainingRecordProjection,trainingNeedsConfirmation,
  trainingSharedEventText,trainingConditionsText,
  trainingProposalBehavior,trainingBundleReceipt,trainingProposalOpen,trainingTimeline,trainingEntrySettings,trainingCanvasRecords});
