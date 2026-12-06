function composerHTML(ph) {
  return `<div class="dock"><div style="text-align:center"><button class="jump" id="jump">${ICON.down}最新</button></div><div class="quick" id="quick" hidden></div><div class="composer"><div class="relay" id="relay" hidden></div><div class="hint" id="hint" hidden></div><div class="cwarn" id="warn" hidden></div><div class="thumbs" id="thumbs" hidden></div>
    <textarea id="ta" rows="1" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="${esc(ph)}"></textarea>
    <div class="row"><button class="icon-btn phone-list" id="phoneList" title="返回对话列表" aria-label="返回对话列表">${ICON.back}</button><label class="icon-btn" title="图片或文件" aria-label="添加图片或文件">${ICON.clip}<input type="file" multiple id="file" hidden></label>
    <button class="icon-btn phone-keyboard" id="phoneKeyboard" title="收起键盘" aria-label="收起键盘"><svg viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="12" rx="2"/><path d="M7 7h1m3 0h1m3 0h1M7 11h10m-8 8 3 3 3-3"/></svg></button><span class="gap"></span><span class="mpw" id="mpw"></span><button class="send" id="send" disabled title="发送">${ICON.up}</button></div></div></div>`;
}

// 选模型和思考深度：和 Claude 一样放在输入框里、发送键左边。新对话多一个“自动”：按管理 · 设置里的分工表挑（定方案、开发、简单任务各交给谁）
let modelOpts = [['opus', 'Claude Opus'], ['sonnet', 'Claude Sonnet'], ['haiku', 'Claude Haiku'], ['fable', 'Claude Fable 5.2'], ['gpt', 'GPT']];
const EFFORT_OPTS = [['low', '低'], ['medium', '中'], ['high', '高'], ['xhigh', '很高'], ['max', '最高']];
let mpOpen = false, mpRedraw = null;
// 模型按钮只写型号和深度（“Opus 5.5 · 高”）；菜单按 Claude / GPT 分组，哪家额度快用完了就在组名旁标出来。
// 新对话：自动 + 两家都能选。对话里：只能在同一家里换（Claude 开的不能换 GPT，反之亦然），换了从下一句起生效。
function renderModel(st, onPick, isNew) {
  const el = $('#mpw'); if (!el) return;
  if ([st.model, st.engine_model, st.label].some(v => /luna/i.test(v || ''))) {
    st.model = 'gpt';
    delete st.engine_model;
    delete st.label;
  }
  mpRedraw = () => renderModel(st, onPick, isNew);
  const opt = k => (modelOpts.find(m => m[0] === k) || [, ''])[1];
  const label = k => k === 'auto' ? '自动' : (k === st.model && st.label ? st.label : opt(k) || k || '默认').replace(/^Claude /, '');
  const hot = ls => { const h = ls.filter(l => l.pct >= 80).sort((a, b) => b.pct - a.pct)[0]; return h ? `<span class="mh">${esc(h.name)}已用 ${h.pct}%</span>` : ''; };
  const fableUse = ls => { const l = ls.find(x => x.name === '本周 Fable'); return l && l.pct != null ? `<span class="mh${l.pct >= 80 ? '' : ' cool'}">本周已用 ${l.pct}%</span>` : ''; };
  const ok = '<svg class="ok" viewBox="0 0 24 24"><path d="m5 12 5 5 9-10" stroke="currentColor" fill="none" stroke-width="2.2"/></svg>';
  const row = k => `<button class="mo ${k === st.model ? 'on' : ''}" data-m="${esc(k)}"><span class="tx"><b>${esc(k === 'auto' ? '自动 · 按分工表' : label(k))}${k === 'fable' ? fableUse(limits) : ''}</b></span>${ok}</button>`;
  // 别家助手（走 ACP 的 Kimi 等）：每家一组、一行；开对话时选，对话里不换
  const alt = modelOpts.map(m => m[0]).filter(k => !['opus', 'sonnet', 'haiku', 'fable', 'gpt'].includes(k));
  const altRows = ks => ks.length ? `<div class="lb">其他助手</div>${ks.map(row).join('')}` : '';
  const claude = modelOpts.map(m => m[0]).filter(k => !['gpt'].includes(k) && !alt.includes(k));
  if (!isNew && st.model && st.model !== 'gpt' && !alt.includes(st.model) && !claude.includes(st.model)) claude.push(st.model);
  const gptChat = !isNew && st.model === 'gpt', altChat = !isNew && alt.includes(st.model);
  const list = isNew ? (me.role === 'admin' ? row('auto') : '') + `<div class="lb">Claude${hot(modelLimits(limits, 'opus'))}</div>${claude.map(row).join('')}${modelOpts.some(m => m[0] === 'gpt') ? `<div class="lb">GPT${hot(limitsGpt)}</div>${row('gpt')}` : ''}` + altRows(alt)
    : gptChat ? `<div class="lb">GPT${hot(limitsGpt)}</div>${row('gpt')}`
    : altChat ? altRows([st.model])
    : `<div class="lb">Claude${hot(modelLimits(limits, 'opus'))}</div>${claude.map(row).join('')}`;
  const ename = (EFFORT_OPTS.find(e => e[0] === st.effort) || [, st.effort === '' ? '默认' : '中'])[1];
  // 新对话“自动”又没动深度：模型和深度都照分工表，按钮上只写“自动”
  const head = st.model === 'auto' && !st.effort ? '自动' : `${label(st.model)} · ${ename}`;
  el.innerHTML = `<button class="mp ${mpOpen ? 'open' : ''}" id="mp" title="模型和思考深度">${esc(head)}${ICON.chev}</button>`
    + (mpOpen ? `<div class="mmenu">${list}<div class="lb">思考深度</div><div class="seg">${EFFORT_OPTS.map(([k, t]) => `<button class="${k === st.effort ? 'on' : ''}" data-e="${k}">${t}</button>`).join('')}</div></div>` : '');
  fitModelMenu(el.querySelector('.mmenu'));
  $('#mp').onclick = e => { e.stopPropagation(); mpOpen = !mpOpen; renderModel(st, onPick, isNew); };
  el.querySelectorAll('[data-m],[data-e]').forEach(b => b.onclick = e => {
    e.stopPropagation();
    if (b.dataset.m) { st.model = b.dataset.m; delete st.label; mpOpen = false; } else st.effort = b.dataset.e;
    onPick(st); renderModel(st, onPick, isNew);
  });
}
// 以顶栏下沿和可见视口为边界。空间不足时由菜单内部滚动。
function fitModelMenu(m) {
  if (!m) return;
  const vv = window.visualViewport;
  const viewportTop = vv?.offsetTop ?? 0;
  const headerBottom = m.closest('.main')?.querySelector('.head')?.getBoundingClientRect().bottom ?? 0;
  const top = Math.max(viewportTop, headerBottom) + 8;
  const bottom = viewportTop + (vv?.height ?? innerHeight) - 8;
  if (getComputedStyle(m).position === 'fixed') {
    m.style.bottom = '';
    const preferredBottom = m.getBoundingClientRect().bottom;
    const menuBottom = Math.min(preferredBottom, bottom);
    if (preferredBottom > bottom) {
      m.style.bottom = `${parseFloat(getComputedStyle(m).bottom) + preferredBottom - bottom}px`;
    }
    m.style.maxHeight = `${Math.max(0, menuBottom - top)}px`;
    return;
  }
  const anchor = m.parentElement.getBoundingClientRect();
  const above = anchor.top - 12 - top;
  const below = bottom - anchor.bottom - 10;
  const down = below >= m.scrollHeight || below > above;
  Object.assign(m.style, down ? {top: 'calc(100% + 10px)', bottom: 'auto'} : {top: 'auto', bottom: 'calc(100% + 12px)'});
  m.style.maxHeight = `${Math.max(0, down ? below : above)}px`;
}
const refitOpenModelMenu = () => requestAnimationFrame(() => fitModelMenu($('#mpw .mmenu')));
window.addEventListener('resize', refitOpenModelMenu);
window.visualViewport?.addEventListener('resize', refitOpenModelMenu);
window.visualViewport?.addEventListener('scroll', refitOpenModelMenu);
document.addEventListener('click', e => { if (mpOpen && !e.target.closest('.mpw')) { mpOpen = false; mpRedraw && mpRedraw(); } });

function headStatus() {
  const s = sessions.find(x => x.num === sel), el = $('#hst');
  if (!s || !el) return;
  const box = $('#workStatus');
  const active = ['running', 'queued', 'awaiting', 'paused', 'error'].includes(s.status);
  el.className = s.status;
  el.textContent = s.cwd.split('/').filter(Boolean).pop() || s.cwd;
  if (!box) return;
  box.hidden = !active;
  if (!active) { box.replaceChildren(); delete box.dataset.key; return; }
  const plan = s.plan || [], label = rowState(s);
  const key = JSON.stringify([s.status, s.started, label, plan]);
  if (box.dataset.key === key) return;
  const wasOpen = !!box.querySelector('details[open]');
  const hadFocus = box.contains(document.activeElement);
  box.dataset.key = key;
  const line = `<span class="work-label">${esc(label)}</span>${elapsedLabel(s)}`;
  const meter = s.status === 'running' ? `<div class="pbar ${plan.length ? '' : 'pbar-activity'}" aria-hidden="true">${plan.length ? plan.map(step => `<i class="${esc(step.status)}"></i>`).join('') : '<i class="doing"></i>'}</div>` : '';
  box.innerHTML = '<span class="work-reconnect" role="status">正在重连…</span>' + (plan.length
    ? `<details ${wasOpen ? 'open' : ''}><summary>${line}${ICON.chev}</summary>${planHTML(plan)}</details>`
    : `<div class="work-line">${line}</div>`) + meter;
  box.querySelector('.plan')?.removeAttribute('data-p');
  if (hadFocus) box.querySelector('summary')?.focus({preventScroll: true});
}

