/* Small board annotations. Card views choose glyphs; runtime and selection
 * styling belong to the state node, never to these presentation helpers. */
function BehaviorStateMark({view}) {
  const poses={
    standing:'M3 8l2 2h11V8h4v6h-4v1H5v-5M7 15v5M14 15v5',
    lying:'M3 12l2 1h11v-3h4v6h-4v1H5v-4M7 17v2h4M14 17v2h5',
    sitting:'M3 12l4 1V8h9V7h4v6h-4v2H7l-2 4h6M14 15v5',
    moving:'M3 8l2 2h11V8h4v6h-4v1H5v-5M7 15l-3 5M14 15l4 4'
  };
  let mark;
  if(view?.type==='light_ring')mark=<Icon name="bulb" size={20} sw={1.5}/>;
  else if(view?.type==='robot_pose' && Object.prototype.hasOwnProperty.call(poses,view.pose))
    mark=<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" focusable="false">
      <path d={poses[view.pose]}/>
    </svg>;
  else if(view?.type==='robot_pose')mark=<Icon name="robot" size={20} sw={1.5}/>;
  else mark=<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" focusable="false">
    <rect x="4" y="6" width="16" height="12" rx="3"/>
  </svg>;
  return <span className="behavior-state-mark" aria-hidden="true">{mark}</span>;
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
  if(!trigger)return '自动衔接';
  const declared=event?.id===trigger.event_id?event:(catalog?.events || []).find(item=>item.id===trigger.event_id);
  if(!declared)return '原事件已不可用';
  const where=trigger.where || {};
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

Object.assign(window,{BehaviorStateMark,BehaviorTransitionLabel,
  behaviorTransitionEventLabel,behaviorTransitionActionLabel});
