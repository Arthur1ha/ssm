/* Go2AssetsDrawer — Go2-specific long-term assets, opened from its device page. */
function Go2AssetsDrawer({ open, onClose }) {
  const { useCallback, useEffect, useState } = React;
  const [locations, setLocations] = useState([]);
  const [memory, setMemory] = useState({ today: '', summaries: [], last_evolved: null });
  const [locationName, setLocationName] = useState('');
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState(null);
  const [desktop, setDesktop] = useState(() => window.matchMedia('(min-width: 1024px)').matches);
  const [section, setSection] = useState('profile');

  useEffect(() => {
    const viewport = window.matchMedia('(min-width: 1024px)');
    const update = () => setDesktop(viewport.matches);
    update();
    viewport.addEventListener('change', update);
    return () => viewport.removeEventListener('change', update);
  }, []);

  const loadAssets = useCallback(async () => {
    setLoading(true);
    setMessage(null);
    const requests = [
      apiClient.request('/api/go2/navigation/locations'),
      apiClient.request('/api/go2/memory'),
    ];
    const [locationResult, memoryResult] = await Promise.allSettled(requests);
    if (locationResult.status === 'fulfilled') {
      setLocations(Array.isArray(locationResult.value) ? locationResult.value : []);
    }
    if (memoryResult.status === 'fulfilled') {
      setMemory({
        today: memoryResult.value?.today || '（今天暂无记录）',
        summaries: Array.isArray(memoryResult.value?.summaries) ? memoryResult.value.summaries : [],
        last_evolved: memoryResult.value?.last_evolved || null,
      });
    }
    const failures = [locationResult, memoryResult]
      .filter(result => result.status === 'rejected');
    if (failures.length) {
      setMessage({
        key: 'refresh',
        tone: 'error',
        text: failures.length === requests.length
          ? apiErrorText(failures[0].reason, 'Go2 资产加载失败')
          : `有 ${failures.length} 组资产暂时无法读取，可稍后刷新`,
      });
    }
    setLoading(false);
  }, []);

  useEffect(() => { if (open) loadAssets(); }, [open, loadAssets]);
  useEffect(() => {
    if (!open) return undefined;
    const closeOnEscape = event => { if (event.key === 'Escape') onClose(); };
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, [open, onClose]);

  const runGo2Action = async (key, action, params, successText) => {
    if (busy) return false;
    const feedbackKey = key.startsWith('delete-location-') ? 'delete-location' : key;
    setBusy(key); setMessage(null);
    const result = await commandBus.command('go2', action, params);
    if (['error', 'blocked', 'timeout', 'cancelled'].includes(result?.result) || result?.error) {
      setMessage({ key: feedbackKey, tone: 'error', text: commandBus.describe(result) });
      setBusy('');
      return false;
    }
    setBusy('');
    await loadAssets();
    setMessage({ key: feedbackKey, tone: 'ok', text: successText });
    return true;
  };

  const tagLocation = async event => {
    event.preventDefault();
    const name = locationName.trim();
    if (!name) return;
    if (await runGo2Action('tag-location', 'tag_location', { name }, `已保存当前位置为「${name}」`)) {
      setLocationName('');
    }
  };

  const formatCoordinate = value => Number.isFinite(Number(value)) ? Number(value).toFixed(2) : '—';
  const feedback = key => message?.key === key && <small className={`action-feedback action-feedback--${message.tone}`}
    role={message.tone === 'error' ? 'alert' : 'status'} title={message.text}>{message.text}</small>;

  return (
    <>
      <div className={`drawer-mask ${open ? 'is-open' : ''}`} onClick={onClose}/>
      <aside className={`management-dialog space-drawer go2-assets-drawer ${open ? 'is-open' : ''}`} data-settings-workspace="go2" aria-hidden={!open} inert={open ? undefined : ''} style={{ visibility: open ? 'visible' : 'hidden' }}
        role="dialog" aria-modal="true" aria-labelledby="go2-assets-title">
        <header className="space-drawer__header">
          <div><h2 id="go2-assets-title">{getAgentDisplayName('go2')}管理</h2></div>
          <div className="space-drawer__header-actions">
            <div className="feedback-button"><button type="button" className="icon-button" onClick={loadAssets} disabled={loading}
              aria-label={loading ? '正在刷新' : '刷新'} title="刷新">
              <Icon name="refresh" size={16}/>
            </button>{feedback('refresh')}</div>
            <button className="icon-button space-drawer__close" onClick={onClose} aria-label="关闭 Go2 管理">
              <Icon name="x" size={16}/>
            </button>
          </div>
        </header>
        {desktop && <nav className="desktop-settings-nav" aria-label="Go2 管理分类">
          {[['profile', '人格与特质'], ['locations', '命名地点'], ['memory', '记忆']].map(([id, label]) =>
            <button key={id} type="button" aria-pressed={section === id} aria-controls={`go2-settings-${id}`}
              onClick={() => setSection(id)}>{label}</button>)}
        </nav>}
        <div className="space-drawer__body" aria-busy={loading}>
          <section id="go2-settings-profile" className="asset-section agent-management-profile" data-settings-section="profile" data-settings-active={section === 'profile'}>
            {desktop && <div className="asset-section__heading"><h3>人格与特质</h3></div>}
            <p className="agent-management-intro">观察周围，陪伴互动，探索空间。</p>
            <AgentPersonalitySettings agentId="go2" active={open}/>
          </section>
          <section id="go2-settings-locations" className="asset-section agent-management-locations" data-settings-section="locations" data-settings-active={section === 'locations'}>
            <div className="asset-section__heading">
              <div><h3>命名地点</h3></div>
              <span>{locations.length}</span>
            </div>
            <div className="location-ledger">
              {locations.length ? locations.map(location => (
                <article className="location-row" key={location.name}>
                  <div className="location-row__mark" aria-hidden="true"><i/><i/></div>
                  <div className="location-row__name"><strong>{location.name}</strong>
                    <small>H {formatCoordinate(location.heading)}</small></div>
                  <code>X {formatCoordinate(location.x)}<br/>Y {formatCoordinate(location.y)}</code>
                  <button className="asset-icon-action" title={`删除${location.name}`}
                    disabled={busy === `delete-location-${location.name}`}
                    onClick={() => {
                      if (window.confirm(`删除地点「${location.name}」？`)) {
                        runGo2Action(`delete-location-${location.name}`, 'delete_location',
                          { name: location.name }, `已删除地点「${location.name}」`);
                      }
                    }}><Icon name="x" size={12}/></button>
                </article>
              )) : <p className="asset-empty">还没有命名地点。让 Go2 站在目标位置后保存。</p>}
            </div>
            {feedback('delete-location')}
            <form className="asset-action-row" {...window.ssmInputAttributes.form} onSubmit={tagLocation}>
              <input type="text" value={locationName} onChange={event => setLocationName(event.target.value)}
                {...window.ssmInputAttributes.text} aria-label="地点名称"
                maxLength="48" placeholder="当前位置名称，如：窗边"/>
              <button className="btn btn--accent" disabled={busy === 'tag-location' || !locationName.trim()}>保存当前位置</button>
              {feedback('tag-location')}
            </form>
            <button className="btn asset-wide-action" disabled={busy === 'set-home'}
              onClick={() => runGo2Action('set-home', 'set_home', {}, '当前位置已设为 home')}>
              <Icon name="home" size={13}/> 将当前位置设为 home
            </button>
            {feedback('set-home')}
          </section>

          <section id="go2-settings-memory" className="asset-section asset-section--memory" data-settings-section="memory" data-settings-active={section === 'memory'}>
            <div className="asset-section__heading">
              <div><h3>记忆</h3></div>
            </div>
            <div className="memory-block">
              <h4>今日事件</h4><pre>{memory.today || '（今天暂无记录）'}</pre>
            </div>
            <div className="memory-block">
              <h4>每日摘要</h4>
              {memory.summaries.length ? memory.summaries.map(item => (
                <div key={item.date}><strong>{item.date}</strong><pre>{item.summary}</pre></div>
              )) : <p className="asset-empty">还没有每日摘要。</p>}
            </div>
          </section>
        </div>
      </aside>
    </>
  );
}
window.Go2AssetsDrawer = Go2AssetsDrawer;
