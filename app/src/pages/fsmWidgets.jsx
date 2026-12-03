/* fsmWidgets — 按 card.widgets 声明组合当前状态的富控件。 */
function ConnectionWidget({ widget, unitId, actor, liveState, stateField, connectionField, onlineConnection }) {
  const { useEffect, useState, useCallback, useRef } = React;
  const statusEndpoint = widget.status_endpoint || widget.endpoint;
  const [status, setStatus] = useState({ connected: false, connection_state: '', error: '' });
  const [busy, setBusy] = useState(false);
  const [checked, setChecked] = useState(false);
  const connectRequestedRef = useRef(false);

  const refresh = useCallback(() => {
    if (!statusEndpoint?.startsWith('/api/')) return;
    fetch(statusEndpoint)
      .then(r => r.json())
      .then(d => {
        setStatus({
          connected: (connectionField ? d[connectionField] : d.connected) === true,
          connection_state: d.connection_state || '',
          error: d.error ? apiErrorText({ message: d.error }, '设备连接暂时不可用') : '',
        });
        setChecked(true);
      })
      .catch(() => {
        setStatus(prev => ({
          ...prev,
          connected: false,
          connection_state: 'offline',
          error: '设备连接暂时不可用，请稍后重试。',
        }));
        setChecked(true);
      });
  }, [statusEndpoint, stateField, connectionField]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const connect = useCallback(() => {
    if (busy) return;
    setBusy(true);
    commandBus.command(unitId, widget.connect_action || 'connect', {})
      .then(data => {
        if (data.result === 'error') throw new Error(data.error || '连接失败');
        setStatus(prev => ({ ...prev, connection_state: 'connecting', error: '' }));
        setTimeout(refresh, 700);
      })
      .catch(err => setStatus(prev => ({
        ...prev,
        error: apiErrorText(err, '连接没有完成，请稍后重试。'),
      })))
      .finally(() => setBusy(false));
  }, [busy, widget.connect_action, refresh]);

  const disconnect = () => {
    if (busy) return;
    setBusy(true);
    commandBus.command(unitId, widget.disconnect_action || 'disconnect', {})
      .then(() => setTimeout(refresh, 400))
      .catch(() => setStatus(prev => ({ ...prev, error: '断开请求失败。' })))
      .finally(() => setBusy(false));
  };

  const connected = connectionField
    ? (liveState?.[connectionField] ?? status.connected)
    : onlineConnection;
  const state = liveState?.connection_state || status.connection_state;
  const connecting = liveState?.connection_state === 'connecting' || state === 'connecting' || busy;

  useEffect(() => {
    if (!checked || !widget.auto_connect || connected || connecting || connectRequestedRef.current) return;
    connectRequestedRef.current = true;
    connect();
  }, [checked, widget.auto_connect, connected, connecting, connect]);

  if (widget.visible === false) return null;

  return (
    <div style={{
      marginTop: 12,
      padding: '10px 12px',
      border: '1px solid var(--color-border)',
      borderRadius: 'var(--radius-card)',
      background: 'var(--color-surface-1)',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{
          width: 7, height: 7, borderRadius: '50%',
          background: connected ? 'var(--color-online)' : 'var(--color-offline)',
          flexShrink: 0,
        }}/>
        <div style={{
          flex: 1,
          color: 'var(--color-text-muted)',
          fontSize: 'var(--text-caption)',
          fontFamily: 'var(--font-sans)',
        }}>
          {({ connecting: '连接中', connected: '已连接', online: '已连接',
            disconnected: '未连接', offline: '未连接', error: '连接异常' })[state]
            || (connected ? '已连接' : '未连接')}
        </div>
        <div className="feedback-button"><button
          className="btn"
          onClick={connected ? disconnect : connect}
          disabled={connecting || (connected && actor !== 'admin')}
          style={{
            padding: '7px 12px',
            background: connected ? 'var(--color-surface-2)' : 'var(--color-accent)',
            color: connected ? 'var(--color-text-muted)' : 'var(--color-bg)',
            borderColor: connected ? 'var(--color-border)' : 'var(--color-accent-border)',
            cursor: connecting || (connected && actor !== 'admin') ? 'default' : 'pointer',
          }}
        >
          {connecting ? '连接中...' : (connected ? (actor === 'admin' ? '断开' : '已连接') : '连接')}
        </button>
        {status.error && <small className="action-feedback action-feedback--error" role="alert" title={status.error}>{status.error}</small>}
        </div>
      </div>
    </div>
  );
}

function fsmWidget(unitId, state, widgets, report = () => {}, actor = 'visitor', liveState = null, stateField = '', connectionField = '', onlineConnection = false) {
  if (!widgets || !widgets.length) return null;

  const VideoCanvas = window.VideoCanvas;
  const MapWidget = window.MapWidget;
  const MediaWidget = window.MediaWidget;

  // 只渲染当前状态匹配的 widget（states 为空=全程显示）
  const active = widgets.filter(w => !w.states || !w.states.length || w.states.includes(state));
  if (!active.length) return null;

  const nodes = active.map((w, idx) => {
    if (w.type === 'connection') {
      return <ConnectionWidget key={'conn' + idx} widget={w} unitId={unitId} actor={actor} liveState={liveState} stateField={stateField} connectionField={connectionField} onlineConnection={onlineConnection}/>;
    }
    if (w.type === 'video' && VideoCanvas && MediaWidget && w.endpoint?.startsWith('/api/')) {
      return (
        <MediaWidget key={'cam' + idx} label="视频" title="实时视频" ready={onlineConnection} emptyText="等待视频连接">
          <VideoCanvas connected={onlineConnection} endpoint={w.endpoint}/>
        </MediaWidget>
      );
    }
    if (w.type === 'map' && MapWidget && w.endpoint?.startsWith('/api/')) {
      return <MapWidget key={'map' + idx} connected={onlineConnection} endpoint={w.endpoint}/>;
    }
    return <span key={'unsupported' + idx} className="device-widget-unsupported">控件不可用：{w.type}</span>;
  }).filter(Boolean);

  if (!nodes.length) return null;
  return nodes;
}
window.fsmWidget = fsmWidget;
