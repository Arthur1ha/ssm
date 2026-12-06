/* Explicit policy writes and SSE-driven reads; no polling or device dispatch. */
function useResponsePolicies(unitId,{sessionId,canEdit=false}={}) {
  const {useState,useRef,useEffect,useCallback}=React;
  const [snapshot,setSnapshot]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const scope=`${sessionId || ''}:${unitId || ''}`,active=useRef(scope),generation=useRef(0),reads=useRef(0);
  const pending=useRef(false),value=useRef(null),controller=useRef(null);
  if(active.current!==scope){active.current=scope;generation.current++;}
  const current=token=>generation.current===token && active.current===scope;
  const load=useCallback(async()=>{
    if(!unitId)return;
    const request=++reads.current,token=generation.current;
    controller.current?.abort();const abort=new AbortController();controller.current=abort;
    try {
      const data=await apiClient.request(`/api/devices/${encodeURIComponent(unitId)}/response-policies`,{signal:abort.signal});
      if(!current(token) || request!==reads.current || data.unit_id!==unitId)return;
      if(value.current?.cursor!=null && data.cursor<value.current.cursor)return;
      value.current=data;setSnapshot(data);setError('');return data;
    }catch(e){if(current(token) && request===reads.current && e.name!=='AbortError')setError(ResponsePolicies.errorText(e,'响应策略读取失败，请重试。'));}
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
      if(item.type?.startsWith('response_policy.') || item.type?.startsWith('training.'))refresh();
    };
    apiClient.addEventListener('server-event',onEvent);apiClient.addEventListener('events-open',refresh);
    return()=>{apiClient.removeEventListener('server-event',onEvent);apiClient.removeEventListener('events-open',refresh);};
  },[load,unitId]);
  const write=async(path,body,method)=>{
    if(!canEdit)throw new Error('需要管理员操作');
    if(pending.current)throw new Error('正在保存，请稍候');
    const token=generation.current;pending.current=true;setBusy(true);reads.current++;controller.current?.abort();
    try {
      const data=await apiClient.request(path,{method,body});
      if(!current(token))return null;
      const policy=data?.policy;
      if(data?.saved!==true || !policy?.policy_id || policy.unit_id!==unitId
        || policy.revision!==body.expected_revision+1)throw new Error('尚未取得完整保存回执，请重新读取策略。');
      reads.current++;
      const next={...(value.current || {unit_id:unitId}),cursor:data.cursor,
        policies:[...(value.current?.policies || []).filter(item=>item.policy_id!==policy.policy_id),policy]};
      value.current=next;setSnapshot(next);setError('');void load();return policy;
    }catch(e){if(current(token))throw new Error(ResponsePolicies.errorText(e,'策略没有保存，请稍后重试。'));return null;}
    finally{if(current(token)){pending.current=false;setBusy(false);}}
  };
  const save=draft=>write('/api/response-policies/save',{unit_id:unitId,policy_id:draft.policy_id || null,
    expected_revision:draft.revision,capability_hash:value.current?.catalog?.hash,name:draft.name.trim(),
    definition:draft.definition,desired_status:draft.desired_status},'POST');
  const remove=policy=>write(`/api/response-policies/${encodeURIComponent(policy.policy_id)}`,{
    unit_id:unitId,expected_revision:policy.revision,capability_hash:value.current?.catalog?.hash},'DELETE');
  const acceptReceipt=receipt=>{
    const changed=[...(receipt?.removed_policies || []),...(receipt?.policies || []),...(receipt?.policy?[receipt.policy]:[])];
    if(!changed.length)return;
    if(changed.some(policy=>policy.unit_id!==unitId || !policy.policy_id || !Number.isInteger(policy.revision)))return;
    if(value.current?.cursor!=null && receipt.cursor<value.current.cursor)return;
    const updated=new Map((value.current?.policies || []).map(policy=>[policy.policy_id,policy]));
    for(const policy of changed){if((updated.get(policy.policy_id)?.revision || 0)<=policy.revision)updated.set(policy.policy_id,policy);}
    const next={...(value.current || {unit_id:unitId}),cursor:receipt.cursor,policies:[...updated.values()]};
    reads.current++;controller.current?.abort();value.current=next;setSnapshot(next);setError('');void load();
  };
  return {policies:snapshot?.policies || [],catalog:snapshot?.catalog,loaded:!!snapshot,error,busy,load,save,remove,acceptReceipt};
}
window.useResponsePolicies=useResponsePolicies;
