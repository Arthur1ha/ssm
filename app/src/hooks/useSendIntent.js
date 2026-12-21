/* Intents enter FastAPI; trace-scoped facts and original replies return on SSE. */
function useSendIntent() {
  const {useState,useCallback,useEffect,useRef} = React;
  const [thinking,setThinking] = useState(false);
  const [stopping,setStopping] = useState(false);
  const stoppingRef = useRef(false);
  const [waiting,setWaiting] = useState(false);
  const [clarification,setClarification] = useState(null);
  const activeRef = useRef(null);
  const latestRef = useRef(null);
  const completedRef = useRef(new Map());
  const pendingRunRef = useRef(null);
  const seenRef = useRef(new Set());

  // Releasing input does not unsubscribe the trace: the original reply can
  // follow its terminal lifecycle event, including after a new request starts.
  const finish = useCallback((request = activeRef.current) => {
    if (!request) return;
    clearTimeout(request.timeoutId);
    request.closed=true;
    request.lookup?.abort();
    if (request.traceId) {
      completedRef.current.set(request.traceId,request);
      while (completedRef.current.size > 20) completedRef.current.delete(completedRef.current.keys().next().value);
    }
    if (activeRef.current === request) {activeRef.current=null;setThinking(false);}
  },[]);
  const bindTrace = useCallback((request,receipt) => {
    request.goalRevision=receipt.goal_revision;
    if (Number.isFinite(receipt.deadline) && Number.isFinite(receipt.server_time)) {
      if (!request.hasDeadline) {
        request.until=Date.now()+Math.max(0,(receipt.deadline-receipt.server_time)*1000)+5000;
        request.hasDeadline=true;
      }
    }
    if (!receipt.trace_id || request.traceId) return;
    request.traceId=receipt.trace_id;
    if (request.superseded) {
      completedRef.current.set(request.traceId,request);
      while (completedRef.current.size > 20) completedRef.current.delete(completedRef.current.keys().next().value);
    }
    request.callbacks.onTraceId?.(request.traceId,receipt.event_id);
    request.pendingEvents.splice(0).forEach(payload=>
      apiClient.dispatchEvent(Object.assign(new Event('server-event'),{detail:payload})));
  },[]);

  // HTTP timeouts only switch transport. Never repeat a POST or extend the
  // server's task deadline on progress. The short grace covers final delivery.
  const recover = useCallback(async function recover(request, delay=0) {
    const active=()=>request && activeRef.current===request && !request.stopRequested && !request.closed;
    if (!active() || request.lookup) return;
    clearTimeout(request.timeoutId);
    if (delay>0) {
      request.timeoutId=setTimeout(()=>recover(request),Math.min(delay,Math.max(0,request.until-Date.now())));
      return;
    }
    const lookup=request.lookup=new AbortController();
    const timer=setTimeout(()=>lookup.abort(),8000);
    try {
      const receipt=await apiClient.request('/api/intents/'+encodeURIComponent(request.requestId),{signal:lookup.signal});
      if (!active()) return;
      if (receipt.result==='superseded' || receipt.result==='expired') {
        finish(request);
        request.callbacks.onStatus?.(receipt.result==='expired'?'追问已过期':'原任务已被替代');
        return;
      }
      if (receipt.event_id===request.requestId && (!request.traceId || receipt.trace_id===request.traceId)) {
        bindTrace(request,receipt);
        if (active() && receipt.reply && receipt.reply.trace_id===request.traceId) {
          apiClient.dispatchEvent(Object.assign(new Event('server-event'),{detail:{
            ...receipt.reply,scope:'session',source:'orchestrator'}}));
        }
      }
    } catch(error) {
      if (active() && [401,403].includes(error.status)) {
        finish(request);
        request.callbacks.onStatus?.(apiErrorText(error,'无法读取原任务'));
      }
    } finally {
      clearTimeout(timer);
      request.lookup=null;
    }
    if (!active()) return;
    if (Date.now()>=request.until) {
      finish(request);
      (request.callbacks.onUnconfirmed || request.callbacks.onStatus)?.(request.traceId?'已到任务期限，暂未取得最终回复。':'提交结果未确认，未重新发送。');
      return;
    }
    recover(request,request.terminal || !request.traceId || apiClient.eventsConnected===false ? 3000 : 30000);
  },[finish,bindTrace]);

  useEffect(() => {
    const onEvent = event => {
      const outer=event.detail || {}, payload=outer.payload || outer.data || outer;
      if (payload.scope === 'space') return;
      const active=activeRef.current;
      if (active && !active.traceId) {
        if (payload.trace_id && active.pendingEvents.length < 100) active.pendingEvents.push(payload);
        return;
      }
      if (!payload.trace_id) return;
      const request=active?.traceId === payload.trace_id ? active : completedRef.current.get(payload.trace_id);
      if (!request) return;
      // A replaced goal may still receive a physical receipt. Keep that fact
      // on its original request, without reviving its plans or final speech.
      if ((request.superseded || request.stopRequested) && !(['run_stage','agent_progress'].includes(payload.type)
          && (payload.fact_kind === 'result' || payload.public_result))) return;
      const source=payload.source_event_id || payload.event_id;
      const identity=source ? `${payload.trace_id}:${source}` : '';
      if (identity && seenRef.current.has(identity)) return;
      if (identity) {
        seenRef.current.add(identity);
        while(seenRef.current.size>500) seenRef.current.delete(seenRef.current.values().next().value);
      }
      const current=latestRef.current === request;
      const awaiting=payload.status === 'needs_clarification' || payload.stage === 'question';
      const rootReply=['cloud_orchestrator','orchestrator'].includes(payload.agent_id);
      if (current && awaiting && rootReply) {
        pendingRunRef.current=payload.run_id || null;setWaiting(Boolean(payload.run_id));
        setClarification(previous=>({runId:payload.run_id,
          text:payload.question || (payload.type==='agent_reply' ? payload.text : '')
            || (previous?.runId===payload.run_id ? previous.text : '')}));
      }
      if (payload.type === 'agent_reply') {
        if (current && !awaiting && rootReply) {pendingRunRef.current=null;setWaiting(false);setClarification(null);}
        if (payload.text) request.callbacks.onMessage?.(payload.text,payload.agent_id,payload);
        if (['cloud_orchestrator','orchestrator'].includes(payload.agent_id)) finish(request);
        return;
      }
      if (['run_stage','agent_progress'].includes(payload.type)) {
        request.callbacks.onProgress?.(payload);
        const terminal=['finished','done','partial','failed','denied','question'].includes(payload.stage);
        if (terminal && !request.stopRequested && ['cloud_orchestrator','orchestrator'].includes(payload.agent_id)) {
          if (current && !awaiting) {pendingRunRef.current=null;setWaiting(false);setClarification(null);}
          // Older servers only exposed the question through this stage.
          // With a submission receipt, recover its original message and event ID.
          if (awaiting && !request.hasDeadline) {finish(request); return;}
          request.terminal=true;
          recover(request,300);
        }
        return;
      }
      if (payload.type === 'reply_error') {
        request.callbacks.onStatus?.(payload.text || '回复生成失败');
        if (['cloud_orchestrator','orchestrator'].includes(payload.agent_id)) finish(request);
        return;
      }
    };
    const reconnect=()=>{
      const request=activeRef.current;
      if (request?.traceId) recover(request);
    };
    apiClient.addEventListener('events-open',reconnect);
    apiClient.addEventListener('events-error',reconnect);
    apiClient.addEventListener('server-event',onEvent);
    return () => {
      apiClient.removeEventListener('events-open',reconnect);
      apiClient.removeEventListener('events-error',reconnect);
      apiClient.removeEventListener('server-event',onEvent);
      if (activeRef.current) {
        activeRef.current.closed=true;
        activeRef.current.lookup?.abort();
        activeRef.current.controller.abort();
      }
      clearTimeout(activeRef.current?.timeoutId);
      completedRef.current.forEach(request=>clearTimeout(request.timeoutId));
    };
  },[finish,recover]);

  const send=useCallback(async (text,callbacks={}) => {
    if (!text.trim() || stoppingRef.current) return;
    const resumeRunId=callbacks.resume===true ? pendingRunRef.current : null;
    if (callbacks.resume===true && !resumeRunId) {
      callbacks.onStatus?.('这条追问已结束，请作为新要求发送');
      return;
    }
    const previous=activeRef.current;
    if (previous) {
      if (!resumeRunId) {previous.superseded=true;previous.callbacks.onSuperseded?.();}
      finish(previous);
    }
    if (!resumeRunId && latestRef.current && latestRef.current!==previous && pendingRunRef.current) {
      latestRef.current.superseded=true;latestRef.current.callbacks.onSuperseded?.();
    }
    pendingRunRef.current=null;
    const request={callbacks,timeoutId:null,traceId:null,pendingEvents:[],
      requestId:`intent_${crypto.randomUUID().replaceAll('-','')}`,controller:new AbortController()};
    activeRef.current=request;latestRef.current=request;setThinking(true);
    const submitTimer=setTimeout(()=>request.controller.abort(),15000);
    setWaiting(false);setClarification(null);
    const body={text:text.trim(),request_id:request.requestId};
    if (resumeRunId) body.resume_run_id=resumeRunId;
    if (callbacks.selection) body.selection=callbacks.selection;
    if (callbacks.deviceHint) body.device_hint=callbacks.deviceHint;
    if (callbacks.intentHint) body.intent_hint=callbacks.intentHint;
    try {
      const accepted=await apiClient.request('/api/intents',{method:'POST',body,signal:request.controller.signal});
      request.until=Date.now()+30000;
      bindTrace(request,accepted);
      recover(request,30000);
    } catch(error) {
      if (request.stopRequested || request.closed) return;
      if (!error.status || [502,504].includes(error.status)) {
        request.until=Date.now()+30000;
        recover(request);
      } else {
        finish(request);
        callbacks.onStatus?.(apiErrorText(error,'命令没有送达，请稍后再试'));
      }
    } finally { clearTimeout(submitTimer); }
  },[finish,recover,bindTrace]);
  const stop=useCallback(async () => {
    const request=activeRef.current || (pendingRunRef.current ? latestRef.current : null);
    if (!request || stoppingRef.current) return;
    request.stopRequested=true;
    request.callbacks.onSuperseded?.();
    clearTimeout(request.timeoutId);
    stoppingRef.current=true;setStopping(true);
    try {
      const result=await apiClient.request('/api/intents/stop',{method:'POST',body:{
        request_id:request.requestId,...(request.goalRevision ? {goal_revision:request.goalRevision} : {})}});
      request.superseded=true;
      request.controller.abort();
      pendingRunRef.current=null;setWaiting(false);setClarification(null);
      finish(request);
      request.callbacks.onStatus?.(result.result==='superseded' ? '原任务已结束或被新任务替代' : result.physical_stop==='unknown'
        ? '流程已取消，设备停止尚未确认' : '已停止');
    } catch(error) {
      request.callbacks.onStatus?.(apiErrorText(error,'停止未确认，请再次点击停止'));
    } finally {stoppingRef.current=false;setStopping(false);}
  },[finish]);
  return {thinking,stopping,waiting,clarification,send,stop};
}
window.useSendIntent=useSendIntent;
