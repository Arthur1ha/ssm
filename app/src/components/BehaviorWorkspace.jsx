/* Editing a definition patches its own relationship. Its neighbours are the
 * current board context, never additional definitions to submit or execute. */
function behaviorBoardUpdateDefinition(graph,id,definition,{B,card,catalog,uid}) {
  // Card-derived controls are a protected projection; only a behavior owns editable definitions.
  if(graph.kind==='base')return graph;
  const original=graph.edges.find(item=>item.id===id);if(!original || original.readOnly)return graph;
  const signature=value=>JSON.stringify((value?.steps || []).map(step=>[step.transition_ids,step.goal_state]));
  const structural=signature(original.definition)!==signature(definition);
  const nodes=[...graph.nodes],oldPath=[original.source,...(original.via || []),original.target]
    .map(nodeId=>nodes.find(node=>node.id===nodeId)).filter(Boolean);
  const firstSpec=B.stepEdges(definition.steps?.[0],catalog)[0];
  const source=original.sources?nodes.find(node=>node.field===firstSpec?.state_field && node.value===firstSpec?.src)
    :nodes.find(node=>node.id===original.source);
  const findState=(state,near)=>{
    if(!state)return null;
    let node=oldPath.find(row=>row.field===state.field && row.value===state.value)
      || nodes.find(row=>row.field===state.field && row.value===state.value);
    if(!node){node=B.nodeFor(card,catalog,state.field,state.value,uid('state'),(near?.x || 120)+280,near?.y || 230);
      node.editorOwner=id;nodes.push(node);}
    return node;
  };
  let target=original.target,via=original.via || [],completionTarget=original.completionTarget;
  if(structural && source && graph.behaviorGraph){
    const end=B.stepEnd(definition.steps[definition.steps.length-1],catalog);
    const existing=nodes.find(node=>node.id===original.target);
    if(existing && end && (existing.field!==end.field || existing.value!==end.value)){
      target=findState(end,source)?.id || original.target;
    }
    via=[];completionTarget=target;
  }else if(structural && source){
    const path=[source];
    for(const step of definition.steps){const node=findState(B.stepEnd(step,catalog),path[path.length-1]);
      if(node && node.id!==path[path.length-1].id)path.push(node);}
    target=path[path.length-1].id;via=path.slice(1,-1).map(node=>node.id);completionTarget=target;
  }else if(graph.kind==='base' && definition.steps.length){
    // A finite movement edge displays its running state; the teaching still
    // completes only after the executor confirms its stable completion state.
    completionTarget=findState(B.stepEnd(definition.steps[definition.steps.length-1],catalog),source)?.id || target;
  }
  const edited={...original,source:source?.id || original.source,sources:undefined,definition:B.copy(definition),target,via,completionTarget,
    editing:true,dirty:true,base:false,
    ...(graph.kind==='base' && !original.editing?{controlOriginal:B.copy(original)}:{})};
  const edges=graph.edges.map(item=>item.id===id?edited:item);
  const used=new Set(edges.flatMap(item=>[item.source,item.target,item.completionTarget,...(item.via || [])]));
  return {...graph,nodes:nodes.filter(node=>node.editorOwner!==id || used.has(node.id)),edges,
    kind:graph.kind==='base'?'base':'draft',dirty:true};
}

/* One behavior editor shared by robot and lamp. Only a transition's triangle
 * calls onExecute; all other gestures edit a draft or the camera. */
function BehaviorWorkspace({card,catalog,record,proposal,liveState,runFacts = [],canEdit = false,busy = false,
  onSave,onExecute,onSelection,onDraftChange,workspaceRequest,boardNavigation,onDirtyChange,onControl,velocityControl,controlContext={},composition=null,instanceId,active=true,behaviorRecords=[],onOpenBehavior,workboardRoot=false}) {
  const {useState,useEffect,useLayoutEffect,useMemo,useRef,useCallback} = React;
  const generatedId=React.useId();
  const [compact,setCompact]=useState(()=>window.innerWidth<=700);
  useEffect(()=>{
    const sync=()=>setCompact(window.innerWidth<=700);window.addEventListener('resize',sync);
    return()=>window.removeEventListener('resize',sync);
  },[]);
  const B = BehaviorDraft,viewId=instanceId || `${card?.unit_id}-${generatedId.replace(/[^a-zA-Z0-9_-]/g,'')}`;
  const NODE_WIDTH=120,NODE_HEIGHT=56;
  // A composition is a presentation layer sharing this canvas and camera.
  // Its events, choices and behavior references never enter the physical graph.
  const showBehavior=composition?.showBehavior!==false;
  const capabilities = useMemo(() => B.capabilities(card,catalog), [card,catalog]);
  const [graph,setGraph] = useState(() => B.baseGraph(card,catalog));
  const graphRef = useRef(graph);graphRef.current=graph;
  const [selected,setSelected] = useState(null);
  const [expandedEdge,setExpandedEdge] = useState(null);
  const [conditionEditor,setConditionEditor] = useState(null);
  useEffect(()=>setConditionEditor(null),[expandedEdge]);
  const [selectedNode,setSelectedNode] = useState(null);
  useEffect(()=>{if(selected!==null)setSelectedNode(null);else setExpandedEdge(null);},[selected]);
  useEffect(()=>{
    if(selectedNode && !graph.nodes.some(node=>node.id===selectedNode))setSelectedNode(null);
  },[graph.nodes,selectedNode]);
  const [tab,setTab] = useState('actions');
  const [collapsed,setCollapsed] = useState(()=>!!composition && window.innerWidth<=700);
  useEffect(()=>{if(composition && compact)setCollapsed(true);},[compact]);
  const [shelfValues,setShelfValues] = useState({});
  const [armed,setArmed] = useState(null);
  const [connection,setConnection] = useState(null);
  const [menu,setMenu] = useState(null);
  const [notice,setNotice] = useState('');
  const [error,setError] = useState('');
  useEffect(()=>{
    if(!notice || connection || armed)return;
    const timer=setTimeout(()=>setNotice(''),1000);
    return ()=>clearTimeout(timer);
  },[notice,connection,armed]);
  const [submitting,setSubmitting] = useState(false);
  const [incoming,setIncoming] = useState(null);
  const [view,setView] = useState({x:0,y:0,scale:1});
  const [viewport,setViewport] = useState({width:900,height:360});
  const [sizes,setSizes] = useState({});
  const [dragPreview,setDragPreview] = useState(null);
  const undo = useRef([]), nodeDrag = useRef(null), eventDrag = useRef(null), pan = useRef(null), portDrag = useRef(null);
  const ignoreCardClick=useRef(false);
  const manualView = useRef(false), canvasRef = useRef(null), cardRefs = useRef(new Map()), focusLayerRef=useRef(null), focusContentRef=useRef(null);
  const [focusSize,setFocusSize]=useState({width:0,height:0});
  useLayoutEffect(()=>{
    const element=focusContentRef.current;if(!active || !showBehavior || !expandedEdge || !element)return;
    const measure=()=>setFocusSize(previous=>{
      const width=element.offsetWidth,height=element.offsetHeight;
      if(!width || !height)return previous;
      return previous.width===width && previous.height===height?previous:{width,height};
    });
    measure();
    if(typeof ResizeObserver==='undefined')return;
    const observer=new ResizeObserver(measure);observer.observe(element);return()=>observer.disconnect();
  },[expandedEdge,showBehavior,viewport.width,viewport.height,active]);
  useEffect(()=>{
    if(!active || !showBehavior || !expandedEdge)return;
    focusLayerRef.current?.focus({preventScroll:true});
    const closeOnEscape=event=>{
      if(event.key!=='Escape')return;
      if(event.target.closest?.('[data-behavior-color-panel]'))return;
      event.preventDefault();event.stopPropagation();setExpandedEdge(null);
      canvasRef.current?.focus({preventScroll:true});
    };
    window.addEventListener('keydown',closeOnEscape,true);
    return()=>window.removeEventListener('keydown',closeOnEscape,true);
  },[expandedEdge,showBehavior,active]);
  const lastExternal = useRef(''), catalogKey = useRef(''), idCounter = useRef(0),ignorePortClick=useRef(false);
  const handledRequest=useRef(null);
  const pendingSaveEdge=useRef(null);
  const layoutCache=useRef({cards:new Map(),routes:new Map(),suspendRouting:true});
  const layoutGeneration=useRef(0);
  const [layoutRequest,setLayoutRequest]=useState(null);
  const cancelAutoLayout=()=>{
    layoutGeneration.current++;layoutCache.current.suspendRouting=false;setLayoutRequest(null);
  };
  const stepMemory=useRef({steps:[],tokens:[],variants:new Map(),counter:0});
  const callbacks=useRef({onSave,onExecute,onSelection,onDraftChange});
  callbacks.current={onSave,onExecute,onSelection,onDraftChange};
  const selectionFor=(item,first)=>first || item?.teaching_id?{
    ...(first?{id:first,transition_id:first}:{}),
    ...(item?.teaching_id?{teaching_id:item.teaching_id}:{}),...(item?.proposal_id?{proposal_id:item.proposal_id}:{}),
  }:null;
  const edge = graph.edges.find(item=>item.id===selected) || null;
  const editingEdge=edge && (graph.kind!=='base' || edge.editing)?edge:null;
  const teachingEdit=graph.kind!=='base';
  const saveEdge=teachingEdit?graph.edges.find(item=>item.definition && !item.readOnly):null;
  const tabs = [{id:'states',label:'状态'},{id:'events',label:'事件'},{id:'actions',label:'动作'},{id:'skills',label:'技能'}];
  const uid = prefix => {
    let id;do{id=`${prefix}_${++idCounter.current}`;}
    while([...graphRef.current.nodes,...graphRef.current.edges,...graphRef.current.materials].some(item=>item.id===id));
    return id;
  };
  const cancelConnection=()=>{portDrag.current=null;setConnection(null);setDragPreview(null);setNotice('');setError('');};
  const endpointIssues=(item,nodes=graph.nodes)=>{
    if(!item?.source || !item?.target)return ['请连接事件的输入与输出。'];
    const source=B.admissionState(nodes.find(node=>node.id===item.source)),target=B.admissionState(nodes.find(node=>node.id===(item.completionTarget || item.target)));
    if(!source || !target)return ['事件连接的状态已删除。'];
    if(!item.definition?.steps?.length)return [];
    const first=B.stepEdges(item.definition.steps[0],catalog),end=B.stepEnd(item.definition.steps[item.definition.steps.length-1],catalog);
    const issues=[];
    if(!first.some(row=>row.state_field===source.field && row.src===source.value))issues.push('动作不能从事件的输入状态执行。');
    if(end && (end.field!==target.field || end.value!==target.value))issues.push('动作完成状态与事件的输出状态不一致。');
    return issues;
  };
  const graphIssues = item => {
    if(graph.kind==='base'){
      const connected=new Set([item?.source,item?.target,item?.completionTarget,...(item?.via || [])]);
      return graph.nodes.some(node=>node.loose && !connected.has(node.id))?['还有未连接的状态，请连接到这份教导或删除。']:[];
    }
    const issues=[];
    const connected=new Set(graph.edges.flatMap(row=>[row.source,row.target,row.completionTarget,...(row.via || [])]));
    if(graph.nodes.some(node=>!connected.has(node.id)))issues.push('还有未连接的状态，请连接到这份教导或删除。');
    return issues;
  };
  const issuesFor = item => item?.readOnly ? ['这是设备反馈，不能作为动作执行。'] : item?.behavior?['请启动完整行为，以保留子行为的返回位置和执行归属。'] : [
    ...(item?.awaitingEventSelection?['请选择要等待的事件。']:[]),
    ...B.definitionIssues(item?.response_trigger?{...item.definition,trigger:item.response_trigger}:item?.definition,catalog),
    ...endpointIssues(item),...(graph.behaviorGraph?[]:graphIssues(item))];
  const layoutFor = (item=graphRef.current.edges.find(row=>row.definition)) => {
    const current=graphRef.current;
    if(current.behaviorGraph){
      return {nodes:current.nodes.map(({id,field,value,x,y})=>({id,field,value,x,y})),
        edges:current.edges.filter(row=>row.definition && !row.readOnly).map(row=>{
          const placement=layoutCache.current.cards.get(row.id) || {};
          const result={id:row.id};
          for(const key of ['sourcePort','targetPort','sourceAnchor','targetAnchor','inputSide','outputSide','position']){
            const value=row[key] || (key==='position' && placement.x!=null?{x:placement.x,y:placement.y}:placement[key]);
            if(value)result[key]=B.copy(value);
          }
          return result;
        })};
    }
    if(!item?.definition?.steps?.length)return {nodes:[],edges:[]};
    const projection=B.graphFromRecord(card,catalog,{definition:item.definition,name:item.name,
      display_source:current.nodes.find(node=>node.id===item.source)});
    const oldPath=[item.source,...(item.via || []),item.target].map(id=>current.nodes.find(node=>node.id===id)).filter(Boolean),used=new Set();
    const nodes=projection.nodes.map(node=>{
      const previous=current.nodes.find(row=>row.id===node.id && row.field===node.field && row.value===node.value)
        || oldPath.find(row=>!used.has(row.id) && row.field===node.field && row.value===node.value);
      if(previous)used.add(previous.id);
      return {id:node.id,field:node.field,value:node.value,x:previous?.x ?? node.x,y:previous?.y ?? node.y};
    });
    const placement=layoutCache.current.cards.get(item.id);
    const sourcePort=item.sourcePort || placement?.sourcePort,targetPort=item.targetPort || placement?.targetPort;
    const inputSide=item.inputSide || placement?.inputSide,outputSide=item.outputSide || placement?.outputSide;
    const position=item.position || (placement?{x:placement.x,y:placement.y}:null);
    return {nodes,edges:[{id:'behavior_main',...(sourcePort?{sourcePort}:{}),
      ...(item.sourceAnchor?{sourceAnchor:B.copy(item.sourceAnchor)}:{}),
      ...(item.targetAnchor?{targetAnchor:B.copy(item.targetAnchor)}:{}),
      ...(targetPort?{targetPort}:{}),...(inputSide?{inputSide}:{}),...(outputSide?{outputSide}:{}),
      ...(position?{position:B.copy(position)}:{})}]};
  };
  const payloadFor = item => ({...B.edgePayload(item,catalog),workspace_kind:graphRef.current.kind,
    dirty:!!(graphRef.current.kind==='base'?item?.dirty:graphRef.current.dirty || item?.dirty),
    layout:layoutFor(item),complete:!issuesFor(item).length,issues:issuesFor(item)});
  const wholePayload=()=>{
    const current=graphRef.current,definition=B.graphDefinition(current),issues=B.definitionIssues(definition,catalog,behaviorRecords);
    if(current.edges.some(item=>item.awaitingEventSelection))issues.push('请选择要等待的事件。');
    return {...current.behaviorIdentity,name:current.name || '新的行为',definition,layout:layoutFor(),
      dirty:!!current.dirty,complete:!issues.length,issues};
  };
  const saveIssues=graph.behaviorGraph?wholePayload().issues:teachingEdit?graph.edges.filter(row=>row.definition && !row.readOnly).flatMap(issuesFor):saveEdge?issuesFor(saveEdge):[];
  if(teachingEdit && !workboardRoot && B.actionCount(graph.behaviorGraph?B.graphDefinition(graph):saveEdge?.definition,behaviorRecords)<2)
    saveIssues.push('单个动作请直接放在白板中；行为库用于多动作流程。');
  const selectedPayload = graph.behaviorGraph?wholePayload():saveEdge ? {...payloadFor(saveEdge),complete:!saveIssues.length,issues:saveIssues} : null;
  const source = proposal || record;
  const externalIdentity = source ? `${source.proposal_id || source.teaching_id || source.after?.teaching_id}:${source.revision || source.after?.revision || ''}:${source.confirmed}:${source.cancelled}:${source.superseded}:${source.expired}:${JSON.stringify([source.definition || source.after?.definition,source.response_trigger,source.response_policy])}` : '';

  const resetStepMemory=()=>{
    stepMemory.current={steps:[],tokens:[],variants:new Map(),counter:stepMemory.current.counter};
  };
  const memoryForDefinition=definition=>{
    const signatures=(definition?.steps || []).map(step=>JSON.stringify(step));
    const memory=stepMemory.current;
    if(JSON.stringify(memory.steps)!==JSON.stringify(signatures)){
      resetStepMemory();
      const fresh=stepMemory.current;
      fresh.steps=signatures;fresh.tokens=signatures.map(()=>++fresh.counter);
    }
    return stepMemory.current;
  };
  const reconcileStepMemory=(before,after,{stepMap,preserveStep}={})=>{
    const memory=memoryForDefinition(before),next=after.steps.map(step=>JSON.stringify(step)),tokens=next.map(()=>null),used=new Set();
    const assign=(index,oldIndex)=>{
      if(oldIndex<0 || oldIndex>=memory.tokens.length || used.has(oldIndex))return;
      tokens[index]=memory.tokens[oldIndex];used.add(oldIndex);
    };
    if(stepMap)stepMap.forEach((oldIndex,index)=>assign(index,oldIndex));
    else {
      if(Number.isInteger(preserveStep))assign(preserveStep,preserveStep);
      next.forEach((signature,index)=>{if(tokens[index]===null && memory.steps[index]===signature)assign(index,index);});
      next.forEach((signature,index)=>{if(tokens[index]===null){const oldIndex=memory.steps.findIndex((old,oldIndex)=>!used.has(oldIndex) && old===signature);if(oldIndex>=0)assign(index,oldIndex);}});
      after.steps.forEach((step,index)=>{
        if(tokens[index]!==null || used.has(index))return;
        const old=before?.steps?.[index];
        if(old && JSON.stringify(old.transition_ids)===JSON.stringify(step.transition_ids) && old.goal_state===step.goal_state)assign(index,index);
      });
    }
    tokens.forEach((token,index)=>{if(token===null)tokens[index]=++memory.counter;});
    const live=new Set(tokens);
    memory.variants=new Map([...memory.variants].filter(([token])=>live.has(token)));
    memory.steps=next;memory.tokens=tokens;
  };
  const snapshotGraph = () => {
    const snapshot=B.copy(graphRef.current);
    snapshot.edges.forEach(item=>{const placement=layoutCache.current.cards.get(item.id);if(!placement)return;
      item.position ||= {x:placement.x,y:placement.y};
      item.sourcePort ||= placement.sourcePort;item.targetPort ||= placement.targetPort;
      item.inputSide ||= placement.inputSide;item.outputSide ||= placement.outputSide;
    });
    return snapshot;
  };
  const remember = () => {undo.current=[...undo.current.slice(-39),snapshotGraph()];};
  const changeGraph = updater => {
    if (!canEdit || graphRef.current.kind==='base') return;
    cancelAutoLayout();manualView.current=true;
    remember();
    setGraph(previous => {
      const next=typeof updater==='function' ? updater(B.copy(previous)) : updater;
      if(next.reusable && !next.behaviorGraph)next.edges=next.edges.map(item=>item.definition?{...item,definition:B.reusableDefinition(item.definition)}:item);
      return {...next,dirty:true,kind:previous.kind==='base'?'base':'draft'};
    });
    setError('');setNotice('');
  };
  const loadSource = useCallback((next,{discard=false}={}) => {
    resetStepMemory();layoutCache.current={cards:new Map(),routes:new Map()};pendingSaveEdge.current=null;
    const loaded=B.graphFromRecord(card,catalog,next);
    // Saved automatic side hints can describe an earlier conversational graph.
    // Keep its positions and explicit perimeter attachments, then route afresh.
    if(loaded.kind!=='base')loaded.edges=loaded.edges.map(behaviorBoardReleasePorts);
    if(next)loaded.name=next.name || next.after?.name || '新的教导';
    const main=next ? loaded.edges.find(item=>item.definition):null;
    loaded.reusable=!!loaded.behaviorGraph || !!main?.definition?.reusable;
    const savedLayout=next?.layout || next?.after?.layout;
    const hasLayout=behaviorBoardHasLayout(loaded,savedLayout);
    layoutCache.current.suspendRouting=!hasLayout;
    setLayoutRequest(hasLayout ? null : {id:++layoutGeneration.current,markDirty:false});
    setGraph(loaded);setSelected(main?.id || null);setSelectedNode(null);setExpandedEdge(null);setConditionEditor(null);
    const first=main?.definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(selectionFor(main,first));
    setIncoming(null);setError(loaded.error || '');setNotice('');setArmed(null);setConnection(null);setDragPreview(null);portDrag.current=null;setMenu(null);
    undo.current=[];manualView.current=false;setSizes({});
  },[card,catalog]);
  useEffect(() => {
    const key=`${card?.unit_id || ''}:${catalog?.hash || ''}`;
    const initial=catalogKey.current!==key;
    if (initial) {
      const changingDevice=catalogKey.current.split(':')[0] !== (card?.unit_id || '');
      catalogKey.current=key;
      if (changingDevice) {setShelfValues({});lastExternal.current='';}
      if (changingDevice || !graphRef.current.dirty) loadSource(source);
      else setNotice('设备能力已更新，草案已保留，请检查后再确认。');
    }
    if (lastExternal.current===externalIdentity) return;
    lastExternal.current=externalIdentity;
    if(!initial && source){
      const identity=B.recordIdentity(source),definition=source.definition || source.after?.definition;
      const current=graphRef.current;
      if(current.behaviorGraph && definition?.graph){
        if(pendingSaveEdge.current?.saving)return;
        if(current.dirty){setIncoming(source);return;}
        loadSource(source);return;
      }
      const matching=current.edges.find(item=>item.editing && (
        identity.teaching_id && item.teaching_id===identity.teaching_id
        || identity.proposal_id && item.proposal_id===identity.proposal_id
        || item.id===pendingSaveEdge.current?.id && (pendingSaveEdge.current.proposal_id===identity.proposal_id
          || JSON.stringify(item.definition)===JSON.stringify(definition))));
      if(matching && definition){
        if(pendingSaveEdge.current?.saving)return;
        if(matching.dirty && matching.revision===identity.revision)return;
        if(source.board){setGraph(B.graphFromRecord(card,catalog,source));return;}
        const next=behaviorBoardUpdateDefinition(current,matching.id,definition,{B,card,catalog,uid});
        next.name=source.name || source.after?.name || next.name;
        next.edges=next.edges.map(item=>item.id===matching.id?{...item,...identity,definition:B.copy(definition),
          ...(Object.hasOwn(source,'response_trigger')?{response_trigger:B.copy(source.response_trigger),
            response_policy:source.response_policy || null,response_policy_pending_create:!!source.response_policy_pending_create}:{}),
          name:source.name || source.after?.name || item.name,dirty:false}:item);
        next.dirty=next.edges.some(item=>item.editing && item.dirty);
        setGraph(next);setIncoming(null);pendingSaveEdge.current=null;return;
      }
    }
    if (!initial && graphRef.current.dirty && source) setIncoming(source);
    else if (!initial) loadSource(source);
  },[card?.unit_id,catalog?.hash,externalIdentity,loadSource]);

  useEffect(() => {
    // Editing a base relationship supplies that relationship, never the other
    // independent controls on the base board, as the conversational draft.
    const draftEdge=graph.kind==='base' ? (editingEdge?.dirty ? editingEdge : null) : saveEdge;
    const payload=graph.behaviorGraph ? {...wholePayload(),workspace_kind:graph.kind}
      : draftEdge ? {...payloadFor(draftEdge),workspace_kind:graph.kind,
      complete:!issuesFor(draftEdge).length && !graph.materials.length,
      issues:[...issuesFor(draftEdge),...(graph.materials.length ? ['还有未连接的组件，请先连接或删除。'] : [])]}
      : graph.kind==='base' ? null
      : {definition:null,name:graph.name || '新的教导',dirty:!!graph.dirty,complete:false,issues:[]};
    callbacks.current.onDraftChange?.(payload && workboardRoot?{...payload,external_entries:graph.edges.filter(edge=>edge.external_trigger).map(edge=>({entry_node:edge.source,trigger:B.copy(edge.external_trigger)}))}:payload);
  },[graph,selected,catalog,sizes]);
  useEffect(()=>{
    // Keep chat scope in step with the board after deselection, deletion,
    // undo and saved identity changes. Opened records keep their edit scope
    // even while the user focuses a state or the canvas.
    const item=edge || saveEdge;
    const definition=item?.sources?B.baseControlChoice(item,liveState)?.definition:item?.definition;
    const first=definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(selectionFor(item,first));
  },[graph,selected,catalog,liveState]);
  useEffect(()=>{onDirtyChange?.(!!graph.dirty && graph.kind!=='base');},[graph.dirty,graph.kind,onDirtyChange]);
  useEffect(() => {
    const canvas=canvasRef.current;if (!canvas || typeof ResizeObserver==='undefined') return;
    const observer=new ResizeObserver(entries=>{
      const {width,height}=entries[0].contentRect;
      if(width<=0 || height<=0)return;
      setViewport({width:Math.max(width,1),height:Math.max(height,1)});
    });observer.observe(canvas);return()=>observer.disconnect();
  },[]);
  useEffect(() => {
    if (typeof ResizeObserver==='undefined') return;
    const observer=new ResizeObserver(entries=>setSizes(previous=>{
      let next=previous;
      for(const entry of entries) {
        const id=entry.target.dataset.behaviorEdge;
        const width=entry.target.offsetWidth,height=entry.target.offsetHeight;
        if(!id || width<=0 || height<=0 || previous[id]?.width===width && previous[id]?.height===height)continue;
        next={...next,[id]:{width,height}};
      }
      return next;
    }));cardRefs.current.forEach(element=>observer.observe(element));return()=>observer.disconnect();
  },[graph.edges,graph.nodes.length]);

  const statePortPoint=(node,side)=>({x:node.x+(side==='left'?-NODE_WIDTH/2:side==='right'?NODE_WIDTH/2:0),y:node.y+(side==='top'?-NODE_HEIGHT/2:side==='bottom'?NODE_HEIGHT/2:0)});
  // Layout is requested by navigation or the arrange button only. Measurements
  // settle before that one pass; telemetry, selection and editing never request it.
  useEffect(()=>{
    if(!layoutRequest)return;
    let cancelled=false;
    const timer=setTimeout(async()=>{
      const current=graphRef.current;
      try{
        const result=await behaviorBoardAutoLayout(current,sizes,NODE_WIDTH,NODE_HEIGHT);
        if(cancelled || layoutGeneration.current!==layoutRequest.id)return;
        // A drag or edit during an in-flight calculation owns the current graph.
        if(graphRef.current!==current){setLayoutRequest(null);return;}
        const next=result.graph;
        if(layoutRequest.markDirty){
          next.edges=next.edges.map(item=>({...item,dirty:item.editing?true:item.dirty}));
          next.dirty=next.kind==='base'?current.dirty || next.edges.some(item=>item.editing):true;
          if(next.kind!=='base')next.kind='draft';
        }
        layoutCache.current=result.cache;
        graphRef.current=next;manualView.current=false;setGraph(next);setLayoutRequest(null);
        if(layoutRequest.markDirty)setNotice('白板已整理，行为动作没有执行。');
      }catch(error){
        if(!cancelled && layoutGeneration.current===layoutRequest.id){
          setLayoutRequest(null);setError('白板整理失败，请点击“整理”重试。');
        }
      }
    },80);
    return()=>{cancelled=true;clearTimeout(timer);};
  },[layoutRequest,sizes]);
  const geometries=useMemo(()=>behaviorBoardLayout(graph,sizes,layoutCache.current,NODE_WIDTH,NODE_HEIGHT),
    [graph.nodes,graph.edges,graph.links,sizes]);
  const decisionGroups=useMemo(()=>{
    if(!graph.behaviorGraph)return [];
    return (graph.decisions || []).filter(decision=>decision.mode!=='fixed').map((decision,index)=>{
      const key=B.decisionKey(decision.source,decision.trigger),source=graph.nodes.find(node=>node.id===decision.source);
      const branches=graph.edges.filter(edge=>B.decisionKey(edge.source,edge.definition?.trigger)===key);
      if(!source || !branches.length)return null;
      const first=geometries.find(item=>item.id===branches[0].id),right=!first || first.x>=source.x;
      const siblings=(graph.decisions || []).filter(item=>item.source===decision.source && item.mode!=='fixed');
      const sibling=siblings.findIndex(item=>B.decisionKey(item.source,item.trigger)===key);
      const branchBoxes=branches.map(edge=>geometries.find(item=>item.id===edge.id)).filter(Boolean);
      const x=right?Math.min(source.x+145,Math.min(...branchBoxes.map(box=>box.x))-60)
        :Math.max(source.x-145,Math.max(...branchBoxes.map(box=>box.x+box.width))+60);
      const y=source.y+(sibling-(siblings.length-1)/2)*100;
      const trigger=decision.trigger || branches[0].external_trigger;
      return {key,decision,source,branches,x,y,right,event:trigger?behaviorTransitionEventLabel(null,{trigger},catalog):'到达后选择'};
    }).filter(Boolean);
  },[graph.nodes,graph.edges,graph.decisions,graph.behaviorGraph,geometries,catalog]);
  const connectionGeometries=useMemo(()=>{
    const projected=geometries.map(item=>{
      const group=decisionGroups.find(group=>group.branches.some(edge=>edge.id===item.id));
      if(!group)return item;
      const x=group.x+(group.right?25:-25),y=group.y,tx=group.right?item.x:item.x+item.width,ty=item.y+item.height/2;
      const mid=(x+tx)/2;
      return {...item,paths:[`M ${x} ${y} C ${mid} ${y}, ${mid} ${ty}, ${tx} ${ty}`,...item.paths.slice(1)]};
    });
    return [...projected.filter(item=>item.id!==selected),...projected.filter(item=>item.id===selected)];
  },[geometries,selected,decisionGroups]);
  const graphBounds=useMemo(()=>{
    const boxes=[...graph.nodes.map(node=>({x:node.x-NODE_WIDTH/2-8,y:node.y-NODE_HEIGHT/2-8,width:NODE_WIDTH+16,height:NODE_HEIGHT+16})),...geometries,
      ...geometries.flatMap(item=>item.routePoints.map(point=>({x:point.x,y:point.y,width:0,height:0}))),
      ...graph.materials.map(material=>({x:material.x,y:material.y,width:300,height:65})),
      ...decisionGroups.map(group=>({x:group.x-35,y:group.y-35,width:70,height:70}))];
    if(!boxes.length)return{x:0,y:0,width:800,height:300};
    const left=Math.min(...boxes.map(box=>box.x))-18,top=Math.min(...boxes.map(box=>box.y))-18;
    return{x:left,y:top,width:Math.max(...boxes.map(box=>box.x+box.width))-left+18,
      height:Math.max(...boxes.map(box=>box.y+box.height))-top+18};
  },[graph.nodes,graph.materials,geometries,decisionGroups]);
  const compositionLayout=composition?.layout?.({graphBounds,view,viewport}) || {};
  const origin=compositionLayout.graphOrigin || composition?.graphOrigin;
  const graphOrigin={x:Number.isFinite(origin?.x)?origin.x:0,y:Number.isFinite(origin?.y)?origin.y:0};
  const compositionBounds=compositionLayout.bounds || composition?.bounds;
  const focusGeometry=geometries.find(item=>item.id===expandedEdge);
  const focusPosition=(()=>{
    if(!focusGeometry)return {};
    const width=focusSize.width || Math.min(420,viewport.width-24),height=focusSize.height || 100;
    const x=view.x+(focusGeometry.x+graphOrigin.x)*view.scale,
      y=view.y+(focusGeometry.y+graphOrigin.y)*view.scale;
    // Expand at the original label, clamping only when the canvas edge needs it.
    return {left:Math.max(12,Math.min(x,viewport.width-width-12)),
      top:Math.max(12,Math.min(y,viewport.height-height-12))};
  })();
  const bounds=useMemo(()=>{
    if(!composition)return graphBounds;
    const boxes=[];
    if(showBehavior)boxes.push({...graphBounds,x:graphBounds.x+graphOrigin.x,y:graphBounds.y+graphOrigin.y});
    const extra=compositionBounds;
    if(extra && ['x','y','width','height'].every(key=>Number.isFinite(extra[key])))boxes.push(extra);
    if(!boxes.length)return {x:0,y:0,width:800,height:300};
    const x=Math.min(...boxes.map(box=>box.x)),y=Math.min(...boxes.map(box=>box.y));
    return {x,y,width:Math.max(1,...boxes.map(box=>box.x+box.width-x)),
      height:Math.max(1,...boxes.map(box=>box.y+box.height-y))};
  },[graphBounds,showBehavior,graphOrigin.x,graphOrigin.y,compositionBounds?.x,compositionBounds?.y,
    compositionBounds?.width,compositionBounds?.height,!!composition]);
  const fit=useCallback(()=>{
    const scale=Math.min(1,viewport.width/bounds.width,viewport.height/bounds.height);
    setView({scale:Math.max(.04,scale),x:(viewport.width-bounds.width*scale)/2-bounds.x*scale,
      y:(viewport.height-bounds.height*scale)/2-bounds.y*scale});
  },[bounds,viewport]);
  const autoBounds=compositionLayout.focusBounds;
  useEffect(()=>{
    if(manualView.current)return;
    if(!composition || !autoBounds){fit();return;}
    const scale=Math.max(compact ? .8 : .72,Math.min(1,(viewport.width-32)/autoBounds.width,(viewport.height-32)/autoBounds.height));
    setView({scale,x:Math.max(16,(viewport.width-autoBounds.width*scale)/2)-autoBounds.x*scale,
      y:Math.max(16,(viewport.height-autoBounds.height*scale)/2)-autoBounds.y*scale});
  },[fit,autoBounds?.x,autoBounds?.y,autoBounds?.width,autoBounds?.height,compact]);
  const organize=()=>{
    remember();setError('');
    setLayoutRequest({id:++layoutGeneration.current,markDirty:canEdit});
  };
  const zoom = factor => {
    manualView.current=true;setView(previous=>{
      const scale=Math.max(.04,Math.min(2.5,previous.scale*factor)),ratio=scale/previous.scale;
      return {scale,x:viewport.width/2-(viewport.width/2-previous.x)*ratio,y:viewport.height/2-(viewport.height/2-previous.y)*ratio};
    });
  };
  const scenePoint=(clientX,clientY)=>{
    const rect=canvasRef.current.getBoundingClientRect();
    return {x:(clientX-rect.left-view.x)/view.scale,y:(clientY-rect.top-view.y)/view.scale};
  };
  const worldPoint=(clientX,clientY)=>{
    const point=scenePoint(clientX,clientY);
    return {x:point.x-graphOrigin.x,y:point.y-graphOrigin.y};
  };
  const selectEdge = (item,{expand=true}={}) => {
    // Focus editing keeps the background diagram and its camera unchanged.
    manualView.current=true;
    cancelConnection();
    setSelected(item.id);
    if(expand)setExpandedEdge(item.id);else if(expandedEdge!==item.id)setExpandedEdge(null);
    setSelectedNode(null);setMenu(null);setNotice('');
    const definition=item.sources?B.baseControlChoice(item,liveState)?.definition:item.definition;
    const first=definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(selectionFor(item,first));
  };
  const selectState=node=>{
    manualView.current=true;
    setSelected(null);setExpandedEdge(null);setSelectedNode(node.id);setMenu(null);setNotice('');
    callbacks.current.onSelection?.(null);
  };
  const updateEdge=(id,update)=>changeGraph(previous=>{
    const item=previous.edges.find(row=>row.id===id);if(!item)return previous;
    Object.assign(item,typeof update==='function' ? update(item) : update,{dirty:true,editing:true,base:false});return previous;
  });
  const decisionFor=item=>(graph.decisions || []).find(decision=>B.decisionKey(decision.source,decision.trigger)===B.decisionKey(item.source,item.definition?.trigger));
  const updateDecision=(item,change)=>changeGraph(previous=>{
    const trigger=B.copy(item.definition?.trigger || null),key=B.decisionKey(item.source,trigger);
    const existing=(previous.decisions || []).find(decision=>B.decisionKey(decision.source,decision.trigger)===key);
    const next=change.mode===''?null:{source:item.source,trigger,mode:'conditions',instructions:'',...existing,...change};
    previous.decisions=(previous.decisions || []).filter(decision=>B.decisionKey(decision.source,decision.trigger)!==key);
    if(next)previous.decisions.push(next);
    if(!next || next.mode!=='agent'){
      if(next)next.instructions='';
      previous.edges=previous.edges.map(edge=>B.decisionKey(edge.source,edge.definition?.trigger)===key?{...edge,situation:''}:edge);
    }
    return previous;
  });
  const addBranch=item=>{
    const current=graphRef.current;
    if(!canEdit || !current.behaviorGraph || current.kind==='base')return;
    const id=uid('edge');
    changeGraph(previous=>{
      previous.edges.push({id,source:item.source,target:item.target,via:[],
        definition:B.definitionFor([],item.definition?.trigger || null),
        external_trigger:B.copy(item.external_trigger || null),conditions:[],situation:'',
        completion:item.completion==='finish' || item.behavior?.completion==='finish'
          || current.terminals?.includes(item.completionTarget || item.target)?'finish':'continue',
        name:'新分支',editing:true,dirty:true,base:false});
      return previous;
    });
    setSelected(id);setExpandedEdge(id);setError('');
    setLayoutRequest({id:++layoutGeneration.current,markDirty:false});
  };
  const updateDefinition=(id,definition,memoryUpdate,fields={})=>{
    const current=graphRef.current,original=current.edges.find(row=>row.id===id);
    if(!canEdit || current.kind==='base' || !original || original.readOnly)return;
    if(current.reusable && !current.behaviorGraph)definition=B.reusableDefinition(definition);
    cancelAutoLayout();
    remember();
    reconcileStepMemory(original.definition,definition,memoryUpdate);
    const next=behaviorBoardUpdateDefinition(current,id,definition,{B,card,catalog,uid});
    next.edges=next.edges.map(item=>item.id===id?{...item,...fields}:item);
    setGraph(next);setSelected(id);setExpandedEdge(id);setError('');setNotice('');manualView.current=true;
    const first=definition.steps?.[0]?.transition_ids?.[0];callbacks.current.onSelection?.(selectionFor(original,first));
  };
  const updateTrigger=(item,event,where)=>{
    if(graphRef.current.behaviorGraph){
      if(workboardRoot && event?.id==='system.timer'){
        const trigger=B.setTrigger(item.definition,event,where,catalog).trigger;
        updateDefinition(item.id,{...B.copy(item.definition),trigger:null},undefined,{external_trigger:trigger,awaitingEventSelection:false});
        setGraph(previous=>({...previous,entries:previous.entry===item.source || previous.entries?.includes(item.source)?previous.entries || []:[...(previous.entries || []),item.source]}));return;
      }
      const originalKey=B.decisionKey(item.source,item.definition?.trigger),nextDefinition=B.setTrigger(item.definition,event,where,catalog);
      updateDefinition(item.id,nextDefinition,undefined,{awaitingEventSelection:false,external_trigger:null});
      setGraph(previous=>{
        if(previous.edges.some(edge=>edge.id!==item.id && B.decisionKey(edge.source,edge.definition?.trigger)===originalKey))return previous;
        return {...previous,decisions:(previous.decisions || []).map(decision=>B.decisionKey(decision.source,decision.trigger)===originalKey
          ?{...decision,trigger:B.copy(nextDefinition.trigger || null)}:decision)};
      });return;
    }
    const trigger=B.setTrigger(item.definition,event,where,catalog).trigger;
    updateDefinition(item.id,B.reusableDefinition(item.definition),undefined,{response_trigger:trigger});
  };
  const endNodeFor=(draft,field,value,near)=>{
    const existing=draft.nodes.find(node=>node.field===field && node.value===value);
    if(existing)return existing;
    const node=B.nodeFor(card,catalog,field,value,uid('state'),near.x+310,near.y);draft.nodes.push(node);return node;
  };
  const addActionToState=(material,node)=>{
    const current=graphRef.current;
    const existing=current.kind!=='base' ? current.edges.find(item=>item.id===selected && item.definition)
      : current.edges.find(item=>item.id===selected && item.editing);
    if(existing){updateDefinition(existing.id,B.appendStep(existing.definition,material,material.params,catalog));return;}
    const step=B.compatibleStep(material,B.admissionState(node),material.params);
    if(!step)throw new Error('这个状态不能执行所选动作，请选择兼容的状态。');
    if(current.behaviorGraph){
      remember();
      const id=uid('edge'),end=B.stepEnd(step,catalog),same=end.field===node.field && end.value===node.value;
      const target=same?node:B.nodeFor(card,catalog,end.field,end.value,uid('state'),node.x+280,node.y);
      setGraph({...current,nodes:same?current.nodes:[...current.nodes,target],edges:[...current.edges,{id,source:node.id,target:target.id,via:[],
        ...(same?{completion:'finish'}:{}),
        definition:B.definitionFor([step]),name:current.name || '新的行为',conditions:[],editing:true,base:false,dirty:true}],
        entry:current.entry || node.id,terminals:[...(current.terminals || []).filter(key=>key!==node.id),...(same?[]:[target.id])],dirty:true,kind:'draft'});
      setSelected(id);setExpandedEdge(id);manualView.current=true;return;
    }
    const related=current.kind==='base' && current.edges.find(item=>(item.sources || [item.source]).includes(node.id) && !item.editing
      && item.alternatives?.some(choice=>step.transition_ids.includes(choice.controlSpec?.id)));
    if(related){updateDefinition(related.id,B.definitionFor([step]));return;}
    remember();
    const id=uid('edge'),initial={...current,edges:[...current.edges,{id,source:node.id,target:node.id,via:[],
      definition:B.definitionFor([]),name:material.label,editing:true,base:false,dirty:true}]};
    const definition=current.reusable?B.reusableDefinition(B.definitionFor([step])):B.definitionFor([step]);
    setGraph(behaviorBoardUpdateDefinition(initial,id,definition,{B,card,catalog,uid}));
    setSelected(id);setError('');manualView.current=true;
  };
  const applyMaterial=(material,target,point)=>{
    if(!canEdit)return;
    try {
      if(graphRef.current.kind==='base' && ['state','event'].includes(material.kind))return;
      if(graphRef.current.behaviorGraph && !workboardRoot && material.kind==='event' && material.id==='system.timer')throw new Error('定时事件用于白板的外部启动入口，不能作为内部等待事件。');
      if(material.manualOnly || graphRef.current.kind==='base') {
        const current=graphRef.current;
        if(current.kind!=='base')throw new Error('这项能力仅用于基础状态机的手动控制。');
        const item=current.edges.find(row=>!row.editing && (!target?.edge || row.id===target.edge)
          && (!target?.node || row.source===target.node)
          && row.alternatives?.some(choice=>material.transitions.some(spec=>spec.id===choice.id)));
        const choice=item?.alternatives.find(choice=>material.transitions.some(spec=>spec.id===choice.id)
          && choice.controlSpec.src===liveState?.[choice.controlSpec.state_field])
          || item?.alternatives.find(choice=>material.transitions.some(spec=>spec.id===choice.id));
        if(!choice)throw new Error('请选择这项控制对应的状态或转换。');
        patchBaseControl(item,choice,{...choice.controlParams,...B.copy(material.params || {})});
        setExpandedEdge(item.id);
        setArmed(null);cancelConnection();return;
      }
      if(material.kind==='state') {
        changeGraph(previous=>{const id=uid('state');if(previous.behaviorGraph && !previous.nodes.length)previous.entry=id;
          previous.nodes.push({...B.copy(material),id,x:point.x,y:point.y,loose:true});return previous;});
      } else if(target?.edge) {
        let current=graphRef.current.edges.find(row=>row.id===target.edge);
        if(!current)return;
        if(current.sources) {
          const choice=B.baseControlChoice(current,liveState);
          if(!choice)throw new Error('等待设备同步当前状态。');
          current={...current,...choice,id:current.id};
        }
        if(current.readOnly)throw new Error('这是设备反馈，请选择可编排的动作转换。');
        if(current.controlTransition && !current.definition && material.kind==='event')throw new Error('这项控制不能添加触发事件，请先选择可编排动作。');
        let definition;
        if(material.kind==='event'){
          updateTrigger(current,material,material.params);
          if(material.material_id)setGraph(previous=>({...previous,materials:previous.materials.filter(row=>row.id!==material.material_id)}));
          setArmed(null);return;
        }
        else if(!current.definition?.steps?.length){
          const sourceNode=graphRef.current.nodes.find(node=>node.id===current.source);
          const step=B.compatibleStep(material,B.admissionState(sourceNode),material.params);
          if(!step)throw new Error('这个动作不能从事件的输入状态执行。');
          definition=current.definition?{...B.copy(current.definition),steps:[step]}:B.definitionFor([step]);
          if(definition.trigger)definition=B.setTrigger(definition,capabilities.events.find(event=>event.id===definition.trigger.event_id),definition.trigger.where,catalog);
        }else definition=B.appendStep(current.definition,material,material.params,catalog);
        updateDefinition(current.id,definition);
        if(material.material_id)setGraph(previous=>({...previous,materials:previous.materials.filter(row=>row.id!==material.material_id)}));
      } else if(target?.node && material.kind!=='event') {
        addActionToState(material,graphRef.current.nodes.find(row=>row.id===target.node));
      } else if(target?.material) {
        const loose=graphRef.current.materials.find(row=>row.id===target.material);
        if(!loose || (loose.kind==='event')===(material.kind==='event'))throw new Error('请把事件与动作组合，或放到兼容的状态、转换上。');
        const event=loose.kind==='event' ? loose : material,action=loose.kind==='event' ? material : loose;
        const first=action.transitions?.[0];
        if(!first)throw new Error('这个动作当前没有可用的状态转换。');
        changeGraph(previous=>{
          const source=endNodeFor(previous,first.state_field,first.src,{x:point.x-310,y:point.y+100});
          const id=uid('edge');
          const destination=endNodeFor(previous,first.state_field,B.endState(first),source),via=[];
          const trigger=event.manual?null:{event_id:event.id,where:B.copy(event.params || B.eventDefaults(event))};
          previous.edges.push({id,source:source.id,target:destination.id,via,name:action.label,base:false,dirty:true,editing:true,
            ...(previous.behaviorGraph?{}:{response_trigger:trigger}),
            definition:B.definitionFor([B.compatibleStep(action,null,action.params)],previous.behaviorGraph?trigger:null)});
          previous.materials=previous.materials.filter(row=>row.id!==loose.id && row.id!==material.material_id);
          setSelected(id);return previous;
        });
      } else if(material.kind==='event') {
        const existing=graphRef.current.kind!=='base' ? graphRef.current.edges.find(item=>item.id===selected && item.definition)
          : graphRef.current.edges.find(item=>item.id===selected && item.editing);
        if(existing){updateTrigger(existing,material,material.params);setArmed(null);return;}
        changeGraph(previous=>{
          const id=uid('edge'),trigger=material.manual?null:{event_id:material.id,where:B.copy(material.params || B.eventDefaults(material))};
          previous.edges.push({id,source:null,target:null,via:[],position:{x:point.x,y:point.y},
            name:material.label,base:false,editing:true,dirty:true,
            ...(previous.behaviorGraph?{}:{response_trigger:trigger}),definition:B.definitionFor([],previous.behaviorGraph?trigger:null)});
          if(material.material_id)previous.materials=previous.materials.filter(row=>row.id!==material.material_id);
          setSelected(id);return previous;
        });setNotice('事件已加入草案，请连接左右端口并嵌入动作。');
      } else {
        changeGraph(previous=>{
          if(material.material_id){const loose=previous.materials.find(row=>row.id===material.material_id);if(loose){loose.x=point.x;loose.y=point.y;}}
          else previous.materials.push({...B.copy(material),id:uid('material'),x:point.x,y:point.y});
          return previous;
        });
        setNotice('组件已放入草案，可拖到兼容的转换或状态上继续连接。');
      }
      setArmed(null);
    }catch(e){setError(e.message);}
  };
  const chooseMaterial=material=>{
    if(graphRef.current.kind==='base'){
      if(material.kind==='state'){
        const node=graphRef.current.nodes.find(row=>row.field===material.field && row.value===material.value);
        if(node)selectState(node);
      }else if(['action','skill'].includes(material.kind) && canEdit)applyMaterial(material);
      return;
    }
    if(!canEdit)return;
    if(material.manualOnly){applyMaterial(material);return;}
    cancelConnection();setArmed(material);
    setNotice(material.kind==='state' ? '点击白板放置状态。' : '点击兼容的转换、状态或白板空白处放置组件。');
  };
  const startMaterialDrag=(event,material)=>{
    if(!canEdit || graphRef.current.kind==='base'){event.preventDefault();return;}
    event.dataTransfer.setData('application/ssm-behavior',JSON.stringify(material));
    event.dataTransfer.effectAllowed='copyMove';setArmed(material);
  };
  const dropMaterial=event=>{
    event.preventDefault();event.stopPropagation();
    let material=armed;try{const data=event.dataTransfer.getData('application/ssm-behavior');if(data)material=JSON.parse(data);}catch{}
    if(!material)return;
    if(composition?.onMaterialDrop?.(material,scenePoint(event.clientX,event.clientY),event)===true){
      setArmed(null);cancelConnection();return;
    }
    if(!showBehavior){setError('请先展开一个行为，再编辑它的状态与动作。');return;}
    const edgeTarget=event.target.closest('[data-behavior-edge],[data-behavior-focus-edge]'),nodeTarget=event.target.closest('[data-behavior-node]'),looseTarget=event.target.closest('[data-behavior-material]');
    if(expandedEdge && !edgeTarget){setError('请将组件拖入展开的事件卡片。');return;}
    applyMaterial(material,{edge:edgeTarget?.dataset.behaviorFocusEdge || edgeTarget?.dataset.behaviorEdge,node:nodeTarget?.dataset.behaviorNode,material:looseTarget?.dataset.behaviorMaterial},worldPoint(event.clientX,event.clientY));
  };
  const connectPorts=(from,to)=>{
    cancelConnection();
    if(!from || !to)return;
    if(from.id===to.id && from.kind===to.kind && (from.kind==='state'
      ? JSON.stringify(from.anchor)===JSON.stringify(to.anchor) : from.role===to.role))return;
    const current=graphRef.current;
    if(!canEdit || current.kind==='base')return;
    const endpoints={sourcePort:from.side,targetPort:to.side,sourceAnchor:from.anchor,targetAnchor:to.anchor,manualEndpoints:true};
    const node=id=>current.nodes.find(item=>item.id===id);
    if(from.kind==='state' && to.kind==='state') {
      const source=node(from.id),target=node(to.id),structural=null;
      const options=B.optionsBetween(catalog,source,target,{base:current.kind==='base',states:current.nodes});
      const calls=current.behaviorGraph?behaviorRecords.filter(record=>record.teaching_id!==current.behaviorIdentity?.teaching_id
        && record.desired_status==='enabled' && record.definition?.reusable && B.callableBetween(record,source,target,catalog)):[];
      if(!structural && !options.length && !calls.length){setError('这两个状态之间没有可编排的合法转换或已有行为。');return;}
      if(current.kind==='base'){
        const spec=options[0];if(spec){
          const existing=current.edges.find(item=>(item.sources || [item.source]).includes(from.id) && item.target===to.id && !item.editing
            && item.alternatives?.some(choice=>choice.controlSpec?.id===spec.id));
          if(existing){
            updateDefinition(existing.id,B.definitionFor([B.stepFor(spec)]));
            setGraph(previous=>({...previous,edges:previous.edges.map(item=>item.id===existing.id?{...item,...endpoints}:item)}));
          }
          else{remember();const id=uid('edge');setGraph({...current,dirty:true,edges:[...current.edges,{id,
            source:from.id,target:to.id,...endpoints,via:[],editing:true,base:false,dirty:true,
            definition:B.definitionFor([B.stepFor(spec)]),name:B.capabilityLabel(card,catalog,spec)}]});setSelected(id);setExpandedEdge(id);manualView.current=true;}
        }setConnection(null);return;
      }
      changeGraph(previous=>{
        const spec=options[0],id=uid('edge');
        previous.edges.push({id,source:from.id,target:to.id,...endpoints,via:[],
          ...(from.id===to.id?{completion:'finish'}:{}),
          ...(structural || {definition:B.definitionFor(spec?[B.stepFor(spec)]:[]),
            ...(!spec?{behavior:{teaching_id:calls[0].teaching_id,completion:'return'}}:{}),name:previous.name || '新的教导'}),dirty:true,base:false});
        if(workboardRoot){previous.terminals=(previous.terminals || []).filter(key=>key!==from.id);
          if(to.id!==previous.entry && !previous.edges.some(edge=>edge.source===to.id) && !previous.terminals.includes(to.id))previous.terminals.push(to.id);}
        setSelected(id);setExpandedEdge(id);return previous;
      });
    } else {
      const state=from.kind==='state'?from:to.kind==='state'?to:null;
      const event=from.kind==='event'?from:to.kind==='event'?to:null;
      if(!state || !event){setError('事件需要通过输入或输出端口连接状态，动作与技能请嵌入事件。');return;}
      const item=current.edges.find(row=>row.id===event.id);if(!item || !node(state.id))return;
      const next=behaviorBoardEventConnection(item,state,event);if(!next)return;
      if(item.structural){
        if(next.source && next.target){setError('阶段入口或出口需要连接对应的准备状态。');return;}
      } else if(next.source && next.target && next.definition?.steps?.length) {
        const invalid=endpointIssues(next,current.nodes);if(invalid.length){setError(invalid.join('；'));return;}
      }else if(next.source && next.definition?.steps?.length){
        const source=B.admissionState(node(next.source));
        if(!B.stepEdges(next.definition.steps[0],catalog).some(row=>row.state_field===source?.field && row.src===source.value)){
          setError('这个动作不能从所选输入状态执行。');return;
        }
      }
      updateEdge(item.id,{source:next.source,target:next.target,sourcePort:next.sourcePort,targetPort:next.targetPort,
        sourceAnchor:next.sourceAnchor,targetAnchor:next.targetAnchor,
        inputSide:next.inputSide,outputSide:next.outputSide,manualEndpoints:true});
      setSelected(item.id);
    }
    setConnection(null);setDragPreview(null);setNotice('');setError('');
  };
  const startNodeDrag=(event,node)=>{
    if(!canEdit || event.button!==0 || event.target.closest('button,input,select'))return;
    if(connection)return;
    if(layoutCache.current.suspendRouting)return;
    if(armed){applyMaterial(armed,{node:node.id},{x:node.x,y:node.y});return;}
    nodeDrag.current={id:node.id,start:worldPoint(event.clientX,event.clientY),clientX:event.clientX,clientY:event.clientY,
      x:node.x,y:node.y,lastX:node.x,lastY:node.y,moved:false};
    event.currentTarget.setPointerCapture(event.pointerId);event.preventDefault();
  };
  const startEventDrag=(event,item)=>{
    if(!canEdit || event.button!==0 || armed || event.target.closest('button,input,select,summary,details,[data-behavior-step]'))return;
    if(layoutCache.current.suspendRouting)return;
    const geometry=geometries.find(row=>row.id===item.id);if(!geometry)return;
    eventDrag.current={id:item.id,start:worldPoint(event.clientX,event.clientY),clientX:event.clientX,clientY:event.clientY,
      x:geometry.x,y:geometry.y,width:geometry.width,height:geometry.height,lastX:geometry.x,lastY:geometry.y,moved:false};
    event.currentTarget.setPointerCapture(event.pointerId);event.preventDefault();event.stopPropagation();
  };
  const stateEndpoint=(node,point)=>({kind:'state',id:node.id,
    ...behaviorBoardBoundaryAnchor(node,point,NODE_WIDTH,NODE_HEIGHT)});
  const portFromElement=(element,point)=>{
    if(!element)return null;
    const kind=element.dataset.portKind || 'state',id=element.dataset.behaviorPort || element.dataset.behaviorNode;
    if(kind==='state'){
      const node=graphRef.current.nodes.find(row=>row.id===id);
      return node?stateEndpoint(node,point):null;
    }
    return {kind,id,side:element.dataset.portSide,role:element.dataset.portRole};
  };
  const pointAtPort=endpoint=>{
    if(endpoint.kind==='event'){
      const item=geometries.find(row=>row.id===endpoint.id);return item?.[endpoint.role] || {x:0,y:0};
    }
    const node=graphRef.current.nodes.find(row=>row.id===endpoint.id);
    return node?(endpoint.anchor?behaviorBoardAnchorPoint(node,endpoint.anchor,NODE_WIDTH,NODE_HEIGHT):statePortPoint(node,endpoint.side)):{x:0,y:0};
  };
  const startPort=(event,endpoint)=>{
    if(!canEdit || graphRef.current.kind==='base')return;event.stopPropagation();event.preventDefault();
    const point=worldPoint(event.clientX,event.clientY);
    portDrag.current={...endpoint,start:point,moved:false};
    setDragPreview({...point,from:pointAtPort(endpoint)});event.currentTarget.setPointerCapture?.(event.pointerId);
  };
  const pointerMove=event=>{
    if(nodeDrag.current){
      const point=worldPoint(event.clientX,event.clientY),drag=nodeDrag.current;
      if(!drag.moved && Math.hypot(event.clientX-drag.clientX,event.clientY-drag.clientY)<5)return;
      const x=Math.round((drag.x+point.x-drag.start.x)/20)*20,y=Math.round((drag.y+point.y-drag.start.y)/20)*20;
      if(x===drag.lastX && y===drag.lastY)return;
      if(!drag.moved){
        cancelAutoLayout();remember();manualView.current=true;drag.moved=true;
        const node=graphRef.current.nodes.find(node=>node.id===drag.id);if(node)selectState(node);
      }
      drag.lastX=x;drag.lastY=y;
      setGraph(previous=>{
        const edges=previous.edges.map(item=>{
          if(![item.source,item.target,item.completionTarget,...(item.sources || []),...(item.via || [])].includes(drag.id))return item;
          const next=previous.kind==='base'?item:behaviorBoardReleasePorts(item);
          return item.editing?{...next,dirty:true}:next;
        });
        return {...previous,dirty:previous.kind==='base'?previous.dirty || edges.some(item=>item.editing && item.dirty):true,
          kind:previous.kind==='base'?'base':'draft',edges,nodes:previous.nodes.map(node=>node.id===drag.id
            ? {...node,x,y}:node)};
      });
    }else if(eventDrag.current){
      const point=worldPoint(event.clientX,event.clientY),drag=eventDrag.current;
      if(!drag.moved && Math.hypot(event.clientX-drag.clientX,event.clientY-drag.clientY)<5)return;
      // State centers are on the grid. Snap the action's connector center too,
      // so dragging it into a row/column does not introduce a half-height jog.
      const x=Math.round((drag.x+point.x-drag.start.x+drag.width/2)/20)*20-drag.width/2;
      const y=Math.round((drag.y+point.y-drag.start.y+drag.height/2)/20)*20-drag.height/2;
      if(x===drag.lastX && y===drag.lastY)return;
      if(!drag.moved){cancelAutoLayout();remember();manualView.current=true;drag.moved=true;}
      drag.lastX=x;drag.lastY=y;
      setGraph(previous=>({...previous,dirty:previous.kind==='base'?previous.dirty || !!previous.edges.find(item=>item.id===drag.id)?.editing:true,
        kind:previous.kind==='base'?'base':'draft',edges:previous.edges.map(item=>item.id===drag.id?{
          ...(previous.kind==='base'?item:behaviorBoardReleasePorts(item)),
          dirty:previous.kind!=='base' || item.editing || item.dirty,position:{x,y}}:item)}));
    }else if(portDrag.current){
      const point=worldPoint(event.clientX,event.clientY),drag=portDrag.current;
      if(Math.hypot(point.x-drag.start.x,point.y-drag.start.y)>8){drag.moved=true;setConnection(drag);}
      setDragPreview({...point,from:pointAtPort(drag)});
    }else if(connection){
      setDragPreview({...worldPoint(event.clientX,event.clientY),from:pointAtPort(connection)});
    }else if(pan.current){
      manualView.current=true;const drag=pan.current;
      setView(previous=>({...previous,x:drag.x+event.clientX-drag.clientX,y:drag.y+event.clientY-drag.clientY}));
    }
  };
  const pointerEnd=event=>{
    if(portDrag.current){
      const drag=portDrag.current;portDrag.current=null;setDragPreview(null);
      if(drag.moved){
        ignorePortClick.current=true;setTimeout(()=>{ignorePortClick.current=false;},0);
        const element=document.elementFromPoint(event.clientX,event.clientY)?.closest('[data-behavior-port],[data-behavior-node]');
        const endpoint=portFromElement(element,worldPoint(event.clientX,event.clientY));
        if(endpoint)connectPorts(drag,endpoint);else {setError('请连接到状态边界或事件端口。');setConnection(null);}
      }
    }
    const moved=nodeDrag.current?.moved || eventDrag.current?.moved;
    if(moved){ignoreCardClick.current=true;setTimeout(()=>{ignoreCardClick.current=false;},0);}
    if(nodeDrag.current)nodeDrag.current=null;
    if(eventDrag.current)eventDrag.current=null;
    if(pan.current){
      const moved=Math.hypot(event.clientX-pan.current.clientX,event.clientY-pan.current.clientY)>6;
      pan.current=null;if(!moved && armed){
        if(composition?.onMaterialDrop?.(armed,scenePoint(event.clientX,event.clientY),event)===true){
          setArmed(null);cancelConnection();
        }else if(showBehavior)applyMaterial(armed,null,worldPoint(event.clientX,event.clientY));
        else setError('请先展开一个行为，再编辑它的状态与动作。');
      }
    }
  };
  const selectPort=(event,endpoint)=>{
    event.stopPropagation();if(!canEdit || graphRef.current.kind==='base')return;
    if(ignorePortClick.current){ignorePortClick.current=false;return;}
    if(connection)connectPorts(connection,endpoint);
    else {setConnection(endpoint);const point=pointAtPort(endpoint);setDragPreview({...point,from:point});setNotice('');setError('');}
  };
  const removeNode=node=>{
    changeGraph(previous=>({...previous,nodes:previous.nodes.filter(row=>row.id!==node.id),
      edges:previous.edges.filter(row=>row.source!==node.id && row.target!==node.id && !row.via?.includes(node.id)),
      ...(previous.behaviorGraph?{entry:previous.entry===node.id?'':previous.entry,entries:(previous.entries || []).filter(id=>id!==node.id),terminals:(previous.terminals || []).filter(id=>id!==node.id),
        decisions:(previous.decisions || []).filter(decision=>decision.source!==node.id && previous.edges.some(edge=>edge.source!==node.id && edge.target!==node.id
          && B.decisionKey(edge.source,edge.definition?.trigger)===B.decisionKey(decision.source,decision.trigger)))}:{})}));
    setMenu(null);setSelected(null);
  };
  const removeEvent=item=>{
    if(!canEdit || graphRef.current.kind==='base')return;
    remember();
    setGraph(previous=>{
      const edges=item.controlOriginal?previous.edges.map(row=>row.id===item.id?B.copy(item.controlOriginal):row)
        :previous.edges.filter(row=>row.id!==item.id);
      const connected=new Set(edges.flatMap(row=>[row.source,row.target,row.completionTarget,...(row.via || [])]));
      return {...previous,edges,nodes:previous.nodes.filter(node=>node.editorOwner!==item.id || connected.has(node.id)),
        decisions:(previous.decisions || []).filter(decision=>edges.some(edge=>B.decisionKey(edge.source,edge.definition?.trigger)===B.decisionKey(decision.source,decision.trigger))),
        dirty:previous.kind!=='base' || edges.some(row=>row.editing && row.dirty)};
    });
    setSelected(null);setError('');
  };
  const undoChange=()=>{
    resetStepMemory();
    const previous=undo.current.pop();if(!previous)return;
    cancelAutoLayout();layoutCache.current={cards:new Map(),routes:new Map()};manualView.current=true;
    setGraph(previous);setError('');setNotice('已撤销上一次修改。');
  };
  const execute=async item=>{
    if(busy || submitting || !callbacks.current.onExecute)return;
    const issues=issuesFor(item);
    if(issues.length){setError(issues.join('；'));return;}
    setError('');selectEdge(item,{expand:false});setSubmitting(true);
    try{
      const result=await callbacks.current.onExecute(payloadFor(item));
      const runId=result?.run_id || result?.task?.run_id;
      if(runId)setGraph(previous=>({...previous,edges:previous.edges.map(row=>row.id===item.id?{...row,runtime_run_id:runId}:row)}));
    }catch(e){setError(e.message || '执行未完成，请查看真实任务结果。');}
    finally{setSubmitting(false);}
  };
  const executeWhole=async()=>{
    if(busy || submitting || !callbacks.current.onExecute)return;
    const payload=wholePayload();
    if(payload.issues.length){setError(payload.issues.join('；'));return;}
    setSubmitting(true);setError('');
    try{const result=await callbacks.current.onExecute(payload);
      if(result?.training_graph_run_id)setGraph(previous=>({...previous,runtime_graph_run_id:result.training_graph_run_id}));
    }catch(error){setError(error.message || '行为未完成，请查看真实任务结果。');}
    finally{setSubmitting(false);}
  };
  const save=async()=>{
    if(graphRef.current.kind==='base' || !saveEdge || !canEdit || busy || submitting || !callbacks.current.onSave)return;
    const payload=graph.behaviorGraph?wholePayload():payloadFor(saveEdge);
    const connections=graph.kind==='base'?[saveEdge]:graph.edges.filter(item=>item.definition && !item.readOnly);
    if(saveIssues.length){setError([...new Set(saveIssues)].join('；'));return;}
    if(!graph.behaviorGraph && connections.length>1){setError('请新建完整行为，把这些转换编排在同一个行为中。');return;}
    if(!payload.complete || graph.materials.length){setError([...payload.issues,...(graph.materials.length?['还有未连接的组件。']:[])].join('；'));return;}
    if(!payload.name.trim()){setError('请填写教导名称。');return;}
    setSubmitting(true);setError('');
    try{
      if(graph.behaviorGraph){
        const signature=JSON.stringify([payload.name,B.authorDefinition(payload.definition),payload.layout]);
        pendingSaveEdge.current={id:saveEdge.id,saving:true};
        const saved=await callbacks.current.onSave(payload);
        setGraph(previous=>{const dirty=previous.edges.some(item=>item.awaitingEventSelection)
            || JSON.stringify([previous.name || '新的行为',B.authorDefinition(B.graphDefinition(previous)),layoutFor()])!==signature;
          return {...previous,behaviorIdentity:B.recordIdentity(saved),behaviorDefinition:B.copy(saved.definition),kind:'saved',dirty,
            edges:previous.edges.map(row=>({...row,...B.recordIdentity(saved),dirty}))};});
        return;
      }
      // Compare authored content; receipts can add derived fields and defaults.
      const signatureFor=(items,layout)=>JSON.stringify({edges:items.map(item=>[item.id,B.authorDefinition(item.definition),item.name,item.response_trigger,item.response_policy]),layout});
      const signature=signatureFor(connections,payload.layout);
      pendingSaveEdge.current={id:saveEdge.id,saving:true};
      const saved=await callbacks.current.onSave(payload);
      setGraph(previous=>{
        const unchanged=signatureFor(previous.kind==='base'?previous.edges.filter(row=>row.id===saveEdge.id)
          :previous.edges.filter(row=>row.definition && !row.readOnly),layoutFor(saveEdge))===signature;
        const edges=previous.edges.map(row=>{
          if(previous.kind==='base' && row.id!==saveEdge.id)return row;
          const identity=row.id===saveEdge.id?B.recordIdentity(saved):{};
          return {...row,...identity,response_policy:saved.response_policy ?? null,response_policy_pending_create:false,
            ...(unchanged?{response_trigger:saved.response_trigger ?? null}:{}),
            editing:true,dirty:!unchanged,proposal_id:undefined};
        });
        return {...previous,kind:previous.kind==='base'?'base':'saved',dirty:edges.some(row=>row.editing && row.dirty),edges};
      });
      setNotice('');
    }catch(e){setError(e.message || '保存失败，请重试。');}
    finally{pendingSaveEdge.current=null;setSubmitting(false);}
  };
  const newDraft=()=>{
    cancelConnection();setArmed(null);
    setConditionEditor(null);
    setLayoutRequest(null);layoutGeneration.current++;
    resetStepMemory();layoutCache.current={cards:new Map(),routes:new Map()};
    callbacks.current.onSelection?.(null);
    setGraph({name:'新的行为',reusable:true,behaviorGraph:true,entry:'',terminals:[],nodes:[],edges:[],materials:[],kind:'draft',dirty:true});setSelected(null);setSelectedNode(null);undo.current=[];setNotice('');setError('');manualView.current=false;
  };
  useEffect(()=>{
    if(!workspaceRequest || handledRequest.current===workspaceRequest.request)return;
    handledRequest.current=workspaceRequest.request;
    if(workspaceRequest.kind==='new')newDraft({reusable:!!workspaceRequest.reusable});
    else if(workspaceRequest.kind!=='rename')loadSource(workspaceRequest.kind==='base'?null:source,{discard:!!workspaceRequest.discard});
    if(workspaceRequest.name)setGraph(previous=>({...previous,name:workspaceRequest.name,dirty:true,
      edges:previous.edges.map(item=>item.definition?{...item,name:workspaceRequest.name,dirty:true}:item)}));
  },[workspaceRequest?.request]);
  const factFor=item=>{
    const rawFacts=Array.isArray(runFacts)?runFacts:[];
    const facts=graph.behaviorGraph?B.runFactsFor(graph.behaviorIdentity,rawFacts,liveState?.epoch):rawFacts;
    const matching=facts.filter(fact=>{
      if(item.runtime_run_id)return fact.run_id===item.runtime_run_id;
      const belongs=graph.behaviorGraph && graph.runtime_graph_run_id
        ? fact.flow_run_id===graph.runtime_graph_run_id || fact.run_id===graph.runtime_graph_run_id
        : graph.behaviorGraph || item.teaching_id && fact.teaching_id===item.teaching_id && (fact.revision || fact.version)===item.revision;
      if(!belongs || !graph.behaviorGraph)return belongs;
      if(fact.public_result?.behavior_graph_waiting)return fact.flow_node_id===item.source;
      return fact.flow_transition_id===item.id;
    });
    const current=matching[matching.length-1];
    if(!current)return null;
    if(current.device_epoch && liveState?.epoch && current.device_epoch!==liveState.epoch)return null;
    const result=current.public_result?.result || current.status;
    const choice=[...matching].reverse().find(fact=>fact.fact_kind==='decision'
      && (fact.flow_run_id || fact.run_id)===(current.flow_run_id || current.run_id));
    return {basis:choice?activityDecisionBasis(choice):null,text:current.public_result?.behavior_graph_waiting ? '等待新事件'
      : current.public_result?.training_run_finished ? result==='ok'?'本次已完成':'本次未完成'
      : current.fact_kind==='result' ? result==='ok'?'步骤已完成':['accepted','timeout','unknown'].includes(result)?'等待确认':'步骤未完成'
        : current.fact_kind==='call'?'执行中':'',result};
  };
  const editStepParam=(item,index,key,value)=>{
    const definition=B.copy(item.definition),params=definition.steps[index].defaults;
    for(const [name,next] of Object.entries(typeof key==='object'?key:{[key]:value})){
      if(next===undefined)delete params[name];else params[name]=next;
    }
    if(key==='direction')delete params[String(value).startsWith('turn_')?'distance_m':'angle_deg'];
    const spec=B.stepEdges(definition.steps[index],catalog)[0];
    if(['x','y'].includes(key) && spec?.params_schema?.properties?.localization_session_id?.readOnly
        && catalog?.bindings?.localization_session_id)params.localization_session_id=catalog.bindings.localization_session_id;
    updateDefinition(item.id,definition);
  };
  const allEntries=[...capabilities.actions,...capabilities.skills];
  const allGroups=allEntries.flatMap(item=>item.variants || [item]);
  const changeAction=(item,index,id)=>{
    const current=B.stepGroup(card,catalog,item.definition.steps[index]);
    let entry=allEntries.find(row=>row.id===id),group=allGroups.find(row=>row.id===id);
    const previous=index?B.stepEnd(item.definition.steps[index-1],catalog):B.admissionState(graph.nodes.find(node=>node.id===item.source));
    if(!group && entry?.variants)group=entry.variants.find(variant=>B.compatibleStep(variant,previous));
    if(!group){setError('当前状态没有可接续的这项能力。');return;}
    // Opening, selecting or re-selecting a block preserves an explicit goal.
    // Only choosing a different action replaces the step's execution semantics.
    if(current?.id===group.id)return;
    if(index===0 && previous)group={...group,transitions:group.transitions.filter(row=>row.state_field===previous.field && row.src===previous.value)};
    const variantFamily=allEntries.find(row=>row.variants?.some(variant=>variant.id===current?.id)
      && row.variants.some(variant=>variant.id===group.id));
    let params=B.schemaDefaults(group.schema);
    if(variantFamily){
      const memory=memoryForDefinition(item.definition),token=memory.tokens[index];
      const variants=memory.variants.get(token) || {};
      variants[current.id]=B.copy(item.definition.steps[index].defaults || {});
      if(variants[group.id])params=B.copy(variants[group.id]);
      memory.variants.set(token,variants);
    }
    try{updateDefinition(item.id,B.replaceStep(item.definition,index,group,params,catalog),variantFamily?{preserveStep:index,preserveCamera:true}:undefined);}
    catch(e){setError(e.message);}
  };
  const renderEventPorts=item=>{
    if(!canEdit || graph.kind==='base')return null;
    const geometry=geometries.find(row=>row.id===item.id);
    return ['input','output'].map(role=>{
      const side=geometry?.[role+'Side'] || item[role+'Side'] || (role==='input'?'left':'right');
      const endpoint={kind:'event',id:item.id,role,side};
      const connected=role==='input'?!!item.source:!!item.target;
      return <button key={role} type="button" className={`behavior-port behavior-event-port behavior-event-port--${side}${connected?' is-connected':''}${connection?.kind==='event' && connection?.id===item.id && connection.role===role?' is-connecting':''}`}
        data-behavior-port={item.id} data-behavior-event-port={item.id} data-port-kind="event" data-port-side={side}
        data-port-role={role} disabled={!canEdit || item.readOnly}
        aria-label={`${item.name || '事件'}${role==='input'?'输入':'输出'}连接点`}
        onPointerDown={event=>startPort(event,endpoint)} onClick={event=>selectPort(event,endpoint)}/>;
    });
  };
  const navigationControl=choice=>{
    const spec=choice.controlSpec,keys=Object.keys(spec?.params_schema?.properties || {});
    const skill=(card?.skills || []).find(row=>row.id===spec?.skill_id || row.invoke?.action===spec?.action);
    return !!skill?.tags?.includes('navigation') && (keys.includes('name') || keys.includes('x') && keys.includes('y'));
  };
  const patchBaseControl=(item,choice,params)=>{
    cancelAutoLayout();
    const next={...B.copy(choice),controlParams:B.copy(params),
      definition:choice.controlSpec?.trainable?B.definitionFor([B.stepFor(choice.controlSpec,params)]):null};
    manualView.current=true;
    setGraph(previous=>({...previous,edges:previous.edges.map(edge=>edge.id===item.id?
      {...edge,...next,id:edge.id,name:next.label,source:edge.source,target:edge.target,base:true,dirty:false,
        alternatives:edge.alternatives.map(option=>option.id===next.id?next:edge.sources?{...option,controlParams:B.copy(params),
          definition:option.controlSpec?.trainable?B.definitionFor([B.stepFor(option.controlSpec,params)]):null}:option)}:edge)}));
    setSelected(item.id);setError('');
    const first=next.definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(first?{id:first,transition_id:first}:null);
  };
  const chooseBaseControl=(item,id)=>{
    const next=id==='control:navigation'?(item.alternatives || []).find(navigationControl)
      :(item.alternatives || []).find(choice=>choice.id===id);
    if(!next)return;
    const params=B.copy(next.controlParams || {});
    // A newly chosen coordinate with no entered position uses the current
    // read-only binding. Cached coordinates keep their original session.
    for(const [key,field] of Object.entries(next.controlSpec?.params_schema?.properties || {}))
      if(field.readOnly && catalog?.bindings?.[key]!=null && params.x==null && params.y==null)params[key]=catalog.bindings[key];
    patchBaseControl(item,next,params);
  };
  const editBaseControlParam=(item,key,value)=>{
    const selected=B.baseControlChoice(item,liveState);if(!selected)return;
    const params=B.copy(selected.controlParams || {});
    for(const [name,next] of Object.entries(typeof key==='object'?key:{[key]:value})){
      if(next===undefined)delete params[name];else params[name]=next;
    }
    if(key==='direction')delete params[String(value).startsWith('turn_')?'distance_m':'angle_deg'];
    if(['x','y'].includes(key) && selected.controlSpec?.params_schema?.properties?.localization_session_id?.readOnly
      && catalog?.bindings?.localization_session_id)params.localization_session_id=catalog.bindings.localization_session_id;
    patchBaseControl(item,selected,params);
  };
  const renderStateGlyph=node=>{
    const view=card?.state_machine?.regions?.find(region=>region.state_field===node.field)?.views?.[node.value];
    return <span className="behavior-state__glyph" aria-hidden="true"><BehaviorStateMark view={view}/></span>;
  };
  const triggerFor=item=>graph.behaviorGraph?(workboardRoot && item.external_trigger || item.definition?.trigger):item.response_trigger;
  const eventLabelFor=item=>{
    const trigger=triggerFor(item);
    if(item.awaitingEventSelection)return '待选择事件';
    if(graph.behaviorGraph && !trigger)return '';
    const label=behaviorTransitionEventLabel(null,{trigger},catalog);
    return graph.behaviorGraph && trigger?`等待：${label}`:label;
  };
  const renderTriggerFields=(item,definition)=>{
    if(graph.kind==='base' || !definition)return <span>用户请求</span>;
    const trigger=triggerFor(item),declared=capabilities.events.find(row=>row.id===trigger?.event_id);
    const event=B.eventSpec(declared,trigger?.where);
    const eventOptions=graph.behaviorGraph && !workboardRoot?capabilities.events.filter(row=>row.id!=='system.timer'):capabilities.events;
    const eventCards=capabilities.eventCards.map(group=>group.variants?{...group,variants:group.variants.filter(option=>eventOptions.some(row=>row.id===option.id))}:group)
      .filter(group=>!group.manual && (group.variants?group.variants.length:eventOptions.some(option=>option.id===group.id)));
    const selectedGroup=eventCards.find(group=>group.id===event?.id || group.variants?.some(option=>option.id===event?.id));
    const waiting=!!trigger || !!item.awaitingEventSelection;
    return <>
      {graph.behaviorGraph && <label className="behavior-trigger-mode"><span>执行方式</span>
        <select aria-label="执行方式" value={waiting?'wait':'direct'} disabled={!canEdit}
          onChange={event=>{
            if(event.target.value==='direct')updateTrigger({...item,definition},null);
            else updateEdge(item.id,{awaitingEventSelection:true});
          }}>
          <option value="direct">直接执行</option><option value="wait" disabled={!eventCards.length && !trigger}>等待事件</option>
        </select></label>}
      {(!graph.behaviorGraph || waiting) && <>
      <BehaviorKindIcon kind="event"/>
      <select aria-label={graph.behaviorGraph?'内部触发事件':'触发事件'} data-field="event"
        value={selectedGroup?.id || (trigger?'unavailable':graph.behaviorGraph?'':'manual')} disabled={!canEdit}
        onChange={event=>{const group=eventCards.find(row=>row.id===event.target.value);try{
          updateTrigger({...item,definition},group?.variants?.[0] || group);
        }catch(error){setError(error.message);}}}>
        {graph.behaviorGraph?<option value="" disabled>选择事件</option>:<option value="manual" disabled={!!item.response_policy_pending_create}
          title={item.response_policy_pending_create?'这份教导包含新建事件规则；如需仅保存手动行为，请取消该草案后重新创建。':undefined}>
          用户请求</option>}
        {trigger && !selectedGroup && <option value="unavailable">原事件已不可用</option>}
        {eventCards.map(option=><option key={option.id} value={option.id}>{BehaviorMaterials.label(option)}</option>)}
      </select>
      {selectedGroup?.variants && <select aria-label="事件目标" data-field="event_target" value={event?.id} disabled={!canEdit}
        onChange={event=>{try{updateTrigger({...item,definition},eventOptions.find(row=>row.id===event.target.value));}catch(error){setError(error.message);}}}>
        {selectedGroup.variants.map(option=><option key={option.id} value={option.id}>{option.variantLabel || option.label}{option.availabilityReason?'（当前不可触发）':''}</option>)}
      </select>}
      {event?.availabilityReason && <span className="behavior-event-unavailable" title={event.availabilityReason}>当前不可触发</span>}
      {event && <BehaviorParameterFields compact eventFields schema={event.schema} values={B.eventValues(event,trigger.where)}
        labels={event.parameterLabels} disabled={!canEdit} onChange={(key,value)=>{
          try{updateTrigger({...item,definition},event,B.updateEventParams(event,trigger.where,key,value));}catch(error){setError(error.message);}
        }}/>}
      </>}
    </>;
  };
  const renderControlTransition=(item,geometry,{focused=false}={})=>{
    const allChoices=item.alternatives || [];
    const currentChoice=item.sources?B.baseControlChoice(item,liveState):null;
    const choices=item.sources?[currentChoice || allChoices[0]].filter(Boolean):allChoices;
    const selected=choices.find(choice=>choice.id===item.controlTransition?.id) || choices[0];
    if(!selected)return null;
    const spec=selected.controlSpec,definition=selected.definition,params=selected.controlParams || {};
    const native=selected.controlTransition.velocity_control;
    const velocityPhase=velocityControl?.transitionId===selected.id?velocityControl.phase:'idle';
    const velocityActive=!!native && velocityPhase!=='idle';
    const navigation=choices.filter(navigationControl),isNavigation=navigationControl(selected),used=new Set();
    const actionOptions=[];
    for(const choice of choices){
      const key=navigationControl(choice)?'control:navigation':choice.id;
      if(used.has(key))continue;used.add(key);
      actionOptions.push({id:key,label:key==='control:navigation'?'导航':BehaviorMaterials.label({action:choice.controlTransition.action,label:choice.label})});
    }
    const sourceNode=graph.nodes.find(node=>node.id===item.source);
    const region=card?.state_machine?.regions?.find(region=>region.state_field===sourceNode?.field);
    const immediate=selected.controlTransition.safety || stateActionStopsMotion(region,selected.controlTransition);
    const reason=typeof stateActionReason==='function' && region?stateActionReason(card.state_machine,region,selected.controlTransition,liveState || {},
      {offline:!!controlContext.offline,stale:!!controlContext.stale,busy:busy || submitting,actor:controlContext.actor || (canEdit?'admin':'visitor')}):'';
    const parameterIssues=B.parameterIssues(spec?.params_schema || {},params,spec?.selector_params || {});
    let velocityIssue='';
    if(native)try{continuousVelocityParams(native,params);}catch(error){velocityIssue=error.message;}
    const controlIssue=(item.sources && !currentChoice?'等待设备同步当前状态。':'') || reason || parameterIssues[0] || velocityIssue || '';
    const isSelected=edge?.id===item.id;
    const expanded=focused && expandedEdge===item.id;
    return <div key={item.id} ref={focused?undefined:element=>{if(element)cardRefs.current.set(item.id,element);else cardRefs.current.delete(item.id);}}
      data-behavior-edge={focused?undefined:item.id} data-behavior-focus-edge={focused?item.id:undefined} data-direct-control={selected.controlTransition.id}
      data-transition-selected={isSelected?'true':'false'}
      data-transition-expanded={expanded?'true':'false'}
      data-control-action={selected.controlTransition.action} data-control-source={selected.controlTransition.src} data-control-target={selected.controlTransition.dst} data-step-count={1}
      data-native-velocity={native?'true':undefined} data-velocity-phase={native?velocityPhase:undefined}
      className={`behavior-transition behavior-transition--control${expanded?' is-expanded behavior-transition--focused':' behavior-transition--compact'}${isSelected?' is-selected':''}`}
      style={focused?undefined:{left:geometry.x,top:geometry.y}} role="group" tabIndex={0} aria-label={selected.label}
      onKeyDown={event=>{if(event.target===event.currentTarget && ['Enter',' '].includes(event.key)){event.preventDefault();selectEdge(item);}}}
      onPointerDown={event=>{if(!focused)startEventDrag(event,item);}} onClick={event=>{event.stopPropagation();
        if(ignoreCardClick.current)return;
        if(armed && !event.target.closest('input,select,summary,details,button'))applyMaterial(armed,{edge:item.id},{x:geometry.x,y:geometry.y});else selectEdge(item);}}
      onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
      {!expanded && <BehaviorTransitionLabel eventLabel="用户请求"
        actionLabel={native && params.direction?BehaviorMaterials.valueLabel(params.direction,spec?.params_schema?.properties?.direction)
          :BehaviorMaterials.label({action:selected.controlTransition.action,label:selected.label})}/>}
      <div className="behavior-transition__fields" hidden={!expanded}>
      <div className="behavior-trigger"><BehaviorKindIcon kind="event"/>
        {renderTriggerFields({...item,definition},definition)}
      </div>
      <div className="behavior-sequence" aria-label="直接控制动作"><div className={`behavior-step${spec?.skill_id?' behavior-step--skill':''}`} data-behavior-step={0} data-step-index={0}>
        <BehaviorKindIcon kind={spec?.skill_id?'skill':'action'}/>
        <select aria-label="第 1 步动作" data-field="action" value={isNavigation?'control:navigation':selected.id}
          disabled={velocityActive}
          style={{width:Math.min(165,Math.max(56,(isNavigation?'导航':BehaviorMaterials.label({action:selected.controlTransition.action,label:selected.label})).length*13+24))}}
          onChange={event=>chooseBaseControl(item,event.target.value)}>
          {actionOptions.map(option=><option key={option.id} value={option.id}>{option.label}</option>)}
        </select>
        {isNavigation && navigation.length>1 && <select aria-label="第 1 步导航方式" data-field="navigation" className="behavior-navigation-variant"
          value={selected.id} onChange={event=>chooseBaseControl(item,event.target.value)}>
          {navigation.map(option=><option key={option.id} value={option.id}>{option.controlSpec.params_schema?.properties?.x?'坐标':'地点'}</option>)}
        </select>}
        <BehaviorParameterFields compact schema={spec?.params_schema} values={params} labels={catalog?.presentation?.parameters?.[spec?.action]}
          fixed={spec?.fixed_params} disabled={velocityActive} onChange={(key,value)=>editBaseControlParam(item,key,value)}
          onPatch={changes=>editBaseControlParam(item,changes)}/>
      </div>
        {canEdit && graph.kind!=='base' && definition && <button type="button" className="behavior-add-step" aria-label="接续动作" title="接续动作"
          onClick={()=>{updateDefinition(item.id,B.copy(definition));setTab('actions');setCollapsed(false);setNotice('从能力栏选择动作，再点击这条转换接续。');}}>＋</button>}
      </div>
      </div>
      <button type="button" className="behavior-execute" data-behavior-play={item.id}
        aria-label={native?velocityActive?'停止移动':'开始持续移动':`执行控制：${selected.label}`}
        title={native && velocityActive?'停止当前移动':controlIssue || (native?'按所选方向和速度持续移动':'执行一次')}
        disabled={native?velocityActive?velocityPhase==='stopping':!!controlIssue || !velocityControl || busy || submitting
          :!!controlIssue || !onControl || (!immediate && (busy || submitting))}
        onClick={async event=>{event.stopPropagation();setError('');
          if(native){
            if(velocityActive){await velocityControl.stop('user_stop');return;}
            if(controlIssue || !velocityControl)return;
            const result=await velocityControl.start(B.copy(selected.controlTransition),B.copy(params));
            if(!['accepted','ok','cancelled'].includes(result?.result))setError(result?.error || '移动未能启动，请查看设备反馈。');
            return;
          }
          if(controlIssue || !onControl)return;if(!immediate)setSubmitting(true);
          try{await onControl({...B.copy(selected.controlTransition),control_params:B.copy(params)});}catch(error){setError(error.message || '执行未完成，请查看设备反馈。');}finally{if(!immediate)setSubmitting(false);}}}>{native && velocityActive?'■':'▶'}</button>
      {!focused && renderEventPorts(item)}
    </div>;
  };
  const renderTransition=(item,{focused=false}={})=>{
    const geometry=geometries.find(row=>row.id===item.id);if(!geometry)return null;
    if(item.controlTransition && !item.editing)return renderControlTransition(item,geometry,{focused});
    const definition=item.definition || B.definitionFor([]);
    if(item.readOnly || item.observation || item.structural)return null;
    const status=factFor(item);
    const decision=graph.behaviorGraph?decisionFor(item):null;
    const branches=decision && decision.mode!=='fixed'
      ?graph.edges.filter(edge=>B.decisionKey(edge.source,edge.definition?.trigger)===B.decisionKey(item.source,item.definition?.trigger)):[];
    const branchSource=graph.nodes.find(node=>node.id===item.source);
    const branchActions=graph.behaviorGraph && !definition.steps.length && !item.behavior
      ?capabilities.actions.concat(capabilities.skills).filter(material=>{
        const step=B.compatibleStep(material,B.admissionState(branchSource),material.params);
        return B.stepEdges(step,catalog).some(edge=>edge.state_field===branchSource?.field && edge.src===branchSource.value);
      }):[];
    const childRecord=item.behavior?behaviorRecords.find(record=>record.teaching_id===item.behavior.teaching_id):null;
    const childOptions=behaviorRecords.filter(record=>record.teaching_id!==graph.behaviorIdentity?.teaching_id
      && record.desired_status==='enabled' && record.definition?.reusable
      && B.callableBetween(record,graph.nodes.find(node=>node.id===item.source),graph.nodes.find(node=>node.id===(item.completionTarget || item.target)),catalog));
    const changeExecution=mode=>{
      if(mode==='behavior'){
        const child=childOptions[0];
        updateDefinition(item.id,{...B.copy(definition),steps:[]},undefined,
          {directSteps:B.copy(definition.steps),completion:'continue',behavior:{teaching_id:child?.teaching_id || '',completion:'return'}});
      }else {
        const from=graph.nodes.find(node=>node.id===item.source),to=graph.nodes.find(node=>node.id===item.target);
        const fallback=B.optionsBetween(catalog,from,to)[0];
        updateDefinition(item.id,{...B.copy(definition),steps:B.copy(item.directSteps || (fallback?[B.stepFor(fallback)]:[]))},undefined,{behavior:null});
      }
      setLayoutRequest({id:++layoutGeneration.current,markDirty:false});
    };
    const expanded=focused && expandedEdge===item.id;
    return <div key={item.id} ref={focused?undefined:element=>{if(element)cardRefs.current.set(item.id,element);else cardRefs.current.delete(item.id);}}
      data-behavior-edge={focused?undefined:item.id} data-behavior-focus-edge={focused?item.id:undefined} data-behavior-draft={item.editing?'true':undefined}
      data-transition-selected={selected===item.id?'true':'false'}
      data-transition-expanded={expanded?'true':'false'}
      data-teaching-id={item.teaching_id || undefined} data-proposal-id={item.proposal_id || undefined}
      data-step-count={definition.steps.length} className={`behavior-transition${branches.length?' behavior-transition--branch':''}${item.behavior?' behavior-transition--call':''}${item.behavior && childRecord?.definition?.steps?.length===1?' behavior-transition--single-call':''}${expanded?' is-expanded behavior-transition--focused':' behavior-transition--compact'}${selected===item.id?' is-selected':''}${status?.text?' has-result':''}`}
      style={focused?undefined:{left:geometry.x,top:geometry.y}} role="group" tabIndex={0} aria-label={item.name}
      onKeyDown={event=>{if(event.target===event.currentTarget && (event.key==='Enter' || event.key===' ')){event.preventDefault();selectEdge(item);}}} onPointerDown={event=>{if(!focused)startEventDrag(event,item);}}
      onClick={event=>{event.stopPropagation();if(ignoreCardClick.current)return;
        if(armed && !event.target.closest('input,select,summary,details,button'))applyMaterial(armed,{edge:item.id},{x:geometry.x,y:geometry.y});else selectEdge(item);}}
      onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
      {!expanded && <BehaviorTransitionLabel eventLabel={eventLabelFor(item)}
        showEvent={!graph.behaviorGraph || (!decision || decision.mode==='fixed') && (!!triggerFor(item) || !!item.awaitingEventSelection)}
        actionLabel={item.behavior?`行为：${childRecord?.name || '原行为不可用'}`:behaviorTransitionActionLabel(definition,catalog,card)} remainingCount={Math.max(0,definition.steps.length-1)}/>}
      {!expanded && branches.length>0 && <span className="behavior-branch-condition">{Statechart.branchLabel(item,catalog,decision.mode)}</span>}
      {!expanded && item.behavior && <div className="behavior-call-summary" data-behavior-call={item.behavior.teaching_id}>
        {childRecord && onOpenBehavior && <button type="button" onClick={event=>{event.stopPropagation();onOpenBehavior(childRecord.teaching_id,{transition_id:item.id});}}>展开子行为 ↘</button>}
      </div>}
      <div className="behavior-transition__fields" hidden={!expanded}>
      <div className="behavior-trigger">
        {renderTriggerFields(item,definition)}

      </div>
      {graph.behaviorGraph && <section className="behavior-graph-choice" aria-label="转换决策与执行">
        {workboardRoot && composition?.transitionInspector?.({item,graph,definition})}
        <label className="response-field"><span>后续选择方式</span><select aria-label="转换选择方式" value={decision?.mode || ''} disabled={!canEdit} onChange={event=>updateDecision(item,{mode:event.target.value})}>
          <option value="">唯一匹配的转换</option><option value="fixed">固定响应</option><option value="conditions">按条件选择</option><option value="agent">智能选择</option>
        </select></label>
        {branches.length>0 && <section className="behavior-branches" aria-label="选择分支" onClick={event=>event.stopPropagation()}>
          <div className="behavior-branches__heading"><span>分支 {branches.length}</span>{canEdit && <button type="button" className="behavior-icon-button" aria-label="添加分支" onClick={()=>addBranch(item)}>＋ 添加分支</button>}</div>
          {branches.map(branch=><button key={branch.id} type="button" className="behavior-branches__item" aria-pressed={branch.id===item.id}
            data-behavior-branch={branch.id} onClick={()=>selectEdge(branch)}>
            <span>{branch.behavior?behaviorRecords.find(record=>record.teaching_id===branch.behavior.teaching_id)?.name || '选择行为':behaviorTransitionActionLabel(branch.definition,catalog,card)}</span>
            <small>{Statechart.branchLabel(branch,catalog,decision.mode)}</small>
          </button>)}
        </section>}
        {decision?.mode==='conditions' && <ResponseCandidateConditions catalog={catalog} value={item.conditions || []}
          label="分支条件" mode="conditions" disabled={!canEdit} onChange={conditions=>updateEdge(item.id,{conditions})}/>}
        {decision?.mode==='agent' && <>
          <label className="response-field"><span>选择偏好</span><textarea aria-label="转换智能选择偏好" rows={2} maxLength={4000} value={decision.instructions || ''} disabled={!canEdit} onChange={event=>updateDecision(item,{instructions:event.target.value})}/></label>
          <label className="response-field"><span>本分支适用情境</span><textarea aria-label="本分支适用情境" rows={2} maxLength={2000} value={item.situation || ''} disabled={!canEdit} onChange={event=>updateEdge(item.id,{situation:event.target.value})}/></label>
        </>}
        <label className="response-field"><span>执行内容</span><select aria-label="转换执行内容" value={item.behavior?'behavior':'steps'} disabled={!canEdit} onChange={event=>changeExecution(event.target.value)}>
          <option value="steps">直接动作</option><option value="behavior">引用已有行为</option>
        </select></label>
        {!item.behavior && !definition.steps.length && <label className="response-field"><span>分支动作</span><select aria-label="分支动作" value="" disabled={!canEdit} onChange={event=>{
          const material=branchActions.find(material=>material.id===event.target.value);if(!material)return;
          const step=B.compatibleStep(material,B.admissionState(graph.nodes.find(node=>node.id===item.source)),material.params);
          updateDefinition(item.id,{...B.copy(definition),steps:[step]});
        }}><option value="" disabled>选择动作</option>{branchActions.map(material=><option key={material.id} value={material.id}>{BehaviorMaterials.label(material)}</option>)}</select></label>}
        {!item.behavior && <label className="response-field"><span>完成以后</span><select aria-label="动作完成方式" value={item.completion || 'continue'} disabled={!canEdit}
          onChange={event=>updateEdge(item.id,{completion:event.target.value})}>
          <option value="continue">继续编排，或等待下一事件</option><option value="finish">结束本次流程</option>
        </select></label>}
        {item.behavior && <>
          <label className="response-field"><span>引用行为</span><select aria-label="转换引用行为" value={item.behavior.teaching_id} disabled={!canEdit}
            onChange={event=>updateEdge(item.id,{behavior:{...item.behavior,teaching_id:event.target.value}})}>
            {!childOptions.some(record=>record.teaching_id===item.behavior.teaching_id) && <option value={item.behavior.teaching_id}>{childRecord?.name || '请选择已有行为'}</option>}
            {childOptions.map(record=><option key={record.teaching_id} value={record.teaching_id}>{record.name}</option>)}
          </select></label>
          <label className="response-field"><span>完成以后</span><select aria-label="子行为完成方式" value={item.behavior.completion} disabled={!canEdit}
            onChange={event=>updateEdge(item.id,{behavior:{...item.behavior,completion:event.target.value}})}><option value="return">返回外层，继续执行</option><option value="finish">结束本次响应</option></select></label>
          {childRecord && onOpenBehavior && <button type="button" className="response-text-button" aria-label="展开引用行为"
            onClick={()=>{setExpandedEdge(null);onOpenBehavior(childRecord.teaching_id,{transition_id:item.id});}}>展开行为 ↘</button>}
        </>}
      </section>}
      {!item.behavior && <div className="behavior-sequence" aria-label="按顺序执行的动作">
        {!definition.steps.length && <span className="behavior-sequence__empty">拖入动作或技能</span>}
        {definition.steps.map((step,index)=>{
          const spec=B.stepEdges(step,catalog)[0],group=B.stepGroup(card,catalog,step);
          const sourceNode=graph.nodes.find(node=>node.id===item.source);
          const previous=index ? B.stepEnd(definition.steps[index-1],catalog) : B.admissionState(sourceNode);
          const options=allEntries.map(option=>option.variants?{...option,variants:option.variants.filter(variant=>B.compatibleStep(variant,previous))}:option)
            .filter(option=>option.variants?option.variants.length:B.compatibleStep(option,previous));
          const currentOption=group || {id:'unavailable',label:'能力已变化'};
          const currentEntry=options.find(option=>option.id===currentOption.id || option.variants?.some(variant=>variant.id===currentOption.id)) || currentOption;
          if(!options.some(option=>option.id===currentEntry.id))options.unshift(currentEntry);
          const goalLabel=step.goal_state && B.stateSpec(card,catalog,spec?.state_field,step.goal_state).label;
          const actionLabel=goalLabel || BehaviorMaterials.label(currentEntry);
          return <div key={index} className={`behavior-step${spec?.skill_id?' behavior-step--skill':''}`} data-behavior-step={index} data-step-index={index}
            data-goal-state={step.goal_state || undefined} title={goalLabel?`目标：${goalLabel}，已满足时跳过`:undefined}>
            {definition.steps.length>1 && <span className="behavior-step__number">{index+1}</span>}
            <BehaviorKindIcon kind={spec?.skill_id?'skill':'action'}/>
            <select aria-label={`第 ${index+1} 步动作`} data-field="action" value={currentEntry.id} disabled={!canEdit}
              style={{width:Math.min(150,Math.max(54,actionLabel.length*13+24))}}
              onChange={event=>changeAction(item,index,event.target.value)}>
              {options.map(option=><option key={option.id} value={option.id}>{goalLabel && option.id===currentEntry.id?goalLabel:BehaviorMaterials.label(option)}</option>)}
            </select>
            {currentEntry.variants && <select aria-label={`第 ${index+1} 步导航方式`} data-field="navigation" className="behavior-navigation-variant"
              value={currentOption.id} disabled={!canEdit} onChange={event=>changeAction(item,index,event.target.value)}>
              {currentEntry.variants.map(variant=><option key={variant.id} value={variant.id}>{variant.variantLabel || BehaviorMaterials.label(variant)}</option>)}
            </select>}
            <BehaviorParameterFields compact schema={spec?.params_schema} values={step.defaults}
              labels={catalog?.presentation?.parameters?.[spec?.action]}
              fixed={spec?.fixed_params} disabled={!canEdit} onChange={(key,value)=>editStepParam(item,index,key,value)}
              onPatch={changes=>editStepParam(item,index,changes)}/>
            {step.conditions?.length>0 && <details className="behavior-conditions"><summary>条件 {step.conditions.length}</summary>
              {step.conditions.map((condition,conditionIndex)=><div key={conditionIndex}>
                <span>{catalog?.state_fields?.[condition.field]?.label || condition.field}：{Array.isArray(condition.value)?condition.value.join(' / '):String(condition.value)}</span>
                {canEdit && <button type="button" aria-label="移除此条件" onClick={()=>{
                  const updated=B.copy(definition);updated.steps[index].conditions.splice(conditionIndex,1);updateDefinition(item.id,updated);
                }}>×</button>}
              </div>)}
            </details>}
            {canEdit && definition.steps.length>1 && <span className="behavior-step__tools">
              <button type="button" disabled={index===0} aria-label={`前移第 ${index+1} 步`} onClick={()=>{
                const updated=B.copy(definition);[updated.steps[index-1],updated.steps[index]]=[updated.steps[index],updated.steps[index-1]];updateDefinition(item.id,updated,{stepMap:updated.steps.map((_,at)=>at===index?index-1:at===index-1?index:at)});
              }}>↑</button><button type="button" aria-label={`移除第 ${index+1} 步`} onClick={()=>{
                const updated=B.copy(definition);updated.steps.splice(index,1);updateDefinition(item.id,updated,{stepMap:definition.steps.map((_,at)=>at).filter(at=>at!==index)});
              }}>×</button></span>}
          </div>;
        })}
        {canEdit && <button type="button" className="behavior-add-step" aria-label="接续动作" title="从能力栏选择动作后，点击此转换添加"
          onClick={()=>{selectEdge(item);setTab('actions');setCollapsed(false);setNotice('从能力栏选择动作，再点击这条转换接续。');}}>＋</button>}
      </div>}
      </div>
      {expanded && graph.behaviorGraph && decision?.mode!=='conditions' && ((item.conditions || []).length || conditionEditor===item.id
        ?<div className="behavior-transition-conditions">
          <ResponseCandidateConditions catalog={catalog} value={item.conditions || []} label="附加条件" mode="conditions" disabled={!canEdit}
            onChange={conditions=>{updateEdge(item.id,{conditions});if(!conditions.length)setConditionEditor(null);}}/>
        </div>
        :canEdit?<button type="button" className="behavior-icon-button behavior-add-condition"
          onClick={()=>setConditionEditor(item.id)}>＋ 附加条件</button>:null)}
      <button type="button" className="behavior-execute" data-behavior-play={item.id} aria-label={`${graph.behaviorGraph?'测试转换':'执行转换'}：${item.name}`} title={issuesFor(item)[0] || (graph.behaviorGraph?'仅测试此转换的动作，不启动整个行为':'手动执行这条转换的全部动作')}
        disabled={busy || submitting || !onExecute || issuesFor(item).length>0}
        onClick={event=>{event.stopPropagation();execute(item);}}>{graph.behaviorGraph?'▷':'▶'}</button>
      {expanded && selected===item.id && canEdit && (item.editing || graph.kind!=='base') && <button type="button" className="behavior-remove-event"
        aria-label={item.controlOriginal?'撤销事件编辑':'删除事件'} onClick={event=>{event.stopPropagation();removeEvent(item);}}>×</button>}
      {expanded && status?.text && <span className="behavior-transition__result" role="status">{status.text}</span>}
      {expanded && status?.basis && <details className="response-runtime-basis"><summary>本次选择依据</summary><p>{processUserText(status.basis.reason)}</p>
        {!!status.basis.evidence.length && <ul>{status.basis.evidence.map((item,index)=><li key={index}>{processUserText(item.summary)}</li>)}</ul>}
      </details>}
      {!focused && renderEventPorts(item)}
    </div>;
  };
  const renderShelfCard=(item,type)=>{
    const normalized=type==='states'?{...item,id:item.key,kind:'state'}:item;
    const value=shelfValues[item.id || item.key] || {params:item.kind==='event'?B.eventDefaults(item):B.schemaDefaults(item.schema)};
    const readOnly=graph.kind==='base' && type==='events';
    return <BehaviorCapabilityCard key={item.id || item.key} item={normalized} value={value} disabled={readOnly || !canEdit}
      onChange={next=>setShelfValues(previous=>({...previous,[item.id || item.key]:next}))}
      onChoose={chooseMaterial} onDragStart={startMaterialDrag}/>;
  };
  const saveBehavior=canEdit && saveEdge && (composition || (teachingEdit?graph.dirty || saveEdge.dirty:saveEdge.dirty)) && <button type="button" className="btn behavior-save" aria-label="保存状态机"
    disabled={busy || submitting || !selectedPayload?.complete || !!saveIssues.length || !!graph.materials.length || !onSave}
    title={saveIssues[0] || selectedPayload?.issues?.[0] || (proposal?.proposal_id?'一起保存这份教导中的编排与行为，不执行动作。':'')}
    onClick={save}>{submitting?'保存中…':proposal?.proposal_id?'确认并保存教导':'保存'}</button>;
  const startBehavior=graph.behaviorGraph && <button type="button" className="btn behavior-run" aria-label="启动完整行为" disabled={busy || submitting || !onExecute || !selectedPayload?.complete}
    title={selectedPayload?.issues?.[0] || '从行为起点启动，内部按事件与条件继续'} onClick={executeWhole}>▶ 启动行为</button>;
  const compositionContext={graphBounds,graphOrigin,layout:compositionLayout,view,viewport,saveBehavior,startBehavior,
    scenePoint,worldPoint,fit,keepView:()=>{manualView.current=true;}};
  const compositionHeader=typeof composition?.header==='function'?composition.header(compositionContext):composition?.header;
  const compositionScene=composition?.scene?.(compositionContext);
  const compositionInspector=typeof composition?.inspector==='function'?composition.inspector(compositionContext):composition?.inspector;
  const presentDialog=element=>composition && compact?ReactDOM.createPortal(<div className="response-workspace behavior-workspace workbench-modal-portal">{element}</div>,document.body):element;
  const graphFacts=graph.behaviorGraph?B.runFactsFor(graph.behaviorIdentity,Array.isArray(runFacts)?runFacts:[],liveState?.epoch):[];
  const flowRun=graph.runtime_graph_run_id || [...graphFacts].reverse().find(fact=>fact.flow_run_id)?.flow_run_id;
  const flowFact=flowRun?[...graphFacts].reverse().find(fact=>fact.flow_run_id===flowRun
    && (fact.flow_node_id || fact.flow_transition_id)):null;
  const flowEdge=flowFact?.flow_transition_id?graph.edges.find(edge=>edge.id===flowFact.flow_transition_id):null;
  const flowNode=flowFact?.flow_node_id || (flowFact?.fact_kind==='result' && ['ok','accepted'].includes(flowFact.status)
    ?flowEdge?.completionTarget || flowEdge?.target:flowEdge?.source);
  return <section className="behavior-workspace" aria-label="设备行为工作台">
    {composition?.showMaterials!==false && <section className="behavior-shelf" aria-label="设备能力">
      <div className="behavior-shelf__heading"><span>设备能力</span><button type="button" onClick={()=>setCollapsed(value=>!value)} aria-expanded={!collapsed}>{collapsed?'展开 ⌄':'收起 ⌃'}</button></div>
      <div hidden={collapsed}>
        <div className="behavior-tabs" role="tablist" aria-label="设备能力分类" onKeyDown={event=>{
          if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
          event.preventDefault();const index=tabs.findIndex(item=>item.id===tab);
          const next=event.key==='Home'?0:event.key==='End'?3:(index+(event.key==='ArrowRight'?1:3))%4;
          setTab(tabs[next].id);event.currentTarget.querySelectorAll('[role="tab"]')[next]?.focus();
        }}>{tabs.map(item=><button key={item.id} id={`behavior-tab-${viewId}-${item.id}`} type="button" role="tab"
          data-capability-tab={item.id} tabIndex={tab===item.id?0:-1} aria-selected={tab===item.id} aria-controls={`behavior-panel-${viewId}-${item.id}`} onClick={()=>setTab(item.id)}>{item.label}</button>)}</div>
        {tabs.map(type=><div key={type.id} id={`behavior-panel-${viewId}-${type.id}`} className={`behavior-shelf__items${type.id==='events'?' behavior-shelf__items--events':''}`} role="tabpanel"
          aria-labelledby={`behavior-tab-${viewId}-${type.id}`} hidden={tab!==type.id}>
          {type.id==='events'?B.eventGroups(graph.behaviorGraph && !workboardRoot?capabilities.eventCards.filter(item=>item.id!=='system.timer'):capabilities.eventCards).map(group=><div className="behavior-event-group" key={group.id} role="group" aria-label={group.label}>
            <span className="behavior-event-group__title">{group.label}</span>
            <div className="behavior-event-group__items">{group.items.map(item=>renderShelfCard(item,type.id))}</div>
          </div>):(capabilities[type.id] || []).map(item=>renderShelfCard(item,type.id))}
          {!(capabilities[type.id] || []).length && <span className="behavior-empty-capabilities">{catalog?'暂无':'加载中…'}</span>}
        </div>)}
      </div>
    </section>}
    <div className="behavior-board-region">
    {boardNavigation}
    <section className="behavior-board" aria-label="状态机编排白板" aria-busy={!!layoutRequest}>
      <header className="behavior-board__heading">{compositionHeader || <>
        <span>{composition?.title || (graph.kind==='base'?'基础状态机':(saveEdge?.name || graph.name || '新的教导'))}</span><span className="behavior-board__count">{graph.nodes.length} 个状态 · {graph.edges.reduce((sum,item)=>sum+(item.sources?.length || 1),0)} 条转换</span>
        {startBehavior}{saveBehavior}</>}
      </header>
      {incoming && <div className="behavior-incoming" role="status">新的教导草案已生成，当前修改仍保留。
        <button type="button" onClick={()=>loadSource(incoming)}>查看新草案</button><button type="button" onClick={()=>setIncoming(null)}>继续编辑</button>
      </div>}
      <div ref={canvasRef} className="behavior-board__canvas" tabIndex={0} aria-label="可平移和缩放的行为画布"
        onPointerMove={pointerMove} onPointerUp={pointerEnd} onPointerCancel={()=>{nodeDrag.current=null;eventDrag.current=null;pan.current=null;cancelConnection();}}
        onPointerDown={event=>{
          if(event.button!==0 || event.target.closest('button,input,select,summary,[data-behavior-node],[data-behavior-edge],[data-behavior-material],[data-composition-node],[data-composition-inspector]'))return;
          if(composition?.onCanvasBackground?.(event,scenePoint(event.clientX,event.clientY))===true)return;
          cancelConnection();
          setMenu(null);setExpandedEdge(null);setSelectedNode(null);pan.current={x:view.x,y:view.y,clientX:event.clientX,clientY:event.clientY};
          event.currentTarget.setPointerCapture(event.pointerId);
        }} onWheel={event=>{if(event.ctrlKey || event.metaKey){event.preventDefault();zoom(event.deltaY<0?1.1:1/1.1);}}}
        onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}
        onKeyDown={event=>{
          if(event.key==='Escape'){event.preventDefault();cancelConnection();setArmed(null);setMenu(null);setExpandedEdge(null);setSelectedNode(null);return;}
          if(event.target!==event.currentTarget)return;
          if(canEdit && (event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='z'){event.preventDefault();undoChange();return;}
          if(event.key==='+' || event.key==='='){event.preventDefault();zoom(1.2);}
          if(event.key==='-'){event.preventDefault();zoom(1/1.2);}
          if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)){
            event.preventDefault();manualView.current=true;setView(previous=>({...previous,x:previous.x+(event.key==='ArrowLeft'?40:event.key==='ArrowRight'?-40:0),
              y:previous.y+(event.key==='ArrowUp'?40:event.key==='ArrowDown'?-40:0)}));
          }
        }}>
        {compositionScene && <div className="behavior-board__composition-world"
          style={{transform:`translate(${view.x}px, ${view.y}px) scale(${view.scale})`}}>
          {compositionScene}
        </div>}
        <div className="behavior-board__world" inert={expandedEdge?'':undefined} aria-hidden={expandedEdge?true:undefined}
          hidden={!showBehavior}
          style={{transform:`translate(${view.x+graphOrigin.x*view.scale}px, ${view.y+graphOrigin.y*view.scale}px) scale(${view.scale})`}}>
          <svg className="behavior-board__connections" aria-hidden="true" style={{overflow:'visible'}}>
            <defs>
              <marker id={`behavior-arrow-${viewId}`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker>
              <marker id={`behavior-arrow-selected-${viewId}`} className="behavior-arrow--selected" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker>
            </defs>
            {decisionGroups.map(group=>{
              const x=group.source.x+(group.right?NODE_WIDTH/2:-NODE_WIDTH/2),tx=group.x+(group.right?-25:25);
              return <g key={group.key} className="behavior-decision-input"><path d={`M ${x} ${group.source.y} C ${(x+tx)/2} ${group.source.y}, ${(x+tx)/2} ${group.y}, ${tx} ${group.y}`} className="behavior-connection-line" vectorEffect="non-scaling-stroke"/>
                <foreignObject x={(x+tx)/2-55} y={Math.max(group.source.y,group.y)+34} width="110" height="26"><span className="behavior-decision-event" title={group.event}>{group.event}</span></foreignObject></g>;
            })}
            {connectionGeometries.map(item=><g key={item.id} data-behavior-connection={item.id} data-behavior-link={item.isLink?'true':undefined}
              data-transition-selected={selected===item.id?'true':'false'}
              className={`${selected===item.id?'is-selected':''}`}>{item.title && <title>{item.title}</title>}
              {item.paths.map((path,index)=><g key={index}>
                {!item.isLink && <path d={path} className="behavior-connection-hit" fill="none"
                  style={{stroke:'transparent',strokeWidth:12,pointerEvents:'stroke',cursor:'pointer'}}
                  onPointerDown={event=>event.stopPropagation()} onClick={event=>{
                    event.stopPropagation();const transition=graphRef.current.edges.find(edge=>edge.id===item.id);
                    if(transition)selectEdge(transition);
                  }}/>}
                <path d={path} className="behavior-connection-line" vectorEffect="non-scaling-stroke"
                  markerEnd={`url(#behavior-arrow-${selected===item.id?'selected-':''}${viewId})`}/>
              </g>)}</g>)}
            {dragPreview && <path className="behavior-port-preview" d={`M ${dragPreview.from.x} ${dragPreview.from.y} L ${dragPreview.x} ${dragPreview.y}`}/>}
          </svg>
          {decisionGroups.map(group=><button key={group.key} type="button" className="behavior-shared-decision" data-behavior-decision={group.key}
            style={{left:group.x-24,top:group.y-24}} aria-label={`配置${ResponsePolicies.modes[group.decision.mode]}`}
            onPointerDown={event=>event.stopPropagation()} onClick={event=>{event.stopPropagation();selectEdge(group.branches[0]);}}><span><small>{ResponsePolicies.modes[group.decision.mode]}</small></span></button>)}
          {graph.nodes.map(node=><div key={node.id} data-behavior-node={node.id}
            data-node-selected={selectedNode===node.id?'true':'false'}
            data-node-running={graph.behaviorGraph?(flowNode===node.id?'true':'false'):!B.isPhaseNode(node) && liveState?.[node.field]===node.value?'true':'false'}
            data-node-physical={!B.isPhaseNode(node) && liveState?.[node.field]===node.value?'true':'false'}
            className={`behavior-state${B.isPhaseNode(node)?' is-phase':''}${!B.isPhaseNode(node) && liveState?.[node.field]===node.value?(graph.behaviorGraph?' is-physical':' is-live'):''}${graph.behaviorGraph && flowNode===node.id?' is-flow-current':''}${selectedNode===node.id?' is-selected':''}`}
            style={{left:node.x-NODE_WIDTH/2,top:node.y-NODE_HEIGHT/2}} role="group"
            aria-label={`${node.label}状态${liveState?.[node.field]===node.value?'，设备当前姿态':''}${graph.behaviorGraph && flowNode===node.id?'，当前流程位置':''}${selectedNode===node.id?'，已选中':''}`}
            tabIndex={0}
            onKeyDown={event=>{
              if(event.target!==event.currentTarget || !['Enter',' '].includes(event.key))return;
              event.preventDefault();
              if(event.shiftKey || connection)selectPort(event,stateEndpoint(node,connection?pointAtPort(connection):{x:node.x+NODE_WIDTH/2,y:node.y}));
              else selectState(node);
            }}
            onPointerDown={event=>startNodeDrag(event,node)} onClick={event=>{
              event.stopPropagation();
              if(ignoreCardClick.current)return;
              if(connection)selectPort(event,stateEndpoint(node,worldPoint(event.clientX,event.clientY)));
              else if(armed)applyMaterial(armed,{node:node.id},{x:node.x,y:node.y});
              else selectState(node);
            }} onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
            {graph.behaviorGraph && (graph.entry===node.id || graph.entries?.includes(node.id) || graph.terminals?.includes(node.id)) && <span className="behavior-state__role" data-behavior-node-role={graph.entry===node.id || graph.entries?.includes(node.id)?'entry':'terminal'}>{graph.entry===node.id?'起点':graph.entries?.includes(node.id)?'外部入口':'结束'}</span>}
            {node.sourceAlternatives?.length>1 && <span className="behavior-state__group">起始姿态</span>}
            <span className="behavior-state__content">
            {renderStateGlyph(node)}
            <span className={`behavior-state__label${node.sourceAlternatives?.length>1?' behavior-state__label--sources':''}`}
              title={node.sourceAlternatives?.length>1?node.sourceAlternatives.map(item=>item.label).join(' / '):node.label}>{node.sourceAlternatives?.length>1?node.sourceAlternatives.map(item=>item.label).join(' / '):node.label}</span>
            </span>
            {canEdit && graph.kind!=='base' && <button type="button" className="behavior-state__menu" aria-label={`${node.label}状态菜单`} onClick={event=>{event.stopPropagation();setMenu(menu===node.id?null:node.id);}}>…</button>}
            {menu===node.id && <div className="behavior-state__popover">
              {graph.behaviorGraph && <><button type="button" onClick={()=>{changeGraph(previous=>({...previous,entry:node.id,terminals:(previous.terminals || []).filter(id=>id!==node.id)}));setMenu(null);}}>设为起点</button>
                {workboardRoot && graph.entry!==node.id && <button type="button" onClick={()=>{
                  if(graph.entries?.includes(node.id) && graph.edges.some(edge=>edge.source===node.id && edge.external_trigger?.event_id==='system.timer')){setError('请先移除此阶段的定时启动；定时不能改为内部等待。');setMenu(null);return;}
                  changeGraph(previous=>({...previous,entries:previous.entries?.includes(node.id)?previous.entries.filter(id=>id!==node.id):[...(previous.entries || []),node.id],terminals:(previous.terminals || []).filter(id=>id!==node.id)}));setMenu(null);}}>{graph.entries?.includes(node.id)?'取消外部入口':'设为外部入口'}</button>}
                <button type="button" disabled={graph.entry===node.id} onClick={()=>{changeGraph(previous=>({...previous,terminals:previous.terminals?.includes(node.id)?previous.terminals.filter(id=>id!==node.id):[...(previous.terminals || []),node.id]}));setMenu(null);}}>{graph.terminals?.includes(node.id)?'取消结束':'设为结束'}</button></>}
              <button type="button" onClick={()=>removeNode(node)}>删除</button></div>}
            {canEdit && graph.kind!=='base' && selectedNode===node.id && <button type="button" className="behavior-state__connect"
              aria-label={connection?'取消连线':`从${node.label}连线`} title={connection?'取消连线':'点击后选择目标状态'}
              onPointerDown={event=>event.stopPropagation()} onClick={event=>{
                event.stopPropagation();
                if(connection)cancelConnection();
                else selectPort(event,stateEndpoint(node,{x:node.x+NODE_WIDTH/2,y:node.y}));
              }}>{connection?'×':'连线'}</button>}
            {canEdit && graph.kind!=='base' && <svg className={`behavior-state__boundary${connection?.kind==='state' && connection.id===node.id?' is-connecting':''}`}
              width={NODE_WIDTH} height={NODE_HEIGHT} aria-hidden="true">
              <rect x="0" y="0" width={NODE_WIDTH} height={NODE_HEIGHT} rx="12"
                data-behavior-port={node.id} data-port-kind="state"
                onPointerDown={event=>{
                  if(armed){event.stopPropagation();return;}
                  startPort(event,stateEndpoint(node,worldPoint(event.clientX,event.clientY)));
                }}
                onClick={event=>{if(!armed)selectPort(event,stateEndpoint(node,worldPoint(event.clientX,event.clientY)));}}>
                <title>拖动边缘连线，拖动内部移动状态</title>
              </rect>
            </svg>}
          </div>)}
          {graph.edges.map(item=>renderTransition(item))}
          {graph.materials.map(material=><div key={material.id} data-behavior-material={material.id} className="behavior-loose" style={{left:material.x,top:material.y}}
            onDragOver={event=>event.preventDefault()} onDrop={dropMaterial} onClick={event=>{event.stopPropagation();if(armed)applyMaterial(armed,{material:material.id},{x:material.x,y:material.y});}}>
            <BehaviorCapabilityCard item={material} value={{params:material.params}} loose disabled={!canEdit}
              onChange={next=>changeGraph(previous=>{Object.assign(previous.materials.find(row=>row.id===material.id),next);return previous;})}
              onChoose={item=>chooseMaterial({...item,material_id:material.id})}
              onDragStart={(event,item)=>startMaterialDrag(event,{...item,material_id:material.id})}
              onRemove={()=>changeGraph(previous=>({...previous,materials:previous.materials.filter(row=>row.id!==material.id)}))}/>
          </div>)}
        </div>
        {showBehavior && expandedEdge && graph.edges.some(item=>item.id===expandedEdge) && presentDialog(<div ref={focusLayerRef}
          className="behavior-board__focus-layer" role="dialog" aria-label="编辑转换" tabIndex={-1}
          onPointerDown={event=>event.stopPropagation()} onWheel={event=>event.stopPropagation()}
          onKeyDown={event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();setExpandedEdge(null);canvasRef.current?.focus({preventScroll:true});}}}>
          <div className="behavior-board__focus-backdrop" aria-hidden="true" onClick={()=>setExpandedEdge(null)}/>
          <div ref={focusContentRef} className={`behavior-board__focus-content${armed && armed.kind!=='state'?' is-drop-ready':''}`} style={focusPosition}
            onClick={event=>{if(event.target===event.currentTarget)setExpandedEdge(null);}}>
            {renderTransition(graph.edges.find(item=>item.id===expandedEdge),{focused:true})}
          </div>
        </div>)}
        {compositionInspector && presentDialog(<div className="behavior-board__composition-inspector" data-composition-inspector="true"
          onPointerDown={event=>event.stopPropagation()} onWheel={event=>event.stopPropagation()}>
          {compositionInspector}
        </div>)}
        <div className="behavior-board__tools" role="group" aria-label="画布工具" onPointerDown={event=>event.stopPropagation()}>
          <button type="button" onClick={organize} disabled={!!layoutRequest} aria-label="自动整理白板">整理</button>
          <button type="button" onClick={()=>zoom(1/1.2)} aria-label="缩小白板">−</button>
          <button type="button" onClick={()=>{manualView.current=!!composition;fit();}} aria-label="适应完整状态机" title="适应画布">适应画布</button>
          <button type="button" onClick={()=>zoom(1.2)} aria-label="放大白板">＋</button>
        </div>
        {(error || armed) && <div className={`behavior-notice${error?' behavior-notice--error':''}`} role={error?'alert':'status'}>
          <span>{error || notice || '选择放置位置'}</span>{armed && <button type="button" onClick={()=>{setArmed(null);setNotice('');}}>取消</button>}
        </div>}
      </div>
    </section>
    </div>
  </section>;
}
window.BehaviorWorkspace=BehaviorWorkspace;
