/* Names-only navigation for the same saved teachings used by the role Graph. */
function TeachingLibrary({training,canEdit=false,target,draftName,onNavigate,onRemove}) {
  const [expanded,setExpanded]=React.useState(false);
  const [revealed,setRevealed]=React.useState(null);
  const [removing,setRemoving]=React.useState(null);
  const [removeError,setRemoveError]=React.useState('');
  const gesture=React.useRef(null),suppressClick=React.useRef(null),removePending=React.useRef(false);
  const contentId=React.useId();
  const removeRecord=async record=>{
    if(!canEdit || removePending.current)return;
    const remove=onRemove || training.remove;
    if(!remove)return;
    removePending.current=true;setRemoving(record.teaching_id);setRemoveError('');
    try{
      if(await remove(record)===false)throw new Error('尚未确认删除结果，请重试');
      setRevealed(null);
    }catch(error){setRemoveError(error.message || '删除未完成，请重试');}
    finally{removePending.current=false;setRemoving(null);}
  };
  const startSwipe=(event,id)=>{
    suppressClick.current=null;
    if(!canEdit || removePending.current || event.button!==0 || event.target.closest('[data-teaching-delete]'))return;
    gesture.current={id,pointerId:event.pointerId,x:event.clientX,y:event.clientY,horizontal:false,vertical:false};
  };
  const moveSwipe=event=>{
    const current=gesture.current;if(!current || current.pointerId!==event.pointerId || current.vertical)return;
    const dx=event.clientX-current.x,dy=event.clientY-current.y;
    if(!current.horizontal){
      if(Math.abs(dy)>10 && Math.abs(dy)>=Math.abs(dx)){current.vertical=true;return;}
      if(Math.abs(dx)<12 || Math.abs(dx)<Math.abs(dy)*1.3)return;
      current.horizontal=true;suppressClick.current=current.id;
      event.currentTarget.setPointerCapture?.(event.pointerId);
    }
    event.preventDefault();
    if(dx < -24)setRevealed(current.id);
    if(dx > 24)setRevealed(null);
  };
  const records=(training.records || []).filter(record=>record.desired_status!=='removed')
    .sort((a,b)=>(b.updated_at || b.created_at || 0)-(a.updated_at || a.created_at || 0)
      || a.teaching_id.localeCompare(b.teaching_id));
  const proposal=(training.proposals || []).find(item=>item.proposal_id===target?.proposal_id && trainingProposalOpen(item));
  const newProposal=proposal && !records.some(record=>record.teaching_id===proposal.teaching_id);
  return <nav className={`teaching-library${expanded?' is-expanded':' is-collapsed'}`} aria-label="教导导航">
    <button type="button" className="teaching-library__toggle" aria-label={expanded?'收起教导导航':'展开教导导航'}
      aria-expanded={expanded} aria-controls={contentId} title={expanded?'收起教导导航':'展开教导导航'}
      onClick={()=>setExpanded(value=>!value)}>
      <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="m6 3 5 5-5 5"/></svg>
      {expanded && <span>教导</span>}
    </button>
    <div id={contentId} className="teaching-library__content" hidden={!expanded}>
    <button type="button" className={`teaching-library__entry teaching-library__base${!target?' is-selected':''}`}
      aria-pressed={!target} onClick={()=>onNavigate({kind:'base'})}>基础状态机</button>
    <div className="teaching-library__list">
      {records.map(record=>{
        const pending=proposal?.teaching_id===record.teaching_id;
        const selected=target?.teaching_id===record.teaching_id || pending;
        const name=(pending ? proposal.after?.name : record.name) || '未命名教导';
        const open=revealed===record.teaching_id;
        return <div key={record.teaching_id} className={`teaching-library__row${open?' is-revealed':''}`}
          data-teaching-library-row={record.teaching_id} aria-busy={removing===record.teaching_id}
          onPointerDown={event=>startSwipe(event,record.teaching_id)} onPointerMove={moveSwipe}
          onPointerUp={()=>{gesture.current=null;}} onPointerCancel={()=>{gesture.current=null;}}
          onClickCapture={event=>{
            if(suppressClick.current===record.teaching_id){event.preventDefault();event.stopPropagation();suppressClick.current=null;}
          }}
          onKeyDown={event=>{
            if(event.key==='Escape'){setRevealed(null);return;}
            if(canEdit && event.target.matches('[data-teaching-library-item]') && ['Delete','ArrowLeft'].includes(event.key)){
              event.preventDefault();setRevealed(record.teaching_id);
              event.currentTarget.querySelector('[data-teaching-delete]')?.focus();
            }
          }}>
        <button type="button" className={`teaching-library__entry${selected?' is-selected':''}`}
          data-teaching-library-item={record.teaching_id} title={name} aria-label={`打开教导：${name}`} aria-pressed={selected}
          disabled={removing===record.teaching_id} onClick={()=>{setRevealed(null);setRemoveError('');onNavigate(pending?{kind:'proposal',id:proposal.proposal_id}:{kind:'record',id:record.teaching_id});}}>
          <span>{name}</span>
        </button>
        {canEdit && <button type="button" className="teaching-library__delete" data-teaching-delete={record.teaching_id}
          aria-label={`删除教导：${name}`} disabled={!!removing}
          onFocus={()=>setRevealed(record.teaching_id)}
          onClick={event=>{event.stopPropagation();removeRecord(record);}}>{removing===record.teaching_id?'删除中…':'删除'}</button>}
        </div>;
      })}
      {newProposal && <button type="button" className="teaching-library__entry is-selected" data-teaching-library-item={proposal.proposal_id}
        aria-pressed="true" title={proposal.after?.name || '新的教导'} onClick={()=>onNavigate({kind:'proposal',id:proposal.proposal_id})}>
        <span>{proposal.after?.name || '新的教导'}</span>
      </button>}
      {target?.draft && <button type="button" className="teaching-library__entry is-selected" data-teaching-library-draft="true" aria-pressed="true"
        title={draftName || '新的教导'}><span>{draftName || '新的教导'}</span></button>}
    </div>
    {removeError && <p className="teaching-library__error" role="alert">{removeError}</p>}
    {canEdit && <button type="button" className="teaching-library__entry teaching-library__new" aria-label="新建教导"
      onClick={()=>onNavigate({kind:'new'})}>＋ 新建</button>}
    </div>
  </nav>;
}
window.TeachingLibrary=TeachingLibrary;
