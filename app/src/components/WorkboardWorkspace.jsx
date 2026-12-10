/* The graph owns start events; response settings only pause or resume them. */
function WorkboardWorkspace({unitId,sessionId,card,training,policies,workboards,selection,canEdit=false,active=true,
  onSaveBehavior,onExecuteBehavior,onBehaviorSelection,onBehaviorDraftChange,onDirtyChange,onNameChange,onBoardSaved,onBoardRemoved,
  liveState={},runFacts=[],executionBusy=false,controlContext={}}) {
  const {useState,useEffect,useMemo,useRef}=React,B=BehaviorDraft,C=Statechart;
  const catalog=training.catalog || policies.catalog,records=training.records || [];
  const scope=`${unitId}:${sessionId}:${selection.board_id || (selection.projection?'policy:'+selection.policy_id:'new')}:${selection.nonce || 0}`;
  const owner=useRef(scope);owner.current=scope;
  const [board,setBoard]=useState(null),[rootRecord,setRootRecord]=useState(null),[rootDraft,setRootDraft]=useState(null);
  const [entryBindings,setEntryBindings]=useState([]),[responseEnabled,setResponseEnabled]=useState(null);
  const [projectionIssues,setProjectionIssues]=useState([]),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const [readOnlyProjection,setReadOnlyProjection]=useState(false);
  const [childPath,setChildPath]=useState([]),[childDirty,setChildDirty]=useState(false),[pending,setPending]=useState(null);
  const [menu,setMenu]=useState(null),[editorNonce,setEditorNonce]=useState(0);
  const initialized=useRef(null),initialBoard=useRef(null),initialPolicies=useRef([]),rootSnapshot=useRef(null),dirtyRoot=useRef(false);
  const unresolvedSources=useRef([]);
  const [rootDirty,setRootDirty]=useState(false),[entryDirty,setEntryDirty]=useState(false);
  const currentBoard=selection.board_id?workboards.boards.find(item=>item.board_id===selection.board_id):null;
  const stale=!!board?.board_id && workboards.loaded && (!currentBoard || currentBoard.revision!==board.revision);
  const metadataDirty=!!board && JSON.stringify([board.name,board.policy_ids])!==JSON.stringify(initialBoard.current && [initialBoard.current.name,initialBoard.current.policy_ids]);
  const newBoard=!!board && !board.board_id && !selection.projection;
  const dirty=newBoard || rootDirty || childDirty || metadataDirty || entryDirty;
  const sharedRecords=records.filter(record=>!workboards.ownedBehaviorIds?.includes(record.teaching_id));

  useEffect(()=>{
    if(initialized.current===scope || !catalog || !workboards.loaded || !policies.loaded)return;
    if(selection.board_id && !currentBoard){setError('编排已不可用，请重新选择。');return;}
    const projected=selection.projection?policies.policies.find(item=>item.policy_id===selection.policy_id && item.desired_status!=='removed'):null;
    if(selection.projection && !projected){setError('原入口已不可用，请重新选择。');return;}
    const next=currentBoard?JSON.parse(JSON.stringify(currentBoard)):{board_id:null,revision:0,name:projected?.name || '新的编排',policy_ids:projected?[projected.policy_id]:[],layout:{positions:{}}};
    const inputs=next.policy_ids.map(id=>policies.policies.find(item=>item.policy_id===id)).filter(Boolean);
    const saved=next.behavior_id?records.find(record=>record.teaching_id===next.behavior_id):null;
    if(next.behavior_id && !saved){setError('正在读取编排主状态图…');return;}
    let root,issues=[];
    if(saved){
      const projected=C.visibleEntryEvents(saved,inputs);root=projected.record;issues=projected.issues;unresolvedSources.current=projected.unresolvedSources;
    }else {
      unresolvedSources.current=[];
      const projected=C.statechartProjection(next,inputs,records,catalog);root=projected.record;issues=projected.issues;
    }
    const graphProjection=!!selection.projection && inputs.some(policy=>policy.definition.candidates.some(candidate=>
      records.find(record=>record.teaching_id===candidate.teaching_id)?.definition?.graph));
    if(graphProjection)issues.push('这条响应引用已有图行为，请在原行为中修改起始事件；当前投影仅供查看。');
    setReadOnlyProjection(graphProjection);
    const needsSync=!!saved && (JSON.stringify(root.definition)!==JSON.stringify(saved.definition)
      || C.entryEvents(root.definition.graph).some(entry=>!inputs.some(policy=>
        B.decisionKey('',policy.definition.trigger)===B.decisionKey('',entry.trigger)
        && policy.definition.candidates.some(candidate=>candidate.teaching_id===saved.teaching_id
          && (candidate.entry_node || root.definition.graph.entry)===entry.entry_node))));
    if(needsSync)root={...root,draft_dirty:true};
    initialized.current=scope;initialBoard.current=JSON.parse(JSON.stringify(next));initialPolicies.current=inputs;
    rootSnapshot.current=null;dirtyRoot.current=needsSync;setRootDirty(needsSync);setChildDirty(false);setEntryDirty(false);
    setBoard(next);setRootRecord(root);setRootDraft(null);setEntryBindings(inputs);setResponseEnabled(null);setProjectionIssues(issues);
    setChildPath([]);setPending(null);setMenu(selection.action==='delete'?'delete':null);setError('');setNotice('');setEditorNonce(value=>value+1);
  },[scope,catalog,workboards.loaded,policies.loaded,currentBoard,records]);
  useEffect(()=>{onDirtyChange?.(dirty);return()=>onDirtyChange?.(false);},[dirty,onDirtyChange]);
  useEffect(()=>{if(board)onNameChange?.(board.name);},[board?.name,onNameChange]);
  useEffect(()=>{
    if(!notice)return;
    const timer=setTimeout(()=>setNotice(''),2000);return()=>clearTimeout(timer);
  },[notice]);
  useEffect(()=>{
    const before=event=>{if(dirty){event.preventDefault();event.returnValue='';}};
    window.addEventListener('beforeunload',before);return()=>window.removeEventListener('beforeunload',before);
  },[dirty]);

  const authoredEntries=C.entryEvents((rootDraft || rootSnapshot.current || rootRecord)?.definition?.graph).map(entry=>{
    const exact=entryBindings.find(policy=>B.decisionKey('',policy.definition.trigger)===B.decisionKey('',entry.trigger));
    const source=entryBindings.filter(policy=>policy.definition.candidates.some(candidate=>
      candidate.teaching_id===rootRecord?.teaching_id && (candidate.entry_node || rootRecord?.definition.graph.entry)===entry.entry_node));
    const previous=exact || (source.length===1?source[0]:null);
    const allPaused=entryBindings.length>0 && entryBindings.every(policy=>policy.desired_status==='disabled');
    return {...entry,desired_status:typeof responseEnabled==='boolean'?(responseEnabled?'enabled':'disabled')
      :previous?.desired_status || (allPaused || rootRecord?.response_enabled===false?'disabled':'enabled')};
  });
  const activeProjectionIssues=projectionIssues.filter((_issue,index)=>{
    const source=unresolvedSources.current[index],draft=rootDraft || rootSnapshot.current;
    if(!source || !draft?.dirty)return true;
    const graph=draft.definition?.graph;
    return graph?.nodes.some(node=>node.id===source) && [graph.entry,...(graph.entries || [])].includes(source)
      && !draft.edited_event_sources?.includes(source)
      && !graph.transitions.some(edge=>edge.source===source && edge.trigger);
  });
  const pausedEntryCount=authoredEntries.filter(entry=>entry.desired_status==='disabled').length;
  const listenerMatches=authoredEntries.every(entry=>entryBindings.some(policy=>
    B.decisionKey('',policy.definition.trigger)===B.decisionKey('',entry.trigger)
    && policy.definition.candidates.some(candidate=>candidate.teaching_id===rootRecord?.teaching_id
      && (candidate.entry_node || rootRecord?.definition.graph.entry)===entry.entry_node)));
  const automaticPending=entryDirty || rootDirty || newBoard || !listenerMatches;
  const automaticStatus=automaticPending?'编排待保存':!pausedEntryCount?'编排已启用'
    :pausedEntryCount===authoredEntries.length?'编排已暂停':'编排部分暂停';
  const toggleAutomaticEntries=()=>{
    setResponseEnabled(!!pausedEntryCount);setEntryDirty(true);
  };
  const child=childPath.length?records.find(record=>record.teaching_id===childPath[childPath.length-1].id):null;
  const childMode=!!childPath.length;
  const editorKey=`${scope}:${childPath.map(item=>item.id).join('/') || 'root'}:${editorNonce}`;
  const editorOwner=useRef(editorKey);editorOwner.current=editorKey;
  const currentRoot=()=>rootSnapshot.current?{...rootRecord,...rootSnapshot.current,name:board.name,draft_dirty:dirtyRoot.current}:rootRecord;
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
    if(activeProjectionIssues.length){setError(activeProjectionIssues.join('；'));return;}
    const hasGraph=!!payload?.definition?.graph?.nodes.length;
    if(newBoard && !hasGraph){setError('请先编排完整流程，再保存。');return;}
    if(board.behavior_id && !hasGraph){setError('已有主状态图不能保存为空；请保留完整流程，或明确删除编排。');return;}
    if(hasGraph && !payload.complete){setError(payload.issues?.join('；') || '状态图尚未完整。');return;}
    const token=scope,entrySettings=initialPolicies.current.map(policy=>({policy_id:policy.policy_id,
      expected_revision:policy.revision,desired_status:policy.desired_status}));
    const behavior=hasGraph?{teaching_id:board.behavior_id || null,expected_revision:board.behavior_id?rootRecord.revision:0,
      name:board.name,definition:B.authorDefinition(payload.definition),layout:payload.layout}:null;
    try {
      const receipt=await workboards.save(board,behavior?{behavior,entrySettings,responseEnabled}:{});
      if(!receipt || owner.current!==token)return;
      policies.acceptReceipt?.(receipt);if(receipt.behavior)void training.load();
      const saved=receipt.board;
      initialBoard.current=JSON.parse(JSON.stringify(saved));setBoard(saved);setEntryDirty(false);setRootDirty(false);dirtyRoot.current=false;
      if(receipt.behavior){
        setRootRecord(receipt.behavior);setEntryBindings(receipt.policies || []);setResponseEnabled(null);initialPolicies.current=receipt.policies || [];
        rootSnapshot.current=null;setRootDraft(null);setChildPath([]);setChildDirty(false);setEditorNonce(value=>value+1);
      }
      setNotice('已保存');setError('');onBoardSaved?.(saved);
      return receipt.behavior;
    }catch(error){if(owner.current===token)setError(apiErrorText(error,'编排未保存，请检查图和入口。'));throw error;}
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
    }catch(error){if(owner.current===token)setError(apiErrorText(error,'编排未删除。'));}
  };
  const parent=currentRoot();
  const rootIssues=activeProjectionIssues.length?activeProjectionIssues:rootDraft?.issues || [];
  return <section className="response-workspace response-workspace--canvas statechart-workspace" aria-label="状态机画布" data-workboard-id={board?.board_id || (selection.projection?'policy:'+selection.policy_id:'draft')}>
    {!board || !rootRecord || initialized.current!==scope?<div className="response-workspace__loading">{error || '正在读取状态图…'}</div>:<>
      <BehaviorWorkspace key={editorKey} instanceId={`workboard-${unitId}`} active={active} card={card} catalog={catalog}
        record={childMode?child:rootRecord} workboardRoot={!childMode} canEdit={canEdit && (childMode || !readOnlyProjection)} busy={workboards.busy || training.busy || executionBusy}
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
                label={childMode?'行为名称':'编排名称'} disabled={!canEdit || !childMode && readOnlyProjection || workboards.busy || training.busy || executionBusy}
                onRename={childMode?renameBehavior:name=>setBoard(previous=>({...previous,name}))}/>{stateCount}
            </div>
            <div className="workspace-heading-actions">
              {!childMode && authoredEntries.length>0 && <>
                <span className="workspace-entry-status" data-automatic-status={automaticPending?'pending':pausedEntryCount?'paused':'enabled'}>{automaticStatus}</span>
                {canEdit && <button type="button" className="btn workspace-entry-toggle" disabled={workboards.busy || training.busy || executionBusy || stale || !!activeProjectionIssues.length}
                  title={`${automaticStatus}；保存编排后生效；不停止已在执行的流程`} onClick={toggleAutomaticEntries}>{pausedEntryCount?'启用编排':'暂停编排'}</button>}
              </>}
              {childMode?saveBehavior:canEdit && dirty && <button type="button" className="btn workboard-save" aria-label="保存编排" disabled={workboards.busy || training.busy || stale || !board.name.trim() || !!activeProjectionIssues.length || newBoard && !rootDraft?.definition?.graph?.nodes.length || !!rootDraft?.definition?.graph?.nodes.length && !rootDraft.complete} title={rootIssues[0] || (newBoard && !rootDraft?.definition?.graph?.nodes.length?'请先编排完整流程，再保存。':'')} onClick={()=>void saveRoot().catch(()=>{})}>保存</button>}
            </div></>,
          layout:({graphBounds})=>childMode?statechartParentLayout(parent,childPath[0].callId,graphBounds):{bounds:graphBounds,focusBounds:graphBounds},
          scene:childMode?context=><StatechartParentScene layout={context.layout} card={card} catalog={catalog} records={records}
            liveState={context.liveState} runFacts={context.runFacts} controlContext={context.controlContext}
            path={[parent,...childPath.map(item=>records.find(record=>record.teaching_id===item.id))].filter(Boolean)} onBack={goBack}/>:null,
        }}/>
      {(error || notice || stale || activeProjectionIssues.length>0) && <div className="response-canvas-feedback" role={error || stale || activeProjectionIssues.length?'alert':'status'}>{error || (stale?'编排已有新版本，当前草稿已保留，请重新打开。':activeProjectionIssues.join('；')) || notice}</div>}
      {menu==='delete' && <ConfirmationDialog title={`删除“${board.name}”？`} label="删除编排"
        danger confirmLabel="删除"
        pendingLabel="正在删除…" busy={workboards.busy || policies.busy} error={error}
        onCancel={()=>setMenu(null)} onConfirm={deleteBoard}/>}
      {pending && <ConfirmationDialog title="放弃未保存的修改？" label="共享行为尚未保存"
        danger confirmLabel="放弃"
        onCancel={()=>setPending(null)} onConfirm={()=>perform(pending)}/>}
    </>}
  </section>;
}
window.WorkboardWorkspace=WorkboardWorkspace;
