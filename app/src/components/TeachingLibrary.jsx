/* A horizontal gesture only reveals deletion; the original API still owns removal. */
function TeachingLibrarySwipeRow({canEdit=false,busy=false,label,kind,onRemove,deleteProps={},children,relations,...rowProps}) {
  const [open,setOpen]=React.useState(false),[offset,setOffset]=React.useState(null);
  const gesture=React.useRef(null),suppressUntil=React.useRef(0),root=React.useRef(null);
  const width=64;
  const reset=()=>{gesture.current=null;setOffset(null);};
  const close=()=>{setOpen(false);reset();};
  React.useEffect(()=>{
    if(!canEdit)close();
  },[canEdit]);
  React.useEffect(()=>{
    if(!open)return;
    const dismiss=event=>{if(!root.current?.contains(event.target))close();};
    document.addEventListener('pointerdown',dismiss);
    return()=>document.removeEventListener('pointerdown',dismiss);
  },[open]);
  const finish=event=>{
    const start=gesture.current;
    if(!start || start.pointerId!==event.pointerId)return;
    if(start.drag){
      setOpen(Math.max(-width,Math.min(0,start.start+event.clientX-start.x))<-26);
      suppressUntil.current=performance.now()+400;
    }
    reset();
    if(event.currentTarget.hasPointerCapture?.(event.pointerId))event.currentTarget.releasePointerCapture(event.pointerId);
  };
  return <div {...rowProps} ref={root} className={'teaching-library__row'+(open?' is-open':'')} aria-busy={busy}>
    <div className="teaching-library__swipe" style={{touchAction:canEdit?'pan-y':undefined}}
      onPointerDown={event=>{
        if(!canEdit || busy || !event.isPrimary || event.button!==0 || event.target.closest('.teaching-library__delete'))return;
        suppressUntil.current=0;
        gesture.current={pointerId:event.pointerId,x:event.clientX,y:event.clientY,start:open?-width:0,drag:false};
      }}
      onPointerMove={event=>{
        const start=gesture.current;
        if(!start || start.pointerId!==event.pointerId)return;
        const dx=event.clientX-start.x,dy=event.clientY-start.y;
        if(!start.drag && Math.abs(dy)>8 && Math.abs(dy)>Math.abs(dx)){reset();return;}
        if(!start.drag && Math.abs(dx)>8 && Math.abs(dx)>Math.abs(dy)*1.3){
          start.drag=true;event.currentTarget.setPointerCapture?.(event.pointerId);
        }
        if(start.drag){event.preventDefault();setOffset(Math.max(-width,Math.min(0,start.start+dx)));}
      }}
      onPointerUp={finish} onPointerCancel={reset}
      onLostPointerCapture={event=>{if(event.target===event.currentTarget)reset();}}
      onDragStart={event=>event.preventDefault()}
      onWheel={event=>{if(canEdit && !busy && Math.abs(event.deltaX)>Math.abs(event.deltaY) && Math.abs(event.deltaX)>3)setOpen(event.deltaX>0);}}
      onKeyDown={event=>{
        if(!canEdit || busy)return;
        if(event.key==='ArrowLeft' || event.key==='Delete'){event.preventDefault();setOpen(true);}
        if(event.key==='ArrowRight' || event.key==='Escape'){
          event.preventDefault();event.stopPropagation();close();
          root.current?.querySelector('.teaching-library__entry')?.focus();
        }
      }}
      onClickCapture={event=>{
        if(event.target.closest('.teaching-library__delete'))return;
        if(performance.now()<suppressUntil.current){event.preventDefault();event.stopPropagation();return;}
        if(open){event.preventDefault();event.stopPropagation();close();}
      }}>
      <div className="teaching-library__swipe-front" style={{transform:'translateX('+(offset ?? (open?-width:0))+'px)',transition:offset===null?undefined:'none'}}>
        {children}
      </div>
      {canEdit && <button {...deleteProps} type="button" className="teaching-library__delete"
        aria-label={'删除'+(kind==='board'?'编排':'行为')+'：'+label} aria-hidden={!(open || offset<0)} tabIndex={open?0:-1}
        disabled={busy} onClick={onRemove}>删除</button>}
    </div>
    {relations}
  </div>;
}
window.TeachingLibrarySwipeRow=TeachingLibrarySwipeRow;

/* The rail exposes device definitions, complete workboards and shared behaviors. */
function TeachingLibrary({training,policies,workboards,canEdit=false,target,responseSelection,activeView='behavior',draftName,boardDraftName,onNavigate,onRemove,onRemoveDraft}) {
  const [expanded,setExpanded]=React.useState(true);
  const [removing,setRemoving]=React.useState(null);
  const [removeError,setRemoveError]=React.useState('');
  const [removeTarget,setRemoveTarget]=React.useState(null);
  const pending=React.useRef(false);
  const contentId=React.useId();
  const responseActive=activeView==='response';
  const boardDraft=responseActive && responseSelection?.workboard && !responseSelection.board_id && !responseSelection.projection;
  const responses=(policies?.policies || []).filter(item=>item.desired_status!=='removed');
  const boards=workboards?.boards || [];
  const assigned=new Set([...boards,...(workboards?.controlBoards || [])].flatMap(board=>board.policy_ids)
    .concat((training.records || []).flatMap(record=>record.entry_policy_ids || [])));
  const projected=workboards?.loaded?responses.filter(policy=>!assigned.has(policy.policy_id)):[];
  const policyNavigation=id=>{
    const board=boards.find(board=>board.policy_ids.includes(id));
    return board?{kind:'board',id:board.board_id,policyId:id}:{kind:'board',policyId:id,projection:true};
  };
  const removeEntry=async(entry,navigation)=>{
    if(!canEdit || pending.current)return;
    const key=entry.teaching_id || navigation.behaviorId || navigation.id || 'draft';
    pending.current=true;setRemoving(key);setRemoveError('');
    try{
      const result=entry.teaching_id?await (onRemove || training.remove)(entry):await onRemoveDraft?.(navigation);
      if(result===false)throw new Error('删除失败，请重试');
      setRemoveTarget(null);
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
  const navigate=navigation=>{setRemoveError('');onNavigate(navigation);};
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
  const renderEntry=(entry,navigation,{selected=false,draft=false}={})=>{
    const key=entry.teaching_id || navigation.behaviorId || navigation.id || 'draft',label=entry.name || '新的行为';
    return <TeachingLibrarySwipeRow key={key} data-teaching-library-row={key} label={label} kind="behavior"
      canEdit={canEdit} busy={!!removing} deleteProps={{'data-teaching-delete':key}}
      onRemove={()=>{setRemoveError('');setRemoveTarget({entry,navigation});}}>
      <button type="button" className={'teaching-library__entry'+(selected?' is-selected':'')}
        data-teaching-library-item={draft?undefined:key} data-teaching-library-draft={draft?'true':undefined}
        aria-label={'打开行为：'+label} aria-pressed={selected} title={label} disabled={removing===key}
        aria-keyshortcuts={canEdit?'ArrowLeft Delete':undefined}
        onClick={()=>navigate(draft?{...navigation,resume:true}:navigation)}><span>{label}</span>
        {entry.desired_status==='disabled' && <small>已停用</small>}</button>
    </TeachingLibrarySwipeRow>;
  };
  const renderBoard=(board,navigation,selected,projection=false,draft=false)=>{
    const key=board.board_id || (draft?'draft':'policy:'+navigation.policyId);
    const references=boardBehaviors(board);
    const relations=references.length>0?<div className="teaching-library__relations" aria-label={board.name+'引用的行为'}>
      {references.map(record=><button type="button" key={record.teaching_id} className="teaching-library__relation"
        data-workboard-behavior-link={record.teaching_id} aria-label={'打开行为：'+record.name}
        onClick={()=>navigate(behaviorNavigation(record.teaching_id))}>{record.name}</button>)}
    </div>:null;
    return <TeachingLibrarySwipeRow key={key} data-workboard-library-row={key} label={board.name} kind="board"
      canEdit={canEdit} busy={!!removing} deleteProps={{'data-workboard-delete':key}} relations={relations}
      onRemove={()=>{
        if(draft){setRemoveError('');setRemoveTarget({entry:{name:board.name},navigation:{kind:'board',draft:true}});}
        else navigate({...navigation,action:'delete'});
      }}>
      <button type="button" data-workboard-library-item={key} data-workboard-policy-projection={projection?navigation.policyId:undefined}
        data-workboard-library-draft={draft?'true':undefined}
        className={'teaching-library__entry'+(selected?' is-selected':'')}
        aria-label={'打开编排：'+board.name} aria-pressed={selected} aria-keyshortcuts={canEdit?'ArrowLeft Delete':undefined}
        onClick={()=>navigate(navigation)}><span>{board.name}</span></button>
    </TeachingLibrarySwipeRow>;
  };
  return <nav className={'teaching-library'+(expanded?' is-expanded':' is-collapsed')} aria-label="编排目录">
    <button type="button" className="teaching-library__toggle" aria-label={expanded?'收起编排目录':'展开编排目录'}
      aria-expanded={expanded} aria-controls={contentId} title={expanded?'收起编排目录':'展开编排目录'}
      onClick={()=>setExpanded(value=>!value)}>
      <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="m6 3 5 5-5 5"/></svg>
      {expanded && <span>编排目录</span>}
    </button>
    <div id={contentId} className="teaching-library__content" hidden={!expanded}>
      <button type="button" className={'teaching-library__entry teaching-library__base'+(!responseActive && !target?' is-selected':'')}
        aria-pressed={!responseActive && !target} onClick={()=>onNavigate({kind:'base'})}>
        <span>基础状态机</span></button>
      <div className="teaching-library__list">
        <section className="teaching-library__group" aria-label="任务编排">
          <span className="teaching-library__group-label">任务编排 <span>{boards.length+projected.length}</span></span>
          {boards.map(board=>renderBoard(board,{kind:'board',id:board.board_id},responseActive && responseSelection?.board_id===board.board_id))}
          {projected.map(policy=>renderBoard({...policy,policy_ids:[policy.policy_id]},policyNavigation(policy.policy_id),
            responseActive && !!responseSelection?.projection && responseSelection.policy_id===policy.policy_id,true))}
          {boardDraft && renderBoard({name:boardDraftName || '新的编排',policy_ids:[]},{kind:'board',resume:true},true,false,true)}
          {workboards?.error && <p className="teaching-library__error" role="alert">{workboards.error}</p>}
          {canEdit && <button type="button" className="teaching-library__entry teaching-library__new" aria-label="新建编排"
            onClick={()=>navigate({kind:'board',fresh:true})}><span className="teaching-library__new-icon" aria-hidden="true">＋</span>新建编排</button>}
        </section>
        <section className="teaching-library__group" aria-label="行为库">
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
          onClick={()=>onNavigate({kind:'new',reusable:true,name:'新的行为'})}><span className="teaching-library__new-icon" aria-hidden="true">＋</span>新建行为</button>}
        </section>
      </div>
      {removeError && !removeTarget && <p className="teaching-library__error" role="alert">{removeError}</p>}
    </div>
    {canEdit && removeTarget && <ConfirmationDialog title={`删除“${removeTarget.entry.name || '新的行为'}”？`} label={removeTarget.navigation.kind==='board'?'删除编排':'删除行为'}
      danger confirmLabel="删除" pendingLabel="正在删除…" busy={!!removing} error={removeError}
      onCancel={()=>{setRemoveTarget(null);setRemoveError('');}} onConfirm={()=>removeEntry(removeTarget.entry,removeTarget.navigation)}/>}
  </nav>;
}
window.TeachingLibrary=TeachingLibrary;
