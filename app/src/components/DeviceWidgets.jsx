/* One viewer for both live media types; the native dialog owns focus and Escape. */
function MediaWidget({ label, title, ready = true, emptyText, children, footer }) {
  const { useState, useRef, useEffect } = React;
  const [expanded, setExpanded] = useState(false);
  const triggerRef = useRef(null);
  const dialogRef = useRef(null);
  const closeRef = useRef(null);

  useEffect(() => {
    if (!expanded) return;
    const dialog = dialogRef.current;
    dialog.showModal();
    closeRef.current?.focus();
    return () => {
      dialog.close();
      if (triggerRef.current?.isConnected) triggerRef.current.focus();
    };
  }, [expanded]);

  return <>
    <button ref={triggerRef} type="button" className="device-media__thumb"
      onClick={() => setExpanded(true)} disabled={!ready}
      aria-label={ready ? `放大${label}` : emptyText} aria-haspopup="dialog" aria-expanded={expanded}>
      {!expanded && children}
      <span className="device-media__label">{label}</span>
      {ready && <span className="device-media__expand" aria-hidden="true">↗</span>}
    </button>
    {expanded && ReactDOM.createPortal(
      <dialog ref={dialogRef} className="device-media-viewer" role="dialog" aria-label={title} aria-modal="true"
        onCancel={event => { event.preventDefault(); setExpanded(false); }}
        onClose={() => setExpanded(false)}
        onClick={event => {
          if (event.target !== event.currentTarget) return;
          const rect = event.currentTarget.getBoundingClientRect();
          if (event.clientX < rect.left || event.clientX > rect.right
              || event.clientY < rect.top || event.clientY > rect.bottom) setExpanded(false);
        }}>
        <header className="device-media-viewer__header">
          <strong>{title}</strong>
          <button ref={closeRef} type="button" aria-label={`关闭${label}`} onClick={() => setExpanded(false)}>×</button>
        </header>
        <div className="device-media-viewer__image">{children}</div>
        {footer}
      </dialog>, document.body,
    )}
  </>;
}

// The server emits bounded JPEG parts. Network chunks need not match part boundaries.
async function readMjpegFrames(response, acceptFrame) {
  const boundary = /boundary=(?:"([^"]+)"|([^;\s]+))/i.exec(response.headers.get('content-type') || '');
  if (!boundary || !response.body?.getReader) throw new Error('video stream unavailable');
  const marker = `--${boundary[1] || boundary[2]}`;
  const decoder = new TextDecoder('ascii');
  const reader = response.body.getReader();
  const MAX_FRAME_BYTES = 2 * 1024 * 1024;
  const MAX_HEADER_BYTES = 4096;
  let buffer = new Uint8Array(0);
  let frameLength = null;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (buffer.length + value.length > MAX_FRAME_BYTES * 2 + MAX_HEADER_BYTES) {
        throw new Error('video stream buffer limit');
      }
      const combined = new Uint8Array(buffer.length + value.length);
      combined.set(buffer); combined.set(value, buffer.length); buffer = combined;
      let latest = null;
      while (buffer.length) {
        if (frameLength === null) {
          let end = -1;
          for (let i = 0; i + 3 < Math.min(buffer.length, MAX_HEADER_BYTES); i++) {
            if (buffer[i] === 13 && buffer[i + 1] === 10 && buffer[i + 2] === 13 && buffer[i + 3] === 10) { end = i; break; }
          }
          if (end < 0) {
            if (buffer.length >= MAX_HEADER_BYTES) throw new Error('invalid video part header');
            break;
          }
          const header = decoder.decode(buffer.subarray(0, end)).trim();
          const length = /^content-length:\s*(\d+)\s*$/im.exec(header);
          if (!header.startsWith(marker + '\r\n') || !length) throw new Error('invalid video part');
          frameLength = Number(length[1]);
          if (!frameLength || frameLength > MAX_FRAME_BYTES) throw new Error('video frame limit');
          buffer = buffer.subarray(end + 4);
        }
        if (buffer.length < frameLength) break;
        latest = buffer.slice(0, frameLength);
        buffer = buffer.subarray(frameLength);
        frameLength = null;
      }
      // A delayed network read may contain many frames; paint the newest one.
      if (latest) acceptFrame(new Blob([latest], { type: 'image/jpeg' }));
    }
  } finally {
    reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function loadMediaImage(blob, signal) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const image = new Image();
    const dispose = () => URL.revokeObjectURL(url);
    const decodeTimer = setTimeout(() => { cleanup(); dispose(); reject(new Error('media decode timed out')); }, 4000);
    const cleanup = () => {
      clearTimeout(decodeTimer);
      image.onload = null; image.onerror = null;
      signal.removeEventListener('abort', abort);
    };
    const abort = () => { cleanup(); dispose(); reject(new DOMException('Media cancelled', 'AbortError')); };
    image.onload = () => { cleanup(); resolve({ image, url, dispose }); };
    image.onerror = () => { cleanup(); dispose(); reject(new Error('media decode failed')); };
    if (signal.aborted) { abort(); return; }
    signal.addEventListener('abort', abort, { once: true });
    image.src = url;
  });
}

// Acknowledge only after decoding/painting. The server then selects the latest
// camera frame, so a slow tunnel cannot build a queue of obsolete images.
function readVideoSocket(endpoint, acceptFrame, signal) {
  return new Promise((resolve, reject) => {
    const url = new URL(videoApiPath(endpoint, '/frames'), window.location.href);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(url);
    socket.binaryType = 'blob';
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      signal.removeEventListener('abort', finish);
      socket.onmessage = socket.onclose = socket.onerror = null;
      socket.close();
      reject(new Error('video socket ended'));
    };
    socket.onclose = socket.onerror = finish;
    socket.onmessage = async event => {
      if (finished || signal.aborted) return;
      try {
        if (!(event.data instanceof Blob)) throw new Error('invalid video frame');
        await acceptFrame(event.data);
        if (!finished && !signal.aborted) socket.send('next');
      } catch (_) { finish(); }
    };
    signal.addEventListener('abort', finish, {once:true});
    if (signal.aborted) finish();
  });
}

function MjpegCanvas({ connected, endpoint = '/api/go2/video' }) {
  const { useRef, useEffect } = React;
  const canvasRef = useRef(null);

  useEffect(() => {
    if (!connected) return;
    // Effect-local ownership prevents an old fetch from reviving on reconnect.
    let active = true;
    let controller = null;
    let timer = null;
    let watchdog = null;
    let generation = 0;
    let snapshotUntil = 0;
    const clear = () => {
      const canvas = canvasRef.current;
      canvas?.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);
    };
    const run = async () => {
      if (!active || document.hidden) return;
      const current = ++generation;
      controller = new AbortController();
      const requestController = controller;
      const signal = requestController.signal;
      const owned = () => active && current === generation && !document.hidden;
      const touch = () => {
        clearTimeout(watchdog);
        watchdog = setTimeout(() => requestController.abort(), 8000);
      };
      let pending = null;
      let paintPromise = null;
      const paint = async () => {
        try {
          while (pending && owned() && !signal.aborted) {
            const blob = pending; pending = null;
            const frame = await loadMediaImage(blob, signal);
            try {
              const canvas = canvasRef.current;
              if (canvas && owned() && !signal.aborted) {
                const width = frame.image.naturalWidth || frame.image.width;
                const height = frame.image.naturalHeight || frame.image.height;
                if (width > 0 && height > 0 && (canvas.width !== width || canvas.height !== height)) {
                  canvas.width = width;
                  canvas.height = height;
                }
                canvas.getContext('2d').drawImage(frame.image, 0, 0, canvas.width, canvas.height);
              }
            } finally { frame.dispose(); }
          }
        } catch (_) { requestController.abort(); }
        finally { paintPromise = null; }
      };
      const accept = blob => {
        if (!owned() || signal.aborted) return;
        pending = blob; touch();
        if (!paintPromise) paintPromise = paint();
        return paintPromise;
      };
      touch();
      try {
        if (Date.now() < snapshotUntil) {
          const [path, query = ''] = endpoint.split('?');
          const response = await fetch(`${path}/snapshot?${query ? query + '&' : ''}preview=true&_=${Date.now()}`, {
            credentials: 'same-origin', cache: 'no-store', signal,
          });
          if (!response.ok) throw new Error('video unavailable');
          accept(await response.blob());
          await paintPromise;
        } else {
          if (typeof WebSocket === 'function') {
            try { await readVideoSocket(endpoint, accept, signal); }
            catch (_) { if (!owned() || signal.aborted) return; }
            touch();
          }
          const response = await fetch(endpoint, { credentials: 'same-origin', cache: 'no-store', signal });
          if (!response.ok) throw new Error('video unavailable');
          await readMjpegFrames(response, accept);
          throw new Error('video stream ended');
        }
      } catch (_) {
        if (owned()) {
          snapshotUntil = Date.now() + 15000;
          clear();
        }
      } finally {
        requestController.abort();
        if (current === generation) {
          clearTimeout(watchdog);
          if (owned()) timer = setTimeout(run, Date.now() < snapshotUntil ? 200 : 1000);
        }
      }
    };
    const stop = () => {
      clearTimeout(timer); clearTimeout(watchdog);
      generation++; controller?.abort();
    };
    const onVisibility = () => {
      stop(); clear();
      if (!document.hidden) { snapshotUntil = 0; run(); }
    };
    run();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      active = false;
      stop(); clear();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [connected, endpoint]);

  return React.createElement('canvas', {
    ref: canvasRef, width: 1280, height: 720,
    style: { width: '100%', height: '100%', display: 'block', objectFit: 'contain' },
  });
}

// The same-origin API negotiates a read-only video peer; no robot control
// channel or robot credentials are available to the browser.
function videoApiPath(endpoint, suffix) {
  const [path, query = ''] = endpoint.split('?');
  return `${path}${suffix}${query ? '?' + query : ''}`;
}

function waitForVideoIce(peer, signal) {
  return new Promise((resolve, reject) => {
    let timer;
    const finish = error => {
      clearTimeout(timer);
      peer.removeEventListener('icegatheringstatechange', check);
      signal.removeEventListener('abort', abort);
      error ? reject(error) : resolve();
    };
    const check = () => { if (peer.iceGatheringState === 'complete') finish(); };
    const abort = () => finish(new DOMException('Media cancelled', 'AbortError'));
    if (signal.aborted) { abort(); return; }
    if (peer.iceGatheringState === 'complete') { finish(); return; }
    peer.addEventListener('icegatheringstatechange', check);
    signal.addEventListener('abort', abort, { once: true });
    // An unreachable STUN server must not prevent submitting host/relay
    // candidates already gathered. Connectivity is checked by the player.
    timer = setTimeout(() => finish(), 2000);
  });
}

function VideoCanvas({ connected, endpoint = '/api/go2/video' }) {
  const { useRef, useState, useEffect } = React;
  const videoRef = useRef(null);
  const ownerRef = useRef({connected,endpoint});
  if (ownerRef.current.connected !== connected || ownerRef.current.endpoint !== endpoint) ownerRef.current = {connected,endpoint};
  const owner = ownerRef.current;
  const [fallbackOwner, setFallbackOwner] = useState(owner);
  const fallback = fallbackOwner === owner;
  const setFallback = enabled => setFallbackOwner(enabled ? owner : null);

  useEffect(() => {
    const video = videoRef.current;
    if (!connected || !video || !endpoint.startsWith('/api/')) return;
    let active = true;
    let current = null;
    let retryTimer = null;
    const releaseViewer = id => {
      if (!id) return;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 5000);
      apiClient.request(videoApiPath(endpoint, '/viewers/' + encodeURIComponent(id)), {
        method: 'DELETE', signal: controller.signal, suppressUnauthorized: true,
      }).catch(() => {}).finally(() => clearTimeout(timeout));
    };
    const close = attempt => {
      if (!attempt || attempt.closed) return;
      attempt.closed = true;
      attempt.controller.abort();
      clearTimeout(attempt.timeout);
      clearInterval(attempt.monitor);
      if (attempt.frameCallback != null) video.cancelVideoFrameCallback?.(attempt.frameCallback);
      for (const [name, listener] of attempt.listeners) video.removeEventListener(name, listener);
      if (attempt.peer) {
        attempt.peer.ontrack = null;
        attempt.peer.onconnectionstatechange = null;
        attempt.peer.close();
      }
      for (const track of attempt.stream?.getTracks() || []) track.stop();
      if (video.srcObject === attempt.stream) {
        video.pause();
        video.srcObject = null;
      }
      releaseViewer(attempt.viewerId);
      attempt.viewerId = null;
    };
    const begin = async () => {
      clearTimeout(retryTimer);
      if (!active || document.hidden) return;
      close(current);
      if (typeof RTCPeerConnection !== 'function' || typeof apiClient === 'undefined') {
        setFallback(true);
        return;
      }
      const attempt = {controller:new AbortController(),listeners:[],closed:false,
        peer:null,stream:null,viewerId:null,frameCallback:null,lastProgress:Date.now(),
        lastTime:-1,lastFrames:-1,painted:false};
      current = attempt;
      const owned = () => active && current === attempt && !attempt.closed && !document.hidden;
      const fail = () => {
        if (!owned()) return;
        close(attempt);
        setFallback(true);
        retryTimer = setTimeout(begin, 30000);
      };
      const progress = () => {
        if (!owned()) return;
        attempt.lastProgress = Date.now();
        attempt.lastTime = video.currentTime;
        attempt.lastFrames = video.getVideoPlaybackQuality?.().totalVideoFrames;
        if (!attempt.painted) {
          attempt.painted = true;
          clearTimeout(attempt.timeout);
          setFallback(false);
        }
      };
      const painted = () => {
        if (!owned()) return;
        progress();
        attempt.frameCallback = video.requestVideoFrameCallback(painted);
      };
      const loaded = () => {
        if (video.readyState >= 2 && video.videoWidth > 0) progress();
      };
      for (const name of ['loadeddata', 'playing']) {
        video.addEventListener(name, loaded);
        attempt.listeners.push([name, loaded]);
      }
      attempt.timeout = setTimeout(fail, 12000);
      attempt.monitor = setInterval(() => {
        if (!owned()) return;
        const frames = video.getVideoPlaybackQuality?.().totalVideoFrames;
        if (typeof video.requestVideoFrameCallback !== 'function' && video.readyState >= 2 && video.videoWidth > 0
            && (typeof frames === 'number' ? frames !== attempt.lastFrames : video.currentTime !== attempt.lastTime)) {
          attempt.lastTime = video.currentTime;
          attempt.lastFrames = frames;
          progress();
        }
        if (attempt.painted && Date.now() - attempt.lastProgress >= 8000) fail();
      }, 1000);
      try {
        const config = await apiClient.request(videoApiPath(endpoint, '/config'), {signal:attempt.controller.signal});
        if (!owned()) return;
        if (config?.enabled === false) { fail(); return; }
        const peer = new RTCPeerConnection({iceServers:Array.isArray(config?.ice_servers) ? config.ice_servers : [],bundlePolicy:'max-bundle'});
        attempt.peer = peer;
        peer.addTransceiver('video', {direction:'recvonly'});
        peer.onconnectionstatechange = () => {
          if (['failed', 'closed'].includes(peer.connectionState)) fail();
        };
        peer.ontrack = event => {
          if (!owned() || event.track.kind !== 'video') return;
          attempt.stream = event.streams?.[0] || new MediaStream([event.track]);
          video.srcObject = attempt.stream;
          event.track.addEventListener?.('ended', fail, {once:true});
          if (typeof video.requestVideoFrameCallback === 'function') {
            if (attempt.frameCallback != null) video.cancelVideoFrameCallback?.(attempt.frameCallback);
            attempt.frameCallback = video.requestVideoFrameCallback(painted);
          }
          video.play()?.catch(fail);
        };
        await peer.setLocalDescription(await peer.createOffer());
        if (!owned()) return;
        await waitForVideoIce(peer, attempt.controller.signal);
        if (!owned()) return;
        const answer = await apiClient.request(videoApiPath(endpoint, '/offer'), {
          method:'POST',signal:attempt.controller.signal,
          body:{type:'offer',sdp:peer.localDescription.sdp},
        });
        if (!owned()) { releaseViewer(answer?.viewer_id); return; }
        attempt.viewerId = answer?.viewer_id;
        if (!attempt.viewerId || answer.type !== 'answer' || typeof answer.sdp !== 'string') throw new Error('invalid video answer');
        await peer.setRemoteDescription({type:'answer',sdp:answer.sdp});
      } catch (_) { fail(); }
    };
    const visibility = () => {
      clearTimeout(retryTimer);
      close(current);
      if (document.hidden) setFallback(false);
      else begin();
    };
    setFallback(true);
    begin();
    document.addEventListener('visibilitychange', visibility);
    return () => {
      active = false;
      clearTimeout(retryTimer);
      close(current);
      document.removeEventListener('visibilitychange', visibility);
    };
  }, [connected, endpoint]);

  return React.createElement('div', {style:{width:'100%',height:'100%',minWidth:0,minHeight:0}},
    React.createElement('video', {ref:videoRef,autoPlay:true,muted:true,playsInline:true,
      style:{width:'100%',height:'100%',display:fallback?'none':'block',objectFit:'contain'}}),
    fallback && connected && React.createElement(MjpegCanvas, {connected,endpoint}));
}

function MapWidget({ connected, endpoint }) {
  const { useEffect, useState } = React;
  const [imageUrl, setImageUrl] = useState('');

  useEffect(() => {
    if (!connected || !endpoint?.startsWith('/api/')) {
      setImageUrl('');
      return;
    }
    let active = true;
    let inFlight = false;
    let currentUrl = '';
    let controller = null;
    let staleTimer = null;

    const expire = () => {
      if (!active) return;
      setImageUrl('');
      if (currentUrl) URL.revokeObjectURL(currentUrl);
      currentUrl = '';
    };
    const refresh = async () => {
      if (!active || inFlight || document.hidden) return;
      inFlight = true;
      controller = new AbortController();
      const requestController = controller;
      const timeout = setTimeout(() => requestController.abort(), 8000);
      let nextUrl = '';
      try {
        const separator = endpoint.includes('?') ? '&' : '?';
        const response = await fetch(`${endpoint}${separator}_=${Date.now()}`, {
          credentials: 'same-origin', cache: 'no-store', signal: requestController.signal,
        });
        if (!response.ok) throw new Error('map unavailable');
        const frame = await loadMediaImage(await response.blob(), requestController.signal);
        nextUrl = frame.url;
        if (!active || requestController.signal.aborted || document.hidden) return;
        const previousUrl = currentUrl;
        currentUrl = nextUrl;
        nextUrl = '';
        setImageUrl(currentUrl);
        clearTimeout(staleTimer);
        staleTimer = setTimeout(expire, 8000);
        if (previousUrl) setTimeout(() => URL.revokeObjectURL(previousUrl), 100);
      } catch (_) {
        // Keep a recent map across a brief error; its expiry still runs.
      } finally {
        clearTimeout(timeout);
        if (nextUrl) URL.revokeObjectURL(nextUrl);
        inFlight = false;
      }
    };

    const onVisibility = () => {
      if (document.hidden) controller?.abort();
      else refresh();
    };
    refresh();
    const timer = setInterval(refresh, 1000);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      active = false;
      clearInterval(timer);
      clearTimeout(staleTimer);
      controller?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
      if (currentUrl) URL.revokeObjectURL(currentUrl);
    };
  }, [connected, endpoint]);

  return <MediaWidget label="地图" title="导航地图" ready={!!imageUrl} emptyText="等待地图数据"
    footer={<ul className="map-viewer__legend" aria-label="地图颜色说明">
            <li><span className="map-viewer__swatch map-viewer__swatch--robot" aria-hidden="true"/>机器狗</li>
            <li><span className="map-viewer__swatch map-viewer__swatch--free" aria-hidden="true"/>可通行</li>
            <li><span className="map-viewer__swatch map-viewer__swatch--obstacle" aria-hidden="true"/>障碍物</li>
            <li><span className="map-viewer__swatch map-viewer__swatch--clearance" aria-hidden="true"/>避让区</li>
            <li><span className="map-viewer__swatch map-viewer__swatch--route" aria-hidden="true"/>导航路线</li>
            <li><span className="map-viewer__swatch map-viewer__swatch--place" aria-hidden="true"/>已保存地点</li>
            <li><span className="map-viewer__swatch map-viewer__swatch--target" aria-hidden="true"/>目的地</li>
    </ul>}>
    {imageUrl ? <img className="device-media__map" src={imageUrl} alt="机器狗周围的导航地图"/>
      : <span className="device-media__empty">等待地图数据</span>}
  </MediaWidget>;
}

window.VideoCanvas = VideoCanvas;
window.MapWidget = MapWidget;
window.MediaWidget = MediaWidget;
