/* The response graph shares BehaviorWorkspace's world and camera. Selecting,
 * connecting and moving a reference never executes or copies its behavior. */
function ResponsePolicyScene({layout,draft,records=[],catalog,eventLabel,eventSummary='',selected,onSelect,
  onAddCandidate,onRemoveCandidate,onExpandBehavior,expandedTeachingId,positions={},onPositionsChange,
  preview,canEdit=false,busy=false,scale=1,onEditBehavior}) {
  const drag=React.useRef(null),ignoreClick=React.useRef(false);
  const C=ResponseComposition,definition=draft?.definition || {},mode=definition.mode || 'agent';
  const decision=preview?.decision,selectedTeaching=decision?.choice==='select'?decision.teaching_id:null;
  const selectedId=id=>selected===id || selected?.id===id;
  const begin=(event,node)=>{
    event.stopPropagation();
    if(event.button!==0 || !onPositionsChange)return;
    ignoreClick.current=false;
    drag.current={id:node.id,x:event.clientX,y:event.clientY,origin:{x:node.x,y:node.y},positions:{...positions},moved:false};
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const move=event=>{
    const active=drag.current;if(!active)return;
    event.stopPropagation();
    const unit=Number.isFinite(scale) && scale>0?scale:1;
    const dx=(event.clientX-active.x)/unit,dy=(event.clientY-active.y)/unit;
    if(Math.abs(dx)+Math.abs(dy)>4)active.moved=true;
    if(active.moved)onPositionsChange?.({...active.positions,[active.id]:{x:active.origin.x+dx,y:active.origin.y+dy}});
  };
  const end=event=>{
    const active=drag.current;if(!active)return;
    event.stopPropagation();
    if(active.moved){
      const unit=Number.isFinite(scale) && scale>0?scale:1;
      onPositionsChange?.({...active.positions,[active.id]:{
        x:Math.round((active.origin.x+(event.clientX-active.x)/unit)/20)*20,
        y:Math.round((active.origin.y+(event.clientY-active.y)/unit)/20)*20}});
      ignoreClick.current=true;setTimeout(()=>{ignoreClick.current=false;},0);
    }
    if(event.currentTarget.hasPointerCapture?.(event.pointerId))event.currentTarget.releasePointerCapture(event.pointerId);
    drag.current=null;
  };
  const choose=(event,id,anchor=null)=>{
    event.stopPropagation();
    if(ignoreClick.current){ignoreClick.current=false;return;}
    onSelect?.(id,anchor);
  };
  const title=(node,label,icon)=><div className="composition-node__handle">
    <button type="button" className="composition-node__drag" aria-label={`移动${label}`}
      onPointerDown={event=>begin(event,node)} onPointerMove={move} onPointerUp={end}
      onPointerCancel={event=>{event.stopPropagation();drag.current=null;}}
      onClick={event=>choose(event,node.id)}>
      <span className={`composition-glyph composition-glyph--${node.kind}`} aria-hidden="true">{icon}</span>
      <span>{label}</span><span className="composition-node__grip" aria-hidden="true">⠿</span>
    </button>
    <button type="button" className="composition-node__edit" aria-label={`${canEdit?'编辑':'查看'}${label}`}
      onClick={event=>choose(event,node.id)}>{canEdit?'编辑':'查看'}</button>
  </div>;
  const nodeInteraction=node=>({
    role:'group',tabIndex:0,'aria-label':`${canEdit?'编辑':'查看'}${node.kind==='event'?'触发事件':node.kind==='decision'?'选择方式':'候选行为'}`,
    onPointerDown:event=>event.stopPropagation(),
    onClick:event=>{if(!event.target.closest('button,input,select,textarea,a'))choose(event,node.id);},
    onKeyDown:event=>{if(event.target===event.currentTarget && ['Enter',' '].includes(event.key)){event.preventDefault();choose(event,node.id);}},
  });
  const frame=layout.frame;
  const maximum=mode==='fixed'?1:12;
  return <div className="response-composition-scene" data-response-scene="true">
    <svg className="composition-connections">
      <defs><marker id="composition-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker></defs>
      {layout.connections.map(connection=>{
        const candidate=definition.candidates?.[connection.index];
        const chosen=!!candidate && candidate.teaching_id===selectedTeaching;
        const anchor=Number.isFinite(connection.x) && Number.isFinite(connection.y)?{x:connection.x,y:connection.y}:null;
        return <g key={connection.id} className={`composition-connection${connection.kind?` is-${connection.kind}`:''}${chosen?' is-chosen':''}`} data-response-connection={connection.id}>
          <path d={connection.path} markerEnd={connection.kind==='expansion'?undefined:'url(#composition-arrow)'}/>
          {connection.kind!=='expansion' && <path className="composition-connection-hit" d={connection.path}
            onPointerDown={event=>event.stopPropagation()} onClick={event=>choose(event,candidate?C.candidateKey(candidate,connection.index):'decision',anchor)}/>}
          {connection.kind!=='expansion' && connection.kind!=='outcome' && <foreignObject x={connection.x} y={connection.y} width="202" height="36">
            <button type="button" className="composition-branch-label" aria-label={candidate?`编辑候选行为 ${connection.index+1} 的选择条件`:`编辑选择方式`} title={candidate?C.branchLabel(candidate,catalog,mode):ResponsePolicies.modes[mode]}
              onPointerDown={event=>event.stopPropagation()} onClick={event=>choose(event,candidate?C.candidateKey(candidate,connection.index):'decision',anchor)}>
              <span>{candidate?C.branchLabel(candidate,catalog,mode):ResponsePolicies.modes[mode]}</span><span>{canEdit?'编辑':'查看'}</span>
            </button>
          </foreignObject>}
        </g>;
      })}
    </svg>
    {frame && <section className="composition-behavior-frame" data-response-behavior-frame={frame.teachingId}
      style={{left:frame.x,top:frame.y,width:frame.width,height:frame.height}} aria-label="当前行为的内部状态机">
      <header onPointerDown={event=>event.stopPropagation()}><span><i aria-hidden="true"/>行为内部</span>
        <div>{canEdit && <button type="button" onClick={event=>{event.stopPropagation();onEditBehavior?.(frame.teachingId);}}>编辑行为 ↗</button>}<button type="button" onClick={event=>{event.stopPropagation();onExpandBehavior?.(null);}}>收起状态机 ↑</button></div>
      </header>
    </section>}
    {layout.nodes.map(node=>{
      const nodeStyle={left:node.x,top:node.y,width:node.width,height:node.height};
      const isSelected=selectedId(node.id);
      if(node.kind==='event')return <article key={node.id} style={nodeStyle}
        className={`composition-node composition-event${isSelected?' is-selected':''}`} data-response-node={node.id}
        {...nodeInteraction(node)}>
        {title(node,'触发事件','◌')}
        <button type="button" className="composition-node__primary" onClick={event=>choose(event,node.id)}>{eventLabel || '选择触发事件'}</button>
        {eventSummary && <p title={eventSummary}>{eventSummary}</p>}
        <span className="composition-port composition-port--out" aria-hidden="true"/>
      </article>;
      if(node.kind==='decision')return <article key={node.id} style={nodeStyle}
        className={`composition-node composition-decision${isSelected?' is-selected':''}`} data-response-node={node.id}
        {...nodeInteraction(node)}>
        {title(node,'选择方式',<span className="composition-diamond"/>)}
        <button type="button" className="composition-node__primary" onClick={event=>choose(event,node.id)}>
          {mode==='fixed'?'固定响应':mode==='conditions'?'按条件选择':'智能选择'}
        </button>
        {definition.instructions?.trim() && <p title={definition.instructions}>{definition.instructions}</p>}
        <span className="composition-port composition-port--in" aria-hidden="true"/><span className="composition-port composition-port--out" aria-hidden="true"/>
      </article>;
      if(node.kind==='candidate'){
        const candidate=definition.candidates?.[node.index],record=node.record || records.find(item=>item.teaching_id===node.teachingId);
        const names=C.actionNames(record,catalog),chosen=node.teachingId===selectedTeaching;
        const unavailable=!record || !ResponsePolicies.pure(record);
        return <article key={node.id} style={nodeStyle}
          className={`composition-node composition-behavior${isSelected?' is-selected':''}${node.expanded?' is-expanded':''}${chosen?' is-chosen':''}${unavailable?' is-unavailable':''}`}
          data-response-node={node.id} data-response-candidate={node.index} {...nodeInteraction(node)}>
          {title(node,'候选行为',<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor"><rect x="2" y="3" width="12" height="10" rx="2"/><path d="M5 1v3M11 1v3M5 7h6M5 10h3"/></svg>)}
          <button type="button" className="composition-node__primary" onClick={event=>choose(event,node.id)}>{record?.name || '关联已有行为'}</button>
          <p className="composition-behavior__actions" title={names.join(' → ')}>{names.length?names.join(' → '):'未选择行为'}</p>
          <div className="composition-behavior__footer">
            <span>{unavailable?'行为暂不可用':chosen?'本次测试选中':''}</span>
            <button type="button" disabled={!record || busy} className="composition-expand" aria-expanded={!!node.expanded}
              aria-label={`${node.expanded?'收起':'展开'}${record?.name || '行为'}的内部状态机`}
              onClick={event=>{event.stopPropagation();onExpandBehavior?.(node.expanded?null:node.teachingId);}}>{node.expanded?'收起 ↑':'展开状态机 ↘'}</button>
          </div>
          {canEdit && <button type="button" className="composition-remove" aria-label={`移除候选行为 ${node.index+1}`} title="移除候选引用"
            disabled={busy} onClick={event=>{event.stopPropagation();onRemoveCandidate?.(node.index);}}>×</button>}
          <span className="composition-port composition-port--in" aria-hidden="true"/>
        </article>;
      }
      if(node.kind==='add')return <button key={node.id} type="button" style={nodeStyle} data-response-node="add"
        className={`composition-add${!definition.candidates?.length?' is-empty':''}`}
        disabled={!canEdit || busy || (definition.candidates?.length || 0)>=maximum}
        onPointerDown={event=>event.stopPropagation()} onClick={event=>{event.stopPropagation();onAddCandidate?.();}}>
        <span aria-hidden="true">＋</span><strong>{definition.candidates?.length?'添加候选行为':'连接第一个行为'}</strong>
      </button>;
      return <button key={node.id} type="button" style={nodeStyle} data-response-node="outcome"
        className={`composition-outcome${decision && decision.choice!=='select'?' is-chosen':''}`}
        onPointerDown={event=>event.stopPropagation()} onClick={event=>choose(event,'decision')}>
        <span aria-hidden="true">∅</span><span>{decision?.choice==='skip'?'本次不行动':decision?.choice==='insufficient_information'?'信息不足':'本次未启动行为'}</span>
      </button>;
    })}
  </div>;
}
window.ResponsePolicyScene=ResponsePolicyScene;
