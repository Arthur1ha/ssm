/* Both device pages edit one versioned game. Only the winner's feedback is
 * writable. A null branch keeps the game's original sequence and decisions. */
const RPS_WINNERS={go2:'机器狗获胜',lamp:'智能灯获胜'};
const RPS_LIGHTS={SET_STEADY:'常亮',BLINK:'闪烁',TURN_OFF:'关灯'};

function gameFeedbackStep(value){
  if(!Object.hasOwn(RPS_LIGHTS,value))return {unit_id:'go2',action:'go2_sport',params:{cmd:value}};
  const rgb={r:255,g:200,b:80};
  return {unit_id:'esp32_desk_led',action:value,params:value==='TURN_OFF'?{}:
    value==='BLINK'?{...rgb,count:3}:{...rgb,brightness:30}};
}

const interactionConditions={first_round:'首轮分出胜负',rock:'胜方出石头',paper:'胜方出布',scissors:'胜方出剪刀'};
const interactionSequences=value=>value?.candidates || [value || []];
const findBehavior=(list,ref)=>list.find(row=>row.unit_id===ref.unit_id && row.teaching_id===ref.teaching_id);
const participant=unit=>unit==='go2'?'机器狗':'智能灯';

function gameFeedbackIssue(branches,behaviors){
  for(const [winner,branch] of Object.entries(branches)){
    if(!branch)continue;
    for(const [choice,steps] of interactionSequences(branch).entries()){
      const prefix=RPS_WINNERS[winner]+(branch.mode?' · 响应 '+(choice+1):'');
      if(!steps.length)return prefix+' 还没有动作或行为。';
      let sitting=false;
      for(const [index,item] of steps.entries()){
        const at=prefix+'的第'+(index+1)+'步';
        const chain=item.teaching_id?findBehavior(behaviors,item)?.steps:[item];
        if(!chain)return at+'引用的行为已不可用，请替换或移除。';
        for(const step of chain){
          if(step.action==='go2_sport'){
            if(sitting && step.params.cmd!=='RiseSit')return at+'前需要先让机器狗坐姿起身。';
            if(!sitting && step.params.cmd==='RiseSit')return at+'前机器狗已经站立，请移除起身动作。';
            sitting=step.params.cmd==='Sit';
          }
          if(step.action==='BLINK' && (!Number.isInteger(step.params.count) || step.params.count<1 || step.params.count>20))
            return at+'需要设置 1 到 20 次闪烁。';
        }
      }
    }
  }
  return '';
}

function actionName(step,settings){
  if(step.teaching_id)return findBehavior(settings.behaviors || [],step)?.name || '行为已不可用';
  if(step.action==='go2_sport')return settings.gestures[step.params.cmd] || '动作已不可用';
  return RPS_LIGHTS[step.action]+(step.action==='BLINK'?' × '+step.params.count:'');
}

function GameWorkspace({editorRef,onDirtyChange,onSavingChange,onEditableChange,locked}){
  const {useState,useEffect,useRef}=React;
  const [saved,setSaved]=useState(null),[draft,setDraft]=useState(null),[winner,setWinner]=useState(null);
  const [loading,setLoading]=useState(true),[saving,setSaving]=useState(false);
  const [error,setError]=useState(''),[notice,setNotice]=useState('');
  const [conflict,setConflict]=useState(false),[discard,setDiscard]=useState(false);
  const request=useRef(null),workspace=useRef(null);
  const [focus,setFocus]=useState({});
  const selectNode=(id,target={})=>{setWinner(id);setFocus(target);};
  const closeEditor=()=>{
    const key=[winner,focus.candidate,focus.step].join(':');
    const node=workspace.current.querySelector('[data-interaction-action="'+key+'"]')
      || workspace.current.querySelector('[data-game-winner="'+winner+'"]');
    selectNode(null);
    node?.focus({preventScroll:true});
  };
  const dirty=!!saved && JSON.stringify(draft)!==JSON.stringify(saved.branches);
  const issue=draft && gameFeedbackIssue(draft,saved.behaviors || []);
  const busy=loading || saving || locked || discard;
  const editable=!!saved?.can_edit;
  useEffect(()=>{onDirtyChange(dirty);return()=>onDirtyChange(false);},[dirty,onDirtyChange]);
  useEffect(()=>{onEditableChange(editable);return()=>onEditableChange(false);},[editable,onEditableChange]);
  useEffect(()=>{onSavingChange(saving);return()=>onSavingChange(false);},[saving,onSavingChange]);

  const sync=async save=>{
    if(request.current)return;
    const controller=new AbortController();
    request.current=controller;
    setError('');setNotice('');setDiscard(false);
    if(save)setSaving(true);else setLoading(true);
    try{
      const result=save?await apiClient.saveGame({expected_revision:saved.revision,branches:draft},controller.signal)
        :await apiClient.getGame(controller.signal);
      if(controller.signal.aborted)return;
      setSaved(result);setDraft(result.branches);setConflict(false);
      if(save)setNotice('已保存，下局生效');
      else selectNode(null);
    }catch(err){
      if(controller.signal.aborted)return;
      if(err.status===409)setConflict(true);
      setError(err.status===409?'互动编排已更新，草稿仍保留。请重新加载后修改。':
        err.status===404?'请先将机器狗和智能灯加入同一空间。':
        err.status===422?'请检查动作顺序和灯光参数。':
        apiErrorText(err,save?'未确认保存结果，请重新加载核对。':'未能读取互动编排。'));
    }finally{
      if(request.current===controller){
        request.current=null;setLoading(false);setSaving(false);
      }
    }
  };
  useEffect(()=>{
    void sync(false);
    return()=>{request.current?.abort();request.current=null;};
  },[]);

  const update=branches=>{
    if(!editable || busy || request.current)return false;
    setDraft(branches);setNotice('');
    if(!conflict)setError('');
    return true;
  };
  React.useImperativeHandle(editorRef,()=>({
    getDraft:()=>saved && {revision:saved.revision,branches:draft,winner,can_edit:editable,busy:!!busy},
    applyDraft:branches=>{
      if(!update(branches))return false;
      const changed=Object.keys(RPS_WINNERS).find(id=>JSON.stringify(branches[id])!==JSON.stringify(draft[id]));
      if(changed)selectNode(changed);
      return true;
    }
  }));

  return <div className="interaction-workspace" ref={workspace} aria-busy={loading || saving}>
    <div className="interaction-workspace__heading">
      <strong>石头剪刀布</strong>
      {saved && <span role="status">{!editable?'只读':dirty?'未保存':notice || '点击胜负分支或动作进行编辑'}</span>}
      {editable && <button type="button" className="btn btn--accent" aria-label="保存互动编排"
        disabled={busy || conflict || !dirty || !!issue} onClick={()=>sync(true)}>{saving?'保存中…':'保存'}</button>}
    </div>
    <div className="interaction-workspace__body">
      {loading && <p role="status">正在读取互动编排…</p>}
      {error && <div role="alert">{error} <button type="button" className="btn" disabled={busy}
        onClick={()=>dirty?setDiscard(true):sync(false)}>重新加载</button></div>}
      {saved && <>
        <InteractionGraph draft={draft} settings={saved} winner={winner} focus={focus}
          onSelect={selectNode} disabled={busy || !editable}/>
        {issue && <p role="alert">{issue}</p>}
        {winner && editable && <GameFeedbackEditor key={winner} winner={winner} branch={draft[winner]}
          settings={saved} focus={focus} disabled={busy} onClose={closeEditor}
          onChange={(branch,target)=>{
            if(update({...draft,[winner]:branch}) && (target || !branch || branch.mode!==draft[winner]?.mode))
              setFocus(target || {});
          }}/>}
      </>}
    </div>
    {discard && <ConfirmationDialog title="放弃未保存的修改并重新加载？" danger confirmLabel="重新加载"
      onCancel={()=>setDiscard(false)} onConfirm={()=>sync(false)}/>}
  </div>;
}
function InteractionEntry({unitId,active,onOpen}){
  if(unitId && !['go2','esp32_desk_led'].includes(unitId))return null;
  return <section className="teaching-library__group" aria-label="互动编排">
    <span className="teaching-library__group-label">互动编排 <span>1</span></span>
    <button type="button" className={'teaching-library__entry'+(active?' is-selected':'')}
      data-interaction-id="rps_siege" aria-pressed={active} onClick={onOpen}><span>石头剪刀布</span></button>
  </section>;
}

// The host owns navigation only. Omitting chatTarget renders a standalone workbench.
function InteractionWorkspace({card,chatTarget,onDirtyChange,onSavingChange,locked=false}){
  const editorRef=React.useRef(null);
  const [editable,setEditable]=React.useState(false),[saving,setSaving]=React.useState(false);
  const reportSaving=React.useCallback(value=>{setSaving(value);onSavingChange?.(value);},[onSavingChange]);
  const reportDirty=React.useCallback(value=>onDirtyChange?.(value),[onDirtyChange]);
  const chat=<GameDraftChat card={card} editorRef={editorRef} editable={editable && !saving && !locked}/>;
  const editor=<GameWorkspace editorRef={editorRef} locked={locked} onDirtyChange={reportDirty}
    onSavingChange={reportSaving} onEditableChange={setEditable}/>;
  if(chatTarget===undefined)return <div className="interaction-standalone">{editor}{chat}</div>;
  return <>{editor}{chatTarget && ReactDOM.createPortal(chat,chatTarget)}</>;
}
Object.assign(window,{InteractionWorkspace,InteractionEntry});

// Draft prompts must never fall through to the physical command channel.
function GameDraftChat({card,editorRef,editable}) {
  const [messages,setMessages]=React.useState([{id:'welcome',type:'ai',
    text:'这里可以修改石头剪刀布的胜负反馈。先看画布上的草稿，保存后下局生效。'}]);
  const [busy,setBusy]=React.useState(false);
  const pending=React.useRef(null);
  React.useEffect(()=>()=>pending.current?.abort(),[]);
  const append=(type,text)=>setMessages(rows=>[...rows,{type,text}]);
  const send=async text=>{
    const draft=editorRef.current?.getDraft();
    if(!editable || !draft?.can_edit || draft.busy || !text.trim())return;
    pending.current?.abort();
    const controller=new AbortController();
    pending.current=controller;
    setBusy(true);
    append('user',text);
    try {
      const result=await apiClient.previewGame({unit_id:card.unit_id,message:text,
        expected_revision:draft.revision,winner:draft.winner,branches:draft.branches},controller.signal);
      if(controller.signal.aborted)return;
      const current=editorRef.current?.getDraft();
      if(!current || current.busy || !current.can_edit || current.revision!==draft.revision
          || current.winner!==draft.winner || JSON.stringify(current.branches)!==JSON.stringify(draft.branches)) {
        append('system','画布已变化，已保留你当前的编辑。请重新描述修改。');
        return;
      }
      const changed=JSON.stringify(result.branches)!==JSON.stringify(current.branches);
      if(changed && editorRef.current.applyDraft(result.branches)===false) {
        append('system','当前无法修改画布，请稍后重试。');
        return;
      }
      append('ai',result.speech || (changed?'已更新画布草稿。':'请说明哪一方获胜，以及之后要做什么。'));
    } catch(error) {
      if(!controller.signal.aborted)append('system',error.status===409?'互动编排已有新版本，请重新打开后编辑。':
        error.status===422?'请检查动作顺序、灯光参数和指令长度。':apiErrorText(error,'暂时无法生成建议，可以直接在画布上编辑。'));
    } finally {
      if(pending.current===controller){pending.current=null;setBusy(false);}
    }
  };
  return <ChatPanel messages={messages} agents={[card]} defaultAgent={card.unit_id}
    busy={busy} disabled={!editable} onSend={send} onStop={()=>pending.current?.abort()}
    placeholder="描述胜负反馈，只修改草稿…" suggestionsPlacement="welcome"
    suggestions={messages.length===1 ? ['机器狗赢了就跳舞，灯闪三下庆祝','灯赢了就让机器狗坐下'] : []}/>;
}
