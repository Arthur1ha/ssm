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
    if (request.traceId) {
      completedRef.current.set(request.traceId,request);
      while (completedRef.current.size > 20) completedRef.current.delete(completedRef.current.keys().next().value);
    }
    if (activeRef.current === request) {activeRef.current=null;setThinking(false);}
  },[]);
  const resetTimeout = useCallback((request,milliseconds=150000) => {
    if (!request || request.stopRequested || activeRef.current !== request) return;
    clearTimeout(request.timeoutId);
    request.timeoutId=setTimeout(() => {
      finish(request);
      request.callbacks.onStatus?.('操作超时，设备可能无响应');
    },milliseconds);
  },[finish]);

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
          finish(request);
        } else resetTimeout(request);
        return;
      }
      if (payload.type === 'reply_error') {
        request.callbacks.onStatus?.(payload.text || '回复生成失败');
        if (['cloud_orchestrator','orchestrator'].includes(payload.agent_id)) finish(request);
        return;
      }
    };
    apiClient.addEventListener('server-event',onEvent);
    return () => {
      apiClient.removeEventListener('server-event',onEvent);
      clearTimeout(activeRef.current?.timeoutId);
      completedRef.current.forEach(request=>clearTimeout(request.timeoutId));
    };
  },[finish,resetTimeout]);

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
    resetTimeout(request);
    setWaiting(false);setClarification(null);
    const body={text:text.trim(),request_id:request.requestId};
    if (resumeRunId) body.resume_run_id=resumeRunId;
    if (callbacks.selection) body.selection=callbacks.selection;
    if (callbacks.deviceHint) body.device_hint=callbacks.deviceHint;
    if (callbacks.intentHint) body.intent_hint=callbacks.intentHint;
    try {
      const accepted=await apiClient.request('/api/intents',{method:'POST',body,signal:request.controller.signal});
      request.goalRevision=accepted.goal_revision;
      request.traceId=accepted.trace_id || null;
      if (request.traceId) {
        if (request.superseded) {
          completedRef.current.set(request.traceId,request);
          while (completedRef.current.size > 20) completedRef.current.delete(completedRef.current.keys().next().value);
        }
        callbacks.onTraceId?.(request.traceId,accepted.event_id);
        const buffered=request.pendingEvents.splice(0);
        buffered.forEach(payload=>apiClient.dispatchEvent(Object.assign(new Event('server-event'),{detail:payload})));
      }
    } catch(error) {
      if (!request.stopRequested) {
        finish(request);
        if (!request.superseded) callbacks.onStatus?.(apiErrorText(error,'命令没有送达，请稍后再试'));
      }
    }
  },[finish,resetTimeout]);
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
