/* Event responses and reusable behaviors share a workbench, not definitions.
 * This canvas configures references; it never dispatches a physical action. */
function ResponsePolicyWorkspace({unitId,sessionId,card,training,policies,selection,canEdit=false,active=true,
  onViewBehavior,onCreateBehavior,onDirtyChange,onSaved,onRemoved,onRemoveDraft,onDraftNameChange,boardNavigation}) {
  const {useState,useEffect,useLayoutEffect,useMemo,useRef}=React,R=ResponsePolicies,B=BehaviorDraft,C=ResponseComposition;
  const catalog=policies.catalog || training.catalog;
  const events=useMemo(()=>B.capabilities(card,catalog).events,[card,catalog]);
  const records=useMemo(()=>training.records || [],[training.records]),options=records.filter(R.pure);
  const [draft,setDraft]=useState(null),[baseline,setBaseline]=useState('');
  const [error,setError]=useState(''),[notice,setNotice]=useState(''),[selected,setSelected]=useState(null);
  const [positions,setPositions]=useState({}),[expandedId,setExpandedId]=useState(null);
  const [focusAnchor,setFocusAnchor]=useState(null),[focusSize,setFocusSize]=useState({width:0,height:0});
  const [contextText,setContextText]=useState(''),[preview,setPreview]=useState(null),[testing,setTesting]=useState(false);
  const previewRequest=useRef(0),previewAbort=useRef(null),mounted=useRef(true),dialog=useRef(null),opened=useRef(null);
  const focusOrigin=useRef(null);
  // The canvas may mount its inspector after the selection render. Own focus
  // at the actual mount, rather than an effect that can run before the node exists.
  const attachDialog=React.useCallback(element=>{
    dialog.current=element;
    if(!element){
      const previous=focusOrigin.current;focusOrigin.current=null;
      if(previous?.isConnected && !previous.closest('[hidden]'))previous.focus({preventScroll:true});
      return;
    }
    focusOrigin.current=document.activeElement;
    (element.querySelector('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled)')
      || element.closest('[role="dialog"]'))?.focus({preventScroll:true});
  },[]);
  const signature=value=>JSON.stringify(value && {...value,definition:{...value.definition,
    candidates:value.definition.candidates.map(({revision,...candidate})=>candidate)}});
  const dirty=!!draft && signature(draft)!==baseline;
  const current=draft?.policy_id?policies.policies.find(item=>item.policy_id===draft.policy_id && item.desired_status!=='removed'):null;
  const stale=!!draft?.policy_id && policies.loaded && (!current || current.revision!==draft.revision);
  const selectionKey=`${unitId}:${sessionId}:${selection?.policy_id || 'new'}:${selection?.nonce || 0}`;
  const open=policy=>{
    const next=policy?R.draft(policy):R.fresh(events[0]);
    setDraft(next);setBaseline(signature(next));setError('');setNotice('');setSelected(null);
    setPreview(null);setExpandedId(null);setPositions({});setContextText('');
  };
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;previewAbort.current?.abort();};},[]);
  useEffect(()=>{
    if(!policies.loaded || opened.current===selectionKey)return;
    const policy=selection?.policy_id?policies.policies.find(item=>item.policy_id===selection.policy_id && item.desired_status!=='removed'):null;
    if(selection?.policy_id && !policy){setError('这份事件响应已不可用，请重新选择。');return;}
    opened.current=selectionKey;open(policy);
  },[policies.loaded,policies.policies,selectionKey]);
  useEffect(()=>{
    if(current && !dirty && current.revision!==draft?.revision)open(current);
  },[current?.revision]);
  useEffect(()=>{onDirtyChange?.(dirty);return()=>onDirtyChange?.(false);},[dirty,onDirtyChange]);
  useEffect(()=>{if(active && draft)onDraftNameChange?.(draft.name);},[active,draft?.name,onDraftNameChange]);
  useEffect(()=>{
    const beforeUnload=event=>{if(dirty){event.preventDefault();event.returnValue='';}};
    window.addEventListener('beforeunload',beforeUnload);return()=>window.removeEventListener('beforeunload',beforeUnload);
  },[dirty]);
  useEffect(()=>{
    previewRequest.current++;previewAbort.current?.abort();setTesting(false);setPreview(null);
  },[draft,contextText,records]);
  useLayoutEffect(()=>{
    const element=dialog.current;if(!selected || !active || !element)return;
    (element.querySelector('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled)')
      || element.closest('[role="dialog"]'))?.focus({preventScroll:true});
    const measure=()=>setFocusSize(previous=>{
      const width=element.offsetWidth,height=element.offsetHeight;
      return previous.width===width && previous.height===height?previous:{width,height};
    });
    measure();if(typeof ResizeObserver==='undefined')return;
    const observer=new ResizeObserver(measure);observer.observe(element);return()=>observer.disconnect();
  },[selected,active]);
  const select=(id,anchor=null)=>{setFocusAnchor(anchor);setSelected(id);};
  const patch=change=>{setDraft(previous=>({...previous,...change}));setError('');setNotice('');};
  const patchDefinition=change=>patch({definition:{...draft.definition,...change}});
  const patchCandidate=(index,change)=>patchDefinition({candidates:draft.definition.candidates.map((item,at)=>at===index?{...item,...change}:item)});
  const resolvedDefinition=()=>({...draft.definition,candidates:draft.definition.candidates.map(item=>({...item,
    revision:records.find(record=>record.teaching_id===item.teaching_id)?.revision || item.revision}))});
  const event=events.find(item=>item.id===draft?.definition.trigger.event_id);
  const eventSpec=B.eventSpec(event,draft?.definition.trigger.where || {});
  const eventValues=eventSpec?B.eventValues(eventSpec,draft.definition.trigger.where):{};
  const eventSummary=eventSpec?BehaviorMaterials.visibleFields(eventSpec.schema).flatMap(([key,spec])=>{
    const value=eventValues[key];
    if(value===undefined || value===null || value==='' || typeof value==='object')return [];
    const label=BehaviorMaterials.parameterLabel(key,spec,eventSpec.parameterLabels);
    const text=spec.enum || spec.type==='boolean'?BehaviorMaterials.valueLabel(value,spec)
      :spec.format==='datetime-local'?String(value).replace('T',' '):String(value);
    return [`${label}：${text}`];
  }).join(' · '):'';
  const issues=[];
  if(draft){
    if(!draft.name.trim())issues.push('请填写事件响应名称。');
    if(!event)issues.push('请选择触发事件。');
    else issues.push(...B.parameterIssues(eventSpec.schema,B.eventValues(eventSpec,draft.definition.trigger.where),{},'事件：'));
    if(!draft.definition.candidates.length)issues.push('请添加至少一个候选行为。');
    if(draft.definition.mode==='fixed' && draft.definition.candidates.length!==1)issues.push('固定响应只能保留一个候选行为。');
    for(const item of draft.definition.candidates){
      if(!options.some(record=>record.teaching_id===item.teaching_id))issues.push('有候选行为不可引用，请重新选择。');
    }
  }
  const save=async()=>{
    if(policies.busy || issues.length || stale)return;
    setError('');setNotice('');
    try {
      const saved=await policies.save({...draft,definition:resolvedDefinition()});if(!saved || !mounted.current)return;
      const next=R.draft(saved);setDraft(next);setBaseline(signature(next));
      setNotice(saved.desired_status==='enabled'?'事件响应已保存。':'事件响应已保存并停用。');onSaved?.(saved);
    }catch(e){if(mounted.current)setError(e.message);}
  };
  const remove=async()=>{
    setError('');
    const deleting=current;if(!deleting)return;
    try {const result=await policies.remove(deleting);if(result && mounted.current)onRemoved?.(deleting);}
    catch(e){if(mounted.current)setError(e.message);}
  };
  const test=async()=>{
    if(testing || issues.length)return;
    const request=++previewRequest.current;previewAbort.current?.abort();
    const controller=new AbortController();previewAbort.current=controller;setTesting(true);setError('');setPreview(null);
    try {
      const result=await apiClient.request('/api/response-policies/preview',{method:'POST',signal:controller.signal,
        body:{unit_id:unitId,capability_hash:catalog.hash,definition:resolvedDefinition(),context_text:contextText.trim()}});
      if(!mounted.current || previewRequest.current!==request)return;
      if(result.simulation!==true || result.executed!==false)throw new Error('未取得有效测试结果，请重试。');
      setPreview(result);
    }catch(e){if(mounted.current && previewRequest.current===request && e.name!=='AbortError')setError(R.errorText(e,'这次选择测试没有完成，请稍后重试。'));}
    finally{if(mounted.current && previewRequest.current===request)setTesting(false);}
  };
  const add=()=>{
    const next=options.find(record=>!draft.definition.candidates.some(item=>item.teaching_id===record.teaching_id));
    if(next){const index=draft.definition.candidates.length;patchDefinition({candidates:[...draft.definition.candidates,R.candidate(next)]});setSelected(C.candidateKey(next,index));}
    else setSelected('add');
  };
  const removeCandidate=index=>{
    const candidate=draft.definition.candidates[index];
    patchDefinition({candidates:draft.definition.candidates.filter((_,at)=>at!==index)});
    if(expandedId===candidate.teaching_id)setExpandedId(null);setSelected(null);
  };
  const modeField=draft && <>
    <label className="response-field"><span>选择方式</span><select aria-label="选择方式" value={draft.definition.mode} disabled={!canEdit || policies.busy}
      onChange={e=>{const mode=e.target.value;patchDefinition({mode,instructions:mode==='agent'?draft.definition.instructions:'',
        candidates:(mode==='fixed'?draft.definition.candidates.slice(0,1):draft.definition.candidates).map(item=>({...item,
          situation:mode==='agent'?item.situation:'',conditions:mode==='fixed'?[]:item.conditions}))});}}>
      {Object.entries(R.modes).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
    {draft.definition.mode==='agent' && <label className="response-field"><span>选择偏好</span><textarea aria-label="智能选择偏好" rows={2} maxLength={2000} value={draft.definition.instructions}
      disabled={!canEdit || policies.busy} onChange={e=>patchDefinition({instructions:e.target.value})}/></label>}
  </>;
  const selectedIndex=draft?.definition.candidates.findIndex((item,index)=>C.candidateKey(item,index)===selected) ?? -1;
  const candidate=selectedIndex>=0?draft.definition.candidates[selectedIndex]:null;
  const candidateRecord=records.find(item=>item.teaching_id===candidate?.teaching_id);
  const expandedRecord=draft?.definition.candidates.some(item=>item.teaching_id===expandedId)
    ?records.find(item=>item.teaching_id===expandedId):null;
  const selectedBehavior=records.find(item=>item.teaching_id===preview?.decision?.teaching_id);
  const close=()=>{setSelected(null);setFocusAnchor(null);};
  const inspector=({layout,view,viewport})=>{
    if(!selected || !active)return null;
    const node=layout.nodes.find(item=>item.id===selected)
      || layout.nodes.find(item=>item.id===(selected==='add'?'add':'decision')) || layout.nodes[0];
    const anchor=focusAnchor || node || {x:0,y:0};
    const width=focusSize.width || Math.min(420,viewport.width-24),height=focusSize.height || 120;
    const position={left:Math.max(12,Math.min(view.x+anchor.x*view.scale,viewport.width-width-12)),
      top:Math.max(12,Math.min(view.y+anchor.y*view.scale,viewport.height-height-12))};
    return <div className="behavior-board__focus-layer response-node-focus" role="dialog"
      aria-label={selected==='event'?'配置触发事件':selected==='decision'?'配置选择方式':selected==='test'?'测试事件响应':candidate?'配置候选行为':'添加候选行为'} tabIndex={-1} onKeyDown={e=>{
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();}
    if(e.key==='Tab'){
      const elements=Array.from(dialog.current?.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled)') || []);
      if(!elements.length)return;
      if(e.shiftKey && document.activeElement===elements[0]){e.preventDefault();elements[elements.length-1].focus();}
      else if(!e.shiftKey && document.activeElement===elements[elements.length-1]){e.preventDefault();elements[0].focus();}
    }
  }}>
    <div className="behavior-board__focus-backdrop" onClick={close} aria-hidden="true"/>
    <div ref={attachDialog} className="behavior-board__focus-content response-node-editor" style={position}>
    <section className="behavior-transition behavior-transition--focused response-node-card">
      <header><strong>{selected==='event'?'触发事件':selected==='decision'?'如何选择':selected==='test'?'模拟测试':candidate?'候选行为':'添加候选行为'}</strong>
        <button type="button" aria-label="关闭配置" onClick={close}>×</button></header>
      <div className="response-node-card__body">
        {selected==='event' && <>
          <label className="response-field"><span>触发事件</span><select aria-label="策略触发事件" value={event?.id || ''} disabled={!canEdit || policies.busy} onChange={e=>{
            const next=events.find(item=>item.id===e.target.value);patchDefinition({trigger:{event_id:next.id,where:B.eventDefaults(next)}});
          }}><option value="" disabled>选择事件</option>{events.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
          {eventSpec && <div className="response-event__params"><BehaviorParameterFields compact schema={eventSpec.schema}
            values={B.eventValues(eventSpec,draft.definition.trigger.where)} eventFields labels={eventSpec.parameterLabels} disabled={!canEdit || policies.busy}
            onChange={(key,value)=>patchDefinition({trigger:{...draft.definition.trigger,where:B.updateEventParams(eventSpec,draft.definition.trigger.where,key,value)}})}/></div>}
          {event?.availabilityReason && <p className="response-hint">{event.availabilityReason}</p>}
        </>}
        {selected==='decision' && modeField}
        {candidate && <>
          <label className="response-field"><span>行为</span><select aria-label={`候选行为 ${selectedIndex+1}`} value={candidate.teaching_id} disabled={!canEdit || policies.busy} onChange={e=>{
            const next=records.find(item=>item.teaching_id===e.target.value);patchCandidate(selectedIndex,{teaching_id:next.teaching_id,revision:next.revision});setSelected(C.candidateKey(next,selectedIndex));
          }}>
            {!options.some(item=>item.teaching_id===candidate.teaching_id) && <option value={candidate.teaching_id}>{candidateRecord?.name || '原行为已不可用'}</option>}
            {options.filter(item=>item.teaching_id===candidate.teaching_id || !draft.definition.candidates.some(row=>row.teaching_id===item.teaching_id)).map(item=><option key={item.teaching_id} value={item.teaching_id}>{item.name}</option>)}
          </select></label>
          <p className="response-action-chain">{R.actionText(candidateRecord,catalog) || '行为内容暂不可用'}</p>
          {draft.definition.mode==='agent' && <label className="response-field"><span>适用情境</span><textarea aria-label={`候选行为 ${selectedIndex+1} 的适用情境`} rows={2} maxLength={2000}
            value={candidate.situation} disabled={!canEdit || policies.busy} onChange={e=>patchCandidate(selectedIndex,{situation:e.target.value})}/></label>}
          {draft.definition.mode!=='fixed' && <ResponseCandidateConditions catalog={catalog} value={candidate.conditions} mode={draft.definition.mode} disabled={!canEdit || policies.busy}
            onChange={conditions=>patchCandidate(selectedIndex,{conditions})}/>}
          <div className="response-node-card__links">
            {candidateRecord && <button type="button" className="response-text-button" onClick={()=>{setExpandedId(candidate.teaching_id);close();}}>查看内部状态机</button>}
            {canEdit && candidateRecord && <button type="button" className="response-text-button" onClick={()=>{close();onViewBehavior?.(candidate.teaching_id);}}>编辑行为 ↗</button>}
            {canEdit && <button type="button" className="response-text-button" disabled={policies.busy} onClick={()=>removeCandidate(selectedIndex)}>移除引用</button>}
          </div>
        </>}
        {selected==='add' && <>
          {options.filter(item=>!draft.definition.candidates.some(row=>row.teaching_id===item.teaching_id)).map(item=><button key={item.teaching_id} type="button" className="response-behavior-option" disabled={!canEdit || policies.busy} onClick={()=>{
            const index=draft.definition.candidates.length;patchDefinition({candidates:[...draft.definition.candidates,R.candidate(item)]});setSelected(C.candidateKey(item,index));
          }}><strong>{item.name}</strong><small>{R.actionText(item,catalog)}</small></button>)}
          {!options.length && <p className="response-empty">暂无可选行为</p>}
          {canEdit && <button type="button" className="response-text-button" onClick={()=>{close();onCreateBehavior?.();}}>＋ 新建行为</button>}
        </>}
        {selected==='test' && <section className="response-test" aria-label="选择测试">
          <label className="response-field"><span>模拟情境</span><textarea aria-label="模拟情境" rows={2} maxLength={2000} value={contextText}
            onChange={e=>setContextText(e.target.value)}/></label>
          <button type="button" className="btn" disabled={testing || !!issues.length || !catalog?.hash} title={issues[0] || ''} onClick={test}>{testing?'正在测试…':'测试选择'}</button>
          {preview && <div className="response-test__result" role="status" data-response-outcome={preview.decision?.choice}>
            <strong>{preview.decision?.choice==='select'?`选择：${selectedBehavior?.name || '候选行为'}`:preview.decision?.choice==='skip'?'本次不行动':'信息不足，本次不启动行为'}</strong>
            {preview.decision?.reason && <p>{R.reasonText(preview.decision.reason)}</p>}
            {!!preview.unavailable?.length && <ul className="response-test__unavailable" aria-label="候选行为受限原因">{preview.unavailable.map(item=><li key={item.teaching_id}>
              <strong>{records.find(record=>record.teaching_id===item.teaching_id)?.name || '候选行为'}</strong>：{(item.reasons || []).map(R.reasonText).join('；')}</li>)}</ul>}
          </div>}
        </section>}
        {error && <p className="response-error" role="alert">{error}</p>}
      </div>
    </section>
    </div>
  </div>;
  };
  return <section className="response-workspace response-workspace--canvas" aria-label="事件响应工作区">
    {!draft ? <div className="response-workspace__loading" role="status">{error || policies.error || '正在读取事件响应…'}</div> : <>
      <BehaviorWorkspace key={`${unitId}:${selectionKey}`} instanceId={`response-${unitId}`} active={active} card={card} catalog={catalog} record={expandedRecord} canEdit={false} busy={policies.busy}
        boardNavigation={boardNavigation} composition={{title:draft.name,showBehavior:!!expandedRecord,showMaterials:false,
          header:<div className="response-canvas-heading"><div><span className="response-eyebrow">事件响应</span><input aria-label="策略名称" value={draft.name} maxLength={120} disabled={!canEdit || policies.busy} onChange={e=>patch({name:e.target.value})}/></div>
            <div className="response-canvas-actions"><button type="button" className="response-text-button" onClick={()=>select('decision')}>{R.modes[draft.definition.mode]} ⌄</button>
              <button type="button" className="response-text-button" onClick={()=>select('test')}>测试选择</button>
              {canEdit && <><label className="response-enabled"><input type="checkbox" checked={draft.desired_status==='enabled'} disabled={policies.busy} onChange={e=>patch({desired_status:e.target.checked?'enabled':'disabled'})}/>启用</label>
                <button type="button" className="response-text-button" disabled={policies.busy || !!draft.policy_id && stale} onClick={()=>draft.policy_id?void remove():onRemoveDraft?.()}>删除</button>
                <button type="button" className="btn response-save" disabled={!dirty || policies.busy || !!issues.length || stale || !catalog?.hash} title={issues[0] || ''} onClick={save}>{policies.busy?'保存中…':'保存事件响应'}</button></>}
            </div></div>,
          layout:({graphBounds})=>C.layout(draft,records,{positions,expandedTeachingId:expandedRecord?.teaching_id,graphBounds}),
          scene:({layout,view,keepView})=><ResponsePolicyScene layout={layout} draft={draft} records={records} catalog={catalog} eventLabel={event?.label}
            eventSummary={eventSummary}
            selected={selected} onSelect={select} onAddCandidate={add} onRemoveCandidate={removeCandidate} onExpandBehavior={setExpandedId}
            onEditBehavior={onViewBehavior} expandedTeachingId={expandedId} positions={positions} onPositionsChange={next=>{keepView();setPositions(next);}}
            preview={preview} canEdit={canEdit} busy={policies.busy} scale={view.scale}/>,
          inspector,
        }}/>
      {(stale || error || policies.error || notice || dirty && issues[0]) && <div className="response-canvas-feedback" role={stale || error || policies.error?'alert':'status'}>
        <span>{stale?'这份事件响应已变化，请重新读取后继续。':error || policies.error || notice || issues[0]}</span>
        {stale && <button type="button" className="response-text-button" onClick={()=>{if(current)open(current);else onRemoved?.({policy_id:draft.policy_id});}}>重新读取</button>}
      </div>}
    </>}
  </section>;
}

function ResponseCandidateConditions({catalog,value=[],mode,disabled,onChange,label='条件'}) {
  const fields=Object.entries(catalog?.state_fields || {}).filter(([key])=>key!=='requester_is_owner');
  const first=fields[0],initial=spec=>spec.type==='boolean'?true:spec.enum?.[0] || '';
  return <div className="response-conditions"><span className="response-field-label">{label}</span>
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
