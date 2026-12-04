// 当前账号的记忆，退出面板即丢弃网页内副本。
async function openMemory() {
  const modal = sheet(`<div class="schedule-head"><h2 id="memoryTitle">个人记忆</h2><button type="button" aria-label="关闭个人记忆" data-close>${ICON.close}</button></div>
    <div class="memory-state" role="status" aria-live="polite">正在读取…</div>
    <div class="memory-body" hidden>
      <div class="memory-setting"><label for="memorySwitch">在对话中使用记忆</label>
        <input id="memorySwitch" type="checkbox" role="switch"></div>
      <p>开启后会从后续对话整理记忆，并向当前助手提供相关条目。关闭后仍可在这里管理。</p>
      <details class="memory-import"><summary>从以前的对话整理</summary>
        <form><label for="memorySession">来源对话</label><div class="memory-choose"><select id="memorySession"></select>
        <button type="submit">整理</button></div></form></details>
      <label for="memoryQuery">已保存的记忆</label><input id="memoryQuery" type="search" placeholder="搜索内容或来源对话">
      <div class="memory-items"></div>
    </div>`);
  modal.classList.add('schedule-dialog', 'memory-dialog');
  const box = modal.querySelector('.box');
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  box.setAttribute('aria-labelledby', 'memoryTitle');
  const get = selector => box.querySelector(selector);
  const state = get('.memory-state'), body = get('.memory-body'), toggle = get('#memorySwitch');
  const query = get('#memoryQuery'), select = get('#memorySession'), list = get('.memory-items');
  const kinds = {preference: '喜好', fact: '个人信息', episode: '共同经历', project: '项目约定'};
  let data, sources, limit = 30, editing = null, confirming = null, busy = false;

  function close() { modal.remove(); $('#moreBtn').focus(); }
  get('[data-close]').onclick = close;
  modal.onclick = e => { if (e.target === modal) close(); };
  modal.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    if (e.key !== 'Tab') return;
    const live = [...box.querySelectorAll('button, input, select, summary, textarea')].filter(x => !x.disabled && x.getClientRects().length);
    if (e.shiftKey && document.activeElement === live[0]) { e.preventDefault(); live.at(-1)?.focus(); }
    if (!e.shiftKey && document.activeElement === live.at(-1)) { e.preventDefault(); live[0]?.focus(); }
  });
  get('[data-close]').focus();

  function status(message = '', error = false) {
    state.textContent = message;
    state.hidden = !message;
    state.classList.toggle('bad', error);
  }
  function draw() {
    const needle = query.value.trim().toLocaleLowerCase();
    const matches = data.items.filter(x => [x.text, x.answer || '', kinds[x.kind], sources.get(x.num), x.num].join(' ').toLocaleLowerCase().includes(needle));
    list.innerHTML = matches.slice(0, limit).map(item => {
      const id = Number(item.id), num = Number(item.num);
      const name = sources.has(num) ? `<button type="button" data-source="${num}">对话 #${num} · ${esc(sources.get(num))}</button>` : '来源对话已不可用';
      const meta = [`记忆 #${id}`, kinds[item.kind], item.status === 'past' ? '曾经' : '', item.edited ? '已修正' : '',
        item.stamp ? new Date(item.stamp * 1000).toLocaleDateString('zh-CN') : ''].filter(Boolean).join(' · ');
      return `<article data-memory="${id}"><div class="memory-meta">${esc(meta)}</div>
        ${editing === id
          ? `<label for="memoryEdit">修正内容</label><textarea id="memoryEdit" maxlength="600" rows="3">${esc(item.text)}</textarea>
              <div class="memory-buttons"><button type="button" data-save>保存</button><button type="button" data-cancel>取消</button></div>`
          : `<div class="memory-text">${esc(item.text)}</div>
             ${item.answer ? `<details class="memory-answer"><summary>助手当时的回复</summary><p>${esc(item.answer)}</p></details>` : ''}
             <div class="memory-source">${name}</div>${confirming === id
               ? '<div class="memory-forget">忘记后，远窗会停止引用这条记忆，原对话仍保留。</div><div class="memory-buttons"><button type="button" class="del" data-forget>确认忘记</button><button type="button" data-cancel>取消</button></div>'
               : '<div class="memory-buttons"><button type="button" data-edit>修正</button><button type="button" data-confirm>忘记</button></div>'}`}</article>`;
    }).join('');
    if (!matches.length) list.textContent = query.value ? '没有找到匹配的记忆。' : '还没有已保存的记忆。';
    if (matches.length > limit) list.insertAdjacentHTML('beforeend', '<button type="button" class="memory-more" data-more>显示更多</button>');
  }
  function importState() {
    select.disabled = !data.enabled;
    get('form button').disabled = !data.enabled || !select.value;
  }
  async function refresh() {
    const next = await api('memory');
    if (!next.ok) throw new Error(next.error || '读取记忆失败');
    data = next;
    sources = new Map(data.sessions.map(s => [s.num, s.name]));
    const picked = select.value;
    select.replaceChildren(new Option('选择一个对话', ''));
    for (const s of data.sessions) select.add(new Option(`#${s.num} · ${s.name}`, s.num));
    select.value = picked;
    toggle.checked = data.enabled;
    body.hidden = false;
    importState();
    draw();
  }
  async function mutate(payload, message) {
    if (busy) return;
    busy = true;
    body.inert = true;
    status(payload.action === 'import' ? '正在整理所选对话…' : '正在保存…');
    try {
      const result = await api('memory', payload);
      if (!result.ok) throw new Error(result.error || '保存失败，请重试');
      editing = confirming = null;
      await refresh();
      status(typeof message === 'function' ? message(result) : message);
    } catch (error) {
      toggle.checked = data.enabled;
      status(error.message === 'offline' ? '连接中断，请重试' : error.message, true);
    } finally { busy = false; body.inert = false; }
  }
  toggle.onchange = () => mutate({action: 'toggle', enabled: toggle.checked}, toggle.checked ? '已开启个人记忆' : '已关闭个人记忆');
  select.onchange = importState;
  get('form').onsubmit = e => {
    e.preventDefault();
    if (select.value) mutate({action: 'import', num: Number(select.value)}, r => `整理完成，新增 ${r.count} 条记忆。`);
  };
  query.oninput = () => { editing = confirming = null; limit = 30; draw(); };
  list.onclick = e => {
    const b = e.target.closest('button');
    if (!b || busy) return;
    if (b.hasAttribute('data-more')) { limit += 30; draw(); return; }
    if (b.dataset.source) { modal.remove(); openSession(Number(b.dataset.source)); return; }
    const id = Number(b.closest('article').dataset.memory);
    if (b.hasAttribute('data-save')) {
      const text = get('#memoryEdit').value.trim();
      if (!text) { status('请输入修正后的内容', true); return; }
      return mutate({action: 'edit', id, text}, '已保存修正');
    }
    if (b.hasAttribute('data-forget')) return mutate({action: 'forget', id}, '已忘记这条记忆');
    editing = b.hasAttribute('data-edit') ? id : null;
    confirming = b.hasAttribute('data-confirm') ? id : null;
    draw();
    if (editing) get('#memoryEdit').focus();
    else if (confirming) get('[data-forget]').focus();
  };
  try { await refresh(); status(); }
  catch { status('个人记忆暂时读不到，请关闭后重试。', true); }
}
