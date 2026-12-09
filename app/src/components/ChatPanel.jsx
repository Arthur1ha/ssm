/* Shared panel shell. Pages supply context and domain-specific feed cards;
 * ChatMessages and ChatInput own all conversation presentation. */
function ChatPanel({ messages = [], agents, defaultAgent, training,
  onSend, onStop, stopping, canStop, clarification, onLocate, busy, busyProgress, disabled, placeholder, focusKey, suggestions = [],
  beforeMessages, messageContent, inputAvatar, footerRef, children, suggestionsPlacement = 'footer' }) {
  const scrollRef = React.useRef(null);
  const contentRef = React.useRef(null);
  const following = React.useRef(true);
  const resumeOnBottom = React.useRef(false);
  const touchY = React.useRef(null);
  const [paused,setPaused] = React.useState(false);
  const welcomeSuggestions=suggestionsPlacement==='welcome' && suggestions.length>0;
  const followLatest = React.useCallback(() => {
    following.current=true;
    resumeOnBottom.current=false;
    setPaused(false);
    const scroller=scrollRef.current;
    if (scroller) scroller.scrollTop=scroller.scrollHeight;
  },[]);
  const syncScroll = React.useCallback(() => {
    // The welcome screen starts at its greeting; first-time guidance may be
    // taller than a compact device chat. Normal replies follow the latest row.
    if(welcomeSuggestions)return;
    const scroller=scrollRef.current;
    if (!scroller) return;
    const overflow=scroller.scrollHeight-scroller.clientHeight;
    const distance=overflow-scroller.scrollTop;
    if (following.current || overflow<=2 || resumeOnBottom.current && distance<=2) followLatest();
    else setPaused(distance>2);
  },[followLatest,welcomeSuggestions]);
  React.useLayoutEffect(() => { syncScroll(); });
  React.useEffect(() => {
    const observer=typeof ResizeObserver==='function' ? new ResizeObserver(syncScroll) : null;
    if (contentRef.current) observer?.observe(contentRef.current);
    if (scrollRef.current) observer?.observe(scrollRef.current);
    return () => observer?.disconnect();
  },[syncScroll]);
  const pauseFollowing = () => {
    if(welcomeSuggestions)return;
    const scroller=scrollRef.current;
    if (!scroller || scroller.scrollHeight-scroller.clientHeight<=2) return;
    following.current=false;
    resumeOnBottom.current=false;
  };
  const onScroll = () => {
    // Layout, scroll anchoring and our own writes also emit scroll events.
    // Only an explicit upward input pauses following, never a changed offset.
    syncScroll();
  };
  const onTouchMove = event => {
    const current=event.touches[0]?.clientY;
    if (current != null && touchY.current != null && current>touchY.current+2) pauseFollowing();
    else if (current != null && touchY.current != null && current<touchY.current-2) resumeOnBottom.current=true;
    touchY.current=current ?? null;
  };
  const onKeyDown = event => {
    if (event.defaultPrevented || event.target.closest('input,textarea,select,[contenteditable="true"]')) return;
    if (['ArrowUp','PageUp','Home'].includes(event.key) || event.key===' ' && event.shiftKey) pauseFollowing();
    else if (['ArrowDown','PageDown','End',' '].includes(event.key)) resumeOnBottom.current=true;
  };
  return <div className="chat-panel" aria-busy={Boolean(busy)}>
    <div className="chat-panel__scroll" ref={scrollRef} tabIndex={0} aria-label="聊天记录" onScroll={onScroll}
      onWheel={event => {if (event.deltaY<0) pauseFollowing();else if (event.deltaY>0) resumeOnBottom.current=true;}}
      onTouchStart={event => {touchY.current=event.touches[0]?.clientY ?? null;}} onTouchMove={onTouchMove}
      onTouchEnd={() => {touchY.current=null;}} onTouchCancel={() => {touchY.current=null;}} onKeyDown={onKeyDown}>
      <div ref={contentRef} className="chat-panel__content">
      {beforeMessages}
      {messageContent || <ChatMessages entries={messages} agents={agents} defaultAgent={defaultAgent}
        training={training} onLocate={onLocate} busy={busy && !disabled} busyProgress={busyProgress}
        welcomeContent={welcomeSuggestions ? <ChatWelcomeSuggestions
          suggestions={suggestions} onSend={onSend} disabled={disabled || busy || stopping}/> : null}/>}
      <div style={{ height: 'var(--space-4)' }}/>
      </div>
    </div>
    <div className="chat-panel__footer" ref={footerRef}>
      {paused && <button type="button" className="chat-panel__latest" onClick={followLatest}>回到最新 ↓</button>}
      {suggestionsPlacement==='footer' && suggestions.length > 0 && <div className="chat-suggestions">
        {suggestions.map(text => <button type="button" key={text}
          disabled={disabled || busy} onClick={() => onSend(text)}>{text}</button>)}
      </div>}
      {children}
      <ChatInput onSend={onSend} onStop={onStop} stopping={stopping} canStopWaiting={canStop} busy={busy} disabled={disabled}
        clarification={clarification} placeholder={placeholder} focusKey={focusKey} avatar={inputAvatar}/>
    </div>
  </div>;
}
window.ChatPanel = ChatPanel;

function ChatWelcomeSuggestions({suggestions,onSend,disabled=false}) {
  return <section className="chat-welcome-suggestions" aria-label="你可以试试这么问">
    <p>你可以试试这么问：</p>
    <ul>{suggestions.map(text=><li key={text}><button type="button" disabled={disabled}
      onClick={()=>onSend(text)}><span>{text}</span><span className="chat-welcome-suggestions__arrow" aria-hidden="true">↗</span></button></li>)}</ul>
  </section>;
}

function ChatInput({ onSend, onStop, stopping, canStopWaiting, clarification, busy, disabled, placeholder, focusKey, avatar }) {
  const inputRef = React.useRef(null);
  React.useEffect(() => { if (focusKey) inputRef.current?.focus(); }, [focusKey]);
  const unavailable = disabled;
  const [input, setInput] = React.useState('');
  const [replyToQuestion,setReplyToQuestion] = React.useState(true);
  React.useEffect(() => {setReplyToQuestion(true);}, [clarification?.runId,clarification?.text]);
  const answering = Boolean(clarification?.runId) && replyToQuestion;
  const canStop = busy && typeof onStop === 'function';
  const actionable = canStop ? !stopping : Boolean(input.trim()) && !unavailable && !stopping;

  const handleSend = () => {
    const t = input.trim();
    if (!t || unavailable || stopping) return;
    setInput('');
    onSend(t,{resume:answering});
  };

  return (
    <>
    {clarification?.runId && !busy && <div className="chat-clarification">
      <span className="chat-clarification__question">{answering ? '正在回答' : '暂不回答'}：{clarification.text || '上一条追问'}</span>
      <div className="chat-clarification__choices" aria-label="发送方式">
        <button type="button" aria-pressed={replyToQuestion} disabled={stopping || unavailable}
          onClick={()=>setReplyToQuestion(true)}>回答追问</button>
        <button type="button" aria-pressed={!replyToQuestion} disabled={stopping || unavailable}
          onClick={()=>setReplyToQuestion(false)}>发起新要求</button>
      </div>
    </div>}
    <div className={`chat-input${avatar ? ' chat-input--companion' : ''}`} style={{
      flexShrink: 0, padding: 'var(--space-2) var(--page-gutter)',
      paddingBottom: 'calc(var(--space-2) + env(safe-area-inset-bottom, 0px))',
      background: 'transparent',
    }}>
      {avatar && <span className="chat-input__avatar">{avatar}</span>}
      <div className="chat-input__field" style={{
        display: 'flex', alignItems: 'center', gap: 'var(--space-2)',
        padding: 'var(--chat-field-padding, var(--space-2) var(--space-2) var(--space-2) var(--space-4))',
        background: 'var(--color-surface-1)',
        border: '1px solid var(--color-border)',
        borderRadius: 'var(--chat-field-radius, var(--radius-card))',
      }}>
        <textarea
          {...ssmInputAttributes.chat}
          ref={inputRef}
          rows={1}
          wrap="off"
          name="chat-message"
          aria-label="聊天消息"
          value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={e => {
            if (e.key !== 'Enter' || e.nativeEvent.isComposing || e.isComposing) return;
            e.preventDefault();
            handleSend();
          }}
          placeholder={busy && !disabled ? '输入新的要求…' : answering ? '回答上面的追问…'
            : clarification?.runId ? '输入新的要求…' : (placeholder || '告诉我想要什么…')}
          disabled={unavailable}
          style={{
            flex: 1, minWidth: 0, background: 'transparent', border: 'none',
            height: 'calc(var(--text-input) * var(--leading-caption))', padding: 0, resize: 'none', overflowY: 'hidden', lineHeight: 'var(--leading-caption)',
            color: unavailable ? 'var(--color-text-dim)' : 'var(--color-text)',
            fontSize: 'var(--text-input)', fontFamily: 'var(--font-sans)', outline: 'none',
            WebkitTapHighlightColor: 'transparent',
          }}
        />
        {!busy && canStopWaiting && onStop && <button type="button" className="icon-button"
          aria-label={stopping ? '正在停止' : '停止当前任务'} title="停止当前任务" disabled={stopping}
          onClick={onStop}><Icon name="x" size={16}/></button>}
        <button
          type="button"
          className="chat-input__send"
          aria-label={canStop ? stopping ? '正在停止' : '停止当前任务' : answering ? '发送回答' : '发送消息'}
          title={canStop ? stopping ? '正在停止…' : '停止当前任务' : answering ? '发送回答' : '发送消息'}
          onClick={canStop ? onStop : handleSend}
          disabled={!actionable}
          style={{
            width: 'var(--chat-send-size, var(--button-height))', height: 'var(--chat-send-size, var(--button-height))', borderRadius: 'var(--radius-btn)', flexShrink: 0,
            '--chat-send-bg': actionable ? (canStop ? 'var(--color-danger-dim)' : 'var(--color-brand-primary)') : 'var(--color-surface-2)',
            '--chat-send-color': actionable ? (canStop ? 'var(--color-danger)' : 'var(--color-brand-foreground)') : 'var(--color-text-dim)',
            border: 'none',
            cursor: actionable ? 'pointer' : 'default',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            transition: 'background var(--motion-fast) var(--ease-standard), color var(--motion-fast) var(--ease-standard)',
            WebkitTapHighlightColor: 'transparent',
          }}
        >
          {canStop ? <span aria-hidden="true" style={{width:12,height:12,borderRadius:2,background:'currentColor'}}/>
            : <Icon name="arrow" size={16} sw={2.2}/>}
        </button>
      </div>
    </div>
    </>
  );
}
