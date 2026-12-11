"""Gemini 易懂体验优化回归测试：4 个 ACP Bug、实时思考流与路标、工具状态、过渡句收敛、Markdown/Mermaid 渲染。"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from anzhuo import acp
from anzhuo.app import Bridge
from anzhuo.config import Config
from anzhuo.dingtalk import Incoming
from anzhuo.engines.acp import _acp_status, _is_filler_say
from anzhuo.report import Turn
from anzhuo.sessions import Job, Runner, Session
from anzhuo.web import Web
from anzhuo.web.threads import _insert_live_replies
from anzhuo.webui import APP_DIR

from test_bridge import FakeDT

AGENT = Path(__file__).with_name("fake_acp_agent.py")


@pytest.fixture
def fake_acp(monkeypatch, tmp_path):
    log = tmp_path / "acp.log"
    monkeypatch.setenv("FAKE_ACP_LOG", str(log))
    monkeypatch.setitem(acp.ENGINES, "fake", {"name": "假助手", "cmd": [sys.executable, str(AGENT)]})

    async def no_usage(self, force=False):
        pass

    monkeypatch.setattr(Runner, "refresh_usage", no_usage)
    monkeypatch.setattr(Runner, "refresh_gpt_usage", no_usage)
    monkeypatch.setattr(Runner, "refresh_gemini_usage", no_usage)
    return lambda: [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _bridge(tmp_path):
    cfg = Config(client_id="x", allowed_user_ids=["me"], scratch_root=str(tmp_path / "s"), web_base="https://xe.example")
    b = Bridge(cfg, FakeDT(), data_dir=tmp_path / "data")

    async def push(title, body, num=None, only=None):
        return 1

    b.web.push.send = push
    return b


async def _wait(b, num, timeout=20):
    for _ in range(int(timeout * 20)):
        await asyncio.sleep(0.05)
        if not b.runner.busy(num) and num in b.runner.last:
            return b.runner.last[num]
    raise AssertionError("这一轮没做完")


def test_acp_four_bugs_fixed(tmp_path, fake_acp):
    """覆盖 4 个 Bug：未读标记、发图记录 imgs、refusal 置 is_error、已有 acp_id 出错不误写 unsent。"""
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")

    async def go():
        b = _bridge(tmp_path)
        s = Session(num=1, name="gemini演示", cwd=str(tmp_path), engine="fake", seen=0)
        b.registry.add(s)
        b.runner.submit(s, Job(text="整理一下", images=[img], via="web"))
        t1 = await _wait(b, 1)
        assert not t1.is_error, t1.error
        assert s.acp_id
        # Bug 2: 用户发的图片记进 timeline，网页历史可回显
        you_entry = next(e for e in t1.timeline if e["kind"] == "you")
        assert you_entry.get("imgs") == [str(img)]
        # 工具状态归一化写入 timeline
        do_entries = [e for e in t1.timeline if e["kind"] == "do"]
        assert do_entries and all(e.get("status") == "done" for e in do_entries)
        # 过渡短句打上 filler 标记
        filler_entries = [e for e in t1.timeline if e["kind"] == "say" and e.get("filler")]
        assert [e["text"] for e in filler_entries] == ["我先列一下文件。"]

        # Bug 1: /_x/api/sessions 对 ACP 会话正确标 unread=True
        b.web._logged_in = lambda req: True
        async with TestClient(TestServer(b.web.app())) as client:
            resp = await client.get("/_x/api/sessions")
            data = await resp.json()
            row = next(r for r in data["sessions"] if r["num"] == 1)
            assert row["unread"] is True

        # Bug 3 & 4: 第二轮遇到 stopReason=refusal 置 is_error=True，且不误写入 s.unsent
        b.runner.submit(s, Job(text="触发拒绝", via="web"))
        await asyncio.sleep(0.1)
        t2 = await _wait(b, 1)
        assert t2.is_error is True and "拒绝" in t2.error
        assert s.status == "error"
        assert s.unsent == ""

    asyncio.run(go())


def test_gemini_first_turn_gets_readable_rules_only_for_gemini(tmp_path, fake_acp, monkeypatch):
    monkeypatch.setitem(acp.ENGINES["gemini"], "cmd", acp.ENGINES["fake"]["cmd"])
    monkeypatch.setenv("FAKE_ACP_NEON", "1")
    monkeypatch.setattr(acp, "MODELS_SEEN", {})

    async def go():
        b = _bridge(tmp_path)
        sg = Session(num=1, name="g", cwd=str(tmp_path), engine="gemini")
        b.registry.add(sg)
        b.runner.submit(sg, Job(text="整理一下", via="web"))
        tg = await _wait(b, 1)
        assert not tg.is_error, tg.error
        prompts = [c["params"]["prompt"][0]["text"] for c in fake_acp() if c["method"] == "session/prompt"]
        assert "不懂代码" not in prompts[0] and "源码文件名" not in prompts[0]

    asyncio.run(go())


def test_filler_say_folded_into_process_while_substantive_progress_kept(tmp_path):
    assert _is_filler_say("我先列一下文件。") is True
    assert _is_filler_say("结论：已经定位到根因，正在修。") is False
    assert _is_filler_say("第一行\n第二行") is False
    assert _acp_status("completed") == "done"
    assert _acp_status("failed") == "error"
    assert _acp_status("in_progress") == "running"

    items = [{"who": "you", "text": "查一下", "ts": 1}]
    timeline = [
        {"kind": "think", "text": "**先看目录**\n检查文件", "t": 1.2},
        {"kind": "say", "text": "我先列一下文件。", "filler": True, "t": 1.5},
        {"kind": "do", "text": "跑命令：ls -la", "status": "done", "t": 2.0},
        {"kind": "say", "text": "已找到两处配置差异，接着核对第二份。", "t": 3.0},
        {"kind": "do", "text": "看 b.txt", "status": "error", "t": 3.5},
    ]
    ordered, tail = _insert_live_replies(items, timeline)
    assert [(x["who"], x["text"]) for x in ordered] == [
        ("you", "查一下"),
        ("progress", "已找到两处配置差异，接着核对第二份。"),
    ]
    assert [e["k"] for e in ordered[1]["before"]] == ["think", "say", "do"]
    assert ordered[1]["before"][2]["status"] == "done"
    assert tail == [{"k": "do", "text": "看 b.txt", "status": "error"}]

    # 归档历史同样把 filler 收进 process
    dialogue, before, proc = Web("http://x", 0, tmp_path)._codex_dialogue(
        [{"kind": "you", "text": "查一下", "t": 1}] + timeline + [{"kind": "say", "text": "最终结果", "t": 4.0}],
        "最终结果",
    )
    assert [(x["who"], x["text"]) for x in dialogue] == [
        ("you", "查一下"),
        ("progress", "已找到两处配置差异，接着核对第二份。"),
    ]
    assert [e["k"] for e in dialogue[1]["before"]] == ["think", "say", "do"]
    assert before == [{"k": "do", "text": "看 b.txt", "status": "error"}]


def test_turn_page_renders_structured_think_and_tool_status_and_mermaid_vendor(tmp_path):
    w = Web("http://x", 0, tmp_path)
    w._logged_in = lambda req: True
    turn = Turn(started=time.time(), ended=time.time() + 5, request="排查问题", final_text="搞定了")
    turn.timeline = [
        {"t": time.time(), "kind": "think", "text": "**定位原因**\n检查了配置和日志"},
        {"t": time.time(), "kind": "do", "text": "跑命令：pytest", "detail": "pytest -q", "status": "done"},
        {"t": time.time(), "kind": "do", "text": "改 a.txt", "status": "error"},
    ]
    tid = w.save_turn("#1", turn, str(tmp_path), "测试")

    async def go():
        async with TestClient(TestServer(w.app())) as client:
            r = await client.get(f"/_x/t/{tid}")
            assert r.status == 200
            html_body = await r.text()
            assert "<details><summary>思考 · 定位原因</summary>" in html_body
            assert "✓ 跑命令：pytest" in html_body
            assert "✗ 改 a.txt" in html_body

            # 未放本地缓存时 404，放了之后 200 返回 JS
            r404 = await client.get("/_x/vendor/mermaid.min.js")
            assert r404.status == 404
            vendor = tmp_path / "vendor"
            vendor.mkdir()
            (vendor / "mermaid.min.js").write_text("window.mermaid={};", encoding="utf-8")
            r200 = await client.get("/_x/vendor/mermaid.min.js")
            assert r200.status == 200
            assert "window.mermaid" in await r200.text()

    asyncio.run(go())


def test_live_thread_exposes_chinese_thought_and_masks_english_thought(tmp_path, monkeypatch):
    from anzhuo import translate

    async def go():
        b = _bridge(tmp_path)
        monkeypatch.setattr(translate, "enabled", True)
        s = Session(num=1, name="思考流", cwd=str(tmp_path), engine="gemini")
        b.registry.add(s)
        turn = Turn(started=time.time(), request="分析", last_at=time.time())
        turn.partial_thought = "**先看现状**\n定位问题所在"
        b.runner.turns[1] = turn
        b.web._logged_in = lambda req: True

        async with TestClient(TestServer(b.web.app())) as client:
            r1 = await client.get("/_x/api/thread/1")
            d1 = await r1.json()
            assert d1["live"]["thought"] == "**先看现状**\n定位问题所在"
            assert d1["live"]["thought_wait"] is False

            turn.partial_thought = "Let me carefully inspect the architecture and compare the three engines before proposing changes."
            r2 = await client.get("/_x/api/thread/1")
            d2 = await r2.json()
            assert d2["live"]["thought"] == ""
            assert d2["live"]["thought_wait"] is True

    asyncio.run(go())


def test_frontend_md_and_thought_landmark_via_node():
    """用 Node.js 实测 core.js 的 thoughtLandmark / procHTML / md（分级标题、提示块、任务列表、Mermaid、行内代码保护）。"""
    core = (APP_DIR / "core.js").read_text(encoding="utf-8")
    script = """
const navigator = {userAgent: '', maxTouchPoints: 0};
const document = {documentElement: {classList: {add() {}, remove() {}}}, querySelector: () => null, addEventListener() {}};
const addEventListener = () => {};
const matchMedia = () => ({matches: false});
""" + core + """
const assert = require('assert');

// 1. 思考路标提取
const th = '**先查现状**\\n看了一遍代码\\n**对比差异**\\n发现三处不同\\n**整理方案**\\n分两步改\\n**核对风险**\\n确认边界';
assert.strictEqual(thoughtHeadings(th).length, 4);
assert.strictEqual(thoughtLandmark(th), '… → 对比差异 → 整理方案 → 核对风险');
assert.strictEqual(thoughtLandmark(th, true), '先查现状 → 对比差异 → 整理方案 → 核对风险');
assert.strictEqual(thoughtLandmark('先翻一下日志。再确认端口有没有冲突。'), '再确认端口有没有冲突。');

// 2. procHTML 结构化思考与工具状态
const phtml = procHTML([
  {k: 'think', text: '**定位原因**\\n看了 `acp.py`\\n**拟定修复**\\n补上字段'},
  {k: 'do', text: '改 acp.py', status: 'done'},
  {k: 'do', text: '跑测试', status: 'error'},
], 'live');
assert(phtml.includes('think-trail') && phtml.includes('定位原因 → 拟定修复'));
assert(phtml.includes('st-ic done') && phtml.includes('st-ic err'));

// 3. md 分级标题、行内格式与代码保护、嵌套/任务列表、Alert、语言标与 Mermaid
const sample = [
  '# 一级标题',
  '## 二级标题',
  '### 三级标题',
  '#### 四级标题',
  '结论：先给大白话',
  '',
  '含 **粗体**、*斜体*、~~删除~~ 与 `a * b * c` 代码保护。',
  '',
  '- [x] 第一项完成',
  '  - 子项说明',
  '- [ ] 第二项待办',
  '',
  '> [!WARNING]',
  '> 重启前先等对话空闲',
  '',
  '```python',
  'print("hi")',
  '```',
  '',
  '```mermaid',
  'flowchart LR',
  '  A[开始] --> B[结束]',
  '```',
].join('\\n');
const out = md(sample);
assert(out.includes('<h2>一级标题</h2>'));
assert(out.includes('<h3>二级标题</h3>'));
assert(out.includes('<h4>三级标题</h4>'));
assert(out.includes('<h5>四级标题</h5>'));
assert(out.includes('<h5 class="md-sec">结论</h5>'));
assert(out.includes('<b>粗体</b>') && out.includes('<em>斜体</em>') && out.includes('<del>删除</del>'));
assert(out.includes('<code>a * b * c</code>') && !out.includes('<code>a <em>'));
assert(out.includes('class="task done"') && out.includes('<ul><li>子项说明</li></ul>'));
assert(out.includes('callout-warning') && out.includes('callout-hd">注意</div>'));
assert(out.includes('clang-pill">python</span>'));
assert(out.includes('class="mermaid-box"') && out.includes('data-mermaid="flowchart LR'));
console.log('ALL_JS_OK');
"""
    res = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, check=True)
    assert "ALL_JS_OK" in res.stdout


def test_gemini_mid_turn_steer(tmp_path, fake_acp, monkeypatch):
    """Gemini 干活中途插话：取消当前一步并在同一轮内立即切到插话内容。"""
    monkeypatch.setitem(acp.ENGINES["gemini"], "cmd", acp.ENGINES["fake"]["cmd"])
    monkeypatch.setenv("FAKE_ACP_NEON", "1")
    monkeypatch.setattr(acp, "MODELS_SEEN", {})

    async def go():
        b = _bridge(tmp_path)
        s = Session(num=1, name="插话", cwd=str(tmp_path), engine="gemini")
        b.registry.add(s)
        b.runner.submit(s, Job(text="慢慢做", via="web"))
        for _ in range(100):
            await asyncio.sleep(0.05)
            conn = b.runner.live.get(1)
            if conn and getattr(conn, "accepting_steer", False):
                break
        else:
            raise AssertionError("Gemini 没进入可插话状态")
        pos = b.runner.submit(s, Job(text="改方向：整理一下", via="web"))
        assert pos == -1
        t = await _wait(b, 1)
        assert not t.is_error and not t.interrupted
        assert t.injected == 1
        assert "做完了" in t.final_text
        methods = [c["method"] for c in fake_acp()]
        assert "session/cancel" in methods
        assert methods.count("session/prompt") == 2

    asyncio.run(go())


def test_gemini_native_system_prompt_fork_and_stop_hook(tmp_path, fake_acp, monkeypatch):
    """Gemini 支持原生 systemPrompt.append、会话分叉（从最新或从头）、stop_hook 与 probe 关闭。"""
    monkeypatch.setitem(acp.ENGINES["gemini"], "cmd", acp.ENGINES["fake"]["cmd"])
    monkeypatch.setenv("FAKE_ACP_NEON", "1")
    monkeypatch.setenv("FAKE_ACP_ANTIGRAVITY", "1")
    monkeypatch.setattr(acp, "MODELS_SEEN", {})

    async def go():
        await acp.probe("gemini", str(tmp_path))
        assert any(c["method"] == "session/close" for c in fake_acp())

        b = _bridge(tmp_path)
        called_stop = []
        b.runner.role = lambda s_: {"on_stop": lambda turn, again: (called_stop.append(turn.final_text), "补一句总结")[1] if not again else ""}
        s = Session(num=1, name="原对话", cwd=str(tmp_path), engine="gemini")
        b.registry.add(s)
        b.runner.submit(s, Job(text="整理一下", via="web"))
        t1 = await _wait(b, 1)
        assert not t1.is_error, t1.error
        assert len(called_stop) == 1
        calls = fake_acp()
        new_call = next(c for c in calls if c["method"] == "session/new" and "_meta" in c["params"])
        sp = new_call["params"]["_meta"]["antigravity"]["systemPrompt"]["append"]
        assert "不懂代码" not in sp and "简体中文" in sp
        prompts = [c["params"]["prompt"][0]["text"] for c in calls if c["method"] == "session/prompt"]
        assert prompts[0] == "整理一下" and prompts[1] == "补一句总结"

        # 再存一条较早的历史记录，验证只能从最新一条分叉
        b.web.save_turn("#1", Turn(started=100, ended=101, request="第一句", final_text="第一答"), str(tmp_path), "一")
        latest_id = b.web._records(1)[-1]["id"]
        b.web._logged_in = lambda req: True
        b.web._same_origin = lambda req: True
        async with TestClient(TestServer(b.web.app())) as client:
            r_old = await client.post("/_x/api/fork/1", json={"to": "1-100"})
            assert (await r_old.json())["ok"] is False
            r_ok = await client.post("/_x/api/fork/1", json={"to": latest_id})
            d_ok = await r_ok.json()
            assert d_ok["ok"] is True, d_ok
            fnum = d_ok["num"]

        b.runner.role = None
        fs = b.registry.get(fnum)
        assert fs and fs.forking is True and fs.acp_id == s.acp_id
        b.runner.submit(fs, Job(text="分叉后继续", via="web"))
        tf = await _wait(b, fnum)
        assert not tf.is_error, tf.error
        assert fs.forking is False and fs.acp_id.startswith("fork-")
        assert any(c["method"] == "session/fork" and "_meta" in c["params"] for c in fake_acp())

    asyncio.run(go())


def test_gemini_memory_allowed_and_local_mcp_server(tmp_path):
    """Gemini 默认允许远窗个人记忆读写，且本地 HTTP MCP 能安全暴露 recall_personal_memory 工具。"""
    import aiohttp

    async def go():
        b = _bridge(tmp_path)
        b.memory.set_enabled("admin", True)
        b.memory.capture("admin", "", 9, "9-1/1", 1700000100, "我平时喜欢喝冰美式，不加糖。")
        s = Session(num=1, name="记忆测试", cwd=str(tmp_path), engine="gemini")
        b.registry.add(s)
        assert await b.memory_turns.enabled(s) is True
        ref = await b.memory_turns.reference(s, ["我平时喝什么咖啡？"])
        assert "冰美式" in ref

        from anzhuo import memory_tool
        turn = Turn(started=time.time(), request="查咖啡")
        job = Job(text="查咖啡", via="web", personal=True, memory_search_enabled=True)
        spec = memory_tool.recall_tool(b.runner, s, turn, job)
        assert spec is not None
        srv = acp.LocalMcpServer([spec])
        cfg = await srv.start()
        try:
            async with aiohttp.ClientSession() as cli:
                r401 = await cli.post(cfg["url"], json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert r401.status == 401
                hdr = {"Authorization": f"Bearer {srv.token}"}
                rl = await cli.post(cfg["url"], headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                names = [t["name"] for t in (await rl.json())["result"]["tools"]]
                assert names == ["recall_personal_memory"]
                rc = await cli.post(cfg["url"], headers=hdr, json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "recall_personal_memory", "arguments": {"query": "喝什么咖啡"}},
                })
                txt = (await rc.json())["result"]["content"][0]["text"]
                assert "冰美式" in txt and turn.memory_referenced is True
        finally:
            await srv.close()

    asyncio.run(go())


def test_handoff_lines_do_not_duplicate_reply_or_leak_paths(tmp_path):
    from anzhuo.engines.base import same_reply, strip_handoff, sync_timeline_handoff

    raw_final = (
        "电子书全部做好了。\n\n"
        "交给你：/Users/demo/a.epub、/Users/demo/b.epub、/Users/demo/c.md"
    )
    cleaned_final = "电子书全部做好了。"
    assert strip_handoff(raw_final) == cleaned_final
    assert strip_handoff("正文内容\n交给你：") == "正文内容"
    assert same_reply(raw_final, cleaned_final) is True
    assert same_reply("见[下载讲义](/Users/demo/a.pdf)", "见**下载讲义**") is True

    # 1. 已存档的老记录：timeline 里最后一条 say 仍带着“交给你：...”，去重时不能重复显示、也不能漏出路径
    timeline = [
        {"kind": "you", "text": "帮我做成 epub", "t": 1},
        {"kind": "do", "text": "生成 epub", "status": "done", "t": 2},
        {"kind": "say", "text": raw_final, "t": 3},
    ]
    dialogue, before, proc = Web("http://x", 0, tmp_path)._codex_dialogue(timeline, cleaned_final)
    assert [(x["who"], x["text"]) for x in dialogue] == [("you", "帮我做成 epub")]
    assert [e["k"] for e in proc] == ["do"]
    assert before == []

    # 2. 实时输出里若夹带“交给你：”行，也不应暴露在进度气泡里
    live_items, _ = _insert_live_replies(
        [{"who": "you", "text": "做完发我", "ts": 1}],
        [{"kind": "say", "text": raw_final, "t": 2}, {"kind": "say", "text": "交给你：/Users/demo/a.epub", "t": 3}],
    )
    assert [(x["who"], x["text"]) for x in live_items] == [
        ("you", "做完发我"),
        ("progress", cleaned_final),
    ]

    # 3. 新记录写盘前 sync_timeline_handoff 同步清理 timeline 末尾主回复
    sync_timeline_handoff(timeline, raw_final, cleaned_final)
    assert timeline[-1]["text"] == cleaned_final
    assert timeline[-1]["phase"] == "final_answer"


def test_gemini_update_steps_populates_plan_and_restores_step_counts(tmp_path, fake_acp, monkeypatch):
    """Gemini 调用 update_steps 时实时更新 turn.plan（且不污染操作步数），前端恢复步数与进度文字。"""
    monkeypatch.setitem(acp.ENGINES["gemini"], "cmd", acp.ENGINES["fake"]["cmd"])
    monkeypatch.setenv("FAKE_ACP_NEON", "1")
    monkeypatch.setattr(acp, "MODELS_SEEN", {})

    async def go():
        b = _bridge(tmp_path)
        s = Session(num=1, name="步骤测试", cwd=str(tmp_path), engine="gemini")
        b.registry.add(s)
        b.runner.submit(s, Job(text="按步骤清单做", via="web"))
        t = await _wait(b, 1)
        assert not t.is_error, t.error
        assert t.plan == [
            {"text": "核对代码", "status": "done"},
            {"text": "补充测试", "status": "done"},
            {"text": "重启服务", "status": "done"},
        ]
        # update_steps 不应作为普通操作混入 steps / timeline
        assert t.steps == ["看 a.txt"]
        assert [e["text"] for e in t.timeline if e["kind"] == "do"] == ["看 a.txt"]

    asyncio.run(go())

    thread_js = (APP_DIR / "thread.js").read_text(encoding="utf-8")
    assert "工作过程 · ${count} 步" in thread_js
    assert "工作过程 · ${it.steps} 步" in thread_js
    assert "const at = L.progress ? `${esc(L.progress)} · ` : '';" in thread_js
    assert "看过程 · ${L.process.length} 条" in thread_js
