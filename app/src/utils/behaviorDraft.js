/* Editable behavior projections. Device Cards and the training catalog own all
 * executable capabilities; positions and loose materials never become steps. */
(function (root) {
  'use strict';
  const copy = value => value == null ? value : JSON.parse(JSON.stringify(value));
  const unique = values => [...new Set(values)];
  const scalar = value => ['string', 'number', 'boolean'].includes(typeof value);
  const executionPhases = {started:'开始',ended:'结束',failed:'失败',cancelled:'取消'};
  const executionRef = item => `${item.execution_kind}:${item.execution_id}`;
  const peerLabel = item => (typeof getAgentDisplayName==='function'
    ?getAgentDisplayName({unit_id:item.unit_id,name:item.name}):item.name || item.unit_id)
    +(item.online===false?'（离线）':'');
  function actionSchema(edge,catalog) {
    const schema=edge?.params_schema;
    if(edge?.action!=='send_message')return schema;
    const target=schema.properties.target,peers=catalog.event_sources || [];
    const labels=Object.fromEntries(peers.map(item=>[item.unit_id,peerLabel(item)]));
    return {...schema,properties:{
      target:{...target,title:'发送给',format:'device-source','x-enum-labels':labels,
        emptyLabel:target.enum?.length?'请选择':'暂无同伴',unavailableLabel:'原同伴已不可用'},
      content:{...schema.properties.content,title:'消息内容'}}};
  }
  function executionEventLabel(event, where = {}) {
    const source=(event?.sources || []).find(item=>item.unit_id===where.source_unit_id);
    const name=source?(typeof getAgentDisplayName==='function'
      ?getAgentDisplayName({unit_id:source.unit_id,name:source.name}):source.name || source.unit_id)
      :where.source_unit_id?'原设备已不可用':'选择来源设备';
    const execution=source?.executions?.find(item=>item.execution_kind===where.execution_kind
      && item.execution_id===where.execution_id);
    const object=execution?.name || (where.execution_id?'原行为／任务已不可用':'选择行为／任务');
    return `${name} · ${object} · ${executionPhases[where.phase] || (where.phase?'原阶段已不可用':'选择阶段')}`;
  }
  const transition = (catalog, id) => (catalog?.transitions || []).find(item => item.id === id);
  const endState = edge => edge?.completion_state || edge?.dst;
  const stateKey = (field, value) => `${field}:${value}`;
  const getRegions = card => card?.state_machine?.regions || [];
  const primaryRegion = card => getRegions(card).find(region => region.id === card?.state_machine?.primary_region)
    || getRegions(card).find(region => region.states?.length);
  function stateSpec(card, catalog, field, value) {
    const region = getRegions(card).find(item => item.state_field === field);
    const view = region?.views?.[value] || {};
    return {key: stateKey(field, value), field, value, region: region?.id,
      label: view.label || catalog?.state_fields?.[field]?.labels?.[value] || value,
      description: view.description || '', group: region?.label || catalog?.state_fields?.[field]?.label || ''};
  }
  // Nodes always reference Card states. An editing phase never supplies a
  // physical state or a synthetic device event.
  const isPhaseNode = () => false;
  function admissionState(node) {
    return node ? {field:node.field,value:node.value} : null;
  }
  function states(card, catalog) {
    const region = primaryRegion(card);
    if (!region) return [];
    // The authoring view shows states users can connect with declared actions.
    // Movement telemetry and transient action poses stay inside their skills.
    const endpoints = new Set((catalog?.transitions || [])
      .filter(edge=>edge.trainable && edge.action && edge.region===region.id)
      .flatMap(edge=>[edge.src,endState(edge)]));
    return (region.states || []).filter(value => endpoints.has(value))
      .map(value => stateSpec(card,catalog,region.state_field,value));
  }
  function declaredTransition(card, edge) {
    return getRegions(card).flatMap(region => region.transitions || []).find(item => item.id === edge?.id);
  }
  function capabilityLabel(card, catalog, edge) {
    const declared = declaredTransition(card, edge);
    const skill = (card?.skills || []).find(item => item.id === edge?.skill_id || item.invoke?.action === edge?.action);
    return edge?.label || declared?.label || catalog?.presentation?.actions?.[edge?.action] || skill?.name || edge?.action || '能力待同步';
  }
  function schemaDefaults(schema, requiredOnly = true) {
    const result = {};
    for (const [key, field] of Object.entries(schema?.properties || {})) {
      if (field.readOnly || field.const !== undefined) continue;
      if (field.default !== undefined && (!requiredOnly || (schema.required || []).includes(key))) result[key] = copy(field.default);
      else if ((schema.required || []).includes(key)) {
        if (field.enum?.length) result[key] = field.enum[0];
        else if (field.type === 'boolean') result[key] = true;
      }
    }
    return result;
  }
  function navigationParameters(schema) {
    const kinds=schema?.properties?.target_type?.enum || [];
    return ['visual','location','coordinate'].every(kind=>kinds.includes(kind));
  }
  function parameterApplicable(schema,key,params={}) {
    if(!navigationParameters(schema))return true;
    const kind=params.target_type;
    const variant=(schema.oneOf || []).find(option=>option.properties?.target_type?.const===kind);
    if(variant?.additionalProperties===false)return Object.hasOwn(variant.properties || {},key);
    if(['x','y','localization_session_id'].includes(key))return kind==='coordinate';
    if(key==='target')return ['visual','location'].includes(kind);
    if(['max_advance_m','decision_reason'].includes(key))return kind==='visual';
    return true;
  }
  function parameterValues(schema,params={},bindings={},refreshBinding=false) {
    const result=copy(params);
    for(const key of Object.keys(result))if(!parameterApplicable(schema,key,result))delete result[key];
    for(const [key,field] of Object.entries(schema?.properties || {}))
      if(field.readOnly && parameterApplicable(schema,key,result) && bindings[key]!=null
        && (result[key]==null || refreshBinding))result[key]=bindings[key];
    return result;
  }
  function stepFor(edge, params = {}, alternatives) {
    const defaults=parameterValues(edge.params_schema,{...schemaDefaults(edge.params_schema),...copy(params)});
    for (const key of edge.fixed_params || []) delete defaults[key];
    return {transition_ids: alternatives || [edge.id], conditions: [], defaults, goal_state: null};
  }
  function stepEdges(step, catalog) {
    return (step?.transition_ids || []).map(id => transition(catalog, id)).filter(Boolean);
  }
  function stepEnd(step, catalog) {
    const edge = stepEdges(step, catalog)[0];
    return edge ? {field: edge.state_field, value: endState(edge)} : null;
  }
  function stepExecution(step,catalog) {
    const edge=stepEdges(step,catalog)[0];
    return edge?{field:edge.state_field,value:edge.dst}:null;
  }
  function executionOnlyNodes(board) {
    const running=new Set((board.edges || []).filter(edge=>edge.completionTarget && edge.completionTarget!==edge.target).map(edge=>edge.target));
    const flow=new Set([board.entry,...(board.entries || []),...(board.terminals || []),
      ...(board.edges || []).flatMap(edge=>[edge.source,edge.completionTarget || edge.target])]);
    return new Set([...running].filter(id=>!flow.has(id)));
  }
  function capabilities(card, catalog) {
    const grouped = new Map();
    const declaredIds = new Set(getRegions(card).flatMap(region => region.transitions || []).map(edge => edge.id));
    const order = new Map(getRegions(card).flatMap(region => region.transitions || []).map((edge, index) => [edge.id, index]));
    const ordered = [...(catalog?.transitions || [])].sort((a, b) => (order.get(a.id) ?? 10000) - (order.get(b.id) ?? 10000));
    for (const edge of ordered) {
      if (!edge.trainable || !edge.action) continue;
      const kind = !edge.cloud_action && (edge.skill_id || edge.kind === 'skill' || !declaredIds.has(edge.id)) ? 'skill' : 'action';
      const key = `${kind}:${edge.action}:${JSON.stringify(edge.selector_params || {})}`;
      if (!grouped.has(key)) grouped.set(key, {id: key, kind, label: capabilityLabel(card, catalog, edge),
        action: edge.action, skill_id: edge.skill_id, transitions: [], schema: copy(actionSchema(edge,catalog) || {type: 'object', properties: {}}),
        fixed: copy(edge.fixed_params || []),
        bindings:Object.fromEntries(Object.entries(edge.params_schema?.properties || {}).filter(([key,spec])=>spec.readOnly && catalog?.bindings?.[key]!=null).map(([key])=>[key,catalog.bindings[key]])),
        parameterLabels: catalog?.presentation?.parameters?.[edge.action] || {}});
      grouped.get(key).transitions.push(edge);
    }
    // Use the same base projection for manual-only controls. The training
    // catalog deliberately excludes these, but the device capability shelf
    // must still explain every command available on the base board.
    const controls=baseGraph(card,catalog);
    for(const choice of controls.edges.flatMap(edge=>edge.alternatives || [])) {
      if(choice.controlSpec.trainable)continue;
      // Without a catalog every fallback is non-trainable, including skills.
      // Keep Card-declared skills out of the manual action shelf while loading.
      if(choice.controlTransition.skill_id)continue;
      const key=`action:${choice.controlSpec.action}:${JSON.stringify(choice.controlSpec.selector_params || {})}`;
      if(!grouped.has(key))grouped.set(key,{id:key,kind:'action',label:choice.label,
        action:choice.controlSpec.action,manualOnly:true,transitions:[],schema:copy(choice.controlSpec.params_schema),
        fixed:copy(choice.controlSpec.fixed_params || []),parameterLabels:catalog?.presentation?.parameters?.[choice.controlSpec.action] || {}});
      grouped.get(key).transitions.push(copy(choice.controlSpec));
    }
    const entries = [...grouped.values()];
    // Events are independent observations. A behavior's state-machine steps
    // validate what can execute; they do not whitelist which observation may start it.
    const events = (catalog?.events || []).map(event => {
        const schema=copy(event.params_schema || {type:'object',properties:Object.fromEntries(Object.entries(event.fields || {}).map(([key,type])=>[key,{type}])),required:Object.keys(event.fields || {})});
        for(const [key,field] of Object.entries(schema.properties || {}))if(field.type==='boolean' && ['detected','recognized'].includes(key))field.readOnly=true;
        const visualLabels={'vision.person_presence':'看到人','vision.owner_recognized':'看到主人',
          'vision.stranger_recognized':'看到陌生人','vision.target_presence':'看到物品',
          'vision.body_posture':'姿态识别'};
        return {...copy(event),kind:'event',label:visualLabels[event.id] || event.name || event.id,schema,
          sources:copy(catalog?.event_sources || []),colorMatching:copy(catalog?.color_matching || null),
          availabilityReason:event.available===false ? event.unavailable_reason || event.reason || '识别服务未配置或暂不可用，当前不能自动触发' : '',
          parameterLabels:{target:'目标',...(event.parameter_labels || {})}};
      });
    // Keep the existing shelf card; dropdowns may also use it for an explicit
    // user-triggered transition, separately from automatic continuation.
    const startSources=[{id:'manual',kind:'start',startSource:true,label:'用户请求',
      description:'用户明确请求执行所选状态转换。'}];
    const eventCards=[...startSources], used=new Set();
    const visualOrder=['vision.person_presence','vision.owner_recognized','vision.stranger_recognized','vision.target_presence'];
    const family=visualOrder.map(id=>events.find(event=>event.id===id)).filter(Boolean);
    family.forEach(event=>used.add(event.id));
    if(family.length)eventCards.push({...family[0],id:'group:vision',label:'看到',
      available:family.some(event=>event.available!==false),
      availabilityReason:family.every(event=>event.available===false)?family[0].availabilityReason:'',
      variants:family.map(event=>({...event,variantLabel:event.label.replace(/^看到/,'')}))});
    const handEvent=events.find(event=>event.id==='vision.hand_gesture');
    if(handEvent){used.add(handEvent.id);eventCards.push(handEvent);}
    const bodyEvent=events.find(event=>event.id==='vision.body_posture');
    if(bodyEvent){used.add(bodyEvent.id);eventCards.push(bodyEvent);}
    eventCards.push(...events.filter(event=>!used.has(event.id)));
    return {states: [...new Map([...states(card,catalog),...controls.nodes].map(node=>[node.key,stateSpec(card,catalog,node.field,node.value)])).values()], startSources,events,eventCards, actions: entries.filter(item => item.kind === 'action'), skills: entries.filter(item => item.kind === 'skill')};
  }
  function eventOptions(capabilities, {internal=false,includeStartSources=false,includeUserRequest=false} = {}) {
    const events=(capabilities?.events || []).filter(event=>!event.manual && !event.startSource && event.id!=='manual'
      && (!internal || event.id!=='system.timer'));
    const ids=new Set(events.map(event=>event.id));
    const eventCards=(capabilities?.eventCards || []).filter(group=>includeStartSources || !group.manual && !group.startSource && group.id!=='manual')
      .map(group=>group.variants?{...group,variants:group.variants.filter(event=>ids.has(event.id))}:group)
      .filter(group=>group.variants?group.variants.length:ids.has(group.id) || includeStartSources && (group.startSource || group.manual || group.id==='manual'));
    if(includeUserRequest){
      const manual={id:'user.request',kind:'event',label:'用户请求',schema:{type:'object',properties:{},additionalProperties:false},fields:{}};
      events.unshift(manual);eventCards.unshift(manual);
    }
    return {events,eventCards};
  }
  function eventDefaults(event) {
    if(event?.id==='device.execution')return eventSelection(event,{});
    const where = schemaDefaults(event?.schema || event?.params_schema || {properties: {}}, false);
    for (const [key, type] of Object.entries(event?.fields || {})) if (where[key] === undefined && type === 'boolean') where[key] = true;
    return eventSelection(event,where);
  }
  // Commit real enum defaults alongside their display, including dependent
  // source/field/value choices. Never manufacture a choice for an empty list.
  function eventSelection(event, where = {}) {
    const result=copy(where || {});
    if(event?.id==='device.execution') {
      let schema=eventSpec(event,result)?.schema || {};
      if(result.source_unit_id===undefined && schema.properties?.source_unit_id?.enum?.length)
        result.source_unit_id=schema.properties.source_unit_id.enum[0];
      schema=eventSpec(event,result)?.schema || {};
      if(result.execution_kind===undefined && result.execution_id===undefined
          && schema.properties?.execution_ref?.enum?.length) {
        const selected=(event.sources || []).find(item=>item.unit_id===result.source_unit_id)?.executions?.[0];
        if(selected){result.execution_kind=selected.execution_kind;result.execution_id=selected.execution_id;}
      }
      if(result.phase===undefined)result.phase='started';
      return result;
    }
    for(let pass=0;pass<4;pass++) {
      const schema=eventSpec(event,result)?.schema || {};
      let changed=false;
      for(const key of schema.required || []) {
        const spec=schema.properties?.[key];
        if(result[key]===undefined && spec?.enum?.length) {
          result[key]=copy(spec.enum[0]);changed=true;
        }
      }
      if(!changed)break;
    }
    return result;
  }
  function eventGroups(items) {
    const groups=[{id:'user',label:'用户触发',items:[]},{id:'local',label:'本机感知',items:[]},
      {id:'peer',label:'同伴事件',items:[]},{id:'system',label:'系统事件',items:[]}];
    for(const item of items || [])groups[item.manual || item.startSource || item.id==='manual'?0:item.id?.startsWith('system.')?3:
      item.id?.startsWith('device.') || item.id==='peer.message'?2:1].items.push(item);
    return groups.filter(group=>group.items.length);
  }
  // Source choices project the existing space Cards. They are presentation
  // data; the server still validates the exact source, field and action.
  function eventSpec(event, where = {}) {
    if(event?.id==='system.timer') {
      const kind=where.kind || 'daily',zone=where.timezone || 'Asia/Shanghai';
      const properties={kind:{type:'string',title:'方式',enum:['daily','once','delay'],
        'x-enum-labels':{daily:'每天',once:'指定时间',delay:'延时'}}};
      if(kind==='daily')properties.time={type:'string',title:'时间',format:'time',pattern:'^(?:[01]\\d|2[0-3]):[0-5]\\d$'};
      else if(kind==='once')properties.at={type:'string',title:'日期时间',format:'datetime-local',pattern:'^\\d{4}-\\d{2}-\\d{2}T(?:[01]\\d|2[0-3]):[0-5]\\d$'};
      else if(kind==='delay')properties.minutes={type:'number',title:'分钟',exclusiveMinimum:0};
      properties.timezone={type:'string',readOnly:true,default:zone};
      return {...event,schema:{type:'object',properties,required:Object.keys(properties),additionalProperties:false}};
    }
    if (!event || !['device.state_changed','device.parameter_changed','device.action_started','device.action_completed','device.execution','peer.message'].includes(event.id)) return event;
    const sources=event.sources || [],source=sources.find(item=>item.unit_id===where.source_unit_id);
    const properties={source_unit_id:{type:'string',title:'来源',format:'device-source',enum:sources.map(item=>item.unit_id),
      'x-enum-labels':Object.fromEntries(sources.map(item=>[item.unit_id,peerLabel(item)]))}};
    const required=['source_unit_id'],dependentRequired={};
    if(event.id==='peer.message' && event.fields?.content) {
      properties.content={type:'string',title:'内容等于',minLength:1,maxLength:1000};
    }
    if(event.id==='device.execution') {
      const executions=source?.executions || [];
      properties.source_unit_id.title='来源设备';
      properties.source_unit_id.unavailableLabel='原设备已不可用';
      properties.execution_ref={type:'string',title:'行为／任务',format:'execution-reference',
        enum:executions.map(executionRef),emptyLabel:source?'暂无可引用的行为或任务':'先选择来源设备',
        unavailableLabel:'原行为／任务已不可用',
        'x-enum-labels':Object.fromEntries(executions.map(item=>[executionRef(item),item.name])),
        'x-enum-groups':[
          {label:'行为',values:executions.filter(item=>item.execution_kind==='behavior').map(executionRef)},
          {label:'任务',values:executions.filter(item=>item.execution_kind==='task').map(executionRef)}]};
      properties.phase={type:'string',title:'阶段',enum:Object.keys(executionPhases),
        'x-enum-labels':executionPhases,unavailableLabel:'原阶段已不可用'};
      return {...event,schema:{type:'object',properties,required:['source_unit_id','execution_ref','phase'],additionalProperties:false},
        availabilityReason:!sources.length?'当前空间没有可引用的同伴设备':event.availabilityReason || ''};
    }
    const colors=event.colorMatching?.colors || [];
    const colorSpec=legacy=>({type:'string',title:'颜色',format:'color-category',enum:colors.map(item=>item.id),
      'x-enum-labels':Object.fromEntries(colors.map(item=>[item.id,item.label])),
      'x-enum-colors':Object.fromEntries(colors.map(item=>[item.id,item.swatch])),
      emptyLabel:legacy?'原精确颜色':'不限颜色'});
    if(source && event.id==='device.state_changed') {
      const fields=source.state_fields || {};
      properties.state_field={type:'string',title:'状态类型',enum:Object.keys(fields),
        'x-enum-labels':Object.fromEntries(Object.entries(fields).map(([key,spec])=>[key,spec.label || key]))};
      required.push('state_field','value');
      if(fields[where.state_field])properties.value={type:'string',title:'变为',...copy(fields[where.state_field]),
        'x-enum-labels':copy(fields[where.state_field].labels || {})};
    } else if(source && event.id==='device.parameter_changed') {
      const parameters=source.parameters || {};
      properties.parameter={type:'string',title:'参数',enum:Object.keys(parameters),
        'x-enum-labels':{color:'颜色',brightness:'亮度'}};
      required.push('parameter');
      if(where.parameter==='color' && parameters.color) {
        const legacy=['r','g','b'].some(key=>where[key]!==undefined);
        if(colors.length) {
          properties.color=colorSpec(legacy);
          if(!legacy)required.push('color');
        }
        if(legacy || !colors.length)for(const key of ['r','g','b']) {
          properties[key]={type:'integer',title:({r:'红色',g:'绿色',b:'蓝色'})[key],minimum:0,maximum:255,readOnly:!!colors.length};required.push(key);
        }
      }
      if(where.parameter==='brightness' && parameters.brightness) {
        properties.brightness={type:'integer',title:'亮度',...copy(parameters.brightness)};required.push('brightness');
      }
    } else if(source && event.id.startsWith('device.action_')) {
      const actions=(source.actions || []).filter(item=>(item.events || []).includes(event.id));
      properties.action={type:'string',title:'动作',enum:actions.map(item=>item.action),
        'x-enum-labels':Object.fromEntries(actions.map(item=>[item.action,item.label || item.action]))};
      required.push('action');
      const action=actions.find(item=>item.action===where.action),schema=action?.params_schema || {};
      const lighting=colors.length && ['r','g','b'].every(key=>key in (schema.properties || {}));
      const legacy=['r','g','b'].some(key=>where.params?.[key]!==undefined);
      if(lighting)properties.color=colorSpec(legacy);
      for(const [key,spec] of Object.entries(schema.properties || {}))if(!spec.readOnly && spec.const===undefined)
        properties['params.'+key]={...copy(spec),readOnly:!!lighting && ['r','g','b'].includes(key),
          title:spec.title || ({r:'红色',g:'绿色',b:'蓝色',count:'次数',brightness:'亮度'})[key] || key};
      for(const [key,values] of Object.entries(schema.dependentRequired || {}))dependentRequired['params.'+key]=values.map(value=>'params.'+value);
    }
    return {...event,schema:{type:'object',properties,required,dependentRequired,additionalProperties:false},
      availabilityReason:!sources.length?'当前空间没有可引用的同伴设备':event.availabilityReason || ''};
  }
  function eventValues(event, where = {}) {
    if(event?.id==='device.execution') {
      const {execution_kind,execution_id,...rest}=where;
      if(execution_kind!==undefined || execution_id!==undefined)
        rest.execution_ref=executionRef({execution_kind:execution_kind || '',execution_id:execution_id || ''});
      return rest;
    }
    if(!event?.id?.startsWith('device.action_'))return where;
    const {params,...rest}=where;
    return {...rest,...Object.fromEntries(Object.entries(params || {}).map(([key,value])=>['params.'+key,value]))};
  }
  function updateEventParams(event, where, key, value) {
    let updated=copy(where || {});
    if(event?.id==='system.timer' && key==='kind')updated={timezone:updated.timezone || 'Asia/Shanghai'};
    if(key==='source_unit_id' && event?.id!=='peer.message')updated=event?.id==='device.execution' && updated.phase!==undefined?{phase:updated.phase}:{};
    if(event?.id==='device.execution' && key==='execution_ref') {
      delete updated.execution_kind;delete updated.execution_id;
      if(typeof value==='string') {
        const divider=value.indexOf(':');
        if(divider>=0){updated.execution_kind=value.slice(0,divider);updated.execution_id=value.slice(divider+1);}
      }
      return eventSelection(event,updated);
    }
    if(key==='state_field')delete updated.value;
    if(key==='action'){delete updated.params;delete updated.color;}
    if(key==='parameter')for(const field of ['r','g','b','brightness','color'])delete updated[field];
    if(key==='color' && value!==undefined) {
      for(const field of ['r','g','b']){delete updated[field];if(updated.params)delete updated.params[field];}
      if(updated.params && !Object.keys(updated.params).length)delete updated.params;
    }
    if(key.startsWith('params.')) {
      updated.params ||= {};
      if(value===undefined)delete updated.params[key.slice(7)];else updated.params[key.slice(7)]=value;
      if(!Object.keys(updated.params).length)delete updated.params;
    } else if(value===undefined)delete updated[key];else updated[key]=value;
    return eventSelection(event,updated);
  }
  function definitionFor(steps, trigger = null) {
    return {steps: copy(steps), origins: ['user_delegated', 'agent_autonomous'],
      cooldown_s: null, trigger: copy(trigger), situation: null, emotion: null};
  }
  function reusableDefinition(definition) {
    return {...copy(definition),reusable:true,trigger:null,situation:null,emotion:null,cooldown_s:null,
      origins:['user_delegated','agent_autonomous']};
  }
  function authorDefinition(definition) {
    // Public behavior authoring carries execution content only. Callable scope
    // is derived by the server; response triggers belong to response policies.
    return {steps:copy(definition?.steps || []),graph:copy(definition?.graph || null),
      origins:copy(definition?.origins || ['user_delegated','agent_autonomous'])};
  }
  function graphDefinition(board) {
    const edges=(board.edges || []).filter(edge=>edge.definition && !edge.readOnly);
    const endpoints=new Set(edges.flatMap(edge=>[edge.source,edge.completionTarget || edge.target]));
    const decisions=board.decisions || board.behaviorDefinition?.graph?.decisions || [];
    return {...reusableDefinition(board.behaviorDefinition || definitionFor([])),steps:[],graph:{
      entry:board.entry || '',terminals:copy(board.terminals || []),
      ...((board.entries || board.behaviorDefinition?.graph?.entries)?.length?{entries:copy(board.entries || board.behaviorDefinition.graph.entries)}:{}),
      ...(decisions.length?{decisions:decisions.map(decision=>({...copy(decision),instructions:decision.mode==='agent'?decision.instructions || '':''}))}:{}),
      nodes:(board.nodes || []).filter(node=>!executionOnlyNodes(board).has(node.id) && (!node.editorOwner || endpoints.has(node.id))).map(({id,field,value})=>({id,field,value})),
      transitions:edges.map(edge=>({
        id:edge.id,source:edge.source,target:edge.completionTarget || edge.target,
        trigger:copy(edge.definition.trigger || null),conditions:copy(edge.conditions || []),steps:copy(edge.definition.steps || []),
        ...(edge.situation && responseDecision(board,edge).mode==='agent'?{situation:edge.situation}:{}),...(edge.behavior?{behavior:copy(edge.behavior)}:{}),
        ...(edge.completion==='finish'?{completion:'finish'}:{}),
      })),
    }};
  }
  const allSteps = definition => definition?.graph
    ? definition.graph.transitions.flatMap(edge=>edge.steps || []) : definition?.steps || [];
  function actionCount(definition,records=[],path=[]) {
    return allSteps(definition).length+(definition?.graph?.transitions || []).reduce((count,edge)=>{
      const id=edge.behavior?.teaching_id,record=records.find(row=>row.teaching_id===id);
      return count+(record && !path.includes(id)?actionCount(record.definition,records,[...path,id]):0);
    },0);
  }
  function optionsBetween(catalog, source, target, {base=false,states=null} = {}) {
    if (!source || !target) return [];
    const destination=edge=>base && (!states || states.some(node=>node.field===edge.state_field && node.value===edge.dst))
      ? edge.dst : endState(edge);
    return (catalog?.transitions || []).filter(edge => edge.trainable && !(base && edge.cloud_action) && edge.state_field === source.field
      && edge.src === source.value && edge.state_field === target.field
      && (destination(edge) === target.value || !base && edge.dst===target.value));
  }
  function connectionReason(catalog,source,target) {
    if(source?.field!==target?.field)return '身体与行为是并行状态，请在同一状态类型内连线；其他状态要求可设置为执行条件。';
    const declared=(catalog?.transitions || []).filter(edge=>edge.state_field===source?.field && edge.src===source?.value && edge.dst===target?.value);
    if(declared.some(edge=>edge.action==='StopMove'))return '停止移动属于即时手动控制；距离移动或导航会在真实停稳后回到站立，无需再编排停止动作。';
    if(declared.some(edge=>edge.action==='LIFE' && !edge.trainable))return '开启和停止探索目前仅支持手动控制，尚未提供可编排的任务完成回执。';
    if(declared.some(edge=>!edge.action))return '这是设备遥测确认的状态变化，不能作为主动执行动作。';
    return '这两个状态之间没有设备声明的可编排动作或匹配的已有行为。';
  }
  function nodeFor(card, catalog, field, value, id, x, y) {
    return {id, ...stateSpec(card, catalog, field, value), x, y};
  }
  function controlStates(card,catalog,region=primaryRegion(card)) {
    if(!region)return [];
    const transient=new Set((region.transitions || []).filter(edge=>edge.trigger==='action_completed').map(edge=>edge.src));
    const endpoints=new Set();
    for(const raw of region.transitions || []){
      if(raw.safety || transient.has(raw.src))continue;
      const spec=transition(catalog,raw.id),target=spec?endState(spec):raw.completion_state || raw.dst;
      endpoints.add(raw.src);
      // A finite task enters its declared physical state before reaching its
      // completion state. Keep both stable endpoints available to the board.
      for(const value of [raw.dst,target])if(value && !transient.has(value))endpoints.add(value);
    }
    return (region.states || []).filter(value=>!transient.has(value) && endpoints.has(value))
      .map(value=>stateSpec(card,catalog,region.state_field,value));
  }
  function baseGraph(card, catalog) {
    // Append parallel regions after the existing primary graph. Its node and
    // edge identities stay stable, and its arrangement is independent.
    const primary=primaryRegion(card),regions=[primary,...getRegions(card).filter(region=>region!==primary)].filter(Boolean);
    const nodes=regions.flatMap((region,row)=>controlStates(card,catalog,region)
      .map((spec,index)=>({...spec,id:row===0?`base_${index}`:`base_${region.id}_${index}`,x:100+index*220,y:230+row*900})));
    const groups=new Map();
    for(const region of regions)for(const raw of region.transitions || []){
      // Controls marked as safety actions are not composable behaviors.
      if(!raw.action || raw.safety)continue;
      if(raw.action==='EnterMoveControl')continue; // Prepared by the native velocity control.
      // Velocity refreshes and stop requests are data/control operations, not
      // another editable movement event. Real stop feedback supplies the return.
      if(raw.src==='moving' && raw.dst==='moving' && ['Move','StopMove'].includes(raw.action))continue;
      const completion=(region.transitions || []).find(edge=>edge.src===raw.dst && edge.trigger==='action_completed');
      const spec=copy(transition(catalog,raw.id)) || {id:raw.id,action:raw.action,src:raw.src,dst:raw.dst,
        completion_state:raw.completion_state || completion?.dst || raw.dst,region:region.id,state_field:region.state_field,
        params_schema:copy((card?.skills || []).find(skill=>skill.invoke?.action===raw.action)?.params_schema || {type:'object',properties:{},additionalProperties:false}),fixed_params:raw.training_fixed_params || [],
        selector_params:Object.fromEntries((raw.training_fixed_params || []).map(key=>[key,raw.params?.[key]])),trainable:false};
      if(raw.velocity_control){
        spec.params_schema=copy(raw.velocity_control.params_schema);
        spec.trainable=false;
      }
      // The base graph explains the command's physical destination. The
      // completion state remains inside the original teaching definition for
      // chaining, and is only a display fallback for compact transient poses.
      const source=nodes.find(node=>node.region===region.id && node.value===raw.src),target=nodes.find(node=>node.region===region.id && node.value===raw.dst)
        || nodes.find(node=>node.region===region.id && node.value===endState(spec));
      if(!source || !target)continue;
      const params=parameterValues(spec.params_schema,
        {...schemaDefaults(spec.params_schema),...copy(raw.params || {})},catalog?.bindings);
      const choice={id:raw.id,label:capabilityLabel(card,catalog,spec),controlTransition:copy(raw),controlSpec:copy(spec),controlParams:params,
        definition:spec.trainable?definitionFor([stepFor(spec,params)]):null,via:[]};
      // Every device uses the same directed state-pair projection. Alternate
      // actions share a label only when both real endpoints are identical.
      const key=`${source.id}:${target.id}`;
      if(!groups.has(key))groups.set(key,{...copy(choice),id:`base_edge_${groups.size}`,source:source.id,target:target.id,
        name:choice.label,alternatives:[],base:true,dirty:false});
      const group=groups.get(key);group.alternatives.push(choice);
    }
    for(const edge of groups.values()){
      const native=edge.alternatives.find(choice=>choice.controlTransition.velocity_control);
      if(!native)continue;
      Object.assign(edge,copy(native),{id:edge.id,source:edge.source,target:edge.target,name:native.label,
        alternatives:[native,...edge.alternatives.filter(choice=>choice!==native)]});
    }
    // Device feedback explains a physical return path, never an editable
    // event/action card. A command already represents a shared direction.
    const links=regions.flatMap(region=>(region.transitions || []).filter(raw=>!raw.action && !raw.safety).flatMap(raw=>{
      const source=nodes.find(node=>node.region===region.id && node.value===raw.src),target=nodes.find(node=>node.region===region.id && node.value===raw.dst);
      if(!source || !target || [...groups.values()].some(group=>group.target===target.id && (group.sources || [group.source]).includes(source.id)))return [];
      return [{id:`base_link_${raw.id}`,source:source.id,target:target.id,label:raw.label,
        observationTransition:copy(raw),readOnly:true}];
    }));
    return {nodes,edges:[...groups.values()],links,materials:[],kind:'base',dirty:false,
      regions:regions.map(({id,label,state_field})=>({id,label,state_field}))};
  }
  function baseControlChoice(item,state={}) {
    const choices=item.alternatives || [];
    return item.sources?choices.find(choice=>state[choice.controlSpec.state_field]===choice.controlSpec.src)
      :choices.find(choice=>choice.id===item.controlTransition?.id) || choices[0];
  }
  function restoreLayout(graph, layout, card, catalog) {
    if (!layout || !Array.isArray(layout.nodes)) return graph;
    const finite=value=>typeof value==='number' && Number.isFinite(value) && Math.abs(value)<=100000;
    const sides=new Set(['top','right','bottom','left']);
    const anchor=value=>value && Object.keys(value).length===2
      && finite(value.x) && finite(value.y) && value.x>=0 && value.x<=1 && value.y>=0 && value.y<=1
      && (value.x===0 || value.x===1 || value.y===0 || value.y===1);
    for(const saved of layout.edges || []) {
      if(!saved.executionTarget)continue;
      const edge=graph.edges.find(item=>item.id===saved.id),placed=layout.nodes.find(node=>node.id===saved.executionTarget);
      const step=edge?.definition?.steps?.at(-1),running=stepExecution(step,catalog),completed=stepEnd(step,catalog);
      if(!edge || edge.behavior || !placed || !running || running.field!==placed.field || running.value!==placed.value
        || running.field===completed?.field && running.value===completed?.value)continue;
      if(!graph.nodes.some(node=>node.id===placed.id))graph.nodes.push(nodeFor(card,catalog,placed.field,placed.value,placed.id,placed.x,placed.y));
      edge.completionTarget=edge.target;edge.target=placed.id;
    }
    for (const node of graph.nodes) {
      const saved=layout.nodes.find(item=>item.id===node.id && item.field===node.field && item.value===node.value);
      if (saved && finite(saved.x) && finite(saved.y)) {node.x=saved.x;node.y=saved.y;}
    }
    for (const edge of graph.edges) {
      const saved=Array.isArray(layout.edges) && layout.edges.find(item=>item.id===edge.id);
      if (!saved) continue;
      if (sides.has(saved.sourcePort)) edge.sourcePort=saved.sourcePort;
      if (sides.has(saved.targetPort)) edge.targetPort=saved.targetPort;
      if (anchor(saved.sourceAnchor)) edge.sourceAnchor=copy(saved.sourceAnchor);
      if (anchor(saved.targetAnchor)) edge.targetAnchor=copy(saved.targetAnchor);
      if (sides.has(saved.inputSide)) edge.inputSide=saved.inputSide;
      if (sides.has(saved.outputSide) && saved.outputSide!==edge.inputSide) edge.outputSide=saved.outputSide;
      if (saved.position && finite(saved.position.x) && finite(saved.position.y)) edge.position=copy(saved.position);
    }
    return graph;
  }
  function graphFromRecord(card, catalog, record) {
    const behavior=record?.definition || record?.after?.definition;
    const responseContext={
      ...(Object.hasOwn(record || {},'response_trigger')?{response_trigger:copy(record.response_trigger)}:{}),
      ...(record?.response_policy?{response_policy:copy(record.response_policy)}:{}),
      ...(record?.response_policy_pending_create?{response_policy_pending_create:true}:{}),
    };
    if(behavior?.graph){
      const definition=copy(behavior),spec=definition.graph,layout=record.layout || record.after?.layout;
      const nodes=spec.nodes.map((node,index)=>nodeFor(card,catalog,node.field,node.value,node.id,140+index*240,230));
      const identity=recordIdentity(record),name=record.name || record.after?.name || '新的行为';
      const edges=spec.transitions.map(edge=>({id:edge.id,source:edge.source,target:edge.target,via:[],
        definition:definitionFor(edge.steps,edge.trigger),conditions:copy(edge.conditions || []),
        ...(edge.situation?{situation:edge.situation}:{}),...(edge.behavior?{behavior:copy(edge.behavior)}:{}),
        ...(edge.completion==='finish'?{completion:'finish'}:{}),
        name,base:false,editing:true,dirty:false,...identity}));
      return restoreLayout({nodes,edges,materials:[],kind:record?.proposal_id && !record.confirmed?'proposal':'saved',
        name,reusable:true,behaviorGraph:true,behaviorDefinition:definition,behaviorIdentity:identity,
        entry:spec.entry,entries:copy(spec.entries || []),terminals:copy(spec.terminals || []),decisions:copy(spec.decisions || []),dirty:!!record.draft_dirty},layout,card,catalog);
    }
    const definition = copy(record?.definition || record?.after?.definition);
    if (!definition?.steps?.length) return baseGraph(card, catalog);
    const nodes = [], via = [];
    const firstEdges=stepEdges(definition.steps[0],catalog);
    const first=firstEdges.find(edge=>edge.state_field===record?.display_source?.field && edge.src===record?.display_source?.value) || firstEdges[0];
    if (!first) return {nodes:[],materials:[],kind:record?.proposal_id && !record?.confirmed?'proposal':'saved',dirty:false,
      error:'编排中的能力已变化，请展开动作重新选择。',
      edges:[{id:'behavior_main',source:null,target:null,via:[],definition,
        name:record?.name || record?.after?.name || record?.summaryText || '新的行为',
        ...recordIdentity(record),...responseContext,base:false,dirty:false}]};
    let current = nodeFor(card,catalog,first.state_field,first.src,'behavior_start',120,230);
    const sources=new Map();
    for (const edge of firstEdges) {
      const spec=stateSpec(card,catalog,edge.state_field,edge.src);
      sources.set(stateKey(spec.field,spec.value),{field:spec.field,value:spec.value,label:spec.label});
    }
    current.sourceAlternatives=[...sources.values()];
    nodes.push(current);
    for (const [index,step] of definition.steps.entries()) {
      const edge=stepEdges(step,catalog)[0];
      if (!edge) continue;
      const last=nodes[nodes.length-1];
      if (current.field!==edge.state_field || current.value!==endState(edge) || last!==current) {
        current=nodeFor(card,catalog,edge.state_field,endState(edge),`behavior_step_${index}`,last.x+220,230);
        nodes.push(current);via.push(current.id);
      }
    }
    if (via[via.length-1]===current.id) via.pop();
    const graph={nodes,materials:[],kind:record?.proposal_id && !record?.confirmed?'proposal':'saved',dirty:false,
      edges:[{id:'behavior_main',source:nodes[0].id,target:current.id,via,definition,
        name:record?.name || record?.after?.name || record?.summaryText || '新的行为',
        ...recordIdentity(record),...responseContext,base:false,dirty:false}]};
    return restoreLayout(graph,record?.layout || record?.after?.layout);
  }
  function recordIdentity(record) {
    return {teaching_id:record?.teaching_id || record?.after?.teaching_id,
      revision:record?.revision || record?.after?.revision,
      expected_revision:record?.confirmed ? record?.after?.revision ?? record?.revision ?? 0
        : record?.expected_revision ?? record?.revision ?? record?.after?.revision ?? 0,
      proposal_id:record?.confirmed || record?.cancelled || record?.superseded || record?.expired ? undefined : record?.proposal_id};
  }
  function compatibleStep(group, previous, params = {}) {
    if(group?.manualOnly || (group?.action==='send_message' && !group.schema?.properties.target.enum?.length))return null;
    let selected = group?.transitions || [];
    if (previous) selected = selected.filter(edge => edge.state_field !== previous.field ? !edge.cloud_action : edge.src === previous.value);
    if (!selected.length) return null;
    const first = selected[0];
    selected = selected.filter(edge => edge.state_field === first.state_field && edge.action === first.action
      && JSON.stringify(edge.selector_params) === JSON.stringify(first.selector_params));
    return stepFor(first,parameterValues(first.params_schema,
      {...schemaDefaults(first.params_schema),...params},group.bindings), selected.map(edge => edge.id));
  }
  function appendStep(definition, group, params, catalog) {
    if(group?.manualOnly)throw new Error('这项能力仅支持手动控制，不能加入事件动作链。');
    if(!group?.transitions?.length)throw new Error('这个动作的能力数据尚未就绪，请重新选择。');
    const end = stepEnd(definition.steps[definition.steps.length - 1], catalog);
    const step = compatibleStep(group, end, params);
    if (!step) {
      const label=(field,value)=>catalog?.state_fields?.[field]?.labels?.[value] || value;
      const required=unique(group.transitions.map(edge=>label(edge.state_field,edge.src))).join(' / ');
      throw new Error(`上一步完成后是“${label(end.field,end.value)}”，此动作需要“${required}”；请先加入姿态转换动作。`);
    }
    return {...copy(definition), steps: [...copy(definition.steps), step]};
  }
  function setTrigger(definition, event, where, catalog) {
    const manual=event?.manual || event?.startSource || ['manual','user.request'].includes(event?.id);
    // Event schema/source and transition legality are validated separately.
    // null explicitly means automatic continuation for an internal transition.
    const result = copy(definition);
    if(event)result.reusable=false;
    result.trigger = event ? {event_id: manual?'user.request':event.id, where:manual?{}:eventSelection(event,where || eventDefaults(event))} : null;
    if (event && !manual && !result.origins.includes('agent_autonomous')) result.origins.push('agent_autonomous');
    return result;
  }
  function parameterIssues(schema, params, fixed = {}, prefix = '') {
    const issues = [];
    const merged = {...fixed, ...params};
    if(navigationParameters(schema)){
      const variant=(schema.oneOf || []).find(option=>option.properties?.target_type?.const===merged.target_type);
      const needed=variant?.required || (merged.target_type==='coordinate'?['x','y','localization_session_id']
        :['visual','location'].includes(merged.target_type)?['target']:[]);
      for(const key of needed)if(merged[key]===undefined || merged[key]==='')issues.push(
        key==='localization_session_id'?'请先连接并等待定位后设置坐标。':`${prefix}${schema.properties[key]?.title || key}需要填写`);
      for(const key of Object.keys(merged))if(!parameterApplicable(schema,key,merged))
        issues.push(`${prefix}${schema.properties[key]?.title || key}不适用于当前目标类型`);
    }
    for(const [key,dependencies] of Object.entries(schema?.dependentRequired || {})) {
      if(merged[key]===undefined)continue;
      for(const dependency of dependencies)if(merged[dependency]===undefined)
        issues.push(`${prefix}${schema.properties?.[dependency]?.title || dependency}需要填写`);
    }
    const denied=schema?.not;
    if(denied && (denied.required || []).every(key=>merged[key]!==undefined)
      && Object.entries(denied.properties || {}).every(([key,spec])=>!Object.hasOwn(spec,'const') || merged[key]===spec.const))
      issues.push(`${prefix}颜色不能为全黑，请使用关灯动作`);
    for (const key of schema?.required || []) if (merged[key] === undefined || merged[key] === '') issues.push(schema.properties?.[key]?.readOnly
      ? '请先连接并等待定位后设置坐标。' : `${prefix}${schema.properties?.[key]?.title || key}需要填写`);
    for (const [key, value] of Object.entries(merged)) {
      const field = schema?.properties?.[key];
      if (!field) { if (schema?.additionalProperties === false) issues.push(`${prefix}${key}不是当前能力参数`); continue; }
      const label = field.title || key;
      if ((field.type === 'number' || field.type === 'integer') && (typeof value !== 'number' || !Number.isFinite(value)
          || field.type === 'integer' && !Number.isInteger(value))) issues.push(`${prefix}${label}需要有效数字`);
      else if (typeof value === 'number' && (field.minimum != null && value < field.minimum || field.maximum != null && value > field.maximum
          || field.exclusiveMinimum != null && value <= field.exclusiveMinimum
          || field.exclusiveMaximum != null && value >= field.exclusiveMaximum)) issues.push(`${prefix}${label}超出允许范围`);
      else if (field.type === 'string' && (typeof value !== 'string' || field.minLength != null && value.length < field.minLength || field.maxLength != null && value.length > field.maxLength
          || field.pattern && !new RegExp(field.pattern).test(value))) issues.push(`${prefix}${label}格式不正确`);
      else if (field.type === 'boolean' && typeof value !== 'boolean') issues.push(`${prefix}${label}需要选择是或否`);
      if (field.enum && !field.enum.includes(value)) issues.push(`${prefix}${label}需要选择有效选项`);
    }
    return unique(issues);
  }
  function definitionIssues(definition, catalog, records=null) {
    if(definition?.graph){
      const graph=definition.graph,nodes=graph.nodes || [],edges=graph.transitions || [],issues=[];
      const ids=new Set(nodes.map(node=>node.id));
      if(!ids.has(graph.entry))issues.push('请在状态菜单中设置行为起点。');
      for(const id of graph.entries || [])if(!ids.has(id))issues.push('起始状态已删除，请重新配置。');
      if((graph.terminals || []).includes(graph.entry))issues.push('行为起点不能同时作为结束节点。');
      if(!edges.length)issues.push('请连接行为的状态与动作。');
      if(ids.size!==nodes.length || new Set(edges.map(edge=>edge.id)).size!==edges.length)issues.push('行为节点或转换标识重复。');
      for(const node of nodes)if(!catalog?.state_fields?.[node.field]?.enum?.includes(node.value))issues.push('行为引用的设备状态已变化。');
      for(const id of graph.terminals || [])if(!ids.has(id))issues.push('行为结束节点已删除。');
      for(const edge of edges){
        const from=nodes.find(node=>node.id===edge.source),to=nodes.find(node=>node.id===edge.target);
        if(!from || !to){issues.push('请连接转换的输入与输出状态。');continue;}
        const nested=definitionFor(edge.steps || [],edge.trigger);
        if(edge.trigger?.event_id==='system.timer' && ![graph.entry,...(graph.entries || [])].includes(edge.source))issues.push('定时事件只能设置在起始状态的转换上。');
        if(edge.behavior){
          if(edge.steps?.length)issues.push('同一转换只能选择直接动作或引用行为。');
          if(!edge.behavior.teaching_id)issues.push('请选择要执行的已有行为。');
          if(!['return','finish'].includes(edge.behavior.completion))issues.push('请选择子行为完成后的继续方式。');
          if(Array.isArray(records)){
            const record=records.find(record=>record.teaching_id===edge.behavior.teaching_id);
            if(!record || record.desired_status!=='enabled')issues.push('引用行为已不可用，请重新选择。');
            else if(!callableBetween(record,from,to,catalog))issues.push('引用行为的入口或完成状态与当前转换不一致。');
          }
        }else issues.push(...definitionIssues(nested,catalog));
        const first=stepEdges(nested.steps[0],catalog),end=stepEnd(nested.steps[nested.steps.length-1],catalog);
        if(!edge.behavior && !first.some(row=>row.state_field===from.field && row.src===from.value))issues.push('动作不能从转换的输入状态执行。');
        if(!edge.behavior && end && (end.field!==to.field || end.value!==to.value))issues.push('动作完成状态与转换的输出状态不一致。');
        if((graph.terminals || []).includes(edge.source))issues.push('结束节点不能再连接后续转换。');
      }
      const decisionKeys=new Set();
      for(const decision of graph.decisions || []){
        const key=decisionKey(decision.source,decision.trigger);
        if(decisionKeys.has(key))issues.push('同一流程位置与触发时机只能设置一种响应决策。');decisionKeys.add(key);
        const branches=edges.filter(edge=>decisionKey(edge.source,edge.trigger)===key);
        if(!branches.length)issues.push('决策对应的转换已删除，请移除决策或重新连接。');
        if(decision.mode==='fixed' && branches.length!==1)issues.push('固定响应只能配置一个候选响应。');
        if(!['fixed','conditions','agent'].includes(decision.mode))issues.push('请选择有效的决策方式。');
        if(decision.mode!=='agent' && (decision.instructions?.trim() || branches.some(edge=>edge.situation?.trim())))issues.push('决策偏好与适用情境仅用于智能决定。');
      }
      const reached=new Set([graph.entry,...(graph.entries || [])].filter(id=>ids.has(id)));
      for(let count=0;count<nodes.length;count++)for(const edge of edges)if(reached.has(edge.source))reached.add(edge.target);
      if(nodes.some(node=>!reached.has(node.id)))issues.push('还有无法从起点到达的状态。');
      const visiting=new Set(),visited=new Set();
      const autoCycle=id=>{if(visiting.has(id))return true;if(visited.has(id))return false;visiting.add(id);
        for(const edge of edges.filter(row=>row.source===id && !row.trigger && row.completion!=='finish' && row.behavior?.completion!=='finish'))if(autoCycle(edge.target))return true;
        visiting.delete(id);visited.add(id);return false;};
      if(nodes.some(node=>autoCycle(node.id)))issues.push('循环中至少需要一个等待事件，不能无限自动执行。');
      return unique(issues);
    }
    if (!definition?.steps?.length) return ['请添加要执行的动作。'];
    const issues = [], known = {};
    if (definition.steps.length > 12) issues.push('一条行为最多包含 12 个步骤。');
    for (const [index, step] of definition.steps.entries()) {
      const edges = stepEdges(step, catalog);
      if (!edges.length || edges.length !== step.transition_ids.length || edges.some(edge => !edge.trainable)) {
        issues.push(`第 ${index + 1} 步的能力已变化，请重新选择。`); continue;
      }
      const first = edges[0];
      const parameters=step.defaults || {},properties=first.params_schema?.properties || {};
      if(properties.direction && properties.distance_m && properties.angle_deg) {
        const turning=String(parameters.direction || '').startsWith('turn_');
        if(parameters[turning?'angle_deg':'distance_m']==null)issues.push(`第 ${index+1} 步：请填写${turning?'转向角度':'移动距离'}。`);
        if(parameters[turning?'distance_m':'angle_deg']!=null)issues.push(`第 ${index+1} 步：平移距离与转向角度不能同时填写。`);
      }
      if (known[first.state_field] && !edges.some(edge => edge.src === known[first.state_field]) && step.goal_state !== known[first.state_field]) issues.push(`第 ${index + 1} 步无法从上一步的结束状态接续。`);
      for (const edge of edges) issues.push(...parameterIssues(edge.params_schema, step.defaults || {}, edge.selector_params || {}, `第 ${index + 1} 步：`));
      known[first.state_field] = endState(first);
    }
    if (definition.trigger) {
      const event = definition.trigger.event_id==='user.request'?{id:'user.request',fields:{}}
        :(catalog?.events || []).find(item => item.id === definition.trigger.event_id);
      if (!event) issues.push('触发事件已变化，请重新选择。');
      else {
        const declaredSchema = event.params_schema || {properties: Object.fromEntries(Object.entries(event.fields || {}).map(([key, type]) => [key, {type}])), required: Object.keys(event.fields || {})};
        const projected=eventSpec({...event,schema:declaredSchema,sources:catalog?.event_sources || [],colorMatching:catalog?.color_matching},definition.trigger.where);
        issues.push(...parameterIssues(projected.schema,eventValues(event,definition.trigger.where || {}),{},'事件：'));
      }
    }
    return unique(issues);
  }
  function decisionKey(source,trigger) {
    const ordered=value=>Array.isArray(value)?value.map(ordered):value && typeof value==='object'
      ?Object.fromEntries(Object.keys(value).sort().map(key=>[key,ordered(value[key])])):value;
    return `${source}:${JSON.stringify(ordered(trigger || null))}`;
  }
  function responseDecision(board,item) {
    const edge=typeof item==='string'?(board.edges || []).find(edge=>edge.id===item):item;
    const source=edge?.source,trigger=edge?.definition?.trigger || null,key=decisionKey(source,trigger);
    const branches=(board.edges || []).filter(edge=>edge.definition && !edge.readOnly
      && decisionKey(edge.source,edge.definition.trigger)===key);
    const explicit=(board.decisions || board.behaviorDefinition?.graph?.decisions || [])
      .find(decision=>decisionKey(decision.source,decision.trigger)===key);
    return {key,source,trigger:copy(trigger),mode:explicit?.mode || (branches.length>1?'conditions':'fixed'),
      instructions:explicit?.instructions || '',branches,explicit:!!explicit};
  }
  function setResponseDecision(board,item,change,{fixedEdgeId}={}) {
    const current=responseDecision(board,item),mode=change.mode || current.mode;
    if(!['fixed','conditions','agent'].includes(mode))throw new Error('请选择有效的响应决策方式。');
    if(mode==='fixed' && current.branches.length>1 && !current.branches.some(edge=>edge.id===fixedEdgeId)){
      const error=new Error('请选择固定执行的响应。');error.code='response_choice_required';throw error;
    }
    const next=copy(board),cache=next.responseDecisionDrafts ||= {};
    if(mode!=='fixed' && cache[current.key]){
      const saved=cache[current.key];
      for(const edge of saved.edges)if(!next.edges.some(row=>row.id===edge.id))next.edges.push(copy(edge));
      for(const node of saved.nodes)if(!next.nodes.some(row=>row.id===node.id))next.nodes.push(copy(node));
      next.decisions ||= copy(next.behaviorDefinition?.graph?.decisions || []);
      for(const decision of saved.decisions)if(!next.decisions.some(row=>decisionKey(row.source,row.trigger)===decisionKey(decision.source,decision.trigger)))next.decisions.push(copy(decision));
      next.terminals=unique([...(next.terminals || []),...saved.terminals]);
      delete cache[current.key];
    }
    if(mode==='fixed' && current.branches.length>1){
      const reachable=edges=>{
        const found=new Set([next.entry,...(next.entries || [])].filter(Boolean));
        for(let count=0;count<(next.nodes || []).length;count++)for(const edge of edges)
          if(found.has(edge.source))found.add(edge.completionTarget || edge.target);
        return found;
      };
      const before=reachable(next.edges),inactive=new Set(current.branches.filter(edge=>edge.id!==fixedEdgeId).map(edge=>edge.id));
      const active=next.edges.filter(edge=>!inactive.has(edge.id)),after=reachable(active);
      const detached=new Set([...before].filter(id=>!after.has(id)));
      const removed=next.edges.filter(edge=>inactive.has(edge.id) || detached.has(edge.source));
      cache[current.key]={edges:copy(removed),nodes:copy((next.nodes || []).filter(node=>detached.has(node.id))),
        terminals:(next.terminals || []).filter(id=>detached.has(id)),
        decisions:copy((next.decisions || next.behaviorDefinition?.graph?.decisions || []).filter(decision=>detached.has(decision.source)))};
      const removedIds=new Set(removed.map(edge=>edge.id));
      next.edges=next.edges.filter(edge=>!removedIds.has(edge.id));
      next.nodes=(next.nodes || []).filter(node=>!detached.has(node.id));
      next.terminals=(next.terminals || []).filter(id=>!detached.has(id));
      next.decisions=(next.decisions || next.behaviorDefinition?.graph?.decisions || []).filter(decision=>!detached.has(decision.source));
    }
    const decisions=next.decisions || next.behaviorDefinition?.graph?.decisions || [];
    const existing=decisions.find(decision=>decisionKey(decision.source,decision.trigger)===current.key);
    next.decisions=decisions.filter(decision=>decisionKey(decision.source,decision.trigger)!==current.key);
    next.decisions.push({source:current.source,trigger:copy(current.trigger),mode,
      instructions:current.instructions,...copy(existing || {}),...copy(change),mode});
    return next;
  }
  function runFactsFor(identity,facts=[],epoch=null) {
    if(!identity?.teaching_id || !identity.revision)return [];
    return facts.flatMap(fact=>{
      if(epoch && fact.device_epoch && fact.device_epoch!==epoch)return [];
      const result=fact.public_result || {};
      const frame=(result.behavior_path || []).find(frame=>frame.teaching_id===identity.teaching_id && frame.revision===identity.revision);
      const direct=(result.teaching_id || fact.teaching_id)===identity.teaching_id
        && (result.revision || fact.revision || fact.version || fact.training_revision)===identity.revision;
      if(!frame && !direct)return [];
      return [{...fact,flow_node_id:frame?frame.node_id:result.node_id,
        flow_transition_id:frame?frame.transition_id:fact.training_transition_id,
        flow_run_id:fact.training_graph_run_id || result.training_graph_run_id}];
    });
  }
  function nodeIsCurrent(card,node,state={},context={}) {
    const machine=card?.state_machine,region=getRegions(card).find(region=>region.state_field===node.field);
    return !context.offline && !context.stale && (!machine?.connection_field || state[machine.connection_field]!==false)
      && (region?.id!==machine?.primary_region || !machine?.freshness_field || state[machine.freshness_field]!==false)
      && state[node.field]!=null && state[node.field]===node.value;
  }
  // Runtime decoration only. Match exact run/step/version identities; a call
  // cannot reopen a step whose receipt has already arrived.
  function boardRuntime(graph,facts=[],state={},context={}) {
    const edges=graph.edges || graph.transitions || [],running=new Set(),requested=new Set();
    let controlEdgeId=null;
    const valid=facts.filter(fact=>(!state.epoch || !fact.device_epoch || fact.device_epoch===state.epoch)
      && (!context.unitId || !(fact.target_unit_id || fact.agent_id || fact.unit_id)
        || (fact.target_unit_id || fact.agent_id || fact.unit_id)===context.unitId));
    const runOf=fact=>fact.flow_run_id || fact.training_graph_run_id || fact.run_id;
    const latestRun=rows=>[...new Set(rows.map(runOf).filter(Boolean))].at(-1);
    const latest=rows=>rows.reduce((previous,fact)=>{
      if(!previous)return fact;
      const timed=Number.isFinite(fact.ts) && Number.isFinite(previous.ts)?fact.ts-previous.ts:0;
      const order=timed || (Number.isFinite(fact.sequence) && Number.isFinite(previous.sequence)?fact.sequence-previous.sequence:1);
      return order>0 || order===0 && fact.fact_kind==='result'?fact:previous;
    },null);
    const currentStep=rows=>{
      const closed=new Set(rows.filter(fact=>fact.fact_kind==='result' && fact.step_id)
        .map(fact=>`${fact.run_id}:${fact.step_id}`));
      return latest(rows.filter(fact=>['call','result'].includes(fact.fact_kind)
        && !(fact.fact_kind==='call' && closed.has(`${fact.run_id}:${fact.step_id}`))));
    };
    const inFlight=fact=>fact?.fact_kind==='call' && !!fact.run_id && !!fact.step_id
      && (fact.status?fact.status==='executing':fact.stage==='executing')
      && (!fact.result_kind || ['action','training'].includes(fact.result_kind))
      && !fact.dispatch_only && !fact.public_result?.dispatch_only && !fact.public_result?.skipped;
    const finishes=(fact,identity)=>fact.teaching_id===identity?.teaching_id
      && (fact.revision || fact.version || fact.training_revision)===identity?.revision
      && (fact.public_result?.behavior_graph_finished===true
        || fact.public_result?.training_run_finished===true && !fact.public_result?.behavior_graph_waiting);
    let nodeId=null;
    if(graph.behaviorGraph){
      const rows=runFactsFor(graph.behaviorIdentity,valid,state.epoch),run=graph.runtime_graph_run_id || latestRun(rows);
      const current=run?rows.filter(fact=>runOf(fact)===run):[],step=currentStep(current);
      const finished=current.some(fact=>finishes(fact,graph.behaviorIdentity));
      const position=latest(current.filter(fact=>fact.flow_node_id || fact.flow_transition_id));
      const edge=edges.find(edge=>edge.id===position?.flow_transition_id);
      nodeId=position?.flow_node_id || (position?.fact_kind==='result' && ['ok','accepted'].includes(position.public_result?.result || position.status)
        ?edge?.completionTarget || edge?.target:edge?.source) || null;
      if(!finished && inFlight(step) && edges.some(edge=>edge.id===step.flow_transition_id))running.add(step.flow_transition_id);
    }else{
      for(const edge of edges){
        if(edge.readOnly || edge.observation || edge.structural)continue;
        const identity=edge.base_record || (edge.teaching_id?edge:null);
        const rows=identity?runFactsFor(identity,valid,state.epoch):valid;
        const ids=new Set([edge.base_source_transition_id,...(edge.alternatives || []).map(choice=>choice.controlTransition?.id),
          ...allSteps(edge.definition || {}).flatMap(step=>step.transition_ids || [])].filter(Boolean));
        const matching=rows.filter(fact=>identity || ids.has(fact.transition_id)),run=latestRun(matching);
        const current=matching.filter(fact=>runOf(fact)===run);
        if(!current.some(fact=>finishes(fact,identity)) && inFlight(currentStep(current)))running.add(edge.id);
      }
      const pending=state[context.machine?.execution_field];
      if(pending?.request_id){
        const candidates=edges.filter(edge=>!edge.readOnly && !edge.observation && !edge.structural && (edge.alternatives || []).some(choice=>{
          const transition=choice.controlTransition;
          return transition?.action===pending.command && transition.src===pending.source_state;
        }));
        if(candidates.length===1){
          if(pending.phase==='executing')running.add(candidates[0].id);
          else if(['timeout','cancelled_unconfirmed','stop_requested_unconfirmed'].includes(pending.phase))running.delete(candidates[0].id);
        }
      }
      if(context.velocity?.phase==='running' && state.velocity_requested===true){
        const edge=edges.find(edge=>(edge.alternatives || []).some(choice=>choice.controlTransition?.id===context.velocity.transitionId));
        if(edge)running.add(edge.id);
      }
      const control=context.controlReceipt;
      if(control && control.unitId===context.unitId && control.capabilityHash===context.capabilityHash && control.transitionId){
        const candidates=edges.filter(edge=>!edge.readOnly && !edge.observation && !edge.structural
          && (edge.base_source_transition_id===control.transitionId
            || (edge.alternatives || []).some(choice=>choice.controlTransition?.id===control.transitionId)));
        if(candidates.length===1){
          controlEdgeId=candidates[0].id;
          if(!control.final && ['requesting','accepted','executing'].includes(control.status))requested.add(controlEdgeId);
          if(!control.final && control.taskId && control.status==='executing')running.add(controlEdgeId);
        }
      }
    }
    if(context.offline || context.stale || context.machine?.connection_field && state[context.machine.connection_field]===false
      || context.machine?.freshness_field && state[context.machine.freshness_field]===false){
      running.clear();requested.clear();controlEdgeId=null;
    }
    if(graph.behaviorGraph && graph.dirty){running.clear();nodeId=null;}
    return {running,requested,controlEdgeId,nodeId};
  }
  function callableEndpoints(record,catalog) {
    if(!record?.definition)return null;
    const definition=record.definition;
    if(definition.graph){
      const graph=definition.graph,entry=graph.nodes.find(node=>node.id===graph.entry);
      const reached=new Set([graph.entry]);
      for(let count=0;count<graph.nodes.length;count++)for(const edge of graph.transitions)if(reached.has(edge.source))reached.add(edge.target);
      const ids=new Set([...(graph.terminals || []),...graph.transitions.filter(edge=>edge.completion==='finish').map(edge=>edge.target)]);
      const ends=graph.nodes.filter(node=>ids.has(node.id) && reached.has(node.id));
      return entry && ends.length?{sources:[{field:entry.field,value:entry.value}],ends:ends.map(({field,value})=>({field,value}))}:null;
    }
    const first=stepEdges(definition.steps?.[0],catalog),last=stepEdges(definition.steps?.[definition.steps.length-1],catalog);
    return first.length && last.length?{sources:first.map(edge=>({field:edge.state_field,value:edge.src})),
      ends:last.map(edge=>({field:edge.state_field,value:endState(edge)}))}:null;
  }
  function callableBetween(record,source,target,catalog) {
    const endpoints=callableEndpoints(record,catalog);
    return !!(source && target && endpoints?.sources.some(node=>node.field===source.field && node.value===source.value)
      && endpoints.ends.every(node=>node.field===target.field && node.value===target.value));
  }
  function stepGroup(card, catalog, step) {
    const edge = stepEdges(step, catalog)[0];
    if (!edge) return null;
    const items = capabilities(card, catalog);
    return [...items.actions, ...items.skills].flatMap(item => item.variants || [item])
      .find(item => item.transitions.some(row => row.id === edge.id));
  }
  function replaceStep(definition, index, group, params, catalog) {
    const result = copy(definition);
    const previous = index ? stepEnd(result.steps[index - 1], catalog) : null;
    const step = compatibleStep(group, previous, params);
    if (!step) throw new Error('这个动作无法接续前一步。');
    // Selecting a different action is an explicit structural edit. Old guards
    // remain user constraints; an old explicit posture goal must not migrate.
    step.conditions = copy(result.steps[index].conditions || []);
    result.steps[index] = step;
    return result;
  }
  function edgePayload(edge, catalog) {
    if(edge?.readOnly || edge?.observation)return {definition:null,name:edge.name,dirty:false,complete:false,
      readOnly:true,issues:['这是设备真实反馈，只用于展示状态变化。']};
    const issues = definitionIssues(edge?.definition, catalog);
    return {definition: copy(edge?.definition), name: edge?.name || '新的行为',
      ...(Object.hasOwn(edge || {},'response_trigger')?{response_trigger:copy(edge.response_trigger)}:{}),
      ...(edge?.response_policy?{response_policy:copy(edge.response_policy)}:{}),
      teaching_id: edge?.teaching_id, revision: edge?.revision,
      expected_revision: edge?.expected_revision ?? edge?.revision ?? 0,
      proposal_id: edge?.proposal_id, supersedes_proposal_id: edge?.proposal_id,
      transition_id: edge?.definition?.steps?.[0]?.transition_ids?.[0],
      dirty: !!edge?.dirty, complete: !issues.length, issues};
  }
  const api = {copy, unique, scalar, transition, endState, stateKey, stateSpec, primaryRegion, states,
    isPhaseNode,admissionState,restoreLayout,stepExecution,executionOnlyNodes,connectionReason,
    capabilities, capabilityLabel, schemaDefaults, navigationParameters, parameterApplicable, parameterValues, stepFor, stepEdges, stepEnd, eventDefaults, eventSelection, eventGroups, eventOptions, eventSpec, eventValues, updateEventParams, executionEventLabel, definitionFor,reusableDefinition,authorDefinition,graphDefinition,allSteps,
    optionsBetween, nodeFor, controlStates, baseGraph, baseControlChoice, graphFromRecord, recordIdentity, compatibleStep, appendStep, setTrigger,decisionKey,responseDecision,setResponseDecision,runFactsFor,nodeIsCurrent,boardRuntime,callableEndpoints,callableBetween,
    parameterIssues, definitionIssues, actionCount, actionSchema, stepGroup, replaceStep, edgePayload};
  root.BehaviorDraft = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
