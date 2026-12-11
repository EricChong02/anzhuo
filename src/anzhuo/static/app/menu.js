// 退出登录：退这台设备（这台的手机通知也停），或所有设备都退（手机丢了用）
// 登录的设备：看有几台登录着，能退出任意一台；这台自己退出时顺手停掉这台的通知
function ago2(t) { const m = Math.floor((Date.now() / 1000 - t) / 60); return m < 2 ? '刚刚' : m < 60 ? `${m} 分钟前` : m < 1440 ? `${Math.floor(m / 60)} 小时前` : `${Math.floor(m / 1440)} 天前`; }
async function logoutHere(all) {
  let endpoint = '';
  try { const reg = await navigator.serviceWorker.getRegistration('/_x/'); const sub = reg && await reg.pushManager.getSubscription();
        if (sub) { endpoint = sub.endpoint; await sub.unsubscribe(); } } catch (err) {}
  await fetch('/_x/api/logout', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({all, endpoint})});
  clearThreads();   // 学校电脑上退出，记在本机的对话一并清掉
  location.href = '/_x/login';
}
$('#moreBtn').onclick = () => {
  const admin = me.role !== 'user';
  const el = sheet((admin ? `<button data-a="s"><svg viewBox="0 0 24 24" style="width:18px;height:18px"><circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/></svg>定时任务</button>
    <button data-a="a"><svg viewBox="0 0 24 24" style="width:18px;height:18px"><path d="M5 20V11M12 20V5M19 20v-6"/></svg>管理</button>
    <div class="sep"></div><button data-a="h"><svg viewBox="0 0 24 24" style="width:18px;height:18px"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 2"/></svg>历史记录</button>` : '') + `
    <button data-a="memory"><svg viewBox="0 0 24 24" style="width:18px;height:18px"><path d="M4 4.5c3-.7 5.7-.2 8 1.7 2.3-1.9 5-2.4 8-1.7v14c-3-.7-5.7-.2-8 1.7-2.3-1.9-5-2.4-8-1.7zM12 6.2v14"/></svg>个人记忆</button>
    <button data-a="shares"><svg viewBox="0 0 24 24" style="width:18px;height:18px"><path d="M12 3v12M8 7l4-4 4 4"/><path d="M4 13v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/></svg>已分享的对话</button>
    <button data-a="d"><svg viewBox="0 0 24 24" style="width:18px;height:18px"><rect x="2" y="5" width="13" height="10" rx="1.5"/><path d="M5 19h7"/><rect x="17" y="8" width="5" height="11" rx="1.2"/></svg>登录的设备 · 退出登录</button>`);
  if (window.hasDesktopHelp?.()) {   // 桌面、iPad：快捷键与发送方式
    const b = document.createElement('button');
    b.innerHTML = '<svg viewBox="0 0 24 24" style="width:18px;height:18px"><rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/></svg>快捷键与发送方式';
    el.querySelector('.box').append(b); b.onclick = () => { el.remove(); openDesktopHelp(); };
  }
  if (admin) {
    el.querySelector('[data-a=s]').onclick = () => { el.remove(); openSchedules(); };
    el.querySelector('[data-a=a]').onclick = () => { el.remove(); openAdmin('usage'); };
    el.querySelector('[data-a=h]').onclick = () => { location.href = '/_x/history'; };
}
  el.querySelector('[data-a=memory]').onclick = () => { el.remove(); openMemory(); };
  el.querySelector('[data-a=shares]').onclick = () => { el.remove(); openSharesManager(); };
  el.querySelector('[data-a=d]').onclick = () => { el.remove(); $('#logoutBtn').onclick(); };
};

function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB';
  return (n / (1024 * 1024)).toFixed(1) + ' MB';
}
function shareExpiryText(ts) {
  if (!ts) return '永久有效';
  const left = Math.ceil((ts - Date.now() / 1000) / 86400);
  return left <= 1 ? '即将过期' : `剩余 ${left} 天`;
}
async function openShareDialog(num) {
  const el = sheet(`<div class="sh-hd"><h3>分享对话</h3><button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div><p class="share-sub">正在整理内容…</p>`);
  el.classList.add('share-dialog');
  const box = el.querySelector('.box');
  box.querySelector('[data-close]').onclick = () => el.remove();
  const data = await api('shares/preview/' + num).catch(() => null);
  if (!data) {
    box.innerHTML = `<div class="sh-hd"><h3>分享对话</h3><button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div><p class="share-sub">分享服务正在等待空闲重启生效，请等 1～2 分钟后再试。</p><button type="button" class="sh-cta" data-close="1">知道了</button>`;
    box.querySelectorAll('[data-close]').forEach(b => b.onclick = () => el.remove());
    return;
  }
  if (!data.turns || !data.turns.length) {
    box.innerHTML = `<div class="sh-hd"><h3>分享对话</h3><button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div><p class="share-sub">这段对话还没有可分享的内容。</p><button type="button" class="sh-cta" data-close="1">知道了</button>`;
    box.querySelectorAll('[data-close]').forEach(b => b.onclick = () => el.remove());
    return;
  }
  const selected = new Set(data.turns.map(t => t.index));
  let expiresDays = 0; // 默认永久
  const drawForm = () => {
    box.innerHTML = `<div class="sh-hd"><div><h3>分享对话</h3><p class="share-sub">仅保留干净正文，自动剔除记忆与过程，随时可撤销</p></div>
        <button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div>
      <div class="sh-field"><input id="shTitle" value="${esc(data.title)}" maxlength="80" placeholder="给这份分享起个标题"></div>
      <div class="share-bar"><span>内容范围 · <b id="shCnt">${selected.size}</b>/${data.turns.length} 轮</span>
        <span class="share-quick"><button type="button" data-q="all" class="${selected.size === data.turns.length ? 'on' : ''}">全选</button><i>·</i><button type="button" data-q="last" class="${selected.size === 1 && selected.has(data.turns[data.turns.length - 1].index) ? 'on' : ''}">仅末轮</button></span></div>
      <div class="share-turns">${data.turns.map(t => `<label class="share-turn ${selected.has(t.index) ? 'on' : ''}">
        <input type="checkbox" value="${t.index}" ${selected.has(t.index) ? 'checked' : ''}>
        <span class="st-chk" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg></span>
        <div class="st-body"><div class="st-q">${esc(t.user || '（图片/无文字）')}</div>
        <div class="st-a">${esc(t.assistant || '（配图回复）')}${t.has_images ? ' · 含图' : ''}</div></div></label>`).join('')}</div>
      <div class="share-bar share-exp-row"><span>链接有效期</span>
        <div class="share-seg">${[[0, '永久'], [30, '30 天'], [7, '7 天']].map(([d, lbl]) =>
          `<button type="button" data-exp="${d}" class="${expiresDays === d ? 'on' : ''}">${lbl}</button>`).join('')}</div></div>
      <button type="button" class="sh-cta" id="shGo">创建只读链接</button>`;
    const syncCnt = () => {
      const c = box.querySelector('#shCnt'); if (c) c.textContent = String(selected.size);
      const go = box.querySelector('#shGo'); if (go) go.disabled = selected.size === 0;
      const allBtn = box.querySelector('[data-q="all"]'), lastBtn = box.querySelector('[data-q="last"]');
      if (allBtn) allBtn.classList.toggle('on', selected.size === data.turns.length);
      if (lastBtn) lastBtn.classList.toggle('on', selected.size === 1 && selected.has(data.turns[data.turns.length - 1].index));
    };
    box.querySelectorAll('.share-turn input').forEach(cb => cb.onchange = () => {
      const idx = +cb.value;
      if (cb.checked) selected.add(idx); else selected.delete(idx);
      cb.closest('.share-turn').classList.toggle('on', cb.checked);
      syncCnt();
    });
    box.querySelectorAll('[data-q]').forEach(b => b.onclick = () => {
      selected.clear();
      if (b.dataset.q === 'all') data.turns.forEach(t => selected.add(t.index));
      else selected.add(data.turns[data.turns.length - 1].index);
      box.querySelectorAll('.share-turn').forEach(row => {
        const cb = row.querySelector('input'), on = selected.has(+cb.value);
        cb.checked = on; row.classList.toggle('on', on);
      });
      syncCnt();
    });
    box.querySelectorAll('[data-exp]').forEach(b => b.onclick = () => {
      expiresDays = +b.dataset.exp;
      box.querySelectorAll('[data-exp]').forEach(x => x.classList.toggle('on', +x.dataset.exp === expiresDays));
    });
    box.querySelectorAll('[data-close]').forEach(b => b.onclick = () => el.remove());
    const titleInp = box.querySelector('#shTitle');
    if (titleInp) titleInp.onfocus = () => {
      box.scrollTop = 0;
      setTimeout(() => { box.scrollTop = 0; titleInp.scrollIntoView({block: 'nearest'}); }, 120);
    };
    box.querySelector('#shGo').onclick = async () => {
      const btn = box.querySelector('#shGo');
      const title = (box.querySelector('#shTitle').value || '').trim() || data.title;
      btn.disabled = true; btn.textContent = '正在生成…';
      const r = await api('shares', {num, title, indices: [...selected].sort((a, b) => a - b), expires_days: expiresDays}).catch(() => null);
      if (!r || !r.ok || !r.share) {
        btn.disabled = false; btn.textContent = '创建只读链接';
        return toast((r && r.error) || '生成失败，请重试');
      }
      const sh = r.share;
      navigator.clipboard?.writeText(sh.url).catch(() => {});
      box.innerHTML = `<div class="sh-hd"><div><h3>链接已就绪</h3><p class="share-sub">${sh.synced ? '已同步至云端静态页，合盖也可秒开' : '已生成只读快照'} · ${fmtBytes(sh.bytes)} · ${shareExpiryText(sh.expires_at)}</p></div>
          <button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div>
        <div class="share-url-box"><input readonly value="${esc(sh.url)}" id="shUrl"></div>
        <button type="button" class="sh-cta" id="shCopy">复制分享链接</button>
        <div class="sh-sub-acts"><button type="button" id="shOpen">打开预览</button><button type="button" id="shMgr">管理全部链接</button></div>`;
      toast('链接已复制到剪贴板');
      box.querySelector('#shCopy').onclick = () => navigator.clipboard.writeText(sh.url).then(() => toast('已复制链接'), () => toast('复制失败'));
      box.querySelector('#shOpen').onclick = () => window.open(sh.url, '_blank', 'noopener');
      box.querySelector('#shMgr').onclick = () => { el.remove(); openSharesManager(); };
      box.querySelectorAll('[data-close]').forEach(b => b.onclick = () => el.remove());
    };
  };
  drawForm();
}
async function openSharesManager() {
  const el = sheet(`<div class="sh-hd"><h3>已分享的对话</h3><button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div><p class="share-sub">读取中…</p>`);
  el.classList.add('share-dialog');
  const box = el.querySelector('.box');
  box.querySelector('[data-close]').onclick = () => el.remove();
  const draw = async () => {
    const r = await api('shares').catch(() => null);
    if (!r) { box.innerHTML = `<div class="sh-hd"><h3>已分享的对话</h3><button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div><p class="share-sub">读取失败，请重试。</p>`; box.querySelector('[data-close]').onclick = () => el.remove(); return; }
    const list = r.shares || [];
    box.innerHTML = `<div class="sh-hd"><div><h3>已分享的对话</h3><p class="share-sub">${list.length ? `共 ${list.length} 条 · 总占用 ${fmtBytes(r.total_bytes)}` : '还没有分享过对话'}</p></div>
        <button type="button" class="sh-x" data-close="1" aria-label="关闭">${ICON.close}</button></div>
      ${list.length ? `<div class="share-list">${list.map(sh => `<div class="share-item">
        <div class="si-info"><b>${esc(sh.title)}</b>
          <small>${sh.turn_count} 轮 · ${shareExpiryText(sh.expires_at)} · ${fmtBytes(sh.bytes)}${sh.synced ? ' · 云端直出' : ''}</small></div>
        <div class="si-acts">
          <button type="button" data-copy="${esc(sh.url)}">复制</button>
          <button type="button" data-open="${esc(sh.url)}">打开</button>
          <button type="button" class="danger" data-rev="${esc(sh.id)}">撤销</button>
        </div></div>`).join('')}</div>` : '<p class="share-empty">在任意回复下方点分享图标，或在侧栏长按对话即可生成只读链接。</p>'}`;
    box.querySelectorAll('[data-close]').forEach(b => b.onclick = () => el.remove());
    box.querySelectorAll('[data-copy]').forEach(b => b.onclick = () => navigator.clipboard.writeText(b.dataset.copy).then(() => toast('已复制链接'), () => toast('复制失败')));
    box.querySelectorAll('[data-open]').forEach(b => b.onclick = () => window.open(b.dataset.open, '_blank', 'noopener'));
    box.querySelectorAll('[data-rev]').forEach(b => b.onclick = async () => {
      b.disabled = true; b.textContent = '撤销中…';
      const res = await api('shares/' + b.dataset.rev + '/revoke', {}).catch(() => null);
      if (res && res.ok) { toast('已撤销并清理快照'); draw(); }
      else { b.disabled = false; b.textContent = '撤销'; toast('撤销失败，请重试'); }
    });
  };
  await draw();
}
$('#logoutBtn').onclick = async () => {
  const el = document.createElement('div'); el.className = 'sheet';
  document.body.appendChild(el);
  const draw = async () => {
    const {devices} = await api('devices');
    el.innerHTML = `<div class="box"><b>登录的设备 · ${devices.length} 台</b><p>不认识的设备点“退出”，它就得重新输密码。</p>
      <div class="devs">${devices.map(d => `<div class="dev"><div class="dn"><b>${esc(d.name)}${d.me ? '<span class="me">这台</span>' : ''}</b>
        <small>${d.me ? '正在用' : d.seen ? '最近用过：' + ago2(d.seen) : '这个功能上线前登录的，之后还没用过'}${d.ip ? ' · ' + esc(d.ip) : ''}${d.push ? ' · 开着通知' : ''}</small></div>
        ${d.me ? '' : `<button class="out" data-id="${d.id}">退出</button>`}</div>`).join('')}</div>
      <button class="danger" data-a="one">退出这台设备</button>${devices.length > 1 ? '<button data-a="all">所有设备都退出（手机丢了时用）</button>' : ''}<button data-a="no">关闭</button></div>`;
  };
  await draw();
  el.onclick = async e => {
    const t = e.target.closest('button');
    if (e.target === el || (t && t.dataset.a === 'no')) return el.remove();
    if (!t) return;
    if (t.dataset.id) { t.disabled = true; t.textContent = '退出中…'; await api('devices/logout', {id: t.dataset.id}).catch(() => {}); return draw(); }
    t.textContent = '正在退出…'; await logoutHere(t.dataset.a === 'all');
  };
};

addEventListener('popstate', e => { const lb = document.querySelectorAll('.lightbox'); if (lb.length) { lb.forEach(x => x.remove()); e.stopImmediatePropagation(); } });

addEventListener('popstate', e => { const skip = skipNextPopAnim; skipNextPopAnim = false; const n = e.state && e.state.s; if (n) openSession(n, true); else if (e.state && e.state.n) openNew(true); else if (e.state && e.state.a) openAdmin(e.state.a, true); else if (!skip) goList(isAppleTouch()); });

