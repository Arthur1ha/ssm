/* Shared management frame: the home and device dialogs use one viewport rule
 * and one focus lifecycle. Contents retain their own drafts and permissions. */
function SettingsDialog({open,onClose,panelRef,id,labelledBy,className='',layerClassName='',
  panelProps={},initialFocus,children,overlays}) {
  const ownPanel=React.useRef(null),latest=React.useRef(null);
  const panel=panelRef || ownPanel;
  latest.current={onClose,initialFocus};
  React.useEffect(()=>{
    if(!open)return undefined;
    const previous=document.activeElement;
    const root=document.getElementById('root'),wasInert=root?.inert;
    if(root)root.inert=true;
    const frame=requestAnimationFrame(()=>{
      const target=latest.current.initialFocus?.(panel.current)
        || panel.current?.querySelector('[data-settings-close]');
      (target || panel.current)?.focus({preventScroll:true});
    });
    const keyboard=event=>{
      if(document.querySelector('dialog[open], .device-label-backdrop'))return;
      if(event.key==='Escape'){
        event.preventDefault();event.stopPropagation();latest.current.onClose();
      }
      if(event.key!=='Tab')return;
      const controls=[...(panel.current?.querySelectorAll('button,input,textarea,select,summary,a[href],[tabindex="0"]') || [])]
        .filter(node=>!node.disabled && !node.closest('[hidden],[inert]') && node.getClientRects().length);
      const first=controls[0],last=controls[controls.length-1];
      if(!first){event.preventDefault();panel.current?.focus();return;}
      if(!panel.current.contains(document.activeElement)){event.preventDefault();first.focus();}
      else if(event.shiftKey && document.activeElement===first){event.preventDefault();last.focus();}
      else if(!event.shiftKey && document.activeElement===last){event.preventDefault();first.focus();}
    };
    window.addEventListener('keydown',keyboard);
    return()=>{
      cancelAnimationFrame(frame);window.removeEventListener('keydown',keyboard);
      if(root)root.inert=wasInert;
      if(previous?.isConnected && !previous.closest('[inert]'))previous.focus({preventScroll:true});
    };
  },[open,panel]);
  return ReactDOM.createPortal(<div className={`settings-dialog-layer ${layerClassName}`.trim()} hidden={!open}>
    <div className="settings-dialog__scrim" onClick={onClose}/>
    <aside {...panelProps} ref={panel} id={id} className={`management-dialog settings-dialog ${className}`.trim()}
      role="dialog" aria-modal="true" aria-labelledby={labelledBy} tabIndex={-1}>
      {children}
    </aside>
    {overlays}
  </div>,document.body);
}
window.SettingsDialog=SettingsDialog;
