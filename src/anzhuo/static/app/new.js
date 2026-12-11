// 新对话：和 Claude / ChatGPT 一样只有一个输入框；“在哪做”是输入框下面一个小按钮，默认远窗自动判断，要改才点开
function openNew(fromPop, preset, instant = false) {
  const app = $('#app'), wasIn = app.classList.contains('in'), single = isSinglePane();
  // 单栏下在抽屉里点了“新对话”而当前已经在新对话页：直接合上抽屉，保留草稿
  if (single && !wasIn && !sel && !preset && $('#main .newv')) {
    closeDrawer(instant);
    return;
  }
  const ae = document.activeElement;
  if (ae && single && !wasIn && $('.side')?.contains(ae)) ae.blur();
  if (sel) presence(false);
  sel = null; threadDeferred = null; delete $('#main').dataset.engine; if (!fromPop) navTo({n: 1}, '#new');
  if (instant && single) {
    app.classList.add('nav-instant');
    app.classList.add('in');
    void app.offsetWidth;
    app.classList.remove('nav-instant');
  } else {
    if (!wasIn && single) beginNavAnim(340);
    app.classList.add('in');
  }
  if (single && !wasIn) syncSideSelection(null); else renderSide();
  scheduleConnectEvents();
  // 菜单只留 自动 / 聊天 / FOLDER_SAY 里列的文件夹 / 电脑端对话 / 浏览文件夹…，不写解释的小字（2026-11-02、11-03定）；
  // 扩展给的（比如从侧栏点课）、或浏览选中的文件夹，只作为“这次选的”临时加一项，排在浏览前面
  const opts = [...(autoWhere ? [{v: 'auto', ic: 'auto', t: '自动'}] : []), {v: 'scratch', ic: 'chat', t: '聊天'},
    ...Object.keys(FOLDER_SAY).filter(f => folders.includes(f)).map(f => ({v: f, ic: FOLDER_SAY[f][0], t: FOLDER_SAY[f][1]}))];
  const choose = o => { const k = opts.findIndex(x => x.once); if (k >= 0) opts.splice(k, 1); opts.push({...o, once: true}); };
  // 项目：侧栏选着哪个就默认放哪个，可在输入框下改；“自动归类”= 开好后按题意分到项目（2026-12-07）
  let project = preset ? '' : activeProject;
  const projectNames = me.role === 'admin' ? Object.keys(projects) : [];
  const projectFolder = p => projects[p] && folders.includes(projects[p]) ? projects[p] : '';
  const useProjectFolder = () => {
    const f = projectFolder(project); if (!f) return '';
    if (!opts.some(o => o.v === f)) opts.push({v: f, ic: 'folder', t: f});
    return f;
  };
  if (!preset) preset = useProjectFolder();
  XE.collect('where', preset).forEach(choose);
  let pick = preset && opts.some(o => o.v === preset) ? preset : opts[0].v, menu = '';
  const greetName = me.role === 'admin' || /^admin$/i.test(me.name || '') ? 'Eric' : (me.name && !/^user$/i.test(me.name) ? me.name : '');
  $('#main').innerHTML = `<div class="head"><button class="icon-btn back" id="back" aria-label="打开侧栏">${ICON.drawer}</button><div class="head-mid"><span class="mpw" id="mpw"></span><b id="newTitle" hidden>${project ? esc(project) + ' · ' : ''}新对话</b></div></div>
    <div class="newv"><div class="new-hero"><h1>${greetName ? `你好, ${esc(greetName)}` : '你好'}</h1><p class="new-sub">今天想推进什么？</p></div>${composerHTML('有问题，随时说')}<div class="wbar" id="wbar"></div></div>`;
  $('#back').onclick = () => openDrawer();
  updateDrawerBadge();
  const draw = () => {
    if (me.role === 'user') {   // 受限账号：只在自己的文件夹里做，不给选
      $('#wbar').innerHTML = `<span class="pill">${WHERE_ICON.folder}<span>在 ${esc(me.root || '你的文件夹')} 里做</span></span>`;
      return;
    }
    const cur = opts.find(o => o.v === pick), down = ICON.chev.replace('<svg', '<svg style="transform:rotate(90deg)"');
    $('#wbar').innerHTML = (projectNames.length ? `<button class="pill ${project ? 'on' : ''}" id="pp">${ICON.list}<span>${esc(project ? '项目：' + project : '项目：自动归类')}</span>${down}</button>` : '')
      + `<button class="pill ${pick !== opts[0].v ? 'on' : ''}" id="wp">${WHERE_ICON[cur.ic]}<span>${esc(cur.v === 'auto' ? '在哪做：自动' : cur.t)}</span>${down}</button>`
      + (menu === 'project' ? `<div class="wmenu" data-at="pp">${['', ...projectNames].map(n => `<button class="wo ${n === project ? 'on' : ''}" data-p="${esc(n)}"><span class="tx"><b>${esc(n || '自动归类')}</b></span></button>`).join('')}</div>`
      : menu === 'where' ? `<div class="wmenu">${opts.map(o => `<button class="wo ${o.v === pick ? 'on' : ''}" data-v="${esc(o.v)}">${WHERE_ICON[o.ic]}
          <span class="tx"><b>${esc(o.t)}</b></span></button>`).join('')}
          <button class="wo" id="wbrowse">${WHERE_ICON.folder}<span class="tx"><b>浏览文件夹…</b></span></button></div>` : '');
    if (menu) placeWhereMenu();
    $('#wp').onclick = e => { e.stopPropagation(); menu = menu === 'where' ? '' : 'where'; draw(); };
    if ($('#pp')) $('#pp').onclick = e => { e.stopPropagation(); menu = menu === 'project' ? '' : 'project'; draw(); };
    document.querySelectorAll('.wo[data-p]').forEach(c => c.onclick = e => {
      e.stopPropagation(); project = c.dataset.p; menu = '';
      const f = useProjectFolder(); if (f) pick = f;
      $('#newTitle').textContent = (project ? project + ' · ' : '') + '新对话';
      draw(); $('#ta').focus();
    });
    if ($('#wdesk')) $('#wdesk').onclick = e => { e.stopPropagation(); menu = ''; draw(); deskSheet(project); };
    if ($('#wbrowse')) $('#wbrowse').onclick = e => {
      e.stopPropagation(); menu = ''; draw();
      browseSheet(pick, path => {
        if (!opts.some(o => o.v === path)) choose({v: path, ic: 'folder', t: path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || path});
        pick = path; draw(); $('#ta').focus();
      });
    };
    document.querySelectorAll('.wo[data-v]').forEach(c => c.onclick = e => { e.stopPropagation(); pick = c.dataset.v; menu = ''; draw(); });
  };
  draw();
  $('.newv').onscroll = placeWhereMenu;
  $('#main').onclick = e => { if (menu && !e.target.closest('.wmenu')) { menu = ''; draw(); } };
  const ms = {model: me.default_model || 'auto', effort: me.default_effort || ''};   // 深度空 = 没动过，照分工表或默认
  renderModel(ms, () => {}, true);
  const extra = () => ({...(ms.model !== 'auto' ? {model: ms.model} : {}), ...(['gpt', 'gemini'].includes(ms.model) && ms.engine_model ? {engine_model: ms.engine_model} : {}), ...(ms.effort ? {effort: ms.effort} : {})});
  wireComposer((text, attachments) => ({...((opts.find(o => o.v === pick) || {}).send || {folder: pick}), ...extra(), ...(project ? {project} : {}), text, ...attachments}),
    null, (text, imgs) => {
      // 一按发送就进“正在开”：你的话先摆出来，隐藏底层新对话表单，说清楚在等什么（开好了自动进去）
      const view = $('.newv');
      const old = $('#opening'); if (old) old.remove();
      if (text === null) { view?.classList.remove('is-opening'); return; }
      view?.classList.add('is-opening');
      const el = document.createElement('div'); el.id = 'opening'; el.className = 'opening';
      el.innerHTML = `<div class="col"><div class="you">${youImgs(imgs || [])}${esc(text)}</div>
        <div class="live"><div class="lh"><i class="spin"></i><span class="lt">正在开新对话</span></div>
        <div class="lsub">正在等待接收确认…</div></div></div>`;
      view.appendChild(el);
    }, project ? 'new:' + project : 'new');
  if (!coarsePhone() && !document.documentElement.classList.contains('ipad')) $('#ta').focus();
}
$('#newBtn').onclick = () => openNew();
$('#fab').onclick = () => openNew();

