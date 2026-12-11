// 标记主屏幕独立 App 模式；拦截 App 壳体上的误触双指缩放（保留图片看图器 .lightbox 的缩放手势）
if (matchMedia('(display-mode: standalone)').matches || navigator.standalone) document.documentElement.classList.add('standalone');
for (const ev of ['gesturestart', 'gesturechange']) {
  document.addEventListener(ev, e => { if (!e.target?.closest?.('.lightbox')) e.preventDefault(); }, {passive: false});
}

// 屏幕键盘（或妙控键盘的悬浮快捷条）挡住底部时：页面保持满屏，只把输入条往上挪被挡住的那么多；
// 整页不滚，Safari 为露出输入框滚走的那段拉回来（不然会卡在半截、下面一片空白）
if (window.visualViewport) {
  const vv = visualViewport;
  let lastKb = -1, lastVh = -1, lastKbOpen = null;
  const fit = () => {
    if (scrollX || scrollY) scrollTo(0, 0);
    // 用布局高度（clientHeight）算：iPhone 的 Safari 里 innerHeight 会跟着键盘一起变矮，拿它算会得 0
    const full = document.documentElement.clientHeight || innerHeight;
    // 没有输入框在打字就不可能有键盘：iPad 从后台切回、分屏或台前调度改窗口时 visualViewport 偶尔给出过时的小高度，
    // 又不再发 resize，--kb 卡成几百像素，输入条被顶到屏幕顶、对话区一片空白（2026-11-26）
    const a = document.activeElement;
    const editing = a && (a.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
    const kb = editing ? Math.max(0, Math.round(full - vv.height - vv.offsetTop)) : 0;
    const vh = Math.round(vv.height);
    const kbOpen = kb > 100;
    // 只在数值真变化时写根自定义属性，避免每次滚动都触发整棵 DOM 样式重算
    if (kb !== lastKb) { lastKb = kb; document.documentElement.style.setProperty('--kb', kb + 'px'); }
    if (vh !== lastVh) {
      lastVh = vh;
      document.documentElement.style.setProperty('--visible-height', vh + 'px');
      const t = $('#ta'); if (t && t.oninput) t.oninput();   // 键盘弹起后看得见的区域变小，输入框高度跟着收
    }
    if (kbOpen !== lastKbOpen) { lastKbOpen = kbOpen; document.documentElement.classList.toggle('keyboard-open', kbOpen); }
  };
  // iOS 有时先报中间值、最终值不再发事件：每次变化后再补算两次
  const refitSoon = () => { fit(); setTimeout(fit, 120); setTimeout(fit, 400); };
  vv.addEventListener('resize', refitSoon); vv.addEventListener('scroll', fit); fit();
  addEventListener('resize', refitSoon); addEventListener('orientationchange', refitSoon); addEventListener('pageshow', refitSoon);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refitSoon(); });
  addEventListener('focusin', () => setTimeout(refitSoon, 60));
  addEventListener('focusout', () => setTimeout(fit, 60));
}

Object.assign(XE.lib, {$, esc, ICON, api, sheet, toast, openSession, openNew, ago, agoDays, WHERE_ICON, FOLDER_SAY});
// 从快捷指令唤醒主屏幕 App 时，页面可能没有重载；新建指令也要在恢复前台时识别。
let appReady = false;
function openShortcutNew() {
  if (!appReady || location.hash !== '#new' || document.querySelector('#main .newv')) return false;
  openNew();
  return true;
}
addEventListener('hashchange', openShortcutNew);
addEventListener('pageshow', openShortcutNew);

// 手机/窄屏首次进入的智能默认落地页：
// 1. 等你确认 / 出错（最紧急）→ 2. 正在进行中 / 排队 → 3. 24 小时内刚做好（未读 / 有建议）→ 4. 否则直接进新对话
function pickLandingSession() {
  const byRecent = (a, b) => (b.updated || 0) - (a.updated || 0);
  const list = Array.isArray(sessions) ? sessions : [];
  const urgent = list.filter(s => ['awaiting', 'error'].includes(s.status)).sort(byRecent);
  if (urgent.length) return urgent[0];
  const active = list.filter(s => ['running', 'queued'].includes(s.status)).sort(byRecent);
  if (active.length) return active[0];
  const cutoff = Date.now() / 1000 - 86400;
  const fresh = list.filter(s => (s.unread || s.suggest) && (s.updated || 0) >= cutoff).sort(byRecent);
  if (fresh.length) return fresh[0];
  return null;
}

// 等扩展的脚本（排在这个脚本后面）都跑完再开始，它们才订阅得上第一次拿列表
const boot = async () => {
  // 单栏模式下初始先收起抽屉，避免加载列表期间闪一下侧栏再切走
  if (isSinglePane()) {
    const app = $('#app');
    app.classList.add('nav-instant', 'in');
    void app.offsetWidth;
    app.classList.remove('nav-instant');
  }
  await loadSessions();
  appReady = true;
  const m = location.hash.match(/^#s(\d+)/);
  if (await openFromNotice()) {} else if (m) { history.replaceState(null, '', location.pathname); openSession(+m[1], true, null, null, true); } else if (location.hash === '#new') { history.replaceState(null, '', location.pathname); openNew(true, '', true); }
  else if (location.hash === '#admin') { history.replaceState(null, '', location.pathname); openAdmin(); }
  else {
    const target = pickLandingSession();
    if (target) openSession(target.num, true, null, null, true);
    else openNew(true, '', true);
  }
  // 实时推送连着时只偶尔兜底刷新；断了（换网络、锁屏回来）退回每几秒问一次
  connectEvents();
  setInterval(() => { if (!document.hidden && (!esOk || Date.now() - lastPoll > 20000)) { lastPoll = Date.now(); loadSessions(); } }, 4000);
  setInterval(() => { if (!document.hidden && !esOk) loadThread(); }, 3000);
  setInterval(() => { if (!document.hidden && $('#adm')) loadAdmin(); }, 30000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) lastAct = Date.now(); presence(!document.hidden); if (!document.hidden) { connectEvents(); loadSessions(); if (!openShortcutNew()) { loadThread(); openFromNotice(); } } });
  // 键盘：⌘K 搜对话，⌘⇧O / ⌘N 新对话，⌘↑ ⌘↓ 上一个 / 下一个对话，Esc 回列表（手机上没键盘就用不到）
  addEventListener('keydown', e => {
    if (!e.metaKey && !e.ctrlKey && !e.altKey && !e.isComposing && !e.defaultPrevented && e.key.length === 1 && !coarsePhone()) {   // 焦点不在输入框时直接打字：落进输入框
      const ta = $('#ta'), t = e.target;
      if (ta && t !== ta && !(t.closest && t.closest('input,textarea,select,[contenteditable],button,a,.sheet,.amenu,.lightbox,.modal,[role=dialog]')) && !document.querySelector('.sheet,.amenu,.lightbox,.modal,[role=dialog]')) ta.focus({preventScroll: true});
      return;
    }
    if (!(e.metaKey || e.ctrlKey) || e.altKey || e.isComposing || e.defaultPrevented || document.querySelector('.sheet,.amenu,.lightbox,[role=dialog]')) return;
    const k = e.key.toLowerCase();
    if (k === 'k') { e.preventDefault(); if (isSinglePane() && $('#app').classList.contains('in')) openDrawer(); $('#q').focus(); $('#q').select(); }
    else if (k === 'n' || (k === 'o' && e.shiftKey)) { e.preventDefault(); openNew(); }
    else if (k === 'arrowup' || k === 'arrowdown') {
      if (e.target.closest('input,textarea,select,[contenteditable]')) return;
      const nums = [...document.querySelectorAll('#list .item[data-n]')].map(b => +b.dataset.n); if (!nums.length) return;
      e.preventDefault(); const i = nums.indexOf(sel), j = i < 0 ? 0 : Math.max(0, Math.min(nums.length - 1, i + (k === 'arrowup' ? -1 : 1)));
      if (nums[j] !== sel) openSession(nums[j]);
    }
  });
};
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();

// 桌面工作区偏好只保存在当前浏览器。
(() => {
  const root = document.documentElement, app = $('#app');
  const tablet = root.classList.contains('ipad');
  const prefPrefix = tablet ? 'ipad.' : 'desktop.';
  const desktop = () => tablet || matchMedia('(min-width:821px) and (pointer:fine)').matches && !root.classList.contains('ipad');
  const read = k => { try { return localStorage.getItem(prefPrefix + k); } catch (_) { return null; } };
  const save = (k, v) => { try { localStorage.setItem(prefPrefix + k, v); } catch (_) {} };
  root.classList.toggle('command-send', read('commandSend2') === 'true');   // 2026-11-21定：iPad 和电脑都默认 Enter 发送、⌘Enter 换行（换新键名，旧的 iPad 默认值不再生效）
  if (tablet) root.style.setProperty('--sidebar-width', '280px');
  const width = Number(read('sidebar'));
  if (width >= 240 && width <= 420) root.style.setProperty('--sidebar-width', width + 'px');
  const bar = document.createElement('div'); bar.className = 'desktop-tools';
  bar.innerHTML = `<button id="workspaceToggle" title="收起侧栏（⌘⇧L）" aria-label="收起侧栏" aria-expanded="true">${ICON.drawer}</button>`;
  app.appendChild(bar);
  const toggle = () => {
    if (tablet && innerWidth < 1000) { if ($('#app').classList.contains('in')) openDrawer(); else closeDrawer(); return; }
    const hidden = app.classList.toggle('sidebar-hidden'), b = $('#workspaceToggle');
    b.setAttribute('aria-expanded', String(!hidden));
    b.title = (hidden ? '展开侧栏' : '收起侧栏') + '（⌘⇧L）'; b.setAttribute('aria-label', b.title);
    if (typeof updateDrawerBadge === 'function') updateDrawerBadge();
  };
  $('#workspaceToggle').onclick = toggle;
  const help = () => {
    if (document.querySelector('#desktopDialog')) return;
    const previous = document.activeElement;
    const el = document.createElement('div'); el.className = 'sheet desktop-dialog'; el.id = 'desktopDialog';
    el.setAttribute('role', 'dialog'); el.setAttribute('aria-modal', 'true'); el.setAttribute('aria-labelledby', 'desktopTitle');
    el.innerHTML = `<div class="box"><h2 id="desktopTitle">${tablet ? 'iPad 使用' : '桌面使用'}</h2><p>拖动侧栏右边缘调整宽度，双击恢复。文件和截图可拖进对话，截图也可直接粘贴。</p><label class="send-preference"><input type="checkbox" ${root.classList.contains('command-send') ? 'checked' : ''}>用 ⌘Enter 发送，Enter 换行</label><p>默认 Enter 发送，⌘Enter 或 Shift Enter 换行；可在这里切换。${tablet ? '窄窗口返回列表可保留草稿。' : ''}此设置只保存在当前浏览器。</p><dl><dt>搜索对话</dt><dd>⌘K</dd><dt>新建对话</dt><dd>⌘⇧O</dd><dt>收起 / 展开侧栏</dt><dd>⌘⇧L</dd><dt>上 / 下一个对话</dt><dd>⌘↑ / ⌘↓（输入框外）</dd><dt>回到输入框</dt><dd>⌘⇧I</dd><dt>桌面使用帮助</dt><dd>⌘/</dd></dl><button>关闭</button></div>`;
    document.body.appendChild(el);
    const close = () => { el.remove(); if (previous?.isConnected) previous.focus(); };
    el.querySelector('input').onchange = e => { root.classList.toggle('command-send', e.target.checked); save('commandSend2', e.target.checked); };
    el.querySelector('button').onclick = close;
    el.onclick = e => { if (e.target === el) close(); };
    el.onkeydown = e => {
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      if (e.key === 'Tab') {
        const first = el.querySelector('input'), last = el.querySelector('button');
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    el.querySelector('input').focus();
  };
  window.openDesktopHelp = () => desktop() && help();   // 入口在“更多”菜单和 ⌘/，顶栏不再单放一个按钮
  window.hasDesktopHelp = desktop;
  const grip = document.createElement('div'); grip.className = 'sidebar-grip'; grip.tabIndex = 0;
  grip.setAttribute('role', 'separator'); grip.setAttribute('aria-label', '调整侧栏宽度'); grip.setAttribute('aria-orientation', 'vertical');
  grip.setAttribute('aria-valuemin', '240'); grip.setAttribute('aria-valuemax', '420'); app.appendChild(grip);
  const resize = v => { const w = Math.max(240, Math.min(420, v)); root.style.setProperty('--sidebar-width', w + 'px'); grip.setAttribute('aria-valuenow', w); save('sidebar', w); };
  grip.setAttribute('aria-valuenow', width >= 240 && width <= 420 ? width : (tablet ? 280 : 320));
  grip.onpointerdown = e => { if (e.button !== 0) return; e.preventDefault(); grip.setPointerCapture(e.pointerId); app.classList.add('sidebar-resizing'); };
  grip.onpointermove = e => { if (grip.hasPointerCapture(e.pointerId)) resize(e.clientX); };
  const stop = () => app.classList.remove('sidebar-resizing');
  grip.onpointerup = stop; grip.onlostpointercapture = stop; grip.ondblclick = () => resize(tablet ? 280 : 320);
  grip.onkeydown = e => { if (['ArrowLeft', 'ArrowRight'].includes(e.key)) { e.preventDefault(); resize(parseInt(getComputedStyle(root).getPropertyValue('--sidebar-width') || '320') + (e.key === 'ArrowLeft' ? -16 : 16)); } };
  addEventListener('keydown', e => {
    if (!desktop() || e.isComposing || !(e.metaKey || e.ctrlKey) || e.altKey || document.querySelector('.sheet,.amenu,.lightbox,[role=dialog]')) return;
    const k = e.key.toLowerCase();
    if (k === '/' || (e.shiftKey && ['l', 'i'].includes(k))) {
      e.preventDefault(); if (k === '/') help(); else if (k === 'l') toggle(); else $('#ta')?.focus();
    } else if (k === 'k' && app.classList.contains('sidebar-hidden')) toggle();
  }, true);
  // 输入条变高后仍能把末条回复滚到它的上方。
  let observed = null;
  const ro = new ResizeObserver(entries => {
    const feed = $('#feed');
    if (feed) {
      feedScroll.sync();
      const dock = entries[0].target;
      const topEl = dock.querySelector('.quick:not([hidden]), .composer') || dock;
      feed.style.paddingBottom = Math.ceil($('#main').getBoundingClientRect().bottom - topEl.getBoundingClientRect().top + 14) + 'px';
      feedScroll.restore();
    }
  });
  const observe = () => {
    const dock = $('#main .dock'); if (observed === dock) return;
    ro.disconnect(); observed = dock; if (dock) ro.observe(dock);
    const feed = $('#feed'); if (feed) { feed.tabIndex = 0; feed.setAttribute('aria-label', '对话内容'); }
  };
  new MutationObserver(observe).observe($('#main'), {childList: true}); observe();
  const refit = () => { if (observed) { ro.unobserve(observed); ro.observe(observed); } };
  addEventListener('resize', refit);
  window.visualViewport?.addEventListener('resize', refit);
})();

// 切换 WiFi / 蜂窝与从系统返回时，立即重建实时连接；不自动重发消息。
function resumeConnection() {
  if (document.hidden) return;
  if (es) es.close(); es = null; esOk = false;
  connectEvents(); loadSessions(); loadThread();
}
addEventListener('online', resumeConnection);
addEventListener('offline', () => setOffline(true));
addEventListener('pageshow', e => { if (e.persisted) resumeConnection(); });

// 苹果 HIG 液态玻璃光学增强：
// 1. 仅在 Chromium 浏览器注入分析型凸透镜边缘位移贴图（中心零畸变、边缘按斯涅尔定律弯折折射）；
//    Safari / WebKit 暂不支持 backdrop-filter: url(#svg)，自动保持清透镜面玻璃不降级发灰。
// 2. 所有悬浮液态玻璃控件支持触控/光标追光高光（--gx/--gy）与按压弹性反馈。
(() => {
  const LG_SEL = '.composer, .jump, .head .back, .head .pill, #usageBox .pill, #headActs .pill, .desktop-tools button, .fab, .wbar .pill, .quick button, .side .icon-btn';

  // 分析型凸透镜边缘位移贴图：R=dx, G=dy（128=0）；中心平坦无畸变，仅边缘弯折
  function makeLensMap(w, h, r, bezel) {
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    const ctx = c.getContext('2d');
    if (!ctx) return '';
    const img = ctx.createImageData(w, h), d = img.data;
    const hw = w / 2, hh = h / 2, bx = hw - r, by = hh - r;
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const px = x + 0.5 - hw, py = y + 0.5 - hh;
        const qx = Math.abs(px) - bx, qy = Math.abs(py) - by;
        const ox = Math.max(qx, 0), oy = Math.max(qy, 0);
        const sdf = Math.hypot(ox, oy) + Math.min(Math.max(qx, qy), 0) - r; // <=0 在内部
        const distIn = -sdf;
        let dx = 0, dy = 0;
        if (distIn >= 0 && distIn < bezel) {
          let nx = 0, ny = 0;
          if (qx > 0 || qy > 0) {
            const len = Math.hypot(ox, oy) || 1;
            nx = (ox / len) * Math.sign(px || 1);
            ny = (oy / len) * Math.sign(py || 1);
          } else if (qx > qy) {
            nx = Math.sign(px || 1);
          } else {
            ny = Math.sign(py || 1);
          }
          // 边缘凸透镜平滑折射曲线（越靠外沿折射越强，向内顺滑归零）
          const u = 1 - distIn / bezel;
          const mag = u * u * (3 - 2 * u);
          dx = -nx * mag;
          dy = -ny * mag;
        }
        const i = (y * w + x) * 4;
        d[i] = Math.round(128 + dx * 126);
        d[i + 1] = Math.round(128 + dy * 126);
        d[i + 2] = 128;
        d[i + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
    return c.toDataURL('image/png');
  }

  function mountLensFilters() {
    const ua = navigator.userAgent || '';
    const isChromium = /Chrome|Chromium|Edg\//.test(ua) && !/OPR\//.test(ua);
    if (!isChromium || matchMedia('(prefers-reduced-transparency: reduce)').matches) return;
    try {
      const orbUrl = makeLensMap(80, 80, 39, 18);
      const pillUrl = makeLensMap(280, 104, 48, 22);
      if (!orbUrl || !pillUrl) return;
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svg.setAttribute('aria-hidden', 'true');
      svg.style.cssText = 'position:fixed;width:0;height:0;pointer-events:none;overflow:hidden';
      svg.innerHTML = `<defs>
        <filter id="lg-lens-orb" x="0%" y="0%" width="100%" height="100%" color-interpolation-filters="sRGB">
          <feImage href="${orbUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="map"/>
          <feDisplacementMap in="SourceGraphic" in2="map" scale="16" xChannelSelector="R" yChannelSelector="G"/>
        </filter>
        <filter id="lg-lens-pill" x="0%" y="0%" width="100%" height="100%" color-interpolation-filters="sRGB">
          <feImage href="${pillUrl}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="map"/>
          <feDisplacementMap in="SourceGraphic" in2="map" scale="20" xChannelSelector="R" yChannelSelector="G"/>
        </filter>
      </defs>`;
      document.body.appendChild(svg);
      document.documentElement.classList.add('lg-refract');
    } catch (_) {}
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountLensFilters);
  else mountLensFilters();

  // 悬浮玻璃追光高光：仅桌面鼠标滑过时按帧节流更新（触屏滑动不触发无谓回流）；按触即时反馈
  let activeGlass = null, spotRaf = 0, spotEl = null, spotX = 0, spotY = 0;
  const setSpot = (el, x0, y0) => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const x = Math.max(0, Math.min(100, ((x0 - r.left) / r.width) * 100));
    const y = Math.max(0, Math.min(100, ((y0 - r.top) / r.height) * 100));
    el.style.setProperty('--gx', x.toFixed(1) + '%');
    el.style.setProperty('--gy', y.toFixed(1) + '%');
  };
  document.addEventListener('pointermove', e => {
    if (e.pointerType !== 'mouse' || e.target?.closest?.('.mmenu, .wmenu')) return;
    const el = e.target?.closest?.(LG_SEL);
    if (!el) return;
    spotEl = el; spotX = e.clientX; spotY = e.clientY;
    if (!spotRaf) spotRaf = requestAnimationFrame(() => { spotRaf = 0; if (spotEl?.isConnected) setSpot(spotEl, spotX, spotY); });
  }, {passive: true});
  document.addEventListener('pointerdown', e => {
    if (e.target?.closest?.('.mmenu, .wmenu')) return;
    const el = e.target?.closest?.(LG_SEL);
    if (!el) return;
    if (e.pointerType === 'mouse') setSpot(el, e.clientX, e.clientY);
    if (!el.classList.contains('composer')) {
      el.classList.add('lg-press');
      activeGlass = el;
    }
  }, {passive: true});
  const clearPress = () => { if (activeGlass) { activeGlass.classList.remove('lg-press'); activeGlass = null; } };
  addEventListener('pointerup', clearPress, {passive: true});
  addEventListener('pointercancel', clearPress, {passive: true});
})();
