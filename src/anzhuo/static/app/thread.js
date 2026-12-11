let justOpenedProc = '', prevMotionSession = null;
// 进行中用了多久：按秒走，每秒自己跳（不用等服务器）
const dur = sec => { sec = Math.max(0, Math.floor(sec)); return sec < 60 ? `${sec} 秒` : `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`; };
setInterval(() => { document.querySelectorAll('.tick').forEach(t => { t.textContent = dur(Date.now() / 1000 - +t.dataset.t0); }); tickSilence(); }, 1000);
// 你发的图：气泡里一排小图，点开看大图
const youImgs = us => us.length ? `<div class="imgs yimgs">${us.map(u => `<a href="${esc(u)}"><img src="${esc(u)}"></a>`).join('')}</div>` : '';
function segmentProcess(steps, key, tid) {
  if (!steps?.length) return '';
  const open = openProc.has(key), count = steps.filter(step => step.k === 'do').length;
  const label = count ? `工作过程 · ${count} 步` : '工作过程';
  return `<div class="process-summary"><button class="ptog ${open ? 'open' : ''}" data-p="${esc(key)}" aria-expanded="${open}">${ICON.chev}<span class="process-title">${label}</span></button></div>`
    + (open ? procHTML(steps, key, tid) : '');
}
const progressMessages = (updates, key, tid, sections = []) => (updates || []).map((text, index) =>
  segmentProcess(sections[index], `${key}:update:${index}`, tid)
    + `<div class="cl progress-message"><div class="md">${md(text)}</div></div>`).join('');
// 历史消息内容没变就留在原位，避免每次进度更新都让手机重新加载懒加载图片。
const renderedRows = new WeakMap();
function updateThreadRows(col, html) {
  const template = document.createElement('template');
  template.innerHTML = html;
  let current = col.firstElementChild;
  for (const next of Array.from(template.content.children)) {
    const key = !next.hasAttribute('data-search-hit') && next.dataset.message;
    const markup = key ? next.outerHTML : null;
    if (key && current && renderedRows.get(current) === markup) {
      current = current.nextElementSibling;
      continue;
    }
    if (key) renderedRows.set(next, markup);
    if (current) {
      const after = current.nextElementSibling;
      current.replaceWith(next);
      current = after;
    } else col.append(next);
  }
  while (current) {
    const after = current.nextElementSibling;
    current.remove();
    current = after;
  }
}

function renderThread(d) {
  const feed = $('#feed'); if (!feed) return;
  const saidList = d.items.filter(i => i.who === 'you' && !i.pending).map(i => i.text.trim().replace(/^\[(?:\d+ 张)?图片\]\s*/, ''));
  const relayMark = '用户这次说：\n\n';
  const recorded = saidList.map(text => {
    text = text.replace(/\r\n/g, '\n');
    const at = text.startsWith('（这是接力的新对话') ? text.indexOf(relayMark) : -1;
    return '\n\n' + (at < 0 ? text : text.slice(at + relayMark.length)) + '\n\n';
  });
  const sayCount = text => {
    // 纯附件没有可对照的原文，仍按历史中的用户消息条数计。
    if (/^\[(?:图片|附件)\]$/.test(text)) return saidList.length;
    const message = text.trim().replace(/\r\n/g, '\n');
    if (!message) return 0;
    const needle = '\n\n' + message + '\n\n';
    let count = 0;
    for (const row of recorded) {
      // 相邻两条共用中间的空行，合成一条存档时也各算一次。
      for (let at = row.indexOf(needle); at >= 0; at = row.indexOf(needle, at + needle.length - 2)) count++;
    }
    return count;
  };
  lastSaid[d.num] = sayCount;
  lastYou[d.num] = saidList.filter(Boolean).slice(-1)[0] || '';
  d.items.forEach(i => { if (i.pending) i.cls = 'pending'; });
  (pending[d.num] || []).forEach(p => { if ((p.imgs || []).length) sentImgs.set(p.text.trim(), p.imgs); });  // 刚发的图记着（服务器那边的待发只有字）
  const localImgs = sentImgs;
  // 服务器那边也报了这条“待发”（插话、排队）时，网页自己先摆的那条就不再重复显示
  const srvPend = d.items.filter(i => i.who === 'you' && i.pending).map(i => i.text.trim());
  const inSrv = t => srvPend.some(x => x.startsWith(t.slice(0, 40)) || t.startsWith(x.slice(0, 40)));
  pending[d.num] = (pending[d.num] || []).filter(p => !(sayCount(p.text.trim()) > (p.base || 0)));   // 比发出时多出一条才算进了记录，同一句话再发不会被旧的那条顶替
  if (typeof reconcileDeliveredDraft === 'function') reconcileDeliveredDraft(d.num, sayCount);
  const localShow = pending[d.num].filter(p => !inSrv(p.text.trim()));
  d.items.forEach(i => { if (i.pending && !(i.imgs || []).length && localImgs.has(i.text.trim())) i.local = localImgs.get(i.text.trim()); });
  d = {...d, items: d.items.flatMap(saSplit)};
  const replies = d.items.filter(i => i.who === 'claude');
  feedScroll.sync();
  // 新回复来了、你正跟着看：停在新回复开头，从头读。
  const near = stick, prevN = replyCount[d.num], fresh = prevN !== undefined && replies.length > prevN;
  replyCount[d.num] = replies.length;
  const queued = new Set(d.queue || []);
  const shownQ = new Set(d.items.filter(i => i.pending).map(i => i.text.slice(0, 80)));
  // 你某句话之前的那条回复：回退、分叉都从那里接着。前面没有回复 = ''（第一句）；那条在压缩之前 = null（回不去）
  const prevEnd = k => { for (let j = k - 1; j >= 0; j--) if (d.items[j].historical || d.items[j].handoff !== undefined) return null; else if (d.items[j].who === 'claude') return d.items[j].end || null; return ''; };
  let h = d.items.map((it, idx) => {
    // 总管收到的回报、退回、提问、重启提示（super_agent）：不是你说的话，折成一张卡，展开按 Markdown 显示；总管接着会说
    const match = it.search_hit ? ' data-search-hit="1"' : '';
    const key = `${it.source_num || d.num}:${it.who}:${it.end || it.tid || (it.ts ? `t${it.ts}` : `i${idx}`)}`;
    const row = ` data-message="${esc(key)}"${match}`;
    const tag = it.who === 'you' && SA_TAGS.find(t => it.text.startsWith(t));
    if (tag) {
      const [head, ...rest] = it.text.slice(tag.length).split('\n\n');
      return `<details class="note rpt"${row}${match ? ' open' : ''}><summary>${tag.slice(1, -1)} · ${esc(head)}</summary><div class="md">${md(rest.join('\n\n') || '（没有内容）')}</div></details>`;
    }
    if (it.who === 'note' && it.sa) return `<details class="note rpt"${row}${match ? ' open' : ''}><summary>${esc(it.text)}</summary><div class="md">${md(it.sa)}</div></details>`;
    if (it.who === 'you') {
      const isQ = it.pending && queued.has(it.text.slice(0, 80));
      // 你发出去的话下面写清楚它现在怎么样了：排着、插进去了、还是已经在做——不用猜要不要守着
      const req = d.live && (d.live.request || '').replace(/…$/, '');
      const tag = !it.pending ? '' : isQ ? '排队中' : d.live ? (req && it.text.startsWith(req) ? '' : '插话') : (it.age > 30 ? '没开工' : '已送到');
      const before = prevEnd(idx);
      const btns = ib('copy', '复制') + (it.historical ? ib('bring', '带给当前会话') : '') + (!it.historical && (isQ || (!it.pending && before)) ? ib('back', '回退') : '') + (!it.historical && !it.pending && before !== null ? ib('fork', '分叉') : '');
      return `<div class="yw"${row} data-y="${idx}" data-q="${isQ ? 1 : ''}"><div class="you ${it.pending ? 'pending' : ''}">${youImgs(it.local || (it.imgs || []).map(r => `/_x/api/uimg/${it.source_num || d.num}/${r}`))}${esc(it.text)}</div>
        <div class="ymeta"><span class="ibs">${btns}</span>${tag ? `<span class="ys">${tag}</span>` : ''}</div></div>`;
    }
    if (it.who === 'progress') return segmentProcess(it.before, `${key}:before`)
      + `<div class="cl progress-message"${row}><div class="md">${it.wait ? '翻译中…' : md(it.text)}</div></div>`;
    if (it.who === 'note' && it.handoff !== undefined) return `<details class="note"${row}><summary>${esc(it.text)}</summary><div class="md">${md(it.handoff || '无交接说明')}</div></details>`;
    if (it.who === 'note' && it.relay) return `<div class="note rw"${row}>${esc(it.text)}<button class="relaygo" data-n="${it.relay}">过去</button></div>`;
    if (it.who === 'note') return it.rewind
      ? `<div class="note rw"${row}>${esc(it.text)}${it.fork ? '' : '<button class="rwundo">撤销</button>'}</div>` : `<div class="note"${row}>${esc(it.text)}</div>`;
    const acts = [it.tid && !(it.process && it.process.length) ? `<a class="pill" href="/_x/t/${it.tid}" target="_blank">${ICON.list}过程</a>` : '',
      ...(it.links || []).map(x => linkPill(x, it, d))].join('');
    const imgs = (it.images || []).length ? `<div class="imgs">${it.images.map(u => `<a href="${u}" target="_blank"><img src="${u}" loading="lazy"></a>`).join('')}</div>` : '';
    const files = (it.files || []).map(f => `<div class="file-row"><a class="file" href="${esc(f.url)}${/\.pdf$/i.test(f.name) ? '?view=1' : ''}" target="_blank" rel="noopener">${ICON.doc}<span class="fn">${esc(f.name)}</span><span class="fs">${size(f.size)}</span></a><button class="file-download file-share" data-file-url="${esc(f.url)}" data-file-name="${esc(f.name)}" aria-label="分享 ${esc(f.name)}"${navigator.share ? '' : ' hidden'}>分享</button><a class="file-download" href="${esc(f.url)}?download=1" download="${esc(f.name)}" target="_blank" rel="noopener" aria-label="下载 ${esc(f.name)}">下载</a></div>`).join('');
    const elapsed = Number.isFinite(it.elapsed) && it.elapsed >= 0 ? `<span class="process-time">耗时 ${dur(it.elapsed)}</span>` : '';
    const proc = it.process && it.process.length ? (() => {
      const pid = d.num + ':p' + idx, op = openProc.has(pid), thinks = it.process.filter(e => e.k === 'think').length;
      return `<div class="process-summary"><button class="ptog ${op ? 'open' : ''}" data-p="${pid}">${ICON.chev}<span class="process-title">工作过程 · ${it.steps} 步${thinks ? ' · 含思考' : ''}</span></button>${elapsed}</div>${op ? procHTML(it.process, pid, it.tid) : ''}`;
    })() : elapsed ? `<div class="process-summary time-only">${elapsed}</div>` : '';
    // 回复底部只保留模型名称，去掉多余的文件与图片统计碎字
    const facts = it.model_label ? [it.model_label.replace(/^Claude /, '')] : [];
    const btns = `<span class="ibs">${ib('copy', '复制')}${it.historical ? ib('bring', '带给当前会话') : it.end ? ib('fork', '分叉') : ''}${it.tid || it.end ? ib('listen', '朗读') : ''}${ib('share', '分享对话')}</span>`;
    return progressMessages(it.updates, key, it.tid, it.update_steps) + segmentProcess(it.before, `${key}:before`, it.tid)
      + `<div class="cl"${row} data-i="${idx}">${imgs}<div class="md">${md(it.text)}</div>${files}${proc}
      <div class="acts">${btns}${facts.length ? `<span class="facts">${facts.join(' · ')}</span>` : ''}${acts}</div></div>`;
  }).join('');
  h += localShow.map(p => `<div class="you pending">${youImgs(p.imgs || [])}${esc(p.text === '[图片]' && (p.imgs || []).length ? '' : p.text)}</div>`
    + `<div class="ymeta"><span class="${p.acked ? '' : 'sending'}">${p.acked ? (Date.now() - p.t > 30000 && !d.live ? '没开工' : '已送到') : p.quick ? '3 秒后发出' : '发送中…'}</span></div>`).join('');
  if (!d.items.length && !d.live && !localShow.length) h = '<div class="note">这个对话还没有内容</div>';
  if (!d.live) { partialThought = ''; partialThoughtWait = false; }
  if (d.live) {
    const L = d.live;
    if (L.thought !== undefined) partialThought = L.thought || '';
    if (L.thought_wait !== undefined) partialThoughtWait = !!L.thought_wait;
    h += progressMessages(L.updates, `${d.num}:live`);
    if (L.answer) h += `<div class="cl live-answer"><div class="md">${md(L.answer)}</div></div>`;
    if (L.compact) h += `<div class="live"><div class="lh"><i class="spin"></i><span>正在压缩上下文 · 大约一分钟</span></div></div>`;
    else {
      const plan = L.plan || [], done = plan.filter(x => x.status === 'done').length;
      const doing = plan.filter(x => x.status === 'doing'), latest = L.steps.at(-1);
      const t0 = Date.now() / 1000 - (L.elapsed ?? L.minutes * 60);
      const head = doing.length ? doing.map(step => step.text).join('、')
        : plan.length && done === plan.length ? '步骤清单已完成'
        : latest ? '最近操作 · ' + latest : L.elapsed < 20 ? '收到了，正在开工' : '在想…';
      const at = L.progress ? `${esc(L.progress)} · ` : '';
      const popen = openProc.has('plan');
      const progress = plan.length
        ? `<button class="pbar" data-p="plan" aria-expanded="${popen}" aria-label="${popen ? '收起步骤' : '看全部步骤'}">${plan.map(x => `<i class="${x.status}"></i>`).join('')}</button>`
        : '<div class="pbar pbar-activity" role="progressbar" aria-label="任务进行中"><i class="doing" aria-hidden="true"></i></div>';
      const pop = openProc.has('live');
      const hasLiveThought = !!partialThought;
      const liveMark = partialThought ? thoughtLandmark(partialThought) : '';
      const commandsOpen = !!$(`#col .live[data-session="${d.num}"] .command-jobs[open]`);
      const hasProc = (L.process || []).length > 0;
      h += `<div class="live" data-session="${d.num}"><div class="lh"><i class="spin"></i><span class="lt">${esc(head)}</span></div>
      <div class="lsub">${at}<b class="tick" data-t0="${t0}">${dur(L.elapsed ?? L.minutes * 60)}</b>${L.injected ? ` · 插话 ${L.injected} 次` : ''}</div>
      <button class="lthought ${pop ? 'open' : ''}" data-p="live" type="button"${liveMark ? '' : ' hidden'}>${ICON.bulb}<span class="lth-t">${esc(liveMark)}</span><span class="lth-ar">${ICON.chev}</span></button>
      ${progress}${popen ? planHTML(plan) : ''}
      <div class="silence" data-t0="${Date.now() / 1000 - (L.idle || 0)}"></div>${agentsHTML(L.agents || [], commandsOpen)}
      ${hasProc ? `<button class="ptog ${pop ? 'open' : ''}" data-p="live">${ICON.chev}看过程 · ${L.process.length} 条</button>` : ''}${pop && (hasProc || hasLiveThought) ? procHTML(L.process || [], 'live') : ''}</div>`;
    }
  }
  const restQ = (d.queue || []).filter(q => !shownQ.has(q));
  if (restQ.length) h += `<div class="queue">接下来：${restQ.map(esc).join('；')}</div>`;
  if (d.live && d.live.confirm) h += `<div class="confirm"><div class="q">等你确认：${esc(d.live.confirm.what)}</div>
      <div class="cw"><button class="ib cpy" data-tip="复制" aria-label="复制"><svg viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2.5"/><path d="M15 9V6.5A2.5 2.5 0 0 0 12.5 4h-6A2.5 2.5 0 0 0 4 6.5v6A2.5 2.5 0 0 0 6.5 15H9"/></svg></button><pre>${esc(d.live.confirm.cmd)}</pre></div><div class="cb"><button class="ok" data-allow="1">允许</button><button data-allow="0">不允许</button></div>
</div>`;
  if (d.limit) h += `<div class="limit"><div class="q">额度用完了 · ${esc(d.limit.at)} 恢复${d.limit.auto ? '后自动接着做' : ''}</div>
      ${(d.relay_targets || []).length ? `<div class="lw">不想等：换一家接着做，远窗把这边的记录整理成交接材料带过去。</div>` : ''}
      <div class="lb">${(d.relay_targets || []).map(a => relayAlt(a, `换 ${a.label} 接着做`, 'pill on')).join('')}<button class="pill" id="autoRes">${d.limit.auto ? '别自动接' : '恢复后自动接着做'}</button></div></div>`;
  if (d.decision) h += `<div class="ask">${d.decision.options.map(([k, v]) =>
      `<button class="opt ${k === d.decision.recommend ? 'rec' : ''}" data-k="${k}" data-v="${esc(v)}"><span class="k">${k}</span><span class="v">${esc(v)}${k === d.decision.recommend && d.decision.reason ? `<small class="option-reason">${esc(d.decision.reason)}</small>` : ''}</span>${k === d.decision.recommend ? '<span class="tag">推荐</span>' : ''}</button>`).join('')}</div>`;
  setTimeout(showPartial);
  const pos = {};
  document.querySelectorAll('.live .plist[data-pid]').forEach(x => { pos[x.dataset.pid] = {top: x.scrollTop, end: x.dataset.reading !== '1' && scrollGap(x) < 4, reading: x.dataset.reading}; });
  const sameS = prevMotionSession === d.num;
  const hadLive = !!$('#col .live'), hadConfirm = !!$('#col .confirm'), hadLimit = !!$('#col .limit');
  const prevYw = document.querySelectorAll('#col .yw').length;
  updateThreadRows($('#col'), h);
  if (sameS) {
    if (!hadLive) $('#col .live')?.classList.add('just-entered');
    if (!hadConfirm) $('#col .confirm')?.classList.add('just-entered');
    if (!hadLimit) $('#col .limit')?.classList.add('just-entered');
    const yws = document.querySelectorAll('#col .yw');
    if (yws.length > prevYw) yws[yws.length - 1].classList.add('just-entered');
  }
  prevMotionSession = d.num;
  if (justOpenedProc) {
    const selProc = justOpenedProc === 'plan' ? '#col .plan[data-p="plan"]' : `#col .plist[data-pid="${CSS.escape(justOpenedProc)}"]`;
    document.querySelector(selProc)?.classList.add('just-opened');
    justOpenedProc = '';
  }
  showThought();
  renderMermaid($('#col'));
  renderMath($('#col'));
  document.querySelectorAll('.live .plist[data-pid]').forEach(x => { const p = pos[x.dataset.pid];
    if (p && p.reading) x.dataset.reading = p.reading;
    x.scrollTop = p && !p.end ? p.top : x.scrollHeight;
    let top = x.scrollTop;
    const pause = () => { x.dataset.reading = '1'; feedScroll.pause(); };
    const resume = () => { delete x.dataset.reading; x.scrollTop = x.scrollHeight; top = x.scrollTop; feedScroll.resumeAtEnd(); };
    x.addEventListener('wheel', e => { if (e.deltaY < 0 && x.scrollTop > 0) pause(); }, {passive: true});
    x.addEventListener('scroll', () => {
      if (!x.isConnected) return;
      const current = Math.max(0, x.scrollTop);
      if (current < Math.min(top, x.scrollHeight - x.clientHeight)) pause();
      else if (current > top && scrollGap(x) < 4) resume();
      top = x.scrollTop;
    }, {passive: true});
    const jb = x.querySelector('.pjump');
    if (jb) jb.onclick = e => { e.stopPropagation(); resume(); };
  });
  document.querySelectorAll('.confirm [data-allow]').forEach(b => b.onclick = async () => {
    const allow = b.dataset.allow === '1'; b.parentElement.querySelectorAll('button').forEach(x => x.disabled = true);
    b.innerHTML = '<i class="spin"></i>' + (allow ? '允许' : '不允许');
    await api('confirm/' + sel, {allow}).catch(() => {}); lastKey = ''; loadThread();
  });
  document.querySelectorAll('.ptog, .lthought[data-p], .plan[data-p], .pbar[data-p]').forEach(b => b.onclick = () => { const k = b.dataset.p;
    if (openProc.has(k)) openProc.delete(k); else { openProc.add(k); justOpenedProc = k; }
    anchor = {sel: `.${b.classList[0]}[data-p="${CSS.escape(k)}"]`, top: b.getBoundingClientRect().top}; stick = false; lastKey = ''; renderThread(d); });
  document.querySelectorAll('.pt[data-c], .pd[data-c]').forEach(c => c.onclick = () => {
    const k = c.dataset.c; c.classList.toggle('clamp') ? unclamp.delete(k) : unclamp.add(k); });
  // 你说的话：有鼠标时悬停出图标，手机上点一下气泡出图标
  document.querySelectorAll('.yw .you').forEach(b => b.onclick = e => {
    if (e.target.closest('img, a') || String(getSelection() || '')) return;
    b.parentElement.classList.toggle('show');
  });
  document.querySelectorAll('.ib[data-act]').forEach(b => b.onclick = e => {
    e.stopPropagation();
    const y = b.closest('.yw'), c = b.closest('.cl'), act = b.dataset.act;
    if (act === 'bring') {
      const it = d.items[+(y ? y.dataset.y : c.dataset.i)], ta = $('#ta');
      ta.value += (ta.value ? '\n\n' : '') + '请参考之前这段聊天：\n' + it.text;
      ta.oninput(); ta.focus(); toast('已放入输入框，发送后才带入上下文'); return;
    }
    if (y) {
      const i = +y.dataset.y, text = d.items[i].text.replace(/\n\n（附件已存到[\s\S]*$/, '');
      if (act === 'copy') copyBtn(b, text);
      else if (act === 'back') y.dataset.q ? unqueue(d.num) : rewindSheet(d, prevEnd(i), true);
      else forkAt(d, prevEnd(i) || '', text);
    } else if (c) {
      const it = d.items[+c.dataset.i];
      if (act === 'copy') copyBtn(b, it.text); else if (act === 'listen') speechPlayer.start({...d, num: it.source_num || d.num}, it); else if (act === 'share') openShareDialog(d.num); else forkAt(d, it.end, '');
    }
  });
  document.querySelectorAll('.relaygo').forEach(b => b.onclick = () => openSession(+b.dataset.n));
  document.querySelectorAll('.rwundo').forEach(b => b.onclick = async () => { b.disabled = true; const r = await api('rewind/' + d.num, {cancel: true}).catch(() => null); if (!r || !r.ok) toast(r?.error || '没能撤销，请重试'); lastKey = ''; loadThread(); loadSessions(); });
  if ($('.limit')) bindRelayAlts($('.limit'), d.num, true);
  if ($('#autoRes')) $('#autoRes').onclick = async () => { await manage(d.num, 'autoresume', !d.limit.auto); lastKey = ''; loadThread(); };
  const q = $('#quick'), lastReply = replies.length ? replies[replies.length - 1].text : '';
  const currentSession = sessions.find(x => x.num === d.num) || {};
  const approve = (lastReply.match(/批准本会话编辑：[^\n`]+/g) || []);
  const yesNo = /(吗|么|是否|要不要|对不对|行不行|可不可以|好不好|对吧)[？?]\s*$/.test((d.awaiting || '').trim());
  const ghostSuggest = !d.live && !d.decision && !d.limit && !d.readonly && !approve.length
    && d.suggested_reply && (!d.awaiting || d.awaiting_kind === 'suggest') ? d.suggested_reply : '';
  // 按它最后说的给几个最可能的回答：批准编辑、是 / 不是、好的 / 按推荐、停了或出错了就“继续”；长句预测收进输入框浅灰预填
  const quick = d.live || d.decision || d.limit ? []
    : approve.length ? [[`批准（${approve.length} 处）`, approve.join('\n')], ['先不改', '先不改']]
    : ghostSuggest ? []
    : d.awaiting_kind === 'suggest' ? [['好，做吧', '好，做吧'], ['不用了', '不用了']]
    : d.awaiting && yesNo ? [['是', '是'], ['不是', '不是'], ['先不做', '先不做']]
    : d.awaiting ? [['好的', '好的'], ['就按你推荐的', '就按你推荐的'], ['先不做', '先不做']]
    : currentSession.status === 'error' || /\[Request interrupted|已停下|停下了/.test(lastReply.slice(-80)) ? [['继续', '继续']] : [];
  const canDismiss = !d.live && !d.limit && ((d.awaiting && (!ghostSuggest || d.awaiting_kind !== 'suggest')) || currentSession.status === 'error');
  q.hidden = !quick.length && !canDismiss;
  q.innerHTML = quick.map(([t], i) => `<button data-i="${i}">${esc(t)}</button>`).join('') + (canDismiss ? '<button data-dismiss="1">不用回答了</button>' : '');
  const dm = q.querySelector('[data-dismiss]');
  if (dm) dm.onclick = async () => { q.hidden = true; if (await manage(d.num, 'dismiss')) { lastKey = ''; loadThread(); } };
  q.querySelectorAll('button[data-i]').forEach(b => {
    const [, text, draft] = quick[+b.dataset.i];
    if (draft) {
      b.onclick = () => {
        const ta = $('#ta');
        if (!ta.value.split('\n').includes(text)) ta.value += (ta.value ? '\n' : '') + text;
        ta.oninput(); ta.focus();
      };
      return;
    }
    let timer = 0, longed = false;
    const fill = () => { longed = true; const ta = $('#ta'); ta.value = text; ta.oninput(); ta.focus(); };
    b.addEventListener('touchstart', () => { longed = false; timer = setTimeout(fill, 450); }, {passive: true});
    b.addEventListener('touchend', () => clearTimeout(timer)); b.addEventListener('touchmove', () => clearTimeout(timer), {passive: true});
    b.oncontextmenu = e => { e.preventDefault(); fill(); };
    b.onclick = () => { if (longed) { longed = false; return; } q.hidden = true; quickSend(d.num, text, b.textContent); };
  });
  renderRelay(d);
  const hint = $('#hint'), fh = d.five_hour, risky = fh && fh.pct >= 90 && d.usage && d.usage.mkey === 'opus' && !d.live && !d.limit;
  if (hint) { hint.hidden = !risky; hint.textContent = risky ? `5 小时额度已用 ${fh.pct}%${fh.reset ? ` · ${fh.reset} 重置` : ''}` : ''; }
  if (d.usage) renderUsage({...d.usage, readonly: !!d.readonly});
  if (!mpOpen && d.usage) renderModel({model: d.usage.mkey || (d.readonly ? 'claude' : 'gpt'), label: d.usage.model === '默认模型' ? '' : d.usage.model, effort: d.usage.ekey || 'medium', engine_model: d.usage.emodel || '', readonly: !!d.readonly}, st => api('settings/' + sel, st), false);
  $('#headActs').innerHTML = '';
  if (me.course_url) {
    const trial = new URL(me.course_url, location.origin), spot = d.ext?.course?.feedback;
    if (spot?.section) trial.searchParams.set('xe_sec', spot.section);
    if (Number.isInteger(spot?.screen)) trial.searchParams.set('xe_scr', spot.screen);
    $('#headActs').innerHTML = `<a class="pill" href="${esc(trial.pathname + trial.search)}">返回试课</a>`;
  }
  XE.emit('thread', d);   // 标题栏右边留给扩展
  const ta = $('#ta');
  if (ta) {
    ta.disabled = !!d.readonly;
    if (ghostSuggest) ta.dataset.ghost = ghostSuggest; else delete ta.dataset.ghost;
    ta.placeholder = d.readonly ? '历史 Claude 对话（只读）— 点右上角可接力到 GPT / Gemini'
      : d.live && d.live.compact ? '说点什么…' : d.live ? '插话…'
      : d.awaiting && d.awaiting_kind !== 'suggest' ? '回答它的问题…'
      : ghostSuggest || '说点什么…';
  }
  setComposerLive(d.num, !!(d.live && !d.live.compact), !!d.readonly);
  document.querySelectorAll('.opt').forEach(b => b.onclick = async () => {
    document.querySelectorAll('.opt').forEach(x => x.disabled = true);
    b.querySelector('.k').innerHTML = '<i class="spin"></i>';
    const text = `选 ${b.dataset.k}：${b.dataset.v}`;
    const item = {text, t: Date.now(), base: saidBase(d.num, text)};
    (pending[d.num] ||= []).push(item);
    const r = await api('send', {num: d.num, text}).catch(() => null);
    if (r?.ok) item.acked = true;
    else { pending[d.num] = pending[d.num].filter(p => p !== item); toast('没发出去，再点一次'); }
    lastKey = ''; loadThread(); loadSessions();
  });
  tickSilence();   // 先填好“没动静”那行，再定位置
  const cls = document.querySelectorAll('#col .cl'), lastCl = cls[cls.length - 1];
  const an = anchor && document.querySelector('#col ' + anchor.sel);
  const hit = searchHit && $('#col [data-search-hit]');
  const body = hit && (hit.matches('details') ? hit : hit.querySelector('.you, .md') || hit);
  const mark = body && markSearchText(body, searchHit.q);
  const viewTop = feed.getBoundingClientRect().top;
  const replyTop = lastCl && lastCl.getBoundingClientRect().top - viewTop;
  if (hit && !searchHit.jumped) {
    searchHit.jumped = true;
    stick = false;
    feedScroll.setTop(feed.scrollTop + (mark || hit).getBoundingClientRect().top - viewTop - 24);
  } else if (an) {
    feedScroll.setTop(feed.scrollTop + an.getBoundingClientRect().top - anchor.top);
    anchor = null;
  } else if (near && fresh && lastCl && replyTop - 12 < scrollGap(feed) - 4) {
    stick = false;
    feedScroll.setTop(feed.scrollTop + replyTop - 12);
  } else feedScroll.restore();
}
function markSearchText(root, query) {
  // Markdown 可能把一次命中拆成多个文本节点，保留原有链接和格式。
  const text = root.textContent;
  const start = text.toLowerCase().indexOf(query.toLowerCase());
  if (start < 0) return null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const end = start + query.length;
  const ranges = [];
  let offset = 0;
  for (let node; offset < end && (node = walker.nextNode());) {
    const next = offset + node.length;
    if (next > start) {
      const range = document.createRange();
      range.setStart(node, Math.max(0, start - offset));
      range.setEnd(node, Math.min(node.length, end - offset));
      ranges.push(range);
    }
    offset = next;
  }
  let first = null;
  for (const range of ranges) {
    const mark = document.createElement('mark');
    range.surroundContents(mark);
    first ||= mark;
    mark.closest('details.code')?.setAttribute('open', '');
  }
  return first;
}
const replyCount = {}, sentImgs = new Map();

// 回复底下的链接按钮（扩展附的）：扩展可以先改一改地址和字
function linkPill(x0, it, d) {
  const x = XE.pipe('link', {...x0}, it, d);
  return `<a class="pill" href="${esc(x.url)}" target="_blank" title="${esc(x.title || '')}">${ICON[x.icon] || ICON.list}<span>${esc(x.label || '打开')}</span>${x.title ? `<small>${esc(x.title)}</small>` : ''}</a>`;
}
// 快捷回答：先显示出去，3 秒内能撤回（点错了不至于真发出去）
function quickSend(num, text, label) {
  const item = {text, t: Date.now(), quick: true, base: saidBase(num, text)};
  (pending[num] ||= []).push(item); lastKey = ''; loadThread();
  const timer = setTimeout(async () => { item.quick = false; lastKey = ''; loadThread();
    const r = await api('send', {num, text}).catch(() => null); if (r && r.ok) item.acked = true; else { pending[num] = (pending[num] || []).filter(p => p !== item); toast('没发出去，再点一次'); }
    lastKey = ''; loadThread(); loadSessions(); }, 3000);
  toast(`发出“${label.length > 12 ? label.slice(0, 12) + '…' : label}”`, '撤回', () => {
    clearTimeout(timer); pending[num] = (pending[num] || []).filter(p => p !== item); lastKey = ''; loadThread();
  }, 3000);
}
// 撤回还排着没开始的那句：放回输入框
async function unqueue(num) {
  const r = await api('unqueue/' + num, {}).catch(() => null);
  if (!r || !r.ok) return toast((r && r.error) || '没撤回，再试一次');
  pending[num] = []; const ta = $('#ta'); if (ta) { ta.value = r.text; ta.oninput(); ta.focus(); }
  toast('已撤回'); lastKey = ''; loadThread();
}
// 回到某条回复：之后的收起，下一句从这里接着说；可选把之后改过的文件也退回去
function rewindSheet(d, to, undoLast) {
  const k = d.items.findIndex(i => i.who === 'claude' && i.end === to); if (k < 0) return toast('回不去了（在压缩之前）');
  const n = d.items.slice(k + 1).filter(i => i.who === 'you').length;
  const el = sheet(`<h2 id="rewindTitle">${undoLast ? '回退到这句之前？' : '回到这条回复？'}</h2>
    <p class="rewind-summary">${undoLast ? `收起这句${n > 1 ? `及之后 ${n - 1} 轮对话` : ''}，原话放回输入框。` : `收起之后 ${n} 轮对话，从这里继续。`}${d.live ? '正在进行的任务会先停止。' : ''}</p>
    <label class="rewind-option"><span>同时恢复文件</span><input type="checkbox" id="rwf"></label>
    <div class="rewind-error" id="rewindError" role="alert" hidden></div>
    <div class="rewind-actions"><button id="rwno">取消</button><button class="on" id="rwok">确认回退</button></div>`);
  el.classList.add('rewind-dialog');
  const panel = el.querySelector('.box'); panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-modal', 'true'); panel.setAttribute('aria-labelledby', 'rewindTitle');
  const escape = e => { if (e.key === 'Escape' && !el.querySelector('#rwok').disabled) el.remove(); };
  el.addEventListener('keydown', escape); el.querySelector('#rwno').focus();
  el.querySelector('#rwno').onclick = () => el.remove();
  el.querySelector('#rwok').onclick = async () => {
    const b = el.querySelector('#rwok'); b.disabled = true; el.querySelector('#rwno').disabled = true; el.onclick = e => e.stopPropagation(); b.innerHTML = '<i class="spin"></i>' + (d.live ? '先停下再回去…' : '正在回去…');
    const r = await api('rewind/' + d.num, {to, files: !!el.querySelector('#rwf')?.checked}).catch(() => null);
    if (!r || !r.ok) { const err = el.querySelector('#rewindError'); err.hidden = false; err.textContent = (r && r.error) || '没回去，再试一次'; b.disabled = false; el.querySelector('#rwno').disabled = false; b.textContent = '确认回退'; return; }
    el.remove();
    pending[d.num] = [];
    if (undoLast && r.text) { const ta = $('#ta'); if (ta) { ta.value = r.text.replace(/\n\n（附件已存到[\s\S]*$/, ''); ta.oninput(); } }
    lastKey = ''; loadThread(); loadSessions();
  };
}
// 复制、回退、分叉：和 Claude 一样是一排小图标，悬停出名字
const IB = {
  bring: '<svg viewBox="0 0 24 24"><path d="M4 5h12v9H9l-5 4V5zM14 19h6M17 16v6"/></svg>',
  copy: '<svg viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2.5"/><path d="M15 9V6.5A2.5 2.5 0 0 0 12.5 4h-6A2.5 2.5 0 0 0 4 6.5v6A2.5 2.5 0 0 0 6.5 15H9"/></svg>',
  back: '<svg viewBox="0 0 24 24"><path d="M4 12a8 8 0 1 0 2.35-5.65L4 8.7"/><path d="M4 4v4.7h4.7"/></svg>',
  fork: '<svg viewBox="0 0 24 24"><path d="M3 12h6.5l8.5-7"/><path d="M13.5 5H18v4.5"/><path d="M9.5 12l8.5 7M13.5 19H18v-4.5"/></svg>',
  listen: '<svg viewBox="0 0 24 24"><path d="m11 5-6 4H2v6h3l6 4zM15 8a6 6 0 0 1 0 8M18 5a10 10 0 0 1 0 14"/></svg>',
  share: '<svg viewBox="0 0 24 24"><path d="M12 3v12M8 7l4-4 4 4"/><path d="M4 13v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/></svg>',
  ok: '<svg viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>'};
const ib = (a, t) => `<button class="ib" data-act="${a}" data-tip="${t}" aria-label="${t}">${IB[a]}</button>`;
