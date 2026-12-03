/* Show the proposed behavior together with the interpretation; nothing is executed. */
function InstructionDecisionResult({decision}){
  if(!decision)return null;
  const matched=decision.status==='matched';
  const status={matched:'匹配',unmatched:'未匹配',ambiguous:'有歧义',unavailable:'教导不可用'}[decision.status];
  return <div className={`instruction-decision ${matched?'is-matched':'is-unmatched'}`} aria-live="polite">
    <div className="instruction-decision__path">
      <span><small>收到的话</small><strong>“{decision.input}”</strong></span><i aria-hidden="true">→</i>
      <span><small>识别意图 · {decision.mode==='exact'?'原话匹配':'语义匹配'}</small><strong>{matched?decision.intentName || decision.phrase:status}</strong></span><i aria-hidden="true">→</i>
      <span><small>选择教导</small><strong>{matched?decision.name:decision.status==='ambiguous'?'先询问':'不选择'}</strong></span>
    </div>
    <p>{decision.reason}</p>
    {matched && <div className="instruction-decision__actions"><span>会执行：</span>{decision.actions?.map((action,index)=><React.Fragment key={index}>{index>0 && <i aria-hidden="true">→</i>}<b>{action.label}</b></React.Fragment>)}</div>}
  </div>;
}
function InstructionDecisionMessage({decision,onViewBehavior}){
  return <section className="instruction-chat-result" aria-label="指令决策测试结果">
    <div className="instruction-chat-result__heading"><span>指令理解测试</span><small>本次演示 · 未执行动作</small></div>
    <InstructionDecisionResult decision={decision}/>
    {decision.status==='matched' && <div className="instruction-chat-result__run">
      <span>引用教导：{decision.name}</span>
      <button type="button" onClick={()=>onViewBehavior?.(decision.teachingId)}>展开这份教导</button>
    </div>}
  </section>;
}
Object.assign(window,{InstructionDecisionResult,InstructionDecisionMessage});
