function TrainingEventChain({view}) {
  const paths = view.paths?.length ? view.paths : [{source:view.source,target:view.target,stepIndex:0}];
  const steps = [...new Set(paths.map(path => path.stepIndex ?? 0))].sort((a,b) => a-b);
  if (steps.length > 1) return <div className="training-event-chain training-event-chain--ordered" aria-label="动作执行顺序">
    <span className="training-event-chain__trigger">{view.eventText}</span>
    {steps.map((stepIndex,index)=>{
      const alternatives=paths.filter(path=>path.stepIndex===stepIndex);
      const actions=[...new Set(alternatives.map(path=>path.actionText || path.target))];
      return <React.Fragment key={stepIndex}>
        <span className="training-event-chain__connector"><span aria-hidden="true">↓</span>{index ? '完成后' : '触发一次'}</span>
        <span className="training-event-chain__action" title={alternatives.map(path=>`${path.source} → ${path.target}`).join('；')}>
          <span className="training-event-chain__number">{index+1}</span>{actions.join(' / ')}
        </span>
      </React.Fragment>;
    })}
  </div>;
  return <div className="training-event-chain" aria-label="状态转移">
    {steps.map(stepIndex => {
      const alternatives = paths.filter(path => (path.stepIndex ?? 0) === stepIndex);
      const targets = new Map();
      alternatives.forEach(path => {
        const target = path.target || view.target;
        if (!targets.has(target)) targets.set(target,new Set());
        targets.get(target).add(path.source || view.source);
      });
      return <div className="training-event-chain__step" key={stepIndex}>
        {steps.length > 1 && <span className="training-event-chain__step-label">第 {stepIndex + 1} 步</span>}
        {[...targets].map(([target,sources]) => <span className="training-event-chain__path" key={target}>
          <span aria-label="源状态">{[...sources].join(' / ')}</span>
          <span aria-hidden="true">→</span>
          <span aria-label="目标状态">{target}</span>
        </span>)}
      </div>;
    })}
  </div>;
}

// A preview follows the same references as execution. Names and effect_text
// never supply missing definitions or imply a relationship between objects.
function TrainingBehaviorDefinition({behavior,catalog,knownBehaviors=[]}) {
  const definition=behavior.definition || {},graph=definition.graph;
  const stepContent=(steps,key)=>{
    const record={...behavior,definition:{...definition,graph:null,steps},stepSummaries:undefined};
    return <div key={key} className="training-behavior-definition">
      <p className="training-rule-group__description">{trainingRuleSentence(record,catalog)}</p>
    </div>;
  };
  if(!graph)return stepContent(definition.steps || [],'steps');
  const nodeText=id=>{
    const node=graph.nodes.find(item=>item.id===id),spec=catalog?.state_fields?.[node?.field];
    return node?(spec?.labels?.[node.value] || node.value):'状态待同步';
  };
  return <div className="training-behavior-definition">
    <p className="training-rule-group__description">从{nodeText(graph.entry)}开始；{graph.terminals.length
      ? `到达${graph.terminals.map(nodeText).join('或')}后结束。`:'持续等待内部事件，直到停止。'}</p>
    <details className="training-behavior-graph"><summary>查看内部流程 · {graph.transitions.length} 条转换</summary>
      <ul>{graph.transitions.map(edge=><li key={edge.id}>
        <p>{nodeText(edge.source)} → {nodeText(edge.target)}</p>
        <p>{edge.trigger?`等待：${trainingSharedEventText(edge.trigger,catalog) || '事件待同步'}`:'到达后继续'}
          {edge.conditions?.length?`；条件：${trainingConditionsText(edge.conditions,catalog)}`:''}</p>
        {edge.completion==='finish' && <p>动作完成后结束本次流程。</p>}
        {(graph.decisions || []).filter(decision=>BehaviorDraft.decisionKey(decision.source,decision.trigger)===BehaviorDraft.decisionKey(edge.source,edge.trigger)).map(decision=><p key={decision.source}>
          {{fixed:'固定响应',conditions:'按条件选择',agent:'智能选择'}[decision.mode]}{decision.instructions?`：${decision.instructions}`:''}{edge.situation?`；本分支：${edge.situation}`:''}
        </p>)}
        {edge.behavior?<p>执行行为：{knownBehaviors.find(record=>record.teaching_id===edge.behavior.teaching_id)?.name || '引用行为待同步'}；{edge.behavior.completion==='finish'?'完成后结束本次响应':'完成后返回外层继续'}。</p>:stepContent(edge.steps,edge.id)}
      </li>)}</ul>
    </details>
  </div>;
}
function TrainingPolicySummary({policy,behaviors,catalog,changes=[],onLocate}) {
  const definition=policy.definition || {},trigger=definition.trigger;
  const eventText=trainingSharedEventText(trigger,catalog) || '事件待同步';
  const modes={fixed:'固定响应',conditions:'按条件选择',agent:'智能选择'};
  return <div className="training-policy-flow">
    <p className="training-policy-flow__event"><span>当</span><strong>{eventText}</strong></p>
    <p className="training-policy-flow__selection"><span aria-hidden="true">↓</span>{modes[definition.mode] || '选择方式待同步'}</p>
    {definition.instructions && <p className="training-rule-group__description">{definition.instructions}</p>}
    <ul className="training-policy-flow__candidates">{(definition.candidates || []).map(candidate=>{
      const behavior=behaviors.find(item=>item.teaching_id===candidate.teaching_id
        && item.unit_id===policy.unit_id && item.revision===candidate.revision);
      const change=changes.find(item=>item.operation!=='remove' && item.after?.teaching_id===candidate.teaching_id
        && item.after.revision===candidate.revision);
      return <li key={candidate.teaching_id} className="training-policy-flow__candidate"
        data-training-reference={candidate.teaching_id} data-training-behavior={change?candidate.teaching_id:undefined}>
        <div className="training-behavior-heading"><h4 className="training-event-sentence">行为：{behavior?.name || '行为详情待同步'}</h4>
          <span>{change?change.operation==='update'?'更新':'新建':'引用已有'}</span></div>
        {candidate.conditions?.length>0 && <p className="training-rule-group__description">条件：{trainingConditionsText(candidate.conditions,catalog)}</p>}
        {candidate.situation && <p className="training-rule-group__description">适用情境：{candidate.situation}</p>}
        {behavior && <TrainingBehaviorDefinition behavior={behavior} catalog={catalog} knownBehaviors={behaviors}/>}
        {behavior && onLocate && <button type="button" className="training-event-locate" onClick={()=>onLocate(behavior,change)}
          aria-label={`展开行为：${behavior.name}`}>展开行为</button>}
      </li>;
    })}</ul>
    {definition.mode==='agent' && <p className="training-rule-group__description">也可以暂不行动；信息不足时不启动行为。</p>}
  </div>;
}
function TrainingPreview({proposal,onConfirm,onCancel,onLocate,catalog,records=[],error}) {
  const [pending,setPending] = React.useState('');
  const [actionError,setActionError] = React.useState('');
  const latch = React.useRef(false);
  if (!proposal || !Array.isArray(proposal.behaviors) || !Array.isArray(proposal.policies)) return null;
  const editable = trainingProposalOpen(proposal);
  const behaviors=proposal.behaviors,policies=proposal.policies,boards=proposal.boards || [];
  const knownBehaviors=[...behaviors.map(change=>change.after || change.before),...records];
  const active=behaviors.filter(change=>change.operation!=='remove');
  const linked=new Set(policies.filter(change=>change.operation!=='remove' && !change.graph_owner_id).flatMap(change=>
    ((change.after || change.before).definition?.candidates || []).map(candidate=>`${candidate.teaching_id}:${candidate.revision}`)));
  const standalone=behaviors.filter(change=>!change.board_id && (change.operation==='remove'
    || !linked.has(`${(change.after || change.before).teaching_id}:${(change.after || change.before).revision}`)));
  const locateBehavior=(behavior,change)=>onLocate?.({unit_id:proposal.unit_id,
    proposal_id:change && !proposal.confirmed?proposal.proposal_id:undefined,
    teaching_id:behavior.teaching_id,id:trainingTransitionIds(behavior)[0]});
  const loaded=proposal.confirmed && active.length>0 && active.every(change=>{
    const saved=change.after,current=records.find(item=>item.teaching_id===saved.teaching_id);
    return current?.revision===saved.revision && current.desired_status==='enabled'
      && current.loaded_revision===current.revision && current.load_status==='loaded'
      && !trainingNeedsConfirmation(current,catalog);
  });
  const status=editable?'待确认':proposal.confirmed?'已保存':proposal.cancelled?'已取消'
    :proposal.superseded || proposal.superseded_by?'已更新':proposal.expired?'已过期':'';
  const run=async(action,callback)=>{
    if(latch.current || !callback)return;
    latch.current=true;setPending(action);setActionError('');
    try{if(await callback(proposal)===false)throw new Error('操作未完成，请重新读取后重试。');}
    catch(e){setActionError(e.message || '操作未完成，请重试');}
    finally{latch.current=false;setPending('');}
  };
  return <section className={`training-change${editable?' training-change--open':''}${loaded?' training-change--active':''}`}
    data-training-bundle={proposal.proposal_id} aria-label={editable?'待确认编排建议':'编排保存结果'} aria-busy={!!pending}>
    <div className="training-change__meta"><span className="training-change__kind">{proposal.confirmed && <Icon name="check" size={14}/>}编排建议</span>
      <span className="training-change__status" role="status">{status}</span></div>
    {boards.map(change=>{
      const board=change.after,root=knownBehaviors.find(item=>item.teaching_id===board.behavior_id);
      return <section key={board.board_id} className="training-bundle-object" data-training-board={board.board_id}>
        <h3 className="training-event-sentence">{change.operation==='update'?'更新编排':'任务编排'}：{board.name}</h3>
        {policies.filter(item=>item.board_id===board.board_id && item.operation!=='remove').map(item=><p key={item.after.policy_id}>
          启动事件：{trainingSharedEventText(item.after.definition.trigger,catalog) || '事件待同步'}
        </p>)}
        {root && <TrainingBehaviorDefinition behavior={root} catalog={catalog} knownBehaviors={knownBehaviors}/>}
      </section>;
    })}
    {policies.filter(change=>!change.board_id && !change.graph_owner_id).map(change=>{
      const policy=change.after || change.before;
      return <section key={policy.policy_id} className="training-bundle-object" data-training-policy={policy.policy_id}>
        <h3 className="training-event-sentence">{change.operation==='remove'?'删除自动响应设置':change.operation==='update'?'更新自动响应设置':'自动响应设置'}：{policy.name}</h3>
        {change.operation!=='remove' && <>
          {policy.desired_status==='disabled' && <p className="training-rule-group__description">保存后保持停用。</p>}
          <TrainingPolicySummary policy={policy} behaviors={knownBehaviors} catalog={catalog} changes={behaviors}
            onLocate={onLocate?locateBehavior:undefined}/>
        </>}
      </section>;
    })}
    {standalone.map(change=>{
      const behavior=change.after || change.before,removed=change.operation==='remove';
      return <section key={behavior.teaching_id} className="training-bundle-object" data-training-behavior={behavior.teaching_id}>
        <h3 className="training-event-sentence">{removed?'删除行为':change.operation==='update'?'更新行为':'行为'}：{behavior.name}</h3>
        {!removed && <TrainingBehaviorDefinition behavior={behavior} catalog={catalog} knownBehaviors={knownBehaviors}/>}
        {!removed && <p className="training-rule-group__description">可以直接执行，也可以在任务编排中引用。</p>}
        {!removed && onLocate && <button type="button" className="training-event-locate" onClick={()=>locateBehavior(behavior,change)} aria-label={`展开行为：${behavior.name}`}>展开行为</button>}
      </section>;
    })}
    {editable && <p className="training-event-notice">确认后一起保存以上编排与行为，不执行动作。</p>}
    {proposal.confirmed && active.length>0 && <p className="training-event-notice" role="status">{loaded?'行为已由设备加载。':'行为已保存，等待设备加载；保存不表示已执行。'}</p>}
    {proposal.confirmed && policies.some(change=>change.operation!=='remove' && change.after?.desired_status==='enabled')
      && <p className="training-event-notice">自动响应设置已保存，后续事件发生时按编排执行。</p>}
    {proposal.cancelled && <p className="training-event-notice">本次编排建议未保存。</p>}
    {(proposal.superseded || proposal.superseded_by) && <p className="training-event-notice">后续对话已调整这份编排建议，请查看新的提案。</p>}
    {proposal.expired && !proposal.confirmed && <p className="training-event-notice">这份编排建议已过期。</p>}
    {editable && proposal.confirmation_allowed===false && <p className="training-event-notice">{proposal.reasonText || '当前无法保存，请重新检查编排、行为和设备能力。'}</p>}
    {(error || actionError) && <p className="training-error" role="alert">{error || actionError}</p>}
    {editable && <div className="training-actions">
      <button type="button" className="btn training-actions__cancel" disabled={!!pending} onClick={()=>run('cancel',onCancel)}>{pending==='cancel'?'正在取消…':'先不保存'}</button>
      <button type="button" className="btn btn--accent" disabled={!!pending || proposal.confirmation_allowed===false} onClick={()=>run('confirm',onConfirm)}>{pending==='confirm'?'正在确认…':'确认并保存'}</button>
    </div>}
  </section>;
}
Object.assign(window,{TrainingPreview,TrainingEventChain,TrainingPolicySummary});
