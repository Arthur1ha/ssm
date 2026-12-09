/* Statechart projections preserve saved resource identities; editing never executes. */
const Statechart = (() => {
  function branchLabel(candidate,catalog,mode) {
    if(mode==='fixed')return '固定执行';
    const conditions=candidate?.conditions || [];
    if(conditions.length){
      const condition=conditions[0],field=catalog?.state_fields?.[condition.field];
      const values=condition.op==='in'?condition.value:[condition.value];
      const labels=(Array.isArray(values)?values:[values]).map(value=>field?.labels?.[value]
        || (typeof value==='boolean'?(value?'是':'否'):String(value)));
      return `${field?.label || condition.field}：${labels.join(' / ')}${conditions.length>1?'…':''}`;
    }
    const text=candidate?.situation?.trim();
    return text || (mode==='conditions'?'不限条件':'未填适用情境');
  }
  function completionFor(item,graph) {
    const target=item?.completionTarget || item?.target;
    const terminal=!!graph?.terminals?.includes(target);
    if(item?.behavior?.completion==='finish')return {kind:'response',terminal,waiting:false,label:'结束本次响应'};
    if((!item?.behavior && item?.completion==='finish') || terminal)
      return {kind:'behavior',terminal,waiting:false,label:'结束当前流程'};
    const outgoing=(graph?.edges || graph?.transitions || []).filter(edge=>edge.source===target);
    const waiting=outgoing.length>0 && !outgoing.some(edge=>!(edge.definition?edge.definition.trigger:edge.trigger));
    return {kind:'continue',terminal:false,waiting,unconnected:!outgoing.length,
      label:!outgoing.length?'尚未连接后续步骤':waiting?'等待下一事件':'继续后续动作'};
  }
  function setCompletion(graph,id,finish) {
    const next=JSON.parse(JSON.stringify(graph));
    const edge=(next.edges || next.transitions || []).find(item=>item.id===id);
    if(!edge)return next;
    if(edge.behavior)edge.behavior.completion=finish?'finish':'return';
    else edge.completion=finish?'finish':'continue';
    return next;
  }
  function baseControlSave(payload,{board=null,record=null,policies=[]}={}) {
    const B=BehaviorDraft,graph=payload.definition?.graph;
    if(!graph?.nodes?.length || !graph.transitions?.length)throw new Error('请保留这条转换的完整编排。');
    if((board?.revision || 0)!==payload.board_revision || (record?.revision || 0)!==payload.expected_revision
      || (board?.board_id || null)!==(payload.board_id || null)
      || (record?.teaching_id || null)!==(payload.teaching_id || null))throw new Error('这条转换已有新版本，请重新打开后编辑。');
    const allowed=new Set([graph.entry,...(graph.entries || [])]),groups=new Map();
    const add=(source,trigger)=>{
      if(!trigger || trigger.event_id==='user.request' || !allowed.has(source))return;
      const key=B.decisionKey(source,trigger);if(groups.has(key))return;
      const prior=policies.find(policy=>B.decisionKey('',policy.definition.trigger)===B.decisionKey('',trigger));
      groups.set(key,{policy_id:prior?.policy_id || null,expected_revision:prior?.revision || 0,
        name:payload.name,trigger:B.copy(trigger),entry_node:source,desired_status:prior?.desired_status || 'enabled'});
    };
    for(const edge of graph.transitions)add(edge.source,edge.trigger);
    if(payload.external_trigger)add(graph.entry,payload.external_trigger);
    const entries=[...groups.values()],kept=new Set(entries.map(entry=>entry.policy_id).filter(Boolean));
    return {board:{...(board || {revision:0,layout:{positions:{}}}),name:payload.name,
        source_transition_id:payload.source_transition_id,policy_ids:[...kept]},
      options:{behavior:{teaching_id:record?.teaching_id || null,expected_revision:payload.expected_revision,
        name:payload.name,definition:B.authorDefinition(payload.definition),layout:B.copy(payload.layout || {nodes:[],edges:[]})},
        entries,policyRemovals:policies.filter(policy=>!kept.has(policy.policy_id))
          .map(policy=>({policy_id:policy.policy_id,expected_revision:policy.revision}))}};
  }
  function statechartProjection(board,policies,records,catalog) {
    const nodes=[],transitions=[],decisions=[],entries=[],terminals=[],bindings=[],issues=[];
    const layouts=[];
    const stateLabel=(field,value)=>catalog?.state_fields?.[field]?.labels?.[value] || value;
    const ends=(record,entryNode)=>{
      const definition=record?.definition;
      if(definition?.graph){
        const graph=definition.graph,entry=graph.nodes.find(node=>node.id===(entryNode || graph.entry));
        return {sources:entry?[entry]:[],targets:graph.terminals.map(id=>graph.nodes.find(node=>node.id===id)).filter(Boolean)};
      }
      const steps=definition?.steps || [],first=(steps[0]?.transition_ids || []).map(id=>catalog?.transitions?.find(edge=>edge.id===id)).filter(Boolean);
      const last=catalog?.transitions?.find(edge=>steps[steps.length-1]?.transition_ids?.includes(edge.id));
      return {sources:[...new Map(first.map(edge=>[edge.state_field+':'+edge.src,{field:edge.state_field,value:edge.src}])).values()],
        targets:last?[{field:last.state_field,value:last.completion_state || last.dst}]:[]};
    };
    policies.forEach((policy,policyIndex)=>{
      const sources=new Map();
      for(const [candidateIndex,candidate] of policy.definition.candidates.entries()){
        const record=records.find(record=>record.teaching_id===candidate.teaching_id),boundary=ends(record,candidate.entry_node);
        if(record?.definition?.graph){
          const graph=record.definition.graph;
          if(candidate.entry_node && candidate.entry_node!==graph.entry)issues.push(`“${record.name}”从非默认入口启动，当前引用调用不能无损保留该入口；原配置保持运行，暂不覆盖保存。`);
        }
        if(!record || !boundary.sources.length || !boundary.targets.length){issues.push(`“${record?.name || policy.name}”的入口或完成状态尚未完整，需检查引用。`);continue;}
        const targets=[...new Map(boundary.targets.map(node=>[node.field+':'+node.value,node])).values()];
        if(targets.length!==1){issues.push(`“${record.name}”有不同完成姿态，当前子行为接口需要明确出口。`);continue;}
        for(const [sourceIndex,source] of boundary.sources.entries()){
          const key=source.field+':'+source.value;
          if(!sources.has(key)){
            const id=`entry_${policyIndex}_${sources.size}`;
            sources.set(key,id);nodes.push({id,field:source.field,value:source.value});entries.push(id);
            layouts.push({id,field:source.field,value:source.value,x:130,y:150+policyIndex*330+sources.size*110});
            bindings.push({policy_id:bindings.some(item=>item.policy_id===policy.policy_id)?null:policy.policy_id,
              expected_revision:bindings.some(item=>item.policy_id===policy.policy_id)?0:policy.revision,
              name:policy.name,trigger:copyPolicyTrigger(policy.definition.trigger),entry_node:id,desired_status:policy.desired_status});
          }
          const sourceId=sources.get(key),target=targets[0],targetId=`end_${policyIndex}_${candidateIndex}_${sourceIndex}`;
          nodes.push({id:targetId,field:target.field,value:target.value});terminals.push(targetId);
          layouts.push({id:targetId,field:target.field,value:target.value,x:760,y:150+policyIndex*330+candidateIndex*150+sourceIndex*110});
          const edge={id:`transition_${policyIndex}_${candidateIndex}_${sourceIndex}`,source:sourceId,target:targetId,
            trigger:policy.definition.trigger.event_id==='system.timer'?null:copyPolicyTrigger(policy.definition.trigger),
            conditions:JSON.parse(JSON.stringify(candidate.conditions || [])),situation:candidate.situation || '',steps:[],
            behavior:{teaching_id:record.teaching_id,completion:'finish'}};
          transitions.push(edge);
        }
      }
      for(const id of sources.values()){
        const trigger=policy.definition.trigger.event_id==='system.timer'?null:copyPolicyTrigger(policy.definition.trigger);
        if(policy.definition.mode!=='fixed')decisions.push({source:id,trigger,mode:policy.definition.mode,instructions:policy.definition.instructions || ''});
      }
    });
    const graph={entry:entries[0] || '',entries:entries.slice(1),terminals,nodes,transitions,...(decisions.length?{decisions}:{})};
    return {record:{name:board.name,definition:{steps:[],graph,origins:['user_delegated','agent_autonomous']},layout:{nodes:layouts,edges:[]},external_entries:bindings},entries:bindings,issues};
  }
  const copyPolicyTrigger=trigger=>JSON.parse(JSON.stringify(trigger));
  return {branchLabel,completionFor,setCompletion,baseControlSave,statechartProjection};
})();
window.Statechart=Statechart;
