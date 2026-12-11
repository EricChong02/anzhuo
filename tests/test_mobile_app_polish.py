"""回归验证：手机/PWA 原生 App 体验（禁止输入框聚焦缩放、视口锁死）与返回动画零阻塞。"""
import asyncio
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from anzhuo.web import Web, hash_password
from anzhuo.webui import APP_DIR, app_html


def test_pwa_meta_manifest_and_input_zoom_guards():
    html = app_html()
    assert 'maximum-scale=1,user-scalable=no,viewport-fit=cover' in html
    assert 'name="apple-mobile-web-app-capable" content="yes"' in html
    assert 'name="mobile-web-app-capable" content="yes"' in html
    assert 'name="format-detection" content="telephone=no"' in html
    assert 'id="sideScrim"' in html

    theme = (APP_DIR / "theme.css").read_text(encoding="utf-8")
    assert ".side .find input{font-size:15px}" not in theme
    assert ".side .find input{font-size:16px}" in theme
    assert "touch-action:manipulation" in theme
    assert "text-size-adjust:100%" in theme


def test_manifest_matches_clean_surface(tmp_path):
    async def go():
        w = Web("http://x.example", 0, tmp_path, user="u", pw_hash=hash_password("p", iters=1000))
        c = TestClient(TestServer(w.app()))
        await c.start_server()
        try:
            m = await (await c.get("/_x/manifest.json")).json()
            assert m["display"] == "standalone"
            assert m["background_color"] == "#ffffff"
            assert m["theme_color"] == "#ffffff"
            assert m["scope"] == "/_x/"
        finally:
            await c.close()

    asyncio.run(go())


def test_assembled_frontend_js_syntax_valid():
    html = app_html()
    m = re.search(r"<script>(.*)</script>", html, re.S)
    assert m
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(m.group(1))
        path = f.name
    try:
        subprocess.run([shutil.which("node"), "--check", path], check=True, capture_output=True, text=True)
    finally:
        os.unlink(path)


def test_go_list_defers_sidebar_rebuild_and_sse_during_mobile_back_transition():
    nav_src = (APP_DIR / "nav.js").read_text(encoding="utf-8")
    nav_head = nav_src[:nav_src.index("function wireFeedScroll")]
    drawer_fns = nav_src[nav_src.index("function openDrawer("):nav_src.index("// 手机 / 窄屏 Push 侧边抽屉双向")]
    program = """
const assert = require('node:assert/strict');
const noop = () => {};
const makeEl = (init = []) => {
  const cls = new Set(init);
  return {
    dataset: {}, style: {},
    classList: {
      add: k => cls.add(k),
      remove: k => cls.delete(k),
      contains: k => cls.has(k),
      toggle: (k, v) => (v === undefined ? (cls.has(k) ? (cls.delete(k), false) : (cls.add(k), true)) : (v ? cls.add(k) : cls.delete(k), !!v)),
    },
    addEventListener: noop,
    contains: () => false,
    blur: noop,
  };
};
const app = makeEl(['in']);
const main = makeEl();
const $ = s => (s === '#app' ? app : s === '#main' ? main : null);
const document = {
  documentElement: makeEl(),
  activeElement: null,
  querySelectorAll: () => [],
  querySelector: () => null,
};
const matchMedia = q => ({matches: q.includes('max-width:820px')});
const innerWidth = 393;
const location = {hash: '#s7', pathname: '/_x/'};
let pushed = 0, replaced = 0;
const history = {state: null, replaceState: () => { replaced++; }, pushState: () => { pushed++; }};
const navigator = {userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)', maxTouchPoints: 5};
let sel = 7, sideRenders = 0, sseConnects = 0, threadLoads = 0;
const presence = noop;
const loadThread = () => { threadLoads++; };
const renderSideNow = () => { sideRenders++; };
const renderSide = () => { if (navAnimating) { sideDeferred = true; return; } renderSideNow(); };
const connectEvents = () => { sseConnects++; };
""" + nav_head + "\n" + drawer_fns + """
// iPhone / iPad 上进入对话不 pushState，防止激活 WebKit 原生截屏右滑与页内跟手右滑重影
navTo({s: 7}, '#s7');
assert.equal(pushed, 0, 'iOS must not call pushState to avoid duplicate WebKit swipe-back');
assert.equal(replaced, 1);
goList();
assert.equal(app.classList.contains('in'), false);
assert.equal(app.classList.contains('nav-anim'), true);
assert.equal(navAnimating, true);
assert.equal(sel, 7, 'opening drawer on mobile preserves current session context');
assert.equal(sideRenders, 0, 'openDrawer must not rebuild #list during slide');
assert.equal(sseConnects, 0, 'openDrawer must not reconnect EventSource');
// Mid-animation list refresh gets coalesced instead of tearing down #list
renderSide();
assert.equal(sideRenders, 0);
endNavAnim();
assert.equal(app.classList.contains('nav-anim'), false);
assert.equal(sideRenders, 1, 'deferred renderSide flushes cleanly after drawer animation finishes');
// Closing drawer restores current thread cleanly
closeDrawer();
assert.equal(app.classList.contains('in'), true);
assert.equal(threadLoads, 1);
console.log('PASS');
"""
    out = subprocess.check_output([shutil.which("node"), "-e", program], text=True)
    assert "PASS" in out


def test_mobile_smart_landing_priority_and_drawer_markup():
    html = app_html()
    assert 'id="drawerCover"' in html
    assert '<span>新对话</span>' in html

    boot_src = (APP_DIR / "boot.js").read_text(encoding="utf-8")
    pick_fn = boot_src[boot_src.index("function pickLandingSession()"):boot_src.index("// 等扩展的脚本")]
    program = """
const assert = require('node:assert/strict');
let sessions = [];
""" + pick_fn + """
const now = Date.now() / 1000;
// 1. 无进行中/未读 -> 返回 null（进新对话）
sessions = [{num: 1, status: 'idle', unread: false, updated: now - 60}];
assert.equal(pickLandingSession(), null);

// 2. 超过 24 小时的陈年未读不强行跳转 -> 返回 null
sessions = [{num: 2, status: 'idle', unread: true, updated: now - 90000}];
assert.equal(pickLandingSession(), null);

// 3. 24 小时内刚做好（未读）-> 命中
sessions = [
  {num: 2, status: 'idle', unread: true, updated: now - 90000},
  {num: 3, status: 'idle', unread: true, updated: now - 120},
];
assert.equal(pickLandingSession().num, 3);

// 4. 正在进行中优先于刚做好
sessions.push({num: 4, status: 'running', unread: false, updated: now - 300});
assert.equal(pickLandingSession().num, 4);

// 5. 等你确认 / 出错最优先
sessions.push({num: 5, status: 'awaiting', unread: false, updated: now - 600});
assert.equal(pickLandingSession().num, 5);
console.log('LANDING_OK');
"""
    out = subprocess.check_output([shutil.which("node"), "-e", program], text=True)
    assert "LANDING_OK" in out

    quota_js = (APP_DIR / "quota.js").read_text(encoding="utf-8")
    assert "quota-caption" not in quota_js
    assert 'class="quota-row ' in quota_js
    assert 'class="qbar"' in quota_js


def test_suggested_reply_uses_ghost_placeholder_and_accepts_on_enter():
    composer_src = (APP_DIR / "composer.js").read_text(encoding="utf-8")
    composer_head = composer_src[:composer_src.index("const WHERE_ICON")]
    thread_src = (APP_DIR / "thread.js").read_text(encoding="utf-8")

    # thread.js 不再把 suggested_reply 放到上方 #quick 胶囊里，而是写入 ta.dataset.ghost 与 ta.placeholder
    assert "ghostSuggest" in thread_src
    assert "ta.dataset.ghost = ghostSuggest" in thread_src
    assert ": ghostSuggest ? []" in thread_src

    # composer.js 实测：桌面端与手机端空框按回车/Tab/右箭头时将浅灰预填实体化而不盲发，第二次回车才发送
    program = """
const assert = require('node:assert/strict');
const crypto = require('node:crypto').webcrypto;
const noop = () => {};
const elem = (init = []) => {
  const cls = new Set(init);
  return {value:'', placeholder:'', dataset:{}, isConnected:true, style:{}, hidden:false, sel:[0,0],
    classList:{contains:k=>cls.has(k),add:k=>cls.add(k),remove:k=>cls.delete(k),toggle:(k,v)=>v===undefined?(cls.has(k)?(cls.delete(k),false):(cls.add(k),true)):(v?cls.add(k):cls.delete(k),!!v)},
    querySelectorAll:()=>[], closest:()=>elem(), setAttribute:noop, focus:noop,
    setSelectionRange(a,b){this.sel=[a,b];}};
};
const els = Object.fromEntries(['ta','send','thumbs','warn','app','file','phoneList','phoneKeyboard'].map(k=>['#'+k,elem(k==='app'?['in']:[])]));
const $ = k => els[k], ICON={up:'↑', stop:'■'}, localStorage={getItem:()=>null,setItem:noop};
const document={hidden:false,addEventListener:noop,querySelector:()=>null,documentElement:elem()};
const addEventListener=noop, setInterval=noop, requestAnimationFrame=noop;
let isPhone = false;
const coarsePhone=()=>isPhone, pending={}, lastYou={}, loadThread=noop, loadSessions=async()=>{}, toast=noop;
let sel=5, lastKey='', posts=[], sendReceiptsSupported=true;
const api=async()=>({ok:true});
const sendApi=async body=>{posts.push(body);return {ok:true};};
""" + composer_head + """
(async () => {
  // 1. 桌面端：空框有浅灰建议时，第一次按 Enter 实体化填入输入框且不发送；第二次 Enter 才发送
  wireComposer((text) => ({text, num: 5}), null, noop);
  const ta = els['#ta'];
  ta.dataset.ghost = '查一下仓库里的几个文件';
  ta.placeholder = '查一下仓库里的几个文件';
  let prevented = false;
  ta.onkeydown({key: 'Enter', preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal(ta.value, '查一下仓库里的几个文件');
  assert.deepEqual(ta.sel, [ta.value.length, ta.value.length]);
  assert.equal(posts.length, 0, 'first Enter must materialize ghost text without sending');
  ta.onkeydown({key: 'Enter', preventDefault: noop});
  await new Promise(r => setTimeout(r, 10));
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, '查一下仓库里的几个文件');
  assert.equal(ta.dataset.ghost, undefined);

  // 2. 手机端：Enter 本来是换行，但空框有浅灰建议时同样优先实体化填入
  isPhone = true;
  wireComposer((text) => ({text, num: 5}), null, noop);
  ta.value = '';
  ta.dataset.ghost = '按这个方案改';
  let mobilePrevented = false;
  ta.onkeydown({key: 'Enter', preventDefault() { mobilePrevented = true; }});
  assert.equal(mobilePrevented, true);
  assert.equal(ta.value, '按这个方案改');
  console.log('GHOST_OK');
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    out = subprocess.check_output([shutil.which("node"), "-e", program], text=True)
    assert "GHOST_OK" in out


def test_mobile_table_and_new_opening_layout_guards():
    theme = (APP_DIR / "theme.css").read_text(encoding="utf-8")
    base = (APP_DIR / "base.css").read_text(encoding="utf-8")
    new_js = (APP_DIR / "new.js").read_text(encoding="utf-8")
    assert ".newv.is-opening > :not(.opening){display:none!important}" in base
    assert "view?.classList.add('is-opening')" in new_js
    assert "view?.classList.remove('is-opening')" in new_js
    assert ".cl .md table{width:max-content;min-width:100%" in theme
    assert ".cl .md td code{white-space:nowrap}" in theme
    quota_js = (APP_DIR / "quota.js").read_text(encoding="utf-8")
    assert 'class="usage-num' in quota_js
    assert ".head .usage-num{" in theme
    assert "calc(72px + var(--kb,0px) + env(safe-area-inset-bottom))" in base
    html = app_html("/yuanchuang")
    assert re.search(r'href="/yuanchuang/_x/icon\.png\?v=[0-9a-f]{8}"', html)


def test_blockquote_copy_button_renders_and_copies_clean_text():
    core_js = (APP_DIR / "core.js").read_text(encoding="utf-8")
    load_js = (APP_DIR / "thread-load.js").read_text(encoding="utf-8")
    md_block = core_js[core_js.index("const CALLOUT_LABELS"):core_js.index("// 数学公式按需懒加载")]
    click_block = load_js[:load_js.index("function copyBtn(")]
    program = """
const assert = require('node:assert/strict');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
""" + md_block + """
const html = md('> 谢谢纪老师理解！\\n> 后面重点做 AI 教学。');
assert.match(html, /^<blockquote><button class="ib cpy"[^>]*>.*<\\/button><div class="bq-bd">谢谢纪老师理解！<br>后面重点做 AI 教学。<\\/div><\\/blockquote>$/);
const callout = md('> [!TIP] 小贴士\\n> 内容');
assert.match(callout, /class="callout callout-tip"/);
assert.equal(callout.includes('bq-bd'), false);

let copied = [];
let handler = null;
const document = { addEventListener: (ev, fn) => { if (ev === 'click') handler = fn; } };
const copyBtn = (b, text) => copied.push(text);
""" + click_block + """
const bqBox = {
  querySelector: sel => sel === '.bq-bd' ? { innerText: '谢谢纪老师理解！\\n后面重点做 AI 教学。\\n' } : null,
};
const bqBtn = { closest: sel => sel === '.cpy' ? bqBtn : bqBox };
handler({ target: bqBtn, preventDefault() {}, stopPropagation() {} });
assert.deepEqual(copied, ['谢谢纪老师理解！\\n后面重点做 AI 教学。']);

const codeBox = {
  querySelector: sel => sel === 'pre' ? { textContent: 'echo hi' } : null,
};
const codeBtn = { closest: sel => sel === '.cpy' ? codeBtn : codeBox };
handler({ target: codeBtn, preventDefault() {}, stopPropagation() {} });
assert.deepEqual(copied, ['谢谢纪老师理解！\\n后面重点做 AI 教学。', 'echo hi']);
console.log('BQ_COPY_OK');
"""
    out = subprocess.check_output([shutil.which("node"), "-e", program], text=True)
    assert "BQ_COPY_OK" in out
    theme = (APP_DIR / "theme.css").read_text(encoding="utf-8")
    boot_js = (APP_DIR / "boot.js").read_text(encoding="utf-8")
    assert "border-left:0;background:var(--code-bg);box-shadow:inset 0 0 0 1px var(--card-border)" in theme
    assert "dock.querySelector('.quick:not([hidden]), .composer') || dock" in boot_js
    assert "html:not(.ipad) #newBtn{display:none}" in theme
    assert "html:not(.ipad) .side .fab{" in theme
    assert "html.ipad #newBtn{display:none}" in theme
    assert "html.ipad .side .fab{" in theme
    nav_js = (APP_DIR / "nav.js").read_text(encoding="utf-8")
    assert '<div class="head-right"><button class="icon-btn head-new" id="headNew"' in nav_js
    assert 'id="headNew"' in nav_js and nav_js.index('id="headNew"') < nav_js.index('id="usageBox"')
    assert "!['running', 'queued'].includes(s.status) && (s.unread || s.suggest)" in nav_js
    assert ".head-right{display:inline-flex;align-items:center;gap:6px" in theme
    assert "height:44px!important;min-height:44px!important" in theme
    assert ".live .lh .spin{display:none}" in theme
