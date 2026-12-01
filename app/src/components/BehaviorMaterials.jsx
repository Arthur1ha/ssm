/* Shared visual vocabulary for the shelf, loose materials and nested actions.
 * Only declared schemas supply editable values; presentation never grants a
 * capability or deletes hidden parameters from an existing definition. */
const BehaviorMaterials = (() => {
  const chinese = value => typeof value === 'string' && /[\u3400-\u9fff]/.test(value);
  const internal = new Set(['decision_reason','reason','reasoning','rationale','final','localization_session_id',
    'task_id','request_id','run_id','actor','persist','space_id','goal_revision','detected','recognized']);
  const parameters = {name:'地点',target:'目标',question:'观察内容',x:'横坐标（米）',y:'纵坐标（米）',
    direction:'方向',distance_m:'距离（米）',angle_deg:'角度（度）',speed:'速度',max_advance_m:'最多前进（米）',
    count:'次数',r:'红色',g:'绿色',b:'蓝色',brightness:'亮度',color:'颜色',duration:'时长（秒）',
    duration_s:'时长（秒）',interval:'间隔（秒）',interval_ms:'间隔（毫秒）',state:'灯光',enabled:'启用',
    timeout_s:'最长等待（秒）',confidence:'识别置信度',volume:'音量',mode:'模式'};
  const values = {forward:'前进',backward:'后退',left:'左移',right:'右移',turn_left:'左转',turn_right:'右转',
    ON:'常亮',OFF:'熄灭',BLINKING:'闪烁',standing:'站立',lying:'趴卧',sitting:'坐下',moving:'移动',
    white:'白色',red:'红色',yellow:'黄色',blue:'蓝色',green:'绿色',cyan:'青色',purple:'紫色',
    manual:'手动',reactive:'自主',normal:'普通',remote:'遥控',idle:'待命',play:'互动',explore:'探索',rest:'休息'};
  const names = {NAVIGATE:'导航',NAVIGATE_COORDINATE:'导航',VISUAL_NAVIGATE:'视觉导航',FIND_OBJECT:'找物',
    MOVE:'按距离移动',SET_STEADY:'常亮',TURN_OFF:'关灯',BLINK:'闪烁',SET_LED:'机身灯',OBSERVE:'观察'};
  // Labels are presentation only. Renaming observations in the capability
  // fingerprint would invalidate otherwise unchanged saved teachings.
  const eventNames = {'sensor.sound_detected':'检测到声音','sensor.light_changed':'光线变化'};
  function label(item) {
    const action=item?.action || item?.invoke?.action;
    if(names[action])return names[action];
    const candidate=item?.label || item?.name;
    return chinese(candidate) ? candidate : eventNames[item?.id] || '设备能力';
  }
  function parameterLabel(key,spec = {},labels = {}) {
    return chinese(labels[key]) ? labels[key] : chinese(spec.title) ? spec.title : parameters[key] || '参数';
  }
  function valueLabel(value,spec = {}) {
    const explicit=spec['x-enum-labels']?.[value];
    if(chinese(explicit))return explicit;
    if(typeof value==='boolean')return value?'是':'否';
    if(values[value])return values[value];
    if(chinese(value) || typeof value==='number')return String(value);
    const index=(spec.enum || []).indexOf(value);
    return index>=0 ? `选项 ${index+1}` : '默认';
  }
  function visibleFields(schema = {},fixed = []) {
    return Object.entries(schema.properties || {}).filter(([key,spec])=>!fixed.includes(key)
      && !internal.has(key) && !key.startsWith('_') && !spec.readOnly && spec.const===undefined
      && ['string','number','integer','boolean'].includes(spec.type));
  }
  function fieldWidth(value,extra=12) {
    // ch follows the actual control font, including the larger mobile font.
    // Count Chinese characters at full width; empty controls fit their hint.
    const units=Array.from(String(value ?? '')).reduce((sum,char)=>sum+(/[^\u0000-\u00ff]/.test(char)?2:1),0);
    return `calc(${Math.max(2,units)}ch + ${extra}px)`;
  }
  return {label,parameterLabel,valueLabel,visibleFields,fieldWidth};
})();

function BehaviorKindIcon({kind='event',className=''}) {
  return <svg className={`behavior-kind-icon functional-icon icon-${kind} ${className}`.trim()}
    viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.35"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {kind==='state' ? <rect x="2" y="3" width="12" height="10" rx="3"/>
      : kind==='identity' ? <><circle cx="6" cy="5" r="2.5"/><path d="M1.5 14v-2a4.5 4.5 0 0 1 7-3.7m1 2.7 1.8 1.8 3.2-3.6"/></>
      : kind==='action' ? <path d="m9.5 1.5-6 7H8l-1 6 5.5-8H8.5l1-5Z"/>
      : kind==='skill' ? <><rect x="2" y="2" width="7" height="7" rx="1.5"/><rect x="7" y="7" width="7" height="7" rx="1.5"/></>
      : kind==='guard' ? <><path d="m8 1.5 6.5 6.5L8 14.5 1.5 8 8 1.5Z"/><path d="m5.5 8 1.7 1.7 3.3-3.4"/></>
      : <><path d="M2 8s2.5-4.5 6-4.5S14 8 14 8s-2.5 4.5-6 4.5S2 8 2 8Z"/><circle cx="8" cy="8" r="1.8"/></>}
  </svg>;
}

function BehaviorParameterFields({schema={},values={},labels={},onChange,fixed=[],compact=false,disabled=false}) {
  const required=new Set(schema.required || []);
  for(const [key,dependencies] of Object.entries(schema.dependentRequired || {}))
    if(values[key]!==undefined)dependencies.forEach(dependency=>required.add(dependency));
  const fields=BehaviorMaterials.visibleFields(schema,fixed).filter(([key])=>
    !(key==='distance_m' && String(values.direction || '').startsWith('turn_'))
    && !(key==='angle_deg' && values.direction && !String(values.direction).startsWith('turn_')));
  const renderField=([key,spec])=>{
    const label=BehaviorMaterials.parameterLabel(key,spec,labels),value=values[key] ?? '';
    const numeric=['integer','number'].includes(spec.type),text=['name','target','question'].includes(key);
    const placeholder=text?label:required.has(key)?'填写':'默认';
    const select=!!spec.enum || spec.type==='boolean';
    const selectedLabel=value===''?(required.has(key)?'请选择':'默认'):BehaviorMaterials.valueLabel(value,spec);
    const change=event=>{
      const raw=event.target.value;
      onChange?.(key,raw===''?undefined:spec.type==='boolean'?raw==='true':numeric?Number(raw):raw);
    };
    const width=BehaviorMaterials.fieldWidth(select?selectedLabel:value===''?placeholder:value,select || numeric?26:12);
    return <label key={key} className={`behavior-param behavior-param--${numeric?'number':'text'}${text?' behavior-param--implicit':''}`}
      data-param-key={key} title={label}>
      <span>{label}</span>
      {select ? <select aria-label={label} data-field={key}
        value={String(value)} disabled={disabled} style={{width}} onChange={change}>
        <option value="">{required.has(key)?'请选择':'默认'}</option>
        {(spec.enum || [true,false]).map(option=><option key={String(option)} value={String(option)}>{BehaviorMaterials.valueLabel(option,spec)}</option>)}
      </select> : <input aria-label={label} data-field={key} type={numeric?'number':'text'}
        inputMode={numeric?'decimal':undefined} step={spec.type==='integer'?1:numeric?'any':undefined}
        min={spec.minimum} max={spec.maximum} minLength={spec.minLength} maxLength={spec.maxLength}
        placeholder={placeholder} value={value} disabled={disabled}
        style={{width}} onChange={change} onPointerDown={event=>event.stopPropagation()}/>}
    </label>;
  };
  // Keep accepting compact for existing callers; every editable parameter is
  // always visible in the same row, regardless of whether it is required.
  return <>{fields.map(renderField)}</>;
}

function BehaviorCapabilityCard({item,value,onChange,onChoose,onDragStart,disabled,loose=false,onRemove}) {
  const variant=item.variants?.find(option=>option.id===value?.variant) || item.variants?.[0] || item;
  const params=value?.params || (item.kind==='event'?BehaviorDraft.eventDefaults(variant):{});
  const name=BehaviorMaterials.label(item);
  const issues=BehaviorDraft.parameterIssues?.(variant.schema,params) || [];
  const material=()=>({...variant,kind:item.kind,params});
  const update=(key,next)=>{
    const updated={...params};
    if(next===undefined)delete updated[key];else updated[key]=next;
    if(key==='direction')delete updated[String(next).startsWith('turn_')?'distance_m':'angle_deg'];
    onChange?.({variant:variant.id,params:updated});
  };
  const identity=item.kind==='event' && (variant.fields?.recognized==='boolean' || variant.id?.includes('recognized'));
  const unavailable=item.kind==='event' && variant.available===false;
  const availabilityReason=unavailable ? variant.availabilityReason || '当前识别服务不可用，暂不能自动触发' : '';
  return <div className={`behavior-capability behavior-material behavior-capability--${item.kind}${loose?' behavior-capability--loose':''}`}
    role="button" tabIndex={disabled?-1:0} draggable={!disabled} aria-disabled={disabled || undefined}
    data-behavior-capability={item.id || item.key} onDragStart={event=>{if(disabled)event.preventDefault();else onDragStart?.(event,material());}}
    onClick={event=>{if(!disabled && !event.target.closest('input,select,summary,details,button'))onChoose?.(material());}}
    onKeyDown={event=>{if(!disabled && event.target===event.currentTarget && ['Enter',' '].includes(event.key)){event.preventDefault();onChoose?.(material());}}}>
    <span className="behavior-material__heading"><BehaviorKindIcon kind={identity?'identity':item.kind}/>
      <span className="behavior-capability__label">{name}</span>
    </span>
    {item.variants && <select className="behavior-material__variant" aria-label={item.kind==='event'?`${name}目标`:`${name}方式`}
      disabled={disabled} value={variant.id}
      style={{width:BehaviorMaterials.fieldWidth((/[\u3400-\u9fff]/.test(variant.variantLabel || variant.label || '')
        ? variant.variantLabel || variant.label : '可选方式')+(variant.available===false?'（当前不可触发）':''),26)}}
      onChange={event=>{
        const next=item.variants.find(option=>option.id===event.target.value);
        if(!next)return;
        const defaults=item.kind==='event'?BehaviorDraft.eventDefaults(next):BehaviorDraft.schemaDefaults(next.schema);
        const retained=Object.fromEntries(Object.entries(params).filter(([key])=>key in (next.schema?.properties || {})));
        onChange?.({variant:next.id,params:{...defaults,...retained}});
      }}>
      {item.variants.map(option=><option key={option.id} value={option.id}>{(/[\u3400-\u9fff]/.test(option.variantLabel || option.label || '')
        ? option.variantLabel || option.label : '可选方式')+(option.available===false?'（当前不可触发）':'')}</option>)}
    </select>}
    <BehaviorParameterFields schema={variant.schema} values={params} labels={variant.parameterLabels} compact
      fixed={variant.fixed} onChange={update} disabled={disabled}/>
    {issues.length>0 && <span className="behavior-material__availability" role="status">{issues[0]}</span>}
    {unavailable && <span className="behavior-material__availability" role="status">{availabilityReason}</span>}
    {onRemove && <button type="button" className="behavior-icon-button" onClick={event=>{event.stopPropagation();onRemove();}} aria-label="删除未连接组件">×</button>}
  </div>;
}
Object.assign(window,{BehaviorMaterials,BehaviorKindIcon,BehaviorParameterFields,BehaviorCapabilityCard});
