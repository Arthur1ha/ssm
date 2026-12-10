/* Saved graphs own event starts; the server derives response admission. */
function useWorkboards(unitId,{sessionId,canEdit=false,capabilityHash}={}) {
  const {useState,useRef,useEffect,useCallback}=React;
  const [snapshot,setSnapshot]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const scope=`${sessionId || ''}:${unitId || ''}`,owner=useRef(scope),generation=useRef(0),reads=useRef(0);
  const value=useRef(null),controller=useRef(null),pending=useRef(false);
  if(owner.current!==scope){owner.current=scope;generation.current++;}
  const current=token=>owner.current===scope && generation.current===token;
  const load=useCallback(async()=>{
    if(!unitId)return;
    const token=generation.current,request=++reads.current;
    controller.current?.abort();const abort=new AbortController();controller.current=abort;
    try {
      const data=await apiClient.request(`/api/devices/${encodeURIComponent(unitId)}/workboards`,{signal:abort.signal});
      if(!current(token) || reads.current!==request || data.unit_id!==unitId)return;
      if(value.current?.cursor!=null && data.cursor<value.current.cursor)return;
      value.current=data;setSnapshot(data);setError('');return data;
    }catch(e){if(current(token) && reads.current===request && e.name!=='AbortError')setError(apiErrorText(e,'编排读取失败，请重试。'));}
  },[unitId,sessionId]);
  useEffect(()=>{
    value.current=null;setSnapshot(null);setError('');pending.current=false;setBusy(false);void load();
    return()=>{generation.current++;controller.current?.abort();};
  },[load]);
  useEffect(()=>{
    const refresh=()=>void load();
    const onEvent=event=>{
      const item=event.detail?.payload || event.detail || {};
      if(item.unit_id && item.unit_id!==unitId)return;
      if(item.type==='training.updated')refresh();
    };
    apiClient.addEventListener('server-event',onEvent);apiClient.addEventListener('events-open',refresh);
    return()=>{apiClient.removeEventListener('server-event',onEvent);apiClient.removeEventListener('events-open',refresh);};
  },[load,unitId]);
  const write=async(path,body,method)=>{
    if(!canEdit)throw new Error('需要管理员操作');
    if(pending.current)throw new Error('正在保存，请稍候');
    const token=generation.current;pending.current=true;setBusy(true);reads.current++;controller.current?.abort();
    try {
      const receipt=await apiClient.request(path,{method,body}),board=receipt?.board;
      if(!current(token))return null;
      if(receipt?.saved!==true || receipt.executed!==false || !board?.board_id || board.unit_id!==unitId
        || board.revision!==body.expected_revision+1)throw new Error('尚未取得完整保存回执，请重新读取编排。');
      if(method==='POST' && (board.source_transition_id || null)!==(body.source_transition_id || null))
        throw new Error('尚未取得完整转换编排保存回执，请重新读取。');
      if(body.behavior && (!receipt.behavior?.teaching_id || receipt.behavior.unit_id!==unitId
        || receipt.behavior.revision!==body.behavior.expected_revision+1 || board.behavior_id!==receipt.behavior.teaching_id))throw new Error('尚未取得完整状态图保存回执，请重新读取编排。');
      reads.current++;
      const next={...(value.current || {unit_id:unitId}),cursor:receipt.cursor,
        owned_behavior_ids:[...new Set([...(value.current?.owned_behavior_ids || []),...(board.behavior_id?[board.behavior_id]:[])])],
        boards:[...(value.current?.boards || []).filter(item=>item.board_id!==board.board_id),
          ...(board.desired_status==='removed'?[]:[board])]};
      value.current=next;setSnapshot(next);setError('');void load();return receipt;
    }finally{if(current(token)){pending.current=false;setBusy(false);}}
  };
  const save=(board,{behavior=null,entrySettings=[],responseEnabled=null}={})=>write('/api/training/workboards/save',{
    unit_id:unitId,board_id:board.board_id || null,expected_revision:board.revision || 0,
    capability_hash:capabilityHash,name:board.name.trim(),policy_ids:board.policy_ids,
    ...(board.source_transition_id?{source_transition_id:board.source_transition_id}:{}),
    layout:board.layout || {positions:{}},
    ...(behavior?{behavior,entry_settings:entrySettings,
      ...(typeof responseEnabled==='boolean'?{response_enabled:responseEnabled}:{})}:{}),
  },'POST');
  const remove=board=>write(`/api/training/workboards/${encodeURIComponent(board.board_id)}`,{
    unit_id:unitId,expected_revision:board.revision,capability_hash:capabilityHash,
  },'DELETE');
  return {boards:(snapshot?.boards || []).filter(board=>!board.source_transition_id),
    controlBoards:(snapshot?.boards || []).filter(board=>!!board.source_transition_id),
    ownedBehaviorIds:snapshot?.owned_behavior_ids || [],loaded:!!snapshot,busy,error,load,save,remove};
}
window.useWorkboards=useWorkboards;
