/* One event, a choice among existing behaviors, and a test without dispatch. */
function ResponsePolicyWorkspace({unitId,sessionId,card,training,canEdit=false,onViewBehavior,onCreateBehavior,onDirtyChange}) {
  const {useState,useEffect,useMemo,useRef}=React,R=ResponsePolicies,B=BehaviorDraft;
  const policies=useResponsePolicies(unitId,{sessionId,canEdit});
  const catalog=policies.catalog || training.catalog;
  const events=useMemo(()=>B.capabilities(card,catalog).events,[card,catalog]);
  const records=training.records || [],available=records.filter(R.pure);
  const [draft,setDraft]=useState(null),[baseline,setBaseline]=useState(''),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const [pending,setPending]=useState(null),[contextText,setContextText]=useState(''),[preview,setPreview]=useState(null),[testing,setTesting]=useState(false);
  const previewRequest=useRef(0),previewAbort=useRef(null),mounted=useRef(true),dialog=useRef(null);
  const dirty=!!draft && JSON.stringify(draft)!==baseline;
  const current=draft?.policy_id?policies.policies.find(item=>item.policy_id===draft.policy_id):null;
  const stale=!!draft?.policy_id && policies.loaded && (!current || current.revision!==draft.revision);
  const visiblePolicies=policies.policies.filter(item=>item.desired_status!=='removed');
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;previewAbort.current?.abort();};},[]);
  useEffect(()=>{onDirtyChange?.(dirty);return()=>onDirtyChange?.(false);},[dirty,onDirtyChange]);
  useEffect(()=>{
    const beforeUnload=event=>{if(dirty){event.preventDefault();event.returnValue='';}};
    window.addEventListener('beforeunload',beforeUnload);return()=>window.removeEventListener('beforeunload',beforeUnload);
  },[dirty]);
  const open=policy=>{
    const next=policy?R.draft(policy):R.fresh(events[0]);
    setDraft(next);setBaseline(JSON.stringify(next));setError('');setNotice('');setPending(null);setPreview(null);
  };
  useEffect(()=>{
    if(!policies.loaded)return;
    if(!draft){open(visiblePolicies[0]);return;}
    if(current && !dirty && current.revision!==draft.revision)open(current.desired_status==='removed'?null:current);
  },[policies.loaded,policies.policies]);
  useEffect(()=>{
    previewRequest.current++;previewAbort.current?.abort();setTesting(false);setPreview(null);
  },[draft,contextText]);
  useEffect(()=>{
    if(!pending)return;
    const previous=document.activeElement;dialog.current?.querySelector('button')?.focus();
    return()=>{if(previous?.isConnected)previous.focus({preventScroll:true});};
  },[pending]);
  const requestOpen=policy=>{
    if(dirty)setPending({kind:'open',policy:policy || null});else open(policy);
  };
  const patch=change=>{setDraft(previous=>({...previous,...change}));setError('');setNotice('');};
  const patchDefinition=change=>patch({definition:{...draft.definition,...change}});
  const patchCandidate=(index,change)=>patchDefinition({candidates:draft.definition.candidates.map((item,at)=>at===index?{...item,...change}:item)});
  const event=events.find(item=>item.id===draft?.definition.trigger.event_id);
  const eventSpec=B.eventSpec(event,draft?.definition.trigger.where || {});
  // Response events and candidate behaviors are separate contracts. The event
  // is validated against its own schema; each behavior validates its own steps.
  const supported=record=>R.pure(record);
  const options=available.filter(supported);
  const issues=[];
  if(draft){
    if(!draft.name.trim())issues.push('请填写策略名称。');
    if(!event)issues.push('请选择触发事件。');
    else issues.push(...B.parameterIssues(eventSpec.schema,B.eventValues(eventSpec,draft.definition.trigger.where),{},'事件：'));
    if(!draft.definition.candidates.length)issues.push('请添加至少一个候选行为。');
    if(draft.definition.mode==='fixed' && draft.definition.candidates.length!==1)issues.push('固定响应只能保留一个候选行为。');
    for(const item of draft.definition.candidates){
      const record=records.find(row=>row.teaching_id===item.teaching_id);
      if(!record || !supported(record))issues.push('有候选行为不可引用，请重新选择。');
      else if(record.revision!==item.revision)issues.push('候选行为已有新版本，请更新引用。');
    }
  }
  const save=async()=>{
    if(policies.busy || issues.length || stale)return;
    setError('');setNotice('');
    try {
      const saved=await policies.save(draft);if(!saved || !mounted.current)return;
      const next=R.draft(saved);setDraft(next);setBaseline(JSON.stringify(next));setNotice(saved.desired_status==='enabled'?'策略已保存，事件发生时将按此选择。':'策略已保存并停用。');
    }catch(e){if(mounted.current)setError(e.message);}
  };
  const remove=async()=>{
    setError('');
    try {const result=await policies.remove(current);if(result && mounted.current){open(null);setNotice('策略已删除，引用的行为仍保留。');}}
    catch(e){if(mounted.current)setError(e.message);}finally{if(mounted.current)setPending(null);}
  };
  const test=async()=>{
    if(testing || issues.length)return;
    const request=++previewRequest.current;previewAbort.current?.abort();
    const controller=new AbortController();previewAbort.current=controller;setTesting(true);setError('');setPreview(null);
    try {
      const result=await apiClient.request('/api/response-policies/preview',{method:'POST',signal:controller.signal,
        body:{unit_id:unitId,capability_hash:catalog.hash,definition:draft.definition,context_text:contextText.trim()}});
      if(!mounted.current || previewRequest.current!==request)return;
      if(result.simulation!==true || result.executed!==false)throw new Error('未取得有效测试结果，请重试。');
      setPreview(result);
    }catch(e){if(mounted.current && previewRequest.current===request && e.name!=='AbortError')setError(R.errorText(e,'这次选择测试没有完成，请稍后重试。'));}
    finally{if(mounted.current && previewRequest.current===request)setTesting(false);}
  };
  const add=()=>{
    const next=options.find(record=>!draft.definition.candidates.some(item=>item.teaching_id===record.teaching_id));
    if(next)patchDefinition({candidates:[...draft.definition.candidates,R.candidate(next)]});
  };
  const selectedBehavior=records.find(item=>item.teaching_id===preview?.decision?.teaching_id);
  return <section className="response-workspace" aria-label="响应策略编辑与测试">
    <aside className="response-library" aria-label="响应策略">
      <div className="response-library__heading"><strong>事件规则</strong>{canEdit && <button type="button" className="btn" onClick={()=>requestOpen(null)} disabled={policies.busy}>＋ 新建</button>}</div>
      {!visiblePolicies.length && policies.loaded && <p>从一个事件开始，选择设备如何回应。</p>}
      {visiblePolicies.map(policy=><button type="button" key={policy.policy_id} className="response-library__entry"
        aria-pressed={draft?.policy_id===policy.policy_id} onClick={()=>requestOpen(policy)} disabled={policies.busy}>
        <strong>{policy.name}</strong><small>{R.modes[policy.definition.mode]}{policy.desired_status==='disabled'?' · 已停用':policy.valid===false?' · 需要检查':''}</small>
      </button>)}
      <button type="button" className="response-text-button" onClick={()=>{void policies.load();void training.load?.();}} disabled={policies.busy}>重新读取</button>
      {policies.error && <p role="alert" className="response-error">{policies.error}</p>}
    </aside>
    {!draft ? <div className="response-workspace__loading" role="status">{policies.error?'暂时无法读取响应策略。':'正在读取响应策略…'}</div> : <div className="response-editor">
      <header className="response-editor__heading"><div><span className="response-eyebrow">遇到事件，如何回应</span>
        <label><span className="response-visually-hidden">策略名称</span><input aria-label="策略名称" value={draft.name} maxLength={120} disabled={!canEdit || policies.busy} onChange={e=>patch({name:e.target.value})}/></label></div>
        {canEdit && <div className="response-editor__actions"><label className="response-enabled"><input type="checkbox" checked={draft.desired_status==='enabled'} disabled={policies.busy}
          onChange={e=>patch({desired_status:e.target.checked?'enabled':'disabled'})}/>启用</label>
          {draft.policy_id && <button type="button" className="response-text-button" disabled={policies.busy || stale} onClick={()=>setPending({kind:'remove'})}>删除</button>}
          <button type="button" className="btn response-save" disabled={!dirty || policies.busy || !!issues.length || stale || !catalog?.hash} title={issues[0] || ''} onClick={save}>{policies.busy?'保存中…':'保存策略'}</button>
        </div>}
      </header>
      {stale && <div className="response-message" role="alert"><span>{current?'策略已有新版本，当前修改已保留。':'策略已被删除，当前修改已保留。'}</span><button type="button" onClick={()=>requestOpen(current)}>{current?'载入新版本':'新建策略'}</button></div>}
      {current?.valid===false && !stale && <p className="response-message">这份策略需要检查事件或候选行为，修正后重新保存。</p>}
      <div className="response-flow">
        <section className="response-event" aria-label="触发事件"><span className="response-eyebrow">发生什么</span>
          <label className="response-field"><span>触发事件</span><select aria-label="策略触发事件" value={event?.id || ''} disabled={!canEdit || policies.busy} onChange={e=>{
            const next=events.find(item=>item.id===e.target.value);patchDefinition({trigger:{event_id:next.id,where:B.eventDefaults(next)}});
          }}><option value="" disabled>选择事件</option>{events.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
          {eventSpec && <div className="response-event__params"><BehaviorParameterFields schema={eventSpec.schema}
            values={B.eventValues(eventSpec,draft.definition.trigger.where)} eventFields labels={eventSpec.parameterLabels} disabled={!canEdit || policies.busy}
            onChange={(key,value)=>patchDefinition({trigger:{...draft.definition.trigger,where:B.updateEventParams(eventSpec,draft.definition.trigger.where,key,value)}})}/></div>}
          {event?.availabilityReason && <p className="response-hint">{event.availabilityReason}</p>}
        </section>
        <section className="response-choice" aria-label="选择方式"><span className="response-eyebrow">怎样选择</span>
          <label className="response-field"><span>选择方式</span><select aria-label="选择方式" value={draft.definition.mode} disabled={!canEdit || policies.busy}
            onChange={e=>{const mode=e.target.value;patchDefinition({mode,
              instructions:mode==='agent'?draft.definition.instructions:'',candidates:draft.definition.candidates.map(item=>({...item,
                situation:mode==='agent'?item.situation:'',conditions:mode==='fixed'?[]:item.conditions}))});}}>{Object.entries(R.modes).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
          {draft.definition.mode==='agent' && <label className="response-field"><span>选择偏好</span><textarea aria-label="智能选择偏好" rows={3} maxLength={2000} value={draft.definition.instructions}
            placeholder="希望设备根据什么选择？例如：适合热闹互动时表演，需要安静时简单招呼。" disabled={!canEdit || policies.busy} onChange={e=>patchDefinition({instructions:e.target.value})}/></label>}
          <p className="response-hint">{draft.definition.mode==='fixed'?'事件发生后从起点启动指定完整行为，内部转换按自己的事件和条件继续。':draft.definition.mode==='conditions'?'只有一个候选满足条件时执行；条件未知或多个候选同时符合时不启动行为。':'结合当次事件和可信情境选择，也可以不行动或判断信息不足。'}</p>
        </section>
      </div>
      <section className="response-candidates" aria-label="候选完整行为"><div className="response-section-heading"><h3>可以做什么</h3>
        {canEdit && <button type="button" className="response-text-button" onClick={onCreateBehavior}>新建行为 ↗</button>}</div>
        {!available.length && <p className="response-empty">先保存一份完整行为，再配置事件启动它。</p>}
        {draft.definition.candidates.map((item,index)=>{
          const record=records.find(row=>row.teaching_id===item.teaching_id),outdated=record && record.revision!==item.revision;
          return <article className="response-candidate" key={index} data-response-candidate={index}>
            <div className="response-candidate__main"><label className="response-field"><span>{draft.definition.mode==='fixed'?'执行行为':`候选行为 ${index+1}`}</span>
              <select aria-label={`候选行为 ${index+1}`} value={item.teaching_id} disabled={!canEdit || policies.busy} onChange={e=>{
                const next=records.find(row=>row.teaching_id===e.target.value);patchCandidate(index,{teaching_id:next.teaching_id,revision:next.revision});
              }}>
                {!options.some(row=>row.teaching_id===item.teaching_id) && <option value={item.teaching_id}>{record?.name || '原行为已不可用'}</option>}
                {options.filter(row=>row.teaching_id===item.teaching_id || !draft.definition.candidates.some(candidate=>candidate.teaching_id===row.teaching_id)).map(row=><option key={row.teaching_id} value={row.teaching_id}>{row.name}</option>)}
              </select></label><div className="response-candidate__tools">
                {record && <button type="button" className="response-text-button" onClick={()=>onViewBehavior(record.teaching_id)}>展开行为 ↗</button>}
                {canEdit && <button type="button" className="response-text-button" aria-label={`移除候选行为 ${index+1}`} disabled={policies.busy}
                  onClick={()=>patchDefinition({candidates:draft.definition.candidates.filter((_,at)=>at!==index)})}>移除</button>}
              </div></div>
            <p className="response-action-chain">{R.actionText(record,catalog) || '行为内容暂不可用'}</p>
            {outdated && <div className="response-message"><span>此行为已有新版本，请检查后更新引用。</span>{canEdit && <button type="button" disabled={policies.busy} onClick={()=>patchCandidate(index,{revision:record.revision})}>引用当前版本</button>}</div>}
            {draft.definition.mode==='agent' && <label className="response-field"><span>什么情况下适合它</span><textarea aria-label={`候选行为 ${index+1} 的适用情境`} rows={2} maxLength={2000}
              value={item.situation} placeholder="描述选择这个行为的情境，可留空。" disabled={!canEdit || policies.busy} onChange={e=>patchCandidate(index,{situation:e.target.value})}/></label>}
            {draft.definition.mode!=='fixed' && <ResponseCandidateConditions catalog={catalog} value={item.conditions} mode={draft.definition.mode} disabled={!canEdit || policies.busy}
              onChange={conditions=>patchCandidate(index,{conditions})}/>}
          </article>;
        })}
        {canEdit && <button type="button" className="btn response-add" disabled={policies.busy || !options.some(record=>!draft.definition.candidates.some(item=>item.teaching_id===record.teaching_id))
          || draft.definition.candidates.length>=(draft.definition.mode==='fixed'?1:12)} onClick={add}>＋ 添加候选行为</button>}
      </section>
      {canEdit && <section className="response-test" aria-label="选择测试"><div className="response-section-heading"><h3>测试这次会如何选择</h3><span>模拟情境 · 不执行动作</span></div>
        <p className="response-hint">假设上面的事件刚刚发生。补充的信息只用于本次模拟，不作为设备的真实观察。</p>
        <label className="response-field"><span>模拟情境</span><textarea aria-label="模拟情境" rows={2} maxLength={2000} value={contextText}
          placeholder="例如：用户刚表示现在希望安静。" onChange={e=>setContextText(e.target.value)}/></label>
        <button type="button" className="btn" disabled={testing || !!issues.length || !catalog?.hash} title={issues[0] || ''} onClick={test}>{testing?'正在测试…':'测试选择'}</button>
        {preview && <div className="response-test__result" role="status" data-response-outcome={preview.decision?.choice}>
          <strong>{preview.decision?.choice==='select'?`选择：${selectedBehavior?.name || '候选行为'}`:preview.decision?.choice==='skip'?'本次不行动':'信息不足，本次不启动行为'}</strong>
          {preview.decision?.reason && <p>{R.reasonText(preview.decision.reason)}</p>}
          {preview.decision?.choice==='select' && <p className="response-action-chain">{R.actionText(selectedBehavior,catalog)}</p>}
          {!!preview.unavailable?.length && <ul className="response-test__unavailable" aria-label="候选行为受限原因">{preview.unavailable.map(item=>{
            const record=records.find(row=>row.teaching_id===item.teaching_id);
            return <li key={item.teaching_id}><strong>{record?.name || '候选行为'}</strong>：{(item.reasons || []).map(R.reasonText).join('；')}</li>;
          })}</ul>}
        </div>}
      </section>}
      {(error || notice || dirty && issues[0]) && <p className={error?'response-error':'response-feedback'} role={error?'alert':'status'}>{error || notice || issues[0]}</p>}
    </div>}
    {pending && <div className="response-confirm" onKeyDown={e=>{
      if(e.key==='Escape'){e.preventDefault();setPending(null);}
      if(e.key==='Tab'){
        const buttons=dialog.current?.querySelectorAll('button');if(!buttons?.length)return;
        if(e.shiftKey && document.activeElement===buttons[0]){e.preventDefault();buttons[buttons.length-1].focus();}
        else if(!e.shiftKey && document.activeElement===buttons[buttons.length-1]){e.preventDefault();buttons[0].focus();}
      }
    }}><section ref={dialog} role="dialog" aria-modal="true" aria-label={pending.kind==='remove'?'删除响应策略':'修改尚未保存'}>
      <h3>{pending.kind==='remove'?'删除这份响应策略？':'当前修改尚未保存'}</h3>
      <p>{pending.kind==='remove'?'停止使用这份策略，引用的完整行为会保留。':'切换不会自动保存当前修改。'}</p>
      <div><button type="button" className="btn" disabled={policies.busy} onClick={()=>setPending(null)}>继续编辑</button>
        <button type="button" className="btn" disabled={policies.busy} onClick={()=>pending.kind==='remove'?void remove():open(pending.policy)}>{pending.kind==='remove'?'删除策略':'放弃修改并切换'}</button></div>
    </section></div>}
  </section>;
}

function ResponseCandidateConditions({catalog,value=[],mode,disabled,onChange}) {
  const fields=Object.entries(catalog?.state_fields || {}).filter(([key])=>key!=='requester_is_owner');
  const first=fields[0],initial=spec=>spec.type==='boolean'?true:spec.enum?.[0] || '';
  return <div className="response-conditions"><span className="response-field-label">这些条件都满足时</span>
    {!value.length && <p className="response-hint">{mode==='conditions'?'不限制条件；多个候选同时满足时不会执行。':'没有额外的状态条件。'}</p>}
    {value.map((condition,index)=>{
      const spec=catalog?.state_fields?.[condition.field] || {},options=spec.type==='boolean'?[true,false]:spec.enum || [];
      return <div className="response-condition" key={index}>
        <select aria-label={`条件 ${index+1} 的状态`} value={condition.field} disabled={disabled} onChange={e=>{
          const field=e.target.value,next=catalog.state_fields[field];onChange(value.map((row,at)=>at===index?{field,op:'eq',value:initial(next)}:row));
        }}>{!fields.some(([key])=>key===condition.field) && <option value={condition.field}>原条件已不可用</option>}{fields.map(([key,spec])=><option key={key} value={key}>{spec.label || key}</option>)}</select>
        <select aria-label={`条件 ${index+1} 的关系`} value={condition.op} disabled={disabled} onChange={e=>onChange(value.map((row,at)=>at===index?{...row,op:e.target.value,value:e.target.value==='in'?[Array.isArray(row.value)?row.value[0]:row.value]:Array.isArray(row.value)?row.value[0]:row.value}:row))}>
          <option value="eq">等于</option><option value="in">属于其中之一</option></select>
        <select aria-label={`条件 ${index+1} 的值`} multiple={condition.op==='in'} value={condition.op==='in'?condition.value.map(String):String(condition.value)} disabled={disabled}
          onChange={e=>{const parse=text=>spec.type==='boolean'?text==='true':text;const selected=condition.op==='in'?Array.from(e.target.selectedOptions,item=>parse(item.value)):parse(e.target.value);
            onChange(value.map((row,at)=>at===index?{...row,value:selected}:row));}}>
          {options.map(item=><option key={String(item)} value={String(item)}>{spec.labels?.[item] || (typeof item==='boolean'?item?'是':'否':item)}</option>)}</select>
        {!disabled && <button type="button" className="response-text-button" aria-label={`移除条件 ${index+1}`} onClick={()=>onChange(value.filter((_,at)=>at!==index))}>×</button>}
      </div>;
    })}
    {!disabled && first && <button type="button" className="response-text-button" onClick={()=>onChange([...value,{field:first[0],op:'eq',value:initial(first[1])}])}>＋ 添加条件</button>}
  </div>;
}
window.ResponsePolicyWorkspace=ResponsePolicyWorkspace;
