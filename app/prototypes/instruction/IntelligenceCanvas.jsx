/* The upper canvas contains user-editable objects: expression, intent, teaching. */
function IntelligenceCanvas({intent,teaching,selected,onEdit,onPatch,onExpand,expanded,result}) {
  const host=React.useRef(null),drag=React.useRef(null),moved=React.useRef(false);
  const [positions,setPositions]=React.useState({});
  const [width,setWidth]=React.useState(1100);
  const [customZoom,setCustomZoom]=React.useState(null);
  const defaults={input:{x:24,y:28},intent:{x:300,y:28},teaching:{x:708,y:28}};
  const at=id=>positions[id] || defaults[id];
  const worldWidth=Math.max(1070,at('input').x+244,at('intent').x+344,at('teaching').x+354);
  const worldHeight=Math.max(306,at('input').y+212,at('intent').y+278,at('teaching').y+258);
  const zoom=customZoom || Math.max(.55,Math.min(1,(width-28)/worldWidth));
  React.useEffect(()=>{
    const observer=new ResizeObserver(entries=>setWidth(entries[0].contentRect.width));
    if(host.current)observer.observe(host.current);
    return()=>observer.disconnect();
  },[]);
  const begin=(event,id)=>{
    if(event.button!==0)return;
    moved.current=false;setCustomZoom(zoom);drag.current={id,x:event.clientX,y:event.clientY,position:at(id)};
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const move=event=>{
    const current=drag.current;if(!current)return;
    const x=(event.clientX-current.x)/zoom,y=(event.clientY-current.y)/zoom;
    if(Math.abs(x)+Math.abs(y)>4)moved.current=true;
    if(moved.current)setPositions(previous=>({...previous,[current.id]:{x:Math.max(12,current.position.x+x),y:Math.max(12,current.position.y+y)}}));
  };
  const end=event=>{drag.current=null;if(event.currentTarget.hasPointerCapture(event.pointerId))event.currentTarget.releasePointerCapture(event.pointerId);};
  const title=(kind,label)=><button type="button" className="agreement-node__heading" onPointerDown={event=>begin(event,kind)} onPointerMove={move} onPointerUp={end} onPointerCancel={()=>{drag.current=null;}} onClick={()=>{if(!moved.current)onEdit(kind);}}><span>{label}</span><i aria-hidden="true">⠿</i></button>;
  const curve=(from,to,span)=>{const a=at(from),b=at(to),x=a.x+span,y=a.y+108,tx=b.x,ty=b.y+108,dx=Math.max(32,Math.abs(tx-x)/2);return `M${x},${y} C${x+dx},${y} ${tx-dx},${ty} ${tx},${ty}`;};
  const matched=result?.status==='matched' && result.ruleId===intent.id;
  const actions=teaching?instructionPrototype.actionsFor(teaching):[];
  return <section className="agreement-canvas" aria-label="上层：如何选择教导">
    <div className="agreement-canvas__toolbar"><span>上层 · 如何选择教导</span><div><small>拖动节点，点击编辑</small><button type="button" onClick={()=>{setPositions({});setCustomZoom(null);}}>整理布局</button></div></div>
    <div className="agreement-canvas__viewport" ref={host}>
      <div className="agreement-canvas__extent" style={{width:worldWidth*zoom+28,height:worldHeight*zoom+12,marginInline:width>worldWidth*zoom+28?'auto':0}}>
        <div className="agreement-canvas__scene" style={{width:worldWidth,height:worldHeight,transform:`scale(${zoom})`}}>
          <svg className={`agreement-connections ${matched?'is-matched':''}`} width={worldWidth} height={worldHeight} aria-label="主人表达，识别为意图，再执行已有教导"><path d={curve('input','intent',220)}/><path d={curve('intent','teaching',324)}/></svg>
          <article className={`agreement-node agreement-node--input ${selected==='input'?'is-selected':''}`} style={{left:at('input').x,top:at('input').y}} data-agreement-node="input">
            {title('input','主人表达')}<button type="button" className="agreement-expression" onClick={()=>onEdit('input')}>「{intent.phrase || intent.examples?.find(Boolean) || '添加一句表达'}」</button><p>主人通过语音或文字提出要求</p><small>点击表达，修改说法</small><span className="agreement-port agreement-port--out"/>
          </article>
          <article className={`agreement-node agreement-node--intent ${selected==='intent'?'is-selected':''} ${matched?'is-matched':''}`} style={{left:at('intent').x,top:at('intent').y}} data-agreement-node="intent">
            <span className="agreement-port agreement-port--in"/>{title('intent','智能理解 · 用户定义的意图')}<button type="button" className="agreement-node__name" onClick={()=>onEdit('intent')}>{intent.name || '新的意图'}</button><p className="agreement-intent-description">{intent.description || '点击定义这个意图的含义'}</p>
            <div className="agreement-other-expressions"><small>其他表达</small>{(intent.examples || []).filter(text=>text.trim() && text!==intent.phrase).slice(0,2).map((text,index)=><span key={index}>· {text}</span>)}</div>
            <label className="agreement-mode">理解方式<select data-decision-mode value={intent.mode} onChange={event=>onPatch({mode:event.target.value})}><option value="semantic">意思相同即可</option><option value="exact">原话一致才匹配</option></select></label><span className="agreement-port agreement-port--out"/>
          </article>
          <article className={`agreement-node agreement-node--teaching ${selected==='teaching'?'is-selected':''} ${matched?'is-matched':''}`} style={{left:at('teaching').x,top:at('teaching').y}} data-agreement-node="teaching">
            <span className="agreement-port agreement-port--in"/>{title('teaching','执行教导 · 已有教导')}<div className="agreement-teaching-name"><h3>{teaching?.name || '选择一份已有教导'}</h3><button type="button" data-change-teaching onClick={()=>onEdit('teaching')}>更换</button></div><small className="agreement-action-label">机器狗会做什么</small>
            <div className="agreement-actions" data-agreement-actions>{actions.map((action,index)=><React.Fragment key={index}>{index>0 && <span aria-hidden="true">→</span>}<b>{action.label}</b></React.Fragment>)}{!actions.length && <span>关联教导后查看动作</span>}</div>
            <button type="button" className="agreement-expand" data-expand-teaching aria-expanded={expanded} disabled={!teaching} onClick={onExpand}>{expanded?'收起教导内部 ⌃':'展开教导，编辑状态机 ⌄'}</button>
          </article>
        </div>
      </div>
    </div>
  </section>;
}
window.IntelligenceCanvas=IntelligenceCanvas;
