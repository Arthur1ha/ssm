/* Shared teaching management card; device authoring lives in BehaviorWorkspace. */
function TrainingParameterInput({field,value,onChange}) {
  const schema=field.schema;
  const numeric=['integer','number'].includes(schema.type);
  const choices=schema.enum?.map(choice=>trainingValueText(choice,schema));
  const placeholder=field.path==='cooldown_s' ? '清空为无间隔' : choices ? `例如：${choices.slice(0,3).join('、')}` : schema.type==='boolean' ? '是 / 否'
    : numeric && (schema.minimum!=null || schema.maximum!=null) ? `${schema.minimum ?? '不限'}–${schema.maximum ?? '不限'}` : undefined;
  return <input {...ssmInputAttributes[numeric ? schema.type==='integer' ? 'numeric' : 'decimal' : 'text']}
    aria-label={field.label.endsWith('参数') ? field.label : `${field.label}参数`} value={value} onChange={event=>onChange(event.target.value)}
    type="text" required={field.path!=='cooldown_s'}
    minLength={schema.type==='string' && !schema.enum ? schema.minLength : undefined}
    maxLength={schema.type==='string' && !schema.enum ? schema.maxLength : undefined} placeholder={placeholder}/>;
}

function TrainingRuleContent({record,catalog,values,onChange}) {
  const projected=trainingRecordProjection(record?.after && !record.definition ? {...record.after,stepSummaries:record.stepSummaries} : record,catalog);
  const groups=trainingRuleView(projected,catalog);
  return <div className="training-rule-content">
    {groups.map((group,index)=><section className="training-rule-group" key={index}>
      <div className="training-rule-group__heading"><span>{group.label}</span><strong>{group.value}</strong></div>
      {group.description && <p className="training-rule-group__description">{group.description}</p>}
      {group.fields.length>0 && <div className="training-rule-group__parameters">
        <dl className="training-rule-parameters">
          {group.fields.map(field=><div key={field.path}>
            <dt>{field.label}</dt><dd>
              {values && field.editable ? <TrainingParameterInput field={field} value={values[field.path]}
                onChange={value=>onChange(field.path,value)}/> : <span>{trainingValueText(field.value,field.schema)}</span>}
            </dd>
            {values && field.editable && field.schema.description && <p className="training-rule-parameters__hint">{field.schema.description}</p>}
          </div>)}
        </dl>
      </div>}
      {group.conditions && <p className="training-rule-group__condition"><span>条件</span>{group.conditions}</p>}
      {group.goal && <p className="training-rule-group__description">{group.goal}</p>}
    </section>)}
  </div>;
}

function TrainingRuleCard({record,catalog,onSave,onRemove,unconfirmed,className=''}) {
  const [base,setBase]=React.useState(null);
  const [values,setValues]=React.useState({});
  const [busy,setBusy]=React.useState(false);
  const [error,setError]=React.useState('');
  const [saved,setSaved]=React.useState(null);
  const [success,setSuccess]=React.useState('');
  const [pendingAction,setPendingAction]=React.useState('');
  const latch=React.useRef(false);
  const editCatalog=React.useRef(null);
  const live=saved?.teaching_id===record.teaching_id && saved.revision>record.revision ? saved : record;
  const stale=base && (unconfirmed || live.revision!==base.revision || live.capability_hash!==base.capability_hash
    || catalog?.hash && base.capability_hash && catalog.hash!==base.capability_hash);
  const fields=trainingRuleView(live,catalog).flatMap(group=>group.fields);
  const editable=onSave && !unconfirmed && fields.some(field=>field.editable);
  const begin=()=>{
    editCatalog.current=catalog;
    setBase(live);setError('');setSuccess('');
    setValues(Object.fromEntries(fields.filter(field=>field.editable).map(field=>[field.path,trainingFieldInputValue(field)])));
  };
  let dirty=false;
  if (base) {
    try {const p=trainingParameterPatch(base,editCatalog.current,values);dirty=!!(p.steps.length || Object.keys(p.event_params).length || 'emotion' in p || 'cooldown_s' in p || 'event_target' in p);}
    catch (_) {dirty=true;}
  }
  const execute=async (callback,action='save')=>{
    if(latch.current)return;latch.current=true;setBusy(true);setError('');setSuccess('');setPendingAction(action);
    try {await callback();}catch(e){setError(e.message || '本次修改未完成，请重试');}
    finally{latch.current=false;setBusy(false);setPendingAction('');}
  };
  const submit=event=>{
    event.preventDefault();if(stale || !dirty)return;
    execute(async()=>{
      const result=await onSave(base,trainingParameterPatch(base,editCatalog.current,values));
      if(!result)throw new Error('事件未更新，请稍后重试');
      setSaved(result);setBase(null);setSuccess('已更新');
    });
  };
  const remove=()=>execute(async()=>{
    if(await onRemove(live)===false)throw new Error('规则未删除，请稍后重试');
  },'remove');
  const previous=trainingPreviousRecord(live);
  const title=trainingRuleHeading(live,catalog);
  const loaded=live.desired_status==='enabled' && live.loaded_revision===live.revision && live.load_status==='loaded';
  const displayStatus=success || (live.desired_status==='disabled' ? '未启用' : unconfirmed ? '需重新确认' : loaded ? '已生效' : '等待设备加载');
  return <article className={`training-inspector__card ${className}${unconfirmed ? ' is-unconfirmed' : ''}`}
    data-teaching-id={record.teaching_id} aria-busy={busy}>
    {!base && <div className="training-inspector__heading">
      <h3 className="training-rule-title">{title}</h3>
      <div className="training-record__actions">
        {editable && <button type="button" className="training-icon-action training-inspector__revise" aria-label="修改参数" title="修改参数" disabled={busy} onClick={begin}><Icon name="pencil" size={16} sw={1.5}/></button>}
        {onRemove && <button type="button" className="training-icon-action training-icon-action--danger" aria-label="删除规则" title="删除规则" disabled={busy} onClick={remove}><Icon name="trash" size={16}/></button>}
      </div>
    </div>}
    <span className={`training-inspector__status${!loaded && !success ? ' is-muted' : ''}${success ? ' training-save-success' : ''}`} role="status">{displayStatus}</span>
    {!base && (live.definition?.steps?.length || 0)>1 && <TrainingEventChain view={trainingTransitionView(live,catalog)}/>}
    <form {...ssmInputAttributes.form} onSubmit={submit} onKeyDown={event=>{
      if(event.key==='Escape' && base){event.stopPropagation();if(!busy){setBase(null);setError('');}}
    }}>
      <fieldset disabled={busy}>
        <TrainingRuleContent record={base || live} catalog={base ? editCatalog.current : catalog}
          values={base ? values : undefined} onChange={(path,value)=>setValues(old=>({...old,[path]:value}))}/></fieldset>
      {unconfirmed && <p className="training-inspector__notice">设备能力已变化，需要重新确认事件。</p>}
      {(error || stale) && <p className="training-error" role="alert">{stale ? '事件已更新，请重新载入后再修改' : error}</p>}
      {base && <div className="training-parameter-actions">
        <button type="button" className="btn" disabled={busy} onClick={()=>{setBase(null);setError('');}}>{stale ? '重新载入' : '取消'}</button>
        <button type="submit" className={`btn${dirty ? ' btn--accent' : ''}`} aria-busy={busy} disabled={busy || stale || !dirty || !editable}>{pendingAction==='save' && <span className="training-save-spinner" aria-hidden="true"/>}{pendingAction==='save' ? '保存中…' : '保存'}</button>
      </div>}
    </form>
    {!base && previous && <details className="training-inspector__previous"><summary>修改记录</summary>
      <TrainingRuleChanges before={previous} after={live} catalog={catalog}/></details>}
  </article>;
}

function TrainingRuleChanges({before,after,catalog}) {
  const changes=trainingRuleChanges(before,after,catalog);
  return changes.length>0 ? <dl className="training-rule-changes" aria-label="规则变更">
    {changes.map(change=><div key={change.key}><dt>{change.label}</dt><dd>
      <span className="training-rule-changes__before">{change.before}</span><span aria-label="改为">→</span><span>{change.after}</span>
    </dd></div>)}
  </dl> : null;
}

Object.assign(window, {TrainingRuleContent,TrainingRuleCard,TrainingRuleChanges});
