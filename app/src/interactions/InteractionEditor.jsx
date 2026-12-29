function FeedbackSequence({steps,settings,disabled,onChange,selectedStep}){
  const [reference,setReference]=React.useState(false);
  const {gestures,behaviors=[]}=settings;
  const options=<>
    <optgroup label="机器狗">{Object.entries(gestures).map(([cmd,name])=><option key={cmd} value={cmd}>机器狗 · {name}</option>)}</optgroup>
    <optgroup label="智能灯">{Object.entries(RPS_LIGHTS).map(([id,name])=><option key={id} value={id}>智能灯 · {name}</option>)}</optgroup>
  </>;
  const references=behaviors.map(({unit_id,teaching_id,name},index)=>
    <option key={unit_id+':'+teaching_id} value={index}>{participant(unit_id)} · {name}</option>);
  const referenceAt=index=>{
    const {unit_id,teaching_id}=behaviors[index];
    return {unit_id,teaching_id};
  };
  const edit=(index,next,focus)=>onChange(steps.map((step,i)=>i===index?next:step),focus);
  const remove=index=>{
    const remaining=steps.filter((_,i)=>i!==index);
    onChange(remaining,Math.min(index,remaining.length-1));
  };
  const move=(index,to)=>{
    const updated=steps.slice();
    updated.splice(to,0,updated.splice(index,1)[0]);
    onChange(updated,to);
  };
  return <>
    <div className="behavior-sequence" aria-label="按顺序执行的动作">
      {steps.map((step,index)=>{
        const patch=params=>edit(index,{...step,params:{...step.params,...params}});
        const linked=step.teaching_id && findBehavior(behaviors,step);
        return <div className="game-feedback__step" key={index} data-selected={selectedStep===index}>
          <span className="behavior-step__number">{index+1}</span>
          <BehaviorKindIcon kind={step.teaching_id?'behavior':'action'}/>
          <select aria-label={'第'+(index+1)+'步'+(step.teaching_id?'引用行为':'动作')} disabled={disabled}
            value={step.teaching_id?behaviors.indexOf(linked):step.params.cmd || step.action}
            onChange={event=>{
              const value=event.target.value;
              edit(index,behaviors[value]?referenceAt(value):gameFeedbackStep(value),index);
            }}>
            {step.teaching_id && !linked && <option value="-1" disabled>行为已不可用</option>}
            {options}
            {!!behaviors.length && <optgroup label="引用行为">{references}</optgroup>}
          </select>
          {['SET_STEADY','BLINK'].includes(step.action) && <BehaviorColorField
            values={step.params} schema={{properties:{brightness:step.action==='SET_STEADY'?{minimum:1,maximum:255}:null}}}
            disabled={disabled} allowInherit={false} onPatch={patch}/>}
          {step.action==='SET_STEADY' && <span>亮度 {Math.round(step.params.brightness/255*100)}%</span>}
          {step.action==='BLINK' && <label>闪烁 <input type="number" min="1" max="20" step="1" aria-label="闪烁次数" disabled={disabled}
            value={step.params.count} onChange={event=>patch({count:event.target.value===''?'':Number(event.target.value)})}/> 次</label>}
          <div className="behavior-step__tools">
            {steps.length>1 && <><button type="button" disabled={disabled || !index} aria-label={'上移第'+(index+1)+'步'} onClick={()=>move(index,index-1)}>↑</button>
              <button type="button" disabled={disabled || index===steps.length-1} aria-label={'下移第'+(index+1)+'步'} onClick={()=>move(index,index+1)}>↓</button></>}
            <button type="button" disabled={disabled} aria-label={'移除第'+(index+1)+'步'} onClick={()=>remove(index)}>移除</button>
          </div>
          {linked && <small>引用版本 {linked.revision} · {linked.steps.map(s=>actionName(s,settings)).join(' → ')}</small>}
        </div>;
      })}
    </div>
    <div className="behavior-execution-type">
      <ExecutionTypeSwitch reference={reference} editable={!disabled} onChange={value=>setReference(value==='behavior')}/>
      {reference?<select aria-label="添加引用行为" value="" disabled={disabled || !behaviors.length || steps.length>=6}
        onChange={event=>onChange([...steps,referenceAt(event.target.value)],steps.length)}>
        <option disabled value="">＋ 引用行为</option>{references}</select>:
        <select aria-label="添加动作" value="" disabled={disabled || steps.length>=6}
          onChange={event=>onChange([...steps,gameFeedbackStep(event.target.value)],steps.length)}>
          <option disabled value="">{steps.length>=6?'已添加 6 步':'＋ 添加动作'}</option>{options}</select>}
    </div>
    {reference && <p>{behaviors.length?'仅引用行为库中兼容的动作链，下局跟随最新版本。':'暂无可引用的行为。请先在行为库保存由兼容表演或灯光动作组成的动作链。'}</p>}
  </>;
}

function GameFeedbackEditor({winner,branch,settings,disabled,onChange,focus,onClose}){
  const body=React.useRef(null);
  React.useLayoutEffect(()=>{
    const area=body.current;
    const candidate=area.querySelector('[data-candidate="true"]');
    const field=candidate?.querySelector('.game-feedback__step[data-selected="true"] select')
      || candidate?.querySelector('.behavior-execution-type select')
      || area.querySelector('[aria-label="响应决策"]');
    if(!field)return;
    field.focus({preventScroll:true});
    // Keep the canvas stationary even when the selected step is below the fold.
    const frame=area.getBoundingClientRect(),target=field.getBoundingClientRect();
    if(!candidate)area.scrollTop=0;
    else if(target.top<frame.top || target.bottom>frame.bottom)
      area.scrollTop+=(target.top+target.bottom-frame.top-frame.bottom)/2;
  },[focus,winner]);
  const [choosing,setChoosing]=React.useState(false);
  const sequences=interactionSequences(branch);
  const decision=branch?.mode?branch:{mode:'fixed'};
  function update(patch,nextFocus){
    setChoosing(false);
    if(!patch.mode){onChange({...branch,...patch},nextFocus);return;}
    if(patch.mode==='fixed'){
      if(sequences.length>1)setChoosing(true);
      else onChange(sequences[0].length?sequences[0]:null,{});
    }else if(patch.mode==='conditions'){
      onChange({mode:'conditions',condition:'first_round',instructions:'',candidates:[sequences[0],sequences[1] || []]},{});
    }else onChange({mode:'agent',instructions:'',candidates:sequences},{});
  }
  return <section className="game-feedback" aria-label={RPS_WINNERS[winner]+'后的动作'}
    onKeyDown={event=>{
      if(event.key!=='Escape' || event.defaultPrevented)return;
      event.stopPropagation();
      onClose();
    }}>
    <div className="game-feedback__title">
      <BehaviorKindIcon kind="guard"/><strong>{RPS_WINNERS[winner]}后</strong>
      <button type="button" className="btn" disabled={!branch || disabled} onClick={()=>{setChoosing(false);onChange(null,{});}}>恢复默认</button>
      <button type="button" className="btn" aria-label="关闭节点编辑" onClick={onClose}>×</button>
    </div>
    <div className="game-feedback__body" ref={body}>
      <DecisionFields decision={decision} editable={!disabled} onChange={update}>
        {choosing && <div className="behavior-response-choice"><p>选择要保留的固定响应</p>
          {sequences.map((seq,i)=><button key={i} type="button" disabled={disabled || !seq.length}
            onClick={()=>{setChoosing(false);onChange(seq,{});}}>响应 {i+1}</button>)}
          <button type="button" onClick={()=>setChoosing(false)}>取消选择</button></div>}
        {decision.mode==='conditions' && <label className="response-field"><span>判断条件</span>
          <select aria-label="判断条件" value={branch.condition} disabled={disabled} onChange={event=>update({condition:event.target.value})}>
            {Object.entries(interactionConditions).map(([value,name])=><option key={value} value={value}>{name}</option>)}</select></label>}
      </DecisionFields>
      {!branch && <p>当前使用默认流程。添加动作或引用行为会替换这一方获胜后的整条响应。</p>}
      {decision.mode==='agent' && <p>由胜方根据本局情况选择一条响应，也可以不回应。</p>}
      {sequences.map((steps,index)=><div className="interaction-candidate" data-candidate={focus?.candidate===index} key={index}>
        {branch?.mode && <strong>{branch.mode==='conditions'?(index?'否则':'满足条件时'):'候选响应 '+(index+1)}</strong>}
        <FeedbackSequence steps={steps} settings={settings} disabled={disabled}
          selectedStep={focus?.candidate===index?focus.step:undefined}
          onChange={(items,step)=>{
            const nextFocus=step===undefined?undefined:step<0?{candidate:index}:{candidate:index,step};
            if(!branch?.mode)onChange(items.length?items:null,items.length?nextFocus:{});
            else update({candidates:sequences.map((seq,i)=>i===index?items:seq)},nextFocus);
          }}/>
        {decision.mode==='agent' && sequences.length>1 && <button className="btn" type="button" disabled={disabled}
          onClick={()=>update({candidates:sequences.filter((_,i)=>index!==i)},{})}>移除此响应</button>}
      </div>)}
      {decision.mode==='agent' && sequences.length===1 && <button className="btn" type="button" disabled={disabled}
        onClick={()=>update({candidates:[...sequences,[]]},{candidate:1})}>＋ 添加响应</button>}
    </div>
  </section>;
}

window.GameFeedbackEditor=GameFeedbackEditor;
