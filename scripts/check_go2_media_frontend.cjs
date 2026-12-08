/* Offline media regression. Node 18+; no live API or hardware. Optional --browser
 * needs NODE_PATH with puppeteer/react/react-dom/sucrase and local Chrome.
 * SSM_MEDIA_TEST_BACKEND_URL may point only to an explicitly started localhost
 * synthetic Python harness exposing real video routes plus /__test/session and
 * /__test/stats. The Node server proxies it under the same browser origin. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../app/src/components/DeviceWidgets.jsx'), 'utf8');
const mapStart = source.indexOf('function MapWidget(');
const mapCode = source.slice(mapStart, source.indexOf('  return <MediaWidget', mapStart)) + '}';
const plain = source.slice(source.indexOf('async function readMjpegFrames('), source.indexOf('function MapWidget('));
const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
const bytes = text => new TextEncoder().encode(text);
const part = payload => Buffer.concat([Buffer.from(`--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${payload.length}\r\nX-Frame-Id: 1\r\n\r\n`), payload, Buffer.from('\r\n')]);
const jpeg = Buffer.from([255, 216, 1, 2, 3, 255, 217]);
const response = chunks => ({
  headers: { get: () => 'multipart/x-mixed-replace; boundary="frame"' },
  body: new ReadableStream({ start(controller) { chunks.forEach(chunk => controller.enqueue(chunk)); controller.close(); } }),
});

function harness({webrtc=false,iceComplete=true,socket=false} = {}) {
  const timers = new Map(), listeners = new Set(), fetches = [], images = [], draws = [], urls = new Set(), states = [];
  const requests=[], peers=[], sockets=[], videoListeners=new Map(), frameCallbacks=new Map();
  let timerId = 0, urlId = 0, refIndex = 0, effect, autoLoad = true, clock=Date.now(), frameCallbackId=0;
  const canvas = {width:640,height:360,getContext:()=>({drawImage: image => draws.push(image),clearRect() {}})};
  const video={srcObject:null,currentTime:0,readyState:0,videoWidth:0,frames:0,
    play:async()=>{},pause(){this.readyState=0;this.videoWidth=0;},
    addEventListener(name,callback){if(!videoListeners.has(name))videoListeners.set(name,new Set());videoListeners.get(name).add(callback);},
    removeEventListener(name,callback){videoListeners.get(name)?.delete(callback);},
    requestVideoFrameCallback(callback){const id=++frameCallbackId;frameCallbacks.set(id,callback);return id;},
    cancelVideoFrameCallback:id=>frameCallbacks.delete(id),
    getVideoPlaybackQuality(){return {totalVideoFrames:this.frames};}};
  const refs = [];
  const document = {hidden:false,addEventListener:(_name,callback)=>listeners.add(callback),removeEventListener:(_name,callback)=>listeners.delete(callback)};
  const context = vm.createContext({
    React: {useRef(value) {const i=refIndex++;return refs[i] ||= {current:value};},useEffect(callback) {effect=callback;},useState(initial) {return [initial,value=>states.push(value)];},createElement(type,props,...children) {return {type,props,children};}},
    Uint8Array, Blob, TextDecoder, DOMException, AbortController, Date:class extends Date {static now(){return clock;}},
    URL: class extends URL {static createObjectURL() {const url=`blob:${++urlId}`;urls.add(url);return url;} static revokeObjectURL(url){urls.delete(url);}},
    window:{location:{href:'https://space.test/'}},
    Image: class {set src(url) {this.url=url;images.push(this);if(autoLoad)queueMicrotask(()=>this.onload?.());}},
    document,
    setTimeout(callback,delay) {const id=++timerId;timers.set(id,{callback,delay});return id;},
    clearTimeout:id=>timers.delete(id),
    setInterval(callback,delay) {const id=++timerId;timers.set(id,{callback,delay,repeat:true});return id;},
    clearInterval:id=>timers.delete(id),
    fetch(url,options) {return new Promise((resolve,reject)=>fetches.push({url,options,resolve,reject}));},
  });
  if(socket)context.WebSocket=class {
    constructor(url){this.url=String(url);this.sent=[];sockets.push(this);}
    send(value){this.sent.push(value);}
    close(){this.closed=true;}
  };
  if(webrtc){
    context.apiClient={request(url,options={}){
      if(options.method==='DELETE'){requests.push({url,options});return Promise.resolve({});}
      return new Promise((resolve,reject)=>requests.push({url,options,resolve,reject}));
    }};
    context.RTCPeerConnection=class {
      constructor(config){this.config=config;this.iceGatheringState=iceComplete?'complete':'gathering';this.connectionState='new';this.events=new Map();this.transceivers=[];peers.push(this);}
      addTransceiver(kind,options){this.transceivers.push({kind,...options});}
      async createOffer(){return {type:'offer',sdp:'mock-video-offer'};}
      async setLocalDescription(value){this.localDescription=value;}
      async setRemoteDescription(value){this.remoteDescription=value;}
      addEventListener(name,callback){this.events.set(name,callback);}
      removeEventListener(name,callback){if(this.events.get(name)===callback)this.events.delete(name);}
      close(){this.closed=true;this.connectionState='closed';this.onconnectionstatechange?.();}
    };
  }
  vm.runInContext(plain+mapCode,context);
  return {
    context,timers,fetches,images,draws,urls,document,listeners,states,requests,peers,sockets,video,canvas,frameCallbacks,videoListeners,
    mount(endpoint='/api/go2/video') {refIndex=0;context.MjpegCanvas({connected:true,endpoint});refs[0].current=canvas;return effect();},
    mountRtc(endpoint='/api/go2/video') {refIndex=0;this.tree=context.VideoCanvas({connected:true,endpoint});refs[0].current=video;return effect();},
    async negotiate(id='viewer-1'){
      requests.findLast(request=>request.url.includes('/config')).resolve({ice_servers:[{urls:'stun:simulated.invalid'}]});
      await flush();
      const offer=requests.findLast(request=>request.url.includes('/offer'));
      assert(offer,'The peer did not submit a video offer');
      offer.resolve({viewer_id:id,type:'answer',sdp:'mock-video-answer'});await flush();
      return peers.at(-1);
    },
    track(peer=peers.at(-1)){
      const track={kind:'video',stop(){this.stopped=true;},addEventListener(name,callback){this[name]=callback;}};
      const stream={getTracks:()=>[track]};peer.ontrack({track,streams:[stream]});return {track,stream};
    },
    paint(){video.readyState=2;video.videoWidth=640;video.currentTime+=1;video.frames++;
      const callbacks=[...frameCallbacks];frameCallbacks.clear();for(const [,callback] of callbacks)callback();},
    advance(ms){clock+=ms;},
    mountMap() {context.MapWidget({connected:true,endpoint:'/api/go2/map.png'});return effect();},
    visibility(hidden) {document.hidden=hidden;for(const callback of listeners) callback();},
    fire(delay) {for(const [id,timer] of [...timers])if(timer.delay===delay){if(!timer.repeat)timers.delete(id);timer.callback();}},
    setAutoLoad(value) {autoLoad=value;},
    open(request) {
      let stream;
      const body = new ReadableStream({start(controller){stream=controller;}});
      request.options.signal.addEventListener('abort',()=>{try{stream.error(new DOMException('cancelled','AbortError'));}catch(_){}},{once:true});
      request.resolve({ok:true,headers:{get:()=> 'multipart/x-mixed-replace; boundary=frame'},body});
      return stream;
    },
  };
}

async function checkBrowserStream() {
  if (!process.argv.includes('--browser')) return;
  const http = require('node:http');
  const backend=process.env.SSM_MEDIA_TEST_BACKEND_URL ? new URL(process.env.SSM_MEDIA_TEST_BACKEND_URL) : null;
  assert(!backend || backend.protocol==='http:' && ['127.0.0.1','localhost'].includes(backend.hostname),
    'The optional media backend must be an explicitly started local offline harness');
  const puppeteer = require('puppeteer');
  const sucrase = require('sucrase');
  const moduleFile = (module, file) => fs.readFileSync(path.join(path.dirname(require.resolve(module + '/package.json')), 'cjs', file), 'utf8');
  const modules = {
    react: moduleFile('react', 'react.production.js'),
    'react-dom': moduleFile('react-dom', 'react-dom.production.js'),
    'react-dom/client': moduleFile('react-dom', 'react-dom-client.production.js'),
    scheduler: moduleFile('scheduler', 'scheduler.production.js'),
  };
  const runtime = `const modules=${JSON.stringify(modules)},loaded={};function require(id){if(loaded[id])return loaded[id].exports;const module={exports:{}};loaded[id]=module;new Function('module','exports','require',modules[id])(module,module.exports,require);return module.exports;}window.React=require('react');window.ReactDOM={...require('react-dom'),...require('react-dom/client')};`;
  const compiled = sucrase.transform(source,{transforms:['jsx'],jsxRuntime:'classic',production:true}).code;
  const styles=['tokens.css','app.css'].map(file=>fs.readFileSync(path.join(__dirname,'../app/styles',file),'utf8')).join('\n');
  const clientSource=fs.readFileSync(path.join(__dirname,'../app/src/ApiClient.js'),'utf8').split('const apiClient = new ApiClient();')[0];
  function installRtcMock(useBackend) {
    window.__useRtc=false;
    window.__rtc={offers:0,released:[],peers:new Map(),browserPeers:[]};
    const NativePeer=window.RTCPeerConnection;
    window.RTCPeerConnection=class extends NativePeer {constructor(config){super(config);__rtc.browserPeers.push(this);}};
    const client=useBackend ? new ApiClient() : null;
    const ready=useBackend ? fetch('/__test/session',{method:'POST'}).then(response=>{
      if(!response.ok)throw new Error('Offline session unavailable');return response.json();
    }).then(session=>client.setCsrfToken(session.csrf_token)) : Promise.resolve();
    window.apiClient={async request(url,options={}) {
      if(url.endsWith('/config') && !window.__useRtc)return {enabled:false,ice_servers:[]};
      if(useBackend){
        await ready;
        const answer=await client.request(url,options);
        if(url.endsWith('/offer')){__rtc.offers++;__rtc.peers.set(answer.viewer_id,{peer:__rtc.browserPeers.at(-1)});}
        if(options.method==='DELETE'){const id=url.split('/').at(-1);__rtc.peers.delete(id);__rtc.released.push(id);}
        return answer;
      }
      if(url.endsWith('/config'))return {enabled:window.__useRtc,ice_servers:[]};
      if(options.method==='DELETE'){
        const id=url.split('/').at(-1),item=__rtc.peers.get(id);
        if(item){clearInterval(item.timer);item.track.stop();item.peer.close();__rtc.peers.delete(id);}
        __rtc.released.push(id);return {};
      }
      if(url.endsWith('/offer')){
        const peer=new RTCPeerConnection({iceServers:[]});
        const canvas=document.createElement('canvas');canvas.width=640;canvas.height=360;
        const draw=canvas.getContext('2d');let tick=0;
        const paint=()=>{draw.fillStyle=`rgb(10,${180+(++tick%10)},30)`;draw.fillRect(0,0,640,360);};
        paint();const track=canvas.captureStream(15).getVideoTracks()[0];
        peer.addTrack(track);
        const id='loopback-'+(++__rtc.offers),timer=setInterval(paint,70);
        __rtc.peers.set(id,{peer,track,timer});
        await peer.setRemoteDescription(options.body);
        await peer.setLocalDescription(await peer.createAnswer());
        if(peer.iceGatheringState!=='complete')await new Promise((resolve,reject)=>{
          const timeout=setTimeout(()=>reject(new Error('Loopback ICE timeout')),5000);
          peer.addEventListener('icegatheringstatechange',()=>{if(peer.iceGatheringState==='complete'){clearTimeout(timeout);resolve();}});
        });
        return {viewer_id:id,type:'answer',sdp:peer.localDescription.sdp};
      }
      throw new Error('Unexpected media API '+url);
    }};
  }
  const realJpeg = Buffer.from('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8lJCIfIiEmKzcvJik0KSEiMEExNDk7Pj4+JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7KCIoOzs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozv/wAARCAAQABADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwCGiiivNPhT/9k=', 'base64');
  let activeStreams=0, streams=0, snapshots=0;
  let imageSocketEnabled=false, activeImageSockets=0, imageAcks=0;
  const sockets=new Set();
  const server=http.createServer((request,result)=>{
    if(backend && (request.url.startsWith('/__test/') || /^\/api\/go2\/video\/(config|offer|viewers\/)/.test(request.url))){
      const upstream=http.request(new URL(request.url,backend),{method:request.method,headers:{...request.headers,host:backend.host}},response=>{
        result.writeHead(response.statusCode,response.headers);response.pipe(result);
      });
      upstream.on('error',()=>{if(!result.headersSent)result.writeHead(502);result.end();});
      result.on('close',()=>{if(!result.writableEnded)upstream.destroy();});
      request.pipe(upstream);return;
    }
    if(request.url==='/api/go2/video'){
      activeStreams++;streams++;
      result.writeHead(200,{'Content-Type':'multipart/x-mixed-replace; boundary=frame','Cache-Control':'no-store'});
      const send=()=>{const frame=part(realJpeg);result.write(frame.subarray(0,13));result.write(frame.subarray(13,69));result.write(frame.subarray(69));};
      send();
      const timer=setInterval(send,120);
      request.on('close',()=>{activeStreams--;clearInterval(timer);});
      return;
    }
    if(request.url.startsWith('/api/go2/video/snapshot')){snapshots++;result.writeHead(200,{'Content-Type':'image/jpeg'});result.end(realJpeg);return;}
    result.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});
    result.end(`<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>${styles}</style></head><body><div id="root"></div><script>${runtime}\n${clientSource}\n(${installRtcMock})(${!!backend});\n${compiled}\nconst root=ReactDOM.createRoot(document.getElementById('root'));window.renderVideo=connected=>root.render(window.__useRtc?React.createElement(MediaWidget,{label:'视频',title:'实时视频',ready:connected},React.createElement(VideoCanvas,{connected})):React.createElement(VideoCanvas,{connected}));window.__hidden=false;Object.defineProperty(document,'hidden',{get:()=>window.__hidden});window.setHidden=hidden=>{window.__hidden=hidden;document.dispatchEvent(new Event('visibilitychange'));};renderVideo(true);</script></body></html>`);
  });
  const imageServer=new (require('ws').WebSocketServer)({noServer:true});
  server.on('upgrade',(request,socket,head)=>{
    if(!imageSocketEnabled || request.url!=='/api/go2/video/frames'){socket.destroy();return;}
    imageServer.handleUpgrade(request,socket,head,client=>{
      activeImageSockets++;
      client.send(realJpeg);
      client.on('message',value=>{assert.equal(String(value),'next');imageAcks++;client.send(realJpeg);});
      client.on('close',()=>activeImageSockets--);
    });
  });
  server.on('connection',socket=>{sockets.add(socket);socket.on('close',()=>sockets.delete(socket));});
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
  let browser;
  try {
    browser=await puppeteer.launch({headless:true,args:['--no-sandbox','--disable-dev-shm-usage'],...(process.env.PUPPETEER_EXECUTABLE_PATH?{executablePath:process.env.PUPPETEER_EXECUTABLE_PATH}:{})});
    const page=await browser.newPage();
    page.setDefaultTimeout(10000);
    page.setDefaultNavigationTimeout(10000);
    const errors=[];
    const closedStreams=async()=>{
      const deadline=Date.now()+3000;
      while(activeStreams && Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,20));
      assert.equal(activeStreams,0,'Retired media request kept its connection');
    };
    page.on('pageerror',error=>errors.push(error.message));
    await page.goto(`http://127.0.0.1:${server.address().port}/`);
    console.log('Browser media fixture loaded.');
    const green=()=>{const pixel=document.querySelector('canvas')?.getContext('2d').getImageData(10,10,1,1).data;return pixel&&pixel[0]<60&&pixel[1]>130&&pixel[2]<110;};
    await page.waitForFunction(green);
    assert.equal(activeStreams,1);assert.equal(streams,1);assert.equal(snapshots,0);
    await page.evaluate(()=>setHidden(true));
    await page.waitForFunction(()=>{const canvas=document.querySelector('canvas');return !canvas || canvas.getContext('2d').getImageData(10,10,1,1).data[3]===0;});
    await closedStreams();
    assert.equal(activeStreams,0,'Hidden page retained its MJPEG connection');
    await page.evaluate(()=>setHidden(false));
    await page.waitForFunction(green);
    assert.equal(activeStreams,1);assert.equal(streams,2);
    await page.evaluate(()=>renderVideo(false));
    await page.waitForFunction(()=>!document.querySelector('canvas'));
    await closedStreams();
    assert.equal(activeStreams,0);
    await page.evaluate(()=>renderVideo(true));
    await page.waitForFunction(green);
    assert.equal(activeStreams,1);assert.equal(streams,3);assert.equal(snapshots,0);
    await page.evaluate(()=>renderVideo(false));
    await page.waitForFunction(()=>!document.querySelector('canvas'));
    await page.evaluate(()=>{window.__useRtc=true;renderVideo(true);});
    const nativeVideo=()=>{const video=document.querySelector('video');return video?.readyState>=2 && video.videoWidth===640 && video.getVideoPlaybackQuality().totalVideoFrames>=2;};
    const waitNative=async()=>{
      try{await page.waitForFunction(nativeVideo);}catch(error){
        console.error('Video loopback:',JSON.stringify(await page.evaluate(()=>({
          videos:[...document.querySelectorAll('video')].map(video=>({ready:video.readyState,width:video.videoWidth,time:video.currentTime,paused:video.paused,src:!!video.srcObject,frames:video.getVideoPlaybackQuality().totalVideoFrames,box:video.getBoundingClientRect().toJSON()})),
          offers:__rtc.offers,peers:[...__rtc.peers].map(([id,item])=>({id,state:item.peer.connectionState})),released:__rtc.released,canvases:document.querySelectorAll('canvas').length}))),errors);
        throw error;
      }
    };
    await waitNative();
    console.log('Browser received native loopback video.');
    assert.equal(await page.$$eval('canvas',nodes=>nodes.length),0,'Continuous playback still used JPEG canvas rendering');
    assert.equal(activeStreams,0);assert(streams>=3 && streams<=4);assert.equal(snapshots,0);
    assert.equal(await page.evaluate(()=>[...__rtc.peers.values()].every(item=>item.peer.sctp===null)),true,
      'A playback-only peer negotiated a data channel');
    if(backend){
      const decoded=await page.evaluate(async()=>{
        const peer=__rtc.browserPeers.findLast(peer=>peer.connectionState==='connected');
        const stats=await peer.getStats(),video=[...stats.values()].find(item=>item.type==='inbound-rtp' && item.kind==='video');
        return {framesDecoded:video?.framesDecoded,codec:stats.get(video?.codecId)?.mimeType,sctp:peer.sctp!==null};
      });
      assert(decoded.framesDecoded>=2 && /^video\/(H264|VP8)$/i.test(decoded.codec),JSON.stringify(decoded));
      assert.equal(decoded.sctp,false);
      console.log('PASS: Chrome received Python playback frames '+JSON.stringify(decoded));
    }
    await page.click('[aria-label="放大视频"]');
    await page.waitForSelector('dialog[open] video');
    await waitNative();
    await page.waitForFunction(()=>__rtc.peers.size===1);
    await page.setViewport({width:390,height:844});
    assert.equal(await page.$eval('video',node=>node.muted && node.playsInline && node.autoplay),true);
    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>!document.querySelector('dialog'));
    await waitNative();
    await page.waitForFunction(()=>__rtc.peers.size===1);
    await page.evaluate(()=>setHidden(true));
    await page.waitForFunction(()=>__rtc.peers.size===0 && document.querySelector('video').srcObject===null);
    await page.evaluate(()=>setHidden(false));
    await waitNative();
    await page.waitForFunction(()=>__rtc.peers.size===1);
    await page.evaluate(()=>renderVideo(false));
    await page.waitForFunction(()=>__rtc.peers.size===0 && document.querySelector('video').srcObject===null);
    assert.equal(activeStreams,0);assert.equal(snapshots,0);
    if(backend){
      const stats=await page.evaluate(()=>fetch('/__test/stats').then(response=>response.json()));
      assert.equal(stats.viewers,0,JSON.stringify(stats));
      assert.equal(stats.jpeg_requests,0,JSON.stringify(stats));
      assert.equal(stats.cached_jpegs,0,JSON.stringify(stats));
      assert(stats.completed_viewers>=4 && stats.frames_sent>=8,JSON.stringify(stats));
      assert.equal(stats.data_channels,0);
      console.log('PASS: actual Python router/playback cleanup '+JSON.stringify(stats));
    }
    imageSocketEnabled=true;
    console.log('Browser checking acknowledged image socket.');
    await page.evaluate(()=>{window.__useRtc=false;renderVideo(true);});
    await page.waitForFunction(green);
    assert.equal(activeImageSockets,1);assert(imageAcks>0);assert.equal(activeStreams,0);
    await page.evaluate(()=>renderVideo(false));
    const socketDeadline=Date.now()+3000;
    while(activeImageSockets && Date.now()<socketDeadline)await new Promise(resolve=>setTimeout(resolve,20));
    assert.equal(activeImageSockets,0,'Unmount retained tunnel image connection');
    assert.deepEqual(errors,[]);
    console.log('PASS: real browser decodes chunked JPEG stream with one connection, clears/aborts on hide and reconnects without snapshot polling.');
    console.log('PASS: WebRTC loopback switches from initial JPEG to native video and releases thumbnail/dialog/mobile/hidden/disconnected viewers.');
    console.log('PASS: real browser paints WebSocket JPEGs, acknowledges only rendered frames and closes the tunnel viewer on unmount.');
  } finally {
    for(const client of imageServer.clients)client.terminate();
    for(const socket of sockets)socket.destroy();
    await browser?.close();
    await new Promise(resolve=>server.close(resolve));
  }
}

(async () => {
  const parser = harness().context.readMjpegFrames;
  const wire = part(jpeg);
  const frames = [];
  await parser(response([...wire].map(byte=>new Uint8Array([byte]))), blob=>frames.push(blob));
  assert.equal(frames.length,1,'Byte-split multipart did not produce a frame');
  assert.deepEqual(Buffer.from(await frames[0].arrayBuffer()),jpeg);
  const combined=[];
  await parser(response([Buffer.concat([part(jpeg),part(Buffer.from([255,216,9,255,217]))])]),blob=>combined.push(blob));
  assert.equal(combined.length,1,'Coalesced older frames must be dropped');
  assert.equal(new Uint8Array(await combined[0].arrayBuffer())[2],9);
  for (const invalid of [bytes('--frame\r\nContent-Length: 2097153\r\n\r\n'),bytes('x'.repeat(4096)),new Uint8Array(2*2097152+4097)]) {
    await assert.rejects(()=>parser(response([invalid]),()=>{}),/limit|header/);
  }

  const tunnel=harness({socket:true});
  tunnel.setAutoLoad(false);
  const closeTunnel=tunnel.mount();
  assert.equal(tunnel.sockets[0].url,'wss://space.test/api/go2/video/frames');
  assert.equal(tunnel.fetches.length,0);
  const incoming=tunnel.sockets[0].onmessage({data:new Blob([jpeg])});await flush();
  assert.equal(tunnel.sockets[0].sent.length,0,'Acknowledged an image before it was painted');
  tunnel.images[0].naturalWidth=1280;tunnel.images[0].naturalHeight=720;
  tunnel.images[0].onload();await incoming;await flush();
  assert.equal(tunnel.draws.length,1);
  assert.equal(tunnel.canvas.width,1280,'The fallback canvas downscaled a 720p image');
  assert.equal(tunnel.canvas.height,720);
  assert.deepEqual(tunnel.sockets[0].sent,['next']);
  const smaller=tunnel.sockets[0].onmessage({data:new Blob([jpeg])});await flush();
  tunnel.images[1].naturalWidth=640;tunnel.images[1].naturalHeight=360;
  tunnel.images[1].onload();await smaller;await flush();
  assert.equal(tunnel.canvas.width,640,'The fallback canvas must track a changed source size');
  assert.equal(tunnel.canvas.height,360);
  tunnel.sockets[0].onclose();await flush();
  assert.equal(tunnel.fetches.length,1,'Socket failure did not retain HTTP compatibility');
  closeTunnel();tunnel.fetches[0].reject(new Error('cancelled'));await flush();
  assert.equal(tunnel.urls.size,0);assert.equal(tunnel.timers.size,0);

  const hiddenSocket=harness({socket:true});
  const closeHiddenSocket=hiddenSocket.mount();
  hiddenSocket.visibility(true);await flush();
  assert(hiddenSocket.sockets[0].closed);assert.equal(hiddenSocket.fetches.length,0);
  closeHiddenSocket();

  const rtc=harness({webrtc:true});
  const closeRtc=rtc.mountRtc();
  assert.equal(rtc.fetches.length,0,'Normal playback must not start MJPEG or snapshots');
  assert.equal(rtc.requests[0].url,'/api/go2/video/config');
  const peer=await rtc.negotiate();
  assert.deepEqual(JSON.parse(JSON.stringify(peer.transceivers)),[{kind:'video',direction:'recvonly'}],
    'The browser peer must only receive video, without a robot control channel');
  assert.equal(peer.config.iceServers[0].urls,'stun:simulated.invalid');
  assert.deepEqual(JSON.parse(JSON.stringify(rtc.requests.find(request=>request.options.method==='POST').options.body)),
    {type:'offer',sdp:'mock-video-offer'});
  const live=rtc.track();rtc.paint();
  assert.equal(rtc.video.srcObject,live.stream);
  assert.equal(rtc.states.at(-1),null,'Real video progress should keep fallback disabled');
  assert.equal(rtc.tree.children[0].type,'video');
  assert.equal(rtc.tree.children[0].props.muted,true);
  assert.equal(rtc.tree.children[0].props.playsInline,true);
  rtc.visibility(true);await flush();
  assert.equal(peer.closed,true);assert.equal(live.track.stopped,true);assert.equal(rtc.video.srcObject,null);
  assert(rtc.requests.some(request=>request.url.endsWith('/viewers/viewer-1') && request.options.method==='DELETE'));
  assert.equal(rtc.frameCallbacks.size,0,'Hidden video retained frame callbacks');
  assert.equal(rtc.timers.size,0,'Hidden video retained negotiation or retry timers');
  rtc.visibility(false);await flush();
  const nextPeer=await rtc.negotiate('viewer-2');rtc.track(nextPeer);rtc.paint();
  closeRtc();await flush();
  assert.equal(nextPeer.closed,true);assert.equal(rtc.listeners.size,0);assert.equal(rtc.timers.size,0);
  assert(rtc.requests.some(request=>request.url.endsWith('/viewers/viewer-2')));

  const retired=harness({webrtc:true});
  const retire=retired.mountRtc();
  retired.requests[0].resolve({ice_servers:[]});await flush();
  const oldOffer=retired.requests.find(request=>request.options.method==='POST');
  retire();const retireNew=retired.mountRtc();
  oldOffer.resolve({type:'answer',sdp:'late-answer',viewer_id:'late-viewer'});await flush();
  assert(retired.peers[0].closed);
  assert.equal(retired.peers[0].remoteDescription,undefined,'Retired negotiation installed its late answer');
  assert(retired.requests.some(request=>request.url.endsWith('/viewers/late-viewer')),'Late allocated viewer was leaked');
  retireNew();await flush();

  const oldConfig=harness({webrtc:true});
  const retireConfig=oldConfig.mountRtc();retireConfig();
  oldConfig.requests[0].resolve({ice_servers:[]});await flush();
  assert.equal(oldConfig.peers.length,0,'Late config created a peer after unmount');

  const frozen=harness({webrtc:true});
  const closeFrozen=frozen.mountRtc();const frozenPeer=await frozen.negotiate('frozen');frozen.track();frozen.paint();
  frozen.advance(8100);frozen.video.currentTime+=8.1;frozen.fire(1000);await flush();
  assert(frozenPeer.closed,'A frozen video remained connected indefinitely');
  assert(frozen.states.at(-1),'Frozen video did not activate fallback');
  frozen.fire(30000);await flush();
  assert.equal(frozen.requests.filter(request=>request.url.endsWith('/config')).length,2,'Fallback never retried continuous video');
  closeFrozen();await flush();

  const ice=harness({webrtc:true,iceComplete:false});
  const closeIce=ice.mountRtc();ice.requests[0].resolve({ice_servers:[]});await flush();
  ice.fire(2000);await flush();
  assert(!ice.peers[0].closed,'Unavailable STUN discarded usable candidates');
  assert.equal(ice.requests.filter(request=>request.options.method==='POST').length,1,
    'Incomplete gathering must still submit the available offer');
  closeIce();await flush();

  const disabled=harness({webrtc:true});
  const closeDisabled=disabled.mountRtc();disabled.requests[0].resolve({enabled:false});await flush();
  assert.equal(disabled.peers.length,0);assert(disabled.states.at(-1));closeDisabled();
  console.log('PASS: read-only WebRTC negotiation, native video progress, stall fallback/retry, ICE timeout and retired/hidden/unmounted viewer cleanup.');

  const reconnect=harness();
  const oldCleanup=reconnect.mount();
  const old=reconnect.fetches[0];
  oldCleanup();
  const cleanup=reconnect.mount();
  const current=reconnect.fetches[1];
  assert(old.options.signal.aborted,'Old stream was not aborted');
  // Simulate a response arriving despite cancellation; it cannot restart a loop.
  old.resolve({ok:false});
  const stream=reconnect.open(current);
  await flush();
  stream.enqueue(part(jpeg));
  await flush();
  assert.equal(reconnect.draws.length,1);
  assert.equal(reconnect.fetches.length,2);
  assert.equal([...reconnect.timers.values()].filter(timer=>timer.delay===8000).length,1,'Old finally cleared the new watchdog');
  reconnect.visibility(true);
  await flush();
  assert(current.options.signal.aborted);
  assert.equal(reconnect.timers.size,0,'Hidden stream left a retry or watchdog');
  reconnect.visibility(false);
  assert.equal(reconnect.fetches.length,3);
  cleanup();
  reconnect.fetches[2].reject(new DOMException('cancelled','AbortError'));
  await flush();
  assert.equal(reconnect.listeners.size,0);
  assert.equal(reconnect.timers.size,0);
  assert.equal(reconnect.urls.size,0);

  const pending=harness();
  pending.setAutoLoad(false);
  const end=pending.mount();
  const delayed=pending.open(pending.fetches[0]);
  await flush();
  delayed.enqueue(part(jpeg));
  await flush();
  assert.equal(pending.images.length,1);
  pending.visibility(true);
  pending.images[0].onload?.();
  await flush();
  assert.equal(pending.draws.length,0,'Hidden old decode painted a stale frame');
  assert.equal(pending.urls.size,0);
  end();

  const fallback=harness();
  const finish=fallback.mount('/api/go2/video?quality=preview');
  const initial=fallback.fetches[0];
  initial.reject(new Error('stream unsupported'));
  await flush();
  assert(initial.options.signal.aborted,'Fallback left the original stream alive');
  fallback.fire(200);
  assert.match(fallback.fetches[1].url,/\/video\/snapshot\?quality=preview&preview=true&_/);
  const snap=fallback.fetches[1];
  snap.resolve({ok:true,blob:async()=>new Blob([jpeg])});
  await flush();
  assert.equal(fallback.draws.length,1);
  finish();
  assert.equal(fallback.timers.size,0);
  const eof=harness();
  eof.setAutoLoad(false);
  const disposeEof=eof.mount();
  const eofStream=eof.open(eof.fetches[0]);
  await flush();
  eofStream.enqueue(part(jpeg));
  await flush();
  eofStream.close();
  await flush();
  eof.images[0].onload?.();
  assert.equal(eof.draws.length,0,'EOF accepted a stale pending decode');
  assert.equal(eof.urls.size,0);
  disposeEof();

  const stalled=harness();
  const disposeStall=stalled.mount();
  stalled.fetches[0].options.signal.addEventListener('abort',()=>stalled.fetches[0].reject(new DOMException('cancelled','AbortError')));
  stalled.fire(8000);
  await flush();
  assert(stalled.fetches[0].options.signal.aborted,'Missing first frame did not time out');
  stalled.fire(200);
  assert.equal(stalled.fetches.length,2);
  assert(stalled.fetches[1].url.includes('/snapshot'));
  disposeStall();
  stalled.fetches[1].reject(new Error('cancelled'));
  await flush();

  const map=harness();
  const disposeMap=map.mountMap();
  map.fetches[0].resolve({ok:true,blob:async()=>new Blob([jpeg])});
  await flush();
  const mapUrl=map.states.at(-1);
  assert(mapUrl.startsWith('blob:'));
  map.fire(1000);
  map.fetches[1].resolve({ok:false});
  await flush();
  assert.equal(map.states.at(-1),mapUrl,'Brief map error erased the recent map');
  map.fire(1000);
  const stuck=map.fetches[2];
  stuck.options.signal.addEventListener('abort',()=>stuck.reject(new DOMException('cancelled','AbortError')));
  map.fire(1000);
  assert.equal(map.fetches.length,3,'Map overlapped requests');
  map.fire(8000);
  await flush();
  assert(stuck.options.signal.aborted);
  assert.equal(map.states.at(-1),'','Expired map still appeared current');
  map.fire(1000);
  assert.equal(map.fetches.length,4,'Timed-out map request permanently blocked refresh');
  disposeMap();
  map.fetches[3].reject(new Error('cancelled'));
  await flush();
  assert.equal(map.urls.size,0);
  assert.equal(map.timers.size,0);
  const mapRace=harness();
  mapRace.setAutoLoad(false);
  const disposeRace=mapRace.mountMap();
  mapRace.fetches[0].resolve({ok:true,blob:async()=>new Blob([jpeg])});
  await flush();
  mapRace.images[0].onload();
  mapRace.visibility(true);
  await flush();
  assert.equal(mapRace.states.length,0,'Hidden map accepted an already-resolved cancelled decode');
  assert.equal(mapRace.urls.size,0);
  disposeRace();
  console.log('PASS: byte-split/coalesced multipart, bounded parser, latest-frame selection, reconnect/hidden/EOF/decode cleanup, preview fallback, first-frame timeout and bounded map recovery.');
  await checkBrowserStream();
})().catch(error=>{console.error(error);process.exitCode=1;});
