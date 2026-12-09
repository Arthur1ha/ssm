/* Shared confirmation surface. Native modal focus/inert behavior keeps the
 * underlying workspace out of the keyboard order until a decision is made. */
function ConfirmationDialog({title,titleId,label,cancelLabel='取消',confirmLabel,
  pendingLabel='正在处理…',danger=false,busy=false,error,onCancel,onConfirm}) {
  const id=React.useId(),dialog=React.useRef(null),cancel=React.useRef(null);
  const inFlight=React.useRef(false);
  const [working,setWorking]=React.useState(false),[failure,setFailure]=React.useState('');
  const headingId=titleId || `confirmation-title-${id}`,errorId=`confirmation-error-${id}`;
  const pending=busy || working;
  React.useEffect(()=>{
    const previous=document.activeElement,panel=dialog.current;
    panel.showModal();cancel.current?.focus({preventScroll:true});
    return()=>{
      panel.close();
      const available=previous?.isConnected && !previous.disabled
        && !previous.closest('[hidden],[inert],[aria-hidden="true"]');
      const rowEntry=previous?.closest('.teaching-library__row')?.querySelector('.teaching-library__entry');
      const target=available?previous:rowEntry?.isConnected?rowEntry:document.querySelector('.teaching-library__toggle');
      target?.focus({preventScroll:true});
    };
  },[]);
  const dismiss=()=>{if(!busy && !inFlight.current)onCancel();};
  const confirm=async()=>{
    if(busy || inFlight.current)return;
    inFlight.current=true;setWorking(true);setFailure('');
    try{await onConfirm();}
    catch(error){setFailure(error.message || '操作未完成，请重试。');}
    finally{inFlight.current=false;setWorking(false);}
  };
  const keyDown=event=>{
    event.stopPropagation();
    if(event.key!=='Tab')return;
    const buttons=[...dialog.current.querySelectorAll('button:not([disabled])')];
    if(!buttons.length){event.preventDefault();dialog.current.focus();return;}
    if(event.shiftKey && document.activeElement===buttons[0]){event.preventDefault();buttons[buttons.length-1].focus();}
    else if(!event.shiftKey && document.activeElement===buttons[buttons.length-1]){event.preventDefault();buttons[0].focus();}
  };
  return ReactDOM.createPortal(<dialog ref={dialog} className="confirmation-dialog" role="dialog"
    tabIndex={-1}
    aria-modal="true" aria-label={label} aria-labelledby={headingId} aria-describedby={error || failure?errorId:undefined}
    aria-busy={pending} onCancel={event=>{event.preventDefault();dismiss();}}
    onKeyDown={keyDown}>
    <header className="confirmation-dialog__header"><h2 id={headingId}>{title}</h2></header>
    {(error || failure) && <p id={errorId} className="confirmation-dialog__error" role="alert">{error || failure}</p>}
    <footer className="confirmation-dialog__actions">
      <button ref={cancel} type="button" className="btn" disabled={pending} onClick={dismiss}>{cancelLabel}</button>
      <button type="button" className={`btn${danger?' btn--danger':' btn--accent'}`} disabled={pending} onClick={confirm}>{pending?pendingLabel:confirmLabel}</button>
    </footer>
  </dialog>,document.body);
}
window.ConfirmationDialog=ConfirmationDialog;
