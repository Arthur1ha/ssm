/* The response graph shares BehaviorWorkspace's world and camera. Selecting,
 * connecting and moving a reference never executes or copies its behavior. */
function ResponsePolicyScene({layout,draft,records=[],catalog,eventLabel,eventSummary='',selected,onSelect,
  onAddCandidate,onRemoveCandidate,onExpandBehavior,expandedTeachingId,positions={},onPositionsChange,
  preview,canEdit=false,busy=false,scale=1,saveBehavior=null}) {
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
      ignoreClick.current=true;
    }
    if(event.currentTarget.hasPointerCapture?.(event.pointerId))event.currentTarget.releasePointerCapture(event.pointerId);
    drag.current=null;
  };
  const choose=(event,id)=>{
    event.stopPropagation();
    if(ignoreClick.current){ignoreClick.current=false;return;}
    onSelect?.(id);
  };
  const title=(node,label,icon)=><button type="button" className="composition-node__handle"
    aria-label={`编辑${label}`} aria-pressed={selectedId(node.id)}
    onPointerDown={event=>begin(event,node)} onPointerMove={move} onPointerUp={end}
    onPointerCancel={event=>{event.stopPropagation();drag.current=null;}}
    onClick={event=>choose(event,node.id)}>
    <span className={`composition-glyph composition-glyph--${node.kind}`} aria-hidden="true">{icon}</span>
    <span>{label}</span><span className="composition-node__grip" aria-hidden="true">⠿</span>
  </button>;
  const frame=layout.frame;
  const maximum=mode==='fixed'?1:12;
  return <div className="response-composition-scene" data-response-scene="true">
    <svg className="composition-connections" aria-hidden="true">
      <defs><marker id="composition-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 2 1 L 8 5 L 2 9"/></marker></defs>
      {layout.connections.map(connection=>{
        const candidate=definition.candidates?.[connection.index];
        const chosen=!!candidate && candidate.teaching_id===selectedTeaching;
        return <g key={connection.id} className={`composition-connection${connection.kind?` is-${connection.kind}`:''}${chosen?' is-chosen':''}`} data-response-connection={connection.id}>
          <path d={connection.path} markerEnd={connection.kind==='expansion'?undefined:'url(#composition-arrow)'}/>
          {candidate && <foreignObject x={connection.x} y={connection.y} width="202" height="36">
            <button type="button" tabIndex={-1} className="composition-branch-label" title={C.branchLabel(candidate,catalog,mode)}
              onPointerDown={event=>event.stopPropagation()} onClick={event=>choose(event,C.candidateKey(candidate,connection.index))}>
              {C.branchLabel(candidate,catalog,mode)}
            </button>
          </foreignObject>}
        </g>;
      })}
    </svg>
    {frame && <section className="composition-behavior-frame" data-response-behavior-frame={frame.teachingId}
      style={{left:frame.x,top:frame.y,width:frame.width,height:frame.height}} aria-label="当前行为的内部状态机">
      <header onPointerDown={event=>event.stopPropagation()}><span><i aria-hidden="true"/>行为内部</span>
        <div>{saveBehavior}<button type="button" onClick={event=>{event.stopPropagation();onExpandBehavior?.(null);}}>收起状态机 ↑</button></div>
      </header>
    </section>}
    {layout.nodes.map(node=>{
      const nodeStyle={left:node.x,top:node.y,width:node.width,height:node.height};
      const isSelected=selectedId(node.id);
      if(node.kind==='event')return <article key={node.id} style={nodeStyle}
        className={`composition-node composition-event${isSelected?' is-selected':''}`} data-response-node={node.id}
        onPointerDown={event=>event.stopPropagation()}>
        {title(node,'触发事件','◌')}
        <button type="button" className="composition-node__primary" onClick={event=>choose(event,node.id)}>{eventLabel || '选择触发事件'}</button>
        <p title={eventSummary}>{eventSummary || '发生这件事时，进入一次选择。'}</p>
        <span className="composition-port composition-port--out" aria-hidden="true"/>
      </article>;
      if(node.kind==='decision')return <article key={node.id} style={nodeStyle}
        className={`composition-node composition-decision${isSelected?' is-selected':''}`} data-response-node={node.id}
        onPointerDown={event=>event.stopPropagation()}>
        {title(node,'如何选择',<span className="composition-diamond"/>)}
        <button type="button" className="composition-node__primary" onClick={event=>choose(event,node.id)}>
          {mode==='fixed'?'固定响应':mode==='conditions'?'按条件选择':'智能选择'}
        </button>
        <p title={definition.instructions}>{definition.instructions?.trim() || (mode==='fixed'?'每次选择右侧指定的行为。':mode==='conditions'?'根据当前事实进入匹配的分支。':'结合当下情境，选择合适的行为。')}</p>
        <span className="composition-port composition-port--in" aria-hidden="true"/><span className="composition-port composition-port--out" aria-hidden="true"/>
      </article>;
      if(node.kind==='candidate'){
        const candidate=definition.candidates?.[node.index],record=node.record || records.find(item=>item.teaching_id===node.teachingId);
        const names=C.actionNames(record,catalog),chosen=node.teachingId===selectedTeaching;
        const stale=record && candidate?.revision!==record.revision;
        return <article key={node.id} style={nodeStyle}
          className={`composition-node composition-behavior${isSelected?' is-selected':''}${node.expanded?' is-expanded':''}${chosen?' is-chosen':''}${!record || stale?' is-unavailable':''}`}
          data-response-node={node.id} data-response-candidate={node.index} onPointerDown={event=>event.stopPropagation()}>
          {title(node,'候选行为',<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor"><rect x="2" y="3" width="12" height="10" rx="2"/><path d="M5 1v3M11 1v3M5 7h6M5 10h3"/></svg>)}
          <button type="button" className="composition-node__primary" onClick={event=>choose(event,node.id)}>{record?.name || '关联已有行为'}</button>
          <p className="composition-behavior__actions" title={names.join(' → ')}>{names.length?names.join(' → '):'在分支上选择一份完整行为。'}</p>
          <div className="composition-behavior__footer">
            <span>{stale?'引用需要更新':!record?'尚未关联':chosen?'本次测试选中':`${record.definition.steps.length} 个动作`}</span>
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
        {!definition.candidates?.length && <small>复用已经保存的状态机行为</small>}
      </button>;
      return <button key={node.id} type="button" style={nodeStyle} data-response-node="outcome"
        className={`composition-outcome${decision && decision.choice!=='select'?' is-chosen':''}`}
        onPointerDown={event=>event.stopPropagation()} onClick={event=>choose(event,'decision')}>
        <span aria-hidden="true">∅</span><span>{mode==='agent'?'不行动 / 信息不足':'条件不足时不启动'}<small>本次选择也可以到此结束</small></span>
      </button>;
    })}
  </div>;
}
window.ResponsePolicyScene=ResponsePolicyScene;
