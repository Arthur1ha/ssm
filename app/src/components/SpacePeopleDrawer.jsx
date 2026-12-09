/* SpacePeopleDrawer — shared people library for the current space. */
async function encodePersonPhoto(file) {
  // 当前 nginx 未配置上传体积，使用小于默认 1 MiB 的请求体，原图大小不设门槛。
  const uploadBase64Budget = 900_000;
  const url = URL.createObjectURL(file);
  const image = new Image();
  try {
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('照片读取超时，请重试')), 30000);
      image.onload = () => { clearTimeout(timer); resolve(); };
      image.onerror = () => { clearTimeout(timer); reject(new Error('照片无法读取，请换一张照片')); };
      image.src = url;
    });
    const scale = Math.min(1, 4000 / Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
    let blob;
    for (;;) {
      blob = await new Promise((resolve, reject) => canvas.toBlob(
        value => value ? resolve(value) : reject(new Error('照片处理失败，请重试')), 'image/jpeg', 0.85));
      if (Math.ceil(blob.size / 3) * 4 <= uploadBase64Budget) break;
      if (Math.min(canvas.width, canvas.height) <= 64) throw new Error('照片无法处理，请换一张照片');
      const width = Math.max(64, Math.floor(canvas.width * 0.8));
      const height = Math.max(64, Math.floor(canvas.height * 0.8));
      const resized = document.createElement('canvas');
      resized.width = width; resized.height = height;
      resized.getContext('2d').drawImage(canvas, 0, 0, width, height);
      canvas.width = width; canvas.height = height;
      canvas.getContext('2d').drawImage(resized, 0, 0);
    }
    return await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(',')[1]);
      reader.onerror = () => reject(new Error('照片读取失败'));
      reader.readAsDataURL(blob);
    });
  } finally { URL.revokeObjectURL(url); }
}

async function peopleRequest(path, options, timeoutMs = 30000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try { return await apiClient.request(path, { ...options, signal: controller.signal }); }
  catch (error) {
    if (controller.signal.aborted) {
      const timeout = new Error('请求超时，请刷新人员库核对结果');
      timeout.code = 'request_timeout';
      throw timeout;
    }
    if (error?.status === 502) throw new Error('照片暂时无法处理，请稍后重试');
    throw error;
  } finally { clearTimeout(timer); }
}

function SpacePeopleDrawer({ open, onClose, embedded = false, onDirtyChange, onBusyChange }) {
  const { useCallback, useEffect, useId, useRef, useState } = React;
  const id = useId();
  const [people, setPeople] = useState(null);
  const [name, setName] = useState('');
  const [role, setRole] = useState('owner');
  const [photo, setPhoto] = useState(null);
  const [preview, setPreview] = useState('');
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [phase, setPhase] = useState('');
  const [message, setMessage] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [deleting, setDeleting] = useState(null);
  const [uncertain, setUncertain] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const requested = useRef(false), reading = useRef(false), writing = useRef(false);
  const dirtyCallback = useRef(onDirtyChange), busyCallback = useRef(onBusyChange);
  dirtyCallback.current = onDirtyChange; busyCallback.current = onBusyChange;
  const formRef = useRef(null), addRef = useRef(null);
  const dirty = Boolean(name || photo || role !== 'owner');

  useEffect(() => { dirtyCallback.current?.(dirty); }, [dirty]);
  useEffect(() => { busyCallback.current?.(busy || loading); }, [busy, loading]);
  useEffect(() => () => { dirtyCallback.current?.(false); busyCallback.current?.(false); }, []);
  useEffect(() => {
    if (!photo) { setPreview(''); return undefined; }
    const url = URL.createObjectURL(photo);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [photo]);

  const loadPeople = useCallback(async () => {
    if (reading.current) return;
    reading.current = true; setLoading(true); setLoadError('');
    try {
      const next = await peopleRequest('/api/people');
      setPeople(next); setReviewed(true);
    } catch (error) { setLoadError(apiErrorText(error, '人员库加载失败')); }
    finally { reading.current = false; setLoading(false); }
  }, []);

  useEffect(() => {
    if (open && !requested.current) { requested.current = true; void loadPeople(); }
  }, [open, loadPeople]);
  useEffect(() => {
    if (!open || embedded) return undefined;
    const closeOnEscape = event => {
      if (event.key === 'Escape' && !document.querySelector('dialog[open]') && !writing.current && !reading.current) onClose?.();
    };
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, [open, embedded, onClose]);

  const resultUnknown = error => error?.code === 'request_timeout' || !error?.status || error.status >= 500;
  const createPerson = async event => {
    event.preventDefault();
    const cleanName = name.trim();
    if (!cleanName || !photo || writing.current || reading.current || uncertain || people === null) return;
    writing.current = true; setBusy(true); setPhase('处理照片中…'); setMessage(null);
    let sent = false;
    try {
      const image = await encodePersonPhoto(photo);
      setPhase('正在登记…'); sent = true;
      const person = await peopleRequest('/api/people', { method: 'POST', body: { name: cleanName, role, image } }, 60000);
      setPeople(rows => [...(rows || []).filter(row => row.person_id !== person.person_id), person]);
      setName(''); setRole('owner'); setPhoto(null); formRef.current?.reset(); setAdding(false);
      setMessage({ key: 'create', tone: 'ok', text: `已添加「${cleanName}」` });
      await loadPeople();
      requestAnimationFrame(() => addRef.current?.focus());
    } catch (error) {
      const unknown = sent && resultUnknown(error);
      if (unknown) { setUncertain(true); setReviewed(false); }
      setMessage({ key: 'create', tone: 'error', text: unknown
        ? '登记结果尚未确认。请刷新人员库核对，确认没有登记后再提交。'
        : apiErrorText(error, '人员添加失败，输入已保留') });
    } finally { writing.current = false; setBusy(false); setPhase(''); }
  };

  const deletePerson = async () => {
    if (!deleting || writing.current || reading.current) return;
    const person = deleting;
    writing.current = true; setBusy(true); setMessage(null);
    try {
      await peopleRequest(`/api/people/${encodeURIComponent(person.person_id)}`, { method: 'DELETE' });
      setPeople(rows => (rows || []).filter(row => row.person_id !== person.person_id));
      setDeleting(null);
      setMessage({ key: 'delete', tone: 'ok', text: `已删除「${person.name}」` });
      await loadPeople();
    } catch (error) {
      if (resultUnknown(error)) {
        setDeleting(null);
        setMessage({ key: 'delete', tone: 'error', text: '删除结果尚未确认，请刷新人员库核对后再操作。' });
        setLoadError('删除结果待核对');
      } else { throw new Error(apiErrorText(error, '人员删除失败，请重试')); }
    } finally { writing.current = false; setBusy(false); }
  };

  const roleLabel = value => ({ owner: '主人', family: '家人', friend: '朋友', stranger: '陌生人', known: '熟人' }[value] || value || '未知');
  const content = <div className="space-people-content" aria-busy={busy || loading}>
    <section className="people-directory" aria-labelledby={`${id}-directory`}>
      <div className="space-people-content__heading">
        <div><h2 id={`${id}-directory`}>人员库</h2>{people !== null && <span>{people.length} 人</span>}</div>
        <div className="space-people-content__actions">
          <button type="button" className={`btn space-settings-refresh ${loading ? 'is-refreshing' : ''}`} onClick={() => loadPeople()}
            disabled={busy || loading} aria-label={loading ? '正在刷新人员库' : '刷新人员库'}><Icon name="refresh" size={18}/>{loading ? '刷新中…' : '刷新'}</button>
          <button ref={addRef} type="button" className="btn btn--accent" onClick={() => { setAdding(true); requestAnimationFrame(() => formRef.current?.querySelector('input')?.focus()); }}
            disabled={busy || loading || people === null} hidden={adding}>添加人员</button>
        </div>
      </div>
      {loadError && <div className="space-people-content__notice"><p className="action-feedback action-feedback--error" role="alert">{loadError}</p>
        <button type="button" className="btn" onClick={() => loadPeople()} disabled={busy || loading}>{loading ? '读取中…' : '重新读取人员库'}</button></div>}
      <div className="people-list people-list--grouped">
        {people?.map(person => <article className="person-row" key={person.person_id}>
          <div className="person-row__avatar" aria-hidden="true">{(person.name || '?').slice(0, 1)}</div>
          <div className="person-row__identity"><strong>{person.name}</strong><span className="person-row__relationship">{roleLabel(person.role)}</span></div>
          <span className="person-row__photos">{person.face_count || 0} 张照片</span>
          <button type="button" className="icon-button person-row__remove" title={`删除${person.name}`} aria-label={`删除${person.name}`}
            disabled={busy || loading || Boolean(loadError)} onClick={() => setDeleting(person)}><Icon name="trash" size={17}/></button>
        </article>)}
        {people === null && !loadError && <p className="asset-empty" role="status">正在读取人员库…</p>}
        {people?.length === 0 && !loadError && <p className="asset-empty">还没有登记人员，添加后设备可以识别熟悉的人。</p>}
      </div>
      {message && <p className={`action-feedback action-feedback--${message.tone}`} role={message.tone === 'error' ? 'alert' : 'status'}>{message.text}</p>}
    </section>
    <details className="space-people-content__help"><summary>登记说明</summary><p>用于设备识别，不授予空间访问权限。</p></details>
    <section className="people-add" aria-labelledby={`${id}-add`} hidden={!adding}>
      <div className="space-people-content__heading"><h3 id={`${id}-add`}>添加人员</h3>
        <button type="button" className="btn" onClick={() => { setAdding(false); addRef.current?.focus(); }} disabled={busy}>收起</button>
      </div>
      <form ref={formRef} {...ssmInputAttributes.form} className="person-enrol" onSubmit={createPerson} aria-busy={busy && Boolean(phase)}>
        <div className="person-enrol__field"><label htmlFor="person-name">名字</label>
          <input id="person-name" type="text" {...ssmInputAttributes.text} value={name} disabled={busy}
            onChange={event => setName(event.target.value)} maxLength="48" required/>
        </div>
        <div className="person-enrol__field"><label htmlFor="person-relationship">关系</label>
          <select id="person-relationship" value={role} onChange={event => setRole(event.target.value)} disabled={busy}>
            <option value="owner">主人</option><option value="family">家人</option><option value="friend">朋友</option><option value="stranger">陌生人</option>
          </select>
        </div>
        <div className="person-enrol__field person-enrol__field--photo"><label htmlFor="person-photo">识别照片</label>
          {preview && <div className="space-person-preview"><img src={preview} alt="本次选择的识别照片预览"/></div>}
          <label className={`person-enrol__photo ${busy ? 'is-disabled' : ''}`}>
            <Icon name="user" size={18}/><span>{photo ? photo.name : '选择照片'}</span>
            <input id="person-photo" type="file" accept="image/jpeg,image/png,image/webp" required disabled={busy}
              onChange={event => setPhoto(event.target.files?.[0] || null)}/>
          </label>
          <small className="space-people-content__hint">选择清晰的单人正面照片。</small>
        </div>
        {uncertain && <div className="space-people-content__notice">
          <p className="action-feedback" role="status">请先刷新列表核对本次登记结果，再决定是否继续提交。</p>
          <button type="button" className="btn" disabled={!reviewed || busy || loading || Boolean(loadError)} onClick={() => {
            setUncertain(false); setMessage(null);
          }}>已确认未登记，继续填写</button>
        </div>}
        <button type="submit" className="btn btn--accent" disabled={busy || loading || !name.trim() || !photo || uncertain || people === null}>
          {busy && phase ? phase : '添加人员'}
        </button>
      </form>
    </section>
    {deleting && <ConfirmationDialog title={`删除「${deleting.name}」？`} confirmLabel="删除人员" danger busy={busy}
      onCancel={() => setDeleting(null)} onConfirm={deletePerson}/>}
  </div>;

  if (embedded) return content;
  return <>
    <div className={`drawer-mask ${open ? 'is-open' : ''}`} onClick={() => { if (!busy && !loading) onClose?.(); }}/>
    <aside className={`management-dialog space-drawer space-people-drawer ${open ? 'is-open' : ''}`} aria-hidden={!open} inert={open ? undefined : ''}
      style={{ visibility: open ? 'visible' : 'hidden' }} role="dialog" aria-modal="true" aria-labelledby={`${id}-title`}>
      <header className="space-drawer__header"><h2 id={`${id}-title`}>空间人员库</h2>
        <button type="button" className="icon-button space-drawer__close" onClick={onClose} disabled={busy || loading} aria-label="关闭人员库"><Icon name="x" size={16}/></button>
      </header>
      <div className="space-drawer__body">{content}</div>
    </aside>
  </>;
}

window.SpacePeopleDrawer = SpacePeopleDrawer;
