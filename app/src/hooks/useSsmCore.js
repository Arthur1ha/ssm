/* useSsmCore — read-only device snapshot + authenticated server events. */
function isSpaceDevice(device) {
  return Boolean(device?.unit_id && device.agent_type && device.agent_type !== 'decision' && device.hw_platform !== 'cloud');
}

function mergeDeviceState(previous, unitId, state, cursors = new Map()) {
  if (!state || typeof state !== 'object' || !Object.keys(state).length) return previous;
  const current = previous[unitId]?.state;
  if (!cursors.has(unitId)) cursors.set(unitId, new Set());
  const next = mergeStateSnapshot(current, state, cursors.get(unitId));
  if (next === current) return previous;
  return { ...previous, [unitId]: { ...(previous[unitId] || {}), state: next } };
}

function useSsmCore() {
  const { useState, useEffect, useRef, useCallback } = React;
  const [connected, setConnected] = useState(apiClient.eventsConnected);
  const [agents, setAgents] = useState([]);
  const [loadingAgents, setLoadingAgents] = useState(true);
  const [hasLoadedAgents, setHasLoadedAgents] = useState(false);
  const [agentsError, setAgentsError] = useState('');
  const [unitData, setUnitData] = useState({});
  const refreshSeqRef = useRef(0);
  const stateCursors = useRef(new Map());
  const liveStatus = useRef(new Map());

  useEffect(() => {
    const detach = companionPresentation.attach(apiClient);
    return () => { detach(); companionPresentation.reset(); };
  }, []);

  useEffect(() => {
    companionPresentation.syncDevices(agents, unitData, connected && apiClient.devicesSynced !== false);
  }, [agents, unitData, connected]);

  const refreshAgents = useCallback(async () => {
    const seq = ++refreshSeqRef.current;
    // A delta received after the request began takes precedence over its snapshot.
    liveStatus.current.clear();
    setLoadingAgents(true);
    setAgentsError('');
    try {
      const devices = await apiClient.request('/api/devices');
      if (seq !== refreshSeqRef.current) return [];
      const list = (Array.isArray(devices) ? devices : []).filter(isSpaceDevice)
        .map(device => ({...device, online:liveStatus.current.get(device.unit_id) ?? device.online === true}));
      setAgents(list);
      setUnitData(previous => list.reduce(
        (data, device) => mergeDeviceState(data, device.unit_id, device.state, stateCursors.current), previous
      ));
      setHasLoadedAgents(true);
      apiClient.devicesSynced = true;
      if (apiClient.dispatchEvent) apiClient.dispatchEvent(new Event('devices-synced'));
      return list;
    } catch (error) {
      if (seq !== refreshSeqRef.current) return [];
      setAgentsError(apiErrorText(error, '设备服务暂时不可用，请重试'));
      return [];
    } finally {
      if (seq === refreshSeqRef.current) setLoadingAgents(false);
    }
  }, []);

  useEffect(() => { refreshAgents(); }, [refreshAgents]);

  useEffect(() => {
    const connectedHandler = () => {
      setConnected(true);
      apiClient.devicesSynced = false;
      if (apiClient.dispatchEvent) apiClient.dispatchEvent(new Event('devices-syncing'));
      // SSE carries changes, so one snapshot closes gaps after reconnect.
      refreshAgents();
    };
    const disconnectedHandler = () => {
      setConnected(false);
      apiClient.devicesSynced = false;
    };
    const serverEventHandler = event => {
      const outer = event.detail || {};
      const payload = outer.payload || outer.data || outer;
      const kind = outer.type || payload.type || outer.event;
      if (!['device', 'card', 'status', 'state', 'event'].includes(kind)) return;
      const unitId = payload.unit_id;
      if (!unitId) return;
      if (typeof payload.online === 'boolean') liveStatus.current.set(unitId, payload.online);
      const isCardUpdate = Object.prototype.hasOwnProperty.call(payload, 'card');
      if (isCardUpdate) {
        ++refreshSeqRef.current;
        setLoadingAgents(false);
      }
      setAgents(previous => {
        const card = payload.card && typeof payload.card === 'object' ? payload.card : null;
        if (isCardUpdate) {
          const kept = previous.filter(device => device.unit_id !== unitId
            && !(card && device.unit_id === card.device_id && card.unit_id !== card.device_id));
          return isSpaceDevice(card) ? [...kept, { ...card, online:payload.online ?? card.online === true }] : kept;
        }
        if (typeof payload.online !== 'boolean') return previous;
        return previous.map(device => device.unit_id === unitId && device.online !== payload.online
          ? { ...device, online:payload.online } : device);
      });
      if (isCardUpdate) {
        setUnitData(previous => payload.card
          ? mergeDeviceState(previous, unitId, payload.card.state || {}, stateCursors.current)
          : Object.fromEntries(Object.entries(previous).filter(([id]) => id !== unitId)));
        refreshAgents();
      }
      if (payload.state || payload.event) {
        setUnitData(previous => {
          const withState = payload.state ? mergeDeviceState(previous, unitId, payload.state, stateCursors.current) : previous;
          return payload.event
            ? { ...withState, [unitId]: { ...(withState[unitId] || {}), event: payload.event } }
            : withState;
        });
      }
    };
    apiClient.addEventListener('events-open', connectedHandler);
    apiClient.addEventListener('events-error', disconnectedHandler);
    apiClient.addEventListener('server-event', serverEventHandler);
    apiClient.openEvents();
    return () => {
      apiClient.removeEventListener('events-open', connectedHandler);
      apiClient.removeEventListener('events-error', disconnectedHandler);
      apiClient.removeEventListener('server-event', serverEventHandler);
    };
  }, [refreshAgents]);

  return { connected, agents, loadingAgents, hasLoadedAgents, agentsError, unitData, refreshAgents };
}
window.useSsmCore = useSsmCore;
