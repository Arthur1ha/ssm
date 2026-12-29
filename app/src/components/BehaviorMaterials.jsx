/* Shared visual vocabulary for the shelf, loose materials and nested actions.
 * Only declared schemas supply editable values; presentation never grants a
 * capability or deletes hidden parameters from an existing definition. */
const BehaviorMaterials = (() => {
  const chinese = value => typeof value === 'string' && /[\u3400-\u9fff]/.test(value);
  const internal = new Set(['decision_reason','reason','reasoning','rationale','final','localization_session_id','max_advance_m',
    'task_id','request_id','run_id','actor','persist','space_id','goal_revision','detected','recognized']);
  const parameters = {name:'地点',target:'目标',target_type:'目标类型',question:'观察内容',x:'横坐标（米）',y:'纵坐标（米）',
    direction:'方向',distance_m:'距离（米）',angle_deg:'角度（度）',speed:'速度',
    count:'次数',r:'红色',g:'绿色',b:'蓝色',brightness:'亮度',color:'颜色',duration:'时长（秒）',
    duration_s:'时长（秒）',interval:'间隔（秒）',interval_ms:'间隔（毫秒）',state:'灯光',enabled:'启用',
    timeout_s:'最长等待（秒）',confidence:'识别置信度',volume:'音量',mode:'模式',source_unit_id:'来源',
    state_field:'状态类型',value:'变为',parameter:'参数',action:'动作',level:'光线',
    gesture:'手势',posture:'姿态'};
  const values = {visual:'视觉目标',location:'已保存地点',coordinate:'地图坐标',
    forward:'前进',backward:'后退',left:'左移',right:'右移',turn_left:'左转',turn_right:'右转',
    ON:'常亮',OFF:'熄灭',BLINKING:'闪烁',standing:'站立',lying:'趴卧',sitting:'坐下',moving:'移动',
    white:'白色',red:'红色',yellow:'黄色',blue:'蓝色',green:'绿色',cyan:'青色',purple:'紫色',
    manual:'手动',reactive:'自主',normal:'普通',remote:'遥控',idle:'待命',play:'互动',explore:'探索',rest:'休息',
    BRIGHT:'明亮',NORMAL:'正常',DIM:'昏暗',DARK:'黑暗',color:'颜色',brightness:'亮度',
    Closed_Fist:'握拳',Open_Palm:'张掌',Pointing_Up:'食指朝上',Thumb_Up:'点赞',Thumb_Down:'拇指朝下',
    Victory:'V 手势',ILoveYou:'我爱你手势',crouching:'下蹲',one_hand_raised:'单手举起',
    both_hands_raised:'双手举起',arms_extended:'双臂平举',crouch_to_stand:'蹲后站起'};
  const names = {NAVIGATE:'导航到目标',send_message:'发送消息',
    MOVE:'按距离移动',SET_STEADY:'常亮',TURN_OFF:'关灯',BLINK:'闪烁',SET_LED:'机身灯',OBSERVE:'观察'};
  // Labels are presentation only. Renaming observations in the capability
  // fingerprint would invalidate otherwise unchanged saved teachings.
  const eventNames = {'sensor.sound_detected':'检测到声音','sensor.light_changed':'光线变化',
    'vision.person_presence':'看到人','vision.owner_recognized':'看到主人',
    'vision.stranger_recognized':'看到陌生人','vision.target_presence':'看到物品',
    'vision.hand_gesture':'手势识别','vision.body_posture':'姿态识别',
    'device.state_changed':'状态变化','device.parameter_changed':'参数变化',
    'device.action_started':'动作开始','device.action_completed':'动作完成','device.execution':'执行过程','peer.message':'收到消息','system.timer':'定时触发'};
  function label(item) {
    const action=item?.action || item?.invoke?.action;
    if(item?.startSource || ['manual','user.request'].includes(item?.id))return '用户请求';
    if(item?.kind==='behavior')return item.label || item.name || '已有行为';
    if(names[action])return names[action];
    if(eventNames[item?.id])return eventNames[item.id];
    const candidate=item?.label || item?.name;
    return chinese(candidate) ? candidate : eventNames[item?.id] || '设备能力';
  }
  function parameterLabel(key,spec = {},labels = {}) {
    if(key==='posture')return '姿态';
    return chinese(labels[key]) ? labels[key] : chinese(spec.title) ? spec.title : parameters[key] || '参数';
  }
  function valueLabel(value,spec = {}) {
    const explicit=spec['x-enum-labels']?.[value];
    if(['device-source','execution-reference','time-zone'].includes(spec.format) && typeof explicit==='string')return explicit;
    if(chinese(explicit))return explicit;
    if(typeof value==='boolean')return value?'是':'否';
    if(values[value])return values[value];
    if(chinese(value) || typeof value==='number')return String(value);
    const index=(spec.enum || []).indexOf(value);
    return index>=0 ? `选项 ${index+1}` : '默认';
  }
  function visibleFields(schema = {},fixed = []) {
    const fields=Object.entries(schema.properties || {}).filter(([key,spec])=>!fixed.includes(key)
      && !internal.has(key) && !key.startsWith('_') && !spec.readOnly && spec.const===undefined
      && ['string','number','integer','boolean'].includes(spec.type));
    // JSON object key order may change in transit. Destination selection must
    // precede the fields it controls, regardless of the serialized order.
    if(BehaviorDraft.navigationParameters(schema)) {
      const order=['target_type','target','x','y'];
      fields.sort(([a],[b])=>(order.indexOf(a)<0?order.length:order.indexOf(a))
        -(order.indexOf(b)<0?order.length:order.indexOf(b)));
    }
    return fields;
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
      : kind==='action' ? <path d="m9.5 1.5-6 7H8l-1 6 5.5-8H8.5l1-5Z"/>
      : ['skill','behavior'].includes(kind) ? <><rect x="2" y="2" width="7" height="7" rx="1.5"/><rect x="7" y="7" width="7" height="7" rx="1.5"/></>
      : kind==='guard' ? <><path d="m8 1.5 6.5 6.5L8 14.5 1.5 8 8 1.5Z"/><path d="m5.5 8 1.7 1.7 3.3-3.4"/></>
      : <><path d="M2 8s2.5-4.5 6-4.5S14 8 14 8s-2.5 4.5-6 4.5S2 8 2 8Z"/><circle cx="8" cy="8" r="1.8"/></>}
  </svg>;
}

/* Draft-only color editing. RGB stays one atomic patch; opening the picker
 * never materializes omitted device defaults or sends a physical command. */
function BehaviorColorField({values,schema,onPatch,disabled=false,allowInherit=true}) {
  const {useState,useRef,useEffect,useLayoutEffect}=React;
  const [open,setOpen]=useState(false),[position,setPosition]=useState({left:0,top:0});
  const button=useRef(null),panel=useRef(null),lastHue=useRef(0);
  const hasColor=['r','g','b'].every(key=>Number.isInteger(values[key]));
  const color=hasColor?`rgb(${values.r}, ${values.g}, ${values.b})`:undefined;
  const hsv=hasColor?window.ssmColor.rgbToHsv(values.r,values.g,values.b):{h:0,s:0};
  const hue=hsv.s?hsv.h:lastHue.current;
  const brightness=schema.properties.brightness;
  const percent=values.brightness==null?'沿用上次':`${Math.round(values.brightness/255*100)}%`;
  const close=()=>{setOpen(false);button.current?.focus({preventScroll:true});};
  useEffect(()=>{if(disabled)setOpen(false);},[disabled]);
  useLayoutEffect(()=>{
    if(!open)return;
    const place=()=>{
      const anchor=button.current?.getBoundingClientRect(),box=panel.current?.getBoundingClientRect();
      if(!anchor || !box)return;
      setPosition({left:Math.max(8,Math.min(anchor.left,window.innerWidth-box.width-8)),
        top:Math.max(8,anchor.bottom+box.height+14>window.innerHeight?anchor.top-box.height-6:anchor.bottom+6)});
    };
    place();panel.current?.focus({preventScroll:true});
    const dismiss=event=>{if(!panel.current?.contains(event.target) && !button.current?.contains(event.target))setOpen(false);};
    window.addEventListener('resize',place);
    window.addEventListener('scroll',place,true);
    document.addEventListener('pointerdown',dismiss,true);
    return()=>{window.removeEventListener('resize',place);window.removeEventListener('scroll',place,true);
      document.removeEventListener('pointerdown',dismiss,true);};
  },[open]);
  const choose=(h,s)=>{
    if(disabled)return;
    lastHue.current=((h%360)+360)%360;
    onPatch(window.ssmColor.hsvToRgb(lastHue.current,Math.max(0,Math.min(1,s))));
  };
  const pick=event=>{
    const rect=event.currentTarget.getBoundingClientRect();
    choose(Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width))*359.99,
      (event.clientY-rect.top)/rect.height);
  };
  return <span className="behavior-color-field" onClick={event=>event.stopPropagation()} onPointerDown={event=>event.stopPropagation()}>
    <span className="behavior-color-field__label">颜色</span>
    <button ref={button} type="button" className={`behavior-color-swatch${hasColor?'':' is-inherited'}`}
      style={{backgroundColor:color}} aria-label="选择灯光颜色" aria-haspopup="dialog" aria-expanded={open}
      title={hasColor?'点击调整颜色':'沿用上次颜色，点击选择'} disabled={disabled} onClick={()=>setOpen(!open)}/>
    {open && ReactDOM.createPortal(<div ref={panel} className="behavior-color-panel" data-behavior-color-panel
      role="dialog" aria-label="灯光颜色" tabIndex={-1} style={position}
      onPointerDown={event=>event.stopPropagation()} onClick={event=>event.stopPropagation()}
      onWheel={event=>event.stopPropagation()} onKeyDown={event=>{
        if(event.key==='Escape'){event.preventDefault();event.stopPropagation();close();}
      }}>
      <div className="behavior-color-panel__heading"><span>颜色</span>
        <button type="button" aria-label="关闭调色板" onClick={close}>×</button></div>
      <div className="behavior-color-panel__spectrum" role="slider" tabIndex={0} aria-label="灯光色谱"
        aria-valuemin={0} aria-valuemax={360} aria-valuenow={Math.round(hue)}
        aria-valuetext={`色相 ${Math.round(hue)} 度，饱和度 ${Math.round(hsv.s*100)}%`}
        onPointerDown={event=>{event.currentTarget.focus({preventScroll:true});event.currentTarget.setPointerCapture(event.pointerId);pick(event);}}
        onPointerMove={event=>{if(event.currentTarget.hasPointerCapture(event.pointerId))pick(event);}}
        onPointerUp={event=>{if(event.currentTarget.hasPointerCapture(event.pointerId))event.currentTarget.releasePointerCapture(event.pointerId);}}
        onKeyDown={event=>{
          if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(event.key))return;
          event.preventDefault();event.stopPropagation();
          choose(hue+(event.key==='ArrowRight'?5:event.key==='ArrowLeft'?-5:0),
            event.key==='Home'?0:event.key==='End'?1:hsv.s+(event.key==='ArrowDown'?0.05:event.key==='ArrowUp'?-0.05:0));
        }}>
        <span className="behavior-color-panel__marker" style={{left:`${hue/360*100}%`,top:`${hsv.s*100}%`,backgroundColor:color}}/>
      </div>
      {allowInherit && <button type="button" className="behavior-color-panel__inherit" disabled={!['r','g','b'].some(key=>values[key]!=null)}
        onClick={()=>onPatch({r:undefined,g:undefined,b:undefined})}>沿用上次颜色</button>}
      {brightness && <div className="behavior-color-panel__brightness">
        <label><span>亮度</span><output>{percent}</output>
          <input type="range" aria-label="灯光亮度" data-field="brightness" min={brightness.minimum ?? 1} max={brightness.maximum ?? 255}
            step={1} value={values.brightness ?? brightness.default ?? 128}
            onChange={event=>onPatch({brightness:Number(event.target.value)})}/></label>
        {allowInherit && <button type="button" className="behavior-color-panel__inherit" disabled={values.brightness==null}
          onClick={()=>onPatch({brightness:undefined})}>沿用上次亮度</button>}
      </div>}
    </div>,document.body)}
  </span>;
}

function BehaviorParameterFields({schema={},values={},labels={},onChange,onPatch,fixed=[],compact=false,disabled=false,eventFields=false}) {
  const required=new Set(schema.required || []);
  for(const [key,dependencies] of Object.entries(schema.dependentRequired || {}))
    if(values[key]!==undefined)dependencies.forEach(dependency=>required.add(dependency));
  if(BehaviorDraft.navigationParameters(schema)){
    const variant=(schema.oneOf || []).find(option=>option.properties?.target_type?.const===values.target_type);
    (variant?.required || (values.target_type==='coordinate'?['x','y']:['visual','location'].includes(values.target_type)?['target']:[]))
      .forEach(key=>required.add(key));
  }
  const fields=BehaviorMaterials.visibleFields(schema,fixed).filter(([key])=>
    BehaviorDraft.parameterApplicable(schema,key,values)
    && !(key==='distance_m' && String(values.direction || '').startsWith('turn_'))
    && !(key==='angle_deg' && values.direction && !String(values.direction).startsWith('turn_')));
  const colorGroup=!eventFields && !!onPatch && ['r','g','b'].every(key=>fields.some(([name,spec])=>name===key && spec.type==='integer'
    && spec.minimum===0 && spec.maximum===255));
  const renderField=([key,spec])=>{
    const label=BehaviorMaterials.parameterLabel(key,spec,labels),value=values[key] ?? '';
    const numeric=['integer','number'].includes(spec.type),text=['name','target','question'].includes(key) && spec.format!=='device-source';
    const placeholder=key==='content'?(eventFields?'留空不限':'填写消息'):text?label:required.has(key)?'填写':'默认';
    const select=!!spec.enum || spec.type==='boolean';
    const options=spec.enum || [true,false];
    const unavailable=select && value!=='' && !options.some(option=>String(option)===String(value));
    const emptyOption=!(eventFields && required.has(key) && options.length);
    const selectedLabel=unavailable?spec.unavailableLabel || '原选项已不可用'
      :value===''?(spec.emptyLabel || (required.has(key)?'请选择':'默认')):BehaviorMaterials.valueLabel(value,spec);
    const optionElement=option=><option key={String(option)} value={String(option)}>{BehaviorMaterials.valueLabel(option,spec)}</option>;
    const groups=spec['x-enum-groups'] || [],grouped=new Set(groups.flatMap(group=>group.values));
    const change=event=>{
      const raw=event.target.value;
      onChange?.(key,raw===''?undefined:spec.type==='boolean'?raw==='true':numeric?Number(raw):raw);
    };
    const width=key==='content'?'clamp(12ch, 14vw, 30ch)':spec.format==='time'?'calc(5ch + 44px)':spec.format==='datetime-local'?'calc(16ch + 44px)':
      BehaviorMaterials.fieldWidth(select?selectedLabel:value===''?placeholder:value,select || numeric?26:12);
    return <label key={key} className={`behavior-param behavior-param--${numeric?'number':'text'}${text?' behavior-param--implicit':''}`}
      data-param-key={key} title={label}>
      <span>{label}{spec.format==='color-category' && spec['x-enum-colors']?.[value] && <i className="behavior-event-color" aria-hidden="true"
        style={{backgroundColor:spec['x-enum-colors'][value]}}/>}</span>
      {select ? <select aria-label={label} data-field={key}
        value={String(value)} disabled={disabled} style={{width}} onChange={change}>
        {emptyOption && <option value="">{spec.emptyLabel || (eventFields?'不限':required.has(key)?'请选择':'默认')}</option>}
        {unavailable && <option value={String(value)} disabled>{selectedLabel}</option>}
        {groups.filter(group=>group.values.some(option=>options.includes(option))).map(group=><optgroup key={group.label} label={group.label}>
          {group.values.filter(option=>options.includes(option)).map(optionElement)}</optgroup>)}
        {options.filter(option=>!grouped.has(option)).map(optionElement)}
      </select> : <input aria-label={label} data-field={key} type={numeric?'number':['time','datetime-local'].includes(spec.format)?spec.format:'text'}
        inputMode={numeric?'decimal':undefined} step={spec.type==='integer'?1:numeric?'any':undefined}
        min={spec.minimum} max={spec.maximum} minLength={spec.minLength} maxLength={spec.maxLength}
        placeholder={placeholder} value={value} disabled={disabled}
        onBlur={key==='content'?event=>{
          const body=event.target.value.trim();
          if(body!==value)onChange?.(key,body || undefined);
        }:undefined}
        style={{width}} onChange={change} onPointerDown={event=>event.stopPropagation()}/>}
    </label>;
  };
  return <>{fields.map(field=>colorGroup && field[0]==='r'
    ? <BehaviorColorField key="color" schema={{...schema,properties:{...schema.properties,
        brightness:fields.some(([key])=>key==='brightness')?schema.properties.brightness:undefined}}}
        values={values} onPatch={onPatch} disabled={disabled}/>
    : colorGroup && ['g','b','brightness'].includes(field[0])?null:renderField(field))}</>;
}

function behaviorMaterialView(item,value) {
  const selectedVariant=item.variants?.find(option=>option.id===value?.variant) || item.variants?.[0] || item;
  const rawParams=value?.params || (item.kind==='event'?BehaviorDraft.eventDefaults(selectedVariant):{});
  const params=item.kind==='event' && BehaviorDraft.eventSelection?BehaviorDraft.eventSelection(selectedVariant,rawParams):rawParams;
  const variant=item.kind==='event' && BehaviorDraft.eventSpec?BehaviorDraft.eventSpec(selectedVariant,params):selectedVariant;
  const fieldValues=item.kind==='event' && BehaviorDraft.eventValues?BehaviorDraft.eventValues(variant,params):params;
  return {variant,params,fieldValues};
}

function behaviorMaterialParameterElements({item,value,onChange,disabled,compact=true,eventFields=item.kind==='event'}) {
  const {variant,params,fieldValues}=behaviorMaterialView(item,value),name=BehaviorMaterials.label(item);
  const update=(key,next)=>{
    const updated=item.kind==='event' && BehaviorDraft.updateEventParams?BehaviorDraft.updateEventParams(variant,params,key,next):{...params};
    if(item.kind==='event' && BehaviorDraft.updateEventParams){onChange?.({...value,variant:variant.id,params:updated});return;}
    if(next===undefined)delete updated[key];else updated[key]=next;
    if(key==='direction')delete updated[String(next).startsWith('turn_')?'distance_m':'angle_deg'];
    onChange?.({variant:variant.id,params:BehaviorDraft.parameterValues(variant.schema,updated,variant.bindings,
      ['target_type','x','y'].includes(key))});
  };
  const patch=changes=>{
    const updated={...params};
    for(const [key,next] of Object.entries(changes)){if(next===undefined)delete updated[key];else updated[key]=next;}
    onChange?.({variant:variant.id,params:BehaviorDraft.parameterValues(variant.schema,updated)});
  };
  const unavailable=item.kind==='event' && variant.available===false;
  const availabilityReason=unavailable ? variant.availabilityReason || '当前识别服务不可用，暂不能自动触发' : '';
  return [item.variants && <select key="variant" className="behavior-material__variant" aria-label={item.kind==='event'?`${name}目标`:`${name}方式`}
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
    </select>,
    <BehaviorParameterFields key="params" schema={variant.schema} values={fieldValues} labels={variant.parameterLabels} compact={compact} eventFields={eventFields} onPatch={patch}
      fixed={variant.fixed} onChange={update} disabled={disabled}/>,
    unavailable && <span key="availability" className="behavior-material__availability" role="status" title={availabilityReason}>不可用</span>];
}

function BehaviorMaterialParameters(props) {
  return <>{behaviorMaterialParameterElements(props)}</>;
}

function BehaviorCapabilityCard({item,value,stateView,onChange,onChoose,onDragStart,disabled,loose=false,onRemove}) {
  const {variant,params}=behaviorMaterialView(item,value),name=BehaviorMaterials.label(item);
  const material=()=>({...variant,kind:item.kind,params});
  return <div className={`behavior-capability behavior-material behavior-capability--${item.startSource?'event':item.kind}${loose?' behavior-capability--loose':''}`}
    role="button" tabIndex={disabled?-1:0} draggable={!disabled} aria-disabled={disabled || undefined}
    title={item.description} data-behavior-start-source={item.startSource?item.id:undefined}
    data-behavior-capability={item.id || item.key} onDragStart={event=>{if(disabled)event.preventDefault();else onDragStart?.(event,material());}}
    onClick={event=>{if(!disabled && !event.target.closest('input,select,summary,details,button'))onChoose?.(material());}}
    onKeyDown={event=>{if(!disabled && event.target===event.currentTarget && ['Enter',' '].includes(event.key)){event.preventDefault();onChoose?.(material());}}}>
    <span className="behavior-material__heading">{item.kind==='state'
      ?<BehaviorStateMark field={item.field} value={item.value} view={stateView}/>
      :<BehaviorKindIcon kind={item.startSource?'event':item.kind}/>}
      <span className="behavior-capability__label">{name}</span>
    </span>
    {behaviorMaterialParameterElements({item,value,onChange,disabled})}
    {onRemove && <button type="button" className="behavior-icon-button" onClick={event=>{event.stopPropagation();onRemove();}} aria-label="删除未连接组件">×</button>}
  </div>;
}
Object.assign(window,{BehaviorMaterials,BehaviorKindIcon,BehaviorColorField,BehaviorParameterFields,BehaviorMaterialParameters,BehaviorCapabilityCard});

/* Presentational controls shared by task transitions and interaction stages.
 * Owners retain their own candidate sets, draft validation and save boundary. */
function DecisionFields({decision,editable,onChange,children}) {
  return (
        <section className="behavior-response-decision" aria-label="响应决策设置">
          <label className="response-field"><span>选择方式</span><select aria-label="响应决策" value={decision.mode} disabled={!editable}
            onChange={event=>onChange({mode:event.target.value})}>
            {Object.entries(ResponsePolicies.modes).map(([value,label])=><option key={value} value={value}>{label}</option>)}
          </select></label>
          {children}
          {decision.mode==='agent' && <label className="response-field"><span>决策偏好</span><textarea aria-label="转换智能选择偏好" rows={2} maxLength={4000} value={decision.instructions || ''} disabled={!editable} onChange={event=>onChange({instructions:event.target.value})}/></label>}
        </section>
  );
}

function ExecutionTypeSwitch({reference,editable,onChange}) {
  return (
<div role="group" aria-label="转换执行内容">
            <button type="button" aria-pressed={!reference} disabled={!editable} onClick={()=>{if(reference)onChange('steps');}}>直接动作</button>
            <button type="button" aria-pressed={!!reference} disabled={!editable} onClick={()=>{if(!reference)onChange('behavior');}}>引用行为</button>
          </div>
  );
}
