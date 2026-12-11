"""验证本机与远窗已彻底移除 Claude / claude-agent-sdk，且 Codex、Gemini 与历史只读对话均正常。"""
from __future__ import annotations

import asyncio
import importlib
import json
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from anzhuo import collaboration, engines, memory_tool, split
from anzhuo.config import Config
from anzhuo.relay import Relays
from anzhuo.report import Turn
from anzhuo.sessions import Job, Registry, Session
from anzhuo.web import Web
from anzhuo.web.common import hash_password, model_options


def test_claude_sdk_uninstalled():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("claude_agent_sdk")


def test_claude_engine_is_retired_and_readonly():
    assert engines.CLAUDE.available() is False
    assert engines.CLAUDE.history == "records"
    assert engines.CLAUDE not in engines.known()
    assert not any(k in ("sonnet", "opus", "haiku", "fable", "claude") for k, _ in model_options())
    assert not any(k in ("sonnet", "opus", "haiku", "fable", "claude") for k, _ in split.picks())
    with pytest.raises(RuntimeError, match="已卸载 Claude"):
        asyncio.run(engines.CLAUDE.run(NS(), Session(num=1, name="old", cwd="/tmp", engine="claude"), Job(text="hi"), Turn(started=1)))


def test_local_tool_decorator_works_for_codex_memory_and_collaboration(tmp_path):
    s = Session(num=1, name="gpt", cwd=str(tmp_path), engine="codex")
    t = Turn(started=1, accepting=True)
    j = Job(text="回忆一下", personal=True, memory_search_enabled=True, via="web")

    async def fake_recall(_s, q):
        return f"命中：{q}"

    runner = NS(recall_memory=fake_recall, registry=NS(path=tmp_path / "sessions.json"), image_tasks={})
    rec = memory_tool.recall_tool(runner, s, t, j)
    assert rec is not None
    assert rec.name == memory_tool.NAME and isinstance(rec.input_schema, dict)
    out = asyncio.run(rec.handler({"query": "测试"}))
    assert not out["isError"] and "命中：测试" in out["content"][0]["text"]

    ctools = collaboration.tools(runner, s, t)
    assert {x.name for x in ctools} == {"delegate_simple", "review_delegation"}
    assert all(callable(x.handler) and isinstance(x.input_schema, dict) for x in ctools)


def test_legacy_claude_session_loads_readonly_from_turns_and_can_relay(tmp_path, monkeypatch):
    # 模拟早期 sessions.json 里省略 engine 的历史 Claude 对话
    (tmp_path / "sessions.json").write_text(json.dumps({
        "sessions": {"1": {"num": 1, "name": "旧 Claude 对话", "cwd": str(tmp_path), "claude_id": "old-cid-1"}},
        "current": 1,
        "next_num": 2,
    }), encoding="utf-8")
    turns_dir = tmp_path / "turns"
    turns_dir.mkdir()
    (turns_dir / "1-1000.json").write_text(json.dumps({
        "id": "1-1000", "request": "帮我看看这段代码", "started": 1000, "ended": 1005,
        "model": "claude-opus-5-5", "final_text": "已经看完了，这是结论。",
        "timeline": [{"kind": "you", "text": "帮我看看这段代码", "t": 1000}],
    }), encoding="utf-8")

    reg = Registry(tmp_path / "sessions.json")
    s1 = reg.get(1)
    assert s1 is not None and s1.engine == "claude"
    assert Session(num=2, name="新对话", cwd=str(tmp_path)).engine == "codex"

    monkeypatch.setattr(type(engines.CODEX), "available", lambda self: True)
    monkeypatch.setattr(engines.get("gemini"), "available", lambda: True)

    b = NS(
        cfg=Config(folders={}, scratch_root=str(tmp_path / "s")),
        registry=reg,
        runner=NS(turns={}, limits={}, limits_gpt={}, limits_gemini={}, default_effort="medium",
                  busy=lambda n: False, compacting=lambda n: "", queued=lambda n: [], last={}),
        outgoing={},
        quota_levels={},
        events=NS(on=lambda *a, **k: None, emit=lambda *a, **k: asyncio.sleep(0)),
        record=lambda *a, **k: None,
        user_id="me",
    )
    b.relays = Relays(b)
    targets = [t["to"] for t in b.relays.targets(s1)]
    assert targets == ["gpt", "gemini"]

    async def go():
        w = Web("http://x.example", 0, tmp_path, user="u", pw_hash=hash_password("p", iters=1000))
        w.bridge = b
        b.web = w
        c = TestClient(TestServer(w.app()))
        await c.start_server()
        try:
            await c.post("/_x/login", data={"username": "u", "password": "p"})
            th = await (await c.get("/_x/api/thread/1")).json()
            assert th["readonly"] is True
            assert any(it["text"] == "已经看完了，这是结论。" for it in th["items"])
            assert [t["to"] for t in th["relay_targets"]] == ["gpt", "gemini"]

            resp = await c.post("/_x/api/send", json={"num": 1, "text": "继续"})
            assert resp.status == 400
            body = await resp.json()
            assert body["ok"] is False and "只读" in body["error"]
        finally:
            await c.close()

    asyncio.run(go())


def test_split_normalizes_legacy_claude_config():
    norm = split.normalize({
        "design": {"use": "opus", "backup": "sonnet"},
        "dev": {"use": "sonnet", "backup": "fable"},
        "work": {"use": "gpt"},
        "simple": {"use": "deepseek", "model": "deepseek-flash"},
    })
    assert norm["design"]["use"] == "gemini" and norm["design"]["backup"] == ""
    assert norm["dev"]["use"] == "gemini" and norm["dev"]["backup"] == ""
    assert norm["work"]["use"] == "gpt"
    assert norm["simple"]["use"] == "gpt" and norm["simple"]["model"] == ""
