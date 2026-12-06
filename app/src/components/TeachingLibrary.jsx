/* The rail exposes device definitions, complete workboards and shared behaviors. */
function TeachingLibrary({training,policies,workboards,canEdit=false,target,responseSelection,activeView='behavior',draftName,onNavigate,onRemove,onRename,onRemoveDraft}) {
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
  const responses=(policies?.policies || []).filter(item=>item.desired_status!=='removed');
  const boards=workboards?.boards || [];
  const assigned=new Set(boards.flatMap(board=>board.policy_ids));
  const projected=workboards?.loaded?responses.filter(policy=>!assigned.has(policy.policy_id)):[];
  const policyNavigation=id=>{
    const board=boards.find(board=>board.policy_ids.includes(id));
    return board?{kind:'board',id:board.board_id,policyId:id}:{kind:'board',policyId:id,projection:true};
  };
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
  const records=(training.records || []).filter(record=>record.desired_status!=='removed' && !workboards?.ownedBehaviorIds?.includes(record.teaching_id))
    .sort((a,b)=>(b.updated_at || b.created_at || 0)-(a.updated_at || a.created_at || 0)
      || a.teaching_id.localeCompare(b.teaching_id));
  const bundle=(training.proposals || []).find(item=>item.proposal_id===target?.proposal_id && trainingProposalOpen(item));
  const proposals=(bundle?.behaviors || []).filter(item=>item.operation!=='remove' && !item.board_id)
    .map(item=>trainingProposalBehavior(bundle,(item.after || item.before).teaching_id));
  const newProposals=proposals.filter(item=>!records.some(record=>record.teaching_id===item.teaching_id));
  const navigate=navigation=>{setMenu(null);setRemoveError('');onNavigate(navigation);};
  const behaviorNavigation=id=>{
    const proposal=proposals.find(item=>item.teaching_id===id);
    return proposal?{kind:'proposal',id:proposal.proposal_id,behaviorId:id}:{kind:'record',id};
  };
  const recordIndex=new Map((training.records || []).map(record=>[record.teaching_id,record]));
  const boardBehaviors=board=>{
    const found=[],visited=new Set(),owned=new Set(workboards?.ownedBehaviorIds || []);
    const visit=id=>{
      if(!id || visited.has(id))return;visited.add(id);
      const record=recordIndex.get(id);if(!record || record.desired_status==='removed')return;
      if(id!==board.behavior_id && !owned.has(id))found.push(record);
      for(const edge of record.definition?.graph?.transitions || [])if(edge.behavior)visit(edge.behavior.teaching_id);
    };
    if(board.behavior_id)visit(board.behavior_id);
    else for(const policy of responses.filter(policy=>board.policy_ids.includes(policy.policy_id)))
      for(const candidate of policy.definition?.candidates || [])visit(candidate.teaching_id);
    return found;
  };
  const toggleMenu=(event,key)=>{
    const rect=event.currentTarget.getBoundingClientRect();
    setMenuPosition({left:Math.max(6,Math.min(rect.right+6,window.innerWidth-196)),top:Math.max(6,Math.min(rect.top,window.innerHeight-150))});
    setMenu(menu===key?null:key);setRenaming(null);setRemoveError('');
  };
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
      aria-label={'打开行为：'+label} aria-pressed={selected} title={label} disabled={removing===key}
        onClick={()=>navigate(draft?{...navigation,resume:true}:navigation)}><span>{label}</span>
        {entry.desired_status==='disabled' && <small>已停用</small>}</button>}
      {canEdit && <button type="button" className="teaching-library__more" aria-label={'管理教导：'+label}
        aria-haspopup="menu" aria-expanded={menu===key} disabled={!!removing}
        onClick={event=>toggleMenu(event,key)}>…</button>}
      {menu===key && canEdit && ReactDOM.createPortal(<div ref={menuRef} className="teaching-library__menu" style={menuPosition} role="menu" aria-label={label+'的操作'}
        onKeyDown={event=>{if(event.key==='Escape')setMenu(null);}}>
        <button type="button" role="menuitem" onClick={()=>{renameActive.current=key;setRenaming(key);setName(label);setMenu(null);}}>重命名</button>
        <button type="button" role="menuitem" className="teaching-library__delete" data-teaching-delete={key}
          aria-label={'删除教导：'+label} onClick={()=>removeEntry(entry,navigation)}>删除</button>
      </div>,document.body)}
    </div>;
  };
  const renderBoard=(board,navigation,selected,projection=false)=>{
    const key=board.board_id || 'policy:'+navigation.policyId;
    const references=boardBehaviors(board);
    return <div key={key} className="teaching-library__row" data-workboard-library-row={key}>
      <button type="button" data-workboard-library-item={key} data-workboard-policy-projection={projection?navigation.policyId:undefined}
        className={'teaching-library__entry'+(selected?' is-selected':'')}
        aria-label={'打开白板：'+board.name} aria-pressed={selected}
        onClick={()=>navigate(navigation)}><span>{board.name}</span></button>
      {canEdit && <button type="button" className="teaching-library__more" aria-label={'管理白板：'+board.name}
        aria-haspopup="menu" aria-expanded={menu===key} onClick={event=>toggleMenu(event,key)}>…</button>}
      {references.length>0 && <div className="teaching-library__relations" aria-label={board.name+'引用的行为'}>
        {references.map(record=><button type="button" key={record.teaching_id} className="teaching-library__relation"
          data-workboard-behavior-link={record.teaching_id} aria-label={'打开行为：'+record.name}
          onClick={()=>navigate(behaviorNavigation(record.teaching_id))}>{record.name}</button>)}
      </div>}
      {menu===key && canEdit && ReactDOM.createPortal(<div ref={menuRef} className="teaching-library__menu" style={menuPosition} role="menu" aria-label={board.name+'的操作'}
        onKeyDown={event=>{if(event.key==='Escape')setMenu(null);}}>
        <button type="button" role="menuitem" className="teaching-library__delete" data-workboard-delete={key}
          onClick={()=>navigate({...navigation,action:'delete'})}>删除</button>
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
        <section className="teaching-library__group" aria-label="我的白板">
          <span className="teaching-library__group-label">我的白板 <span>{boards.length+projected.length}</span></span>
          {boards.map(board=>renderBoard(board,{kind:'board',id:board.board_id},responseActive && responseSelection?.board_id===board.board_id))}
          {projected.map(policy=>renderBoard({...policy,policy_ids:[policy.policy_id]},policyNavigation(policy.policy_id),
            responseActive && !!responseSelection?.projection && responseSelection.policy_id===policy.policy_id,true))}
          {responseActive && responseSelection?.workboard && !responseSelection.board_id && !responseSelection.projection && <span className="teaching-library__entry is-selected">新的白板</span>}
          {workboards?.error && <p className="teaching-library__error" role="alert">{workboards.error}</p>}
          {canEdit && <button type="button" className="teaching-library__entry teaching-library__new" aria-label="新建白板"
            onClick={()=>navigate({kind:'board',fresh:true})}>＋ 新建白板</button>}
        </section>
        <section className="teaching-library__group" aria-label="行为资源">
        <span className="teaching-library__group-label">行为库 <span>{records.length}</span></span>
        {records.map(record=>{
          const proposal=proposals.find(item=>item.teaching_id===record.teaching_id);
          const pending=!!proposal,selected=!responseActive && (target?.teaching_id===record.teaching_id || pending && target?.behavior_id===record.teaching_id);
          const navigation=pending?{kind:'proposal',id:proposal.proposal_id,behaviorId:record.teaching_id}:{kind:'record',id:record.teaching_id};
          return renderEntry({...record,name:selected && draftName?draftName:pending?proposal.after?.name:record.name},navigation,
            {selected});
        })}
        {newProposals.map(proposal=>renderEntry({name:target?.behavior_id===proposal.teaching_id?draftName || proposal.after?.name:proposal.after?.name},
          {kind:'proposal',id:proposal.proposal_id,behaviorId:proposal.teaching_id},
          {selected:!responseActive && target?.behavior_id===proposal.teaching_id}))}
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
