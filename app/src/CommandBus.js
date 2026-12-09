/* Device controls retain the backend action-result and dispatch-only semantics. */
const commandBus = {
  _presentReceipt(receipt,onReceipt) {
    if(typeof onReceipt!=='function' || !receipt || typeof receipt!=='object')return;
    // Optional presentation callbacks never participate in command success.
    try{onReceipt({...receipt});}catch(_error){}
  },
  executeBehavior(unitId, draft, options = {}) {
    const requestId = draft.run_id || `${unitId === 'go2' ? 'go2_' : 'lamp_'}${crypto.randomUUID().replaceAll('-', '')}`;
    const definition={steps:draft.definition.steps || [],graph:draft.definition.graph || null,
      origins:draft.definition.origins || ['user_delegated','agent_autonomous']};
    const params = {definition, capability_hash:draft.capability_hash,
      ...(draft.layout?{layout:draft.layout}:{}),
      ...(draft.user_transition_id?{user_transition_id:draft.user_transition_id}:{}),
      ...(draft.resume_graph_run_id?{resume_graph_run_id:draft.resume_graph_run_id}:{}),
      ...(draft.name ? {name:draft.name} : {})};
    return this.command(unitId, 'run_behavior', params, {...options, requestId});
  },

  async command(unitId, action, params = {}, options = {}) {
    // The existing transport owns execution; this only projects its lifecycle.
    // High-rate velocity frames do not start a new character reaction each time.
    const presentation = typeof companionPresentation !== 'undefined' ? companionPresentation : null;
    if (!presentation || ['vx', 'vy', 'vyaw'].some(key => Object.hasOwn(params, key)))
      return this._command(unitId, action, params, options);
    const chat = action === 'chat';
    const navigation = unitId === 'go2' && action.toUpperCase() === 'NAVIGATE';
    const graphRun = chat || action === 'run_behavior' || navigation;
    const requestId = options.requestId || (graphRun ? params.resume_run_id || params.task_id || params.run_id ||
      `${unitId === 'go2' ? 'go2_' : 'lamp_'}${crypto.randomUUID().replaceAll('-', '')}`
      : `control_${crypto.randomUUID().replaceAll('-', '')}`);
    const requestParams = chat ? { ...params, [unitId === 'go2' ? 'task_id' : 'run_id']: requestId } : params;
    presentation.beginRequest(unitId, requestId, {kind:chat ? 'chat' : 'command', behavior:chat ? 'thinking' : 'working'});
    try {
      const result = await this._command(unitId, action, requestParams, navigation ? {...options,requestId} : options);
      presentation.finishRequest(unitId, requestId, result);
      return result;
    } catch (error) {
      presentation.finishRequest(unitId, requestId, {result:'error'});
      throw error;
    }
  },

  async _command(unitId, action, params = {}, options = {}) {
    const go2Chat = unitId === 'go2' && action === 'chat';
    const behavior = action === 'run_behavior';
    const go2Navigation = unitId === 'go2' && action.toUpperCase() === 'NAVIGATE';
    const go2Run = unitId === 'go2' && (go2Chat || behavior || go2Navigation);
    const deviceChat = (action === 'chat' || behavior) && !go2Run;
    const taskId = go2Run ? (options.requestId || params.resume_run_id || params.task_id || `go2_${crypto.randomUUID().replaceAll('-', '')}`) : null;
    const lampRunId = deviceChat ? (options.requestId || params.run_id || `lamp_${crypto.randomUUID().replaceAll('-', '')}`) : null;
    if (options.signal?.aborted) return {result:'cancelled'};
    const controller = new AbortController();
    const abort = () => controller.abort();
    options.signal?.addEventListener('abort',abort,{once:true});
    const timer = setTimeout(() => controller.abort(), options.timeoutMs ?? (deviceChat ? 60000 : 30000));
    try {
      const endpoint = go2Chat && params.resume_run_id
        ? `/api/commands/go2/tasks/${encodeURIComponent(params.resume_run_id)}/resume`
        : `/api/commands/${encodeURIComponent(unitId)}`;
      const data = await apiClient.request(endpoint, {
        method: 'POST', keepalive: options.keepalive === true, body: go2Chat && params.resume_run_id ? { action, params: { message: params.message,
          ...(params.selection ? {selection:params.selection} : {}), ...(params.behavior_draft ? {behavior_draft:params.behavior_draft} : {}) } } :
          { action, params: go2Chat ? { ...params, task_id: taskId } :
            deviceChat && !behavior ? { ...params, run_id: lampRunId } : params,
            ...(behavior || go2Navigation ? {request_id:taskId || lampRunId} : {}) }, signal: controller.signal,
      });
      if (options.signal?.aborted) return {result:'cancelled'};
      this._presentReceipt(data?.result && typeof data.result==='object'?data.result:data,options.onReceipt);
      if (data?.result && typeof data.result === 'object') {
        if (unitId === 'go2' && data.result.result === 'executing' && data.result.task_id) return this.waitForGo2Task(data.result.task_id,90000,options.signal);
        if (data.result.result === 'executing' && taskId) return this.waitForGo2Task(taskId,90000,options.signal);
        if (deviceChat && data.result.result === 'executing') return this.waitForLampRun(unitId, lampRunId,90000,options.signal);
        if (!deviceChat && unitId !== 'go2' && data.result.result === 'timeout' && data.result.task_id) {
          return this.waitForLampTask(unitId, data.result.task_id,15000,options.signal,options.onReceipt);
        }
        return data.result;
      }
      if (unitId !== 'go2' && data?.task_id && data?.status === 'dispatched'
          && (!data.result || data.result === 'accepted')) {
        return this.waitForLampTask(unitId, data.task_id,25000,options.signal,options.onReceipt);
      }
      // Explicit device outcomes outrank compatibility acceptance flags.
      if (unitId === 'go2' && data?.result === 'executing' && data.task_id) return this.waitForGo2Task(data.task_id,90000,options.signal);
      if (typeof data?.result === 'string') return data;
      if (data?.status === 'dispatched' || data?.accepted === true || data?.ok === true && !data?.result) {
        return { ...data, result: 'accepted', dispatch_only:true };
      }
      return data;
    } catch (error) {
      if (options.signal?.aborted) return {result:'cancelled'};
      if (go2Run && (error.name === 'AbortError' || error.status === 502 || error.status === 503)) {
        return this.waitForGo2Task(taskId, error.name === 'AbortError' ? 90000 : 15000,options.signal);
      }
      if (deviceChat && (error.name === 'AbortError' || error.status === 502 || error.status === 503)) {
        return this.waitForLampRun(unitId, lampRunId,90000,options.signal);
      }
      return { result: error.name === 'AbortError' ? 'timeout' : 'error', error: error.message };
    } finally { clearTimeout(timer);options.signal?.removeEventListener('abort',abort); }
  },

  async waitForGo2Task(taskId, timeoutMs = 90000, signal) {
    let deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (signal?.aborted) return {result:'cancelled',task_id:taskId};
      const controller = new AbortController();
      const abort=()=>controller.abort();
      signal?.addEventListener('abort',abort,{once:true});
      const timer = setTimeout(() => controller.abort(), Math.min(10000, deadline - Date.now()));
      try {
        const result = await apiClient.request(`/api/commands/go2/tasks/${encodeURIComponent(taskId)}`, {
          signal: controller.signal,
        });
        if (result?.result !== 'executing') return result;
        // The same task can outlive the HTTP window, especially object search.
        // Follow its absolute server deadline plus result/stop collection time.
        if (Number.isFinite(result.deadline)) deadline = result.deadline * 1000 + 10000;
      } catch (error) {
        if (signal?.aborted) return {result:'cancelled',task_id:taskId};
        if (error.status === 403 || error.status === 401) {
          return { result: 'error', task_id: taskId, error: error.message };
        }
      } finally {
        clearTimeout(timer);signal?.removeEventListener('abort',abort);
      }
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
    return { result: 'executing', task_id: taskId };
  },

  async waitForLampRun(unitId, runId, timeoutMs = 90000, signal) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (signal?.aborted) return {result:'cancelled',run_id:runId};
      try {
        const result = await apiClient.request(
          `/api/commands/${encodeURIComponent(unitId)}/runs/${encodeURIComponent(runId)}`,{signal},
        );
        if (result?.result !== 'executing') return result;
      } catch (error) {
        if (signal?.aborted) return {result:'cancelled',run_id:runId};
        if ([401, 403].includes(error.status)) return { result: 'error', run_id: runId, error: error.message };
      }
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
    return { result: 'executing', run_id: runId, reply: '任务仍在处理，可按原任务继续查询。' };
  },

  async waitForLampTask(unitId, taskId, timeoutMs = 25000, signal, onReceipt) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (signal?.aborted) return {result:'cancelled',task_id:taskId};
      const controller = new AbortController();
      const abort=()=>controller.abort();
      signal?.addEventListener('abort',abort,{once:true});
      const timer = setTimeout(() => controller.abort(), Math.min(10000, deadline - Date.now()));
      try {
        const result = await apiClient.request(
          `/api/commands/${encodeURIComponent(unitId)}/tasks/${encodeURIComponent(taskId)}`,
          { signal: controller.signal },
        );
        if(signal?.aborted)return {result:'cancelled',task_id:taskId};
        this._presentReceipt(result,onReceipt);
        if (result?.result === 'unknown' && result.error === 'receipt_unavailable'
            && result.execution_active === false) return result;
        if (!['executing', 'unknown'].includes(result?.result)
            && !(result?.result === 'accepted' && result?.dispatch_only)) return result;
      } catch (error) {
        if (signal?.aborted) return {result:'cancelled',task_id:taskId};
        if ([401, 403, 404].includes(error.status)) {
          return { result: 'error', task_id: taskId, error: error.message };
        }
      } finally { clearTimeout(timer);signal?.removeEventListener('abort',abort); }
      const remaining = deadline - Date.now();
      if (remaining > 0) await new Promise(resolve => setTimeout(resolve, Math.min(1000, remaining)));
    }
    return { result: 'timeout', task_id: taskId };
  },

  async stopIntent(requestId) {
    return apiClient.request('/api/intents/stop',{method:'POST',body:{request_id:requestId}});
  },

  async cancelGo2Task(taskId) {
    return apiClient.request(`/api/commands/go2/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: 'POST', body: {},
    });
  },

  mqtt(unitId, action, params) {
    return this.command(unitId, action, params);
  },

  describe(result) {
    if (result?.behavior_graph_waiting === true) return '行为已启动，等待新事件';
    if (result?.dispatch_only && result?.result === 'accepted') return '指令已发送';
    if (result?.result === 'needs_clarification' && result.question) return processUserText(result.question) || '请补充执行所需的信息';
    if (result?.error === 'training_blocked' && result.reasons?.length) return result.reasons.map(reason => ({condition_unsatisfied:'未满足行为条件',condition_unknown:'无法确认行为条件',awaiting_load:'行为等待加载'})[reason.code] || '行为暂时无法执行').join('；');
    if (result?.error === 'stop_unconfirmed') return '停止指令尚未确认，请查看机器狗当前状态';
    if (result?.result_kind === 'message') return processOutcome({status:result.result,result_kind:'message',public_result:result}) || '消息处理结果尚未确认';
    if (result?.result === 'accepted') return result.result_kind === 'message' ? '已接受' : '执行完成';
    if (result?.result === 'executing') return '正在执行';
    if (result?.result === 'timeout') return '等待完成反馈超时，结果尚未确认';
    if (result?.result === 'unknown' && result.error === 'receipt_unavailable'
        && result.execution_active === false) return '设备已不再执行这条任务，但历史结果无法确认；不会自动重发';
    if (result?.result === 'unknown') return '设备动作结果未知；不会自动重发';
    if (result?.result === 'partial') return processUserText(result.reply || result.response) || '部分步骤未完成';
    if (result?.error || result?.message && ['error','blocked','rejected'].includes(result.result)) {
      return processResultNotes({status:result.result,public_result:result})
        .map(note => note.text).join('\n') || '执行失败';
    }
    const messages = {
      ok: '执行完成', accepted: '执行完成', executing: '正在执行',
      blocked: '当前状态或参数不允许执行', rejected: '指令参数或权限不符合设备要求', cancelled: '动作已被后续指令打断',
      timeout: '等待完成反馈超时，结果尚未确认', error: '执行失败',
      needs_clarification: result?.question || '请补充执行所需的信息',
    };
    return messages[result?.result] || '未收到有效执行结果';
  },

  // At most two movement writes overlap. A stop gets an immediate extra slot;
  // Each gesture has its own identity and ordered frames, so a late frame
  // cannot inherit the authority of a newer conversation or gesture.
  _velocities: new Map(),
  velocity(unitId, action, params, report) {
    let entry = this._velocities.get(unitId);
    if (!entry) {
      entry = { next: null, opening: null, pendingOpenings: new Set(), atRest: true, running: 0, stopping: 0, sequence: 0,
        controllerId: crypto.randomUUID().replaceAll('-', '') };
      this._velocities.set(unitId, entry);
    }
    const stop = !params.vx && !params.vy && !params.vyaw;
    if (!stop && entry.atRest) {
      entry.controllerId=crypto.randomUUID().replaceAll('-', '');
      entry.sequence=0;
      entry.atRest=false;
    }
    const item = { action, params: { ...params, controller_id: entry.controllerId,
      sequence: ++entry.sequence }, report, stop };
    if (stop) {
      entry.atRest=true;
      entry.opening=null;
      entry.next=item;
    } else if (item.params.sequence===1) {
      // Preserve the opening frame even when older requests fill both slots.
      entry.opening=item;
      entry.next=null;
    } else entry.next=item;
    const send = async item => {
      entry.running++;
      if (item.stop) entry.stopping++;
      const opening=!item.stop && item.params.sequence===1;
      if(opening)entry.pendingOpenings.add(item.params.controller_id);
      try {
        const result = await this.command(unitId, item.action, item.params,
          // The first frame may wait for old cleanup and fresh stop samples.
          // Later refreshes only renew an already admitted controller.
          { timeoutMs: opening ? 10000 : 1500, keepalive: item.stop });
        // Sequence rejection of an older refresh is transport bookkeeping,
        // not the current gesture's outcome. Both joystick and board controls
        // must keep the newer accepted stream running.
        if(result?.result==='accepted' && result.ignored && result.reason==='superseded_velocity')return;
        item.report(result);
      } catch(error) {
        item.report({result:error.name==='AbortError'?'timeout':'error',error:error.message});
      } finally {
        entry.running--;
        if (item.stop) entry.stopping--;
        if(opening)entry.pendingOpenings.delete(item.params.controller_id);
        drain();
      }
    };
    const drain = () => {
      const item=entry.opening || entry.next;
      if (!item) return;
      // A second HTTP request can arrive before the opening frame, even when
      // it was sent later. Stops retain their immediate extra slot.
      if(!item.stop && entry.pendingOpenings.has(item.params.controller_id))return;
      if (entry.running >= 2 && !(item.stop && !entry.stopping)) return;
      if (entry.opening) entry.opening=null;
      else entry.next=null;
      send(item);
    };
    drain();
  },
};
