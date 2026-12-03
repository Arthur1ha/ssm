/* Browser-only prototype state. Decisions reference behaviors; no live I/O. */
(() => {
  const clone=value=>JSON.parse(JSON.stringify(value));
  const {card,catalog}=instructionPrototypeFixture;
  const storageKey='ssm.instruction-prototype.v2',legacyKey='ssm.instruction-prototype.v1';
  const now=()=>Date.now()/1000;
  const demoOrigin=location.protocol==='file:'?'http://instruction-prototype.local':location.origin;
  const cleanDefinition=value=>{const definition=clone(value);delete definition.instruction;delete definition.user_trigger;return definition;};
  const step=action=>({transition_ids:[catalog.transitions.find(edge=>edge.action===action && edge.src==='standing').id],conditions:[],defaults:{}});
  const examples=[['welcome_show','欢迎表演','欢迎表演',['Hello','Dance1']],['quiet_hello','简单招呼','打个招呼',['Hello']]];
  let records=examples.map(([id,name,phrase,actions])=>({schema_version:2,teaching_id:id,unit_id:'go2',space_id:'main',name,
    source_text:'行为编排示例',revision:1,capability_hash:catalog.hash,desired_status:'enabled',loaded_revision:1,load_status:'loaded',
    created_at:now(),updated_at:now(),history:[],definition:{steps:actions.map(step),origins:['user_delegated'],trigger:null,situation:null,emotion:null,cooldown_s:null}}));
  let rules=examples.map(([id,name,phrase])=>({id:'rule_'+id,name:name+'指令',input:'user_instruction',phrase,mode:'semantic',teaching_id:id,enabled:true,revision:1}));
  let serial=0;
  try{
    const saved=JSON.parse(localStorage.getItem(storageKey));
    if(saved?.version===2 && Array.isArray(saved.records) && Array.isArray(saved.rules) && saved.records.every(row=>row.capability_hash===catalog.hash)){
      records=saved.records.map(row=>({...row,definition:cleanDefinition(row.definition)}));rules=saved.rules;
    }else{
      const legacy=JSON.parse(localStorage.getItem(legacyKey));
      if(legacy?.version===1 && Array.isArray(legacy.records) && legacy.records.every(row=>row.capability_hash===catalog.hash)){
        rules=legacy.records.filter(row=>!row.definition.trigger && row.definition.instruction && row.definition.user_trigger!=='manual').map(row=>({
          id:'rule_'+row.teaching_id,name:row.name+'指令',input:'user_instruction',...clone(row.definition.instruction),teaching_id:row.teaching_id,enabled:true,revision:1}));
        records=legacy.records.map(row=>({...row,definition:cleanDefinition(row.definition)}));
      }
    }
  }catch(_){}
  const persist=()=>{try{localStorage.setItem(storageKey,JSON.stringify({version:2,records,rules}));}catch(_){}};
  const emit=detail=>apiClient.dispatchEvent(new CustomEvent('server-event',{detail}));
  const changed=()=>window.dispatchEvent(new Event('instruction-prototype-rules'));
  const activeRecords=()=>records.filter(row=>row.desired_status!=='removed');
  const actionsFor=record=>(record?.definition.steps || []).map(item=>{
    const edge=catalog.transitions.find(edge=>item.transition_ids.includes(edge.id));
    return {action:edge?.action,label:catalog.presentation.actions[edge?.action] || edge?.action || '能力已变化'};
  });
  function saveRule(draft){
    if(!draft.phrase?.trim())throw Error('请填写用户指令。');
    if(!['exact','semantic'].includes(draft.mode))throw Error('请选择理解方式。');
    if(!activeRecords().some(row=>row.teaching_id===draft.teaching_id && row.desired_status==='enabled'))throw Error('请选择可用的已有教导。');
    const previous=rules.find(row=>row.id===draft.id);
    const saved={id:draft.id || 'rule_'+crypto.randomUUID(),name:draft.name?.trim() || draft.phrase.trim()+'指令',input:'user_instruction',
      phrase:draft.phrase.trim(),mode:draft.mode,teaching_id:draft.teaching_id,enabled:draft.enabled!==false,revision:(previous?.revision || 0)+1};
    rules=previous?rules.map(row=>row.id===saved.id?saved:row):[...rules,saved];persist();changed();return clone(saved);
  }
  function evaluate(text,policy){
    const phrase=policy?.phrase?.trim(),input=text.trim();
    const expressions=Array.isArray(policy?.examples)?policy.examples.filter(value=>value.trim()):phrase?[phrase]:[];
    if(!expressions.length)return {matched:false,reason:'这个意图还没有表达示例。'};
    if(policy.exclusions?.includes(input))return {matched:false,reason:'这句话在当前意图的「不应匹配」范围内。'};
    if(policy.mode==='exact')return {matched:expressions.includes(input),reason:expressions.includes(input)?'与这个意图的一条表达示例原话一致。':'原话匹配要求与某条表达示例完全一致。'};
    if(expressions.includes(input))return {matched:true,reason:'与这个意图的一条表达示例相同。'};
    if(/别|不要|不用|取消|不想|停止/.test(input))return {matched:false,reason:'这句话表达了否定或取消，不选择教导。'};
    if(/会.*吗|能.*吗|会不会|能不能做/.test(input))return {matched:false,reason:'这句话在询问能力，不是在要求执行。'};
    if(expressions.some(expression=>input.includes(expression)))return {matched:true,reason:'表达不同，但仍然是在请求“'+(policy.name || phrase)+'”。'};
    const synonyms={'欢迎表演':['欢迎一下客人','给客人表演一下','来段迎宾表演'],'打个招呼':['向大家问好','和客人打声招呼','跟大家打个招呼']};
    if(synonyms[phrase]?.includes(input))return {matched:true,reason:'这个示例被理解为“'+(policy.name || phrase)+'”。'};
    return {matched:false,reason:'没有命中本原型预设的同义示例；真实语义模型尚未接入。'};
  }
  function decide(text,candidates=activeRecords(),decisions=rules){
    const evaluated=decisions.filter(row=>row.enabled!==false).map(rule=>({rule,...evaluate(text,rule)}));
    const matches=evaluated.filter(row=>row.matched);
    const targets=[...new Set(matches.map(row=>row.rule.teaching_id))];
    const matched=targets.length===1?matches[0]:null;
    const record=matched && candidates.find(row=>row.teaching_id===matched.rule.teaching_id && row.desired_status==='enabled');
    const status=targets.length>1?'ambiguous':matched?(record?'matched':'unavailable'):'unmatched';
    return {id:'decision_'+(++serial),input:text,status,mode:(matched || evaluated[0])?.rule.mode || 'semantic',
      ruleId:matched?.rule.id,ruleRevision:matched?.rule.revision,teachingId:record?.teaching_id,name:record?.name,revision:record?.revision,
      phrase:(matched || evaluated[0])?.rule.phrase,intentName:matched?.rule.name,
      reason:status==='ambiguous'?'匹配到了不同教导，需要你明确选择。':status==='unavailable'?'这个意图关联的教导已不可用，请重新选择。':record?matched.reason:evaluated[0]?.reason || '还没有已定义的意图。',
      candidates:targets,actions:actionsFor(record),source:'saved'};
  }
  function previewRule(text,rule){return {...decide(text,activeRecords(),[rule]),source:'draft'};}
  function previewIntents(text,intents){return {...decide(text,activeRecords(),intents),source:'draft'};}
  function publish(decision){window.dispatchEvent(new CustomEvent('instruction-prototype-decision',{detail:clone(decision)}));}
  const state={epoch:'instruction-prototype',revision:1,connected:true,connection_state:'online',activity_state:'active',life_state:'idle',
    body_state:'standing',body_confirmation:'observed',body_telemetry_fresh:true,available_actions:catalog.transitions.map(edge=>edge.action).filter(Boolean),
    available_manual_actions:catalog.transitions.filter(edge=>edge.trainable).map(edge=>edge.action),available_life_actions:['request_rest','start_explore'],control_mode:'normal',autonomy_mode:'manual',ts:now()};
  const sources=new Set();
  window.EventSource=class {
    constructor(url){this.url=String(url);sources.add(this);setTimeout(()=>{if(!this.closed){this.onopen?.();this.onmessage?.({data:JSON.stringify(state)});}},30);}
    addEventListener(){} removeEventListener(){} close(){this.closed=true;sources.delete(this);}
  };
  setInterval(()=>{state.ts=now();state.revision++;for(const source of sources)if(!source.closed)source.onmessage?.({data:JSON.stringify(state)});},1000);
  async function request(url,options={}){
    const path=new URL(url,demoOrigin).pathname,body=options.body || {};
    if(path==='/api/training/board/save'){
      const previous=records.find(row=>row.teaching_id===body.teaching_id);
      const revision=(previous?.revision || 0)+1;
      const record={...clone(previous || records[0] || {}),schema_version:2,unit_id:'go2',space_id:'main',
        teaching_id:previous?.teaching_id || 'behavior_'+crypto.randomUUID(),name:body.name,definition:cleanDefinition(body.definition),
        revision,loaded_revision:revision,load_status:'loaded',desired_status:'enabled',capability_hash:catalog.hash,created_at:previous?.created_at || now(),updated_at:now(),
        ...(body.layout?{layout:clone(body.layout)}:{})};
      records=[record,...records.filter(row=>row.teaching_id!==record.teaching_id)];persist();changed();
      setTimeout(()=>emit({type:'training.updated',unit_id:'go2',teaching_id:record.teaching_id}),0);return clone(record);
    }
    if(path==='/api/training/proposals')return {proposals:[]};
    if(path.endsWith('/training'))return {unit_id:'go2',catalog:clone(catalog),records:clone(activeRecords()),edge_annotations:[]};
    if(path.startsWith('/api/training/') && options.method==='DELETE'){
      const record=records.find(row=>row.teaching_id===path.split('/').pop());if(record){record.desired_status='removed';record.revision++;persist();changed();}return clone(record || {});
    }
    if(path.startsWith('/api/training/') && path.endsWith('/enabled')){
      const record=records.find(row=>row.teaching_id===path.split('/')[3]);record.desired_status=body.enabled?'enabled':'disabled';record.revision++;persist();changed();return clone(record);
    }
    if(path.startsWith('/api/commands/')){
      if(body.action==='run_behavior')return {result:{result:'ok',reply:'手动执行演示：'+actionsFor({definition:body.params.definition}).map(row=>row.label).join(' → ')+'。未执行真机动作。',event_id:'demo_'+(++serial)}};
      return {result:{result:'ok',reply:'示例请求已处理，未连接真机。',event_id:'demo_'+(++serial)}};
    }
    if(path.endsWith('/personality'))return {agent_id:'go2',name:'呆呆狗',prompt:'亲近人、好奇，认真响应用户的明确要求。',traits:{},trait_specs:{},revision:1};
    if(path.endsWith('/memory'))return {episodes:[],daily_summary:''};
    if(path.includes('/locations'))return {locations:[]};
    if(path.includes('/agent'))return clone(card);
    return {...clone(state),mode:'manual'};
  }
  const realFetch=window.fetch.bind(window);
  window.fetch=async(input,options={})=>{
    const url=new URL(typeof input==='string'?input:input.url,location.href);
    if(!url.pathname.startsWith('/api/'))return realFetch(input,options);
    const body=typeof options.body==='string'?JSON.parse(options.body):options.body;
    return new Response(JSON.stringify(await request(url.href,{...options,body})),{status:200,headers:{'Content-Type':'application/json; charset=utf-8'}});
  };
  apiClient.request=request;apiClient.eventsConnected=true;apiClient.devicesSynced=true;
  function behaviorDraft(base){return {...base,capabilities(card,catalog){const result=base.capabilities(card,catalog);result.eventCards=result.eventCards.map(row=>row.id==='manual'?{...row,label:'手动执行'}:row);return result;}};}
  window.instructionPrototype={evaluate,decide,previewRule,previewIntents,publish,saveRule,actionsFor,behaviorDraft,state,card,catalog,
    records:()=>clone(records),rules:()=>clone(rules),triggerLabel:()=> '手动执行',userTrigger:()=> 'manual',
    reset(){localStorage.removeItem(storageKey);localStorage.removeItem(legacyKey);location.reload();}};
})();
