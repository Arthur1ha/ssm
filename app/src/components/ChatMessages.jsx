/* Shared conversation hierarchy: speech bubbles and expandable process records.
 * Domain-specific cards are supplied by the surrounding feed. */
function ChatMessages({ entries, agents = [], defaultAgent = 'cloud_orchestrator',
  training, onLocate, renderEntry, busy = false, busyProgress, welcomeContent }) {
  const getName = unitId => getAgentDisplayName(agents.find(agent => agent.unit_id === unitId) || unitId);
  const rows = [], groups = new Map();
  entries.forEach((entry,index) => {
    if (entry.type !== 'process') { rows.push({entry,index}); return; }
    if (!processHasContent(entry)) return;
    const key = entry.requestId ? `request:${entry.requestId}` : processGroupKey(entry) || entry.eventId || `record:${index}`;
    let group = groups.get(key);
    if (!group) { group = {type:'process_group',requestId:entry.requestId,key,items:[]};
      groups.set(key,group); rows.push({entry:group,index}); }
    group.items.push(entry);
  });
  const latestRequest = [...entries].reverse().find(entry => entry.type === 'user');
  const pendingGroup = busy && latestRequest?.requestId != null
    ? rows.find(row => row.entry.type === 'process_group' && row.entry.requestId === latestRequest.requestId)?.entry : null;

  return <div className="chat-messages" style={{ padding: '0 var(--page-gutter)' }}>
      {!entries.some(entry=>entry.id==='welcome') && welcomeContent}
      {rows.map(({ entry: e, index: i }) => {
        if (e.type === 'rule') return <div key={e.id} className="chat-rule-message" style={{maxWidth:340,marginBottom:'var(--space-3)'}}>
          <TrainingPreview proposal={e.proposal} error={training?.proposalErrors?.[e.proposal.proposal_id]}
            catalog={training?.catalogs?.[e.proposal.unit_id] || training?.catalog}
            records={[...(training?.records || []),...(training?.allRecords || [])].filter(record=>record.unit_id===e.proposal.unit_id)}
            onConfirm={training?.confirm} onCancel={training?.cancel} onLocate={onLocate}/>
        </div>;
        if (e.type === 'process_group') {
          const finished = entries.some(item => item.requestId === e.requestId && item.type === 'ai' && item.final);
          return <RunProcess key={`process-${e.key}`} events={e.items} agents={agents} getName={getName}
            finished={finished} pending={e === pendingGroup} busyProgress={e === pendingGroup ? busyProgress : undefined}/>;
        }
        if (e.type === 'user') {
          return (
            <div key={e.id || e.eventId || `${e.type}-${i}`} style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 'var(--space-2)' }}>
              <div style={{ maxWidth: 'min(78%, 960px)', display: 'flex', flexDirection: 'column',
                alignItems: 'flex-end', gap: 'var(--space-1)' }}>
                <div style={{ fontSize: 'var(--text-caption)', paddingRight: 'var(--space-1)', color: 'var(--color-text-muted)' }}>你</div>
                <div style={{
                  padding: 'var(--space-3) var(--space-4)', fontSize: 'var(--text-body)', lineHeight: 'var(--leading-body)', overflowWrap: 'anywhere',
                  borderRadius: 'var(--radius-card)',
                  background: 'var(--color-accent-dim)', color: 'var(--color-text)',
                }}>{e.text}</div>
              </div>
            </div>
          );
        }
        if (e.type === 'system' || e.isError) return <p key={e.id || e.eventId || `status-${i}`} className="chat-system-status" role="status">{processErrorText(e.text)}</p>;
        if (e.type === 'ai' || e.type === 'peer_message') {
          const agent = e.sender || e.agent || defaultAgent;
          const prior = rows.slice(0,rows.findIndex(row => row.entry === e)).reverse().find(row => row.entry.type !== 'process_group')?.entry;
          const showName = !prior || !['ai','peer_message'].includes(prior.type) || (prior.sender || prior.agent || defaultAgent) !== agent;
          return <React.Fragment key={e.id || e.eventId || `${e.type}-${i}`}>
            <AgentSpeech showName={showName} agent={agent} name={getName(agent)}
              target={e.type === 'peer_message' && e.target ? getName(e.target) : ''} text={e.text}/>
            {e.id==='welcome' && welcomeContent}
          </React.Fragment>;
        }
        return renderEntry?.(e) || null;
      })}
      {busy && !pendingGroup && <div className="chat-messages__waiting"><ProcessWaiting
        label={processPendingLabel(busyProgress)} since={busyProgress?.ts}/></div>}
      {training?.error && <p className="chat-system-status" role="status">{processErrorText(training.error)}</p>}
    </div>;
}
window.ChatMessages = ChatMessages;
