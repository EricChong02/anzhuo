// 历史只留一层：列表 → 某个对话。已经在对话（或新对话页）里再切到别的，就替换当前这一层，返回一次就回到列表
// iPhone / iPad（Safari 与主屏幕 App）上调用 pushState 会激活 WebKit 原生截屏右滑返回，
// 既会和页内跟手右滑叠加出两层列表，松手后 popstate 还会再播一次动画导致卡顿；
// 因此在 iOS / iPadOS 上始终用 replaceState，由页内 1:1 实时跟手右滑与返回键统一接管。
const isAppleTouch = () => /iPhone|iPad|iPod/.test(navigator.userAgent || '')
  || (/Macintosh/.test(navigator.userAgent || '') && navigator.maxTouchPoints > 1);
function navTo(state, hash) {
  if (isAppleTouch()) { history.replaceState(state, '', hash); return; }
  const st = history.state;
  if (st && (st.s || st.n || st.a)) history.replaceState(state, '', hash); else history.pushState(state, '', hash);
}
const isSinglePane = () => matchMedia('(max-width:820px), (pointer:coarse) and (max-height:500px)').matches
  || (document.documentElement.classList.contains('ipad') && innerWidth < 1000);
let navAnimTimer = 0, navAnimating = false, sideDeferred = false, eventsDeferred = false, threadDeferred = null, skipNextPopAnim = false;
function syncSideSelection(num) {
  document.querySelectorAll('#list .item.sel').forEach(el => { if (+el.dataset.n !== num) el.classList.remove('sel'); });
  if (num) document.querySelector(`#list .item[data-n="${num}"]`)?.classList.add('sel');
}
function beginNavAnim(ms = 340) {
  if (!isSinglePane() || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const app = $('#app'); if (!app) return;
  navAnimating = true;
  app.classList.add('nav-anim');
  clearTimeout(navAnimTimer);
  navAnimTimer = setTimeout(endNavAnim, ms);
}
function endNavAnim() {
  clearTimeout(navAnimTimer); navAnimTimer = 0;
  if (!navAnimating) return;
  navAnimating = false;
  $('#app')?.classList.remove('nav-anim');
  if (sideDeferred) { sideDeferred = false; renderSideNow(); }
  if (threadDeferred) { const apply = threadDeferred; threadDeferred = null; apply(); }
  if (eventsDeferred) { eventsDeferred = false; connectEvents(); }
}
function scheduleConnectEvents() {
  if (navAnimating) { eventsDeferred = true; return; }
  setTimeout(connectEvents);
}
$('#main')?.addEventListener('transitionend', e => {
  if (e.target === $('#main') && e.propertyName === 'transform') endNavAnim();
});
let searchHit = null;
let feedScroll = null;
const scrollGap = el => el.scrollHeight - el.clientHeight - el.scrollTop;

function wireFeedScroll(feed, initialTop) {
  const col = $('#col'), jump = $('#jump');
  const dock = $('#main .dock'), ta = $('#ta'), box = $('#main .composer'), thumbs = $('#thumbs'), warn = $('#warn');
  let top = 0, reading = null, touchY, dockHeld = false, scrollRaf = 0;
  const processReading = () => col.querySelector('.live .plist[data-reading="1"]');
  // 往上翻着看回复时，空着的输入框缩成一条细条，点一下或回到底部就恢复。进出用不同的距离，免得输入条变矮又触发恢复来回跳
  const fitDock = () => {
    if (!dock || !ta) return;
    const activeInBox = !!(box && box.contains(document.activeElement));
    const idle = !ta.value && !activeInBox && !dockHeld && !document.querySelector('.wmenu') && (!thumbs || thumbs.hidden) && (!warn || warn.hidden) && !$('#send .spin');
    const wantSlim = !stick && idle && scrollGap(feed) > (dock.classList.contains('slim') ? 120 : 240);
    if (dock.classList.contains('slim') !== wantSlim) dock.classList.toggle('slim', wantSlim);
  };
  const updateJump = () => {
    const on = !stick && (feed.scrollHeight - feed.clientHeight > 4 || !!processReading());
    if (jump.classList.contains('on') !== on) jump.classList.toggle('on', on);
    fitDock();
  };
  // 记住正在读的消息及它在屏幕上的位置（二分查找避免每帧 O(N) 强制回流）。上方内容增高后，原来的 scrollTop 会指向别处。
  const remember = () => {
    reading = null;
    if (stick) return;
    const children = col.children, n = children.length;
    if (!n) return;
    const line = feed.getBoundingClientRect().top + 24;
    let lo = 0, hi = n - 1, hitIdx = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (children[mid].getBoundingClientRect().bottom > line) { hitIdx = mid; hi = mid - 1; }
      else lo = mid + 1;
    }
    if (hitIdx < 0) return;
    let row = null;
    for (let i = hitIdx; i < n; i++) { if (children[i].dataset.message) { row = children[i]; break; } }
    if (!row) return;
    const body = row.querySelector(':scope > .md');
    const inBody = body && body.getBoundingClientRect().top <= line;
    reading = {key: row.dataset.message, body: inBody, y: (inBody ? body : row).getBoundingClientRect().top};
  };
  const setTop = y => {
    feed.scrollTop = y;
    top = feed.scrollTop;
    remember();
    updateJump();
  };
  const pause = () => { if (stick) { stick = false; remember(); updateJump(); } };
  const resumeAtEnd = () => {
    if (scrollGap(feed) < 4 && !processReading()) {
      stick = true;
      remember();
      updateJump();
    }
  };
  const sync = () => {
    const max = Math.max(0, feed.scrollHeight - feed.clientHeight);
    const current = Math.max(0, Math.min(feed.scrollTop, max));
    const previous = Math.min(top, max);
    if (current === previous) return;   // 由重画、图片或输入条高度变化引起的滚动不恢复跟随
    if (current < previous) stick = false;
    else resumeAtEnd();
    top = current;
    remember();
    updateJump();
  };
  const syncOnScroll = () => {
    if (scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => { scrollRaf = 0; if (feed.isConnected) sync(); });
  };
  const restore = () => {
    if (stick) { setTop(feed.scrollHeight); return; }
    const row = reading && col.querySelector(`[data-message="${CSS.escape(reading.key)}"]`);
    const el = reading?.body ? row?.querySelector(':scope > .md') : row;
    if (!el) { setTop(top); return; }
    feed.scrollTop += el.getBoundingClientRect().top - reading.y;
    top = feed.scrollTop;
    updateJump();
  };
  const resized = () => { sync(); restore(); };
  const observer = new ResizeObserver(() => {
    if (feed.isConnected) resized(); else observer.disconnect();
  });
  observer.observe(col);
  feed.addEventListener('load', resized, true);
  feed.addEventListener('scroll', syncOnScroll, {passive: true});
  const releaseDock = () => { if (dockHeld) { dockHeld = false; fitDock(); } };
  feed.addEventListener('pointerdown', releaseDock, {passive: true});
  feed.addEventListener('wheel', e => { releaseDock(); if (e.deltaY < 0 && feed.scrollTop > 0) pause(); }, {passive: true});
  feed.addEventListener('touchstart', e => { touchY = e.touches[0]?.clientY; }, {passive: true});
  feed.addEventListener('touchmove', e => {
    releaseDock();
    const y = e.touches[0]?.clientY;
    if (y > touchY && feed.scrollTop > 0) pause();
    touchY = y;
  }, {passive: true});
  feed.addEventListener('keydown', e => {
    releaseDock();
    if (feed.scrollTop > 0 && ['ArrowUp', 'PageUp', 'Home'].includes(e.key)) pause();
  });
  jump.onclick = () => {
    dockHeld = false;
    col.querySelectorAll('.live .plist').forEach(el => { delete el.dataset.reading; el.scrollTop = el.scrollHeight; });
    stick = true;
    restore();
  };
  if (ta && box) {
    ta.addEventListener('focus', () => { dockHeld = false; dock?.classList.remove('slim'); });
    ta.addEventListener('blur', fitDock);
    // 点输入框工具栏（附件、模型等）时，textarea 会先 blur 再触发按钮 click；不能在 blur 时立刻缩回细条把按钮藏掉
    box.addEventListener('pointerdown', e => {
      if (e.target === ta || e.target.closest('#phoneKeyboard')) return;
      dockHeld = true;
      dock?.classList.remove('slim');
    });
    box.addEventListener('click', () => { if (dock?.classList.contains('slim')) ta.focus(); });
  }
  setTop(initialTop);
  return {sync, restore, setTop, pause, resumeAtEnd};
}

function followRelay(num) {
  const feed = $('#feed'), ta = $('#ta');
  const view = feed ? {top: feed.scrollTop, stick, html: $('#col').innerHTML, draft: ta?.value || ''} : null;
  flushComposerText();
  const draft = composerDraft(String(sel));
  if (draft.text || draft.images.length || draft.files.length) {
    composerDrafts.set(String(num), draft);
    saveComposerText(String(num), draft.text);
  }
  relayWait = 0;
  openSession(num, false, view, searchHit);
}
function updateDrawerBadge() {
  const others = (typeof sessions !== 'undefined' ? sessions : []).filter(s => s.num !== sel);
  const urgent = others.some(s => ['awaiting', 'error'].includes(s.status));
  const ready = !urgent && others.some(s => !['running', 'queued'].includes(s.status) && (s.unread || s.suggest));
  const sidebarHidden = !!$('#app')?.classList.contains('sidebar-hidden');
  for (const [btn, show] of [[$('#back'), urgent || ready], [$('#workspaceToggle'), sidebarHidden && (urgent || ready)]]) {
    if (!btn) continue;
    let dot = btn.querySelector('.drawer-dot');
    if (!show) { if (dot) dot.remove(); continue; }
    if (!dot) { dot = document.createElement('i'); dot.className = 'drawer-dot'; btn.appendChild(dot); }
    dot.classList.toggle('w', urgent);
  }
}
function openSession(num, fromPop, view, hit = null, instant = false) {
  const app = $('#app'), wasIn = app.classList.contains('in');
  const single = isSinglePane();
  // 单栏下在抽屉里点了当前已打开的同一个对话：直接丝滑合上抽屉，保留滚动位置与草稿
  if (single && !wasIn && sel === num && !hit && !view && $('#feed')) {
    closeDrawer(instant);
    return;
  }
  const ae = document.activeElement;
  if (ae && single && !wasIn && $('.side')?.contains(ae)) ae.blur();
  searchHit = hit;
  partialText = ''; partialThought = ''; partialThoughtWait = false; threadDeferred = null;
  if (sel && sel !== num) presence(false);
  sel = num; lastKey = '';
  if (!fromPop) navTo({s: num}, '#s' + num);
  const s = sessions.find(x => x.num === num) || {name: '#' + num, cwd: ''};
  const main = $('#main'), ek = engKey(s.engine);
  if (ek) main.dataset.engine = ek; else delete main.dataset.engine;
  main.innerHTML = `<div class="head"><button class="icon-btn back" id="back" aria-label="打开侧栏">${ICON.drawer}</button>
      <div class="head-mid"><span class="mpw" id="mpw"></span><span id="hst" hidden></span></div><div class="head-right"><button class="icon-btn head-new" id="headNew" title="新对话" aria-label="新对话">${ICON.compose}</button><span id="usageBox"></span><span id="headActs"></span></div></div>
    <div class="feed" id="feed"><div class="col" id="col"><div class="note">读取中…</div></div></div>
    ${composerHTML('说点什么…')}`;
  $('#back').onclick = () => openDrawer();
  $('#headNew').onclick = () => openNew();
  if (instant && single) {
    app.classList.add('nav-instant');
    app.classList.add('in');
    void app.offsetWidth;
    app.classList.remove('nav-instant');
  } else {
    if (!wasIn && single) beginNavAnim(340);
    app.classList.add('in');
  }
  presence(true);
  const feed = $('#feed');
  // 刚点进来：一直贴着最下面（图片、在做卡片后加载撑高也跟着到底），直到你自己往上翻
  stick = hit ? false : view ? view.stick : true;
  if (view) $('#col').innerHTML = view.html;
  feedScroll = wireFeedScroll(feed, view?.top || 0);
  setComposerLive(num, false, false);
  wireComposer((text, attachments) => ({num, text, ...attachments}), (text, imgs) => { const p = {text, imgs, t: Date.now(), base: saidBase(num, text)}; (pending[num] ||= []).push(p); return p; });
  if (view && view.draft && $('#ta')) { $('#ta').value = view.draft; $('#ta').oninput(); }
  if (single && !wasIn) syncSideSelection(num); else renderSide();
  updateDrawerBadge();
  headStatus(); if (!view && !hit) showCached(num);
  scheduleConnectEvents();
  loadThread();
}

// 告诉 Mac“我正开着这个对话看”：做完时不再弹通知、不发钉钉（切走、锁屏、5 分钟没碰就不算在看）
// Mac 屏幕灭了 Safari 仍算“可见”，只能看人有没有碰：点、按键、滚轮、移鼠标（不算自动滚动）
const LOOK_IDLE = 300000;
let lastAct = Date.now(), looked = false;
const looking = () => !!sel && !document.hidden && document.hasFocus() && Date.now() - lastAct < LOOK_IDLE && (!isSinglePane() || $('#app')?.classList.contains('in'));
for (const ev of ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart', 'focus'])
  addEventListener(ev, () => { const back = !looked; lastAct = Date.now(); if (back && looking()) { looked = true; presence(true); } }, {passive: true, capture: true});
function presence(on) {
  const body = JSON.stringify({num: sel || 0, visible: !!(on && looking()), v: 2});
  if (!on && navigator.sendBeacon) navigator.sendBeacon('/_x/api/presence', new Blob([body], {type: 'application/json'}));
  else fetch('/_x/api/presence', {method: 'POST', headers: {'Content-Type': 'application/json'}, body, keepalive: true}).catch(() => {});
}
setInterval(() => { const on = looking(); if (sel && (on || looked)) presence(on); looked = on; }, 15000);
addEventListener('pagehide', () => presence(false));

function openDrawer(instant = false) {
  const app = $('#app'), wasIn = app.classList.contains('in'), single = isSinglePane();
  if (!single) return;
  const ae = document.activeElement;
  if (ae && $('#main')?.contains(ae)) ae.blur();
  if (typeof swCloseAll === 'function') swCloseAll();
  presence(false);
  if (!instant && wasIn) {
    beginNavAnim(340);
    app.classList.remove('in');
  } else {
    const had = app.classList.contains('nav-instant');
    if (instant && !had) app.classList.add('nav-instant');
    app.classList.remove('in');
    if (instant && !had) { void app.offsetWidth; app.classList.remove('nav-instant'); }
  }
}

function closeDrawer(instant = false) {
  const app = $('#app'), wasIn = app.classList.contains('in'), single = isSinglePane();
  if (!single || wasIn) return;
  const ae = document.activeElement;
  if (ae && $('.side')?.contains(ae)) ae.blur();
  if (typeof swCloseAll === 'function') swCloseAll();
  if (!instant) {
    beginNavAnim(340);
    app.classList.add('in');
  } else {
    const had = app.classList.contains('nav-instant');
    if (!had) app.classList.add('nav-instant');
    app.classList.add('in');
    if (!had) { void app.offsetWidth; app.classList.remove('nav-instant'); }
  }
  if (sel) { presence(true); loadThread(); }
}

function goList(instant = false) {
  if (isSinglePane()) return openDrawer(instant);
  const app = $('#app');
  const ae = document.activeElement;
  if (ae && $('#main')?.contains(ae)) ae.blur();
  presence(false); sel = null; searchHit = null; threadDeferred = null; delete $('#main').dataset.engine;
  if (location.hash) history.replaceState(null, '', location.pathname);
  app.classList.remove('in');
  renderSide();
  setTimeout(connectEvents);
}

// 手机 / 窄屏 Push 侧边抽屉双向 1:1 跟手拖拽（对标 ChatGPT iOS）
(() => {
  const app = $('#app'), main = $('#main'), side = $('.side'), scrim = $('#sideScrim'), cover = $('#drawerCover');
  if (!app || !main || !side) return;
  let mode = '', tracking = false, dragging = false, startX = 0, startY = 0, lastX = 0, lastT = 0, vx = 0, dw = 320, finishing = false;
  const drawerW = () => Math.max(1, side.getBoundingClientRect().width || Math.min((app.clientWidth || innerWidth) * 0.82, 336));
  const blocked = t => !!document.querySelector('.lightbox,.amenu,.sheet,.mmenu,.wmenu')
    || !!t?.closest?.('.mp-rail,input[type="range"]');
  const canScrollLeft = el => {
    for (let p = el; p && p !== main; p = p.parentElement) {
      if (p.scrollLeft > 0 && p.scrollWidth > p.clientWidth + 1) return true;
    }
    return false;
  };
  const clearInline = () => {
    main.style.transform = ''; main.style.transition = ''; main.style.borderRadius = ''; main.style.boxShadow = '';
    side.style.transform = ''; side.style.transition = '';
    if (scrim) { scrim.style.opacity = ''; scrim.style.transition = ''; }
    if (cover) { cover.style.transform = ''; cover.style.transition = ''; }
    app.classList.remove('nav-dragging');
  };
  const applyProgress = p => {
    const x = p * dw;
    main.style.transform = `translate3d(${x.toFixed(1)}px,0,0)`;
    main.style.borderRadius = `${(22 * p).toFixed(1)}px 0 0 ${(22 * p).toFixed(1)}px`;
    side.style.transform = `translate3d(${(-18 * (1 - p)).toFixed(3)}%,0,0)`;
    if (scrim) scrim.style.opacity = String((1 - p).toFixed(3));
    if (cover) cover.style.transform = `translate3d(${x.toFixed(1)}px,0,0)`;
  };
  const settle = (open, p) => {
    const dist = open ? 1 - p : p;
    const ms = Math.max(130, Math.min(240, Math.round(dist * 260)));
    const curve = `${ms}ms cubic-bezier(.32,.72,0,1)`;
    finishing = true;
    main.style.transition = `transform ${curve}, border-radius ${curve}`;
    side.style.transition = `transform ${curve}`;
    if (scrim) scrim.style.transition = `opacity ${curve}`;
    if (cover) cover.style.transition = `transform ${curve}`;
    applyProgress(open ? 1 : 0);
    let done = false;
    const cleanup = () => {
      if (done) return; done = true; finishing = false;
      app.classList.add('nav-instant');
      if (open) openDrawer(true); else closeDrawer(true);
      clearInline();
      void app.offsetWidth;
      app.classList.remove('nav-instant');
    };
    main.addEventListener('transitionend', e => { if (e.target === main && e.propertyName === 'transform') cleanup(); }, {once: true});
    setTimeout(cleanup, ms + 60);
  };

  // 手势 A：在主视图向右滑拉出侧边抽屉（左半区及中部皆可单手轻松触发，避开横向滚动区域）
  main.addEventListener('touchstart', e => {
    if (finishing || !isSinglePane() || !app.classList.contains('in') || e.touches.length !== 1) return;
    const t = e.touches[0], vw = app.clientWidth || innerWidth;
    if (t.clientX > vw * 0.72 || blocked(e.target) || canScrollLeft(e.target)) return;
    mode = 'open'; tracking = true; dragging = false;
    startX = lastX = t.clientX; startY = t.clientY; lastT = performance.now(); vx = 0;
    dw = drawerW();
  }, {passive: true});
  main.addEventListener('touchmove', e => {
    if (!tracking || mode !== 'open') return;
    if (e.touches.length !== 1) { tracking = false; if (dragging) { dragging = false; clearInline(); } return; }
    const t = e.touches[0], dx = t.clientX - startX, dy = t.clientY - startY;
    if (!dragging) {
      if (Math.abs(dy) > 10 && Math.abs(dy) >= Math.abs(dx)) { tracking = false; return; }
      if (dx > 10 && dx > Math.abs(dy) * 1.4) {
        dragging = true;
        const ae = document.activeElement; if (ae && main.contains(ae)) ae.blur();
        endNavAnim();
        app.classList.add('nav-dragging');
      } else return;
    }
    if (e.cancelable) e.preventDefault();
    const now = performance.now(), dt = Math.max(1, now - lastT);
    vx = (t.clientX - lastX) / dt;
    lastX = t.clientX; lastT = now;
    const p = Math.max(0, Math.min(1, dx / dw));
    applyProgress(p);
  }, {passive: false});
  const finishOpen = cancelled => {
    if (!tracking || mode !== 'open') return;
    tracking = false;
    if (!dragging) return;
    dragging = false;
    const dx = Math.max(0, lastX - startX), p = Math.max(0, Math.min(1, dx / dw));
    const commit = !cancelled && (p >= 0.28 || (dx > 32 && vx > 0.32));
    settle(commit, p);
  };
  main.addEventListener('touchend', () => finishOpen(false), {passive: true});
  main.addEventListener('touchcancel', () => finishOpen(true), {passive: true});

  // 手势 B：点击右侧露出的主画布边缘立即收起抽屉；向左滑 1:1 跟手收起抽屉
  if (cover) {
    let moved = false;
    cover.addEventListener('click', () => {
      if (moved || finishing || !isSinglePane() || app.classList.contains('in')) return;
      closeDrawer();
    });
    cover.addEventListener('touchstart', e => {
      moved = false;
      if (finishing || !isSinglePane() || app.classList.contains('in') || e.touches.length !== 1) return;
      const t = e.touches[0];
      mode = 'close'; tracking = true; dragging = false;
      startX = lastX = t.clientX; startY = t.clientY; lastT = performance.now(); vx = 0;
      dw = drawerW();
    }, {passive: true});
    cover.addEventListener('touchmove', e => {
      if (!tracking || mode !== 'close') return;
      if (e.touches.length !== 1) { tracking = false; if (dragging) { dragging = false; clearInline(); } return; }
      const t = e.touches[0], dx = t.clientX - startX, dy = t.clientY - startY;
      if (Math.hypot(dx, dy) > 6) moved = true;
      if (!dragging) {
        if (Math.abs(dy) > 10 && Math.abs(dy) >= Math.abs(dx)) { tracking = false; return; }
        if (dx < -8 && Math.abs(dx) > Math.abs(dy) * 1.2) {
          dragging = true;
          const ae = document.activeElement; if (ae && side.contains(ae)) ae.blur();
          endNavAnim();
          app.classList.add('nav-dragging');
        } else return;
      }
      if (e.cancelable) e.preventDefault();
      const now = performance.now(), dt = Math.max(1, now - lastT);
      vx = (t.clientX - lastX) / dt;
      lastX = t.clientX; lastT = now;
      const p = Math.max(0, Math.min(1, 1 + dx / dw));
      applyProgress(p);
    }, {passive: false});
    const finishClose = cancelled => {
      if (!tracking || mode !== 'close') return;
      tracking = false;
      if (!dragging) return;
      dragging = false;
      const dx = Math.min(0, lastX - startX), p = Math.max(0, Math.min(1, 1 + dx / dw));
      const commitClose = !cancelled && (p <= 0.72 || (-dx > 28 && vx < -0.32));
      settle(!commitClose, p);
    };
    cover.addEventListener('touchend', () => finishClose(false), {passive: true});
    cover.addEventListener('touchcancel', () => finishClose(true), {passive: true});
  }
})();
// 实时推送：Mac 那边一有变化就推过来（列表 s、这个对话 t、正在写的回复 p、正在想的思路 th），不再每几秒问一次
let es = null, esNum = -1, esOk = false, lastPoll = 0, partialText = '', partialThought = '', partialThoughtWait = false, partialOpen = false;
const pushOn = () => 'Notification' in window && Notification.permission === 'granted';
function connectEvents() {
  const n = sel || 0;
  if (es && esNum === n && es.readyState !== 2) return;
  if (es) es.close();
  esNum = n; esOk = false;
  es = new EventSource('/_x/api/events?num=' + n);
  const stream = es;
  es.onopen = () => {
    if (es !== stream) return;
    esOk = true;
    document.documentElement.classList.remove('stream-reconnecting');
    setOffline(false);
    // 服务端用建连时的状态作基线，首次连接和恢复后都需要读取一次当前快照。
    loadSessions(); loadThread();
  };
  es.onerror = () => {
    if (es !== stream) return;
    esOk = false; document.documentElement.classList.add('stream-reconnecting');
    setConn('wait');
  };          // 浏览器会自己重连；期间退回定时问
  es.addEventListener('s', () => loadSessions());
  es.addEventListener('t', () => loadThread());
  es.addEventListener('p', e => { partialText = JSON.parse(e.data).text || ''; showPartial(); });
  es.addEventListener('th', e => { const d = JSON.parse(e.data); partialThought = d.text || ''; partialThoughtWait = !!d.wait; showThought(); });
}
function showThought() {
  const live = document.querySelector('.live');
  if (!live) return;
  const bar = live.querySelector('.lthought');
  const mark = partialThought ? thoughtLandmark(partialThought) : '';
  if (bar) {
    bar.hidden = !mark;
    if (mark) {
      const span = bar.querySelector('.lth-t');
      if (span && span.textContent !== mark) span.textContent = mark;
      bar.classList.toggle('open', openProc.has('live'));
    }
  }
  const plist = live.querySelector('.plist[data-pid="live"]');
  if (!plist) return;
  let st = plist.querySelector('.pi.think.streaming');
  if (!partialThought) { if (st) st.remove(); return; }
  const atEnd = plist.dataset.reading !== '1' && scrollGap(plist) < 8;
  if (!st) {
    st = document.createElement('div');
    st.className = 'pi think streaming';
    const jb = plist.querySelector('.pjump');
    if (jb) jb.insertAdjacentElement('beforebegin', st);
    else plist.append(st);
  }
  st.innerHTML = `${ICON.bulb}<div class="pt think-box"><div class="think-md md">${md(partialThought)}<i class="caret"></i></div></div>`;
  if (atEnd) plist.scrollTop = plist.scrollHeight;
}
function showPartial() {
  const live = document.querySelector('.live'), feed = $('#feed');
  if (!feed) return;
  feedScroll.sync();
  let el = document.querySelector('#col .live-draft');
  if (!live || !partialText) { if (el) { el.remove(); feedScroll.restore(); } return; }
  if (!el) { el = document.createElement('div'); el.className = 'cl live-draft';
    live.insertAdjacentElement('beforebegin', el); }
  // 流式正文也放聊天区，完整显示；写完后由归档正文接替。
  el.innerHTML = `<div class="md">${md(partialText)}<i class="caret"></i></div>`;
  feedScroll.restore();
}

// 点手机通知进来：打开通知说的那个对话。编号可能在地址里（?s=4），也可能在后台脚本记下的缓存里，或者直接发消息过来
async function openFromNotice() {
  let n = +new URLSearchParams(location.search).get('s') || 0;
  try {
    const c = await caches.open('anzhuo'), r = await c.match('/_x/__open');
    if (r) { n = n || +(await r.text()); await c.delete('/_x/__open'); }
  } catch (e) {}
  if (!n) return false;
  history.replaceState(null, '', location.pathname); openSession(n); return true;
}
if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', e => {
  if (e.data && e.data.open) { caches.open('anzhuo').then(c => c.delete('/_x/__open')).catch(() => {}); openSession(+e.data.open); }
});

// 手机通知：只有加到主屏幕后打开（全屏模式）iPhone 才允许；第一次要点一下“开启通知”，之后每次打开悄悄续上订阅
async function setupPush() {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return;
  const reg = await navigator.serviceWorker.register('/_x/sw.js', {scope: '/_x/'});
  const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone;
  const subscribe = async () => {
    const {key} = await api('push/key');
    const raw = Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/') + '=='.slice(0, (4 - key.length % 4) % 4)), c => c.charCodeAt(0));
    const sub = (await reg.pushManager.getSubscription()) || await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: raw});
    await api('push', sub.toJSON());
  };
  if (Notification.permission === 'granted') return subscribe().catch(() => {});
  if (!standalone || Notification.permission === 'denied') return;
  const b = $('#pushBtn'); b.hidden = false;
  b.onclick = async () => {
    b.querySelector('.nm').textContent = '正在开启…';
    if (await Notification.requestPermission() === 'granted') { await subscribe().catch(() => {}); b.hidden = true; }
    else b.querySelector('.nm').textContent = '没允许通知，可到 设置 → 通知 → 远窗 里打开';
  };
}
setupPush().catch(() => {});

