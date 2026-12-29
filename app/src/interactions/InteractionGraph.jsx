/* Project the current draft directly. Geometry has no execution state. */
function InteractionGraph({draft,settings,winner,focus,onSelect,disabled}){
  const viewport=React.useRef(null), drag=React.useRef(null);
  const [size,setSize]=React.useState({width:0,height:0});
  const [zoom,setZoom]=React.useState(null);
  const [rules,setRules]=React.useState(false);
  const arrow='interaction-arrow-'+React.useId().replace(/:/g,'');
  React.useLayoutEffect(()=>{
    const el=viewport.current;
    const measure=()=>setSize({width:el.clientWidth,height:el.clientHeight});
    measure();
    const observer=new ResizeObserver(measure);
    observer.observe(el);
    return ()=>observer.disconnect();
  },[]);

  // Keep the throw and outcome lanes aligned. Additional alternatives expand
  // their own lane without displacing the fixed rules from the centre.
  const ids=Object.keys(RPS_WINNERS);
  const lanes=ids.map(id=>draft[id]?.candidates?.length===2?374:254);
  const width=Math.max(594,lanes[0]+lanes[1]+44);
  const center=width/2;
  const left=(width-lanes[0]-lanes[1]-16)/2;
  const positions=[left+lanes[0]/2,width-left-lanes[1]/2];
  const nodes=[],paths=[];
  const rect=(x,y,w,h)=>({left:x-w/2,top:y,width:w,height:h});
  function line(d,tip=true,loop=false){
    paths.push(<path key={paths.length} d={d} markerEnd={tip?'url(#'+arrow+')':undefined}
      strokeDasharray={loop?'5 4':undefined}/>);
  }
  function connect(x1,y1,x2,y2,join=(y1+y2)/2,tip=true){
    line('M'+x1+' '+y1+' V'+join+' H'+x2+' V'+y2,tip);
  }
  function node(key,x,y,w,h,body,kind='',props=null){
    const Tag=props?'button':'div';
    nodes.push(<Tag key={key} className={'interaction-node '+kind} style={rect(x,y,w,h)}
      type={props?'button':undefined} {...props}>{body}</Tag>);
  }
  node('start',center,12,124,30,<><i/>接受邀请</>,'interaction-terminal');
  connect(center,42,center,58);
  node('setup',center,58,272,36,<>约定动作和颜色 · 机器狗认灯</>);
  positions.forEach((x,i)=>{
    connect(center,94,x,126,110);
    node('throw'+i,x,126,190,42,<><Icon name={i?'bulb':'robot'} size={18}/>
      <strong>{i?'智能灯':'机器狗'}</strong><span>{i?'颜色出拳':'动作出拳'}</span></>);
    connect(x,168,center,200,184,!i);
  });
  node('judge',center,200,152,38,<><BehaviorKindIcon kind="guard"/><strong>判断胜负</strong><span>规则</span></>,
    'interaction-judge',{'aria-label':'查看胜负规则','aria-expanded':rules,onClick:()=>setRules(!rules)});
  const loopX=width-15;
  line('M'+(center+76)+' 219 H'+(loopX-10)+' q10 0 10 -10 V112 q0 -10 -10 -10 H'+(center+3),true,true);
  node('draw',(center+76+loopX)/2,207,112,24,'平局 · 重新出拳','interaction-edge-label');

  const tails=[];
  let selectedX=center,selectedY=280;
  ids.forEach((id,i)=>{
    const x=positions[i], branch=draft[id], active=winner===id;
    const agent=branch?.mode==='agent';
    const edit={disabled,'aria-pressed':active,onClick:()=>onSelect(id,{})};
    if(active)selectedX=x;
    connect(center,238,x,270,254);
    node(id,x,270,180,36,<><strong>{RPS_WINNERS[id]}</strong>
      <Icon name="pencil" size={14}/></>,'interaction-outcome',{...edit,'data-game-winner':id});
    let start=306;
    if(branch?.mode){
      connect(x,start,x,324);
      node(id+'decision',x,324,184,36,<>{agent?<Icon name="sparkles" size={16}/>:<BehaviorKindIcon kind="guard"/>}
        {ResponsePolicies.modes[branch.mode]}<Icon name="pencil" size={14}/></>,
        agent?'interaction-smart':'',{...edit,'data-interaction-decision':id});
      start=360;
    }
    const sequences=branch?interactionSequences(branch):i?
      [[{label:'自主选择表演',smart:true}]]:
      [[{label:'接近灯，停稳后挥手'},{unit_id:'esp32_desk_led',label:'关灯'}]];
    sequences.forEach((steps,candidate)=>{
      const axis=x+(sequences.length>1?(candidate?96:-96):0);
      let y=start+(branch?.mode?52:18);
      connect(x,start,axis,y,start+12);
      if(branch?.mode){
        const label=agent?'候选 '+(candidate+1):candidate?'否则':interactionConditions[branch.condition];
        node(id+'label'+candidate,axis,start+16,118,22,label,'interaction-edge-label');
      }
      const items=steps.length?steps:[null];
      items.forEach((item,step)=>{
        const key=[id,candidate,step].join(':');
        const light=item?.params?.r!=null?item.params:null;
        const brightness=item?.action==='SET_STEADY'?' '+Math.round(light.brightness/255*100)+'%':'';
        const name=item && (item.label || actionName(item,settings)+brightness);
        const device=item && participant(item.unit_id || 'go2');
        const selected=active && focus?.candidate===candidate && focus?.step===step;
        const color=light?'rgb('+[light.r,light.g,light.b].join(',')+')':null;
        const title=item?device+' · '+name+(color?' · '+color:''):'添加响应';
        if(step)connect(axis,y-18,axis,y);
        if(selected){selectedX=axis;selectedY=y+22;}
        node(key,axis,y,sequences.length>1?180:228,46,item?
          <>{color?<i className="interaction-light" style={{backgroundColor:color}}/>:item.smart?<Icon name="sparkles" size={16}/>:<BehaviorKindIcon kind={item.teaching_id?'behavior':'action'}/>}
            <span>{device}</span><strong>{name}</strong></>:'＋ 添加响应',
          !item?'interaction-empty':item.smart?'interaction-smart':'interaction-action',
          {title,'aria-label':RPS_WINNERS[id]+' · '+title,disabled,'aria-pressed':selected,
            'data-interaction-action':key,onClick:()=>onSelect(id,{candidate,step})});
        y+=64;
      });
      tails.push({x:axis,y:y-18});
    });
  });
  const end=Math.max(...tails.map(t=>t.y))+36;
  tails.forEach(({x,y},index)=>connect(x,y,center,end,end-18,!index));
  node('end',center,end,124,30,<><i/>结束互动</>,'interaction-terminal interaction-terminal--end');
  const height=end+46;
  const natural=Math.min(1.12,size.width/width,size.height/height);
  const scale=zoom ?? Math.max(.86,natural);
  const elWidth=Math.ceil(width*scale),elHeight=Math.ceil(height*scale);
  const branchHeight=end-270;
  React.useLayoutEffect(()=>{
    const el=viewport.current;
    const targetY=winner?(branchHeight*scale<=size.height?270+branchHeight/2:
      selectedY===280?270+size.height/(2*scale)-16:selectedY):height/2;
    el.scrollLeft=selectedX*scale-size.width/2;
    el.scrollTop=!winner && zoom===null?0:targetY*scale-size.height/2;
  },[winner,selectedX,selectedY,branchHeight,height,size.width,size.height,scale,zoom]);
  function pan(event){
    if(event.pointerType!=='mouse' || event.button!==0 || event.target.closest('button'))return;
    const el=viewport.current;
    drag.current={x:event.clientX+el.scrollLeft,y:event.clientY+el.scrollTop};
    el.setPointerCapture(event.pointerId);
  }
  const minScale=Math.min(.6,Math.max(.3,natural));
  return <div className="interaction-graph" onKeyDown={event=>{if(rules && event.key==='Escape'){event.stopPropagation();setRules(false);}}}>
    <div className="interaction-graph__viewport" ref={viewport} tabIndex={0} role="region" aria-label="互动流程"
      onPointerDown={pan} onLostPointerCapture={()=>{drag.current=null;}}
      onPointerMove={event=>{
        if(!drag.current)return;
        event.currentTarget.scrollLeft=drag.current.x-event.clientX;
        event.currentTarget.scrollTop=drag.current.y-event.clientY;
      }}>
      <div className="interaction-graph__bounds" style={{width:elWidth,height:elHeight}}>
        <div className="interaction-graph__world" style={{width,height,transform:'scale('+scale+')'}}>
          <svg width={width} height={height} aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round">
            <defs><marker id={arrow} markerWidth="6" markerHeight="6" refX="5.5" refY="3" orient="auto">
              <path d="M0 0 L6 3 L0 6 Z" stroke="none" fill="currentColor"/>
            </marker></defs>
            {paths}
          </svg>
          {nodes}
        </div>
      </div>
    </div>
    <div className="interaction-graph__zoom" role="group" aria-label="画布缩放">
      <button type="button" aria-label="缩小画布" disabled={scale<=minScale} onClick={()=>setZoom(Math.max(minScale,scale-.1))}>−</button>
      <button type="button" title="适应画布" aria-label="适应画布" onClick={()=>setZoom(natural || null)}>{Math.round(scale*100)}%</button>
      <button type="button" aria-label="放大画布" disabled={scale>=1.8} onClick={()=>setZoom(Math.min(1.8,scale+.1))}>＋</button>
    </div>
    {rules && <div role="note" className="interaction-graph__rules">
      <strong>胜负规则</strong>
      <p>双方完成出拳后判定。石头胜剪刀，剪刀胜布，布胜石头。平局时双方重新出拳。</p>
      <button type="button" onClick={()=>setRules(false)} aria-label="关闭胜负规则"><Icon name="x" size={16}/></button>
    </div>}
  </div>;
}
window.InteractionGraph=InteractionGraph;
