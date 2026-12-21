/* One persistent settings workspace. Each section keeps its unsaved draft. */
function SpaceSettingsDialog({agents, open, onClose, onDevicesChanged, onSpaceRenamed, onAddDevice, onExit, spaceName, refreshKey, notice}) {
  const {useEffect, useRef, useState} = React;
  const [section, setSection] = useState('general');
  const [mobileDetail, setMobileDetail] = useState(false);
  const [visited, setVisited] = useState({general:true});
  const [dirty, setDirty] = useState({});
  const [busy, setBusy] = useState({});
  const [confirmation, setConfirmation] = useState('');
  const [exitError, setExitError] = useState('');
  const panel = useRef(null), returnToDeviceAdd = useRef(false);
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
  const items = [['general','空间信息','home'],['devices','设备','robot'],['people','人员库','user'],['steward',getAgentDisplayName('cloud_orchestrator'),'sparkles']];
  const navButton = ([id,label,icon]) => <button key={id} type="button" data-settings-section={id}
    aria-current={section === id ? 'page' : undefined} aria-controls={['general','devices'].includes(id) ? 'space-settings-assets' : `space-settings-${id}`} onClick={() => select(id)}>
    <Icon name={icon} size={18}/><span>{label}</span>{dirty[id] && <span className="space-settings__draft" aria-label="有未保存的修改"/>}
    <span className="space-settings__nav-arrow" aria-hidden="true"><Icon name="arrow" size={16}/></span>
  </button>;

  return <SettingsDialog open={open} onClose={requestClose} panelRef={panel} id="space-settings-dialog"
    labelledBy="space-settings-title" className="space-settings-dialog" layerClassName="space-settings-layer"
    panelProps={{'data-mobile-detail':mobileDetail}} initialFocus={element=>{
      let target=returnToDeviceAdd.current?element?.querySelector('[data-space-add-device]'):null;
      if(target?.disabled)target=element?.querySelector('.space-settings-assets h2');
      if(target?.tagName==='H2')target.tabIndex=-1;
      returnToDeviceAdd.current=false;
      return target;
    }} overlays={confirmation && <ConfirmationDialog title={confirmation === 'close' ? '保留未保存的修改并关闭设置？'
      : dirtyAny ? '退出登录并放弃未保存的修改？' : '退出当前登录？'}
      confirmLabel={confirmation === 'close' ? '保留并关闭' : '退出登录'} danger={confirmation === 'exit'} error={exitError}
      onCancel={() => setConfirmation('')} onConfirm={async () => {
        if (confirmation === 'close') {setConfirmation('');onClose();return;}
        try {await onExit();setConfirmation('');}
        catch (error) {setExitError(apiErrorText(error,'退出失败，请重试'));}
      }}/>}>
      <header className="space-settings__header">
        <button type="button" className="icon-button space-settings__back" onClick={back} aria-label="返回设置分类"><Icon name="arrow" size={18}/></button>
        <div><h1 id="space-settings-title">空间设置</h1><p>{spaceName || '当前空间'}</p></div>
        <button type="button" className="icon-button space-settings__close" data-settings-close onClick={requestClose} disabled={busyAny} aria-label="关闭空间设置"><Icon name="x" size={18}/></button>
      </header>
      <nav className="space-settings__nav" aria-label="空间设置分类">
        <p className="space-settings__group-label">空间</p>
        {items.slice(0,3).map(navButton)}
        <p className="space-settings__group-label">智能体</p>
        {navButton(items[3])}
        <div className="space-settings__nav-footer">
          <button type="button" className="space-settings__logout" disabled={busyAny} onClick={() => {setExitError('');setConfirmation('exit');}}>
            <Icon name="logout" size={18}/><span>退出登录</span>
          </button>
        </div>
      </nav>
      <div className="space-settings__content">
        <div id="space-settings-assets" data-settings-panel hidden={!['general','devices'].includes(section)}>
          <AdminSpaceDrawer agents={agents} embedded open={open && ['general','devices'].includes(section)} section={section === 'devices' ? 'devices' : 'general'}
            refreshKey={refreshKey}
            onDevicesChanged={onDevicesChanged} onSpaceRenamed={onSpaceRenamed} onDirtyChange={generalDirty} onBusyChange={generalBusy}
            onAddDevice={() => {returnToDeviceAdd.current = true;onAddDevice?.();}}/>
          <section className="space-settings-sharing" hidden={section !== 'general'} aria-labelledby="space-settings-sharing-title">
            <h3 id="space-settings-sharing-title">分享空间</h3>
            <AdminInviteDrawer embedded open={open && section === 'general'}/>
          </section>
        </div>
        <div id="space-settings-people" data-settings-panel hidden={section !== 'people'}>
          {visited.people && <SpacePeopleDrawer embedded open={open && section === 'people'} onDirtyChange={peopleDirty} onBusyChange={peopleBusy}/>}
        </div>
        <div id="space-settings-steward" data-settings-panel hidden={section !== 'steward'} className="space-settings__steward">
          {visited.steward && <AgentWorkspace agentId="cloud_orchestrator" active={open && section === 'steward'} onDirtyChange={stewardDirty} onBusyChange={stewardBusy}/>}
        </div>
      </div>
      {open && notice && <Toast key={notice.id} notice={notice} containerRef={panel}/>}
  </SettingsDialog>;
}
window.SpaceSettingsDialog = SpaceSettingsDialog;
