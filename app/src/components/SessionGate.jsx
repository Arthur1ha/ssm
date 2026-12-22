function normalizeSession(data) {
  const raw = data?.session || data;
  if (!raw?.session_id) return null;
  return {
    ...raw,
    expires_at: Number(raw.expires_at || 0),
    space_name: raw.space_name || data?.space_name || '当前空间',
  };
}

function SessionGate({ children }) {
  const { useCallback, useEffect, useState } = React;
  const [session, setSession] = useState(null);
  const [loading, setLoading] = useState(true);
  const [sessionNotice, setSessionNotice] = useState('');
  const [bootError, setBootError] = useState('');
  const [bootAttempt, setBootAttempt] = useState(0);

  const applySession = useCallback(data => {
    const next = normalizeSession(data);
    if (!next) throw new Error('服务端没有返回有效会话');
    apiClient.setCsrfToken(data?.csrf_token || data?.session?.csrf_token || next.csrf_token || '');
    setSession(next);
    setSessionNotice('');
    apiClient.openEvents();
    return next;
  }, []);

  const loadMe = useCallback(async () => {
    const data = await apiClient.request('/api/me');
    return applySession(data);
  }, [applySession]);

  const leaveSession = useCallback(notice => {
    apiClient.closeEvents();
    apiClient.setCsrfToken('');
    history.replaceState(null, '', window.location.pathname + window.location.search);
    setSession(null);
    setSessionNotice(notice);
  }, []);

  useEffect(() => {
    let active = true;
    const boot = async () => {
      setLoading(true);
      setBootError('');
      try {
        const data = await apiClient.request('/api/me', { suppressUnauthorized: true });
        if (active) applySession(data);
      } catch (meError) {
        // A failed connection is not evidence that the cookie is invalid.
        if (meError.status !== 401) {
          if (active) setBootError('暂时连不上空间，请检查网络后重试');
          return;
        }
        if (active) setSession(null);
      } finally {
        if (active) setLoading(false);
      }
    };
    boot();
    const unauthorized = () => {
      leaveSession('会话已结束，请重新进入');
    };
    apiClient.addEventListener('unauthorized', unauthorized);
    return () => {
      active = false;
      apiClient.removeEventListener('unauthorized', unauthorized);
    };
  }, [applySession, bootAttempt, leaveSession]);

  useEffect(() => {
    if (!session?.expires_at) return;
    const delay = Math.max(0, session.expires_at * 1000 - Date.now());
    const timer = setTimeout(() => {
      leaveSession('会话已过期，请重新进入');
    }, delay);
    return () => clearTimeout(timer);
  }, [session?.expires_at, leaveSession]);

  const login = async () => {
    const data = await apiClient.request('/api/admin/session', {
      method: 'POST', suppressUnauthorized: true,
    });
    applySession(data);
  };

  const logout = async () => {
    try { await apiClient.request('/api/session', { method: 'DELETE' }); }
    finally {
      leaveSession('');
    }
  };

  if (loading) return <SessionLoading/>;
  if (bootError) return <SessionLoading error={bootError} onRetry={() => setBootAttempt(value => value + 1)}/>;
  if (!session) return <SessionEntry sessionNotice={sessionNotice} onEnter={login}/>;
  return children({
    session, logout, refreshSession: loadMe,
  });
}

function SessionLoading({ error, onRetry }) {
  return (
    <main className="session-entry" aria-busy={!error}>
      <div className="session-entry__mark">SSM</div>
      {!error && <div className="session-entry__pulse"/>}
      <p role={error ? 'alert' : 'status'}>{error || '正在加载空间…'}</p>
      {error && <button type="button" className="btn btn--accent" onClick={onRetry}>重新连接</button>}
    </main>
  );
}

function EntryNotice({ title, children, isError = false }) {
  return (
    <div className={`entry-notice${isError ? ' entry-notice--error' : ''}`} role={isError ? 'alert' : 'status'} aria-atomic="true">
      <span className="entry-notice__icon" aria-hidden="true">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="9"/>
          {isError ? <path d="M12 7v6m0 4h.01"/> : <path d="M12 7v5l3 2"/>}
        </svg>
      </span>
      <div className="entry-notice__copy"><h2>{title}</h2><p>{children}</p></div>
    </div>
  );
}

function SessionEntry({ sessionNotice, onEnter }) {
  const [busy, setBusy] = React.useState(false);
  const [message, setMessage] = React.useState('');

  const enterSpace = async () => {
    if (busy) return;
    setBusy(true);
    setMessage('');
    try { await onEnter(); }
    catch (loginError) { setMessage(apiErrorText(loginError, '暂时无法进入空间，请重试')); }
    finally { setBusy(false); }
  };

  return (
    <main className="session-entry">
      <section className="session-entry__panel">
        <div className="session-entry__brand"><span>SSM</span></div>
        {message ? <EntryNotice title="暂时无法进入" isError>{message}</EntryNotice>
          : sessionNotice && <p className="session-entry__notice" role="status">{sessionNotice}</p>}
        <button type="button" className="btn btn--accent" onClick={enterSpace} disabled={busy}>
          {busy ? '正在进入…' : sessionNotice ? '重新进入空间' : '进入空间'}
        </button>
      </section>
    </main>
  );
}

function SpaceShare({ open }) {
  const { useEffect, useRef, useState } = React;
  const [message, setMessage] = useState('');
  const [copied, setCopied] = useState(false);
  const qrRef = useRef(null);
  const shareUrl = window.location.origin + window.location.pathname;
  useEffect(() => {
    if (!open || !qrRef.current) return;
    let active = true;
    qrRef.current.innerHTML = '';
    loadQrLibrary('generate').then(QRCode => {
      if (!active || !qrRef.current) return;
      renderQrCode(qrRef.current, QRCode, shareUrl);
    }).catch(() => {
      if (active) setMessage('二维码加载失败，请复制空间网址');
    });
    return () => { active = false; };
  }, [open, shareUrl]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(shareUrl);
      setCopied(true); setMessage('空间网址已复制');
    } catch { setCopied(false); setMessage('无法自动复制，请长按链接'); }
  };
  useEffect(() => {
    if (!copied) return undefined;
    const timer = setTimeout(() => { setCopied(false); setMessage(''); }, 2000);
    return () => clearTimeout(timer);
  }, [copied]);

  return <div className="space-share">
    <div className="invite-pass">
      <div className="invite-pass__qr" ref={qrRef}/>
      <div className="invite-pass__link">
        <code>{shareUrl}</code>
        <button className="icon-button" onClick={copy} aria-label="复制空间网址" title="复制空间网址">
          <Icon name={copied ? 'check' : 'copy'} size={18}/>
        </button>
      </div>
    </div>
    {message && <small className="action-feedback" role="status">{message}</small>}
  </div>;
}

window.SessionGate = SessionGate;
window.SpaceShare = SpaceShare;
