/* A native manual control renews the existing velocity transport. It never
 * creates a physical task or supplies evidence of motion or a stopped body. */
function continuousVelocityParams(descriptor,params={}) {
  const schema=descriptor?.params_schema,properties=schema?.properties || {};
  if(!descriptor?.action || !descriptor.prepare_action || !descriptor.stop_action
      || Object.keys(params).some(key=>!['direction','speed'].includes(key)))throw new Error('移动控制参数无效');
  const direction=params.direction ?? properties.direction?.default;
  const speed=params.speed ?? properties.speed?.default;
  const vector=descriptor.directions?.[direction],spec=properties.speed;
  if(!properties.direction?.enum?.includes(direction) || !vector || typeof speed!=='number' || !Number.isFinite(speed)
      || speed<=0 || typeof vector.max_speed!=='number' || speed>vector.max_speed
      || spec?.minimum!=null && speed<spec.minimum || spec?.maximum!=null && speed>spec.maximum)
    throw new Error('方向或速度超出设备允许范围');
  const axes=['vx','vy','vyaw'];
  if(axes.some(axis=>typeof vector[axis]!=='number' || !Number.isFinite(vector[axis]))
      || axes.filter(axis=>vector[axis]!==0).length!==1)throw new Error('设备移动方向声明无效');
  return {direction,speed,velocity:Object.fromEntries(axes.map(axis=>[axis,vector[axis]*speed]))};
}

function createContinuousVelocityControl({unitId,bus,isReady=()=>true,onState=()=>{},onResult=()=>{},
  schedule=setInterval,unschedule=clearInterval}) {
  let generation=0,active=null,stopping=null,disposed=false;
  const state=(phase,run)=>{if(!disposed)onState({phase,transitionId:run?.transition.id || null,generation:run?.generation || generation});};
  const result=(kind,run,receipt,reason)=>{if(!disposed)onResult({kind,transition:run.transition,params:run.params,
    generation:run.generation,result:receipt,reason});};
  const accepted=receipt=>['accepted','ok'].includes(receipt?.result) && !receipt.ignored;
  const errorReceipt=error=>({result:'error',error:error?.message || '移动控制请求失败'});
  const stop=reason=>{
    if(stopping)return stopping.promise;
    const run=active;if(!run)return Promise.resolve(null);
    active=null;run.closed=true;generation++;unschedule(run.timer);state('stopping',run);
    const marker={run,promise:null};stopping=marker;
    marker.promise=(async()=>{
      const zero=new Promise(resolve=>{
        try{bus.velocity(unitId,run.descriptor.action,{vx:0,vy:0,vyaw:0},resolve);}
        catch(error){resolve(errorReceipt(error));}
      });
      // Before the first movement frame, a zero is an unknown-controller no-op
      // on the server. StopMove also revokes the pending preparation goal.
      const cancellation=run.phase==='preparing'?Promise.resolve().then(()=>bus.command(unitId,
        run.descriptor.stop_action,{}, {timeoutMs:1500,keepalive:true})).catch(errorReceipt):null;
      const receipt=await zero;
      const final=cancellation?await cancellation:receipt;
      if(stopping===marker){stopping=null;state('idle',run);result('stop',run,final,reason);}
      return final;
    })();
    return marker.promise;
  };
  const start=async(transition,params)=>{
    if(disposed || active || stopping)return {result:'blocked',error:'移动控制尚未结束'};
    if(!isReady())return {result:'blocked',error:'设备状态尚未就绪'};
    const descriptor=transition?.velocity_control;
    let checked;try{checked=continuousVelocityParams(descriptor,params);}catch(error){return errorReceipt(error);}
    const run={generation:++generation,transition,descriptor,params:{direction:checked.direction,speed:checked.speed},
      velocity:checked.velocity,phase:'preparing',timer:null,closed:false,reported:false};
    active=run;state('preparing',run);
    let prepared;
    try{prepared=await bus.command(unitId,descriptor.prepare_action,{});}catch(error){prepared=errorReceipt(error);}
    if(active!==run || run.closed || disposed)return {result:'cancelled'};
    if(!accepted(prepared)){result('start',run,prepared,'prepare_failed');void stop('prepare_failed');return prepared;}
    if(!isReady()){void stop('state_invalid');return {result:'cancelled'};}
    run.phase='running';state('running',run);
    const emit=()=>{
      if(active!==run || run.closed || disposed)return;
      if(!isReady()){void stop('state_invalid');return;}
      try{bus.velocity(unitId,descriptor.action,{...run.velocity},receipt=>{
        if(active!==run || run.closed || disposed)return;
        if(!accepted(receipt)){
          if(!run.reported){run.reported=true;result('start',run,receipt,'velocity_failed');}
          void stop('velocity_failed');return;
        }
        if(!run.reported){run.reported=true;result('start',run,receipt);}
      });}catch(error){
        if(!run.reported){run.reported=true;result('start',run,errorReceipt(error),'velocity_failed');}
        void stop('velocity_failed');
      }
    };
    run.timer=schedule(emit,120);emit();
    return {result:'accepted',confirmation:'request'};
  };
  return {start,stop,dispose(){void stop('unmount');disposed=true;},
    getState:()=>({phase:active?.phase || (stopping?'stopping':'idle'),generation,
      transitionId:active?.transition.id || stopping?.run.transition.id || null})};
}

function useContinuousVelocity({unitId,ready,connectionKey,onResult}) {
  const {useRef,useState,useMemo,useEffect}=React;
  const latest=useRef({ready,onResult});latest.current={ready,onResult};
  const mounted=useRef(true),focusLost=useRef(false);
  const [state,setState]=useState({phase:'idle',transitionId:null,generation:0});
  const control=useMemo(()=>createContinuousVelocityControl({unitId,bus:commandBus,
    isReady:()=>latest.current.ready && !document.hidden && !focusLost.current,
    onState:next=>{if(mounted.current)setState(next);},
    onResult:receipt=>{if(mounted.current)latest.current.onResult?.(receipt);}}),[unitId]);
  useEffect(()=>{if(!ready)void control.stop('state_invalid');},[ready,control]);
  useEffect(()=>()=>{void control.stop('connection_changed');},[connectionKey,control]);
  useEffect(()=>{
    mounted.current=true;
    const blur=()=>{focusLost.current=true;void control.stop('blur');};
    const focus=()=>{focusLost.current=false;};
    const hidden=()=>{if(document.hidden)void control.stop('hidden');};
    const leave=()=>{void control.stop('pagehide');};
    window.addEventListener('blur',blur);window.addEventListener('focus',focus);window.addEventListener('pagehide',leave);
    document.addEventListener('visibilitychange',hidden);
    return()=>{
      mounted.current=false;control.dispose();
      window.removeEventListener('blur',blur);window.removeEventListener('focus',focus);window.removeEventListener('pagehide',leave);
      document.removeEventListener('visibilitychange',hidden);
    };
  },[control]);
  return {...state,start:control.start,stop:control.stop};
}
Object.assign(window,{continuousVelocityParams,createContinuousVelocityControl,useContinuousVelocity});
