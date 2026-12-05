function TrainingEventChain({view}) {
  const paths = view.paths?.length ? view.paths : [{source:view.source,target:view.target,stepIndex:0}];
  const steps = [...new Set(paths.map(path => path.stepIndex ?? 0))].sort((a,b) => a-b);
  if (steps.length > 1) return <div className="training-event-chain training-event-chain--ordered" aria-label="规则执行顺序">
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

function TrainingPolicySummary({policy,behaviors,catalog}) {
  const definition=policy.definition || {},trigger=definition.trigger;
  const event=catalog?.events?.find(item=>item.id===trigger?.event_id);
  const eventText=trainingSharedEventText(trigger,catalog) || event?.name || '事件待同步';
  const modes={fixed:'固定响应',conditions:'按条件选择',agent:'智能选择'};
  return <div className="training-rule-content">
    <section className="training-rule-group"><div className="training-rule-group__heading"><span>发生什么</span><strong>{eventText}</strong></div></section>
    <section className="training-rule-group"><div className="training-rule-group__heading"><span>怎样选择</span><strong>{modes[definition.mode] || '选择方式待同步'}</strong></div>
      {definition.instructions && <p className="training-rule-group__description">{definition.instructions}</p>}
      <ul>{(definition.candidates || []).map(candidate=>{
        const behavior=behaviors.find(item=>item.teaching_id===candidate.teaching_id);
        return <li key={candidate.teaching_id}>{behavior?.name || candidate.teaching_id}
          {candidate.situation && <span> · {candidate.situation}</span>}</li>;
      })}</ul>
      {definition.mode==='agent' && <p className="training-rule-group__description">也可以暂不行动；信息不足时不启动行为。</p>}
    </section>
  </div>;
}
function TrainingPreview({proposal,onConfirm,onCancel,onLocate,catalog,records=[],error}) {
  const [pending,setPending] = React.useState('');
  const [actionError,setActionError] = React.useState('');
  const latch = React.useRef(false);
  if (!proposal || !Array.isArray(proposal.behaviors) || !Array.isArray(proposal.policies)) return null;
  const editable = trainingProposalOpen(proposal);
  const behaviors=proposal.behaviors,policies=proposal.policies;
  const knownBehaviors=[...behaviors.map(change=>change.after || change.before),...records];
  const active=behaviors.filter(change=>change.operation!=='remove');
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
    data-training-bundle={proposal.proposal_id} aria-label={editable?'待确认教导':'教导确认结果'} aria-busy={!!pending}>
    <div className="training-change__meta"><span className="training-change__kind">{proposal.confirmed && <Icon name="check" size={14}/>}教导</span>
      <span className="training-change__status" role="status">{status}</span></div>
    {behaviors.map(change=>{
      const behavior=change.after || change.before,removed=change.operation==='remove';
      const locate=()=>onLocate?.({unit_id:proposal.unit_id,proposal_id:proposal.confirmed?undefined:proposal.proposal_id,
        teaching_id:behavior.teaching_id,id:trainingTransitionIds(behavior)[0]});
      return <section key={behavior.teaching_id} className="training-bundle-object" data-training-behavior={behavior.teaching_id}>
        <h3 className="training-event-sentence">{removed?'删除行为':change.operation==='update'?'更新行为':'行为'}：{behavior.name}</h3>
        {!removed && (behavior.definition?.graph
          ? <p className="training-rule-group__description">{trainingRuleSentence(behavior,catalog)}</p>
          : <TrainingEventChain view={trainingTransitionView(behavior,catalog)}/>)}
        {!removed && <p className="training-rule-group__description">可以直接执行，也可以由响应策略调用。</p>}
        {!removed && onLocate && <button type="button" className="training-event-locate" onClick={locate} aria-label={`展开行为：${behavior.name}`}>展开行为</button>}
      </section>;
    })}
    {policies.map(change=>{
      const policy=change.after || change.before;
      return <section key={policy.policy_id} className="training-bundle-object" data-training-policy={policy.policy_id}>
        <h3 className="training-event-sentence">{change.operation==='remove'?'删除响应策略':change.operation==='update'?'更新响应策略':'响应策略'}：{policy.name}</h3>
        {change.operation!=='remove' && <TrainingPolicySummary policy={policy} behaviors={knownBehaviors} catalog={catalog}/>}
      </section>;
    })}
    {editable && <p className="training-event-notice">确认后一起保存以上行为与响应策略，不执行动作。</p>}
    {proposal.confirmed && active.length>0 && <p className="training-event-notice" role="status">{loaded?'行为已由设备加载。':'行为已保存，等待设备加载；保存不表示已执行。'}</p>}
    {proposal.confirmed && policies.some(change=>change.operation!=='remove' && change.after?.desired_status==='enabled')
      && <p className="training-event-notice">响应策略已保存，后续事件发生时按当前可用行为选择。</p>}
    {proposal.cancelled && <p className="training-event-notice">本次教导未保存。</p>}
    {(proposal.superseded || proposal.superseded_by) && <p className="training-event-notice">后续对话已调整这份教导，请查看新的提案。</p>}
    {proposal.expired && !proposal.confirmed && <p className="training-event-notice">这份教导提案已过期。</p>}
    {editable && proposal.confirmation_allowed===false && <p className="training-event-notice">{proposal.reasonText || '当前无法保存，请重新检查行为、策略和设备能力。'}</p>}
    {(error || actionError) && <p className="training-error" role="alert">{error || actionError}</p>}
    {editable && <div className="training-actions">
      <button type="button" className="btn training-actions__cancel" disabled={!!pending} onClick={()=>run('cancel',onCancel)}>{pending==='cancel'?'正在取消…':'先不保存'}</button>
      <button type="button" className="btn btn--accent" disabled={!!pending || proposal.confirmation_allowed===false} onClick={()=>run('confirm',onConfirm)}>{pending==='confirm'?'正在确认…':'确认并保存'}</button>
    </div>}
  </section>;
}
Object.assign(window,{TrainingPreview,TrainingEventChain,TrainingPolicySummary});
