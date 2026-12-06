function ResponseCandidateConditions({catalog,value=[],mode,disabled,onChange,label='条件'}) {
  const fields=Object.entries(catalog?.state_fields || {}).filter(([key])=>key!=='requester_is_owner');
  const initial=spec=>spec.type==='boolean'?true:spec.enum?.[0] || '';
  return <div className="response-conditions"><span className="response-field-label">{label}</span>
    {value.map((condition,index)=>{
      const spec=catalog?.state_fields?.[condition.field] || {},options=spec.type==='boolean'?[true,false]:spec.enum || [];
      return <div className="response-condition" key={index}>
        <select aria-label={`条件 ${index+1} 的状态`} value={condition.field} disabled={disabled} onChange={event=>{
          const field=event.target.value;onChange(value.map((row,at)=>at===index?{field,op:'eq',value:initial(catalog.state_fields[field])}:row));
        }}>{!fields.some(([key])=>key===condition.field) && <option value={condition.field}>原条件已不可用</option>}{fields.map(([key,spec])=><option key={key} value={key}>{spec.label || key}</option>)}</select>
        <select aria-label={`条件 ${index+1} 的关系`} value={condition.op} disabled={disabled} onChange={event=>onChange(value.map((row,at)=>at===index?{...row,op:event.target.value,value:event.target.value==='in'?[Array.isArray(row.value)?row.value[0]:row.value]:Array.isArray(row.value)?row.value[0]:row.value}:row))}><option value="eq">等于</option><option value="in">属于其中之一</option></select>
        <select aria-label={`条件 ${index+1} 的值`} multiple={condition.op==='in'} value={condition.op==='in'?condition.value.map(String):String(condition.value)} disabled={disabled} onChange={event=>{
          const parse=text=>spec.type==='boolean'?text==='true':text;
          onChange(value.map((row,at)=>at===index?{...row,value:condition.op==='in'?Array.from(event.target.selectedOptions,item=>parse(item.value)):parse(event.target.value)}:row));
        }}>{options.map(item=><option key={String(item)} value={String(item)}>{spec.labels?.[item] || (typeof item==='boolean'?item?'是':'否':item)}</option>)}</select>
        {!disabled && <button type="button" className="response-text-button" aria-label={`移除条件 ${index+1}`} onClick={()=>onChange(value.filter((_,at)=>at!==index))}>×</button>}
      </div>;
    })}
    {!disabled && fields[0] && <button type="button" className="response-text-button" onClick={()=>onChange([...value,{field:fields[0][0],op:'eq',value:initial(fields[0][1])}])}>＋ 添加条件</button>}
  </div>;
}
window.ResponseCandidateConditions=ResponseCandidateConditions;
