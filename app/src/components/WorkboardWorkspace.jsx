/* A workboard authors one statechart. Policies only start its declared phases. */
function WorkboardWorkspace({unitId,sessionId,card,training,policies,workboards,selection,canEdit=false,active=true,
  onSaveBehavior,onExecuteBehavior,onBehaviorSelection,onBehaviorDraftChange,onDirtyChange,onBoardSaved,onBoardRemoved,
  liveState={},runFacts=[],executionBusy=false,controlContext={}}) {
  const {useState,useEffect,useMemo,useRef}=React,B=BehaviorDraft,C=Statechart;
  const catalog=training.catalog || policies.catalog,records=training.records || [];
  const scope=`${unitId}:${sessionId}:${selection.board_id || (selection.projection?'policy:'+selection.policy_id:'new')}:${selection.nonce || 0}`;
  const owner=useRef(scope);owner.current=scope;
  const [board,setBoard]=useState(null),[rootRecord,setRootRecord]=useState(null),[rootDraft,setRootDraft]=useState(null);
  const [entryBindings,setEntryBindings]=useState([]),[entryOverrides,setEntryOverrides]=useState({});
  const [projectionIssues,setProjectionIssues]=useState([]),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const [childPath,setChildPath]=useState([]),[childDirty,setChildDirty]=useState(false),[pending,setPending]=useState(null);
  const [menu,setMenu]=useState(null),[editorNonce,setEditorNonce]=useState(0);
  const initialized=useRef(null),initialBoard=useRef(null),initialPolicies=useRef([]),rootSnapshot=useRef(null),dirtyRoot=useRef(false);
  const [rootDirty,setRootDirty]=useState(false),[entryDirty,setEntryDirty]=useState(false);
  const currentBoard=selection.board_id?workboards.boards.find(item=>item.board_id===selection.board_id):null;
  const stale=!!board?.board_id && workboards.loaded && (!currentBoard || currentBoard.revision!==board.revision);
  const metadataDirty=!!board && JSON.stringify([board.name,board.policy_ids])!==JSON.stringify(initialBoard.current && [initialBoard.current.name,initialBoard.current.policy_ids]);
  const dirty=rootDirty || childDirty || metadataDirty || entryDirty;
  const sharedRecords=records.filter(record=>!workboards.ownedBehaviorIds?.includes(record.teaching_id));

  useEffect(()=>{
    if(initialized.current===scope || !catalog || !workboards.loaded || !policies.loaded)return;
    if(selection.board_id && !currentBoard){setError('白板已不可用，请重新选择。');return;}
    const projected=selection.projection?policies.policies.find(item=>item.policy_id===selection.policy_id && item.desired_status!=='removed'):null;
    if(selection.projection && !projected){setError('原入口已不可用，请重新选择。');return;}
    const next=currentBoard?JSON.parse(JSON.stringify(currentBoard)):{board_id:null,revision:0,name:projected?.name || '新的白板',policy_ids:projected?[projected.policy_id]:[],layout:{positions:{}}};
    const inputs=next.policy_ids.map(id=>policies.policies.find(item=>item.policy_id===id)).filter(Boolean);
    const saved=next.behavior_id?records.find(record=>record.teaching_id===next.behavior_id):null;
    if(next.behavior_id && !saved){setError('正在读取白板主状态图…');return;}
    let root,entries,issues=[];
    if(saved){
      entries=inputs.flatMap(policy=>policy.definition.candidates.filter(candidate=>candidate.teaching_id===saved.teaching_id).map(candidate=>({
        policy_id:policy.policy_id,expected_revision:policy.revision,name:policy.name,trigger:policy.definition.trigger,
        entry_node:candidate.entry_node || saved.definition.graph.entry,desired_status:policy.desired_status,
        automatic_start:!saved.definition.graph.transitions.some(edge=>edge.source===(candidate.entry_node || saved.definition.graph.entry)
          && B.decisionKey('',edge.trigger)===B.decisionKey('',policy.definition.trigger)),
      })));
      root={...saved,external_entries:entries};
    }else {
      const projected=C.statechartProjection(next,inputs,records,catalog);root=projected.record;entries=projected.entries;issues=projected.issues;
    }
    initialized.current=scope;initialBoard.current=JSON.parse(JSON.stringify(next));initialPolicies.current=inputs;
    rootSnapshot.current=null;dirtyRoot.current=false;setRootDirty(false);setChildDirty(false);setEntryDirty(false);
    setBoard(next);setRootRecord(root);setRootDraft(null);setEntryBindings(entries);setEntryOverrides({});setProjectionIssues(issues);
    setChildPath([]);setPending(null);setMenu(selection.action==='delete'?'delete':null);setError('');setNotice('');setEditorNonce(value=>value+1);
  },[scope,catalog,workboards.loaded,policies.loaded,currentBoard,records]);
  useEffect(()=>{onDirtyChange?.(dirty);return()=>onDirtyChange?.(false);},[dirty,onDirtyChange]);
  useEffect(()=>{
    if(!notice)return;
    const timer=setTimeout(()=>setNotice(''),2000);return()=>clearTimeout(timer);
  },[notice]);
  useEffect(()=>{
    const before=event=>{if(dirty){event.preventDefault();event.returnValue='';}};
    window.addEventListener('beforeunload',before);return()=>window.removeEventListener('beforeunload',before);
  },[dirty]);

  const entriesFor=payload=>{
    const graph=payload?.definition?.graph;if(!graph)return [];
    const allowed=new Set([graph.entry,...(graph.entries || [])]);
    const externalEntries=Object.hasOwn(payload,'external_entries')?payload.external_entries || []
      :graph.transitions.filter(edge=>edge.external_trigger).map(edge=>({entry_node:edge.source,trigger:edge.external_trigger}));
    const groups=new Map();
    for(const edge of graph.transitions){
      const external=externalEntries.find(entry=>entry.entry_node===edge.source)?.trigger;
      const trigger=edge.trigger || external;if(!trigger || !allowed.has(edge.source))continue;
      const key=B.decisionKey(edge.source,trigger);if(groups.has(key))continue;
      const exact=entryBindings.find(entry=>entry.entry_node===edge.source && B.decisionKey(edge.source,entry.trigger)===key);
      const sameSource=entryBindings.filter(entry=>entry.entry_node===edge.source);
      const original=exact || (sameSource.length===1 && sameSource[0].trigger.event_id===trigger.event_id?sameSource[0]:null);
      const triggerKey=B.decisionKey('',trigger),sameEvent=entryBindings.find(entry=>B.decisionKey('',entry.trigger)===triggerKey);
      groups.set(key,{policy_id:original?.policy_id || null,expected_revision:original?.policy_id?original.expected_revision:0,
        name:original?.name || sameEvent?.name || (board?.name || '白板')+' · '+(trainingSharedEventText(trigger,catalog) || '事件入口'),
        trigger,entry_node:edge.source,desired_status:sameEvent?.desired_status || original?.desired_status || 'enabled',...entryOverrides[triggerKey]});
    }
    for(const binding of entryBindings){
      if(!binding.automatic_start || !allowed.has(binding.entry_node) || !graph.nodes.some(node=>node.id===binding.entry_node))continue;
      const key=B.decisionKey(binding.entry_node,binding.trigger),triggerKey=B.decisionKey('',binding.trigger);
      if(!externalEntries.some(entry=>B.decisionKey(entry.entry_node,entry.trigger)===key))continue;
      if(!groups.has(key))groups.set(key,{policy_id:binding.policy_id,expected_revision:binding.expected_revision,name:binding.name,
        trigger:binding.trigger,entry_node:binding.entry_node,desired_status:binding.desired_status,...entryOverrides[triggerKey]});
    }
    const used=new Map();
    return [...groups.values()].map(entry=>{
      const triggerKey=B.decisionKey('',entry.trigger);
      if(entry.policy_id && used.has(entry.policy_id) && used.get(entry.policy_id)!==triggerKey)return {...entry,policy_id:null,expected_revision:0};
      if(entry.policy_id)used.set(entry.policy_id,triggerKey);
      return entry;
    });
  };
  const authoredEntries=entriesFor(rootDraft || rootSnapshot.current || rootRecord);
  const pausedEntryCount=authoredEntries.filter(entry=>entry.desired_status==='disabled').length;
  const automaticStatus=!pausedEntryCount?'自动响应已启用':pausedEntryCount===authoredEntries.length?'自动响应已暂停':'部分自动响应已暂停';
  const toggleAutomaticEntries=()=>{
    const desired_status=pausedEntryCount?'enabled':'disabled';
    setEntryOverrides(previous=>{
      const next={...previous};
      for(const entry of authoredEntries){const key=B.decisionKey('',entry.trigger);next[key]={...next[key],desired_status};}
      return next;
    });
    setEntryDirty(true);
  };
  const child=childPath.length?records.find(record=>record.teaching_id===childPath[childPath.length-1].id):null;
  const childMode=!!childPath.length;
  const editorKey=`${scope}:${childPath.map(item=>item.id).join('/') || 'root'}:${editorNonce}`;
  const editorOwner=useRef(editorKey);editorOwner.current=editorKey;
  const currentRoot=()=>rootSnapshot.current?{...rootRecord,...rootSnapshot.current,name:board.name,draft_dirty:dirtyRoot.current,external_entries:rootSnapshot.current.external_entries || entryBindings}:rootRecord;
  const perform=action=>{
    setPending(null);setMenu(null);
    if(action.kind==='open')setChildPath(previous=>[...previous,{id:action.id,callId:action.callId || previous[0]?.callId}]);
    else {
      const path=action.index<0?[]:childPath.slice(0,action.index);
      if(!path.length)setRootRecord(currentRoot());
      setChildPath(path);
    }
    setChildDirty(false);setEditorNonce(value=>value+1);
  };
  const focusChild=(id,context={})=>{
    const action={kind:'open',id,callId:context.transition_id};
    if(childDirty){setPending(action);return;}
    perform(action);
  };
  const goBack=index=>{const action={kind:'back',index};if(childDirty)setPending(action);else perform(action);};
  const captureRoot=payload=>{
    if(!payload || editorOwner.current!==editorKey || childMode)return;
    rootSnapshot.current=payload;
    dirtyRoot.current=!!payload.dirty;setRootDirty(!!payload.dirty);
    setRootDraft(previous=>JSON.stringify(previous)===JSON.stringify(payload)?previous:payload);
    onBehaviorDraftChange?.({...payload,dirty:payload.dirty || !board?.behavior_id});
  };
  const saveRoot=async()=>{
    const payload=rootSnapshot.current;if(!board || workboards.busy || childDirty || stale)return;
    if(projectionIssues.length){setError(projectionIssues.join('；'));return;}
    const hasGraph=!!payload?.definition?.graph?.nodes.length;
    if(board.behavior_id && !hasGraph){setError('已有主状态图不能保存为空；请保留完整流程，或明确删除白板。');return;}
    if(hasGraph && !payload.complete){setError(payload.issues?.join('；') || '状态图尚未完整。');return;}
    if(hasGraph){
      const timed=new Set((payload.external_entries || []).filter(entry=>entry.trigger?.event_id==='system.timer').map(entry=>entry.entry_node));
      if(payload.definition.graph.transitions.some(edge=>timed.has(edge.source) && edge.trigger)){
        setError('定时启动需要独立入口阶段；可使用相同物理姿态的另一个状态节点，避免与其它事件首转换混用。');return;
      }
    }
    const token=scope,entries=entriesFor(payload),kept=new Set(entries.map(entry=>entry.policy_id).filter(Boolean));
    const removals=initialPolicies.current.filter(policy=>!kept.has(policy.policy_id)).map(policy=>({policy_id:policy.policy_id,expected_revision:policy.revision}));
    const behavior=hasGraph?{teaching_id:board.behavior_id || null,expected_revision:board.behavior_id?rootRecord.revision:0,
      name:board.name,definition:B.authorDefinition(payload.definition),layout:payload.layout}:null;
    try {
      const metadata=behavior?{...board,policy_ids:board.policy_ids.filter(id=>kept.has(id))}:board;
      const receipt=await workboards.save(metadata,behavior?{behavior,entries,policyRemovals:removals}:{});
      if(!receipt || owner.current!==token)return;
      policies.acceptReceipt?.(receipt);if(receipt.behavior)void training.load();
      const saved=receipt.board;
      initialBoard.current=JSON.parse(JSON.stringify(saved));setBoard(saved);setEntryDirty(false);setRootDirty(false);dirtyRoot.current=false;
      if(receipt.behavior){
        const nextEntries=(receipt.policies || []).flatMap(policy=>policy.definition.candidates.map(candidate=>({policy_id:policy.policy_id,expected_revision:policy.revision,name:policy.name,trigger:policy.definition.trigger,entry_node:candidate.entry_node || receipt.behavior.definition.graph.entry,desired_status:policy.desired_status,
          automatic_start:!receipt.behavior.definition.graph.transitions.some(edge=>edge.source===(candidate.entry_node || receipt.behavior.definition.graph.entry)
            && B.decisionKey('',edge.trigger)===B.decisionKey('',policy.definition.trigger))})));
        setRootRecord({...receipt.behavior,external_entries:nextEntries});setEntryBindings(nextEntries);setEntryOverrides({});initialPolicies.current=receipt.policies || [];
        rootSnapshot.current=null;setRootDraft(null);setChildPath([]);setChildDirty(false);setEditorNonce(value=>value+1);
      }
      setNotice('已保存');setError('');onBoardSaved?.(saved);
      return receipt.behavior;
    }catch(error){if(owner.current===token)setError(apiErrorText(error,'白板未保存，请检查图和入口。'));throw error;}
  };
  const saveChild=async payload=>{
    const token=editorKey,saved=await onSaveBehavior(payload);
    if(!saved?.teaching_id)throw new Error('未取得行为保存回执。');
    if(editorOwner.current===token){setChildDirty(false);setNotice('已保存');}
    return saved;
  };
  const deleteBoard=async()=>{
    const token=scope;
    try{
      if(board.board_id){const receipt=await workboards.remove(board);if(owner.current!==token || !receipt)return;policies.acceptReceipt?.(receipt);}
      else if(selection.projection){const original=initialPolicies.current.find(policy=>policy.policy_id===selection.policy_id);if(original && !await policies.remove(original))return;}
      if(owner.current===token)onBoardRemoved?.(board);
    }catch(error){if(owner.current===token)setError(apiErrorText(error,'白板未删除。'));}
  };
  const transitionStatus=({item,graph})=>{
    const trigger=item.external_trigger || item.definition?.trigger;if(!trigger)return null;
    const allowed=[graph.entry,...(graph.entries || [])].includes(item.source);
    if(!allowed)return '等待新事件';
    const key=B.decisionKey(item.source,trigger),entry=authoredEntries.find(entry=>B.decisionKey(entry.entry_node,entry.trigger)===key);
    return entry?.desired_status==='disabled'?'自动启动已暂停':'自动启动入口';
  };
  const transitionInspector=context=>{
    const label=transitionStatus(context);if(!label)return null;
    const waiting=label==='等待新事件';
    return <div className="statechart-entry-settings" data-entry-status={waiting?'waiting':label==='自动启动已暂停'?'paused':'enabled'}>
      <span>{label}</span>
      <small>{waiting?'流程走到这里后，等待新的事件再继续。':label==='自动启动已暂停'
        ?'此入口不会自动开启流程；可在白板顶部恢复自动响应。'
        :'事件发生时，从这里启动流程。'}</small>
    </div>;
  };
  const parent=currentRoot();
  const rootIssues=projectionIssues.length?projectionIssues:rootDraft?.issues || [];
  return <section className="response-workspace response-workspace--canvas statechart-workspace" aria-label="智能编排白板" data-workboard-id={board?.board_id || (selection.projection?'policy:'+selection.policy_id:'draft')}>
    {!board || !rootRecord || initialized.current!==scope?<div className="response-workspace__loading">{error || '正在读取状态图…'}</div>:<>
      <BehaviorWorkspace key={editorKey} instanceId={`workboard-${unitId}`} active={active} card={card} catalog={catalog}
        record={childMode?child:rootRecord} workboardRoot={!childMode} canEdit={canEdit} busy={workboards.busy || training.busy || executionBusy}
        behaviorRecords={sharedRecords} liveState={liveState} runFacts={runFacts} controlContext={controlContext}
        onOpenBehavior={focusChild} onSave={childMode?saveChild:saveRoot} onExecute={childMode || board.behavior_id && !rootDirty?onExecuteBehavior:undefined}
        onSelection={value=>{if(active && editorOwner.current===editorKey)onBehaviorSelection?.(value);}}
        onDraftChange={childMode?value=>{if(active && editorOwner.current===editorKey)onBehaviorDraftChange?.(value);}:captureRoot}
        onDirtyChange={value=>{if(childMode && editorOwner.current===editorKey)setChildDirty(value);}}
        composition={{title:board.name,showBehavior:true,showMaterials:true,
          header:({saveBehavior,workspaceName,renameBehavior,stateCount})=><>
            <div className="workspace-heading-title">
              {childMode && <nav className="workspace-heading-path" aria-label="行为层级路径"><button type="button" title={board.name} onClick={()=>goBack(-1)}>{board.name}</button><span>/</span></nav>}
              <WorkspaceTitle key={childMode?'child':'board'} name={childMode?workspaceName:board.name}
                label={childMode?'行为名称':'白板名称'} disabled={!canEdit || workboards.busy || training.busy || executionBusy}
                onRename={childMode?renameBehavior:name=>setBoard(previous=>({...previous,name}))}/>{stateCount}
            </div>
            <div className="workspace-heading-actions">
              {!childMode && authoredEntries.length>0 && <>
                <span className="workspace-entry-status" data-automatic-status={pausedEntryCount?'paused':'enabled'}>{automaticStatus}{entryDirty?'（待保存）':''}</span>
                {canEdit && <button type="button" className="btn workspace-entry-toggle" disabled={workboards.busy || training.busy || executionBusy || stale || !!projectionIssues.length}
                  title={`${automaticStatus}；保存白板后生效；不停止已在执行的流程`} onClick={toggleAutomaticEntries}>{pausedEntryCount?'恢复自动响应':'暂停自动响应'}</button>}
              </>}
              {childMode?saveBehavior:canEdit && dirty && <button type="button" className="btn workboard-save" aria-label="保存白板" disabled={workboards.busy || training.busy || stale || !board.name.trim() || !!projectionIssues.length || !!rootDraft?.definition?.graph?.nodes.length && !rootDraft.complete} title={rootIssues[0] || ''} onClick={()=>void saveRoot().catch(()=>{})}>保存</button>}
            </div></>,
          transitionInspector:childMode?null:transitionInspector,
          transitionStatus:childMode?null:transitionStatus,
          layout:({graphBounds})=>childMode?statechartParentLayout(parent,childPath[0].callId,graphBounds):{bounds:graphBounds,focusBounds:graphBounds},
          scene:childMode?context=><StatechartParentScene layout={context.layout} catalog={catalog} records={records}
            path={[parent,...childPath.map(item=>records.find(record=>record.teaching_id===item.id))].filter(Boolean)} onBack={goBack}/>:null,
        }}/>
      {(error || notice || stale || projectionIssues.length>0) && <div className="response-canvas-feedback" role={error || stale || projectionIssues.length?'alert':'status'}>{error || (stale?'白板已有新版本，当前草稿已保留，请重新打开。':projectionIssues.join('；')) || notice}</div>}
      {menu==='delete' && <div className="statechart-dialog-layer" role="dialog" aria-modal="true" aria-label="删除白板" onKeyDown={event=>{if(event.key==='Escape')setMenu(null);}}>
        <section><header><strong>删除“{board.name}”？</strong><button type="button" aria-label="关闭配置" onClick={()=>setMenu(null)}>×</button></header>
          <button type="button" className="btn btn--danger" disabled={workboards.busy || policies.busy} onClick={deleteBoard}>确认删除白板</button>
        </section>
      </div>}
      {pending && <div className="statechart-dialog-layer" role="dialog" aria-modal="true" aria-label="共享行为尚未保存"><section><h3>共享行为尚未保存</h3>
        <div className="teaching-navigation-confirm__actions"><button type="button" className="btn" onClick={()=>setPending(null)}>继续编辑</button><button type="button" className="btn" onClick={()=>perform(pending)}>放弃修改并继续</button></div></section></div>}
    </>}
  </section>;
}
window.WorkboardWorkspace=WorkboardWorkspace;
