/* FsmDevicePage — 通用状态机设备页。
 * 标题显示连接状态，画布统一展示状态与转移，富控件和对话按需呈现。
 * 核心控制由 Agent Card 的 transport / state_machine 驱动。
 */
function FsmDevicePage({ unitId, device, liveState, onBack, actor, sessionId, activityQuestion, trainingLocation }) {
  const { useState, useEffect, useRef, useMemo } = React;
  const [busyProgress,setBusyProgress] = useState(null);

  /* Card from /api/devices and SSE is authoritative. Fetch only fills a missing snapshot. */
  const [fetchedCard, setFetchedCard] = useState(null);
  const card = device?.transport || device?.state_machine ? device
    : fetchedCard?.unit_id === unitId ? fetchedCard : device;
  const sm = card?.state_machine || null;
  const transport = card?.transport || null;
  const cardLoaded = !!card;
  const [streamState, setStreamState] = useState(null);
  const [streamHealth, setStreamHealth] = useState(null);
  const [eventsHealthy, setEventsHealthy] = useState(apiClient.eventsConnected !== false && apiClient.devicesSynced !== false);
  useEffect(() => {
    const opened = () => setEventsHealthy(false);
    const synced = () => setEventsHealthy(apiClient.eventsConnected !== false);
    const closed = () => setEventsHealthy(false);
    apiClient.addEventListener('events-open', opened);
    apiClient.addEventListener('events-error', closed);
    apiClient.addEventListener('devices-syncing', closed);
    apiClient.addEventListener('devices-synced', synced);
    return () => {
      apiClient.removeEventListener('events-open', opened);
      apiClient.removeEventListener('events-error', closed);
      apiClient.removeEventListener('devices-syncing', closed);
      apiClient.removeEventListener('devices-synced', synced);
    };
  }, []);
  const training = useTraining(unitId, {sessionId,canEdit:actor === 'admin'});
  const responsePolicies = useResponsePolicies(unitId, {sessionId,canEdit:actor === 'admin'});
  const workboards = useWorkboards(unitId,{sessionId,canEdit:actor==='admin',capabilityHash:training.catalog?.hash || responsePolicies.catalog?.hash});
  const [workspaceView,setWorkspaceView]=useState('behavior');
  const [responseSelection,setResponseSelection]=useState(null);
  const [responseDirty,setResponseDirty]=useState(false),[pendingResponseExit,setPendingResponseExit]=useState(false);
  const responseExitDialog=useRef(null);
  useEffect(()=>{
    if(!pendingResponseExit)return;
    const previous=document.activeElement;
    responseExitDialog.current?.querySelector('button')?.focus({preventScroll:true});
    const trap=event=>{
      if(event.key==='Escape'){event.preventDefault();setPendingResponseExit(false);return;}
      if(event.key!=='Tab')return;
      const buttons=responseExitDialog.current?.querySelectorAll('button');
      if(!buttons?.length)return;
      if(event.shiftKey && document.activeElement===buttons[0]){event.preventDefault();buttons[buttons.length-1].focus();}
      else if(!event.shiftKey && document.activeElement===buttons[buttons.length-1]){event.preventDefault();buttons[0].focus();}
    };
    window.addEventListener('keydown',trap);
    return()=>{window.removeEventListener('keydown',trap);if(previous?.isConnected)previous.focus({preventScroll:true});};
  },[pendingResponseExit]);
  const [trainingSelection, setTrainingSelection] = useState(null);
  const updateTrainingSelection=React.useCallback(selection=>setTrainingSelection(previous=>{
    const transition=selection?.transition_id || selection?.id;
    const next=transition || selection?.teaching_id?{unit_id:unitId,
      ...(transition?{transition_id:transition}:{}),
      ...(selection?.teaching_id?{teaching_id:selection.teaching_id}:{}),
      ...(selection?.proposal_id?{proposal_id:selection.proposal_id}:{}),
    }:null;
    return ['unit_id','transition_id','teaching_id','proposal_id'].every(key=>previous?.[key]===next?.[key])?previous:next;
  }),[unitId]);
  const [workspaceTarget,setWorkspaceTarget] = useState(null);
  const [workspacePath,setWorkspacePath]=useState([]);
  const openedTeaching = useRef(null);
  const [currentDraftName,setCurrentDraftName] = useState('新的行为');
  const [workspaceDirty,setWorkspaceDirty] = useState(false);
  const [workspaceRequest,setWorkspaceRequest] = useState(null);
  const [pendingNavigation,setPendingNavigation] = useState(null);
  const navigationSequence = useRef(0);
  const navigationDialog = useRef(null);
  useEffect(()=>{
    if(!pendingNavigation)return;
    const previous=document.activeElement;
    navigationDialog.current?.querySelector('button')?.focus({preventScroll:true});
    const trap=event=>{
      if(event.key!=='Tab')return;
      const buttons=navigationDialog.current?.querySelectorAll('button');
      if(!buttons?.length)return;
      if(event.shiftKey && document.activeElement===buttons[0]){event.preventDefault();buttons[buttons.length-1].focus();}
      else if(!event.shiftKey && document.activeElement===buttons[buttons.length-1]){event.preventDefault();buttons[0].focus();}
    };
    window.addEventListener('keydown',trap);
    return()=>{window.removeEventListener('keydown',trap);if(previous?.isConnected)previous.focus({preventScroll:true});};
  },[pendingNavigation]);
  const behaviorDraftRef = useRef(null);
  const openWorkspace = navigation => {
    setPendingNavigation(null);
    if(navigation.kind==='board'){
      setWorkspaceView('response');setTrainingSelection(null);
      setWorkspacePath([]);setWorkspaceDirty(false);
      behaviorDraftRef.current=null;
      if(!navigation.resume){
        setResponseDirty(false);
        const policyId=navigation.policyId;
        const boardId=navigation.id;
        setResponseSelection({workboard:true,board_id:boardId || null,policy_id:policyId || null,
          projection:!boardId && !!policyId,action:navigation.action,nonce:++navigationSequence.current});
      }
      return;
    }
    setWorkspaceView('behavior');
    setResponseDirty(false);
    setWorkspacePath(navigation.behaviorPath || []);
    if(navigation.resume)return;
    const selected=navigation.kind==='record' ? training.records.find(item=>item.teaching_id===navigation.id)
      : navigation.kind==='proposal' ? trainingProposalBehavior(training.proposals.find(item=>item.proposal_id===navigation.id),navigation.behaviorId) : null;
    const transitionId=trainingTransitionIds(selected)[0];
    setWorkspaceTarget(navigation.kind==='record' ? {teaching_id:navigation.id}
      : navigation.kind==='proposal' && selected ? {proposal_id:navigation.id,behavior_id:selected.teaching_id} : navigation.kind==='new' ? {draft:true} : null);
    setWorkspaceRequest({kind:navigation.kind,...(navigation.discard?{discard:true}:{}),
      ...(navigation.reusable?{reusable:true}:{}),
      ...(navigation.name?{name:navigation.name}:{}),request:++navigationSequence.current});
    setTrainingSelection(selected ? {unit_id:unitId,...(transitionId?{transition_id:transitionId}:{}),
      ...(navigation.kind==='record'?{teaching_id:navigation.id}:{proposal_id:navigation.id,teaching_id:selected.teaching_id}),
      summaryText:selected.name || selected.after?.name || '请直接输入新的要求。'} : null);
    setCurrentDraftName(navigation.name || selected?.name || selected?.after?.name || '新的行为');
    setPendingNavigation(null);
  };
  const navigateWorkspace = navigation => {
    void continuousVelocity.stop('view_changed');
    const replacingResponse=workspaceView==='response' && !navigation.resume && responseDirty;
    if ((!navigation.resume && workspaceView==='behavior' && workspaceDirty) || replacingResponse) setPendingNavigation(navigation);
    else openWorkspace(navigation);
  };
  useEffect(() => {
    setTrainingSelection(null); setWorkspaceTarget(null);
    setWorkspacePath([]);
    setWorkspaceDirty(false);setPendingNavigation(null);setWorkspaceRequest(null);setCurrentDraftName('新的行为');
    setWorkspaceView('behavior');setResponseSelection(null);setResponseDirty(false);
    behaviorDraftRef.current=null;
  }, [training.resetVersion,unitId]);
  useEffect(() => {
    const behavior=trainingProposalBehavior(training.proposal);
    if(behavior)setWorkspaceTarget({proposal_id:behavior.proposal_id,behavior_id:behavior.teaching_id});
  }, [training.proposal?.proposal_id]);
  const locateTrainingTransition = location => {
    if (!location || !location.id && !location.teaching_id || location.unit_id && location.unit_id!==unitId) return;
    if (location.proposal_id || location.teaching_id) navigateWorkspace({
      kind:location.proposal_id?'proposal':'record',id:location.proposal_id || location.teaching_id,behaviorId:location.teaching_id});
  };
  useEffect(() => {
    locateTrainingTransition(trainingLocation);
  }, [trainingLocation]);
  const [controlBusy, setControlBusy] = useState(false);
  const controlPending = useRef(false);
  const snapshotCursor = useRef({ unitId, state: null, retired: new Set() });

  useEffect(() => {
    if (device?.transport || device?.state_machine) return;
    const controller = new AbortController();
    fetch('/api/devices/' + encodeURIComponent(unitId) + '/agent', { signal: controller.signal })
      .then(r => r.ok ? r.json() : null)
      .then(c => { if (!controller.signal.aborted && c?.unit_id === unitId) setFetchedCard(c); })
      .catch(() => {});
    return () => controller.abort();
  }, [unitId, device?.transport, device?.state_machine]);

  /* ── 对话 ── */
  const greeting = getAgentOpeningLine(card || unitId);
  const initialMsg = {
    id: 'welcome', type: 'ai', agent: unitId,
    text: greeting,
  };
  const [messages, setMessages] = useSessionTranscript(sessionId, `device:${unitId}`, greeting ? [initialMsg] : []);
  const chatRows = useMemo(() => trainingTimeline(messages, actor === 'admin' ? training.proposals : []), [messages,training.proposals,actor]);
  useEffect(() => {
    setMessages(previous => {
      if (previous[0]?.id !== 'welcome' || previous[0].text === greeting) return previous;
      return [{ ...previous[0], text: greeting }, ...previous.slice(1)];
    });
  }, [greeting]);
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const stoppingRef = useRef(false);
  const [pendingRunId, setPendingRunId] = useState(null);
  const [pendingQuestion, setPendingQuestion] = useState('');
  const [execution, setExecution] = useState('');
  const seenReplies = useRef(new Set());
  const activeRun = useRef(null);
  const pendingRuns = useRef(new Map());
  const nextRequestId = useRef(Date.now());
  const nextProcessId = useRef(0);
  const controlScope = useRef(null);
  controlScope.current = `${sessionId || ''}:${unitId}`;
  const forgetRun = runId => {
    clearTimeout(pendingRuns.current.get(runId)?.timer);
    pendingRuns.current.delete(runId);
  };
  const retainRun = runId => {
    const pending = pendingRuns.current.get(runId);
    if (!pending) return;
    clearTimeout(pending.timer);
    pendingRuns.current.set(runId, { ...pending,
      timer: setTimeout(() => forgetRun(runId), 180000) });
  };
  const insertAfterRequest = (rows, requestId, row) => {
    for (let index = rows.length - 1; index >= 0; index--) {
      if (rows[index].requestId === requestId) {
        return [...rows.slice(0, index + 1), row, ...rows.slice(index + 1)];
      }
    }
    return [...rows, row];
  };
  const appendProcess = (requestId, text, eventId, event = {}) => {
    text = typeof event.text === 'string' && event.text.trim() ? event.text.trim() : text;
    if (!processHasContent({...event,text})) return;
    const row = { ...processRecord(event), id: `${requestId}:process:${eventId || ++nextProcessId.current}`,
      type: 'process', agent: unitId, requestId, text, eventId };
    setMessages(previous => {
      const identity = event.source_event_id || eventId;
      const existing = identity ? previous.findIndex(message => message.type === 'process'
        && message.requestId === requestId && (message.source_event_id || message.eventId) === identity) : -1;
      if (existing >= 0) return previous.map((message,index) => index === existing ? mergeProcessFact(message,row) : message);
      const endIndex = previous.findIndex(message => message.requestId === requestId
        && message.type === 'ai');
      if (endIndex >= 0) return [...previous.slice(0, endIndex), row,
        ...previous.slice(endIndex)];
      return insertAfterRequest(previous, requestId, row);
    });
  };
  const finishMessage = (requestId, text, eventId, isError = false, emotion) => {
    if (!text) return;
    setMessages(previous => {
      const finalIndex = previous.findIndex(message => message.type === 'ai'
        && message.requestId === requestId);
      if (finalIndex >= 0) {
        if (isError && !previous[finalIndex].isError) return previous;
        return previous.map((message, index) => index === finalIndex
          ? { ...message, text, eventId, final: true, isError, emotion } : message);
      }
      return insertAfterRequest(previous, requestId,
        { id: `${requestId}:reply`, type: 'ai', agent: unitId,
          requestId, text, eventId, final: true, isError, emotion });
    });
  };
  useEffect(() => () => {
    pendingRuns.current.forEach(entry => clearTimeout(entry.timer));
    pendingRuns.current.clear();
  }, [unitId]);
  useEffect(() => {
    const onEvent = event => {
      const item = event.detail || {};
      if (item.agent_id !== unitId) return;
      const autonomous = item.scope === 'space' && ['autonomous', 'object_search'].includes(item.source);
      const rootRunId = pendingRuns.current.has(item.run_id) ? item.run_id : item.parent_run_id;
      const pending = pendingRuns.current.get(rootRunId);
      if (!autonomous && (!pending || pending.kind !== 'behavior'
          && !['device_chat', 'object_search'].includes(item.source))) return;
      if (pending?.superseded && !(item.type === 'agent_progress'
          && (item.fact_kind === 'result' || item.public_result))) return;
      if (pending?.kind === 'behavior' && item.run_id !== rootRunId
          && ['agent_reply','reply_error'].includes(item.type)) return;
      const requestId = autonomous ? `auto:${item.run_id || item.event_id}` : pending.key;
      if (item.type === 'agent_reply' && item.text) {
        if (!autonomous && item.run_id===rootRunId && item.status==='needs_clarification') {
          setPendingRunId(rootRunId);setPendingQuestion(item.question || item.text);
        }
        const replyKey = `${item.run_id}:${item.source_event_id || item.event_id}`;
        if (seenReplies.current.has(replyKey)) return;
        seenReplies.current.add(replyKey);
        finishMessage(requestId, item.text, item.event_id, false, item.emotion);
        if (!autonomous) {
          retainRun(rootRunId);
          if (activeRun.current === rootRunId && item.run_id === rootRunId) {
            setSending(false);
            activeRun.current = null;
          }
        }
      } else if (item.type === 'run_stage' || item.type === 'agent_progress') {
        if (!autonomous && activeRun.current === rootRunId) setBusyProgress(item);
        if (item.stage !== 'finished' || processHasContent(item)) {
          appendProcess(requestId, item.stage === 'narrated' ? '' : item.text || '', item.event_id, item);
        }
        if (item.stage === 'finished' && !autonomous && !pending?.superseded && activeRun.current === rootRunId
            && item.run_id === rootRunId) {
          setSending(false); activeRun.current=null; retainRun(rootRunId);
          if (item.status === 'needs_clarification') {
            setPendingRunId(rootRunId);setPendingQuestion(previous=>item.question || previous);
          }
        }
      } else if (item.type === 'reply_error') {
        const message = item.text || '这次没能给出完整回复，请稍后再试。';
        finishMessage(requestId, message, item.event_id, true);
        if (!autonomous) {
          retainRun(rootRunId);
          if (activeRun.current === rootRunId && item.run_id === rootRunId) {
            setSending(false);
            activeRun.current = null;
          }
        }
      }
    };
    apiClient.addEventListener('server-event', onEvent);
    return () => apiClient.removeEventListener('server-event', onEvent);
  }, [unitId]);
  const [go2AssetsOpen, setGo2AssetsOpen] = useState(false);
  const [lampAssetsOpen, setLampAssetsOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [capabilitiesOpen, setCapabilitiesOpen] = useState(false);
  const reportExecution = result => setExecution(commandBus.describe(result));

  // 命令反馈是短暂提示；设备的当前状态由下方实时状态图呈现。
  useEffect(() => {
    if (!execution || execution.startsWith('正在')) return;
    const timer = setTimeout(() => setExecution(''), 4500);
    return () => clearTimeout(timer);
  }, [execution]);

  /* Every Card replacement, including removed fields, immediately replaces the UI. */
  const modes = (card?.modes || []).filter(axis => axis.id !== 'autonomy');
  const widgets = card?.widgets || [];
  const suggestions = card?.suggestions || [];
  const [modeVals, setModeVals] = useState({});
  const modeIds = modes.map(axis => axis.id + ':' + axis.get).join(',');
  useEffect(() => {
    let active = true;
    setModeVals({});
    modes.forEach(axis => {
      if (!axis.get?.startsWith('/api/')) return;
      apiClient.request(axis.get).then(d => {
        if (active && d.mode) setModeVals(prev => ({ ...prev, [axis.id]: d.mode }));
      }).catch(() => {});
    });
    return () => { active = false; };
  }, [unitId, modeIds]);

  const switchMode = async (axis, value) => {
    if (offline || stateHealth === 'reconnecting' || !axis.set_action) return;
    await continuousVelocity.stop('user_command');
    commandBus.command(unitId, axis.set_action, { axis: axis.id, value }).then(result => {
      if (result.mode === value) {
        setModeVals(prev => ({ ...prev, [axis.id]: value }));
        setExecution('模式已更新');
      } else reportExecution(result);
    }).catch(error => reportExecution({result:'error', error:apiErrorText(error)}));
  };

  useEffect(() => {
    const url = transport?.state_stream;
    setStreamState(null);
    setStreamHealth(null);
    if (!url || !url.startsWith('/api/')) return;
    let active = true;
    const es = new EventSource(url);
    const health = value => setStreamHealth({unitId,url,value});
    // Opening a transport does not confirm a device state snapshot.
    es.onopen = () => { if (active) health('reconnecting'); };
    es.onerror = () => { if (active) health('reconnecting'); };
    es.onmessage = event => {
      if (!active) return;
      try {
        const state = JSON.parse(event.data);
        if (!state || typeof state !== 'object' || Array.isArray(state) || !Object.keys(state).length) return;
        const cursor = snapshotCursor.current;
        if (cursor.unitId !== unitId) return;
        const next = mergeStateSnapshot(cursor.state,state,cursor.retired);
        // A rejected revision or retired epoch cannot restore stream health.
        if (next === cursor.state && next !== state) return;
        cursor.state = next;
        setStreamState({unitId,url,state:next});
        health('live');
      } catch (_) {}
    };
    return () => { active = false; es.close(); };
  }, [unitId, transport?.state_stream]);

  const snapshot = liveState?.state || card?.state || {};
  if (snapshotCursor.current.unitId !== unitId) {
    snapshotCursor.current = { unitId, state: null, retired: new Set() };
  }
  const cursor = snapshotCursor.current;
  cursor.state = mergeStateSnapshot(cursor.state, snapshot, cursor.retired);
  cursor.state = mergeStateSnapshot(cursor.state, streamState?.unitId === unitId
    && streamState.url === transport?.state_stream ? streamState.state : null, cursor.retired);
  const runtimeState = cursor.state || {};
  const regions = stateMachineRegions(sm);
  const primaryRegion = primaryStateRegion(sm);
  const streamReady = !transport?.state_stream || streamHealth?.unitId === unitId
    && streamHealth.url === transport.state_stream && streamHealth.value === 'live';
  const stateHealth = eventsHealthy && streamReady ? 'live' : 'reconnecting';
  const connectionField = sm?.connection_field || '';
  const current = runtimeState[primaryRegion?.state_field] || '';
  const connected = connectionField ? runtimeState[connectionField] === true : !!(card?._online ?? card?.online);
  const offline = !(card?._online ?? card?.online) || (connectionField && !connected);
  const runtimeLive = !offline && stateHealth === 'live';
  const nativeMovement=regions.flatMap(region=>(region.transitions || []).map(transition=>({region,transition})))
    .find(({transition})=>transition.velocity_control);
  const nativeReady=!!nativeMovement && runtimeLive
    && (!sm?.freshness_field || runtimeState[sm.freshness_field]!==false)
    && [nativeMovement.transition.src,nativeMovement.transition.dst].includes(runtimeState[nativeMovement.region.state_field])
    && stateRegionActive(nativeMovement.region,regions,runtimeState);
  const continuousVelocity=useContinuousVelocity({unitId,ready:nativeReady,
    connectionKey:`${sessionId || ''}:${runtimeState.epoch || ''}:${JSON.stringify(nativeMovement?.transition.velocity_control || null)}`,
    onResult:receipt=>{
      const accepted=['accepted','ok'].includes(receipt.result?.result) && !receipt.result?.ignored;
      const direction=BehaviorMaterials.valueLabel(receipt.params.direction),speed=receipt.params.speed;
      const text=receipt.kind==='start' ? accepted
        ? `已开始持续${direction}，速度 ${speed}${String(receipt.params.direction).startsWith('turn_')?' 弧度/秒':' 米/秒'}；实际运动状态等待设备反馈。`
        : `移动未能启动：${commandBus.describe(receipt.result)}`
        : accepted ? '停止指令已发送，等待设备确认停稳。' : '停止结果尚未确认，请查看设备当前状态。';
      setExecution(text);
      const requestId=`velocity:${++nextRequestId.current}:${receipt.kind}`;
      setMessages(previous=>[...previous,{id:requestId,type:'system',source:'device_control',agent:unitId,
        requestId,status:accepted?'accepted':receipt.result?.result || 'unknown',text}]);
    }});
  const localizationCursor=useRef({unitId,session:null});
  useEffect(()=>{
    if(localizationCursor.current.unitId!==unitId) localizationCursor.current={unitId,session:null};
    if(!connected)return;
    const session=runtimeState.localization_session_id || null;
    if(session===localizationCursor.current.session)return;
    localizationCursor.current.session=session;
    // Capabilities bound to a localization session refresh on that fact only.
    // Existing draft coordinates keep their original binding until edited.
    void training.load();
  },[unitId,connected,runtimeState.localization_session_id,training.load]);
  useEffect(() => {
    companionPresentation.updateDevice(unitId, {
      card, state:runtimeState, connected:eventsHealthy, health:stateHealth,
    });
  }, [unitId, card, runtimeState, eventsHealthy, stateHealth]);
  const meta = getAgentMeta(card || { unit_id: unitId, name: unitId });
  const ACCENT = meta.color;
  const hasUserMsg = messages.some(m => m.type === 'user');
  const statusLabel = runtimeState.connection_state === 'connecting' ? '连接中'
    : offline ? '未连接' : stateHealth === 'reconnecting' ? '状态同步中' : '在线';
  const safetyTransitions = regions.flatMap(region => (region.transitions || [])
    .filter(t => t.safety && t.action && t.src === runtimeState[region.state_field]));
  const safetyAction = safetyTransitions[0] || (connected
    ? regions.flatMap(region => region.transitions || []).find(t => t.safety && t.action) : null);
  const effectiveModeVals = { ...modeVals };
  modes.forEach(axis => {
    if (axis.state_field && runtimeState[axis.state_field] != null) effectiveModeVals[axis.id] = runtimeState[axis.state_field];
  });

  /* ── 派发 FSM 转移 ── */
  const dispatchTransition = async t => {
    if(t?.velocity_control)return continuousVelocity.start(t,t.control_params || {});
    const immediate=t?.safety || regions.some(region=>stateActionStopsMotion(region,t));
    const stopped=continuousVelocity.stop('user_command');
    if(!immediate)await stopped;
    if (offline) { setExecution('设备未连接，暂不能执行动作'); return; }
    if (!immediate && stateHealth === 'reconnecting') {
      setExecution('状态连接正在恢复，等待最新状态'); return;
    }
    if (!immediate && controlPending.current) {
      setExecution('正在等待本次执行结果，请勿重复操作'); return;
    }
    if (!t?.action) {
      setExecution(t?.hint || '当前状态不允许这个动作');
      return;
    }
    if (!immediate) { controlPending.current = true; setControlBusy(true); }
    const scope = controlScope.current;
    const requestId = `control:${++nextRequestId.current}`;
    setMessages(previous => [...previous, {id:requestId,type:'system',source:'device_control',
      agent:unitId,requestId,status:'pending',text:stateCommandFeedback(sm,t,null)}]);
    const finishControl = result => {
      if (controlScope.current !== scope) return;
      reportExecution(result);
      setMessages(previous => previous.map(message => message.id === requestId
        ? {...message,status:result?.result || 'unknown',
          text:stateCommandFeedback(sm,t,result || {result:'unknown'},value => commandBus.describe(value))}
        : message));
    };
    setExecution(t.prepare_action ? '正在先起身，确认站稳后执行目标动作…'
      : t.dispatch_only ? '正在发送指令…' : '正在等待设备执行反馈…');
    try {
      const fixedParams=Object.fromEntries((t.training_fixed_params || [])
        .filter(key=>Object.hasOwn(t.params || {},key)).map(key=>[key,t.params[key]]));
      const params = t.control_params ? {...t.control_params,...fixedParams}
        : t.id ? fixedParams : (t.params || {});
      if(unitId==='go2' && t.action==='NAVIGATE'){
        const currentMap=runtimeState.localization_session_id || training.catalog?.bindings?.localization_session_id;
        if(params.target_type==='coordinate' && (!currentMap || params.localization_session_id!==currentMap)){
          finishControl({result:'blocked',message:'定位地图已变化，请重新设置坐标。'});
          return;
        }
        // The native API binds its own live map token. Saved behavior
        // definitions retain their original, server-validated map binding.
        if(params.target_type==='coordinate')params.expected_localization_session_id=params.localization_session_id;
        delete params.localization_session_id;
      }
      const result = await commandBus.command(unitId, t.prepare_action || t.action,
        t.prepare_action ? {cmd:t.action,prepare_standing:true} : params);
      finishControl(result);
    } catch (error) {
      finishControl({ result: 'error', error: apiErrorText(error, '这次请求没有完成，请检查设备状态') });
    } finally {
      if (!immediate) { controlPending.current = false; setControlBusy(false); }
    }
  };

  /* A triangle submits one complete transition through the role Graph. The
   * editor never dispatches when nodes, connections or parameters change. */
  const executeBehavior = async payload => {
    await continuousVelocity.stop('user_command');
    if (offline) throw new Error('设备未连接，暂不能执行动作');
    if (stateHealth !== 'live') throw new Error('状态连接正在恢复，等待最新状态');
    if (stoppingRef.current) throw new Error('正在停止当前任务');
    if (controlPending.current) throw new Error('正在等待本次执行结果，请勿重复操作');
    const runId = (unitId === 'go2' ? 'go2_' : 'lamp_') + crypto.randomUUID().replaceAll('-','');
    const requestId = `behavior:${++nextRequestId.current}`;
    const scope = controlScope.current;
    const previous = activeRun.current;
    if (previous && pendingRuns.current.has(previous)) {
      pendingRuns.current.get(previous).superseded=true;
      retainRun(previous);
    }
    activeRun.current=runId;
    pendingRuns.current.set(runId,{key:requestId,kind:'behavior',timer:null,controller:new AbortController()});
    controlPending.current=true;setControlBusy(true);setSending(true);
    setPendingRunId(null);
    setBusyProgress({stage:'planning',ts:Date.now()/1000});
    const name = payload.name || '所选转换';
    setExecution(`正在执行${name}，等待设备反馈…`);
    setMessages(previous => [...previous,{id:requestId,type:'system',source:'device_control',
      agent:unitId,runId,requestId,status:'pending',text:`正在请求执行${name}，等待设备反馈。`}]);
    try {
      const result = await commandBus.executeBehavior(unitId,{...payload,run_id:runId,
        capability_hash:training.catalog?.hash},{signal:pendingRuns.current.get(runId).controller.signal});
      if (controlScope.current !== scope || pendingRuns.current.get(runId)?.superseded) return result;
      reportExecution(result);
      setMessages(previous => previous.map(message => message.id === requestId
        ? {...message,status:result?.result || 'unknown',text:`${name}：${commandBus.describe(result)}`} : message));
      if (result?.reply || result?.response) finishMessage(requestId,result.reply || result.response,
        result.event_id,result.reply_source === 'runtime',result.emotion);
      if (result?.result === 'needs_clarification') {
        setPendingRunId(result.run_id || result.task_id || runId);
        setPendingQuestion(result.question || result.reply || result.response || '');
      }
      return result;
    } catch (error) {
      if (controlScope.current === scope) {
        const text=apiErrorText(error,'这次请求没有完成，请检查设备状态');
        setExecution(text);
        setMessages(previous=>previous.map(message=>message.id===requestId
          ? {...message,status:'error',text} : message));
      }
      throw error;
    } finally {
      retainRun(runId);
      if (controlScope.current === scope) {
        controlPending.current=false;setControlBusy(false);
        if (activeRun.current===runId) {activeRun.current=null;setSending(false);}
      }
    }
  };
  const saveBehavior = async payload => {
    const saved=await training.saveDraft(payload);
    if (saved?.teaching_id && payload.workspace_kind!=='base')setWorkspaceTarget({teaching_id:saved.teaching_id});
    return saved;
  };
  const baseControlEdits=(workboards.controlBoards || []).map(board=>({
    source_transition_id:board.source_transition_id,board,
    record:training.records.find(record=>record.teaching_id===board.behavior_id),
    policies:responsePolicies.policies.filter(policy=>board.policy_ids.includes(policy.policy_id)),
  }));
  const baseControlsReady=workboards.loaded && responsePolicies.loaded && !!training.catalog
    && baseControlEdits.every(edit=>!!edit.record);
  const saveBaseControl=async payload=>{
    if(actor!=='admin')throw new Error('需要管理员操作');
    if(!baseControlsReady)throw new Error('正在读取已保存的编排，请稍后重试。');
    const existing=baseControlEdits.find(edit=>edit.source_transition_id===payload.source_transition_id);
    const request=Statechart.baseControlSave(payload,existing);
    const receipt=await workboards.save(request.board,request.options);
    if(!receipt)return null;
    training.acceptReceipt?.(receipt);responsePolicies.acceptReceipt?.(receipt);void training.load();
    return {board:receipt.board,record:receipt.behavior,policies:receipt.policies || []};
  };
  const removeBaseControl=async(source,version={})=>{
    if(actor!=='admin')throw new Error('需要管理员操作');
    if(!baseControlsReady)throw new Error('正在读取已保存的编排，请稍后重试。');
    const existing=baseControlEdits.find(edit=>edit.source_transition_id===source);
    if((existing?.board.board_id || null)!==(version.board_id || null)
      || (existing?.record.teaching_id || null)!==(version.teaching_id || null)
      || (existing?.board.revision || 0)!==version.board_revision
      || (existing?.record.revision || 0)!==version.expected_revision)throw new Error('这条转换已有新版本，请重新打开后编辑。');
    if(!existing)return {removed:true};
    const receipt=await workboards.remove(existing.board);if(!receipt)return null;
    training.acceptReceipt?.(receipt);responsePolicies.acceptReceipt?.(receipt);void training.load();
    return {removed:true,board:receipt.board};
  };
  const renameTeaching=(navigation,name)=>{
    const current=navigation.kind==='new'?workspaceTarget?.draft
      :navigation.kind==='record'?workspaceTarget?.teaching_id===navigation.id
      :workspaceTarget?.proposal_id===navigation.id && (!navigation.behaviorId || workspaceTarget.behavior_id===navigation.behaviorId);
    if(current){
      setWorkspaceView('behavior');
      setWorkspaceRequest({kind:'rename',name,request:++navigationSequence.current});
    }
    else navigateWorkspace({...navigation,name});
  };
  const removeDraft=async navigation=>{
    if(navigation.kind==='proposal' && !await training.cancel(training.proposals.find(item=>item.proposal_id===navigation.id)))return false;
    openWorkspace({kind:'base',discard:true});return true;
  };
  const dismissResponse=()=>{
    setResponseSelection(null);setResponseDirty(false);
    setWorkspaceView('behavior');
  };

  /* ── 发送对话 ── */
  const handleSend = async (text, options = {}) => {
    if (!text || stoppingRef.current) return;
    if (options.resume===true && !pendingRunId) {
      setMessages(previous=>[...previous,{type:'system',text:'这条追问已结束，请作为新要求发送'}]);
      return;
    }
    await continuousVelocity.stop('user_command');
    const previous=activeRun.current;
    if (previous && pendingRuns.current.has(previous)) {
      pendingRuns.current.get(previous).superseded=true;
      retainRun(previous);
    }
    const resumeRunId=options.resume===true ? pendingRunId : null;
    const runId = resumeRunId || (unitId === 'go2' ? 'go2_' : 'lamp_') +
      crypto.randomUUID().replaceAll('-', '');
    if (pendingRuns.current.has(runId)) forgetRun(runId);
    const requestId = `chat:${++nextRequestId.current}`;
    setMessages(prev => [...prev, { id: `${requestId}:user`, type: 'user', text, requestId, runId }]);
    setSending(true);
    setBusyProgress({stage:'planning',ts:Date.now()/1000});
    setPendingRunId(null);
    activeRun.current = runId;
    pendingRuns.current.set(runId, { key: requestId, timer: null,controller:new AbortController() });
    const answerText = activityQuestion && unitId === 'go2'
      ? `回答你刚才的问题「${activityQuestion.text}」（${activityQuestion.question_id || activityQuestion.event_id}）：${text}`
      : text;
    const draft=behaviorDraftRef.current;
    const editingDraft=draft?.dirty && draft.complete && draft.definition && training.catalog?.hash;
    // A control's visual focus does not restrict a new conversational goal.
    // Explicitly opened teachings and actual draft edits retain their scope.
    const selectedRule = trainingSelection && (trainingSelection.teaching_id || trainingSelection.proposal_id || editingDraft)
      ? trainingSelection : null;
    const selection = selectedRule && Object.fromEntries(Object.entries(selectedRule).filter(([key]) => key !== 'summaryText'));
    const params = { message: answerText, ...(selection ? {selection} : {}), ...(unitId === 'go2' ? { task_id: runId } : { run_id: runId }) };
    if (editingDraft) {
      params.behavior_draft={definition:BehaviorDraft.authorDefinition(draft.definition),capability_hash:training.catalog.hash,
        ...(draft.layout ? {layout:draft.layout} : {}),
        ...(draft.name ? {name:draft.name} : {})};
    }
    if (resumeRunId) {
      if (unitId === 'go2') params.resume_run_id = resumeRunId;
      else { params.run_id = resumeRunId; params.resume = true; }
    }
    // Keep the opened teaching as referential context. The current message
    // can still request an independent new teaching.
    if (!selectedRule?.teaching_id && !selectedRule?.proposal_id) setTrainingSelection(null);
    commandBus.command(unitId, 'chat', params,{signal:pendingRuns.current.get(runId).controller.signal})
      .then(result => {
        if (!pendingRuns.current.has(runId)) return;
        if (pendingRuns.current.get(runId).superseded) return;
        if (activeRun.current === runId) {
          setPendingRunId(result?.result === 'needs_clarification' ? (result.run_id || result.task_id) : null);
          setPendingQuestion(result?.result === 'needs_clarification'
            ? result.question || result.reply || result.response || '' : '');
        }
        const reply = result?.reply || result?.response;
        const replyKey = `${runId}:${result?.source_event_id || result?.event_id}`;
        if (result?.event_id && reply && !seenReplies.current.has(replyKey)) {
          seenReplies.current.add(replyKey);
          finishMessage(requestId, reply, result.event_id, result.reply_source === 'runtime', result.emotion);
          if (activeRun.current === runId) {setSending(false);activeRun.current=null;}
          retainRun(runId);
        } else if (!result?.event_id || !reply) {
          const fallback = reply || result?.question || apiErrorText(
            { message: commandBus.describe(result) }, '设备暂时无法完成处理，请稍后重试。');
          if (['accepted', 'executing', 'timeout'].includes(result?.result)) {
            appendProcess(requestId, '', `pending:${runId}:${result?.result}`,
              {run_id:runId,agent_id:unitId,tool:'chat',status:result.result,dispatch_only:result.dispatch_only});
          } else {
            finishMessage(requestId, fallback, result?.event_id,
              result?.reply_source === 'runtime' || !reply && !result?.question, result?.emotion);
          }
          if (activeRun.current === runId) {setSending(false);activeRun.current=null;}
          // HTTP/query can finish before the matching SSE event. Keep its ID
          // briefly so a late reply or error still attaches to this task.
          retainRun(runId);
        }
      })
      .catch(error => {
        if (!pendingRuns.current.has(runId) || pendingRuns.current.get(runId).superseded) return;
        finishMessage(requestId, apiErrorText(error), undefined, true);
        if (activeRun.current === runId) {
          setSending(false);
          activeRun.current = null;
        }
        retainRun(runId);
      });
  };

  const handleStop = async () => {
    const runId=activeRun.current || pendingRunId;
    const pending=pendingRuns.current.get(runId) || (runId && runId===pendingRunId
      ? {key:[...messages].reverse().find(row=>row.runId===runId)?.requestId || runId,timer:null} : null);
    const scope=controlScope.current;
    if (!runId || !pending || stoppingRef.current) return;
    pending.superseded=true;
    pendingRuns.current.set(runId,pending);
    clearTimeout(pending.timer);
    stoppingRef.current=true;setStopping(true);
    try {
      const result=await commandBus.stopIntent(runId);
      pending.controller?.abort();
      if (controlScope.current!==scope) return;
      setPendingRunId(null);
      if (activeRun.current===runId) {activeRun.current=null;setSending(false);}
      setMessages(rows=>insertAfterRequest(rows,pending.key,{id:`${pending.key}:stop`,type:'system',
        requestId:pending.key,text:result.result==='superseded' ? '原任务已结束或被新任务替代' : result.physical_stop==='unknown'
          ? '流程已取消，设备停止尚未确认' : '已停止'}));
      retainRun(runId);
    } catch(error) {
      if (controlScope.current===scope) setExecution(apiErrorText(error,'停止未确认，请再次点击停止'));
    } finally {stoppingRef.current=false;setStopping(false);}
  };

  const isGo2 = unitId === 'go2' || card?.device_id === 'go2'; // dedicated asset settings only
  const isLamp = (card?.skills || []).some(skill => skill.id === 'adjust_lighting');
  const targetedProposal=workspaceTarget?.proposal_id
    ? trainingProposalBehavior(training.proposals.find(item=>item.proposal_id===workspaceTarget.proposal_id && item.unit_id===unitId),workspaceTarget.behavior_id) : null;
  const confirmedTargetId=targetedProposal?.confirmed ? targetedProposal.teaching_id : null;
  const workspaceProposal=targetedProposal?.confirmed ? null : targetedProposal;
  const workspaceRecord=training.records.find(item=>item.teaching_id===(workspaceTarget?.teaching_id || confirmedTargetId)
    && (!item.unit_id || item.unit_id===unitId)) || (targetedProposal?.confirmed
      && targetedProposal.after?.teaching_id===confirmedTargetId && Number.isInteger(targetedProposal.after?.revision)
      && targetedProposal.after.revision>0 && targetedProposal.after.definition ? targetedProposal.after : null);
  openedTeaching.current=workspaceRecord?.teaching_id || workspaceProposal?.teaching_id || workspaceProposal?.after?.teaching_id || null;
  const removeTeaching=async record=>{
    const scope=controlScope.current;
    const removed=await training.remove(record);
    if(removed && controlScope.current===scope && openedTeaching.current===record.teaching_id){
      behaviorDraftRef.current=null;
      setWorkspaceDirty(false);
      openWorkspace({kind:'base',discard:true});
    }
    return removed;
  };
  useEffect(()=>{
    if (confirmedTargetId && workspaceRecord?.teaching_id===confirmedTargetId) {
      setWorkspaceTarget({teaching_id:confirmedTargetId});
      setTrainingSelection(previous=>previous?.proposal_id===targetedProposal?.proposal_id
        ? {unit_id:unitId,teaching_id:confirmedTargetId,
          transition_id:trainingTransitionIds(workspaceRecord)[0],
          summaryText:workspaceRecord.name || previous.summaryText} : previous);
    }
  },[confirmedTargetId,workspaceRecord?.teaching_id,workspaceRecord?.revision]);
  const behaviorFacts=useMemo(()=>messages.filter(message=>message.type==='process'),[messages]);

  return (
    <div className={`device-page device-page--behavior${isGo2 ? ' device-page--go2' : ''}`} style={{
      background: 'var(--color-bg)', color: 'var(--color-text)',
      fontFamily: 'var(--font-sans)',
      paddingTop: 'env(safe-area-inset-top,0px)',
    }}>

      {/* ── 头部 ── */}
      <div className="device-page__header" style={{
        display: 'flex', alignItems: 'center', gap: 8,
        borderBottom: '1px solid var(--color-border)',
        background: 'var(--color-surface-1)',
        flexShrink: 0,
      }}>
        {/* 返回按钮 */}
        <button onClick={()=>responseDirty || workspaceDirty?setPendingResponseExit(true):onBack()} aria-label="返回空间" style={{
          background: 'none', border: 'none',
          color: 'var(--color-text-dim)', cursor: 'pointer',
          fontSize: 18, padding: '0 4px', lineHeight: 1,
          fontFamily: 'inherit', WebkitTapHighlightColor: 'transparent',
        }}>←</button>

        {/* 设备名与右侧实时状态 */}
        <div style={{ minWidth: 0, flex: '0 1 auto' }}>
          <div className="page-header__name" style={{
            color: runtimeLive ? ACCENT : 'var(--color-text-dim)',
          }}>{getAgentDisplayName(card || unitId)}</div>
        </div>
        <div className="device-header__status page-header__status" title={statusLabel}>
          <i className={runtimeLive ? '' : 'is-offline'}/>
          <span>{statusLabel}</span>
        </div>
        {!isGo2 && safetyAction && <button type="button" className="device-header__stop btn btn--danger"
          disabled={offline || !connected} onClick={() => dispatchTransition(safetyAction)}>{safetyAction.label}</button>}
        <button type="button" className="icon-button device-header__settings"
          onClick={() => setSettingsOpen(true)} aria-label="设备设置" title="设备设置"><Icon name="settings" size={16}/></button>
      </div>

      {!cardLoaded && execution && <div className="device-page__notice" role="status" aria-live="polite" style={{ padding: '8px 16px', fontSize: 'var(--text-caption)' }}>{execution}</div>}
      {cardLoaded && !isLamp && <DeviceOverview unitId={unitId} card={card} sm={sm} widgets={widgets}
        current={current} liveState={runtimeState} connected={connected} offline={offline}
        stale={stateHealth!=='live'} actor={actor} busy={controlBusy} isGo2={isGo2}
        report={reportExecution} onTransition={dispatchTransition} execution={execution}/>}
      <div className="device-page__body">
      {/* ── Card 驱动的设备画布。 ── */}
      {cardLoaded && (
        <div className="device-state-workspace device-state-workspace--behavior">
          <div className="teaching-workspace-shell">
          <TeachingLibrary training={training} policies={responsePolicies} workboards={workboards} canEdit={actor==='admin'}
            target={workspaceTarget} responseSelection={responseSelection} activeView={workspaceView}
            draftName={currentDraftName} onNavigate={navigateWorkspace} onRemove={removeTeaching}
            onRename={renameTeaching} onRemoveDraft={removeDraft}/>
          <div className="device-workspace-content">
          <div className="device-workspace-panel" aria-label={workspaceTarget?'行为编辑':'基础状态机'} hidden={workspaceView!=='behavior'}>
          {!!workspacePath.length && <nav className="workbench-breadcrumb" aria-label="行为层级路径">
            {workspacePath.map((item,index)=><React.Fragment key={`${item.id}:${index}`}>
              <button type="button" disabled={!training.records.some(record=>record.teaching_id===item.id)}
                onClick={()=>navigateWorkspace({kind:'record',id:item.id,behaviorPath:workspacePath.slice(0,index)})}>{item.name}</button><span aria-hidden="true">/</span>
            </React.Fragment>)}<span>{currentDraftName}</span>
          </nav>}
          <BehaviorWorkspace key={unitId} card={card} catalog={training.catalog}
            behaviorRecords={workboards.loaded?training.records.filter(record=>!workboards.ownedBehaviorIds.includes(record.teaching_id)):[]}
            onOpenBehavior={id=>navigateWorkspace({kind:'record',id,behaviorPath:[...workspacePath,
              ...(training.records.some(record=>record.teaching_id===workspaceRecord?.teaching_id)?[{id:workspaceRecord.teaching_id,name:currentDraftName}]:[])]})}
            active={workspaceView==='behavior'}
            record={workspaceRecord} proposal={workspaceProposal} liveState={runtimeState}
            workspaceRequest={workspaceRequest} onDirtyChange={setWorkspaceDirty}
            controlContext={{offline,stale:stateHealth!=='live',actor}}
            runFacts={behaviorFacts} canEdit={actor==='admin'} busy={controlBusy}
            onSave={saveBehavior} onExecute={executeBehavior} onControl={dispatchTransition}
            baseControlEdits={baseControlEdits} baseControlsReady={baseControlsReady}
            onSaveBaseControl={saveBaseControl} onRemoveBaseControl={removeBaseControl}
            velocityControl={continuousVelocity}
            onSelection={selection=>{if(workspaceView==='behavior')updateTrainingSelection(selection);}}
            onDraftChange={draft=>{if(workspaceView!=='behavior')return;behaviorDraftRef.current=draft;
              if(draft?.name)setCurrentDraftName(previous=>previous===draft.name?previous:draft.name);
              if(draft?.workspace_kind!=='base' && draft?.dirty && draft.definition && !draft.teaching_id && !draft.proposal_id
                && !workspaceTarget?.teaching_id && !workspaceTarget?.proposal_id) {
                setWorkspaceTarget(previous=>previous?.draft?previous:{draft:true});
              }
            }}/>
          </div>
          {responseSelection && workspaceView==='response' && <div className="device-workspace-panel" aria-label="状态机编辑">
            <WorkboardWorkspace key={`${unitId}:${sessionId}`} unitId={unitId} sessionId={sessionId} card={card} training={training}
              active={workspaceView==='response'}
              policies={responsePolicies} workboards={workboards} selection={responseSelection} canEdit={actor==='admin'} onDirtyChange={setResponseDirty}
              liveState={runtimeState} runFacts={behaviorFacts} executionBusy={controlBusy}
              controlContext={{offline,stale:stateHealth!=='live',actor}}
              onSaveBehavior={training.saveDraft} onExecuteBehavior={executeBehavior}
              onBehaviorSelection={updateTrainingSelection}
              onBehaviorDraftChange={draft=>{behaviorDraftRef.current=draft;}}
              onBoardSaved={board=>setResponseSelection(previous=>({...previous,workboard:true,board_id:board.board_id,projection:false}))}
              onBoardRemoved={dismissResponse}
              />
          </div>}
          </div>
          {pendingNavigation && <div className="teaching-navigation-confirm" onKeyDown={event=>{
            if(event.key==='Escape'){event.stopPropagation();setPendingNavigation(null);}
          }}><section ref={navigationDialog} role="dialog" aria-modal="true" aria-labelledby="teaching-navigation-title">
            <h3 id="teaching-navigation-title">当前编排尚未保存</h3>
            <div className="teaching-navigation-confirm__actions"><button type="button" className="btn" onClick={()=>setPendingNavigation(null)}>继续编辑</button>
              <button type="button" className="btn" onClick={()=>openWorkspace(pendingNavigation)}>放弃修改并切换</button></div>
          </section></div>}
          </div>
        </div>
      )}

      {/* ── 共用聊天面板；离线整体置灰并禁用输入 ── */}
      <div className="device-page__chat" style={{
        filter: offline ? 'grayscale(1)' : 'none',
        opacity: offline ? 0.45 : 1,
        transition: 'filter 0.2s, opacity 0.2s',
      }}>
      <ChatPanel
        beforeMessages={<>
          {activityQuestion && <div className="device-activity-question">
            <strong>{getAgentDisplayName(unitId)}刚才问：</strong>
            <span>{activityQuestion.text}</span>
            {activityMediaUrl(activityQuestion) && <a href={activityMediaUrl(activityQuestion)}
              target="_blank" rel="noopener noreferrer">查看截图</a>}
          </div>}
        </>}
        messages={chatRows}
        training={training}
        onLocate={locateTrainingTransition}
        focusKey={trainingSelection}
        defaultAgent={unitId}
        agents={card ? [card] : []}
        inputAvatar={<CompanionAvatar unitId={unitId} agent={card} size={48}
          label={`${getAgentDisplayName(card || unitId)}的形象`}/>}
        busy={sending}
        busyProgress={busyProgress}
        suggestions={!hasUserMsg && !sending && !offline ? suggestions : []}
        onSend={handleSend} onStop={handleStop} stopping={stopping} canStop={Boolean(pendingRunId)}
        clarification={pendingRunId ? {runId:pendingRunId,text:pendingQuestion} : null}
        placeholder={offline ? '设备离线，暂不可用' : sending ? '正在处理…' : '告诉设备要做什么…'}
        disabled={offline}
      />
      </div>
      </div>
      <DeviceSettingsMenu open={settingsOpen} onClose={() => setSettingsOpen(false)}
        card={card}
        modes={modes} modeVals={effectiveModeVals} onSwitchMode={switchMode}
        offline={offline} connected={connected} safetyAction={safetyAction}
        onSafety={() => { setSettingsOpen(false); dispatchTransition(safetyAction); }}
        isGo2={isGo2} isLamp={isLamp} actor={actor} unitId={unitId}
        onGo2Settings={() => setGo2AssetsOpen(true)}
        onCapabilities={() => setCapabilitiesOpen(true)}
        onLampSettings={() => setLampAssetsOpen(true)}/>
      <DeviceCapabilitiesDrawer open={capabilitiesOpen} onClose={() => setCapabilitiesOpen(false)} card={card}/>
      {actor === 'admin' && isGo2 && <Go2AssetsDrawer open={go2AssetsOpen} onClose={() => setGo2AssetsOpen(false)}/>}
      {actor === 'admin' && isLamp && <LampAssetsDrawer unitId={unitId} open={lampAssetsOpen}
        onClose={() => setLampAssetsOpen(false)}/>}
      {pendingResponseExit && <div className="teaching-navigation-confirm"><section ref={responseExitDialog} role="dialog" aria-modal="true" aria-label="当前编排尚未保存">
        <h3>当前编排尚未保存</h3><p>返回空间不会自动保存当前修改。</p>
        <div className="teaching-navigation-confirm__actions"><button type="button" className="btn" autoFocus onClick={()=>setPendingResponseExit(false)}>继续编辑</button>
          <button type="button" className="btn" onClick={onBack}>放弃修改并返回</button></div>
      </section></div>}
    </div>
  );
}
window.FsmDevicePage = FsmDevicePage;

/* Desktop Go2 media share the chat column; mobile keeps the tabbed overview.
 * Render each widget once so changing layouts cannot create duplicate viewers. */
function DeviceOverview({unitId,card,sm,widgets=[],current,liveState={},connected,
  offline,stale,actor,busy,isGo2,report,onTransition,execution}) {
  const [desktop,setDesktop]=React.useState(()=>window.matchMedia('(min-width: 1024px)').matches);
  React.useEffect(()=>{
    const viewport=window.matchMedia('(min-width: 1024px)');
    const update=()=>setDesktop(viewport.matches);
    update();
    viewport.addEventListener('change',update);
    return()=>viewport.removeEventListener('change',update);
  },[]);
  const desktopMedia=isGo2 && desktop;
  const primary=primaryStateRegion(sm);
  const regions=stateMachineRegions(sm);
  const ordered=widgets.map((widget,index)=>({...widget,_index:index}))
    .sort((a,b)=>(a.order ?? a._index)-(b.order ?? b._index));
  const media=ordered.filter(widget=>widget.visible!==false && ['video','map'].includes(widget.type));
  const [mediaView,setMediaView]=React.useState(media[0]?.type || 'video');
  const shownMedia=media.some(widget=>widget.type===mediaView) ? mediaView : media[0]?.type;
  const prefix=`device-media-${unitId.replace(/[^a-zA-Z0-9_-]/g,'-')}`;
  const renderWidget=(widget,ready=connected)=>window.fsmWidget?.(unitId,
    liveState[widget.state_field || primary?.state_field] || current,[{...widget,
      _disabled:offline || stale || busy || !!(sm?.freshness_field && liveState[sm.freshness_field]===false)}],
    report,actor,liveState,widget.state_field || primary?.state_field,sm?.connection_field || '',ready);
  const topology=stateBoardTopology(sm,liveState);
  const modeRegions=regions.filter(region=>(region.transitions || []).some(edge=>edge.action==='LIFE'));
  const modeRegionIds=new Set(modeRegions.map(region=>region.id));
  const modeNodes=topology.nodes.filter(node=>modeRegionIds.has(node.region.id)).sort((a,b)=>{
    const childA=modeRegionIds.has(a.region.parent?.region) ? 0 : 1;
    const childB=modeRegionIds.has(b.region.parent?.region) ? 0 : 1;
    return childA-childB;
  });
  const modeEdges=topology.edges.filter(edge=>modeRegionIds.has(edge.region.id)).map(edge=>({...edge,
    reason:!edge.transition.action ? '' : edge.active
      ? stateActionReason(sm,edge.region,edge.transition,liveState,{offline,stale,busy,actor})
      : '当前状态不可切换'}));
  const selectedMode=modeNodes.find(node=>node.current);
  const postureFresh=!offline && !stale && (!sm?.freshness_field || liveState[sm.freshness_field]!==false);
  const posture=postureFresh && primary && liveState[primary.state_field]!=null
    ? stateRegionLabel(primary,liveState) : '待确认';
  return <section className={`device-overview${media.length ? '' : ' device-overview--without-media'}`}
    aria-label={desktopMedia ? '设备实况' : '设备实况与运行模式'}>
    {media.length>0 && <section className="device-overview__media" aria-label="视频与地图">
      {!desktopMedia && <div className="device-overview__media-tabs" role="tablist" aria-label="选择视频或地图"
        onKeyDown={event=>{
          const index=media.findIndex(widget=>widget.type===shownMedia);
          if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
          event.preventDefault();
          const next=event.key==='Home' ? 0 : event.key==='End' ? media.length-1
            : (index+(event.key==='ArrowRight' ? 1 : media.length-1))%media.length;
          setMediaView(media[next].type);
          event.currentTarget.querySelectorAll('[role="tab"]')[next]?.focus();
        }}>
        {media.map(widget=><button key={widget.type} type="button" role="tab"
          id={`${prefix}-tab-${widget.type}`} aria-controls={`${prefix}-panel-${widget.type}`}
          aria-selected={shownMedia===widget.type} tabIndex={shownMedia===widget.type ? 0 : -1}
          onClick={()=>setMediaView(widget.type)}>{widget.type==='video' ? '视频' : '地图'}</button>)}
      </div>}
      <div className="device-overview__media-viewport">
        {media.map(widget=><div key={widget.type} role={desktopMedia ? 'region' : 'tabpanel'} tabIndex={0}
          id={`${prefix}-panel-${widget.type}`}
          aria-label={desktopMedia ? widget.type==='video' ? '视频' : '地图' : undefined}
          aria-labelledby={desktopMedia ? undefined : `${prefix}-tab-${widget.type}`}
          hidden={!desktopMedia && shownMedia!==widget.type}>
          {connected ? renderWidget(widget,desktopMedia || shownMedia===widget.type)
            : <span className="device-overview__media-empty"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d={widget.type==='video' ? 'M3 6h12v12H3zM15 10l6-4v12l-6-4' : 'M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16M15 5v16'}/></svg>
              {widget.type==='video' ? '视频 · 等待连接' : '地图 · 等待连接'}</span>}
        </div>)}
      </div>
    </section>}
    {!desktopMedia && <section className="device-overview__operation" aria-label={isGo2 ? '运行模式' : '设备实况'}>
      <div className="device-overview__heading">
        <span>{isGo2 ? '运行模式' : '设备实况'}</span>
        <span className="device-overview__posture">{primary?.label || '状态'}：{posture}</span>
      </div>
      {modeNodes.length>0 && <>
        <div className="device-overview__mode-options" role="group" aria-label="运行模式">
          {modeNodes.map(node=>{
            const control=stateNodeControl(node,modeEdges);
            const transition=control.transition;
            const reason=transition ? '' : node.current ? node.view?.description || ''
              : control.choices.find(edge=>edge.reason)?.reason || node.view?.description || control.reason;
            return <button key={node.id} type="button" aria-pressed={node.current && !offline && !stale}
              disabled={!transition || offline || stale || busy} title={reason || node.view?.description}
              onClick={()=>{if(transition)onTransition(transition);}}>{node.label}</button>;
          })}
        </div>
        <p className="device-overview__mode-description">{!offline && !stale
          ? selectedMode?.view?.description || '等待设备同步运行模式' : '等待连接与最新设备状态'}</p>
      </>}
      {execution && <p className="device-overview__execution" role="status" aria-live="polite">{execution}</p>}
    </section>}
    {desktopMedia && execution && <p className="device-overview__execution" role="status" aria-live="polite">{execution}</p>}
    {ordered.filter(widget=>widget.visible===false && (!widget.states?.length
      || widget.states.includes(liveState[widget.state_field || primary?.state_field] || current)))
      .map(widget=><React.Fragment key={`background:${widget._index}`}>{renderWidget(widget)}</React.Fragment>)}
  </section>;
}

function LampAssetsDrawer({ unitId, open, onClose }) {
  const { useEffect, useState } = React;
  const [memory, setMemory] = useState({ episodes: [], daily_summary: '' });
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [desktop, setDesktop] = useState(() => window.matchMedia('(min-width: 1024px)').matches);
  const [section, setSection] = useState('profile');
  useEffect(() => {
    const viewport = window.matchMedia('(min-width: 1024px)');
    const update = () => setDesktop(viewport.matches);
    update();
    viewport.addEventListener('change', update);
    return () => viewport.removeEventListener('change', update);
  }, []);
  const base = '/api/esp32/' + encodeURIComponent(unitId);
  const load = async () => {
    setBusy(true);
    try {
      const records = await apiClient.request(base + '/memory');
      setMemory(records || { episodes: [], daily_summary: '' });
      setFeedback('');
    } catch (error) { setFeedback(apiErrorText(error, '灯的记忆暂时无法读取')); }
    finally { setBusy(false); }
  };
  useEffect(() => { if (open) load(); }, [open, unitId]);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = event => { if (event.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);
  return <>
    <div className={`drawer-mask ${open ? 'is-open' : ''}`} onClick={onClose}/>
    <aside className={`management-dialog space-drawer go2-assets-drawer ${open ? 'is-open' : ''}`} data-settings-workspace="lamp"
      role="dialog" aria-modal="true" aria-hidden={!open} inert={open ? undefined : ''}
      style={{ visibility: open ? 'visible' : 'hidden' }} aria-labelledby="lamp-assets-title">
      <header className="space-drawer__header">
        <div><h2 id="lamp-assets-title">{getAgentDisplayName(unitId)}设置</h2></div>
        <div className="space-drawer__header-actions">
          <button type="button" className="icon-button" onClick={load} disabled={busy}
            aria-label={busy ? '正在刷新' : '刷新'} title="刷新"><Icon name="refresh" size={16}/></button>
          <button className="icon-button space-drawer__close" onClick={onClose} aria-label="关闭设备设置"><Icon name="x" size={16}/></button>
        </div>
      </header>
      {desktop && <nav className="desktop-settings-nav" aria-label="设备设置分类">
        {[['profile', '人格与特质'], ['memory', '记忆']].map(([id, label]) =>
          <button key={id} type="button" aria-pressed={section === id} aria-controls={`lamp-settings-${id}`}
            onClick={() => setSection(id)}>{label}</button>)}
      </nav>}
      <div className="space-drawer__body" aria-busy={busy}>
        {feedback && <p role="alert" className="action-feedback action-feedback--error">{feedback}</p>}
        <section id="lamp-settings-profile" className="asset-section agent-management-profile" data-settings-section="profile" data-settings-active={section === 'profile'}>
          {desktop && <div className="asset-section__heading"><h3>人格与特质</h3></div>}
          <p className="agent-management-intro">感知环境，用灯光回应你的需要。</p>
          <AgentPersonalitySettings agentId={unitId} active={open}/>
        </section>
        <section id="lamp-settings-memory" className="asset-section asset-section--memory" data-settings-section="memory" data-settings-active={section === 'memory'}>
          <div className="asset-section__heading"><div><h3>记忆</h3></div></div>
          <div className="memory-block"><h4>今日记录</h4><pre>{memory.daily_summary || '（今天暂无记录）'}</pre></div>
          <div className="memory-block"><h4>近期经历</h4>
            {memory.episodes?.length ? <ul>{memory.episodes.map((entry, index) =>
              <li key={entry.ts || index}><span>{entry.detail}</span><code>{entry.result}</code></li>)}</ul>
              : <p className="asset-empty">还没有保存的经历。</p>}
          </div>
        </section>
      </div>
    </aside>
  </>;
}

function DeviceManagementPanel({ open, onClose, title, children }) {
  const panelRef = React.useRef(null);
  const closeRef = React.useRef(onClose);
  closeRef.current = onClose;
  React.useEffect(() => {
    if (!open) return undefined;
    panelRef.current?.querySelector('button')?.focus();
    const onKey = event => {
      if (event.key === 'Escape') closeRef.current();
      if (event.key !== 'Tab') return;
      const focusables = panelRef.current?.querySelectorAll('button:not([disabled]), a[href]');
      if (!focusables?.length) return;
      if (event.shiftKey && document.activeElement === focusables[0]) {
        event.preventDefault();
        focusables[focusables.length - 1].focus();
      } else if (!event.shiftKey && document.activeElement === focusables[focusables.length - 1]) {
        event.preventDefault();
        focusables[0].focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);
  if (!open) return null;

  return <div className="device-settings-layer">
    <div className="device-settings-scrim" onClick={onClose}/>
    <section ref={panelRef} className="management-dialog device-settings-panel" role="dialog" aria-modal="true" aria-label={title}>
      <header><h2>{title}</h2><button type="button" className="icon-button" onClick={onClose} aria-label={`关闭${title}`}><Icon name="x" size={16}/></button></header>
      <div className="device-settings-body">{children}</div>
    </section>
  </div>;
}

function DeviceSettingsMenu({ open, onClose, modes, modeVals, onSwitchMode, offline, connected, safetyAction, onSafety, isGo2, isLamp, actor, unitId, onGo2Settings, onLampSettings, onCapabilities }) {
  return <DeviceManagementPanel open={open} onClose={onClose} title="设备设置">
      {!isGo2 && safetyAction && <button type="button" className="btn btn--danger device-settings-safety"
        onClick={onSafety} disabled={offline || !connected}>{safetyAction.label}</button>}
      {actor === 'admin' && modes.map(axis => <section key={axis.id} className="device-settings-axis">
        <h3>{axis.label}</h3>
        <div>{axis.options.map(option => <button type="button" key={option.value}
          className={modeVals[axis.id] === option.value ? 'is-active' : ''}
          onClick={() => onSwitchMode(axis, option.value)} disabled={offline}
          title={option.description}>
          <strong>{option.label}</strong><small>{option.description}</small>
        </button>)}</div>
      </section>)}
      {actor === 'admin' && isGo2 && <button type="button" className="device-settings-go2" onClick={() => { onClose(); onGo2Settings(); }}>
        <span><strong>人格、地点与记忆</strong></span><Icon name="arrow" size={15}/>
      </button>}
      {actor === 'admin' && isLamp && <button type="button" className="device-settings-go2" onClick={() => { onClose(); onLampSettings(); }}>
        <span><strong>人格与记忆</strong></span><Icon name="arrow" size={15}/>
      </button>}
      <button type="button" className="device-settings-go2" onClick={() => { onClose(); onCapabilities(); }}>
        <span><strong>设备能力</strong></span><Icon name="arrow" size={15}/>
      </button>
      <a className="device-settings-card" href={'/api/devices/' + encodeURIComponent(unitId) + '/agent'}
        target="_blank" rel="noopener noreferrer">
        <span><strong>Agent Card</strong><small>查看设备能力、状态机和控件声明</small></span><Icon name="arrow" size={15}/>
      </a>
  </DeviceManagementPanel>;
}

function DeviceCapabilitiesDrawer({ open, onClose, card }) {
  return <DeviceManagementPanel open={open} onClose={onClose} title="设备能力">
      <div className="device-settings-capabilities">
        <section><h3>可感知事件</h3>
          {card?.observations?.length ? card.observations.map(obs =>
            <p key={obs.id}><strong>{publicCapabilityText(BehaviorMaterials.label(obs)) || '可感知事件'}</strong><small>{obs.available === false ? '当前不可用 · ' : ''}{publicCapabilityText(obs.description) || '设备声明的感知事件'}</small></p>)
            : <p><small>该设备暂未声明自动触发条件。</small></p>}
        </section>
        <section><h3>可调用动作</h3>
          {card?.skills?.length ? card.skills.map(skill =>
            <p key={skill.id}><strong>{publicCapabilityText(skill.name) || '设备能力'}</strong>
              <small>{skill.tags?.includes('persistent') ? '需管理员操作' : '可手动或通过对话调用'} · {publicCapabilityText(skill.description)}</small></p>)
            : <p><small>该设备暂未声明可调用动作。</small></p>}
        </section>
      </div>
  </DeviceManagementPanel>;
}
