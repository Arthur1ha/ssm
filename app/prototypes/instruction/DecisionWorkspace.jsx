/* A complete agreement, with its referenced teaching expanded in the same workspace. */
function InstructionDecisionWorkspace({records,onViewBehavior,intents,onChange,openedRecord,behaviorDirty,behaviorEditor}) {
  const [selectedId,setSelectedId]=React.useState(intents[0]?.id);
  const [editing,setEditing]=React.useState(null);
  const [expandedId,setExpandedId]=React.useState(null);
  const [input,setInput]=React.useState('给大家来段欢迎表演');
  const [result,setResult]=React.useState(null),[feedback,setFeedback]=React.useState('');
  const [creating,setCreating]=React.useState(false),[draft,setDraft]=React.useState(null),[draftError,setDraftError]=React.useState('');
  const [brief,setBrief]=React.useState('把「向客人致意」「向大家致意」理解为「礼貌致意」，执行「简单招呼」教导。');
  const scroller=React.useRef(null),lower=React.useRef(null),context=React.useRef(null),scrollRequested=React.useRef(false);
  const rule=intents.find(row=>row.id===selectedId) || intents[0];
  const options=records.filter(row=>row.desired_status==='enabled');
  const target=options.find(row=>row.teaching_id===rule?.teaching_id);
  const expanded=!!expandedId && expandedId===openedRecord?.teaching_id;
  const references=intents.filter(row=>row.teaching_id===openedRecord?.teaching_id);
  const clearResult=()=>{setResult(null);setFeedback('');};
  const patch=change=>{onChange(current=>current.map(row=>row.id===rule.id?{...row,...change}:row));clearResult();};
  React.useEffect(()=>{
    const showTeaching=event=>{
      const id=event.detail.teachingId;
      setSelectedId(current=>intents.find(row=>row.id===current)?.teaching_id===id?current:intents.find(row=>row.teaching_id===id)?.id || current);
      scrollRequested.current=true;setExpandedId(id);setEditing(null);
    };
    const showTest=event=>{
      setResult(event.detail);setInput(event.detail.input);setFeedback('');
      if(event.detail.ruleId)setSelectedId(event.detail.ruleId);
      setExpandedId(null);setEditing(null);
    };
    window.addEventListener('instruction-prototype-open-teaching',showTeaching);
    window.addEventListener('instruction-prototype-decision',showTest);
    return()=>{window.removeEventListener('instruction-prototype-open-teaching',showTeaching);window.removeEventListener('instruction-prototype-decision',showTest);};
  },[intents]);
  React.useLayoutEffect(()=>{
    if(!expanded || !scrollRequested.current)return;
    scrollRequested.current=false;
    const frame=requestAnimationFrame(()=>{
      const main=scroller.current,editor=lower.current;if(!main || !editor)return;
      main.scrollTo({top:main.scrollTop+editor.getBoundingClientRect().top-main.getBoundingClientRect().top-(context.current?.offsetHeight || 0)-10,behavior:'instant'});
    });
    return()=>cancelAnimationFrame(frame);
  },[expanded,expandedId,openedRecord?.teaching_id]);
  const test=(text=input)=>{
    const decision=instructionPrototype.previewIntents(text,intents);setInput(text);setResult(decision);setFeedback('');
    if(decision.ruleId)setSelectedId(decision.ruleId);
  };
  const correct=()=>{
    const matched=result.status==='matched',id=matched?result.ruleId:rule?.id;if(!id)return;
    const updated=intents.map(row=>{
      if(row.id!==id)return row;
      const examples=(row.examples || []).filter(value=>value!==result.input),exclusions=(row.exclusions || []).filter(value=>value!==result.input);
      return {...row,examples:matched?examples:[...examples,result.input],exclusions:matched?[...exclusions,result.input]:exclusions};
    });
    onChange(updated);setSelectedId(id);setResult(instructionPrototype.previewIntents(input,updated));
    setFeedback(matched?'已加入这个意图的理解边界，并重新测试。':'已补充为这个意图的表达示例，并重新测试。');
  };
  const add=next=>{
    const row=next || {id:'intent_'+crypto.randomUUID(),name:'新的约定',description:'',phrase:'',examples:[],exclusions:[],mode:'semantic',teaching_id:options[0]?.teaching_id || '',enabled:true};
    onChange(current=>[...current,row]);setSelectedId(row.id);setExpandedId(null);setEditing('intent');setCreating(false);setDraft(null);clearResult();
  };
  const generate=()=>{
    const name=brief.match(/理解(?:为|成)[「“"]([^」”"]+)[」”"]/)?.[1],teachingName=brief.match(/执行[「“"]([^」”"]+)[」”"]/)?.[1];
    const teaching=options.find(row=>row.name===teachingName);
    if(!name || !teaching){setDraftError('本原型支持上面的示例写法，也可以直接添加后编辑。');setDraft(null);return;}
    const examples=[...brief.split(/理解(?:为|成)/)[0].matchAll(/[「“"]([^」”"]+)[」”"]/g)].map(match=>match[1]);
    setDraft({id:'intent_'+crypto.randomUUID(),name,description:brief,phrase:examples[0] || name,examples:examples.length?examples:[name],exclusions:[],mode:'semantic',teaching_id:teaching.teaching_id,enabled:true});setDraftError('');
  };
  const choose=id=>{setSelectedId(id);setExpandedId(null);setEditing(null);clearResult();if(scroller.current)scroller.current.scrollTop=0;};
  return <section className="agreement-workspace" aria-label="智能行为编排">
    <aside className="agreement-library" aria-label="智能行为约定">
      <div className="agreement-library__heading">智能行为</div>
      {intents.map(row=><button type="button" key={row.id} data-agreement-id={row.id} aria-pressed={row.id===rule?.id} onClick={()=>choose(row.id)}><strong>{row.name || '新的约定'}</strong><small>→ {options.find(item=>item.teaching_id===row.teaching_id)?.name || '待关联教导'}</small></button>)}
      <button type="button" className="agreement-library__add" onClick={()=>add()}>＋ 添加约定</button>
      <button type="button" className="agreement-library__natural" onClick={()=>{setCreating(true);setDraft(null);setDraftError('');}}>用自然语言定义…</button>
      <small className="agreement-library__future">后续可加入信息、记忆、目标与反馈等条件。</small>
    </aside>
    <div className="agreement-main">
      <header className="agreement-header"><div><h2>智能行为编排</h2><p>主人说什么，机器狗如何理解，然后做什么？</p></div><span>上层选教导 · 下层编排执行</span></header>
      <div className="agreement-scroll" ref={scroller}>
        {expanded && <div className="agreement-context" ref={context}><span>选择依据</span><strong>“{rule?.phrase || rule?.name}”</strong><i>→</i><strong>{rule?.name}</strong><i>→</i><b>教导：{openedRecord?.name}</b><button type="button" data-collapse-teaching onClick={()=>setExpandedId(null)}>收起下层 ⌃</button></div>}
        {rule && <IntelligenceCanvas key={rule.id} intent={rule} teaching={target} selected={editing} onEdit={kind=>setEditing(editing===kind?null:kind)} onPatch={patch} onExpand={()=>expanded && expandedId===target?.teaching_id?setExpandedId(null):target && onViewBehavior(target.teaching_id)} expanded={expanded && expandedId===target?.teaching_id} result={result}/>}
        {editing && rule && <section className="agreement-definition" aria-label="编辑上层约定"><div className="agreement-definition__heading"><strong>{editing==='input'?'编辑主人表达':editing==='intent'?'编辑意图定义':'关联已有教导'}</strong><button type="button" aria-label="收起约定编辑" onClick={()=>setEditing(null)}>收起 ⌃</button></div>
          <div className="agreement-definition__fields">
            {editing==='input' && <label>主人可能说什么？<input data-intent-phrase value={rule.phrase} onChange={event=>patch({phrase:event.target.value,examples:[event.target.value,...(rule.examples || []).filter(value=>value!==rule.phrase)]})}/></label>}
            {editing==='intent' && <><label>意图名称<input data-intent-name value={rule.name} onChange={event=>patch({name:event.target.value})}/></label><label>意图具体代表什么？<textarea data-intent-description rows={2} value={rule.description} onChange={event=>patch({description:event.target.value})}/></label><label>其他表达，每行一句<textarea data-intent-examples rows={3} value={(rule.examples || []).filter(value=>value!==rule.phrase).join('\n')} onChange={event=>patch({examples:[rule.phrase,...event.target.value.split('\n')]})}/></label><label>哪些表达不应该匹配？<textarea data-intent-exclusions rows={3} value={(rule.exclusions || []).join('\n')} onChange={event=>patch({exclusions:event.target.value.split('\n')})}/></label></>}
            {editing==='teaching' && <label>选择已有教导<select data-decision-teaching value={rule.teaching_id} onChange={event=>{patch({teaching_id:event.target.value});setExpandedId(null);}}><option value="">请选择</option>{options.map(row=><option key={row.teaching_id} value={row.teaching_id}>{row.name}</option>)}</select><small>关联后，动作概览直接显示在上层；展开可编辑内部状态机。</small></label>}
          </div>
        </section>}
        <section className="agreement-lower-layer" ref={lower} hidden={!expanded} aria-label="下层：如何执行教导">
          <div className="agreement-lower-heading"><div><small>下层 · 如何执行教导</small><h3>{openedRecord?.name || '教导内部'} {behaviorDirty && <span>尚未保存</span>}</h3></div><small>编辑同一份已有教导 · 保存后更新上层概览</small></div>
          <div className="agreement-references"><span>由这些意图选择：</span>{references.map(row=><button type="button" key={row.id} onClick={()=>{setSelectedId(row.id);setEditing(null);}}>{row.name}</button>)}{references.length>1 && <small>修改这份教导，会影响以上约定。</small>}</div>
          <div className="agreement-embedded-board">{behaviorEditor}</div>
        </section>
        <section className="agreement-test decision-test" aria-label="测试完整智能行为约定"><div className="decision-test__heading"><h3>试一句话，看看机器狗会做什么</h3><small>示例理解 · 不执行真机动作</small></div>
          <div className="decision-test__input"><input aria-label="测试决策输入" value={input} onChange={event=>{setInput(event.target.value);clearResult();}} onKeyDown={event=>{if(event.key==='Enter' && input.trim()){event.preventDefault();test();}}}/><button type="button" onClick={()=>test()} disabled={!input.trim()}>测试这句话</button></div>
          <div className="decision-test__examples">{['给大家来段欢迎表演','打个招呼','我今天有点无聊'].map(text=><button type="button" key={text} onClick={()=>test(text)}>{text}</button>)}</div><InstructionDecisionResult decision={result}/>
          {result?.status==='matched' && <button type="button" className="agreement-test__expand" onClick={()=>onViewBehavior(result.teachingId)}>展开教导，查看完整执行内容 ⌄</button>}
          {result && rule && ['matched','unmatched'].includes(result.status) && <div className="intent-correction"><span>理解不对？</span><button type="button" onClick={correct}>{result.status==='matched'?'这句话不该匹配这个意图':`这句话应该属于「${rule.name}」`}</button></div>}{feedback && <p className="intent-feedback" role="status">{feedback}</p>}
          <p className="intent-scope">未匹配时先询问。当前只识别同一意图的不同表达，不主动推断隐含需求。</p>
        </section>
      </div>
      {creating && <section className="agreement-create" aria-label="自然语言定义约定"><div className="agreement-definition__heading"><strong>用自然语言定义智能行为</strong><button type="button" aria-label="关闭自然语言定义" onClick={()=>setCreating(false)}>×</button></div><div className="intent-create"><label>描述主人怎么说，机器狗应该做什么<textarea aria-label="自然语言定义意图" rows={3} value={brief} onChange={event=>{setBrief(event.target.value);setDraft(null);setDraftError('');}}/></label><div className="intent-create__actions"><button type="button" onClick={generate}>生成草稿（示例）</button><small>未接入真实模型</small></div>{draftError && <p role="status">{draftError}</p>}{draft && <div className="intent-create__preview"><span><strong>{draft.name}</strong> → 教导：{options.find(row=>row.teaching_id===draft.teaching_id)?.name}<small>{draft.examples.join(' / ')}</small></span><button type="button" onClick={()=>add(draft)}>确认添加</button></div>}</div></section>}
    </div>
  </section>;
}
window.InstructionDecisionWorkspace=InstructionDecisionWorkspace;
