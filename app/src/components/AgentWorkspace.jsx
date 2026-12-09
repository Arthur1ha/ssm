/* A role's durable identity, autonomous preferences and experience, without a
 * second decision runtime. Keep this mounted when switching back to the canvas. */
function AgentWorkspace({ agentId, active = true, canEdit = true, onDirtyChange, onBusyChange }) {
  return canEdit
    ? <AgentWorkspaceEditor key={agentId} agentId={agentId} active={active} onDirtyChange={onDirtyChange} onBusyChange={onBusyChange}/>
    : <section className="agent-workspace agent-workspace--restricted" aria-label="智能体">
      <h2>智能体</h2><p>需要管理员权限</p>
    </section>;
}

function agentProfileDraft(profile) {
  return {name:profile.name || '', prompt:profile.prompt || '', autonomy_prompt:profile.autonomy_prompt || '',
    traits:{...profile.traits}, growth:{enabled:profile.growth?.enabled !== false,
      locked_traits:[...(profile.growth?.locked_traits || [])].sort()}};
}

function agentWorkspaceDate(value, withTime = false) {
  if (!value) return '';
  const date = new Date(typeof value === 'number' ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('zh-CN',
    {year:'numeric',month:'2-digit',day:'2-digit',...(withTime?{hour:'2-digit',minute:'2-digit'}:{})}).format(date);
}

function AgentTextArea({active=true,value,rows=3,...props}) {
  const field=React.useRef(null);
  React.useLayoutEffect(()=>{
    const node=field.current;
    if(!active || !node)return;
    const fit=()=>{
      if(!node.getClientRects().length)return;
      const style=getComputedStyle(node);
      const minimum=Number(rows)*parseFloat(style.lineHeight)+parseFloat(style.paddingTop)+parseFloat(style.paddingBottom)+2;
      node.style.height='auto';
      node.style.height=`${Math.min(280,Math.max(minimum,node.scrollHeight+2))}px`;
    };
    fit();
    let width=node.parentElement.getBoundingClientRect().width;
    const observer=typeof ResizeObserver==='function'?new ResizeObserver(entries=>{
      const next=entries[0]?.contentRect.width;
      if(next!==undefined && Math.abs(next-width)>1){width=next;fit();}
    }):null;
    observer?.observe(node.parentElement);
    window.addEventListener('resize',fit);
    return()=>{observer?.disconnect();window.removeEventListener('resize',fit);};
  },[value,active,rows]);
  return <textarea ref={field} rows={rows} value={value} {...props}/>;
}

function AgentWorkspaceEditor({agentId, active, onDirtyChange, onBusyChange}) {
  const {useState,useRef,useEffect,useCallback} = React;
  const [section,setSection] = useState('autonomy');
  const [profile,setProfile] = useState(null),[draft,setDraft] = useState(null);
  const [loading,setLoading] = useState(false),[saving,setSaving] = useState(false);
  const [feedback,setFeedback] = useState(null),[memoryDirty,setMemoryDirty] = useState(false);
  const [memoryBusy,setMemoryBusy] = useState(false),[placesBusy,setPlacesBusy] = useState(false);
  const busyCallback=useRef(onBusyChange);busyCallback.current=onBusyChange;
  useEffect(()=>{busyCallback.current?.(saving || memoryBusy || placesBusy);},[saving,memoryBusy,placesBusy]);
  useEffect(()=>()=>busyCallback.current?.(false),[]);
  const [growth,setGrowth] = useState(null),[growthError,setGrowthError] = useState('');
  const loaded=useRef(false),mounted=useRef(true),pendingSave=useRef(false),pendingLoad=useRef(false),pendingGrowth=useRef(false),dirtyCallback=useRef(onDirtyChange);
  dirtyCallback.current=onDirtyChange;
  useEffect(()=>()=>{mounted.current=false;dirtyCallback.current?.(false);},[]);
  const profileDirty=Boolean(profile && draft && JSON.stringify(draft)!==JSON.stringify(agentProfileDraft(profile)));
  const dirty=profileDirty || memoryDirty;
  useEffect(()=>{dirtyCallback.current?.(dirty);},[dirty]);
  useEffect(()=>{
    if(!dirty)return;
    const warn=event=>{event.preventDefault();event.returnValue='';};
    window.addEventListener('beforeunload',warn);
    return()=>window.removeEventListener('beforeunload',warn);
  },[dirty]);

  const loadProfile=useCallback(async()=>{
    if(pendingSave.current || pendingLoad.current)return;
    pendingLoad.current=true;loaded.current=true;setLoading(true);setFeedback(null);
    try{
      const value=await apiClient.request(`/api/agents/${encodeURIComponent(agentId)}/personality`);
      if(!mounted.current)return;
      setProfile(value);setDraft(agentProfileDraft(value));
      setAgentDisplayNames({[agentId]:value.name});
    }catch(error){if(mounted.current)setFeedback({tone:'error',text:apiErrorText(error,'智能体配置暂时无法读取，请重试')});}
    finally{pendingLoad.current=false;if(mounted.current)setLoading(false);}
  },[agentId]);
  useEffect(()=>{if(active && !loaded.current)void loadProfile();},[active,loadProfile]);
  const loadGrowth=useCallback(async()=>{
    if(pendingGrowth.current)return;
    pendingGrowth.current=true;
    setGrowthError('');
    try{
      const value=await apiClient.request(`/api/agents/${encodeURIComponent(agentId)}/growth`);
      if(mounted.current)setGrowth(value);
    }catch(error){if(mounted.current)setGrowthError(apiErrorText(error,'成长记录暂时无法读取，请重试'));}
    finally{pendingGrowth.current=false;}
  },[agentId]);
  useEffect(()=>{if(active && section==='growth' && profile?.growth_supported && !growth && !growthError)void loadGrowth();},
    [active,section,profile?.growth_supported,growth,growthError,loadGrowth]);

  const save=async event=>{
    event.preventDefault();
    if(!profile || !draft || !profileDirty || pendingSave.current)return;
    if(!draft.name.trim() || !draft.prompt.trim()){
      setFeedback({tone:'error',text:'请填写名字和人格描述后保存'});return;
    }
    pendingSave.current=true;setSaving(true);setFeedback(null);
    const body={name:draft.name.trim(),prompt:draft.prompt.trim(),autonomy_prompt:draft.autonomy_prompt.trim(),
      traits:draft.traits,revision:profile.revision,...(profile.growth_supported?{growth:draft.growth}:{})};
    try{
      const value=await apiClient.request(`/api/agents/${encodeURIComponent(agentId)}/personality`,{method:'PUT',body});
      if(!mounted.current)return;
      setProfile(value);setDraft(agentProfileDraft(value));setAgentDisplayNames({[agentId]:value.name});
      setFeedback({tone:'ok',text:'已保存'});
    }catch(error){if(mounted.current)setFeedback({tone:'error',conflict:error?.status===409,
      text:error?.status===409?'配置已在其他窗口更新，当前输入已保留。请保留需要的内容后重新加载。'
        :apiErrorText(error,'保存失败，输入已保留，请重试')});}
    finally{pendingSave.current=false;if(mounted.current)setSaving(false);}
  };
  const change=(key,value)=>{setDraft(previous=>({...previous,[key]:value}));setFeedback(null);};
  const sections=[['autonomy','自主倾向'],['profile','人格'],['memory','记忆'],
    ...(profile?.growth_supported?[['growth','成长']]:[]),...(agentId==='go2'?[['places','地点']]:[])];
  const formId=`agent-profile-form-${agentId}`;
  const profileSection=['autonomy','profile','growth'].includes(section);
  const specs=profile?.trait_specs || {};
  return <section className="agent-workspace" aria-label="智能体编辑" data-agent-id={agentId}>
    <nav className="agent-workspace__nav" aria-label="智能体分类">
      {sections.map(([id,label])=><button key={id} type="button" aria-pressed={section===id}
        aria-controls={`agent-section-${agentId}-${id}`} onClick={()=>setSection(id)}>
        <strong>{label}</strong>
      </button>)}
    </nav>
    <div className="agent-workspace__main" data-profile-section={profileSection}>
      <div className="agent-workspace__content" aria-busy={loading}>
        {!profile && loading && <p className="agent-workspace__empty" role="status">正在读取智能体配置…</p>}
        {!profile && !loading && <button type="button" className="btn" onClick={loadProfile}>重新加载</button>}
        {profile && draft && <form id={formId} className="agent-profile-form" {...window.ssmInputAttributes.form} onSubmit={save} hidden={!profileSection}>
          <fieldset disabled={saving || loading}>
            <section id={`agent-section-${agentId}-autonomy`} hidden={section!=='autonomy'}>
              <label className="agent-workspace__field" htmlFor={`agent-autonomy-${agentId}`}><strong>自主指引</strong></label>
              <AgentTextArea id={`agent-autonomy-${agentId}`} {...window.ssmInputAttributes.multiline} rows={3} maxLength="4000" active={active && section==='autonomy'}
                value={draft.autonomy_prompt} onChange={event=>change('autonomy_prompt',event.target.value)}
                placeholder="例如：多留意环境变化，少主动打断。"/>
              <AgentTraitFields agentId={agentId} specs={specs} traits={draft.traits} category="autonomy"
                onChange={(key,value)=>change('traits',{...draft.traits,[key]:value})}/>
            </section>
            <section id={`agent-section-${agentId}-profile`} hidden={section!=='profile'}>
              <label className="agent-workspace__field" htmlFor={`agent-name-${agentId}`}><strong>名字</strong></label>
              <input id={`agent-name-${agentId}`} {...window.ssmInputAttributes.text} type="text" maxLength="24"
                value={draft.name} onChange={event=>change('name',event.target.value)} placeholder="给智能体起个名字"/>
              <label className="agent-workspace__field" htmlFor={`agent-persona-${agentId}`}><strong>人格描述</strong></label>
              <AgentTextArea id={`agent-persona-${agentId}`} {...window.ssmInputAttributes.multiline} rows={4} maxLength="4000" active={active && section==='profile'}
                value={draft.prompt} onChange={event=>change('prompt',event.target.value)} placeholder="描述它的个性，以及与你相处的方式"/>
              <AgentTraitFields agentId={agentId} specs={specs} traits={draft.traits} category="profile"
                onChange={(key,value)=>change('traits',{...draft.traits,[key]:value})}/>
            </section>
            {profile.growth_supported && <section id={`agent-section-${agentId}-growth`} hidden={section!=='growth'}>
              <label className="agent-workspace__check"><input type="checkbox" checked={draft.growth.enabled}
                onChange={event=>change('growth',{...draft.growth,enabled:event.target.checked})}/>
                <span><strong>自动调整特质</strong></span></label>
              <div className="agent-workspace__group"><h3>固定以下特质</h3>
                {Object.entries(specs).map(([key,spec])=><label key={key} className="agent-workspace__check">
                  <input type="checkbox" checked={draft.growth.locked_traits.includes(key)} onChange={event=>change('growth',
                    {...draft.growth,locked_traits:event.target.checked?[...draft.growth.locked_traits,key].sort():draft.growth.locked_traits.filter(item=>item!==key)})}/>
                  <span>{spec.label || key}</span>
                </label>)}
              </div>
              <AgentGrowthRecords data={growth} error={growthError} specs={specs} onRetry={loadGrowth}/>
            </section>}
          </fieldset>
        </form>}
        <div id={`agent-section-${agentId}-memory`} hidden={section!=='memory'}>
          {profile && <AgentMemoryPanel agentId={agentId} active={active && section==='memory'} onDirtyChange={setMemoryDirty} onBusyChange={setMemoryBusy}/>}
        </div>
        {agentId==='go2' && <div id={`agent-section-${agentId}-places`} hidden={section!=='places'}>
          {profile && <AgentPlacesPanel active={active && section==='places'} onBusyChange={setPlacesBusy}/>}
        </div>}
      </div>
      <footer className="agent-workspace__footer" hidden={!profileSection}>
        <div className="agent-workspace__feedback" aria-live="polite">
          {feedback && <p className={`action-feedback action-feedback--${feedback.tone}`} role={feedback.tone==='error'?'alert':'status'}>{feedback.text}</p>}
          {!feedback && profileDirty && <span>有未保存的智能体配置</span>}
        </div>
        {feedback?.conflict && <button type="button" className="btn" disabled={saving} onClick={()=>{
          if(window.confirm('重新加载将放弃尚未保存的智能体配置，继续吗？'))void loadProfile();
        }}>重新加载</button>}
        {profile && <div className="agent-workspace__actions">
          {profileDirty && <button type="button" className="btn" disabled={saving} onClick={()=>{
            setDraft(agentProfileDraft(profile));setFeedback(null);
          }}>放弃修改</button>}
          <button type="submit" form={formId} className="btn btn--accent" disabled={!profileDirty || saving || loading}>
            {saving?'保存中…':'保存修改'}
          </button>
        </div>}
      </footer>
    </div>
  </section>;
}

function AgentTraitFields({agentId,specs,traits,category,onChange}) {
  const fields=Object.entries(specs).filter(([,spec])=>(spec.category || 'autonomy')===category);
  if(!fields.length)return null;
  return <div className="agent-workspace__traits" role="group" aria-label={category==='profile'?'表达偏好':'自主特质'}>
    {fields.map(([key,spec])=>{
      const min=Number(spec.min??0),max=Number(spec.max??100),value=Number(traits[key]??spec.default??min);
      const id=`agent-trait-${agentId}-${key}`;
      return <div className="agent-workspace__trait" key={key}>
        <div className="agent-workspace__trait-head"><label htmlFor={id}><strong>{spec.label || key}</strong></label><output htmlFor={id}>{value}</output></div>
        <input id={id} type="range" min={min} max={max} step="1" value={value} onChange={event=>onChange(key,Number(event.target.value))}/>
        <div className="agent-workspace__scale"><small>{spec.low_label || min}</small><small>{spec.high_label || max}</small></div>
      </div>;
    })}
  </div>;
}

function AgentGrowthRecords({data,error,specs,onRetry}) {
  return <div className="agent-workspace__group agent-growth-records"><h3>成长记录</h3>
    {error?<><p className="action-feedback action-feedback--error" role="alert">{error}</p><button type="button" className="btn" onClick={onRetry}>重新加载记录</button></>
      :!data?<p role="status">正在读取成长记录…</p>:<>
        {data.last_evolved && <p>最近评估：{agentWorkspaceDate(data.last_evolved)}</p>}
        {!data.records?.length && <p className="agent-workspace__empty">暂无成长记录。</p>}
        {data.records?.map((record,index)=><article className="agent-growth-record" key={`${record.date}-${record.revision}-${index}`}>
          <h4>{agentWorkspaceDate(record.recorded_at || record.date)}</h4>
          {record.changes?.length?<ul>{record.changes.map(change=><li key={change.key}><span>{specs[change.key]?.label || change.key}</span>
            <span>{change.before} → {change.after}</span></li>)}</ul>
            :<p>特质未变化。</p>}
          {record.source_summary && <details><summary>查看来源经历</summary>
            {record.source_date && <p>经历日期：{agentWorkspaceDate(record.source_date)}</p>}
            <p className="agent-workspace__prose">{record.source_summary}</p>
          </details>}
        </article>)}
      </>}
  </div>;
}

function AgentMemoryPanel({agentId,active,onDirtyChange,onBusyChange}) {
  const {useState,useEffect,useRef,useCallback}=React;
  const [tab,setTab]=useState('long_term'),[filter,setFilter]=useState('all'),[memory,setMemory]=useState(null),[loading,setLoading]=useState(false);
  const [editor,setEditor]=useState(null),[busy,setBusy]=useState(false),[feedback,setFeedback]=useState(null),[conflict,setConflict]=useState(false);
  const busyCallback=useRef(onBusyChange);busyCallback.current=onBusyChange;
  useEffect(()=>{busyCallback.current?.(busy);},[busy]);
  useEffect(()=>()=>busyCallback.current?.(false),[]);
  const loaded=useRef(false),mounted=useRef(true),pending=useRef(false),pendingLoad=useRef(false),callback=useRef(onDirtyChange),editorRef=useRef(null),editorSnapshot=useRef(null);
  callback.current=onDirtyChange;editorSnapshot.current=editor;
  const dirty=Boolean(editor && (editor.content!==editor.originalContent || editor.kind!==editor.originalKind));
  useEffect(()=>{callback.current?.(dirty);},[dirty]);
  useEffect(()=>()=>{mounted.current=false;callback.current?.(false);},[]);
  useEffect(()=>{if(editor){const frame=requestAnimationFrame(()=>editorRef.current?.querySelector('textarea')?.focus());return()=>cancelAnimationFrame(frame);}},[Boolean(editor),editor?.key]);
  const base=`/api/agents/${encodeURIComponent(agentId)}/memory`;
  const load=useCallback(async()=>{
    if(pending.current || pendingLoad.current)return;
    pendingLoad.current=true;loaded.current=true;setLoading(true);
    try{
      const value=await apiClient.request(base);
      if(!mounted.current)return;
      setMemory(value);setConflict(false);setFeedback(null);
      const previous=editorSnapshot.current;
      if(previous?.key && !value.entries?.some(row=>row.key===previous.key)){
        setFeedback({tone:'error',text:'原记忆已被撤回。输入已保留，请核对后作为新记忆保存。'});
        setEditor({...previous,key:null,originalContent:'',originalKind:'preference'});
      }
    }catch(error){if(mounted.current)setFeedback({tone:'error',text:apiErrorText(error,'长期记忆暂时无法读取，请重试')});}
    finally{pendingLoad.current=false;if(mounted.current)setLoading(false);}
  },[base]);
  useEffect(()=>{if(active && !loaded.current)void load();},[active,load]);
  const begin=entry=>{
    if(dirty && !window.confirm('放弃当前尚未保存的记忆修改？'))return;
    setEditor({key:entry?.key || null,content:entry?.content || '',kind:entry?.kind || 'preference',
      originalContent:entry?.content || '',originalKind:entry?.kind || 'preference'});setFeedback(null);
  };
  const mutate=async(operation,entry)=>{
    if(pending.current || !memory || conflict)return;
    if(operation==='save' && !editor?.content.trim())return;
    if(operation==='delete' && !window.confirm('撤回这条长期记忆？智能体将不再将它作为当前事实或偏好。'))return;
    pending.current=true;setBusy(true);setFeedback(null);
    const key=operation==='delete'?entry.key:editor.key;
    const body={revision:memory.revision,...(operation==='save'?{content:editor.content.trim(),kind:editor.kind}:{})};
    try{
      const receipt=await apiClient.request(base+(key?'/'+encodeURIComponent(key):''),{method:operation==='delete'?'DELETE':key?'PUT':'POST',body});
      if(!mounted.current)return;
      if(receipt.result!=='ok' || !receipt.memory)throw new Error('invalid memory receipt');
      setMemory(receipt.memory);if(operation==='save' || editor?.key===key)setEditor(null);
      setFeedback({tone:'ok',text:operation==='delete'?'已撤回这条记忆':'已保存这条记忆'});
    }catch(error){if(mounted.current){setConflict(error?.status===409);setFeedback({tone:'error',
      text:error?.status===409?'记忆已在其他位置更新。当前输入已保留，请刷新记录后核对。':apiErrorText(error,'记忆修改未保存，请重试')});}}
    finally{pending.current=false;if(mounted.current)setBusy(false);}
  };
  const tabs=[['long_term','长期记忆'],...(agentId==='go2' || agentId==='esp32_desk_led'?[['experience','经历']]:[])];
  const editorForm=()=> <form ref={editorRef} className="agent-memory-editor" {...window.ssmInputAttributes.form} onSubmit={event=>{event.preventDefault();void mutate('save');}}>
    <h3>{editor.key?'编辑记忆':'新增记忆'}</h3>
    <fieldset disabled={busy || loading}>
      <label className="agent-workspace__field" htmlFor={`agent-memory-kind-${agentId}`}><strong>类型</strong></label>
      <select id={`agent-memory-kind-${agentId}`} value={editor.kind} onChange={event=>setEditor({...editor,kind:event.target.value})}>
        <option value="preference">偏好</option><option value="fact">事实</option></select>
      <label className="agent-workspace__field" htmlFor={`agent-memory-content-${agentId}`}><strong>内容</strong></label>
      <AgentTextArea id={`agent-memory-content-${agentId}`} {...window.ssmInputAttributes.multiline} rows={3} maxLength="500"
        active={active && tab==='long_term'} value={editor.content} onChange={event=>setEditor({...editor,content:event.target.value})}/>
    </fieldset>
    <div className="agent-workspace__actions"><button type="button" className="btn" disabled={busy} onClick={()=>setEditor(null)}>取消</button>
      <button type="submit" className="btn btn--accent" disabled={busy || loading || conflict || !editor.content.trim() || !dirty}>{busy?'保存中…':'保存记忆'}</button></div>
  </form>;
  const entries=(memory?.entries || []).filter(entry=>filter==='all' || entry.kind===filter || entry.key===editor?.key);
  return <div className="agent-memory-panel">
    {tabs.length>1 && <nav className="agent-workspace__subnav" aria-label="记忆分类">{tabs.map(([id,label])=><button type="button" key={id}
      aria-pressed={tab===id} onClick={()=>setTab(id)}>{label}</button>)}</nav>}
    <section hidden={tab!=='long_term'}>
      <div className="agent-workspace__section-heading agent-memory-toolbar">
        <nav className="agent-memory-filters" aria-label="记忆筛选">{[['all','全部'],['preference','偏好'],['fact','事实']].map(([key,label])=><button key={key}
          type="button" aria-pressed={filter===key} onClick={()=>setFilter(key)}>{label}</button>)}</nav>
        <div className="agent-workspace__actions"><button type="button" className="btn" onClick={load} disabled={busy || loading}>刷新记录</button>
          <button type="button" className="btn btn--accent" onClick={()=>begin(null)} disabled={busy || loading || !memory || conflict}>新增记忆</button></div>
      </div>
      {feedback && <p className={`action-feedback action-feedback--${feedback.tone}`} role={feedback.tone==='error'?'alert':'status'}>{feedback.text}</p>}
      {loading && !memory && <p role="status" className="agent-workspace__empty">正在读取记忆…</p>}
      {memory && !memory.entries?.length && <p className="agent-workspace__empty">暂无记忆</p>}
      {memory?.entries?.length>0 && !entries.length && <p className="agent-workspace__empty">暂无{filter==='fact'?'事实':'偏好'}记录</p>}
      {editor && !editor.key && editorForm()}
      {entries.map(entry=><article key={entry.key} className="agent-memory-entry">
        {editor?.key===entry.key?editorForm():<>
          <div className="agent-memory-entry__main"><p className="agent-workspace__prose">{entry.content}</p><span className="agent-memory-entry__kind">{entry.kind==='fact'?'事实':'偏好'}</span></div>
          <div className="agent-memory-entry__bottom"><details><summary>详情</summary>
            <div className="agent-memory-entry__meta"><time>{agentWorkspaceDate(entry.updated_at,true)}</time></div>
            {entry.source?.user_text && <p className="agent-workspace__prose">{entry.source.user_text}</p>}
          </details>
          <div className="agent-workspace__actions"><button type="button" className="btn" onClick={()=>begin(entry)} disabled={busy || loading || conflict}>编辑</button>
            <button type="button" className="btn" onClick={()=>mutate('delete',entry)} disabled={busy || loading || conflict}>撤回</button></div></div>
        </>}
      </article>)}
    </section>
    {tabs.length>1 && <div hidden={tab!=='experience'}><AgentExperiencePanel agentId={agentId} active={active && tab==='experience'}/></div>}
  </div>;
}

function AgentExperiencePanel({agentId,active}) {
  const {useState,useEffect,useRef}=React;
  const [data,setData]=useState(null),[error,setError]=useState('');const loaded=useRef(false),mounted=useRef(true);
  useEffect(()=>()=>{mounted.current=false;},[]);
  const load=async()=>{
    loaded.current=true;setError('');
    try{const value=await apiClient.request(agentId==='go2'?'/api/go2/memory':`/api/esp32/${encodeURIComponent(agentId)}/memory`);
      if(mounted.current)setData(value);
    }catch(error){if(mounted.current)setError(apiErrorText(error,'近期经历暂时无法读取，请重试'));}
  };
  useEffect(()=>{if(active && !loaded.current)void load();},[active]);
  if(error)return <><p role="alert" className="action-feedback action-feedback--error">{error}</p><button type="button" className="btn" onClick={load}>重新加载经历</button></>;
  if(!data)return active?<p role="status" className="agent-workspace__empty">正在读取近期经历…</p>:null;
  return <div className="agent-experience-panel">
    <details className="agent-experience-entry"><summary>今天</summary><p className="agent-workspace__prose">{data.today || data.daily_summary || '暂无记录'}</p></details>
    {agentId==='go2'?(data.summaries?.length?data.summaries.map(item=><details className="agent-experience-entry" key={item.date}>
      <summary>{agentWorkspaceDate(item.date)}</summary><p className="agent-workspace__prose">{item.summary}</p></details>):null)
      :(data.episodes?.length?data.episodes.map((entry,index)=><details className="agent-experience-entry" key={`${entry.ts}-${index}`}>
        <summary>{agentWorkspaceDate(entry.ts,true)}</summary><p className="agent-workspace__prose">{entry.detail}</p></details>):null)}
  </div>;
}

function AgentPlacesPanel({active,onBusyChange}) {
  const {useState,useEffect,useRef}=React;
  const [locations,setLocations]=useState(null),[name,setName]=useState(''),[busy,setBusy]=useState(false),[feedback,setFeedback]=useState(null);
  const loaded=useRef(false),pending=useRef(false),mounted=useRef(true);
  const busyCallback=useRef(onBusyChange);busyCallback.current=onBusyChange;
  useEffect(()=>{busyCallback.current?.(busy);},[busy]);
  useEffect(()=>()=>busyCallback.current?.(false),[]);
  useEffect(()=>()=>{mounted.current=false;},[]);
  const load=async()=>{
    loaded.current=true;setFeedback(null);
    try{const value=await apiClient.request('/api/go2/navigation/locations');if(mounted.current)setLocations(Array.isArray(value)?value:[]);return value;}
    catch(error){if(mounted.current)setFeedback({tone:'error',text:apiErrorText(error,'命名地点暂时无法读取，请重试')});return null;}
  };
  useEffect(()=>{if(active && !loaded.current)void load();},[active]);
  const action=async(kind,params)=>{
    if(pending.current)return;
    if(kind==='delete_location' && !window.confirm(`删除地点「${params.name}」？`))return;
    pending.current=true;setBusy(true);setFeedback(null);
    try{
      const receipt=await commandBus.command('go2',kind,params);
      if(!mounted.current)return;
      if(!['ok','accepted'].includes(receipt?.result)){
        setFeedback({tone:'error',text:commandBus.describe(receipt)});return;
      }
      const fresh=await load();if(!mounted.current || !fresh)return;
      const saved=kind==='tag_location'?fresh.some(row=>row.name===params.name):kind==='delete_location'?!fresh.some(row=>row.name===params.name):receipt.result==='ok';
      setFeedback(saved?{tone:'ok',text:kind==='tag_location'?`已保存地点「${params.name}」`:kind==='delete_location'?'已删除地点':'当前位置已设为 home'}
        :{tone:'error',text:'尚未确认地点修改结果，请刷新记录后核对'});
      if(saved && kind==='tag_location')setName('');
    }catch(error){if(mounted.current)setFeedback({tone:'error',text:apiErrorText(error,'地点修改未确认，请刷新记录后核对')});}
    finally{pending.current=false;if(mounted.current)setBusy(false);}
  };
  const coordinate=value=>value!==null && value!==undefined && value!=='' && Number.isFinite(Number(value))?Number(value).toFixed(2):'—';
  return <div className="agent-places-panel"><div className="agent-workspace__section-heading"><h3>已保存地点</h3>
    <button type="button" className="btn" disabled={busy} onClick={load}>刷新地点</button></div>
    {feedback && <p className={`action-feedback action-feedback--${feedback.tone}`} role={feedback.tone==='error'?'alert':'status'}>{feedback.text}</p>}
    {locations===null?<p className="agent-workspace__empty" role="status">{feedback?'地点记录尚未加载。':'正在读取命名地点…'}</p>
      :!locations.length?<p className="agent-workspace__empty">还没有命名地点。让 Go2 位于目标位置后保存。</p>
        :locations.map(location=><article className="agent-place-entry" key={location.name}><div><strong>{location.name}</strong>
          <small>X {coordinate(location.x)} · Y {coordinate(location.y)} · 朝向 {coordinate(location.heading)}</small></div>
          <button type="button" className="btn" disabled={busy} onClick={()=>action('delete_location',{name:location.name})}>删除</button></article>)}
    <form className="agent-place-form" {...window.ssmInputAttributes.form} onSubmit={event=>{event.preventDefault();if(name.trim())void action('tag_location',{name:name.trim()});}}>
      <label className="agent-workspace__field" htmlFor="agent-place-name"><strong>保存当前位置</strong></label>
      <div><input id="agent-place-name" {...window.ssmInputAttributes.text} type="text" maxLength="48" value={name} disabled={busy}
        onChange={event=>setName(event.target.value)} placeholder="地点名称，如：窗边"/>
        <button type="submit" className="btn btn--accent" disabled={busy || !name.trim()}>{busy?'处理中…':'保存地点'}</button></div>
    </form>
    <button type="button" className="btn" disabled={busy} onClick={()=>action('set_home',{})}>将当前位置设为 home</button>
  </div>;
}

window.AgentWorkspace=AgentWorkspace;
