/* Shared state identity for capability materials and every canvas. These
 * presentation helpers never select a runtime state or grant a capability. */
function behaviorStateView(card,field,value) {
  return card?.state_machine?.regions?.find(region=>region.state_field===field)?.views?.[value];
}

function BehaviorStateMark({field,value,view}) {
  const poses={
    standing:'M3 8l2 2h11V8h4v6h-4v1H5v-5M7 15v5M14 15v5',
    lying:'M3 12l2 1h11v-3h4v6h-4v1H5v-4M7 17v2h4M14 17v2h5',
    sitting:'M3 12l4 1V8h9V7h4v6h-4v2H7l-2 4h6M14 15v5',
    moving:'M3 8l2 2h11V8h4v6h-4v1H5v-5M7 15l-3 5M14 15l4 4'
  };
  const life={
    idle:<><circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/></>,
    play:<><path d="M8 5h8a5 5 0 0 1 5 5v7a2 2 0 0 1-3.4 1.4L15 16H9l-2.6 2.4A2 2 0 0 1 3 17v-7a5 5 0 0 1 5-5Z"/><path d="M7 9v4m-2-2h4m7-1h.01m2 3h.01"/></>,
    explore:<><circle cx="12" cy="12" r="8"/><path d="m15.5 8.5-2 5-5 2 2-5 5-2Z"/></>,
    rest:<path d="M19.5 14A8 8 0 0 1 10 4.5 8 8 0 1 0 19.5 14Z"/>
  };
  let mark=<rect x="4" y="6" width="16" height="12" rx="3"/>,identity='generic';
  const pose=view?.type==='robot_pose'?view.pose:field==='body_state'?value:null;
  if(field==='life_state' && Object.prototype.hasOwnProperty.call(life,value)) {
    mark=life[value];identity=`life-${value}`;
  }else if(view?.type==='light_ring' || field==='ism' && ['OFF','ON','BLINKING'].includes(value)) {
    mark=<><path d="M9 17v-2.3a6 6 0 1 1 6 0V17H9Zm0 3h6"/>
      {value==='OFF'?<path d="m3 3 18 18"/>
        :value==='ON'?<path d="M12 2v-1m8 4 1-1M4 5 3 4m0 8H1m22 0h-2"/>
        :value==='BLINKING'?<><path d="m19 2-2 3h3l-2 3M3 7 1 6m2 7H1"/><path d="M11 9h2"/></>:null}
    </>;
    identity=['OFF','ON','BLINKING'].includes(value)?`lamp-${value.toLowerCase()}`:'lamp';
  }else if(Object.prototype.hasOwnProperty.call(poses,pose)) {
    mark=<path d={poses[pose]}/>;identity=`body-${pose}`;
  }else if(view?.type==='robot_pose') {
    mark=<><rect x="4" y="6" width="16" height="13" rx="3"/><path d="M12 3v3M8 11h.01M16 11h.01M8 15h8M1 10v5m22-5v5"/></>;
    identity='robot';
  }
  return <span className="behavior-state-mark" data-state-icon={identity} aria-hidden="true">
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" focusable="false">{mark}</svg>
  </span>;
}

function BehaviorTransitionLabel({eventLabel,actionLabel,remainingCount=0,showEvent=true}) {
  const eventText=eventLabel || '事件',actionText=actionLabel || '动作';
  const count=Number.isFinite(remainingCount)?Math.max(0,Math.floor(remainingCount)):0;
  return <span className="behavior-transition__summary"
    title={`${showEvent?`${eventText} · `:''}${actionText}${count?`（另有 ${count} 个动作）`:''}`}>
    {showEvent && <><span className="behavior-transition__event">{eventText}</span>
      <span className="behavior-transition__divider" aria-hidden="true">·</span></>}
    <span className="behavior-transition__action">{actionText}</span>
    {count>0 && <span className="behavior-transition__count" aria-label={`另有 ${count} 个动作`}>+{count}</span>}
  </span>;
}

function behaviorTransitionEventLabel(event,definition,catalog) {
  if(definition?.reusable)return '调用行为';
  const trigger=definition?.trigger;
  if(!trigger)return '自动继续';
  if(trigger.event_id==='user.request')return '用户请求';
  const declared=event?.id===trigger.event_id?event:(catalog?.events || []).find(item=>item.id===trigger.event_id);
  if(!declared)return '原事件已不可用';
  const where=trigger.where || {};
  if(declared.id==='device.execution')return BehaviorDraft.executionEventLabel(
    {...declared,sources:declared.sources || catalog?.event_sources || []},where);
  if(['vision.hand_gesture','vision.body_posture'].includes(declared.id)) {
    const field=declared.id==='vision.hand_gesture'?'gesture':'posture';
    const spec=(declared.schema || declared.params_schema)?.properties?.[field];
    if(spec?.enum?.includes(where[field]))return BehaviorMaterials.valueLabel(where[field],spec);
  }
  if(declared.id==='device.parameter_changed' && where.parameter==='color') {
    const source=(declared.sources || catalog?.event_sources || []).find(item=>item.unit_id===where.source_unit_id);
    const colors={'255,0,0':'红','0,255,0':'绿','0,0,255':'蓝','255,255,0':'黄',
      '0,255,255':'青','255,0,255':'紫','255,255,255':'白'};
    const rgb=[where.r,where.g,where.b];
    const category=(declared.colorMatching || catalog?.color_matching)?.colors?.find(item=>item.id===where.color);
    const color=category?category.label.replace(/色$/,''):rgb.every(Number.isInteger)?colors[rgb.join(',')]:null;
    if(source?.parameters?.color && typeof source.name==='string' && source.name.trim() && color) {
      const name=typeof getAgentDisplayName==='function'?getAgentDisplayName({unit_id:source.unit_id,name:source.name}):source.name;
      return `${name}变${color}`;
    }
  }
  return BehaviorMaterials.label(declared);
}

function behaviorTransitionActionLabel(definition,catalog,card) {
  const first=definition?.steps?.[0];
  if(!first)return '添加动作';
  const group=BehaviorDraft.stepGroup(card,catalog,first);
  const action=group || BehaviorDraft.stepEdges(first,catalog)[0];
  return action?BehaviorMaterials.label(action):'能力已变化';
}

Object.assign(window,{behaviorStateView,BehaviorStateMark,BehaviorTransitionLabel,
  behaviorTransitionEventLabel,behaviorTransitionActionLabel});
