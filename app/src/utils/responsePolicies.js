/* Response editing is a projection. Only the server admits events and actions. */
const ResponsePolicies = (() => {
  const copy = value => JSON.parse(JSON.stringify(value));
  const modes = {fixed:'固定响应',conditions:'按条件响应',agent:'智能决定'};
  const pure = record => record?.desired_status === 'enabled' && record.definition?.reusable === true
    && !record.definition.trigger && !record.definition.emotion && !record.definition.situation
    && record.definition.origins?.includes('agent_autonomous');
  const candidate = record => ({teaching_id:record.teaching_id,revision:record.revision,conditions:[],situation:''});
  const fresh = event => ({policy_id:null,revision:0,name:'新的事件响应',desired_status:'enabled',
    definition:{trigger:event ? {event_id:event.id,where:BehaviorDraft.eventDefaults(event)} : {event_id:'',where:{}},
      mode:'fixed',candidates:[],instructions:''}});
  const draft = policy => copy({policy_id:policy.policy_id,revision:policy.revision,name:policy.name,
    desired_status:policy.desired_status,definition:policy.definition});
  const actionText = (record,catalog) => {
    const definition=record?.definition;
    if(definition?.graph) {
      const graph=definition.graph;
      return `完整行为 · ${graph.nodes.length} 个状态 · ${graph.transitions.length} 条转换 · ${graph.terminals?.length?'到结束状态后完成':'持续运行直到停止'}`;
    }
    if(typeof trainingRuleSentence==='function')return trainingRuleSentence(record,catalog).replace(/^调用此行为时，/,'').replace(/。$/,'');
    return (definition?.steps || []).map(step => {
    const edge=catalog?.transitions?.find(item=>step.transition_ids.includes(item.id));
    return edge ? catalog?.presentation?.actions?.[edge.action] || edge.destination_label || edge.action : '能力待同步';
    }).join(' → ');
  };
  const errors = {
    revision_conflict:'策略已有新版本，修改已保留，请重新载入后编辑。',
    capability_changed:'设备能力已变化，修改已保留，请重新载入后检查。',
    response_policy_conflict:'同一事件已有启用的响应策略，请调整事件条件或停用原策略。',
    candidate_unavailable:'候选行为当前不可引用，请检查行为是否已保存并启用。',
    candidate_revision_changed:'行为内容已更新，请重新读取后保存。',
    candidate_requires_pure_behavior:'请先把候选保存为可复用行为，再添加到策略。',
    invalid_response_policy:'策略尚不完整，请检查事件、候选行为和选择条件。',
  };
  const reasons={
    state_unknown:'设备当前状态尚未确认，请等待新鲜状态后重试。',
    response_no_available_behavior:'当前没有满足执行条件的候选行为。',
    awaiting_load:'行为尚未由设备加载，请等待加载后重试。',
    source_state_unavailable:'设备当前状态不支持此行为的第一步。',
    step_parent_state_unavailable:'设备当前活动状态不支持这个行为。',
    condition_unknown:'条件所需的当前事实尚未确认。',
    condition_unsatisfied:'当前事实不满足此行为的条件。',
    response_condition_unknown:'有条件所需的事实尚未确认，本次不启动行为。',
    response_conditions_ambiguous:'多个候选同时满足条件，请调整条件以明确选择。',
    response_no_condition_matched:'当前没有候选满足设定条件。',
    response_judgment_unavailable:'暂时无法完成智能判断，请稍后重试。',
    response_judgment_timeout:'智能判断超时，请稍后重试。',
    response_fixed:'按固定响应选择此行为。',
    response_condition_matched:'只有此行为满足设定条件。',
    response_selection_not_a_candidate:'本次判断没有返回有效候选，请重试。',
    response_role_unavailable:'设备暂时无法完成选择测试。',
    ...errors,
  };
  const reasonText=value=>{
    const text=typeof value==='string'?value:value?.code || '';
    return reasons[text] || (/^[a-z0-9_:. -]+$/i.test(text)?'当前条件尚未确认，请检查设备状态与候选行为。':text);
  };
  const errorText = (error,fallback) => errors[error?.data?.detail?.code] || apiErrorText(error,fallback);
  return {copy,modes,pure,candidate,fresh,draft,actionText,errorText,reasonText};
})();
window.ResponsePolicies=ResponsePolicies;
