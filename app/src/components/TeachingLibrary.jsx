/* Names and explicit management actions for the same saved teachings. */
function TeachingLibrary({training,canEdit=false,target,draftName,onNavigate,onRemove,onRename,onRemoveDraft}) {
  const [expanded,setExpanded]=React.useState(false);
  const [menu,setMenu]=React.useState(null);
  const [menuPosition,setMenuPosition]=React.useState({left:0,top:0});
  const [renaming,setRenaming]=React.useState(null);
  const [name,setName]=React.useState('');
  const [removing,setRemoving]=React.useState(null);
  const [removeError,setRemoveError]=React.useState('');
  const root=React.useRef(null),menuRef=React.useRef(null),renameActive=React.useRef(null),pending=React.useRef(false);
  const contentId=React.useId();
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
    const key=entry.teaching_id || navigation.behaviorId || navigation.id || 'draft';
    pending.current=true;setRemoving(key);setRemoveError('');
    try{
      const result=entry.teaching_id?await (onRemove || training.remove)(entry):await onRemoveDraft?.(navigation);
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
  const renderEntry=(entry,navigation,{selected=false,draft=false}={})=>{
    const key=entry.teaching_id || navigation.behaviorId || navigation.id || 'draft',label=entry.name || '新的行为';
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
        aria-label={'打开教导：'+label} aria-pressed={selected} title={label} disabled={removing===key}
        onClick={()=>{setMenu(null);setRemoveError('');if(!draft)onNavigate(navigation);}}><span>{label}</span></button>}
      {canEdit && <button type="button" className="teaching-library__more" aria-label={'管理教导：'+label}
        aria-haspopup="menu" aria-expanded={menu===key} disabled={!!removing}
        onClick={event=>{
          const rect=event.currentTarget.getBoundingClientRect();
          setMenuPosition({left:Math.min(rect.right+6,window.innerWidth-116),top:Math.max(6,Math.min(rect.top,window.innerHeight-82))});
          setMenu(menu===key?null:key);setRenaming(null);
        }}>…</button>}
      {menu===key && canEdit && ReactDOM.createPortal(<div ref={menuRef} className="teaching-library__menu" style={menuPosition} role="menu" aria-label={label+'的操作'}
        onKeyDown={event=>{if(event.key==='Escape')setMenu(null);}}>
        <button type="button" role="menuitem" onClick={()=>{renameActive.current=key;setRenaming(key);setName(label);setMenu(null);}}>重命名</button>
        <button type="button" role="menuitem" className="teaching-library__delete" data-teaching-delete={key}
          aria-label={'删除教导：'+label} onClick={()=>removeEntry(entry,navigation)}>删除</button>
      </div>,document.body)}
    </div>;
  };
  return <nav ref={root} className={'teaching-library'+(expanded?' is-expanded':' is-collapsed')} aria-label="教导导航">
    <button type="button" className="teaching-library__toggle" aria-label={expanded?'收起教导导航':'展开教导导航'}
      aria-expanded={expanded} aria-controls={contentId} title={expanded?'收起教导导航':'展开教导导航'}
      onClick={()=>setExpanded(value=>!value)}>
      <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="m6 3 5 5-5 5"/></svg>
      {expanded && <span>教导</span>}
    </button>
    <div id={contentId} className="teaching-library__content" hidden={!expanded}>
      <button type="button" className={'teaching-library__entry teaching-library__base'+(!target?' is-selected':'')}
        aria-pressed={!target} onClick={()=>onNavigate({kind:'base'})}>基础状态机</button>
      <div className="teaching-library__list">
        {!!records.length && <span className="teaching-library__group-label">行为</span>}
        {records.map(record=>{
          const proposal=proposals.find(item=>item.teaching_id===record.teaching_id);
          const pending=!!proposal,selected=target?.teaching_id===record.teaching_id || pending && target?.behavior_id===record.teaching_id;
          const navigation=pending?{kind:'proposal',id:proposal.proposal_id,behaviorId:record.teaching_id}:{kind:'record',id:record.teaching_id};
          return renderEntry({...record,name:selected && draftName?draftName:pending?proposal.after?.name:record.name},navigation,{selected});
        })}
        {newProposals.map(proposal=>renderEntry({name:target?.behavior_id===proposal.teaching_id?draftName || proposal.after?.name:proposal.after?.name},
          {kind:'proposal',id:proposal.proposal_id,behaviorId:proposal.teaching_id},{selected:target?.behavior_id===proposal.teaching_id}))}
        {target?.draft && renderEntry({name:draftName},{kind:'new'},{selected:true,draft:true})}
      </div>
      {removeError && <p className="teaching-library__error" role="alert">{removeError}</p>}
      {canEdit && <button type="button" className="teaching-library__entry teaching-library__new" aria-label="新建行为"
        onClick={()=>onNavigate({kind:'new',reusable:true,name:'新的行为'})}>＋ 新建行为</button>}
    </div>
  </nav>;
}
window.TeachingLibrary=TeachingLibrary;
