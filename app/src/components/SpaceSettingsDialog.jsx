/* One persistent settings workspace. Each section keeps its unsaved draft. */
function SpaceSettingsDialog({open, onClose, onDevicesChanged, onSpaceRenamed, onAddDevice, onExit, spaceName, refreshKey, notice}) {
  const {useEffect, useRef, useState} = React;
  const [section, setSection] = useState('general');
  const [mobileDetail, setMobileDetail] = useState(false);
  const [visited, setVisited] = useState({general:true});
  const [dirty, setDirty] = useState({});
  const [busy, setBusy] = useState({});
  const [confirmation, setConfirmation] = useState('');
  const [exitError, setExitError] = useState('');
  const panel = useRef(null), latest = useRef(null), returnToDeviceAdd = useRef(false);
  const dirtyAny = Object.values(dirty).some(Boolean);
  const busyAny = Object.values(busy).some(Boolean);
  const reportDirty = React.useCallback((id, value) => setDirty(previous => previous[id] === value ? previous : {...previous,[id]:value}), []);
  const reportBusy = React.useCallback((id, value) => setBusy(previous => previous[id] === value ? previous : {...previous,[id]:value}), []);
  const generalDirty = React.useCallback(value => reportDirty('general',value), [reportDirty]);
  const peopleDirty = React.useCallback(value => reportDirty('people',value), [reportDirty]);
  const stewardDirty = React.useCallback(value => reportDirty('steward',value), [reportDirty]);
  const generalBusy = React.useCallback(value => reportBusy('general',value), [reportBusy]);
  const peopleBusy = React.useCallback(value => reportBusy('people',value), [reportBusy]);
  const stewardBusy = React.useCallback(value => reportBusy('steward',value), [reportBusy]);
  const requestClose = () => {
    if (busyAny) return;
    if (dirtyAny) setConfirmation('close');
    else onClose();
  };
  latest.current = {requestClose};

  useEffect(() => {
    if (!open) return undefined;
    const previous = document.activeElement;
    const root = document.getElementById('root'), wasInert = root?.inert;
    if (root) root.inert = true;
    const frame = requestAnimationFrame(() => {
      let target = returnToDeviceAdd.current ? panel.current?.querySelector('[data-space-add-device]') : null;
      if (target?.disabled) target = panel.current?.querySelector('.space-settings-assets h2');
      if (target?.tagName === 'H2') target.tabIndex = -1;
      (target || panel.current?.querySelector('.space-settings__close'))?.focus({preventScroll:true});
      returnToDeviceAdd.current = false;
    });
    const keyboard = event => {
      // Confirmations and device labels own their focus while open.
      if (document.querySelector('dialog[open], .device-label-backdrop')) return;
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); latest.current.requestClose(); }
      if (event.key !== 'Tab') return;
      const controls = [...(panel.current?.querySelectorAll('button,input,textarea,select,summary,a[href],[tabindex="0"]') || [])]
        .filter(node => !node.disabled && !node.closest('[hidden],[inert]') && node.getClientRects().length);
      const first = controls[0], last = controls[controls.length - 1];
      if (!controls.length) {event.preventDefault();panel.current?.focus();return;}
      if (!panel.current.contains(document.activeElement)) {event.preventDefault();first.focus();}
      else if (event.shiftKey && document.activeElement === first) {event.preventDefault();last.focus();}
      else if (!event.shiftKey && document.activeElement === last) {event.preventDefault();first.focus();}
    };
    window.addEventListener('keydown', keyboard);
    return () => {
      cancelAnimationFrame(frame);window.removeEventListener('keydown', keyboard);
      if (root) root.inert = wasInert;
      if (previous?.isConnected && !previous.closest('[inert]')) previous.focus({preventScroll:true});
    };
  }, [open]);
  useEffect(() => {
    if (!dirtyAny) return undefined;
    const warn = event => {event.preventDefault();event.returnValue = '';};
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirtyAny]);

  const select = id => {
    setSection(id);setVisited(previous => ({...previous,[id]:true}));setMobileDetail(true);
    requestAnimationFrame(() => {
      const activePanel = panel.current?.querySelector('[data-settings-panel]:not([hidden])');
      const target = id === 'steward' ? activePanel?.querySelector('.agent-workspace__nav button[aria-pressed="true"]')
        : activePanel?.querySelector('h2');
      if (target) {if (target.tagName === 'H2') target.tabIndex = -1;target.focus({preventScroll:true});}
    });
  };
  const back = () => {
    setMobileDetail(false);
    requestAnimationFrame(() => panel.current?.querySelector(`[data-settings-section="${section}"]`)?.focus());
  };
  const items = [['general','基本信息','home'],['devices','设备','robot'],['people','人员库','user'],['steward','空间管家','sparkles']];
  const navButton = ([id,label,icon]) => <button key={id} type="button" data-settings-section={id}
    aria-current={section === id ? 'page' : undefined} aria-controls={['general','devices'].includes(id) ? 'space-settings-assets' : `space-settings-${id}`} onClick={() => select(id)}>
    <Icon name={icon} size={18}/><span>{label}</span>{dirty[id] && <span className="space-settings__draft" aria-label="有未保存的修改"/>}
    <span className="space-settings__nav-arrow" aria-hidden="true"><Icon name="arrow" size={16}/></span>
  </button>;

  return ReactDOM.createPortal(<div className="space-settings-layer" hidden={!open}>
    <div className="space-settings__scrim" onClick={requestClose}/>
    <aside ref={panel} id="space-settings-dialog" className="management-dialog space-settings-dialog" role="dialog" aria-modal="true"
      aria-labelledby="space-settings-title" tabIndex={-1} data-mobile-detail={mobileDetail}>
      <header className="space-settings__header">
        <button type="button" className="icon-button space-settings__back" onClick={back} aria-label="返回设置分类"><Icon name="arrow" size={18}/></button>
        <div><h1 id="space-settings-title">空间设置</h1><p>{spaceName || '当前空间'}</p></div>
        <button type="button" className="icon-button space-settings__close" onClick={requestClose} disabled={busyAny} aria-label="关闭空间设置"><Icon name="x" size={18}/></button>
      </header>
      <nav className="space-settings__nav" aria-label="空间设置分类">
        <p className="space-settings__group-label">空间</p>
        {items.slice(0,3).map(navButton)}
        <p className="space-settings__group-label">智能体</p>
        {navButton(items[3])}
        <div className="space-settings__nav-footer">
          {navButton(['share','分享空间','link'])}
          <button type="button" className="space-settings__logout" disabled={busyAny} onClick={() => {setExitError('');setConfirmation('exit');}}>
            <Icon name="logout" size={18}/><span>退出登录</span>
          </button>
        </div>
      </nav>
      <div className="space-settings__content">
        <div id="space-settings-assets" data-settings-panel hidden={!['general','devices'].includes(section)}>
          <AdminSpaceDrawer embedded open={open && ['general','devices'].includes(section)} section={section === 'devices' ? 'devices' : 'general'}
            refreshKey={refreshKey}
            onDevicesChanged={onDevicesChanged} onSpaceRenamed={onSpaceRenamed} onDirtyChange={generalDirty} onBusyChange={generalBusy}
            onAddDevice={() => {returnToDeviceAdd.current = true;onAddDevice?.();}}/>
        </div>
        <div id="space-settings-people" data-settings-panel hidden={section !== 'people'}>
          {visited.people && <SpacePeopleDrawer embedded open={open && section === 'people'} onDirtyChange={peopleDirty} onBusyChange={peopleBusy}/>}
        </div>
        <div id="space-settings-steward" data-settings-panel hidden={section !== 'steward'} className="space-settings__steward">
          {visited.steward && <AgentWorkspace agentId="cloud_orchestrator" active={open && section === 'steward'} onDirtyChange={stewardDirty} onBusyChange={stewardBusy}/>}
        </div>
        <div id="space-settings-share" data-settings-panel hidden={section !== 'share'}>
          {visited.share && <><div className="space-settings__section-heading"><h2>分享空间</h2></div>
            <AdminInviteDrawer embedded open={open && section === 'share'}/></>}
        </div>
      </div>
      {open && notice && <Toast key={notice.id} notice={notice} containerRef={panel}/>}
    </aside>
    {confirmation && <ConfirmationDialog title={confirmation === 'close' ? '保留未保存的修改并关闭设置？'
      : dirtyAny ? '退出登录并放弃未保存的修改？' : '退出当前登录？'}
      confirmLabel={confirmation === 'close' ? '保留并关闭' : '退出登录'} danger={confirmation === 'exit'} error={exitError}
      onCancel={() => setConfirmation('')} onConfirm={async () => {
        if (confirmation === 'close') {setConfirmation('');onClose();return;}
        try {await onExit();setConfirmation('');}
        catch (error) {setExitError(apiErrorText(error,'退出失败，请重试'));}
      }}/>}
  </div>, document.body);
}
window.SpaceSettingsDialog = SpaceSettingsDialog;
