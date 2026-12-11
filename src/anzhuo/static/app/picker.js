function composerHTML(ph) {
  return `<div class="dock"><div class="jump-wrap"><button class="jump" id="jump" title="回到底部" aria-label="回到底部">${ICON.down}</button></div><div class="quick" id="quick" hidden></div><div class="composer"><div class="relay" id="relay" hidden></div><div class="hint" id="hint" hidden></div><div class="cwarn" id="warn" hidden></div><div class="thumbs" id="thumbs" hidden></div>
    <div class="composer-bar"><button class="icon-btn phone-list" id="phoneList" hidden title="返回对话列表" aria-label="返回对话列表">${ICON.back}</button><label class="icon-btn attach-btn" title="图片或文件" aria-label="添加图片或文件">${ICON.plus}<input type="file" multiple id="file" hidden></label><textarea id="ta" rows="1" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="${esc(ph)}"></textarea><button class="icon-btn phone-keyboard" id="phoneKeyboard" title="收起键盘" aria-label="收起键盘"><svg viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="12" rx="2"/><path d="M7 7h1m3 0h1m3 0h1M7 11h10m-8 8 3 3 3-3"/></svg></button><button class="send" id="send" disabled title="发送">${ICON.up}</button></div></div></div>`;
}

// 选模型和思考深度：清透玻璃浮岛 + 滑动镜面胶囊 + 远窗光轨深度尺。
// 新对话：顶部“自动”主角卡 + 各引擎分组；已有对话：只显示当前引擎分组 + 思考深度光轨。
let modelOpts = [['gpt', 'GPT'], ['gemini', 'Gemini']];
const EFFORT_OPTS = [['low', '低'], ['medium', '中'], ['high', '高'], ['xhigh', '很高'], ['max', '最高']];
let mpOpen = false, mpRedraw = null;
const MP_SPARK = '<svg viewBox="0 0 24 24"><path d="M12 3l1.7 4.9L18.6 9.6l-4.9 1.7L12 16.2l-1.7-4.9-4.9-1.7 4.9-1.7z"/><path d="M18.8 15.2l.7 2 2 .7-2 .7-.7 2-.7-2-2-.7 2-.7z"/></svg>';
const MP_CHECK = '<svg class="ok" viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5" stroke="currentColor" fill="none" stroke-width="2.2"/></svg>';

function renderModel(st, onPick, isNew) {
  const el = $('#mpw'); if (!el) return;
  if (!isNew && st.readonly) {
    mpOpen = false;
    el.innerHTML = `<span class="mp" style="opacity:.65;cursor:default" title="本机已卸载 Claude，历史对话只读">只读 · Claude</span>`;
    return;
  }
  if ([st.model, st.engine_model, st.label].some(v => /luna/i.test(v || ''))) {
    st.model = 'gpt';
    delete st.engine_model;
    delete st.label;
  }
  mpRedraw = () => renderModel(st, onPick, isNew);
  const opt = k => (modelOpts.find(m => m[0] === k) || [, ''])[1];
  const findModel = (list, id, fallback) => (list.find(m => m[0] === id) || [, fallback])[1];
  const label = k => k === 'auto' ? '自动'
    : k === 'gpt' && st.engine_model && codexModels.length ? findModel(codexModels, st.engine_model, 'GPT')
    : k === 'gemini' && st.engine_model && geminiModels.length ? findModel(geminiModels, st.engine_model, 'Gemini')
    : (k === st.model && st.label ? st.label : opt(k) || k || '默认').replace(/^Claude /, '');
  const hot = ls => { const h = ls.filter(l => l.pct >= 80).sort((a, b) => b.pct - a.pct)[0]; return h ? `<span class="mh">${esc(h.name)}已用 ${h.pct}%</span>` : ''; };
  const fableL = limits.find(x => x.name === '本周 Fable');
  const fableTag = fableL && fableL.pct != null ? `<span class="mh${fableL.pct >= 80 ? '' : ' cool'}">Fable 已用 ${fableL.pct}%</span>` : '';
  const claudeHot = hot(modelLimits(limits, 'opus'));
  const claudeMeta = claudeHot || fableTag ? `<span class="mhs">${claudeHot}${fableTag}</span>` : '';

  const gptItems = (codexModels.length ? codexModels : [['', opt('gpt') || 'GPT']]).map(([id, t]) => ({m: 'gpt', em: id || '', t}));
  const geminiItems = (geminiModels.length ? geminiModels : [['', opt('gemini') || 'Gemini']]).map(([id, t]) => ({m: 'gemini', em: id || '', t: t.replace(/^Gemini(?:\s+\d+)?\s+/i, '')}));
  const altAll = modelOpts.map(m => m[0]).filter(k => !['opus', 'sonnet', 'haiku', 'fable', 'gpt'].includes(k));
  const alt = altAll.filter(k => k !== 'gemini');
  const claude = modelOpts.map(m => m[0]).filter(k => k !== 'gpt' && !altAll.includes(k));
  if (!isNew && st.model && st.model !== 'gpt' && !altAll.includes(st.model) && !claude.includes(st.model)) claude.push(st.model);

  const gptCur = () => st.engine_model || (modelOpts.find(m => m[0] === 'gpt') || [])[2] || codexModels[0]?.[0] || '';
  const geminiCur = () => st.engine_model || geminiDefault || geminiModels[0]?.[0] || '';
  const isItemOn = it => it.m === 'gpt' ? (st.model === 'gpt' && (!it.em || it.em === gptCur()))
    : it.m === 'gemini' ? (st.model === 'gemini' && (!it.em || it.em === geminiCur()))
    : st.model === it.m;

  const groupHTML = (eng, title, meta, items) => {
    if (!items.length) return '';
    const idx = items.findIndex(isItemOn);
    const btns = items.map((it, i) => `<button type="button" class="mp-opt${i === idx ? ' on' : ''}" data-m="${esc(it.m)}"${it.em ? ` data-em="${esc(it.em)}"` : ''}>${esc(it.t)}</button>`).join('');
    return `<div class="mp-grp" data-g="${esc(eng)}"><div class="mp-gh"><span class="mp-gn"><i class="mp-dot"></i>${esc(title)}</span>${meta}</div>`
      + `<div class="mp-track${idx >= 0 ? ' has-on' : ''}" style="--n:${items.length};--i:${Math.max(0, idx)}"><span class="mp-thumb" aria-hidden="true"></span>${btns}</div></div>`;
  };
  const autoRow = `<button type="button" class="mp-auto${st.model === 'auto' ? ' on' : ''}" data-m="auto"><span class="mp-ic">${MP_SPARK}</span><span class="mp-at"><b>自动</b></span><span class="mp-ck">${MP_CHECK}</span></button>`;

  const gptChat = !isNew && st.model === 'gpt', geminiChat = !isNew && st.model === 'gemini', altChat = !isNew && alt.includes(st.model);
  const claudeItems = claude.map(k => ({m: k, em: '', t: label(k)}));
  const altItems = ks => ks.map(k => ({m: k, em: '', t: label(k)}));
  const groups = isNew
    ? (me.role === 'admin' ? autoRow : '')
      + (claudeItems.length ? groupHTML('claude', 'Claude', claudeMeta, claudeItems) : '')
      + (modelOpts.some(m => m[0] === 'gpt') ? groupHTML('gpt', 'GPT', hot(limitsGpt), gptItems) : '')
      + (modelOpts.some(m => m[0] === 'gemini') ? groupHTML('gemini', 'Gemini', hot(limitsGemini), geminiItems) : '')
      + (alt.length ? groupHTML('other', '其他助手', '', altItems(alt)) : '')
    : gptChat ? groupHTML('gpt', 'GPT', hot(limitsGpt), gptItems)
    : geminiChat ? groupHTML('gemini', 'Gemini', hot(limitsGemini), geminiItems)
    : altChat ? groupHTML('other', '其他助手', '', altItems([st.model]))
    : (claudeItems.length ? groupHTML('claude', 'Claude', claudeMeta, claudeItems) : groupHTML('gpt', 'GPT', hot(limitsGpt), gptItems));

  const effortIdx = () => EFFORT_OPTS.findIndex(([k]) => k === st.effort);
  const effortLabel = () => { const i = effortIdx(); return i >= 0 ? EFFORT_OPTS[i][1] : (st.effort === '' ? '默认' : '中'); };
  const shortModelName = raw => {
    const s = String(raw || '').trim();
    const cut = s.replace(/^(?:Gemini(?:\s+[\d.]+)?|GPT(?:-[\d.]+)?|Codex|Claude)\s+/i, '').trim();
    return cut || s;
  };
  const headLabel = () => {
    const main = esc(shortModelName(label(st.model)));
    if (st.model === 'auto' && !st.effort) return `<span class="mp-main">${main}</span>`;
    return `<span class="mp-main">${main}</span><span class="mp-sub">${esc(effortLabel())}</span>`;
  };
  const curEng = () => engKey(st.model) || (st.model === 'auto' ? 'auto' : '');

  const syncMenu = () => {
    const mpBtn = $('#mp');
    if (mpBtn) {
      const ek = engKey(st.model);
      if (ek) mpBtn.dataset.engine = ek; else delete mpBtn.dataset.engine;
      mpBtn.innerHTML = `${headLabel()}${ICON.chev}`;
    }
    const m = el.querySelector('.mmenu');
    if (!m) return;
    m.dataset.eng = curEng();
    const autoBtn = m.querySelector('.mp-auto');
    if (autoBtn) autoBtn.classList.toggle('on', st.model === 'auto');
    m.querySelectorAll('.mp-track').forEach(track => {
      const opts = [...track.querySelectorAll('.mp-opt')];
      let onIdx = -1;
      opts.forEach((b, i) => {
        const on = isItemOn({m: b.dataset.m, em: b.dataset.em || ''});
        b.classList.toggle('on', on);
        if (on) onIdx = i;
      });
      track.classList.toggle('has-on', onIdx >= 0);
      if (onIdx >= 0) track.style.setProperty('--i', String(onIdx));
    });
    const depth = m.querySelector('.mp-depth');
    if (depth) {
      const ei = effortIdx(), isDef = ei < 0, pos = isDef ? 0.5 : ei / (EFFORT_OPTS.length - 1);
      depth.classList.toggle('is-def', isDef);
      depth.style.setProperty('--p', String(pos));
      const dv = depth.querySelector('.mp-dv');
      if (dv) dv.textContent = effortLabel();
      depth.querySelectorAll('.mp-stop').forEach((s, i) => {
        s.classList.toggle('lit', !isDef && i <= ei);
        s.classList.toggle('cur', !isDef && i === ei);
      });
      depth.querySelectorAll('.mp-ticks button').forEach((b, i) => b.classList.toggle('on', !isDef && i === ei));
      const rail = depth.querySelector('.mp-rail');
      if (rail) {
        rail.setAttribute('aria-valuenow', String(isDef ? 2 : ei));
        rail.setAttribute('aria-valuetext', effortLabel());
      }
    }
  };

  const mpEng = engKey(st.model);
  const wasOpen = !!el.querySelector('.mmenu');
  const ei0 = effortIdx(), isDef0 = ei0 < 0, p0 = isDef0 ? 0.5 : ei0 / (EFFORT_OPTS.length - 1);
  const depthHTML = `<div class="mp-depth${isDef0 ? ' is-def' : ''}" style="--p:${p0}">
    <div class="mp-dh"><span class="mp-dl">思考深度</span><span class="mp-dv">${esc(effortLabel())}</span></div>
    <div class="mp-rail" role="slider" tabindex="0" aria-label="思考深度" aria-valuemin="0" aria-valuemax="${EFFORT_OPTS.length - 1}" aria-valuenow="${isDef0 ? 2 : ei0}" aria-valuetext="${esc(effortLabel())}">
      <div class="mp-line"><i class="mp-fill"></i></div>
      <div class="mp-stops">${EFFORT_OPTS.map((_, i) => `<i class="mp-stop${!isDef0 && i <= ei0 ? ' lit' : ''}${!isDef0 && i === ei0 ? ' cur' : ''}"></i>`).join('')}</div>
      <span class="mp-orb" aria-hidden="true"></span>
    </div>
    <div class="mp-ticks">${EFFORT_OPTS.map(([k, t], i) => `<button type="button" class="${!isDef0 && i === ei0 ? 'on' : ''}" data-e="${k}">${t}</button>`).join('')}</div>
  </div>`;

  el.innerHTML = `<button class="mp ${mpOpen ? 'open' : ''}" id="mp"${mpEng ? ` data-engine="${mpEng}"` : ''} title="模型和思考深度">${headLabel()}${ICON.chev}</button>`
    + (mpOpen ? `<div class="mmenu" data-eng="${esc(curEng())}">${groups}${depthHTML}</div>` : '');
  const menu = el.querySelector('.mmenu');
  fitModelMenu(menu);
  if (menu && !wasOpen) menu.classList.add('just-opened');
  $('#mp').onclick = e => { e.stopPropagation(); mpOpen = !mpOpen; renderModel(st, onPick, isNew); };
  if (!menu) return;

  const commitEffort = idx => {
    const k = EFFORT_OPTS[Math.max(0, Math.min(EFFORT_OPTS.length - 1, idx))][0];
    if (st.effort === k) return;
    st.effort = k;
    onPick(st);
    syncMenu();
  };

  menu.querySelectorAll('[data-m]').forEach(b => b.onclick = e => {
    e.stopPropagation();
    st.model = b.dataset.m;
    delete st.label;
    if (b.dataset.em) st.engine_model = b.dataset.em; else delete st.engine_model;
    onPick(st);
    syncMenu();
  });
  menu.querySelectorAll('[data-e]').forEach(b => b.onclick = e => {
    e.stopPropagation();
    const idx = EFFORT_OPTS.findIndex(([k]) => k === b.dataset.e);
    if (idx >= 0) commitEffort(idx);
  });

  // 思考深度光轨：支持任意点点按与平滑拖滑，松手吸附最近档位
  const rail = menu.querySelector('.mp-rail');
  if (rail) {
    const pickAt = clientX => {
      const r = rail.getBoundingClientRect();
      if (!r.width) return;
      const ratio = Math.max(0, Math.min(1, (clientX - r.left) / r.width));
      commitEffort(Math.round(ratio * (EFFORT_OPTS.length - 1)));
    };
    let dragging = false;
    rail.onpointerdown = e => {
      e.stopPropagation();
      dragging = true;
      rail.classList.add('dragging');
      rail.setPointerCapture?.(e.pointerId);
      pickAt(e.clientX);
    };
    rail.onpointermove = e => { if (dragging) pickAt(e.clientX); };
    const endDrag = () => { if (dragging) { dragging = false; rail.classList.remove('dragging'); } };
    rail.onpointerup = endDrag;
    rail.onpointercancel = endDrag;
    rail.onkeydown = e => {
      const cur = effortIdx() < 0 ? 2 : effortIdx();
      if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') { e.preventDefault(); commitEffort(cur - 1); }
      else if (e.key === 'ArrowRight' || e.key === 'ArrowUp') { e.preventDefault(); commitEffort(cur + 1); }
    };
  }
}
// 模型与思考深度浮岛锚定在顶栏正下方，自动避开左右边界和底部可见视口。
function fitModelMenu(m) {
  if (!m) return;
  const vv = window.visualViewport;
  const viewportTop = vv?.offsetTop ?? 0;
  const headerBottom = m.closest('.main')?.querySelector('.head')?.getBoundingClientRect().bottom ?? 58;
  const top = Math.max(viewportTop + 8, headerBottom + 4);
  const bottom = viewportTop + (vv?.height ?? innerHeight) - 12;
  const avail = Math.max(160, bottom - top);
  if (getComputedStyle(m).position === 'fixed') {
    m.style.top = `${top}px`;
    m.style.bottom = 'auto';
    m.style.maxHeight = `${avail}px`;
    return;
  }
  const main = $('#main')?.getBoundingClientRect() || {left: 0, right: innerWidth};
  const anchor = m.parentElement.getBoundingClientRect();
  const width = Math.min(336, Math.max(240, main.right - main.left - 24));
  const shift = Math.min(0, main.right - 12 - (anchor.left + width));
  Object.assign(m.style, {
    top: 'calc(100% + 10px)',
    bottom: 'auto',
    left: `${shift}px`,
    right: 'auto',
    maxHeight: `${avail}px`,
  });
}
const refitOpenModelMenu = () => requestAnimationFrame(() => fitModelMenu($('#mpw .mmenu')));
window.addEventListener('resize', refitOpenModelMenu);
window.visualViewport?.addEventListener('resize', refitOpenModelMenu);
window.visualViewport?.addEventListener('scroll', refitOpenModelMenu);
document.addEventListener('click', e => { if (mpOpen && !e.target.closest('.mpw')) { mpOpen = false; mpRedraw && mpRedraw(); } });

function headStatus() {
  const s = sessions.find(x => x.num === sel), el = $('#hst');
  if (!s || !el) return;
  const main = $('#main'), ek = engKey(s.engine);
  if (main) { if (ek) main.dataset.engine = ek; else delete main.dataset.engine; }
  el.className = s.status;
  el.textContent = s.cwd.split('/').filter(Boolean).pop() || s.cwd;
}

