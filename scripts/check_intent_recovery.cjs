/* Offline hook/transport fixture. Run with node scripts/check_intent_recovery.cjs. */
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const crypto=require('node:crypto');
const read=path=>fs.readFileSync(path,'utf8');

async function probe(mode) {
  const apiClient=new EventTarget(),timers=new Map(),requests=[],messages=[],statuses=[];
  let now=0,receipt;
  const reply={type:'agent_reply',trace_id:'trace',agent_id:'cloud_orchestrator',text:'收到',event_id:'reply'};
  if(mode==='question')Object.assign(reply,{status:'needs_clarification',run_id:'run'});
  apiClient.request=async (path,options)=>{
    requests.push(path);
    if(options.method==='POST'){
      receipt={event_id:options.body.request_id,trace_id:'trace',goal_revision:1,deadline:301,server_time:1};
      if(mode==='lost') throw new TypeError('network');
      return receipt;
    }
    assert.equal(path,'/api/intents/'+receipt.event_id);
    return mode==='late'?{...receipt,result:'pending'}:{...receipt,result:'finished',reply};
  };
  const ctx={apiClient,Event,AbortController,window:{},crypto,Date:{now:()=>now},
    clearTimeout:key=>timers.delete(key),setTimeout:(fn,ms)=>{timers.set(fn,ms);return fn;},
    React:{useRef:current=>({current}),useCallback:f=>f,useEffect:f=>f(),useState:()=>[null,()=>{}]}};
  vm.runInNewContext(read('app/src/hooks/useSendIntent.js'),ctx);
  const send=ctx.window.useSendIntent().send;
  const emit=data=>apiClient.dispatchEvent(Object.assign(new Event('server-event'),{detail:data}));
  await send('你好',{onMessage:msg=>messages.push(msg),onStatus:msg=>statuses.push(msg)});
  if(mode==='reconnect') apiClient.dispatchEvent(new Event('events-open'));
  if(mode==='terminal')emit({...reply,type:'run_stage',stage:'done',event_id:'done'});
  if(mode==='question')emit({...reply,type:'run_stage',stage:'question',text:'',event_id:'question'});
  if(mode==='terminal'||mode==='question'||mode==='late'){
    const [fn,delay]=timers.entries().next().value;
    assert.equal(delay,mode==='late'?30000:300);
    now=mode==='late'?306000:300;
    await fn();
  }
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(requests.length,2);
  assert.equal(timers.size,0);
  if(mode==='late')assert.match(statuses[0],/任务期限/);
  else assert.deepEqual(messages,['收到']);
  emit(reply);
  assert.deepEqual(messages,['收到']);
}

(async()=>{
  for (const mode of ['lost','terminal','question','reconnect','late']) await probe(mode);
  for(const id of ['go2','lamp']){
    let now=100000000,queries=0;
    const context=vm.createContext({AbortController,Date:{now:()=>now},clearTimeout(){},
      setTimeout(fn,delay){if(delay===1500){now+=95000;fn();}},
      apiClient:{request:async path=>{
        assert.equal(path,id==='go2'?'/api/commands/go2/tasks/original':'/api/commands/lamp/runs/original');
        queries++;
        return {result:'executing',deadline:300,server_time:100};
      }}});
    vm.runInContext(read('app/src/CommandBus.js')+'\nthis.bus=commandBus;',context);
    const result=await(id==='go2'?context.bus.waitForGo2Task('original'):context.bus.waitForLampRun(id,'original'));
    assert.equal(queries,3);
    assert.equal(result.result,'unknown');
  }
  console.log('PASS: original submission recovery, delayed events, device deadlines and no redispatch');
})().catch(e=>{console.error(e);process.exitCode=1;});
