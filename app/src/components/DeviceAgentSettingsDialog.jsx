/* The role editor keeps its own category list; only the management frame is
 * shared with home settings. Opening this dialog never starts device actions. */
function DeviceAgentSettingsDialog({open,onClose,agentId,device,sessionId,canEdit=true,onDirtyChange,onBusyChange}) {
  const [visited,setVisited]=React.useState(open),[dirty,setDirty]=React.useState(false);
  const [busy,setBusy]=React.useState(false),[confirmClose,setConfirmClose]=React.useState(false);
  React.useEffect(()=>{if(open)setVisited(true);},[open]);
  React.useEffect(()=>{onDirtyChange?.(dirty);},[dirty,onDirtyChange]);
  React.useEffect(()=>{onBusyChange?.(busy);},[busy,onBusyChange]);
  const callbacks=React.useRef({onDirtyChange,onBusyChange});callbacks.current={onDirtyChange,onBusyChange};
  React.useEffect(()=>()=>{callbacks.current.onDirtyChange?.(false);callbacks.current.onBusyChange?.(false);},[]);
  const close=()=>{
    if(busy)return;
    if(dirty)setConfirmClose(true);
    else onClose();
  };
  const name=getAgentDisplayName(device || agentId);
  return <SettingsDialog open={open} onClose={close} id="device-agent-settings-dialog"
    labelledBy="device-agent-settings-title" className="device-agent-settings-dialog"
    overlays={confirmClose && <ConfirmationDialog title="保留未保存的修改并关闭设定？" confirmLabel="保留并关闭" busy={busy}
      onCancel={()=>setConfirmClose(false)} onConfirm={()=>{if(!busy){setConfirmClose(false);onClose();}}}/>}
  >
    <header className="space-settings__header device-agent-settings__header">
      <CompanionAvatar unitId={agentId} agent={device} size={48} label={`${name}的形象`}/>
      <div><h1 id="device-agent-settings-title">智能体设定</h1><p>{name}</p></div>
      <button type="button" className="icon-button" data-settings-close disabled={busy}
        aria-label="关闭智能体设定" onClick={close}><Icon name="x" size={18}/></button>
    </header>
    <div className="device-agent-settings__body">
      {visited && <AgentWorkspace key={`${agentId}:${sessionId || ''}`} agentId={agentId} active={open}
        canEdit={canEdit} onDirtyChange={setDirty} onBusyChange={setBusy}/>}
    </div>
  </SettingsDialog>;
}
window.DeviceAgentSettingsDialog=DeviceAgentSettingsDialog;
