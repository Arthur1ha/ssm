/* A mirrored label lets CJK, Latin and mixed titles use their actual width. */
function WorkspaceTitle({name,onRename,disabled=false,label='行为名称'}) {
  const [value,setValue]=React.useState(name || '');
  const cancelled=React.useRef(false);
  React.useEffect(()=>setValue(name || ''),[name]);
  const finish=()=>{
    if(cancelled.current){cancelled.current=false;return;}
    const next=value.trim();
    if(next && next!==name)onRename?.(next);
    setValue(next || name || '');
  };
  return <span className="workspace-title" title={name}>
    <span className="workspace-title__measure" aria-hidden="true">{value || ' '}</span>
    <input aria-label={label} value={value} size={1} maxLength={120} disabled={disabled}
      onChange={event=>setValue(event.target.value)} onBlur={finish}
      onKeyDown={event=>{
        if(event.key==='Enter'){event.preventDefault();event.currentTarget.blur();}
        if(event.key==='Escape'){event.preventDefault();event.stopPropagation();cancelled.current=true;setValue(name || '');event.currentTarget.blur();}
      }}/>
  </span>;
}
window.WorkspaceTitle=WorkspaceTitle;

/* Editing a definition patches its own relationship. Its neighbours are the
 * current board context, never additional definitions to submit or execute. */
function behaviorBoardUpdateDefinition(graph,id,definition,{B,card,catalog,uid}) {
  // Only a selected trainable control may acquire a user-owned overlay.
  if(graph.kind==='base' && !graph.edges.find(item=>item.id===id)?.base_source_transition_id)return graph;
  const original=graph.edges.find(item=>item.id===id);if(!original || original.readOnly)return graph;
  if(graph.kind==='base'){
    return {...graph,dirty:true,edges:graph.edges.map(item=>item.id===id?{...item,definition:B.copy(definition),editing:true,dirty:true,controlOriginal:B.copy(item.controlOriginal || item)}:item)};
  }
  const signature=value=>JSON.stringify((value?.steps || []).map(step=>[step.transition_ids,step.goal_state]));
  const structural=signature(original.definition)!==signature(definition);
  const nodes=[...graph.nodes],oldPath=[original.source,...(original.via || []),original.target]
    .map(nodeId=>nodes.find(node=>node.id===nodeId)).filter(Boolean);
  const firstSpec=B.stepEdges(definition.steps?.[0],catalog)[0];
  let source=original.sources?nodes.find(node=>node.field===firstSpec?.state_field && node.value===firstSpec?.src)
    :nodes.find(node=>node.id===original.source);
  const findState=(state,near)=>{
    if(!state)return null;
    let node=oldPath.find(row=>row.field===state.field && row.value===state.value)
      || nodes.find(row=>row.field===state.field && row.value===state.value);
    if(!node){node=B.nodeFor(card,catalog,state.field,state.value,uid('state'),(near?.x || 120)+280,near?.y || 230);
      node.editorOwner=id;nodes.push(node);}
    return node;
  };
  // An event is only an observation. Its first action supplies the declared
  // entry and completion states when no ports have been connected yet.
  if(!source && firstSpec)source=findState({field:firstSpec.state_field,value:firstSpec.src},original.position);
  let target=original.target,via=original.via || [],completionTarget=original.completionTarget;
  if(structural && source && graph.behaviorGraph){
    const end=B.stepEnd(definition.steps[definition.steps.length-1],catalog);
    const running=B.stepExecution(definition.steps[definition.steps.length-1],catalog);
    const existing=nodes.find(node=>node.id===original.target);
    const displayRunning=existing && running && end && existing.field===running.field && existing.value===running.value
      && (running.field!==end.field || running.value!==end.value);
    if(!end && original.completionTarget && original.completionTarget!==original.target){
      target=original.completionTarget;completionTarget=target;
    }else if(displayRunning){
      completionTarget=findState(end,source)?.id || original.completionTarget;
    }else if(end && (!existing || existing.field!==end.field || existing.value!==end.value)){
      target=findState(end,source)?.id || original.target;
      completionTarget=target;
    }else{
      completionTarget=target;
    }
    via=[];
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
    ...(!original.source && source?.id===target?{completion:'finish'}:{}),
    editing:true,dirty:true,base:false,
    ...(graph.kind==='base'?{controlOriginal:B.copy(original.controlOriginal || original)}:{})};
  const edges=graph.edges.map(item=>item.id===id?edited:item);
  const used=new Set(edges.flatMap(item=>[item.source,item.target,item.completionTarget,...(item.via || [])]));
  const displacedTerminal=structural && graph.behaviorGraph && target!==original.target
    && graph.terminals?.includes(original.target) && !used.has(original.target)
    && graph.entry!==original.target && !graph.entries?.includes(original.target);
  if(displacedTerminal && !edited.behavior)edited.completion='finish';
  return {...graph,nodes:nodes.filter(node=>(node.editorOwner!==id || used.has(node.id))
      && (!displacedTerminal || node.id!==original.target)
      && (!(original.completionTarget && original.completionTarget!==original.target && node.id===original.target) || used.has(node.id))),edges,
    ...(displacedTerminal?{terminals:graph.terminals.filter(key=>key!==original.target)}:{}),
    ...(graph.behaviorGraph && !graph.entry && source?{entry:source.id}:{}),
    kind:graph.kind==='base'?'base':'draft',dirty:true};
}

/* One behavior editor shared by robot and lamp. Only a transition's triangle
 * calls onExecute; all other gestures edit a draft or the camera. */
function BehaviorWorkspace({card,catalog,record,proposal,liveState,runFacts = [],controlReceipt=null,canEdit = false,busy = false,
  onSave,onExecute,onSelection,onDraftChange,workspaceRequest,boardNavigation,onDirtyChange,onControl,
  baseControlEdits=[],baseControlsReady=true,onSaveBaseControl,onRemoveBaseControl,
  velocityControl,controlContext={},composition=null,instanceId,active=true,behaviorRecords=[],onOpenBehavior,workboardRoot=false}) {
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
  const [baseViewChoices,setBaseViewChoices]=useState({});
  const [expandedEdge,setExpandedEdge] = useState(null);
  const [selectedDecision,setSelectedDecision] = useState(null);
  // Empty action rows belong to this editor, never to an executable definition.
  const [pendingActions,setPendingActions] = useState({});
  const pendingActionsRef=useRef(pendingActions);pendingActionsRef.current=pendingActions;
  const hasPendingActions=Object.keys(pendingActions).length>0;
  const discardPendingAction=id=>setPendingActions(previous=>{const next={...previous};delete next[id];return next;});
  useEffect(()=>setPendingActions(previous=>{
    const next=Object.fromEntries(Object.entries(previous).filter(([id])=>graph.edges.some(edge=>edge.id===id)));
    return Object.keys(next).length===Object.keys(previous).length?previous:next;
  }),[graph.edges]);
  const [conditionEditor,setConditionEditor] = useState(null);
  const [fixedChoice,setFixedChoice] = useState(null);
  const decisionFocusId=selectedDecision?graph.edges.find(item=>item.definition && B.decisionKey(item.source,item.definition.trigger)===selectedDecision)?.id:null;
  useEffect(()=>{if(selectedDecision && !decisionFocusId)setSelectedDecision(null);},[selectedDecision,decisionFocusId]);
  useEffect(()=>setConditionEditor(null),[expandedEdge]);
  useEffect(()=>setFixedChoice(null),[expandedEdge]);
  const [selectedNode,setSelectedNode] = useState(null);
  useEffect(()=>{if(selected!==null)setSelectedNode(null);else setExpandedEdge(null);},[selected]);
  useEffect(()=>{
    if(selectedNode && !graph.nodes.some(node=>node.id===selectedNode))setSelectedNode(null);
  },[graph.nodes,selectedNode]);
  const [tab,setTab] = useState('states');
  const [collapsed,setCollapsed] = useState(()=>window.innerWidth<=700);
  useEffect(()=>{if(compact)setCollapsed(true);},[compact]);
  const [shelfValues,setShelfValues] = useState({});
  const [armed,setArmed] = useState(null);
  const [connection,setConnection] = useState(null);
  const [menu,setMenu] = useState(null);
  const [notice,setNotice] = useState('');
  const [error,setError] = useState('');
  const [completedControl,setCompletedControl] = useState(null);
  const seenControlCompletion=useRef(null);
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
  const [placementRevision,setPlacementRevision]=useState(0);
  const [dragPreview,setDragPreview] = useState(null);
  const undo = useRef([]), nodeDrag = useRef(null), eventDrag = useRef(null), pan = useRef(null), portDrag = useRef(null);
  const ignoreCardClick=useRef(false);
  const manualView = useRef(false), canvasRef = useRef(null), cardRefs = useRef(new Map()), focusLayerRef=useRef(null), focusContentRef=useRef(null);
  const [focusSize,setFocusSize]=useState({width:0,height:0});
  useLayoutEffect(()=>{
    const element=focusContentRef.current;if(!active || !showBehavior || !(expandedEdge || selectedDecision) || !element)return;
    const measure=()=>setFocusSize(previous=>{
      const body=element.querySelector('.behavior-editor-body');
      const width=element.offsetWidth,height=Math.max(element.offsetHeight,element.scrollHeight)
        +(body?Math.max(0,body.scrollHeight-body.clientHeight):0);
      if(!width || !height)return previous;
      return previous.width===width && previous.height===height?previous:{width,height};
    });
    measure();
    if(typeof ResizeObserver==='undefined')return;
    const observer=new ResizeObserver(measure);observer.observe(element);return()=>observer.disconnect();
  },[expandedEdge,selectedDecision,showBehavior,viewport.width,viewport.height,active]);
  useEffect(()=>{
    if(!active || !showBehavior || !(expandedEdge || selectedDecision))return;
    focusLayerRef.current?.focus({preventScroll:true});
    const closeOnEscape=event=>{
      if(event.key!=='Escape')return;
      if(event.target.closest?.('[data-behavior-color-panel]'))return;
      event.preventDefault();event.stopPropagation();setExpandedEdge(null);setSelectedDecision(null);
      canvasRef.current?.focus({preventScroll:true});
    };
    window.addEventListener('keydown',closeOnEscape,true);
    return()=>window.removeEventListener('keydown',closeOnEscape,true);
  },[expandedEdge,decisionFocusId,showBehavior,active]);
  const lastExternal = useRef(''), catalogKey = useRef(''), idCounter = useRef(0),ignorePortClick=useRef(false);
  const handledRequest=useRef(null);
  const pendingSaveEdge=useRef(null);
  const layoutCache=useRef({cards:new Map(),routes:new Map(),suspendRouting:true});
  const layoutGeneration=useRef(0);
  const layoutStructure=useRef(null),layoutMeasurements=useRef(''),layoutGeometry=useRef(null),layoutPlacement=useRef(0),layoutFailure=useRef(null);
  const [layoutRequest,setLayoutRequest]=useState(null);
  const cancelAutoLayout=()=>{
    layoutGeneration.current++;layoutCache.current.suspendRouting=false;setLayoutRequest(null);
  };
  const stepMemory=useRef({steps:[],tokens:[],variants:new Map(),counter:0});
  const callbacks=useRef({onSave,onExecute,onSelection,onDraftChange,onSaveBaseControl,onRemoveBaseControl});
  callbacks.current={onSave,onExecute,onSelection,onDraftChange,onSaveBaseControl,onRemoveBaseControl};
  const selectionFor=(item,first)=>first || item?.teaching_id?{
    ...(first?{id:first,transition_id:first}:{}),
    ...(item?.teaching_id?{teaching_id:item.teaching_id}:{}),...(item?.proposal_id?{proposal_id:item.proposal_id}:{}),
  }:null;
  const edge = graph.edges.find(item=>item.id===selected) || null;
  const editingEdge=edge && (graph.kind!=='base' || edge.editing)?edge:null;
  const teachingEdit=graph.kind!=='base';
  const baseEditorItem=item=>{
    if(!item || graphRef.current.kind!=='base' || layoutRequest || layoutCache.current.suspendRouting)return null;
    if(item.base_source_transition_id)return item;
    let choice=(item.alternatives || []).find(option=>option.id===baseViewChoices[item.id]) || B.baseControlChoice(item);
    const saved=baseControlEdits.find(edit=>edit.source_transition_id===choice?.controlTransition.id)
      || (!baseViewChoices[item.id] && baseControlEdits.find(edit=>item.alternatives?.some(option=>option.id===edit.source_transition_id)));
    if(saved)choice=item.alternatives.find(option=>option.id===saved.source_transition_id) || choice;
    if(!choice?.controlSpec?.trainable || !choice.definition || choice.controlTransition.velocity_control)return null;
    const savedGraph=saved?.record?.definition?.graph;
    const savedEdge=savedGraph?.transitions.find(row=>row.source===savedGraph.entry);
    const definition=savedEdge?B.reusableDefinition(B.definitionFor(savedEdge.steps || [])):B.reusableDefinition(choice.definition);
    const entryPolicy=saved?.policies?.find(policy=>policy.desired_status!=='removed' && policy.definition?.candidates?.some(candidate=>candidate.teaching_id===saved.record.teaching_id));
    return {...item,...B.recordIdentity(saved?.record),definition,name:saved?.record?.name || choice.label,
      response_trigger:B.copy(entryPolicy?.definition?.trigger || savedEdge?.trigger || null),
      conditions:B.copy(savedEdge?.conditions || []),completion:savedEdge?.completion || 'finish',
      base_source_transition_id:choice.controlTransition.id,base_record:saved?.record || null,base_board:saved?.board || null,
      base_transition_id:savedEdge?.id || 'control_transition',controlOriginal:B.copy(item),
      editing:!!saved,dirty:false};
  };
  useEffect(()=>{
    if(!baseControlsReady || layoutRequest || layoutCache.current.suspendRouting || graphRef.current.kind!=='base')return;
    setGraph(previous=>{
      let changed=false;
      const edges=previous.edges.map(item=>{
        if(pendingActionsRef.current[item.id] || item.base_source_transition_id && item.dirty)return item;
        const original=item.controlOriginal || item,projected=baseEditorItem(original);
        if(projected?.base_record){
          if(item.base_source_transition_id===projected.base_source_transition_id && item.base_record?.revision===projected.base_record.revision)return item;
          changed=true;return projected;
        }
        if(item.base_source_transition_id){changed=true;return original;}
        return item;
      });
      return changed?{...previous,edges}:previous;
    });
  },[baseControlEdits,baseControlsReady,catalog,graph.nodes,layoutRequest,baseViewChoices,pendingActions]);
  const saveEdge=teachingEdit?graph.edges.find(item=>item.definition && !item.readOnly)
    :edge?.dirty?baseEditorItem(edge):graph.edges.find(item=>item.base_source_transition_id && item.dirty);
  const actionMaterials=[...capabilities.actions,...capabilities.skills];
  const tabs = [{id:'states',label:'状态'},{id:'events',label:'事件'},{id:'actions',label:'动作'}];
  const uid = prefix => {
    let id;do{id=`${prefix}_${++idCounter.current}`;}
    while([...graphRef.current.nodes,...graphRef.current.edges,...graphRef.current.materials].some(item=>item.id===id));
    return id;
  };
  const cancelConnection=()=>{portDrag.current=null;setConnection(null);setDragPreview(null);setNotice('');setError('');};
  const endpointIssues=(item,nodes=graph.nodes)=>{
    if(item?.base_source_transition_id){
      const declared=item.alternatives?.find(choice=>choice.id===item.base_source_transition_id)?.controlSpec;
      const first=B.stepEdges(item.definition?.steps?.[0],catalog);
      return declared && first.some(spec=>spec.state_field===declared.state_field && spec.src===declared.src)?[]:['动作不能从原转换的输入状态执行。'];
    }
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
      return graph.nodes.some(node=>node.loose && !connected.has(node.id))?['还有未连接的状态，请连接到当前状态图或删除。']:[];
    }
    const issues=[];
    const connected=new Set(graph.edges.flatMap(row=>[row.source,row.target,row.completionTarget,...(row.via || [])]));
    if(graph.nodes.some(node=>!connected.has(node.id)))issues.push('还有未连接的状态，请连接到当前状态图或删除。');
    return issues;
  };
  const issuesFor = item => item?.readOnly ? ['这是设备反馈，不能作为动作执行。'] : item?.behavior?['引用行为不能单独执行此转换。'] : [
    ...(pendingActions[item?.id]?['请选择新增动作，或移除空白动作行。']:[]),
    ...(item?.awaitingEventSelection?['请选择要等待的事件。']:[]),
    ...B.definitionIssues(item?.response_trigger?{...item.definition,trigger:item.response_trigger}:item?.definition,catalog),
    ...endpointIssues(item),...(graph.behaviorGraph?[]:graphIssues(item))];
  const layoutFor = (item=graphRef.current.edges.find(row=>row.definition)) => {
    const current=graphRef.current;
    if(current.behaviorGraph){
      return {nodes:current.nodes.map(({id,field,value,x,y})=>({id,field,value,x,y})),
        edges:current.edges.filter(row=>row.definition && !row.readOnly).map(row=>{
          const placement=layoutCache.current.cards.get(row.id) || {};
          const result={id:row.id,...(row.completionTarget && row.completionTarget!==row.target?{executionTarget:row.target}:{})};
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
    dirty:!!(pendingActions[item?.id] || (graphRef.current.kind==='base'?item?.dirty:graphRef.current.dirty || item?.dirty)),
    layout:layoutFor(item),complete:!issuesFor(item).length,issues:issuesFor(item)});
  const baseControlPayload=item=>{
    const first=B.stepEdges(item.definition.steps[0],catalog)[0],end=B.stepEnd(item.definition.steps[item.definition.steps.length-1],catalog);
    const previous=item.base_record?.definition;
    const flow=B.copy(previous?.graph || {entry:'control_start',terminals:['control_end'],
      nodes:[{id:'control_start',field:first?.state_field,value:first?.src},{id:'control_end',field:end?.field,value:end?.value}],transitions:[]});
    const original=flow.transitions.find(row=>row.id===item.base_transition_id);
    const target=original?.target || 'control_end',trigger=B.copy(item.response_trigger || null);
    const transition={...original,id:item.base_transition_id || 'control_transition',source:original?.source || flow.entry,target,
      trigger:trigger?.event_id==='system.timer'?null:trigger,steps:B.copy(item.definition.steps),
      conditions:B.copy(item.conditions || []),completion:item.completion || 'finish'};
    flow.transitions=original?flow.transitions.map(row=>row.id===original.id?transition:row):[transition];
    flow.nodes=flow.nodes.map(node=>node.id===transition.source?{...node,field:first?.state_field,value:first?.src}
      :node.id===target?{...node,field:end?.field,value:end?.value}:node);
    const definition={...B.reusableDefinition(previous || B.definitionFor([])),steps:[],graph:flow};
    const issues=B.definitionIssues(definition,catalog,behaviorRecords);
    if(pendingActions[item.id])issues.push('请选择新增动作，或移除空白动作行。');
    return {source_transition_id:item.base_source_transition_id,name:item.name,definition,
      teaching_id:item.base_record?.teaching_id || null,board_id:item.base_board?.board_id || null,
      external_trigger:trigger,layout:B.copy(item.base_record?.layout || {nodes:[],edges:[]}),
      expected_revision:item.base_record?.revision || 0,board_revision:item.base_board?.revision || 0,
      complete:!issues.length,issues};
  };
  const wholePayload=()=>{
    const current=graphRef.current,definition=B.graphDefinition(current),issues=B.definitionIssues(definition,catalog,behaviorRecords);
    if(hasPendingActions)issues.push('请选择新增动作，或移除空白动作行。');
    if(current.edges.some(item=>item.awaitingEventSelection))issues.push('请选择要等待的事件。');
    return {...current.behaviorIdentity,name:current.name || '新的行为',definition,layout:layoutFor(),
      dirty:!!current.dirty || hasPendingActions,complete:!issues.length,issues};
  };
  const saveIssues=graph.behaviorGraph?wholePayload().issues:teachingEdit?graph.edges.filter(row=>row.definition && !row.readOnly).flatMap(issuesFor)
    :graph.edges.filter(item=>item.base_source_transition_id && item.dirty).flatMap(item=>[...issuesFor(item),...baseControlPayload(item).issues]);
  if(hasPendingActions && !saveIssues.some(issue=>issue.includes('新增动作')))saveIssues.push('请选择新增动作，或移除空白动作行。');
  if(teachingEdit && !workboardRoot && B.actionCount(graph.behaviorGraph?B.graphDefinition(graph):saveEdge?.definition,behaviorRecords)<2)
    saveIssues.push('单个动作请直接放在任务编排中；行为库用于多动作流程。');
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
    if(next)loaded.name=next.name || next.after?.name || '新的行为';
    const main=next ? loaded.edges.find(item=>item.definition):null;
    loaded.reusable=!!loaded.behaviorGraph || !!main?.definition?.reusable;
    const savedLayout=next?.layout || next?.after?.layout;
    const hasLayout=behaviorBoardHasLayout(loaded,savedLayout);
    layoutStructure.current=hasLayout?behaviorBoardStructureKey(loaded):null;
    layoutMeasurements.current='';
    layoutGeometry.current=behaviorBoardGeometryKey(loaded);
    layoutFailure.current=null;
    layoutCache.current.suspendRouting=!hasLayout;
    setLayoutRequest(hasLayout ? null : {id:++layoutGeneration.current,markDirty:false});
    graphRef.current=loaded;
    setGraph(loaded);setPendingActions({});setSelectedDecision(null);setBaseViewChoices({});setSelected(main?.id || null);setSelectedNode(null);setExpandedEdge(null);setConditionEditor(null);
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
      if (changingDevice || !graphRef.current.dirty && !Object.keys(pendingActionsRef.current).length) loadSource(source);
      else setNotice('设备能力已更新，草案已保留，请检查后再确认。');
    }
    if (lastExternal.current===externalIdentity) return;
    lastExternal.current=externalIdentity;
    if(!initial && source){
      const identity=B.recordIdentity(source),definition=source.definition || source.after?.definition;
      const current=graphRef.current;
      if(current.behaviorGraph && definition?.graph){
        if(pendingSaveEdge.current?.saving)return;
        if(current.dirty || Object.keys(pendingActionsRef.current).length){setIncoming(source);return;}
        loadSource(source);return;
      }
      const matching=current.edges.find(item=>item.editing && (
        identity.teaching_id && item.teaching_id===identity.teaching_id
        || identity.proposal_id && item.proposal_id===identity.proposal_id
        || item.id===pendingSaveEdge.current?.id && (pendingSaveEdge.current.proposal_id===identity.proposal_id
          || JSON.stringify(item.definition)===JSON.stringify(definition))));
      if(matching && definition){
        if(pendingSaveEdge.current?.saving)return;
        if(pendingActionsRef.current[matching.id]){setIncoming(source);return;}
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
    if (!initial && (graphRef.current.dirty || Object.keys(pendingActionsRef.current).length) && source) setIncoming(source);
    else if (!initial) loadSource(source);
  },[card?.unit_id,catalog?.hash,externalIdentity,loadSource]);

  useEffect(() => {
    // Editing a base relationship supplies that relationship, never the other
    // independent controls on the base board, as the conversational draft.
    const draftEdge=graph.kind==='base' ? (editingEdge?.dirty || pendingActions[editingEdge?.id] ? editingEdge
      : hasPendingActions?baseEditorItem(graph.edges.find(item=>pendingActions[item.id])):null) : saveEdge;
    const payload=graph.behaviorGraph ? {...wholePayload(),workspace_kind:graph.kind}
      : draftEdge ? {...payloadFor(draftEdge),workspace_kind:graph.kind,
      complete:!issuesFor(draftEdge).length && !graph.materials.length,
      issues:[...issuesFor(draftEdge),...(graph.materials.length ? ['还有未连接的组件，请先连接或删除。'] : [])]}
      : graph.kind==='base' ? null
      : {definition:null,name:graph.name || '新的行为',dirty:!!graph.dirty,complete:false,issues:[]};
    const allowed=new Set([graph.entry,...(graph.entries || [])]);
    const externalEntries=(graph.external_entries || []).filter(entry=>entry.automatic_start && entry.trigger?.event_id!=='system.timer'
      && allowed.has(entry.entry_node));
    const entries=new Map(externalEntries.map(entry=>[B.decisionKey(entry.entry_node,entry.trigger),B.copy(entry)]));
    for(const edge of graph.edges.filter(edge=>edge.external_trigger))entries.set(B.decisionKey(edge.source,edge.external_trigger),
      {entry_node:edge.source,trigger:B.copy(edge.external_trigger)});
    callbacks.current.onDraftChange?.(payload && workboardRoot?{...payload,external_entries:[...entries.values()]}:payload);
  },[graph,selected,catalog,sizes,pendingActions,active]);
  useEffect(()=>{
    // Keep chat scope in step with the board after deselection, deletion,
    // undo and saved identity changes. Opened records keep their edit scope
    // even while the user focuses a state or the canvas.
    const item=edge || saveEdge;
    const definition=item?.sources?B.baseControlChoice(item,liveState)?.definition:item?.definition;
    const first=definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(selectionFor(item,first));
  },[graph,selected,catalog,liveState]);
  useEffect(()=>{onDirtyChange?.(!!graph.dirty || hasPendingActions);},[graph.dirty,hasPendingActions,onDirtyChange]);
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
        const id=entry.target.dataset.behaviorLayoutId || entry.target.dataset.behaviorEdge;
        const rotated=entry.target.dataset.layoutRotated==='true';
        const width=rotated?Math.ceil((entry.target.offsetWidth+entry.target.offsetHeight)/Math.SQRT2):entry.target.offsetWidth;
        const height=rotated?width:entry.target.offsetHeight;
        if(!id || width<=0 || height<=0 || previous[id]?.width===width && previous[id]?.height===height)continue;
        next={...next,[id]:{width,height}};
      }
      return next;
    }));cardRefs.current.forEach(element=>observer.observe(element));return()=>observer.disconnect();
  },[graph.edges,graph.nodes.length,graph.materials,graph.decisions,layoutRequest]);

  const statePortPoint=(node,side)=>({x:node.x+(side==='left'?-NODE_WIDTH/2:side==='right'?NODE_WIDTH/2:0),y:node.y+(side==='top'?-NODE_HEIGHT/2:side==='bottom'?NODE_HEIGHT/2:0)});
  // Every scene change uses the same layout lifecycle. Explicit arrangement
  // may move the whole board; edit-time repairs retain existing free positions.
  useEffect(()=>{
    if(!layoutRequest)return;
    let cancelled=false;
    const timer=setTimeout(async()=>{
      const current=graphRef.current;
      try{
        const result=await behaviorBoardAutoLayout(current,sizes,NODE_WIDTH,NODE_HEIGHT,
          {cache:layoutCache.current,preservePositions:!!layoutRequest.preservePositions});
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
        layoutStructure.current=behaviorBoardStructureKey(next);
        layoutMeasurements.current=behaviorBoardMeasurementKey(next,sizes);
        layoutGeometry.current=behaviorBoardGeometryKey(next);
        layoutPlacement.current=placementRevision;layoutFailure.current=null;
        graphRef.current=next;if(!layoutRequest.preservePositions)manualView.current=false;setGraph(next);setLayoutRequest(null);
        if(layoutRequest.markDirty)setNotice('画布已整理，行为动作没有执行。');
      }catch(error){
        if(!cancelled && layoutGeneration.current===layoutRequest.id){
          layoutFailure.current=JSON.stringify([behaviorBoardStructureKey(current),
            behaviorBoardMeasurementKey(current,sizes),behaviorBoardGeometryKey(current),placementRevision]);
          setLayoutRequest(null);setError('画布整理失败，请点击“整理”重试。');
        }
      }
    },80);
    return()=>{cancelled=true;clearTimeout(timer);};
  },[layoutRequest,sizes]);
  const scene=useMemo(()=>behaviorBoardSceneLayout(graph,sizes,layoutCache.current,NODE_WIDTH,NODE_HEIGHT),
    [graph.nodes,graph.edges,graph.links,graph.materials,graph.decisions,graph.behaviorGraph,sizes]);
  const geometries=scene.geometries;
  const decisionGroups=useMemo(()=>scene.decisions.map(group=>{
    const trigger=group.decision.trigger || group.branches[0]?.external_trigger;
    return {...group,event:trigger?behaviorTransitionEventLabel(null,{trigger},catalog):'自动继续'};
  }),[scene.decisions,catalog]);
  const connectionGeometries=useMemo(()=>{
    return [...geometries.filter(item=>item.id!==selected),...geometries.filter(item=>item.id===selected)];
  },[geometries,selected]);
  const structureKey=behaviorBoardStructureKey(graph);
  const measurementKey=behaviorBoardMeasurementKey(graph,sizes);
  const geometryKey=behaviorBoardGeometryKey(graph);
  useEffect(()=>{
    if(graphRef.current!==graph || layoutRequest)return;
    const structureChanged=layoutStructure.current!==structureKey;
    const measurementsChanged=layoutMeasurements.current!==measurementKey;
    const geometryChanged=layoutGeometry.current!==geometryKey;
    const placementChanged=layoutPlacement.current!==placementRevision;
    if(!structureChanged && (!(measurementsChanged || geometryChanged || placementChanged) || !scene.needsArrangement)){
      layoutMeasurements.current=measurementKey;layoutGeometry.current=geometryKey;layoutPlacement.current=placementRevision;return;
    }
    if(nodeDrag.current || eventDrag.current || portDrag.current)return;
    if(layoutFailure.current===JSON.stringify([structureKey,measurementKey,geometryKey,placementRevision]))return;
    if(!graph.nodes.length && !graph.edges.length && !graph.materials.length){
      layoutStructure.current=structureKey;layoutMeasurements.current=measurementKey;layoutGeometry.current=geometryKey;layoutPlacement.current=placementRevision;return;
    }
    setLayoutRequest({id:++layoutGeneration.current,markDirty:false,preservePositions:true});
  },[graph,structureKey,measurementKey,geometryKey,placementRevision,scene.needsArrangement,layoutRequest]);
  const graphBounds=scene.bounds;
  const compositionLayout=composition?.layout?.({graphBounds,view,viewport}) || {};
  const origin=compositionLayout.graphOrigin || composition?.graphOrigin;
  const graphOrigin={x:Number.isFinite(origin?.x)?origin.x:0,y:Number.isFinite(origin?.y)?origin.y:0};
  const compositionBounds=compositionLayout.bounds || composition?.bounds;
  const focusedDecisionEdge=selectedDecision?graph.edges.find(item=>item.definition && B.decisionKey(item.source,item.definition.trigger)===selectedDecision):null;
  const focusedDecision=focusedDecisionEdge?B.responseDecision(graph,focusedDecisionEdge):null;
  const decisionGeometry=decisionGroups.find(group=>group.key===selectedDecision);
  const focusGeometry=focusedDecision?(decisionGeometry?{x:decisionGeometry.x-decisionGeometry.width/2,y:decisionGeometry.y-decisionGeometry.height/2,width:decisionGeometry.width,height:decisionGeometry.height}
    :geometries.find(item=>item.id===focusedDecisionEdge.id)):geometries.find(item=>item.id===expandedEdge);
  const focusPlacement=(()=>{
    if(!focusGeometry)return {style:{}};
    const canvas=canvasRef.current?.getBoundingClientRect();
    const anchor={x:view.x+(focusGeometry.x+graphOrigin.x)*view.scale+(compact?canvas?.left || 0:0),
      y:view.y+(focusGeometry.y+graphOrigin.y)*view.scale+(compact?canvas?.top || 0:0),
      width:focusGeometry.width*view.scale,height:focusGeometry.height*view.scale};
    const placement=behaviorBoardEditorPlacement(anchor,{...focusSize,width:420},
      compact?{width:window.innerWidth,height:window.innerHeight}:viewport,{compact});
    // A short canvas can have less room than the editor's header and actions.
    // Use the viewport in that case, while keeping the same label as anchor.
    if(!compact && placement.style.maxHeight<260 && canvas && window.innerHeight>viewport.height){
      return {...behaviorBoardEditorPlacement({...anchor,x:anchor.x+canvas.left,y:anchor.y+canvas.top},
        {...focusSize,width:420},{width:window.innerWidth,height:window.innerHeight}),portal:true};
    }
    return placement;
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
    setSelectedDecision(null);setSelected(item.id);
    if(expand)setExpandedEdge(item.id);else if(expandedEdge!==item.id)setExpandedEdge(null);
    setSelectedNode(null);setMenu(null);setNotice('');
    const authored=graphRef.current.kind==='base'?baseEditorItem(item):null;
    const definition=authored?.definition || (item.sources?B.baseControlChoice(item,liveState)?.definition:item.definition);
    const first=definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(selectionFor(item,first));
  };
  const selectDecision=item=>{
    manualView.current=true;cancelConnection();
    const decision=B.responseDecision(graphRef.current,item);
    setSelectedDecision(decision.key);setSelected(null);setExpandedEdge(null);setSelectedNode(null);setMenu(null);setNotice('');
    callbacks.current.onSelection?.(null);
  };
  const closeEditor=()=>{setExpandedEdge(null);setSelectedDecision(null);canvasRef.current?.focus({preventScroll:true});};
  const selectState=node=>{
    manualView.current=true;
    setSelectedDecision(null);setSelected(null);setExpandedEdge(null);setSelectedNode(node.id);setMenu(null);setNotice('');
    callbacks.current.onSelection?.(null);
  };
  const updateEdge=(id,update)=>{
    if(graphRef.current.kind==='base'){
      const item=baseEditorItem(graphRef.current.edges.find(row=>row.id===id));if(!item)return;
      updateDefinition(id,item.definition,undefined,typeof update==='function'?update(item):update);return;
    }
    changeGraph(previous=>{
    const item=previous.edges.find(row=>row.id===id);if(!item)return previous;
    Object.assign(item,typeof update==='function' ? update(item) : update,{dirty:true,editing:true,base:false});return previous;
    });
  };
  const decisionFor=item=>B.responseDecision(graph,item);
  const updateDecision=(item,change,options={})=>{
    const decision=B.responseDecision(graphRef.current,item);
    if(change.mode==='fixed' && decision.branches.length>1 && !options.fixedEdgeId){
      setFixedChoice(decision.key);return;
    }
    changeGraph(previous=>B.setResponseDecision(previous,item,change,options));
    if(options.fixedEdgeId && !selectedDecision){setSelected(options.fixedEdgeId);setExpandedEdge(options.fixedEdgeId);}
    setFixedChoice(null);
  };
  const addBranch=item=>{
    const current=graphRef.current;
    if(!canEdit || !current.behaviorGraph || current.kind==='base')return;
    const id=uid('edge');
    changeGraph(previous=>{
      previous.edges.push({id,source:item.source,target:item.target,via:[],
        ...(item.completionTarget?{completionTarget:item.completionTarget}:{}),
        definition:B.definitionFor([],item.definition?.trigger || null),
        external_trigger:B.copy(item.external_trigger || null),conditions:[],situation:'',
        completion:item.completion==='finish' || item.behavior?.completion==='finish'
          || current.terminals?.includes(item.completionTarget || item.target)?'finish':'continue',
        name:'新响应',editing:true,dirty:true,base:false});
      return previous;
    });
    setSelectedDecision(null);setSelected(id);setExpandedEdge(id);setError('');
  };
  const updateDefinition=(id,definition,memoryUpdate,fields={})=>{
    let current=graphRef.current,original=current.edges.find(row=>row.id===id);
    if(!canEdit || !original || original.readOnly)return;
    if(current.kind==='base'){
      if(!baseControlsReady)return;
      original=baseEditorItem(original);if(!original)return;
      current={...current,edges:current.edges.map(item=>item.id===id?original:item)};
    }
    if(current.reusable && !current.behaviorGraph)definition=B.reusableDefinition(definition);
    cancelAutoLayout();
    remember();
    reconcileStepMemory(original.definition,definition,memoryUpdate);
    const next=behaviorBoardUpdateDefinition(current,id,definition,{B,card,catalog,uid});
    next.edges=next.edges.map(item=>item.id===id?{...item,...fields}:item);
    setGraph(next);setSelectedDecision(null);setSelected(id);setExpandedEdge(id);setError('');setNotice('');manualView.current=true;
    const first=definition.steps?.[0]?.transition_ids?.[0];callbacks.current.onSelection?.(selectionFor(original,first));
  };
  const updateTrigger=(item,event,where)=>{
    if(graphRef.current.behaviorGraph){
      const current=graphRef.current,originalKey=B.decisionKey(item.source,item.definition?.trigger);
      const trigger=B.setTrigger(item.definition,event,where,catalog).trigger;
      const timer=workboardRoot && event?.id==='system.timer',internal=timer?null:trigger;
      if(timer && !current.nodes.some(node=>node.id===item.source))throw new Error('请先选择已连接输入状态的入口转换，再设置定时启动。');
      const nextKey=B.decisionKey(item.source,internal);
      if(nextKey!==originalKey && current.edges.some(edge=>B.decisionKey(edge.source,edge.definition?.trigger)===nextKey)){
        setError('此位置已有相同触发时机的响应，请在该响应决策中添加候选响应。');return;
      }
      changeGraph(previous=>{
        const oldTrigger=item.external_trigger || item.definition?.trigger;
        previous.external_entries=(previous.external_entries || []).filter(entry=>B.decisionKey(entry.entry_node,entry.trigger)!==B.decisionKey(item.source,oldTrigger));
        previous.edges=previous.edges.map(edge=>B.decisionKey(edge.source,edge.definition?.trigger)===originalKey
          ?{...edge,definition:{...edge.definition,trigger:B.copy(internal)},external_trigger:timer?B.copy(trigger):null,awaitingEventSelection:false,dirty:true}:edge);
        previous.decisions=(previous.decisions || []).map(decision=>B.decisionKey(decision.source,decision.trigger)===originalKey
          ?{...decision,trigger:B.copy(internal)}:decision);
        const cached=previous.responseDecisionDrafts?.[originalKey];
        if(cached){
          cached.edges=cached.edges.map(edge=>B.decisionKey(edge.source,edge.definition?.trigger)===originalKey
            ?{...edge,definition:{...edge.definition,trigger:B.copy(internal)},external_trigger:timer?B.copy(trigger):null}:edge);
          delete previous.responseDecisionDrafts[originalKey];previous.responseDecisionDrafts[nextKey]=cached;
        }
        if(timer && previous.entry!==item.source && !previous.entries?.includes(item.source))previous.entries=[...(previous.entries || []),item.source];
        return previous;
      });
      if(selectedDecision===originalKey)setSelectedDecision(nextKey);
      setFixedChoice(null);return;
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
    // An explicit drop on a state belongs to that state. A previously selected
    // event must not redirect it into an unrelated action chain.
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
      if(material.manual || material.startSource)material={...material,id:'user.request',kind:'event',manual:false,startSource:false,fields:{},schema:{type:'object',properties:{}}};
      const baseTarget=graphRef.current.kind==='base' && target?.edge
        ?baseEditorItem(graphRef.current.edges.find(row=>row.id===target.edge)):null;
      if(graphRef.current.kind==='base' && !baseTarget && ['state','event'].includes(material.kind))return;
      if(graphRef.current.behaviorGraph && !workboardRoot && material.kind==='event' && material.id==='system.timer')throw new Error('定时事件用于任务编排的自动响应入口，不能作为内部等待事件。');
      if(graphRef.current.behaviorGraph && workboardRoot && material.kind==='event' && material.id==='system.timer' && !target?.edge
        && (target?.node || target?.material || !graphRef.current.edges.some(edge=>edge.id===selected && edge.definition)))
        throw new Error('请先选择已连接输入状态的入口转换，再设置定时启动。');
      if(material.manualOnly || graphRef.current.kind==='base' && !baseTarget) {
        const current=graphRef.current;
        if(current.kind!=='base')throw new Error('这项能力仅用于基础状态机的手动控制。');
        const item=current.edges.find(row=>!row.editing && (!target?.edge || row.id===target.edge)
          && (!target?.node || row.source===target.node)
          && row.alternatives?.some(choice=>material.transitions.some(spec=>spec.id===choice.id)));
        const choice=item?.alternatives.find(choice=>material.transitions.some(spec=>spec.id===choice.id)
          && choice.controlSpec.src===liveState?.[choice.controlSpec.state_field])
          || item?.alternatives.find(choice=>material.transitions.some(spec=>spec.id===choice.id));
        if(!choice)throw new Error('请选择这项控制对应的状态或转换。');
        patchBaseControl(item,choice,B.parameterValues(choice.controlSpec?.params_schema,
          {...choice.controlParams,...B.copy(material.params || {})},catalog?.bindings));
        setExpandedEdge(item.id);
        setArmed(null);cancelConnection();return;
      }
      if(material.kind==='state') {
        changeGraph(previous=>{const id=uid('state');if(previous.behaviorGraph && !previous.nodes.length)previous.entry=id;
          previous.nodes.push({...B.copy(material),id,x:point.x,y:point.y,loose:true});return previous;});
      } else if(target?.edge) {
        let current=graphRef.current.edges.find(row=>row.id===target.edge);
        if(!current)return;
        if(baseTarget)current=baseTarget;
        if(current.sources) {
          const choice=B.baseControlChoice(current,liveState);
          if(!choice)throw new Error('等待设备同步当前状态。');
          current={...current,...choice,id:current.id};
        }
        if(current.readOnly)throw new Error('这是设备反馈，请选择可编排的动作转换。');
        if(current.behavior && material.kind!=='event')throw new Error('当前事件引用了已有行为；请展开行为编辑其中的动作，或切换为直接动作。');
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
        }else {
          if(current.definition.steps.length>=12)throw new Error('最多可编排 12 步动作。');
          definition=B.appendStep(current.definition,material,material.params,catalog);
        }
        updateDefinition(current.id,definition);discardPendingAction(current.id);
        if(material.material_id)setGraph(previous=>({...previous,materials:previous.materials.filter(row=>row.id!==material.material_id)}));
      } else if(target?.node && material.kind!=='event') {
        addActionToState(material,graphRef.current.nodes.find(row=>row.id===target.node));
      } else if(target?.material) {
        const loose=graphRef.current.materials.find(row=>row.id===target.material);
        if(!loose || (loose.kind==='event')===(material.kind==='event'))throw new Error('请把事件与动作组合，或放到兼容的状态、转换上。');
        const event=loose.kind==='event' ? loose : material,action=loose.kind==='event' ? material : loose;
        if(graphRef.current.behaviorGraph && event.id==='system.timer')throw new Error('请先选择已连接输入状态的入口转换，再设置定时启动。');
        const first=action.transitions?.[0];
        if(!first)throw new Error('这个动作当前没有可用的状态转换。');
        changeGraph(previous=>{
          const source=endNodeFor(previous,first.state_field,first.src,{x:point.x-310,y:point.y+100});
          const id=uid('edge');
          const destination=endNodeFor(previous,first.state_field,B.endState(first),source),via=[];
          const trigger={event_id:event.id,where:B.copy(event.params || B.eventDefaults(event))};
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
          const id=uid('edge'),trigger={event_id:material.id,where:B.copy(material.params || B.eventDefaults(material))};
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
      }else if(canEdit){
        const selectedEdge=graphRef.current.edges.find(row=>row.id===selected);
        if(!material.manualOnly && baseEditorItem(selectedEdge))applyMaterial(material,{edge:selectedEdge.id});
        else if(['action','skill'].includes(material.kind))applyMaterial(material);
      }
      return;
    }
    if(!canEdit)return;
    if(selectedDecision){
      if(material.kind==='event' && decisionFocusId)applyMaterial(material,{edge:decisionFocusId});
      else setError('请先选择候选响应，再编辑它的执行内容。');
      return;
    }
    if(material.manualOnly){applyMaterial(material);return;}
    if(['action','skill'].includes(material.kind)){
      if(editingEdge){applyMaterial(material,{edge:editingEdge.id});return;}
      if(selectedNode){applyMaterial(material,{node:selectedNode});return;}
    }
    cancelConnection();setArmed(material);
    setNotice(material.kind==='state' ? '点击画布放置状态。' : '点击兼容的转换、状态或画布空白处放置组件。');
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
    if(material.kind==='state'){
      setExpandedEdge(null);setSelectedDecision(null);
      applyMaterial(material,{},worldPoint(event.clientX,event.clientY));return;
    }
    if(selectedDecision){
      if(material.kind==='event' && decisionFocusId)applyMaterial(material,{edge:decisionFocusId});
      else setError('请先选择候选响应，再编辑它的执行内容。');
      return;
    }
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
      if(!structural && !options.length && !calls.length){setError(B.connectionReason(catalog,source,target));return;}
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
        const end=spec?{field:spec.state_field,value:B.endState(spec)}:null;
        const completionTarget=end && (end.field!==target.field || end.value!==target.value)
          ?endNodeFor(previous,end.field,end.value,target).id:to.id;
        previous.edges.push({id,source:from.id,target:to.id,...endpoints,via:[],
          ...(completionTarget!==to.id?{completionTarget}:{}),
          ...(from.id===completionTarget?{completion:'finish'}:{}),
          ...(structural || {definition:B.definitionFor(spec?[B.stepFor(spec)]:[]),
            ...(!spec?{behavior:{teaching_id:calls[0].teaching_id,completion:'return'}}:{}),name:previous.name || '新的行为'}),dirty:true,base:false});
        if(workboardRoot){previous.terminals=(previous.terminals || []).filter(key=>key!==from.id && (completionTarget===to.id || key!==to.id));
          if(completionTarget!==previous.entry && !previous.edges.some(edge=>edge.source===completionTarget) && !previous.terminals.includes(completionTarget))previous.terminals.push(completionTarget);}
        setSelected(id);setExpandedEdge(id);return previous;
      });
    } else {
      const state=from.kind==='state'?from:to.kind==='state'?to:null;
      const event=from.kind==='event'?from:to.kind==='event'?to:null;
      if(!state || !event){setError('事件需要通过输入或输出端口连接状态，动作请嵌入事件。');return;}
      const item=current.edges.find(row=>row.id===event.id);if(!item || !node(state.id))return;
      const next=behaviorBoardEventConnection(item,state,event);if(!next)return;
      let completionNode=null;
      if(next.target && next.definition?.steps?.length){
        const last=next.definition.steps.at(-1),running=B.stepExecution(last,catalog),end=B.stepEnd(last,catalog),display=node(next.target);
        if(display && running && end && display.field===running.field && display.value===running.value
          && (running.field!==end.field || running.value!==end.value)){
          completionNode=current.nodes.find(candidate=>candidate.field===end.field && candidate.value===end.value)
            || B.nodeFor(card,catalog,end.field,end.value,uid('state'),display.x+280,display.y);
          next.completionTarget=completionNode.id;
        }else next.completionTarget=next.target;
      }
      if(item.structural){
        if(next.source && next.target){setError('阶段入口或出口需要连接对应的准备状态。');return;}
      } else if(next.source && next.target && next.definition?.steps?.length) {
        const invalid=endpointIssues(next,completionNode && !node(completionNode.id)?[...current.nodes,completionNode]:current.nodes);if(invalid.length){setError(invalid.join('；'));return;}
      }else if(next.source && next.definition?.steps?.length){
        const source=B.admissionState(node(next.source));
        if(!B.stepEdges(next.definition.steps[0],catalog).some(row=>row.state_field===source?.field && row.src===source.value)){
          setError('这个动作不能从所选输入状态执行。');return;
        }
      }
      changeGraph(previous=>{
        if(completionNode && !previous.nodes.some(row=>row.id===completionNode.id))previous.nodes.push(completionNode);
        Object.assign(previous.edges.find(row=>row.id===item.id),{source:next.source,target:next.target,
          completionTarget:next.completionTarget,sourcePort:next.sourcePort,targetPort:next.targetPort,
          sourceAnchor:next.sourceAnchor,targetAnchor:next.targetAnchor,inputSide:next.inputSide,outputSide:next.outputSide,
          ...(next.source===(next.completionTarget || next.target)?{completion:'finish'}:{}),manualEndpoints:true,dirty:true,editing:true,base:false});
        previous.terminals=(previous.terminals || []).filter(id=>id!==next.source && (next.completionTarget===next.target || id!==next.target));
        return previous;
      });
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
    if(moved){setPlacementRevision(previous=>previous+1);ignoreCardClick.current=true;setTimeout(()=>{ignoreCardClick.current=false;},0);}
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
      edges:previous.edges.filter(row=>row.source!==node.id && row.target!==node.id && row.completionTarget!==node.id && !row.via?.includes(node.id)),
      ...(previous.behaviorGraph?{entry:previous.entry===node.id?'':previous.entry,entries:(previous.entries || []).filter(id=>id!==node.id),terminals:(previous.terminals || []).filter(id=>id!==node.id),
        decisions:(previous.decisions || []).filter(decision=>decision.source!==node.id && previous.edges.some(edge=>edge.source!==node.id && edge.target!==node.id
          && B.decisionKey(edge.source,edge.definition?.trigger)===B.decisionKey(decision.source,decision.trigger)))}:{})}));
    setMenu(null);setSelected(null);
  };
  const removeEvent=item=>{
    if(!canEdit)return;
    if(graphRef.current.kind==='base'){
      if(!item.base_source_transition_id || busy || submitting || !baseControlsReady)return;
      const restore=()=>{
        setGraph(previous=>{
          const edges=previous.edges.map(row=>row.id===item.id?B.copy(item.controlOriginal):row);
          return {...previous,edges,dirty:edges.some(row=>row.base_source_transition_id && row.dirty)};
        });
        setExpandedEdge(null);setSelected(null);setError('');
      };
      if(!item.base_board){restore();return;}
      if(!callbacks.current.onRemoveBaseControl)return;
      setSubmitting(true);setError('');
      Promise.resolve().then(()=>callbacks.current.onRemoveBaseControl(item.base_source_transition_id,{
        board_id:item.base_board?.board_id,board_revision:item.base_board?.revision,
        teaching_id:item.base_record?.teaching_id,expected_revision:item.base_record?.revision,
      }))
        .then(result=>{if(result===false)throw new Error('删除未完成，请重试。');restore();})
        .catch(error=>setError(error.message || '删除未完成，请重试。')).finally(()=>setSubmitting(false));
      return;
    }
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
    if(Object.keys(pendingActionsRef.current).length){setPendingActions({});setNotice('已撤销待选动作。');return;}
    resetStepMemory();
    const previous=undo.current.pop();if(!previous)return;
    cancelAutoLayout();layoutCache.current={cards:new Map(),routes:new Map()};manualView.current=true;
    setGraph(previous);setPendingActions({});setError('');setNotice('已撤销上一次修改。');
  };
  const execute=async item=>{
    if(busy || submitting || !callbacks.current.onExecute)return;
    const issues=issuesFor(item);
    if(issues.length){setError(issues.join('；'));return;}
    setError('');selectEdge(item,{expand:false});setSubmitting(true);
    try{
      const manual=graphRef.current.behaviorGraph && item.definition?.trigger?.event_id==='user.request';
      const payload=graphRef.current.behaviorGraph?{...wholePayload(),...(manual?{user_transition_id:item.id,
        ...(graphRef.current.runtime_graph_run_id && graphRef.current.runtime_graph_waiting?{resume_graph_run_id:graphRef.current.runtime_graph_run_id}:{})}:{})}:payloadFor(item);
      if(!payload.complete)throw new Error(payload.issues.join('；') || '请先完成当前编排。');
      if(payload.dirty || !payload.teaching_id || !Number.isInteger(payload.revision) || payload.revision<1)
        throw new Error('请先保存当前编排，再执行已保存版本。');
      const result=await callbacks.current.onExecute(payload);
      if(result?.training_graph_run_id)setGraph(previous=>({...previous,runtime_graph_run_id:result.training_graph_run_id,runtime_graph_waiting:!!result.behavior_graph_waiting}));
      const runId=result?.run_id || result?.task?.run_id;
      if(runId)setGraph(previous=>({...previous,edges:previous.edges.map(row=>row.id===item.id?{...row,runtime_run_id:runId}:row)}));
    }catch(e){setError(e.message || '执行未完成，请查看真实任务结果。');}
    finally{setSubmitting(false);}
  };
  const save=async()=>{
    if(!saveEdge || !canEdit || busy || submitting)return;
    if(graphRef.current.kind==='base'){
      if(!baseControlsReady || !callbacks.current.onSaveBaseControl)return;
      if(saveIssues.length){setError([...new Set(saveIssues)].join('；'));return;}
      const pending=graphRef.current.edges.filter(item=>item.base_source_transition_id && item.dirty).map(B.copy);
      const owner=catalogKey.current;
      const signatureFor=item=>JSON.stringify([B.authorDefinition(item.definition),item.response_trigger,item.conditions,item.completion]);
      setSubmitting(true);setError('');
      try{
        for(const item of pending){
          if(catalogKey.current!==owner || graphRef.current.kind!=='base')return;
          const payload=baseControlPayload(item),signature=signatureFor(item);
          if(!payload.complete)throw new Error(payload.issues.join('；'));
          const saved=await callbacks.current.onSaveBaseControl(payload);
          if(!saved?.record?.teaching_id || !saved?.board)throw new Error('未取得保存回执。');
          if(catalogKey.current!==owner || graphRef.current.kind!=='base')return;
          setGraph(previous=>{
            const edges=previous.edges.map(row=>{
              if(row.id!==item.id || row.base_source_transition_id!==item.base_source_transition_id)return row;
              return {...row,...B.recordIdentity(saved.record),base_record:B.copy(saved.record),base_board:B.copy(saved.board),dirty:signatureFor(row)!==signature,
                base_transition_id:saved.record.definition.graph.transitions.find(edge=>edge.source===saved.record.definition.graph.entry)?.id || row.base_transition_id};
            });
            return {...previous,edges,dirty:edges.some(row=>row.base_source_transition_id && row.dirty)};
          });
        }
      }catch(error){setError(error.message || '保存未完成，请重试。');}
      finally{setSubmitting(false);}
      return;
    }
    if(!callbacks.current.onSave)return;
    const payload=graph.behaviorGraph?wholePayload():payloadFor(saveEdge);
    const connections=graph.kind==='base'?[saveEdge]:graph.edges.filter(item=>item.definition && !item.readOnly);
    if(saveIssues.length){setError([...new Set(saveIssues)].join('；'));return;}
    if(!graph.behaviorGraph && connections.length>1){setError('请新建完整行为，把这些转换编排在同一个行为中。');return;}
    if(!payload.complete || graph.materials.length){setError([...payload.issues,...(graph.materials.length?['还有未连接的组件。']:[])].join('；'));return;}
    if(!payload.name.trim()){setError('请填写行为名称。');return;}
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
    setConditionEditor(null);setPendingActions({});
    setLayoutRequest(null);layoutGeneration.current++;
    resetStepMemory();layoutCache.current={cards:new Map(),routes:new Map()};
    callbacks.current.onSelection?.(null);
    setGraph({name:'新的行为',reusable:true,behaviorGraph:true,entry:'',terminals:[],nodes:[],edges:[],materials:[],kind:'draft',dirty:true});setSelected(null);setSelectedDecision(null);setSelectedNode(null);undo.current=[];setNotice('');setError('');manualView.current=false;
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
    definition.steps[index].defaults=B.parameterValues(spec?.params_schema,params,catalog?.bindings,
      ['target_type','x','y'].includes(key));
    updateDefinition(item.id,definition);
  };
  const allEntries=[...capabilities.actions,...capabilities.skills];
  const allGroups=allEntries.flatMap(item=>item.variants || [item]);
  const compatibleEntry=(material,previous,first=false)=>B.compatibleStep(first && previous
    ?{...material,transitions:(material.transitions || []).filter(row=>row.state_field===previous.field)}:material,previous);
  const changeAction=(item,index,id)=>{
    if(index===0 && id.startsWith('native:')){chooseBaseControl(item,id.slice(7));return;}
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
      {...(edge.controlOriginal || edge),...next,id:edge.id,name:next.label,source:edge.source,target:edge.target,via:edge.via,base:true,dirty:false,editing:false,
        alternatives:edge.alternatives.map(option=>option.id===next.id?next:edge.sources?{...option,controlParams:B.copy(params),
          definition:option.controlSpec?.trainable?B.definitionFor([B.stepFor(option.controlSpec,params)]):null}:option)}:edge)}));
    setSelected(item.id);setError('');
    const first=next.definition?.steps?.[0]?.transition_ids?.[0];
    callbacks.current.onSelection?.(first?{id:first,transition_id:first}:null);
  };
  const chooseBaseControl=(item,id)=>{
    if(item.dirty){setError('请先保存或撤销当前修改，再切换控制。');return;}
    const next=id==='control:navigation'?(item.alternatives || []).find(navigationControl)
      :(item.alternatives || []).find(choice=>choice.id===id);
    if(!next)return;
    discardPendingAction(item.id);
    setBaseViewChoices(previous=>({...previous,[item.id]:next.id}));
    const params=B.parameterValues(next.controlSpec?.params_schema,next.controlParams || {},catalog?.bindings);
    // A newly chosen coordinate with no entered position uses the current
    // read-only binding. Cached coordinates keep their original session.
    patchBaseControl(item,next,params);
  };
  const editBaseControlParam=(item,key,value)=>{
    const selected=B.baseControlChoice(item,liveState);if(!selected)return;
    const params=B.copy(selected.controlParams || {});
    for(const [name,next] of Object.entries(typeof key==='object'?key:{[key]:value})){
      if(next===undefined)delete params[name];else params[name]=next;
    }
    if(key==='direction')delete params[String(value).startsWith('turn_')?'distance_m':'angle_deg'];
    patchBaseControl(item,selected,B.parameterValues(selected.controlSpec?.params_schema,params,catalog?.bindings,
      ['target_type','x','y'].includes(key)));
  };
  const renderStateGlyph=node=>{
    const single=node.sourceAlternatives?.length>1?null:node;
    return <span className="behavior-state__glyph" aria-hidden="true"><BehaviorStateMark
      field={single?.field} value={single?.value} view={behaviorStateView(card,single?.field,single?.value)}/></span>;
  };
  const triggerFor=item=>{
    const trigger=graph.behaviorGraph?(workboardRoot && item.external_trigger || item.definition?.trigger):item.response_trigger;
    // Untouched native controls are manually requested. The editable base
    // projection must not turn that missing stored event into continuation.
    return trigger || (graph.kind==='base' && !item.editing?{event_id:'user.request',where:{}}:null);
  };
  const eventLabelFor=item=>{
    const trigger=triggerFor(item);
    if(item.awaitingEventSelection)return '待选择事件';
    if(!trigger)return '自动继续';
    if(trigger.event_id==='user.request')return '用户请求';
    const label=behaviorTransitionEventLabel(null,{trigger},catalog);
    const entry=workboardRoot && [graph.entry,...(graph.entries || [])].includes(item.source);
    return graph.behaviorGraph && !entry?`等待：${label}`:label;
  };
  const renderTriggerFields=(item,definition)=>{
    if(!definition)return null;
    const trigger=triggerFor(item),declared=trigger?.event_id==='user.request'?{id:'user.request',fields:{},schema:{properties:{}}}:capabilities.events.find(row=>row.id===trigger?.event_id);
    const event=B.eventSpec(declared,trigger?.where);
    const {events:eventOptions,eventCards}=B.eventOptions(capabilities,{internal:graph.behaviorGraph && !workboardRoot,includeUserRequest:true});
    const selectedGroup=eventCards.find(group=>group.id===event?.id || group.variants?.some(option=>option.id===event?.id));
    const paused=workboardRoot && composition?.transitionStatus?.({item,graph})==='自动启动已暂停';
    return <div className="behavior-trigger-inline">
      {paused && <span className="behavior-event-unavailable" title="可在画布顶部恢复自动响应">自动启动已暂停</span>}
      <select aria-label="触发事件" data-field="event" title="触发时机"
        value={selectedGroup?.id || (trigger?'unavailable':'')} disabled={!canEdit || graph.kind==='base' && !baseControlsReady}
        onChange={event=>{const group=eventCards.find(row=>row.id===event.target.value);try{
          updateTrigger({...item,definition},group?.variants?.[0] || group || null);
        }catch(error){setError(error.message);}}}>
        <option value="" disabled={!!item.response_policy_pending_create}>自动继续</option>
        {trigger && !selectedGroup && <option value="unavailable" disabled>原事件已不可用</option>}
        {eventCards.map(option=><option key={option.id} value={option.id}>{BehaviorMaterials.label(option)}</option>)}
      </select>
      {!!trigger && event && <BehaviorMaterialParameters compact eventFields showSituation={false}
        item={selectedGroup || {...event,kind:'event'}} value={{variant:event.id,params:trigger.where}}
        disabled={!canEdit || graph.kind==='base' && !baseControlsReady} onChange={next=>{
          try{const declared=eventOptions.find(row=>row.id===next.variant) || event;
            updateTrigger({...item,definition},B.eventSpec(declared,next.params),next.params);
          }catch(error){setError(error.message);}
        }}/>}
    </div>;
  };
  const responseName=branch=>branch.behavior?behaviorRecords.find(record=>record.teaching_id===branch.behavior.teaching_id)?.name || '选择行为'
    :behaviorTransitionActionLabel(branch.definition,catalog,card);
  const renderDecisionEditor=()=>{
    if(!focusedDecision || !focusedDecisionEdge)return null;
    const decision=focusedDecision,item=focusedDecisionEdge,editable=canEdit && !busy && !submitting;
    return <div className="behavior-decision-editor" data-decision-mode={decision.mode} data-behavior-focus-decision={decision.key}>
      <div className="behavior-editor-body">
        <div className="behavior-trigger">{renderTriggerFields(item,item.definition)}</div>
        <section className="behavior-response-decision" aria-label="响应决策设置">
          <label className="response-field"><span>选择方式</span><select aria-label="响应决策" value={decision.mode} disabled={!editable}
            onChange={event=>updateDecision(item,{mode:event.target.value})}>
            {Object.entries(ResponsePolicies.modes).map(([value,label])=><option key={value} value={value}>{label}</option>)}
          </select></label>
          {fixedChoice===decision.key && <div className="behavior-response-choice" role="group" aria-label="选择固定执行的响应">
            <p>选择要固定执行的响应；其他响应保留在当前草稿中，切换决策方式后可恢复。</p>
            {decision.branches.map(branch=><button key={branch.id} type="button" disabled={!editable}
              onClick={()=>updateDecision(item,{mode:'fixed'},{fixedEdgeId:branch.id})}>固定执行：{responseName(branch)}</button>)}
            <button type="button" onClick={()=>setFixedChoice(null)}>取消选择</button>
          </div>}
          {decision.mode==='agent' && <label className="response-field"><span>决策偏好</span><textarea aria-label="转换智能选择偏好" rows={2} maxLength={4000} value={decision.instructions || ''} disabled={!editable} onChange={event=>updateDecision(item,{instructions:event.target.value})}/></label>}
        </section>
        <section className="behavior-branches" aria-label="候选响应">
          <div className="behavior-branches__heading"><span>候选响应 {decision.branches.length}</span>{editable && decision.mode!=='fixed' && <button type="button" className="behavior-icon-button" aria-label="添加响应" onClick={()=>addBranch(item)}>＋ 添加响应</button>}</div>
          {decision.branches.map(branch=><button key={branch.id} type="button" className="behavior-branches__item"
            data-behavior-branch={branch.id} onClick={()=>selectEdge(branch)}><span>{responseName(branch)}</span>
            <small>{Statechart.branchLabel(branch,catalog,decision.mode)} · 编辑响应 →</small></button>)}
        </section>
      </div>
    </div>;
  };
  // Buttons and paths share the same current control gate. A stop button does
  // not imply that its movement transition can be started again.
  const controlExecutionFor=item=>{
    const allChoices=item.alternatives || [];
    const currentChoice=item.sources?B.baseControlChoice(item,liveState):null;
    const choices=item.sources?[currentChoice || allChoices[0]].filter(Boolean):allChoices;
    const selected=choices.find(choice=>choice.id===item.controlTransition?.id) || choices[0];
    if(!selected)return {disabled:true};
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
    // Once started, this button sends the Card's stop action. Its entry pose
    // is no longer the standing source of the movement-start transition.
    const gateTransition=velocityActive?region?.transitions?.find(transition=>transition.action===native.stop_action)
      || selected.controlTransition:selected.controlTransition;
    const reason=typeof stateActionReason==='function' && region?stateActionReason(card.state_machine,region,gateTransition,liveState || {},
      {offline:!!controlContext.offline,stale:!!controlContext.stale,busy:busy || submitting,actor:controlContext.actor || (canEdit?'admin':'visitor')}):'';
    const parameterIssues=B.parameterIssues(spec?.params_schema || {},params,spec?.selector_params || {});
    let velocityIssue='';
    if(native)try{continuousVelocityParams(native,params);}catch(error){velocityIssue=error.message;}
    const coordinateIssue=params.target_type==='coordinate' && params.localization_session_id
      && params.localization_session_id!==catalog?.bindings?.localization_session_id?'定位地图已变化，请重新设置坐标。':'';
    const controlIssue=velocityActive?reason:(item.sources && !currentChoice?'等待设备同步当前状态。':'')
      || reason || coordinateIssue || parameterIssues[0] || velocityIssue || '';
    const disabled=native?velocityActive?velocityPhase==='stopping':!!controlIssue || !velocityControl || busy || submitting
      :!!controlIssue || !onControl || (!immediate && (busy || submitting));
    return {selected,spec,definition,params,native,velocityPhase,velocityActive,navigation,isNavigation,actionOptions,controlIssue,immediate,disabled};
  };
  const nativeControlFor=item=>{
    if(item.controlTransition && !item.editing && !item.base_source_transition_id)return item;
    if(!item.base_source_transition_id || item.base_record || pendingActions[item.id])return null;
    const original=item.controlOriginal || item;
    if(!item.editing && !item.dirty)return original;
    // Parameters on one unchanged native command remain ordinary direct
    // control. Authored events, guards and sequences require a saved object.
    const steps=item.definition?.steps || [],step=steps[0];
    if(steps.length!==1 || item.response_trigger && item.response_trigger.event_id!=='user.request'
      || item.conditions?.length || step.conditions?.length || step.goal_state)return null;
    const alternatives=(original.alternatives || []).filter(choice=>step.transition_ids.includes(choice.controlSpec?.id))
      .map(choice=>({...choice,controlParams:B.copy(step.defaults || {})}));
    return alternatives.length?{...original,alternatives}:null;
  };
  const savedExecutionIssue=item=>{
    const payload=graph.behaviorGraph?wholePayload():payloadFor(item);
    return payload.dirty || !payload.teaching_id || !Number.isInteger(payload.revision) || payload.revision<1
      ?'请先保存当前编排，再执行已保存版本。':!payload.complete?payload.issues[0] || '请先完成当前编排。':'';
  };
  const executionDisabled=item=>busy || submitting || !onExecute || !!savedExecutionIssue(item) || issuesFor(item).length>0;
  const connectionIsAvailable=original=>{
    // Playing a saved graph starts the whole object; an individual branch's
    // source state does not promise that the configured entry is available.
    if(graph.behaviorGraph || original.readOnly || original.observation || original.structural)return false;
    const item=graph.kind==='base'?baseEditorItem(original) || original:original;
    const control=nativeControlFor(item);
    if(control){const state=controlExecutionFor(control);return !state.disabled && !state.velocityActive;}
    return !executionDisabled(item);
  };
  const renderControlTransition=(item,geometry,{focused=false,executionOnly=false}={})=>{
    const {selected,spec,definition,params,native,velocityPhase,velocityActive,navigation,isNavigation,actionOptions,controlIssue,immediate,disabled}=controlExecutionFor(item);
    if(!selected)return null;
    const isSelected=edge?.id===item.id;
    const expanded=focused && expandedEdge===item.id;
    const executeButton=<button type="button" className="behavior-execute" data-behavior-play={item.id}
        aria-label={native?velocityActive?'停止移动':'开始持续移动':`执行控制：${selected.label}`}
        title={native && velocityActive?'停止当前移动':controlIssue || (native?'按所选方向和速度持续移动':'执行一次')}
        disabled={disabled}
        onClick={async event=>{event.stopPropagation();setError('');
          if(native){
            if(velocityActive){await velocityControl.stop('user_stop');return;}
            if(controlIssue || !velocityControl)return;
            const result=await velocityControl.start(B.copy(selected.controlTransition),B.copy(params));
            if(!['accepted','ok','cancelled'].includes(result?.result))setError(result?.error || '移动未能启动，请查看设备反馈。');
            return;
          }
          if(controlIssue || !onControl)return;if(!immediate)setSubmitting(true);
          try{await onControl({...B.copy(selected.controlTransition),control_params:B.copy(params)});}catch(error){setError(error.message || '执行未完成，请查看设备反馈。');}finally{if(!immediate)setSubmitting(false);}}}>{native && velocityActive?'■':'▶'}</button>;
    if(executionOnly)return executeButton;
    return <div key={item.id} ref={focused?undefined:element=>{if(element)cardRefs.current.set(item.id,element);else cardRefs.current.delete(item.id);}}
      data-behavior-edge={focused?undefined:item.id} data-behavior-focus-edge={focused?item.id:undefined} data-direct-control={selected.controlTransition.id}
      data-transition-selected={isSelected?'true':'false'}
      data-transition-expanded={expanded?'true':'false'}
      data-control-action={selected.controlTransition.action} data-control-source={selected.controlTransition.src} data-control-target={selected.controlTransition.dst} data-step-count={1}
      data-native-velocity={native?'true':undefined} data-velocity-phase={native?velocityPhase:undefined}
      className={`behavior-transition behavior-transition--control${expanded?' is-expanded behavior-transition--focused':' behavior-transition--compact'}${availableConnections.has(item.id)?' is-available':''}${runtime.requested.has(item.id)?' is-requested':''}${isSelected?' is-selected':''}`}
      style={focused?undefined:{left:geometry.x,top:geometry.y}} role="group" tabIndex={0} aria-label={selected.label}
      onKeyDown={event=>{if(event.target===event.currentTarget && ['Enter',' '].includes(event.key)){event.preventDefault();selectEdge(item);}}}
      onPointerDown={event=>{if(!focused)startEventDrag(event,item);}} onClick={event=>{event.stopPropagation();
        if(ignoreCardClick.current)return;
        if(armed && !event.target.closest('input,select,summary,details,button'))applyMaterial(armed,{edge:item.id},{x:geometry.x,y:geometry.y});else selectEdge(item);}}
      onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
      {!expanded && <BehaviorTransitionLabel eventLabel={eventLabelFor(item)} showEvent
        actionLabel={native && params.direction?BehaviorMaterials.valueLabel(params.direction,spec?.params_schema?.properties?.direction)
          :BehaviorMaterials.label({action:selected.controlTransition.action,label:selected.label})}/>}
      <div className="behavior-transition__fields behavior-editor-body" hidden={!expanded}>
      <div className="behavior-editor-section-label">执行动作</div>
      <div className="behavior-sequence" aria-label="直接控制动作" tabIndex={0}><div className={`behavior-step${spec?.skill_id?' behavior-step--skill':''}`} data-behavior-step={0} data-step-index={0}>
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
        <div className="behavior-step__parameters"><BehaviorParameterFields compact schema={spec?.params_schema} values={params} labels={catalog?.presentation?.parameters?.[spec?.action]}
          fixed={spec?.fixed_params} disabled={velocityActive} onChange={(key,value)=>editBaseControlParam(item,key,value)}
          onPatch={changes=>editBaseControlParam(item,changes)}/></div>
      </div>
        {canEdit && graph.kind!=='base' && definition && <button type="button" className="behavior-add-step" aria-label="接续动作" title="接续动作"
          onClick={()=>{updateDefinition(item.id,B.copy(definition));setTab('actions');setCollapsed(false);setNotice('从能力栏选择动作，再点击这条转换接续。');}}>＋</button>}
      </div>
        {controlIssue && <p className="behavior-control-issue" role="status">{controlIssue}</p>}
      </div>
      {!focused && executeButton}
      {!focused && renderEventPorts(item)}
    </div>;
  };
  const renderTransition=(item,{focused=false,executionOnly=false}={})=>{
    if(graph.kind==='base')item=baseEditorItem(item) || item;
    const editable=canEdit && (graph.kind!=='base' || baseControlsReady);
    const geometry=geometries.find(row=>row.id===item.id);if(!geometry)return null;
    if(item.controlTransition && !item.editing && !item.base_source_transition_id)return renderControlTransition(item,geometry,{focused,executionOnly});
    const definition=item.definition || B.definitionFor([]);
    if(item.readOnly || item.observation || item.structural)return null;
    const status=factFor(item);
    const decision=graph.behaviorGraph?decisionFor(item):null;
    const branches=decision?.mode!=='fixed'?decision?.branches || []:[];
    const outcome=graph.behaviorGraph?Statechart.completionFor(item,graph):null;
    const entryStatus=workboardRoot?composition?.transitionStatus?.({item,graph}):null;
    const branchSource=graph.nodes.find(node=>node.id===item.source);
    const appendFrom=definition.steps.length?B.stepEnd(definition.steps[definition.steps.length-1],catalog):B.admissionState(branchSource);
    const appendOptions=allEntries.filter(material=>compatibleEntry(material,appendFrom,!definition.steps.length));
    const branchActions=graph.behaviorGraph && !definition.steps.length && !item.behavior
      ?capabilities.actions.concat(capabilities.skills).filter(material=>{
        const step=B.compatibleStep(material,B.admissionState(branchSource),material.params);
        return !branchSource?!!step:B.stepEdges(step,catalog).some(edge=>edge.state_field===branchSource.field && edge.src===branchSource.value);
      }):[];
    const childRecord=item.behavior?behaviorRecords.find(record=>record.teaching_id===item.behavior.teaching_id):null;
    const childOptions=behaviorRecords.filter(record=>record.teaching_id!==graph.behaviorIdentity?.teaching_id
      && record.desired_status==='enabled' && record.definition?.reusable
      && B.callableBetween(record,graph.nodes.find(node=>node.id===item.source),graph.nodes.find(node=>node.id===(item.completionTarget || item.target)),catalog));
    const changeExecution=mode=>{
      discardPendingAction(item.id);
      if(mode==='behavior'){
        const child=childOptions[0];
        updateDefinition(item.id,{...B.copy(definition),steps:[]},undefined,
          {directSteps:B.copy(definition.steps),directCompletion:item.completion || 'continue',completion:'continue',
            behavior:B.copy(item.referencedBehavior || {teaching_id:child?.teaching_id || '',completion:'return'})});
      }else {
        const from=graph.nodes.find(node=>node.id===item.source),to=graph.nodes.find(node=>node.id===item.target);
        const fallback=B.optionsBetween(catalog,from,to)[0];
        updateDefinition(item.id,{...B.copy(definition),steps:B.copy(item.directSteps || (fallback?[B.stepFor(fallback)]:[]))},undefined,{behavior:null,referencedBehavior:B.copy(item.behavior),completion:item.directCompletion || (item.behavior?.completion==='finish'?'finish':'continue')});
      }
    };
    const expanded=focused && expandedEdge===item.id;
    const nativeControl=nativeControlFor(item);
    const nativeButton=nativeControl?renderControlTransition(nativeControl,geometry,{focused,executionOnly:true}):null;
    const userRequested=graph.behaviorGraph && definition.trigger?.event_id==='user.request';
    const executeButton=nativeButton || <button type="button" className="behavior-execute" data-behavior-play={item.id} aria-label={`${userRequested?'请求转换':'执行已保存行为'}：${item.name}`} title={!onExecute?'请先保存当前编排，再执行已保存版本。':savedExecutionIssue(item) || issuesFor(item)[0] || (userRequested?'请求执行已保存图中的此转换，按编排继续；等待中的原运行将从这里续接':'执行整个已保存编排，按其中的事件与条件继续')}
        disabled={executionDisabled(item)}
        onClick={event=>{event.stopPropagation();execute(item);}}>{graph.behaviorGraph?'▷':'▶'}</button>;
    if(executionOnly)return executeButton;
    const addActionButton=editable && definition.steps.length>0 && <button type="button" className="behavior-add-step" aria-label="接续动作" title="添加动作"
          disabled={busy || submitting || !!pendingActions[item.id] || definition.steps.length>=12}
          onClick={()=>{
            if(definition.steps.length>=12)return;
            if(graphRef.current.kind==='base'){
              const original=graphRef.current.edges.find(row=>row.id===item.id),authored=baseEditorItem(original);if(!authored)return;
              setGraph(previous=>({...previous,edges:previous.edges.map(row=>row.id===item.id?authored:row)}));
            }
            setPendingActions(previous=>({...previous,[item.id]:true}));
          }}>＋</button>;
    return <div key={item.id} ref={focused?undefined:element=>{if(element)cardRefs.current.set(item.id,element);else cardRefs.current.delete(item.id);}}
      data-behavior-edge={focused?undefined:item.id} data-behavior-focus-edge={focused?item.id:undefined} data-behavior-draft={item.editing?'true':undefined}
      data-transition-selected={selected===item.id?'true':'false'}
      data-decision-member-selected={selectedDecision===decision?.key?'true':undefined}
      data-transition-expanded={expanded?'true':'false'}
      data-workboard-transition={workboardRoot?'true':undefined}
      data-teaching-id={item.teaching_id || undefined} data-proposal-id={item.proposal_id || undefined}
      data-direct-control={item.base_source_transition_id || undefined}
      data-step-count={definition.steps.length} className={`behavior-transition${branches.length?' behavior-transition--branch':''}${item.behavior?' behavior-transition--call':''}${item.behavior && childRecord?.definition?.steps?.length===1?' behavior-transition--single-call':''}${expanded?' is-expanded behavior-transition--focused':' behavior-transition--compact'}${availableConnections.has(item.id)?' is-available':''}${runtime.requested.has(item.id)?' is-requested':''}${selected===item.id?' is-selected':''}${status?.text?' has-result':''}`}
      style={focused?undefined:{left:geometry.x,top:geometry.y}} role="group" tabIndex={0} aria-label={item.name}
      onKeyDown={event=>{if(event.target===event.currentTarget && (event.key==='Enter' || event.key===' ')){event.preventDefault();selectEdge(item);}}} onPointerDown={event=>{if(!focused)startEventDrag(event,item);}}
      onClick={event=>{event.stopPropagation();if(ignoreCardClick.current)return;
        if(armed && !event.target.closest('input,select,summary,details,button'))applyMaterial(armed,{edge:item.id},{x:geometry.x,y:geometry.y});else selectEdge(item);}}
      onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}>
      {!expanded && <BehaviorTransitionLabel eventLabel={eventLabelFor(item)}
        showEvent={!workboardRoot && (!graph.behaviorGraph || !decision)}
        actionLabel={item.behavior?(workboardRoot?childRecord?.name || '原行为不可用':`行为：${childRecord?.name || '原行为不可用'}`):behaviorTransitionActionLabel(definition,catalog,card)} remainingCount={Math.max(0,definition.steps.length-1)}/>}
      {!expanded && !workboardRoot && branches.length>0 && <span className="behavior-branch-condition">{Statechart.branchLabel(item,catalog,decision.mode)}</span>}
      {!expanded && !workboardRoot && entryStatus && <span className="behavior-entry-status" data-entry-status={entryStatus==='自动启动已暂停'?'paused':undefined}>{entryStatus}</span>}
      {!expanded && !workboardRoot && outcome && outcome.kind!=='continue' && <span className="behavior-flow-marker" data-behavior-end={outcome.kind}>◎ {outcome.label}</span>}
      {!expanded && !workboardRoot && item.behavior && <div className="behavior-call-summary" data-behavior-call={item.behavior.teaching_id}>
        {childRecord && onOpenBehavior && <button type="button" onClick={event=>{event.stopPropagation();onOpenBehavior(childRecord.teaching_id,{transition_id:item.id});}}>展开子行为 ↘</button>}
      </div>}
      {!expanded && workboardRoot && item.behavior && <button type="button" className="behavior-workboard-call-open"
        data-behavior-call={item.behavior.teaching_id} aria-label="展开引用行为" title="展开引用行为"
        disabled={!childRecord || !onOpenBehavior} onClick={event=>{event.stopPropagation();if(childRecord)onOpenBehavior?.(childRecord.teaching_id,{transition_id:item.id});}}>↘</button>}
      <div className="behavior-transition__fields behavior-editor-body" hidden={!expanded}>
      {!decision && <div className="behavior-trigger">{renderTriggerFields(item,definition)}</div>}
      {decision?.mode==='conditions' && <ResponseCandidateConditions catalog={catalog} value={item.conditions || []}
        label="本响应的条件" mode="conditions" disabled={!editable} onChange={conditions=>updateEdge(item.id,{conditions})}/>}
      {decision?.mode==='agent' && <label className="response-field"><span>本响应适用情境</span><textarea aria-label="本响应适用情境" rows={2} maxLength={2000} value={item.situation || ''} disabled={!editable} onChange={event=>updateEdge(item.id,{situation:event.target.value})}/></label>}
      <section className="behavior-execution" aria-label="执行">
        {item.completionTarget && item.completionTarget!==item.target && <span className="behavior-execution-caption" data-execution-return={item.id}>
          执行中：{graph.nodes.find(node=>node.id===item.target)?.label}；任务完成并确认停稳后回到{graph.nodes.find(node=>node.id===item.completionTarget)?.label}
        </span>}
        <div className="behavior-execution-type"><span className="behavior-execution-label">执行{addActionButton}</span>
          {graph.behaviorGraph?<div role="group" aria-label="转换执行内容">
            <button type="button" aria-pressed={!item.behavior} disabled={!editable} onClick={()=>{if(item.behavior)changeExecution('steps');}}>直接动作</button>
            <button type="button" aria-pressed={!!item.behavior} disabled={!editable} onClick={()=>{if(!item.behavior)changeExecution('behavior');}}>引用行为</button>
          </div>:<span className="behavior-execution-caption">直接动作</span>}
        </div>
        {graph.behaviorGraph && !item.behavior && !definition.steps.length && <label className="response-field"><span>动作</span><select aria-label="响应动作" value="" disabled={!editable} onChange={event=>{
          const material=branchActions.find(material=>material.id===event.target.value);if(!material)return;
          const step=B.compatibleStep(material,B.admissionState(graph.nodes.find(node=>node.id===item.source)),material.params);
          updateDefinition(item.id,{...B.copy(definition),steps:[step]});
        }}><option value="" disabled>选择动作</option>{branchActions.map(material=><option key={material.id} value={material.id}>{BehaviorMaterials.label(material)}</option>)}</select></label>}
        {item.behavior && <>
          <label className="behavior-behavior-reference"><select aria-label="转换引用行为" value={item.behavior.teaching_id} disabled={!editable}
            onChange={event=>updateEdge(item.id,{behavior:{...item.behavior,teaching_id:event.target.value}})}>
            {!childOptions.some(record=>record.teaching_id===item.behavior.teaching_id) && <option value={item.behavior.teaching_id}>{childRecord?.name || '请选择已有行为'}</option>}
            {childOptions.map(record=><option key={record.teaching_id} value={record.teaching_id}>{record.name}</option>)}
          </select></label>
          {childRecord && onOpenBehavior && <button type="button" className="response-text-button" aria-label="展开引用行为"
            onClick={()=>{setExpandedEdge(null);onOpenBehavior(childRecord.teaching_id,{transition_id:item.id});}}>展开行为 ↘</button>}
        </>}
      {!item.behavior && <div className="behavior-sequence" aria-label="按顺序执行的动作" tabIndex={0}>
        {!definition.steps.length && <span className="behavior-sequence__empty">拖入动作</span>}
        {definition.steps.map((step,index)=>{
          const spec=B.stepEdges(step,catalog)[0],group=B.stepGroup(card,catalog,step);
          const sourceNode=graph.nodes.find(node=>node.id===item.source);
          const previous=index ? B.stepEnd(definition.steps[index-1],catalog) : B.admissionState(sourceNode);
          const options=allEntries.map(option=>option.variants?{...option,variants:option.variants.filter(variant=>compatibleEntry(variant,previous,index===0))}:option)
            .filter(option=>option.variants?option.variants.length:compatibleEntry(option,previous,index===0));
          const currentOption=group || {id:'unavailable',label:'能力已变化'};
          const currentEntry=options.find(option=>option.id===currentOption.id || option.variants?.some(variant=>variant.id===currentOption.id)) || currentOption;
          if(!options.some(option=>option.id===currentEntry.id))options.unshift(currentEntry);
          const goalLabel=step.goal_state && B.stateSpec(card,catalog,spec?.state_field,step.goal_state).label;
          const actionLabel=goalLabel || BehaviorMaterials.label(currentEntry);
          return <div key={index} className={`behavior-step${spec?.skill_id?' behavior-step--skill':''}`} data-behavior-step={index} data-step-index={index}
            data-goal-state={step.goal_state || undefined} title={goalLabel?`目标：${goalLabel}，已满足时跳过`:undefined}>
            {definition.steps.length>1 && <span className="behavior-step__number">{index+1}</span>}
            <BehaviorKindIcon kind={spec?.skill_id?'skill':'action'}/>
            <select aria-label={`第 ${index+1} 步动作`} data-field="action" value={currentEntry.id} disabled={!editable}
              style={{width:Math.min(150,Math.max(54,actionLabel.length*13+24))}}
              onChange={event=>changeAction(item,index,event.target.value)}>
              {index===0 && item.base_source_transition_id && item.alternatives?.filter(choice=>!choice.controlSpec?.trainable).map(choice=><option key={choice.id} value={'native:'+choice.id}>{choice.label}</option>)}
              {options.map(option=><option key={option.id} value={option.id}>{goalLabel && option.id===currentEntry.id?goalLabel:BehaviorMaterials.label(option)}</option>)}
            </select>
            {currentEntry.variants && <select aria-label={`第 ${index+1} 步导航方式`} data-field="navigation" className="behavior-navigation-variant"
              value={currentOption.id} disabled={!editable} onChange={event=>changeAction(item,index,event.target.value)}>
              {currentEntry.variants.map(variant=><option key={variant.id} value={variant.id}>{variant.variantLabel || BehaviorMaterials.label(variant)}</option>)}
            </select>}
            <div className="behavior-step__parameters"><BehaviorParameterFields compact schema={spec?.params_schema} values={step.defaults}
              labels={catalog?.presentation?.parameters?.[spec?.action]}
              fixed={spec?.fixed_params} disabled={!editable} onChange={(key,value)=>editStepParam(item,index,key,value)}
              onPatch={changes=>editStepParam(item,index,changes)}/></div>
            {step.conditions?.length>0 && <details className="behavior-conditions"><summary>条件 {step.conditions.length}</summary>
              {step.conditions.map((condition,conditionIndex)=><div key={conditionIndex}>
                <span>{catalog?.state_fields?.[condition.field]?.label || condition.field}：{Array.isArray(condition.value)?condition.value.join(' / '):String(condition.value)}</span>
                {editable && <button type="button" aria-label="移除此条件" onClick={()=>{
                  const updated=B.copy(definition);updated.steps[index].conditions.splice(conditionIndex,1);updateDefinition(item.id,updated);
                }}>×</button>}
              </div>)}
            </details>}
            {editable && definition.steps.length>1 && <span className="behavior-step__tools">
              <button type="button" disabled={index===0} aria-label={`前移第 ${index+1} 步`} onClick={()=>{
                const updated=B.copy(definition);[updated.steps[index-1],updated.steps[index]]=[updated.steps[index],updated.steps[index-1]];updateDefinition(item.id,updated,{stepMap:updated.steps.map((_,at)=>at===index?index-1:at===index-1?index:at)});
              }}>↑</button><button type="button" aria-label={`移除第 ${index+1} 步`} onClick={()=>{
                const updated=B.copy(definition);updated.steps.splice(index,1);updateDefinition(item.id,updated,{stepMap:definition.steps.map((_,at)=>at).filter(at=>at!==index)});
              }}>×</button></span>}
          </div>;
        })}
        {pendingActions[item.id] && <div className="behavior-step behavior-step--pending" data-pending-step={item.id}>
          <BehaviorKindIcon kind="action"/>
          <select aria-label="选择新增动作" data-field="pending_action" value="" disabled={!editable || busy || submitting} onChange={event=>{
            const material=allEntries.find(option=>option.id===event.target.value);if(!material)return;
            try{if(definition.steps.length>=12)throw new Error('最多可编排 12 步动作。');
              const next=B.appendStep(definition,material,B.schemaDefaults(material.schema),catalog);
              updateDefinition(item.id,next);discardPendingAction(item.id);
            }catch(error){setError(error.message);}
          }}><option value="" disabled>选择动作</option>{appendOptions.map(material=><option key={material.id} value={material.id}>{BehaviorMaterials.label(material)}</option>)}</select>
          <button type="button" aria-label="移除待选动作" disabled={busy || submitting} onClick={()=>discardPendingAction(item.id)}>×</button>
        </div>}
      </div>}
      </section>
      {(graph.behaviorGraph || item.base_source_transition_id) && decision?.mode!=='conditions' && <section className="behavior-transition-conditions" aria-label="响应执行条件">
        {(item.conditions || []).length || conditionEditor===item.id
          ?<ResponseCandidateConditions catalog={catalog} value={item.conditions || []} label="执行条件" mode="conditions" disabled={!editable}
            onChange={conditions=>{updateEdge(item.id,{conditions});if(!conditions.length)setConditionEditor(null);}}/>
          :editable?<button type="button" className="behavior-icon-button behavior-add-condition" onClick={()=>setConditionEditor(item.id)}>＋ 执行条件</button>:null}
      </section>}


      </div>
      {expanded && status?.text && <span className="behavior-transition__result" role="status">{status.text}</span>}
      {expanded && status?.basis && <details className="response-runtime-basis"><summary>本次选择依据</summary><p>{processUserText(status.basis.reason)}</p>
        {!!status.basis.evidence.length && <ul>{status.basis.evidence.map((item,index)=><li key={index}>{processUserText(item.summary)}</li>)}</ul>}
      </details>}
      {!focused && executeButton}
      {!focused && renderEventPorts(item)}
    </div>;
  };
  const renderShelfCard=(item,type)=>{
    const normalized=type==='states'?{...item,id:item.key,kind:'state'}:item;
    const value=shelfValues[item.id || item.key] || {params:item.kind==='event'?B.eventDefaults(item):B.schemaDefaults(item.schema)};
    // Parameter selection only prepares shelf material. chooseMaterial and
    // startMaterialDrag enforce where it may be applied to the current graph.
    return <BehaviorCapabilityCard key={item.id || item.key} item={normalized} value={value} disabled={!canEdit}
      stateView={type==='states'?behaviorStateView(card,item.field,item.value):undefined}
      onChange={next=>setShelfValues(previous=>({...previous,[item.id || item.key]:next}))}
      onChoose={chooseMaterial} onDragStart={startMaterialDrag}/>;
  };
  const saveBehavior=canEdit && (teachingEdit || saveEdge?.base_source_transition_id) && (graph.dirty || saveEdge?.dirty || hasPendingActions || graph.kind==='proposal') && <button type="button" className="btn behavior-save" aria-label="保存状态机"
    disabled={busy || submitting || !saveEdge || !selectedPayload?.complete || !!saveIssues.length || !!graph.materials.length || (graph.kind==='base'?!baseControlsReady || !onSaveBaseControl:!onSave)}
    title={saveIssues[0] || selectedPayload?.issues?.[0] || (proposal?.proposal_id?'一起保存本次建议中的编排与行为，不执行动作。':'')}
    onClick={save}>{submitting?'保存中…':proposal?.proposal_id?'确认并保存':'保存'}</button>;
  const workspaceName=graph.kind==='base'?'基础状态机':graph.name || saveEdge?.name || '新的行为';
  const renameBehavior=name=>changeGraph(previous=>({...previous,name,
    edges:previous.edges.map(item=>item.definition?{...item,name,dirty:true}:item)}));
  const stateCount=<span className="behavior-board__count">{graph.nodes.length} 个状态 · {graph.edges.reduce((sum,item)=>sum+(item.sources?.length || 1),0)} 条转换</span>;
  const compositionContext={graphBounds,graphOrigin,layout:compositionLayout,view,viewport,saveBehavior,liveState,runFacts,controlContext,
    workspaceName,renameBehavior,stateCount,
    scenePoint,worldPoint,fit,keepView:()=>{manualView.current=true;}};
  const compositionHeader=typeof composition?.header==='function'?composition.header(compositionContext):composition?.header;
  const compositionScene=composition?.scene?.(compositionContext);
  const compositionInspector=typeof composition?.inspector==='function'?composition.inspector(compositionContext):composition?.inspector;
  const presentDialog=(element,portal=false)=>compact || portal?ReactDOM.createPortal(<div className="response-workspace behavior-workspace workbench-modal-portal">{element}</div>,document.body):element;
  const runtime=B.boardRuntime({...graph,edges:graph.edges.map(item=>graph.kind==='base'?baseEditorItem(item) || item:item)},
    Array.isArray(runFacts)?runFacts:[],liveState || {},{...controlContext,unitId:card?.unit_id,machine:card?.state_machine,velocity:velocityControl,
      controlReceipt,capabilityHash:catalog?.hash});
  const completionKey=controlReceipt?.status==='ok' && controlReceipt.taskId
    ?`${controlReceipt.unitId}:${controlReceipt.taskId}:${controlReceipt.transitionId}`:null;
  useEffect(()=>{
    if(!completionKey || !active || !runtime.controlEdgeId){
      if(completionKey)seenControlCompletion.current=completionKey;
      setCompletedControl(null);return;
    }
    if(seenControlCompletion.current===completionKey)return;
    seenControlCompletion.current=completionKey;
    // Instant actions can finish between browser frames. A finite receipt
    // trace shows what completed without keeping the task or physical state busy.
    const timing=getComputedStyle(document.documentElement).getPropertyValue('--motion-connect').trim();
    const duration=parseFloat(timing)*(timing.endsWith('ms')?1:1000);
    if(!Number.isFinite(duration) || duration<=0)return;
    setCompletedControl({key:completionKey,edgeId:runtime.controlEdgeId});
    const timer=setTimeout(()=>setCompletedControl(null),duration);
    return()=>clearTimeout(timer);
  },[completionKey,runtime.controlEdgeId,active]);
  const flowNode=runtime.nodeId;
  const focusedRawItem=graph.edges.find(item=>item.id===expandedEdge);
  const focusedItem=(graph.kind==='base'?baseEditorItem(focusedRawItem):null) || focusedRawItem;
  const focusedControl=focusedItem?.controlTransition && !focusedItem.editing && !focusedItem.base_source_transition_id
    ?(focusedItem.sources?B.baseControlChoice(focusedItem,liveState):focusedItem.alternatives?.find(choice=>choice.id===focusedItem.controlTransition.id)) || focusedItem.alternatives?.[0]:null;
  const focusedTitle=focusedControl?BehaviorMaterials.label({action:focusedControl.controlTransition.action,label:focusedControl.label})
    :focusedItem?.behavior?behaviorRecords.find(record=>record.teaching_id===focusedItem.behavior.teaching_id)?.name || '引用行为'
    :focusedItem?.definition?.steps?.length>1?'动作序列':behaviorTransitionActionLabel(focusedItem?.definition,catalog,card);
  const focusedSource=focusedControl?B.stateSpec(card,catalog,focusedControl.controlSpec.state_field,focusedControl.controlTransition.src).label
    :graph.nodes.find(node=>node.id===focusedItem?.source)?.label;
  const focusedTarget=focusedControl?B.stateSpec(card,catalog,focusedControl.controlSpec.state_field,focusedControl.controlTransition.dst).label
    :graph.nodes.find(node=>node.id===focusedItem?.target)?.label;
  const availableConnections=new Set(graph.edges.filter(connectionIsAvailable).map(item=>item.id));
  const executionOnly=B.executionOnlyNodes(graph);
  const nodeIsCurrent=node=>B.nodeIsCurrent(card,node,liveState || {},controlContext);
  return <section className="behavior-workspace" aria-label="设备行为工作台">
    {composition?.showMaterials!==false && <section className="behavior-shelf" aria-label="设备能力">
      <div className="behavior-shelf__heading"><span>设备能力</span><button type="button" onClick={()=>setCollapsed(value=>!value)} aria-expanded={!collapsed}>{collapsed?'展开 ⌄':'收起 ⌃'}</button></div>
      <div hidden={collapsed}>
        <div className="behavior-tabs" role="tablist" aria-label="设备能力分类" onKeyDown={event=>{
          if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
          event.preventDefault();const index=tabs.findIndex(item=>item.id===tab);
          const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:(index+(event.key==='ArrowRight'?1:tabs.length-1))%tabs.length;
          setTab(tabs[next].id);event.currentTarget.querySelectorAll('[role="tab"]')[next]?.focus();
        }}>{tabs.map(item=><button key={item.id} id={`behavior-tab-${viewId}-${item.id}`} type="button" role="tab"
          data-capability-tab={item.id} tabIndex={tab===item.id?0:-1} aria-selected={tab===item.id} aria-controls={`behavior-panel-${viewId}-${item.id}`} onClick={()=>setTab(item.id)}>{item.label}</button>)}</div>
        {tabs.map(type=><div key={type.id} id={`behavior-panel-${viewId}-${type.id}`} className={`behavior-shelf__items${type.id==='events'?' behavior-shelf__items--events':type.id==='actions'?' behavior-shelf__items--actions':type.id==='states'?' behavior-shelf__items--states':''}`} role="tabpanel"
          aria-labelledby={`behavior-tab-${viewId}-${type.id}`} hidden={tab!==type.id}>
          {type.id==='events'?B.eventGroups(B.eventOptions(capabilities,{internal:graph.behaviorGraph && !workboardRoot,includeStartSources:true}).eventCards).map(group=><div className="behavior-event-group" key={group.id} role="group" aria-label={group.label}>
            <span className="behavior-event-group__title">{group.label}</span>
            <div className="behavior-event-group__items">{group.items.map(item=>renderShelfCard(item,type.id))}</div>
          </div>):type.id==='states' && new Set((capabilities.states || []).map(item=>item.region || item.field)).size>1
            ? [...new Set(capabilities.states.map(item=>item.region || item.field))].map(region=>{
              const items=capabilities.states.filter(item=>(item.region || item.field)===region);
              return <div key={region} className="behavior-state-group" data-state-region={region} role="group" aria-label={items[0].group || '状态'}>
                <div className="behavior-state-group__items">{items.map(item=>renderShelfCard(item,type.id))}</div>
              </div>;
            }):(type.id==='actions'?actionMaterials:capabilities[type.id] || []).map(item=>renderShelfCard(item,type.id))}
          {!(type.id==='actions'?actionMaterials:capabilities[type.id] || []).length && <span className="behavior-empty-capabilities">{catalog?'暂无':'加载中…'}</span>}
        </div>)}
      </div>
    </section>}
    <div className="behavior-board-region">
    {boardNavigation}
    <section className="behavior-board" aria-label="状态机画布" aria-busy={!!layoutRequest}>
      <header className="behavior-board__heading">{compositionHeader || <>
        <div className="workspace-heading-title">{graph.kind==='base'?<span className="workspace-title workspace-title--readonly">基础状态机</span>:<WorkspaceTitle name={workspaceName} onRename={renameBehavior}
          disabled={!canEdit || busy || submitting}/>} {stateCount}</div>
        <div className="workspace-heading-actions">{saveBehavior}</div></>}
      </header>
      {incoming && <div className="behavior-incoming" role="status">新的编排建议已生成，当前修改仍保留。
        <button type="button" onClick={()=>loadSource(incoming)}>查看新草案</button><button type="button" onClick={()=>setIncoming(null)}>继续编辑</button>
      </div>}
      <div ref={canvasRef} className="behavior-board__canvas" tabIndex={0} aria-label="可平移和缩放的状态机画布"
        onPointerMove={pointerMove} onPointerUp={pointerEnd} onPointerCancel={()=>{nodeDrag.current=null;eventDrag.current=null;pan.current=null;cancelConnection();}}
        onPointerDown={event=>{
          if(event.button!==0 || event.target.closest('button,input,select,summary,[data-behavior-node],[data-behavior-edge],[data-behavior-material],[data-composition-node],[data-composition-inspector]'))return;
          if(composition?.onCanvasBackground?.(event,scenePoint(event.clientX,event.clientY))===true)return;
          cancelConnection();
          setMenu(null);setExpandedEdge(null);setSelectedDecision(null);setSelectedNode(null);pan.current={x:view.x,y:view.y,clientX:event.clientX,clientY:event.clientY};
          event.currentTarget.setPointerCapture(event.pointerId);
        }} onWheel={event=>{if(event.ctrlKey || event.metaKey){event.preventDefault();zoom(event.deltaY<0?1.1:1/1.1);}}}
        onDragOver={event=>event.preventDefault()} onDrop={dropMaterial}
        onKeyDown={event=>{
          if(event.key==='Escape'){event.preventDefault();cancelConnection();setArmed(null);setMenu(null);setExpandedEdge(null);setSelectedDecision(null);setSelectedNode(null);return;}
          if(event.target!==event.currentTarget)return;
          if(canEdit && !busy && !submitting && ['Delete','Backspace'].includes(event.key) && selected){
            const original=graphRef.current.edges.find(item=>item.id===selected),item=graphRef.current.kind==='base'?baseEditorItem(original):original;
            if(item && !item.readOnly){event.preventDefault();removeEvent(item);return;}
          }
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
        <div className="behavior-board__world" inert={expandedEdge || focusedDecision?'':undefined} aria-hidden={expandedEdge || focusedDecision?true:undefined}
          hidden={!showBehavior}
          style={{transform:`translate(${view.x+graphOrigin.x*view.scale}px, ${view.y+graphOrigin.y*view.scale}px) scale(${view.scale})`}}>
          {(scene.regions || []).map(region=><span key={region.id} className="behavior-board__region-label"
            data-behavior-region={region.id} style={{left:region.x,top:region.y}}>{region.label}</span>)}
          <svg className="behavior-board__connections" aria-hidden="true" style={{overflow:'visible'}}>
            <defs>
              <marker id={`behavior-arrow-${viewId}`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker>
              <marker id={`behavior-arrow-available-${viewId}`} className="behavior-arrow--available" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker>
              <marker id={`behavior-arrow-selected-${viewId}`} className="behavior-arrow--selected" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker>
            </defs>
            {decisionGroups.map(group=><g key={group.key} className="behavior-decision-input" data-behavior-decision-input={group.key}
              data-transition-running={group.branches.some(branch=>runtime.running.has(branch.id))?'true':'false'}>
              {group.paths.map((path,index)=><g key={index}>
                <path d={path} className="behavior-connection-line" vectorEffect="non-scaling-stroke" markerEnd={`url(#behavior-arrow-${viewId})`}/>
                {group.branches.some(branch=>runtime.running.has(branch.id)) && <path d={path} className="behavior-connection-flow" vectorEffect="non-scaling-stroke"/>}
              </g>)}
            </g>)}
            {connectionGeometries.map(item=><g key={item.id} data-behavior-connection={item.id} data-behavior-link={item.isLink?'true':undefined}
              data-transition-selected={selected===item.id?'true':'false'}
              data-transition-available={availableConnections.has(item.id)?'true':'false'}
              data-transition-running={runtime.running.has(item.id)?'true':'false'}
              data-transition-requested={runtime.requested.has(item.id)?'true':'false'}
              data-transition-recent={completedControl?.edgeId===item.id?'true':'false'}
              className={`${availableConnections.has(item.id)?'is-available ':''}${runtime.requested.has(item.id)?'is-requested ':''}${selected===item.id?'is-selected':''}`}>{item.title && <title>{item.title}</title>}
              {item.paths.map((path,index)=><g key={index}>
                {!item.isLink && <path d={path} className="behavior-connection-hit" fill="none"
                  style={{stroke:'transparent',strokeWidth:12,pointerEvents:'stroke',cursor:'pointer'}}
                  onPointerDown={event=>event.stopPropagation()} onClick={event=>{
                    event.stopPropagation();const transition=graphRef.current.edges.find(edge=>edge.id===item.id);
                    if(transition)selectEdge(transition);
                  }}/>}
                <path d={path} className="behavior-connection-line" vectorEffect="non-scaling-stroke"
                  markerEnd={`url(#behavior-arrow-${selected===item.id?'selected-':availableConnections.has(item.id) || runtime.requested.has(item.id)?'available-':''}${viewId})`}/>
                {(runtime.running.has(item.id) || completedControl?.edgeId===item.id) && <path key={runtime.running.has(item.id)?'running':completedControl.key} d={path}
                  className={`behavior-connection-flow${runtime.running.has(item.id)?'':' behavior-connection-flow--completed'}`} vectorEffect="non-scaling-stroke"/>}
              </g>)}</g>)}
            {dragPreview && <path className="behavior-port-preview" d={`M ${dragPreview.from.x} ${dragPreview.from.y} L ${dragPreview.x} ${dragPreview.y}`}/>}
          </svg>
          {decisionGroups.map(group=><button key={group.key} type="button"
            ref={element=>{const id='decision:'+group.key;if(element)cardRefs.current.set(id,element);else cardRefs.current.delete(id);}}
            data-behavior-layout-id={'decision:'+group.key} data-layout-rotated="true"
            className={`behavior-shared-decision${selectedDecision===group.key?' is-selected':''}`} data-behavior-decision={group.key} data-decision-mode={group.decision.mode} data-decision-selected={selectedDecision===group.key?'true':'false'}
            style={{left:group.x-24,top:group.y-24}} aria-label={`配置${ResponsePolicies.modes[group.decision.mode]}`}
            onPointerDown={event=>event.stopPropagation()} onClick={event=>{event.stopPropagation();selectDecision(group.branches[0]);}}><span><small>{ResponsePolicies.modes[group.decision.mode]}</small></span></button>)}
          {graph.nodes.map(node=><div key={node.id} data-behavior-node={node.id}
            data-node-selected={selectedNode===node.id?'true':'false'}
            data-node-running={graph.behaviorGraph?(flowNode===node.id?'true':'false'):nodeIsCurrent(node)?'true':'false'}
            data-node-physical={nodeIsCurrent(node)?'true':'false'}
            className={`behavior-state${B.isPhaseNode(node)?' is-phase':''}${nodeIsCurrent(node)?(graph.behaviorGraph?' is-physical':' is-live'):''}${graph.behaviorGraph && flowNode===node.id?' is-flow-current':''}${selectedNode===node.id?' is-selected':''}`}
            style={{left:node.x-NODE_WIDTH/2,top:node.y-NODE_HEIGHT/2}} role="group"
            aria-label={`${node.label}状态${nodeIsCurrent(node)?'，设备当前状态':''}${graph.behaviorGraph && flowNode===node.id?'，当前流程位置':''}${selectedNode===node.id?'，已选中':''}`}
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
            {executionOnly.has(node.id)?<span className="behavior-state__role" data-behavior-node-role="execution">执行中</span>:
              graph.behaviorGraph && (graph.entry===node.id || graph.entries?.includes(node.id) || graph.terminals?.includes(node.id)) && <span className="behavior-state__role" data-behavior-node-role={graph.entry===node.id || graph.entries?.includes(node.id)?'entry':'terminal'}>{graph.entry===node.id?'起点':graph.entries?.includes(node.id)?'外部入口':'结束'}</span>}
            {node.sourceAlternatives?.length>1 && <span className="behavior-state__group">起始姿态</span>}
            <span className="behavior-state__content">
            {renderStateGlyph(node)}
            <span className={`behavior-state__label${node.sourceAlternatives?.length>1?' behavior-state__label--sources':''}`}
              title={node.sourceAlternatives?.length>1?node.sourceAlternatives.map(item=>item.label).join(' / '):node.label}>{node.sourceAlternatives?.length>1?node.sourceAlternatives.map(item=>item.label).join(' / '):node.label}</span>
            </span>
            {canEdit && graph.kind!=='base' && <button type="button" className="behavior-state__menu" aria-label={`${node.label}状态菜单`} onClick={event=>{event.stopPropagation();setMenu(menu===node.id?null:node.id);}}>…</button>}
            {menu===node.id && <div className="behavior-state__popover">
              {graph.behaviorGraph && !executionOnly.has(node.id) && <><button type="button" onClick={()=>{changeGraph(previous=>({...previous,entry:node.id,terminals:(previous.terminals || []).filter(id=>id!==node.id)}));setMenu(null);}}>设为起点</button>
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
          {graph.materials.map(material=>{const placement=scene.materials.find(item=>item.id===material.id) || material;
            return <div key={material.id} data-behavior-material={material.id} data-behavior-layout-id={'material:'+material.id}
            ref={element=>{const id='material:'+material.id;if(element)cardRefs.current.set(id,element);else cardRefs.current.delete(id);}}
            className="behavior-loose" style={{left:placement.x,top:placement.y}}
            onDragOver={event=>event.preventDefault()} onDrop={dropMaterial} onClick={event=>{event.stopPropagation();if(armed)applyMaterial(armed,{material:material.id},{x:material.x,y:material.y});}}>
            <BehaviorCapabilityCard item={material} value={{params:material.params}} loose disabled={!canEdit}
              onChange={next=>changeGraph(previous=>{Object.assign(previous.materials.find(row=>row.id===material.id),next);return previous;})}
              onChoose={item=>chooseMaterial({...item,material_id:material.id})}
              onDragStart={(event,item)=>startMaterialDrag(event,{...item,material_id:material.id})}
              onRemove={()=>changeGraph(previous=>({...previous,materials:previous.materials.filter(row=>row.id!==material.id)}))}/>
          </div>;})}
        </div>
        {showBehavior && (focusedDecision || expandedEdge && graph.edges.some(item=>item.id===expandedEdge)) && presentDialog(<div ref={focusLayerRef}
          className="behavior-board__focus-layer" role="dialog" aria-label={focusedDecision?'响应决策':`${focusedControl?'手动控制':'转换设置'}：${focusedTitle}`} tabIndex={-1}
          onPointerDown={event=>event.stopPropagation()} onWheel={event=>event.stopPropagation()}
          onKeyDown={event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeEditor();}}}>
          <div className="behavior-board__focus-backdrop" aria-hidden="true" onClick={closeEditor}/>
          <div ref={focusContentRef} className={`behavior-board__focus-content${armed && armed.kind!=='state'?' is-drop-ready':''}`} style={focusPlacement.style} data-placement={focusPlacement.placement}
            data-constrained={focusPlacement.style.maxHeight<220?'true':undefined}
            onClick={event=>{if(event.target===event.currentTarget)closeEditor();}}>
            <header className="workspace-transition-heading">
              <div className="workspace-transition-heading__route"><span>{focusedDecision?graph.nodes.find(node=>node.id===focusedDecision.source)?.label || '待连接':focusedSource || '待连接'}</span><Icon name="arrow" size={14}/>
                <span>{focusedDecision?[...new Set(focusedDecision.branches.map(branch=>graph.nodes.find(node=>node.id===(branch.completionTarget || branch.target))?.label || '待连接'))].join(' / '):focusedTarget || '待连接'}</span></div>
              <div className="workspace-transition-heading__actions">
                {!focusedDecision && renderTransition(focusedRawItem,{focused:true,executionOnly:true})}
                <button type="button" aria-label={focusedDecision?'关闭决策编辑':'关闭转换编辑'} onClick={closeEditor}><Icon name="x" size={16}/></button>
              </div>
            </header>
            {focusedDecision?renderDecisionEditor():renderTransition(graph.edges.find(item=>item.id===expandedEdge),{focused:true})}
          </div>
        </div>,focusPlacement.portal)}
        {compositionInspector && presentDialog(<div className="behavior-board__composition-inspector" data-composition-inspector="true"
          onPointerDown={event=>event.stopPropagation()} onWheel={event=>event.stopPropagation()}>
          {compositionInspector}
        </div>)}
        <div className="behavior-board__tools" role="group" aria-label="画布工具" onPointerDown={event=>event.stopPropagation()}>
          <button type="button" onClick={organize} disabled={!!layoutRequest} aria-label="自动整理画布">整理</button>
          <button type="button" onClick={()=>zoom(1/1.2)} aria-label="缩小画布">−</button>
          <button type="button" onClick={()=>{manualView.current=!!composition;fit();}} aria-label="适应完整状态机" title="适应画布">适应画布</button>
          <button type="button" onClick={()=>zoom(1.2)} aria-label="放大画布">＋</button>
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
