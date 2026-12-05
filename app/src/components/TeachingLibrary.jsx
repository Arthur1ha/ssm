/* Device definitions stay separate from the two editable resource types. */
function TeachingLibrary({training,policies,canEdit=false,target,responseSelection,responseDraftName,activeView='behavior',draftName,onNavigate,onRemove,onRename,onRemoveDraft,onRemoveResponse}) {
  const [expanded,setExpanded]=React.useState(true);
  const [menu,setMenu]=React.useState(null);
  const [menuPosition,setMenuPosition]=React.useState({left:0,top:0});
  const [renaming,setRenaming]=React.useState(null);
  const [name,setName]=React.useState('');
  const [removing,setRemoving]=React.useState(null);
  const [removeError,setRemoveError]=React.useState('');
  const root=React.useRef(null),menuRef=React.useRef(null),renameActive=React.useRef(null),pending=React.useRef(false);
  const contentId=React.useId();
  const responseActive=activeView==='response';
  const catalog=policies?.catalog || training.catalog;
  const responses=(policies?.policies || []).filter(item=>item.desired_status!=='removed');
  React.useEffect(()=>{
    if(!menu)return;
    const close=event=>{if(!root.current?.contains(event.target) && !menuRef.current?.contains(event.target))setMenu(null);};
    const hide=()=>setMenu(null);
    document.addEventListener('pointerdown',close);
    window.addEventListener('resize',hide);window.addEventListener('scroll',hide,true);
    return()=>{document.removeEventListener('pointerdown',close);window.removeEventListener('resize',hide);window.removeEventListener('scroll',hide,true);};
  },[menu]);
  const removeEntry=async(entry,navigation)=>{
    if(!canEdit || pending.current)return;
    const key=navigation.kind==='response'?`response:${entry.policy_id || 'draft'}`:entry.teaching_id || navigation.behaviorId || navigation.id || 'draft';
    pending.current=true;setRemoving(key);setRemoveError('');
    try{
      const result=navigation.kind==='response'?await onRemoveResponse(entry.policy_id?entry:null)
        :entry.teaching_id?await (onRemove || training.remove)(entry):await onRemoveDraft?.(navigation);
      if(result===false)throw new Error('删除失败，请重试');
      setMenu(null);setRenaming(null);
    }catch(error){setRemoveError(error.message || '删除失败，请重试');}
    finally{pending.current=false;setRemoving(null);}
  };
  const records=(training.records || []).filter(record=>record.desired_status!=='removed')
    .sort((a,b)=>(b.updated_at || b.created_at || 0)-(a.updated_at || a.created_at || 0)
      || a.teaching_id.localeCompare(b.teaching_id));
  const bundle=(training.proposals || []).find(item=>item.proposal_id===target?.proposal_id && trainingProposalOpen(item));
  const proposals=(bundle?.behaviors || []).filter(item=>item.operation!=='remove')
    .map(item=>trainingProposalBehavior(bundle,(item.after || item.before).teaching_id));
  const newProposals=proposals.filter(item=>!records.some(record=>record.teaching_id===item.teaching_id));
  const navigate=navigation=>{setMenu(null);setRemoveError('');onNavigate(navigation);};
  const behaviorNavigation=id=>{
    const proposal=proposals.find(item=>item.teaching_id===id);
    return proposal?{kind:'proposal',id:proposal.proposal_id,behaviorId:id}:{kind:'record',id};
  };
  const uses=id=>responses.filter(policy=>policy.definition?.candidates?.some(candidate=>candidate.teaching_id===id));
  const toggleMenu=(event,key)=>{
    const rect=event.currentTarget.getBoundingClientRect();
    setMenuPosition({left:Math.max(6,Math.min(rect.right+6,window.innerWidth-196)),top:Math.max(6,Math.min(rect.top,window.innerHeight-150))});
    setMenu(menu===key?null:key);setRenaming(null);setRemoveError('');
  };
  const renderResponse=policy=>{
    const id=policy?.policy_id,key=`response:${id || 'draft'}`;
    const selected=responseActive && responseSelection?.policy_id===(id || null);
    const label=selected?responseDraftName || policy?.name || '新的事件响应':policy?.name || responseDraftName || '新的事件响应';
    const navigation=id?{kind:'response',id}:{kind:'response',resume:true};
    const eventText=policy?trainingSharedEventText(policy.definition?.trigger,catalog) || '触发事件待同步':'';
    const candidates=policy?.definition?.candidates || [];
    return <div key={key} className="teaching-library__row" data-response-library-row={id || 'draft'} aria-busy={removing===key}>
      <button type="button" data-response-library-item={id || undefined} data-response-library-draft={id?undefined:'true'}
        className={'teaching-library__entry'+(selected?' is-selected':'')}
        aria-label={'打开事件响应：'+label} aria-pressed={selected} disabled={removing===key}
        onClick={()=>navigate(navigation)}>
        <span>{label}</span>{policy && <small className="teaching-library__summary" title={eventText}>{eventText}</small>}
        {policy && <small>{ResponsePolicies.modes[policy.definition.mode]}{policy.desired_status==='disabled'?' · 已停用':''}</small>}
      </button>
      {canEdit && <button type="button" className="teaching-library__more" aria-label={'管理事件响应：'+label}
        aria-haspopup="menu" aria-expanded={menu===key} disabled={!!removing || policies?.busy}
        onClick={event=>toggleMenu(event,key)}>…</button>}
      {policy && <div className="teaching-library__relations" aria-label={label+'的候选行为'}>
        {candidates.map(candidate=>{
          const behavior=records.find(record=>record.teaching_id===candidate.teaching_id);
          return <button type="button" key={candidate.teaching_id} className="teaching-library__relation"
            data-response-behavior-link={candidate.teaching_id} disabled={!behavior || !!removing}
            aria-label={behavior?'查看关联行为：'+behavior.name+(behavior.desired_status==='disabled'?'（已停用）':''):'关联行为不可用'}
            onClick={()=>navigate(behaviorNavigation(candidate.teaching_id))}>
            <span aria-hidden="true">↳</span><span>{behavior?behavior.name+(behavior.desired_status==='disabled'?' · 已停用':''):'关联行为不可用'}</span>
          </button>;
        })}
        {!candidates.length && <span className="teaching-library__relation-empty">尚未选择行为</span>}
      </div>}
      {menu===key && canEdit && ReactDOM.createPortal(<div ref={menuRef} className="teaching-library__menu" style={menuPosition} role="menu" aria-label={label+'的操作'}
        onKeyDown={event=>{if(event.key==='Escape')setMenu(null);}}>
        <p className="teaching-library__menu-note">删除此响应会保留关联行为。</p>
        <button type="button" role="menuitem" onClick={()=>{setMenu(null);onNavigate(navigation);}}>编辑</button>
        <button type="button" role="menuitem" className="teaching-library__delete" data-response-delete={id || 'draft'}
          disabled={!!removing || policies?.busy} aria-label={'删除事件响应：'+label}
          onClick={()=>removeEntry(policy || {},{kind:'response',id})}>删除</button>
      </div>,document.body)}
    </div>;
  };
  const renderEntry=(entry,navigation,{selected=false,draft=false,projection=entry}={})=>{
    const key=entry.teaching_id || navigation.behaviorId || navigation.id || 'draft',label=entry.name || '新的行为';
    const summary=projection.definition?ResponsePolicies.actionText(projection,catalog):'';
    const references=entry.teaching_id?uses(entry.teaching_id):[];
    const finishRename=()=>{
      if(renameActive.current!==key)return;
      renameActive.current=null;const next=name.trim();
      if(next && next!==label)onRename?.(navigation,next);setRenaming(null);
    };
    return <div key={key} className="teaching-library__row" data-teaching-library-row={key}
      aria-busy={removing===key} onKeyDown={event=>{if(event.key==='Escape'){setMenu(null);setRenaming(null);}}}>
      {renaming===key?<input autoFocus className="teaching-library__entry teaching-library__rename" aria-label="教导名称"
        value={name} maxLength={120} onFocus={event=>event.target.select()} onChange={event=>setName(event.target.value)}
        onBlur={finishRename} onKeyDown={event=>{
          if(event.key==='Enter'){event.preventDefault();finishRename();}
          if(event.key==='Escape'){event.preventDefault();event.stopPropagation();renameActive.current=null;setRenaming(null);}
        }}/>:<button type="button" className={'teaching-library__entry'+(selected?' is-selected':'')}
        data-teaching-library-item={draft?undefined:key} data-teaching-library-draft={draft?'true':undefined}
      aria-label={'打开行为：'+label} aria-pressed={selected} title={label} disabled={removing===key}
        onClick={()=>navigate(draft?{...navigation,resume:true}:navigation)}><span>{label}</span>
        {summary && <small className="teaching-library__summary" title={summary}>{summary}</small>}
        {entry.desired_status==='disabled' && <small>已停用</small>}</button>}
      {canEdit && <button type="button" className="teaching-library__more" aria-label={'管理教导：'+label}
        aria-haspopup="menu" aria-expanded={menu===key} disabled={!!removing}
        onClick={event=>toggleMenu(event,key)}>…</button>}
      {references.length>0 && <div className="teaching-library__relations" aria-label={label+'被以下事件响应引用'}>
        <span className="teaching-library__relation-label">用于 {references.length} 条响应</span>
        {references.map(policy=><button type="button" key={policy.policy_id} className="teaching-library__relation"
          data-behavior-response-link={policy.policy_id} disabled={!!removing}
          aria-label={'查看引用此行为的事件响应：'+policy.name}
          onClick={()=>navigate({kind:'response',id:policy.policy_id})}>
          <span aria-hidden="true">↗</span><span>{policy.name}{policy.desired_status==='disabled'?' · 已停用':''}</span>
        </button>)}
      </div>}
      {menu===key && canEdit && ReactDOM.createPortal(<div ref={menuRef} className="teaching-library__menu" style={menuPosition} role="menu" aria-label={label+'的操作'}
        onKeyDown={event=>{if(event.key==='Escape')setMenu(null);}}>
        {references.length>0 && <p className="teaching-library__menu-note">此行为被 {references.length} 条事件响应引用。</p>}
        <button type="button" role="menuitem" onClick={()=>{renameActive.current=key;setRenaming(key);setName(label);setMenu(null);}}>重命名</button>
        <button type="button" role="menuitem" className="teaching-library__delete" data-teaching-delete={key}
          aria-label={'删除教导：'+label} onClick={()=>removeEntry(entry,navigation)}>删除</button>
      </div>,document.body)}
    </div>;
  };
  return <nav ref={root} className={'teaching-library'+(expanded?' is-expanded':' is-collapsed')} aria-label="编排资源">
    <button type="button" className="teaching-library__toggle" aria-label={expanded?'收起编排资源':'展开编排资源'}
      aria-expanded={expanded} aria-controls={contentId} title={expanded?'收起编排资源':'展开编排资源'}
      onClick={()=>setExpanded(value=>!value)}>
      <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="m6 3 5 5-5 5"/></svg>
      {expanded && <span>编排资源</span>}
    </button>
    <div id={contentId} className="teaching-library__content" hidden={!expanded}>
      <button type="button" className={'teaching-library__entry teaching-library__base'+(!responseActive && !target?' is-selected':'')}
        aria-pressed={!responseActive && !target} onClick={()=>onNavigate({kind:'base'})}>
        <span>基础状态机</span></button>
      <div className="teaching-library__list">
        <section className="teaching-library__group" aria-label="事件响应资源">
          <span className="teaching-library__group-label">事件响应 <span>{responses.length+(responseSelection && !responseSelection.policy_id?1:0)}</span></span>
          {responses.map(renderResponse)}
          {responseSelection && !responseSelection.policy_id && renderResponse(null)}
          {policies?.error && <p className="teaching-library__error" role="alert">{policies.error}</p>}
          {canEdit && <button type="button" className="teaching-library__entry teaching-library__new" data-response-library-new
            onClick={()=>onNavigate({kind:'response',fresh:true})}>＋ 新建事件响应</button>}
        </section>
        <section className="teaching-library__group" aria-label="行为资源">
        <span className="teaching-library__group-label">行为库 <span>{records.length}</span></span>
        {records.map(record=>{
          const proposal=proposals.find(item=>item.teaching_id===record.teaching_id);
          const pending=!!proposal,selected=!responseActive && (target?.teaching_id===record.teaching_id || pending && target?.behavior_id===record.teaching_id);
          const navigation=pending?{kind:'proposal',id:proposal.proposal_id,behaviorId:record.teaching_id}:{kind:'record',id:record.teaching_id};
          return renderEntry({...record,name:selected && draftName?draftName:pending?proposal.after?.name:record.name},navigation,
            {selected,projection:pending?proposal.after:record});
        })}
        {newProposals.map(proposal=>renderEntry({name:target?.behavior_id===proposal.teaching_id?draftName || proposal.after?.name:proposal.after?.name},
          {kind:'proposal',id:proposal.proposal_id,behaviorId:proposal.teaching_id},
          {selected:!responseActive && target?.behavior_id===proposal.teaching_id,projection:proposal.after}))}
        {target?.draft && renderEntry({name:draftName},{kind:'new'},{selected:!responseActive,draft:true})}
        {canEdit && <button type="button" className="teaching-library__entry teaching-library__new" aria-label="新建行为"
          onClick={()=>onNavigate({kind:'new',reusable:true,name:'新的行为'})}>＋ 新建行为</button>}
        </section>
      </div>
      {removeError && <p className="teaching-library__error" role="alert">{removeError}</p>}
    </div>
  </nav>;
}
window.TeachingLibrary=TeachingLibrary;
