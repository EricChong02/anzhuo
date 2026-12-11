"""双引擎升级回归测试：Gemini 代码委派、Codex 独立配置去桌面干扰、个人偏好卡与语义记忆、Gemini 文件回退、双引擎周报。"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from anzhuo import acp, codex, collaboration, value_report
from anzhuo.app import Bridge
from anzhuo.config import Config
from anzhuo.dingtalk import Incoming, NoDingTalk
from anzhuo.personal_memory import MemoryStore
from anzhuo.report import Turn
from anzhuo.sessions import Job, Registry, Runner, Session
from anzhuo.web import Web, hash_password

AGENT = Path(__file__).with_name("fake_acp_agent.py")


def test_codex_isolated_config_strips_desktop_noise_keeps_office(tmp_path):
    main, home = tmp_path / "main", tmp_path / "anzhuo"
    main.mkdir()
    (main / "config.toml").write_text(
        'notify = ["/Applications/Sky", "turn-ended"]\n'
        'model = "gpt-6.2-sol"\n\n'
        '[plugins."documents@openai-primary-runtime"]\nenabled = true\n\n'
        '[plugins."computer-use@openai-bundled"]\nenabled = true\n\n'
        '[mcp_servers.computer-use]\ncommand = "x"\nenabled = true\n\n'
        '[mcp_servers.qwennote]\nurl = "https://minutes.qwennote.cn/mcp"\n',
        encoding="utf-8",
    )
    codex.ensure_isolated_home(home, main)
    out = (home / "config.toml").read_text(encoding="utf-8")
    assert "notify" not in out
    assert 'documents@openai-primary-runtime' in out
    assert 'qwennote' in out
    import tomllib
    parsed = tomllib.loads(out)
    assert parsed["plugins"]["documents@openai-primary-runtime"]["enabled"] is True
    assert parsed["plugins"]["computer-use@openai-bundled"]["enabled"] is False
    assert parsed["mcp_servers"]["computer-use"]["enabled"] is False


def test_gemini_can_delegate_code_and_exposes_tool(tmp_path, monkeypatch):
    reg = Registry(tmp_path / "sessions.json")
    async def done(session, turn):
        pass
    runner = Runner(reg, done)
    async def no_refresh(*a, **kw):
        pass
    monkeypatch.setattr(runner, "refresh_usage", no_refresh)
    monkeypatch.setattr(runner, "refresh_gpt_usage", no_refresh)
    gs = Session(num=reg.reserve_num(), name="设计页", cwd=str(tmp_path), engine="gemini", owner="admin")
    reg.add(gs)
    turn = Turn(started=1.0, request="做页面")
    spec = collaboration.code_tool(runner, gs, turn)
    assert spec is not None and spec.name == "delegate_code"
    assert collaboration.code_tool(runner, Session(2, "受限", str(tmp_path), engine="gemini", root=str(tmp_path)), turn) is None
    assert collaboration.code_tool(runner, Session(3, "gpt", str(tmp_path), engine="codex"), turn) is None

    from anzhuo import code_delegate
    async def fake_limits():
        return {"five_hour": (0.2, None), "seven_day": (0.3, None)}
    monkeypatch.setattr(code_delegate, "rate_limits", fake_limits)

    async def fake_run(session, job, t):
        (tmp_path / "calc.py").write_text("x = 1\n", encoding="utf-8")
        t.changed_files.append(str(tmp_path / "calc.py"))
        t.final_text = "后端写好了"

    monkeypatch.setattr(runner, "_run", fake_run)
    res = asyncio.run(asyncio.wait_for(runner._delegate_code(gs, turn, {
        "kind": "backend", "task": "写计算模块", "why": "独立后端", "paths": ["calc.py"], "acceptance": "运行通过",
    }), 5))
    assert res["state"] == "completed" and res["child_num"] != gs.num


def test_personal_memory_profile_aliases_semantic_and_image_text(tmp_path):
    store = MemoryStore(tmp_path / "mem.sqlite")
    store.set_enabled("admin", True)
    with pytest.raises(ValueError):
        store.set_profile("admin", "密码是 123456")
    saved = store.set_profile("admin", "中学信息科技教师，常做智瞰课程和远窗维护。")
    assert "信息科技教师" in saved
    assert store.get_profile("admin") == saved

    # 词面别名同义词：“原创”命中“远窗”记忆
    store.capture("admin", "", 1, "1-1/1", 1750000001, "这个项目以后统一叫远窗。")
    ctx = store.context("admin", "", "原创这个项目叫什么？", 99)
    assert "个人偏好卡" in ctx and "信息科技教师" in ctx
    assert "远窗" in ctx

    # 语义回调：词面无交集时也能自然召回
    store.capture("admin", "", 2, "2-1/1", 1750000002, "我平时备课喜欢用思维导图梳理框架。")
    called = []
    def fake_semantic(q, cands):
        called.append((q, len(cands)))
        return [c["id"] for c in cands if "思维导图" in c["text"]]
    ctx2 = store.context("admin", "", "下周讲新课怎么搭结构更顺手？", 99, semantic=fake_semantic)
    assert called and "思维导图" in ctx2

    # 网页 API 读写偏好卡
    async def check_web():
        pw = hash_password("secret", iters=1000)
        site = Web("http://example.test", 0, tmp_path, accounts={"admin": {"role": "admin", "hash": pw}})
        site.bridge = SimpleNamespace(memory=store, registry=SimpleNamespace(sessions={}), import_memories=None)
        async with TestClient(TestServer(site.app())) as client:
            await client.post("/_x/login", data={"username": "admin", "password": "secret"}, allow_redirects=False)
            r1 = await (await client.get("/_x/api/memory")).json()
            assert r1["profile"] == saved
            r2 = await (await client.post("/_x/api/memory", json={"action": "profile", "text": "常做互动课"})).json()
            assert r2["ok"] is True and r2["profile"] == "常做互动课"
            r3 = await (await client.post("/_x/api/memory", json={"action": "profile", "text": ""})).json()
            assert r3["ok"] is True and r3["profile"] == ""
    asyncio.run(check_web())

    # 带图但有本人文字时仍允许记忆触发
    b = Bridge(Config(dingtalk=False, auto_route=False), NoDingTalk(), tmp_path / "bdata")
    s = Session(1, "测", str(tmp_path), engine="gemini")
    inc = Incoming("local", "", "1", "text", text="我喜欢浅蓝背景", via="web")
    assert b.memory_turns.human(s, "我喜欢浅蓝背景", inc, [tmp_path / "a.png"]) is True
    assert b.memory_turns.human(s, "（见图）", inc, [tmp_path / "a.png"]) is False


def test_gemini_file_rewind_and_cancel_and_continue(tmp_path, monkeypatch):
    work = tmp_path / "proj"
    work.mkdir()
    doc = work / "note.txt"
    doc.write_text("v0", encoding="utf-8")

    log = tmp_path / "acp.log"
    monkeypatch.setenv("FAKE_ACP_LOG", str(log))
    monkeypatch.setenv("FAKE_ACP_NEON", "1")
    monkeypatch.setitem(acp.ENGINES["gemini"], "cmd", [sys.executable, str(AGENT)])
    monkeypatch.setattr(acp, "MODELS_SEEN", {})
    async def no_usage(self, force=False):
        pass
    monkeypatch.setattr(Runner, "refresh_usage", no_usage)
    monkeypatch.setattr(Runner, "refresh_gpt_usage", no_usage)
    monkeypatch.setattr(Runner, "refresh_gemini_usage", no_usage)

    async def go():
        b = Bridge(Config(dingtalk=False, auto_route=False, web_base="https://xe.example"), NoDingTalk(), tmp_path / "data")
        async def push(*a, **kw):
            return 1
        b.web.push.send = push
        s = Session(num=1, name="回退测", cwd=str(work), engine="gemini")
        b.registry.add(s)

        # 第一轮
        b.runner.submit(s, Job(text="整理一下", via="web"))
        while b.runner.busy(1) or 1 not in b.runner.last:
            await asyncio.sleep(0.05)
        t1 = b.runner.last[1]
        assert t1.checkpoint_before and t1.checkpoint_after
        rec1 = b.web._records(1)[-1]["id"]
        await asyncio.sleep(1.05)

        # 模拟第二轮期间文件被改动（在第二轮执行前准备，执行时改文件）
        orig_prompt = acp.AcpConn.prompt
        async def prompt_and_edit(self, text, images):
            if "第二轮" in text:
                doc.write_text("v2-bad", encoding="utf-8")
            return await orig_prompt(self, text, images)
        monkeypatch.setattr(acp.AcpConn, "prompt", prompt_and_edit)

        b.runner.submit(s, Job(text="第二轮：整理一下", via="web"))
        await asyncio.sleep(0.1)
        while b.runner.busy(1) or b.runner.last[1] is t1:
            await asyncio.sleep(0.05)
        assert doc.read_text(encoding="utf-8") == "v2-bad"

        b.web._logged_in = lambda req: True
        b.web._same_origin = lambda req: True
        async with TestClient(TestServer(b.web.app())) as client:
            # 回退到第一轮并恢复文件
            r = await (await client.post("/_x/api/rewind/1", json={"to": rec1, "files": True})).json()
            assert r["ok"] is True, r
            assert doc.read_text(encoding="utf-8") == "v0"
            # 撤销回退，文件恢复到 v2-bad
            ru = await (await client.post("/_x/api/rewind/1", json={"cancel": True})).json()
            assert ru["ok"] is True
            assert doc.read_text(encoding="utf-8") == "v2-bad"
            # 再次回退并恢复文件，然后发新一句继续
            r2 = await (await client.post("/_x/api/rewind/1", json={"to": rec1, "files": True})).json()
            assert r2["ok"] is True and doc.read_text(encoding="utf-8") == "v0"

        old_acp_id = s.acp_id
        prev_last = b.runner.last[1]
        b.runner.submit(s, Job(text="第三轮：整理一下", via="web"))
        await asyncio.sleep(0.1)
        while b.runner.busy(1) or b.runner.last[1] is prev_last:
            await asyncio.sleep(0.05)
        assert s.rewind_at == ""
        assert s.acp_id and s.acp_id != old_acp_id

    asyncio.run(go())


def test_dual_engine_value_report_markdown_and_summary():
    turns = [
        {"id": "1-1", "num": 1, "t": 100, "ended": 120, "said": "做封面", "title": "做完了", "model": "Gemini（gemini-4-neon）"},
        {"id": "1-2", "num": 1, "t": 200, "ended": 220, "said": "颜色不对", "title": "做完了", "model": "Gemini（gemini-4-neon）"},
        {"id": "2-1", "num": 2, "t": 300, "ended": 320, "said": "写教案", "title": "做完了", "model": "GPT（gpt-6.2-sol）"},
    ]
    labels = {"1-1": "推进", "1-2": "返工", "2-1": "推进"}
    rep = value_report.week_report(
        turns, labels, {}, {1: 1, 2: 2}, {1: "互动课封面", 2: "物联网教案"},
        None, None, 0, 7 * 86400, engine_used={"gpt": 42.0, "gemini": 35.0},
    )
    assert rep["engines"]["gemini"]["said"] == 2 and rep["engines"]["gemini"]["rework_rate"] == 50
    assert rep["engines"]["gpt"]["said"] == 1 and rep["engines"]["gpt"]["used_pct"] == 42.0
    assert rep["top"][0]["name"] == "互动课封面" and rep["top"][0]["engine"] == "Gemini"
    md = value_report.markdown([rep], now=8 * 86400)
    assert "GPT（轮 · 返工 · 周额度）" in md and "Gemini（轮 · 返工 · 周额度）" in md
    assert "周额度 42.0%" in md and "周额度 35.0%" in md
    line = value_report.summary_line(rep)
    assert "GPT 1 轮" in line and "Gemini 2 轮" in line
