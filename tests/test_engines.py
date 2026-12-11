"""引擎抽象：能力表、选模型的键 → 引擎、统一的批准入口（policy）、Runner 的调度收尾。"""
import asyncio
import time
from types import SimpleNamespace as NS

from anzhuo import acp, guard
from anzhuo import engines
from anzhuo.engines import CLAUDE, CODEX, policy
from anzhuo.engines.acp import permission_target
from anzhuo.report import Turn
from anzhuo.sessions import Job, Runner, Session


def test_capability_table(monkeypatch):
    monkeypatch.setitem(acp.ENGINES, "kimi", {"name": "Kimi", "cmd": ["kimi", "acp"]})
    kimi = engines.get("kimi")
    assert engines.get("claude") is CLAUDE and engines.get("codex") is CODEX and engines.get("kimi") is kimi
    assert engines.get("") is CODEX and engines.get("没登记的") is CODEX   # 未登记引擎默认 Codex
    assert engines.is_acp("kimi") and not engines.is_acp("codex") and not engines.is_acp(None)
    assert (CLAUDE.label, CODEX.label, kimi.label) == ("Claude", "GPT", "Kimi")
    assert CODEX.full == "GPT（Codex）" and CODEX.brand == "GPT · Codex" and kimi.full == kimi.brand == "Kimi"
    caps = lambda e: (e.can_steer, e.can_rewind, e.can_fork, e.has_quota, e.has_tools, e.stop_hook, e.fenced_ok)  # noqa: E731
    assert caps(CLAUDE) == (False,) * 7 and not CLAUDE.available()       # Claude 已停用占位
    assert caps(CODEX) == (True, True, True, True, True, True, False)
    assert caps(kimi) == (False,) * 7                                   # 不能插话、回退、分叉，查不到额度，带不上工具
    assert (CLAUDE.history, CODEX.history, kimi.history) == ("records", "records", "records")
    assert not CLAUDE.cache_hint and not CLAUDE.cum_usage and not CODEX.cache_hint and not CODEX.cum_usage


def test_pick_keys_to_engines(monkeypatch):
    monkeypatch.setitem(acp.ENGINES, "kimi", {"name": "Kimi", "cmd": ["kimi", "acp"]})
    assert engines.engine_of("gpt") == "codex" and engines.engine_of("kimi") == "kimi"
    assert engines.engine_of("claude-opus-5-5") is None and engines.engine_of("claude") is None and engines.engine_of(None) is None
    assert engines.by_key("gpt") is CODEX and engines.by_key("nope") is None
    # 已有对话不能换家（定时任务）
    assert not engines.switches("opus", "claude") and engines.switches("gpt", "claude")
    assert not engines.switches("gpt", "codex") and engines.switches("opus", "kimi") and not engines.switches("kimi", "kimi")
    # 中途换型号：Claude 已下线，现有引擎均不支持按菜单中途换型号
    assert not engines.can_switch_model("claude", "claude-sonnet-5-5")
    assert not engines.can_switch_model("claude", "gpt") and not engines.can_switch_model("claude", "kimi")
    assert not engines.can_switch_model("codex", "claude-sonnet-5-5") and not engines.can_switch_model("kimi", "claude-sonnet-5-5")
    assert not engines.can_switch_model("codex", None)


def test_policy_judges_commands_and_files():
    assert policy.danger("execute", "git push origin main") == guard.danger("git push origin main")
    assert policy.danger("execute", "ls -la") is None
    assert policy.danger("execute", "") is None                          # Codex 往终端里写输入：没有命令，照旧放行
    assert "看不出" in policy.danger("execute", "", strict=True)          # ACP 看不出跑什么：问你
    # 删、挪文件：和 rm <路径> 同一套规则
    for p in ("/Users/demo/重要.txt", "~/文稿/a b.txt", "相对/路径.txt", "/tmp/x.txt", "/private/var/folders/ab/x"):
        assert policy.danger("delete", p) == guard.danger(f"rm '{p}'"), p
    assert policy.danger("delete", "/Users/demo/重要.txt") == "删除 重要.txt"
    assert policy.danger("delete", ["/tmp/a", "/var/folders/b"]) is None   # 临时目录里的放行
    assert policy.danger("move", ["/tmp/a.txt", "/Users/demo/b.txt"]) == "挪走 b.txt"
    assert "看不出" in policy.danger("delete", []) and "看不出" in policy.danger("move", None)
    assert policy.danger("edit", "/Users/demo/a.txt") is None and policy.danger("read", "") is None
    assert policy.shown("delete", ["/a", "/b"]) == "删除：/a /b" and policy.shown("execute", "ls") == "ls"


def test_policy_approve_asks_only_when_dangerous():
    asked = []

    async def decide(s, turn, what, cmd):
        asked.append((what, cmd))
        return len(asked) == 1   # 第一次同意，之后不同意

    async def go():
        r, s, t = NS(decide=decide), Session(num=1, name="x", cwd="/tmp"), Turn(started=0)
        assert await policy.approve(r, s, t, "execute", "ls") is None and not asked   # 不危险：不打扰
        assert await policy.approve(r, s, t, "execute", "sudo ls") is True
        assert await policy.approve(r, s, t, "delete", "/Users/demo/a.txt") is False
        assert await policy.approve(r, s, t, "execute", "", strict=True, title="Bash") is False
        assert [c for _, c in asked] == ["sudo ls", "删除：/Users/demo/a.txt", "Bash"]

    asyncio.run(go())


def test_acp_permission_target():
    known = {"kind": "move", "rawInput": {"source": "a.txt", "destination": "/Users/demo/b.txt"}}
    assert permission_target("move", known, known, "/work") == ["/work/a.txt", "/Users/demo/b.txt"]
    titled = {"kind": "delete", "title": "Deleting /Users/demo/c.txt"}
    assert permission_target("delete", {}, titled, "/work") == ["/Users/demo/c.txt"]
    run = {"kind": "execute", "title": "Bash", "rawInput": {"command": "git push"}}
    assert permission_target("execute", run, run, "/work") == "git push"
    assert permission_target("edit", {}, {}, "/work") == ""


def test_unfinished_follows_role_and_capability(monkeypatch):
    monkeypatch.setitem(acp.ENGINES, "kimi", {"name": "Kimi", "cmd": ["kimi", "acp"]})
    r = Runner(None, None)
    s, t = Session(num=1, name="x", cwd="/tmp"), Turn(started=0)
    assert CODEX.unfinished(r, s, t, False) == ""   # 普通对话：没有角色
    r.role = lambda s_: {"on_stop": lambda turn, again: "" if again else "先汇报"}
    assert CODEX.unfinished(r, s, t, False) == "先汇报" and CODEX.unfinished(r, s, t, True) == ""
    assert CLAUDE.unfinished(r, s, t, False) == ""   # Claude 已停用：不拦
    assert engines.get("kimi").unfinished(r, s, t, False) == ""   # ACP 带不上汇报工具：不拦


def test_codex_follow_up_turn_when_unfinished(tmp_path, monkeypatch):
    """Codex 没有 Stop 钩子：做完后问 unfinished，该汇报没汇报就再开一轮；回复仍用补之前那段。"""
    from anzhuo import codex, sessions
    from anzhuo.engines import base
    turns = []

    class Conn:
        def __init__(self, *args, **kw):
            self.done, self.model, self.turn_status = asyncio.Event(), "", ""
            self.on_event = args[1]

        async def start(self): pass
        async def open_thread(self, *a): return "th"
        async def close(self): pass

        async def start_turn(self, text, images, effort, model=None):
            turns.append(text)
            self.on_event("item/completed", {"item": {"type": "agentMessage", "text": f"答{len(turns)}"}})
            self.turn_status = "completed"
            self.done.set()
            return f"t{len(turns)}"

    async def go():
        monkeypatch.setattr(codex, "CodexConn", Conn)
        monkeypatch.setattr(base, "blocked", lambda *a: "")
        registry = sessions.Registry(tmp_path / "sessions.json")
        s = registry.add(Session(num=1, name="x", cwd=str(tmp_path), engine="codex"))
        runner = Runner(registry, None)
        runner.role = lambda s_: {"on_stop": lambda turn, again: "补上汇报" if len(turns) == 1 else ""}
        turn = Turn(started=time.time())
        await CODEX.run(runner, s, Job("干活"), turn)
        assert turns == ["干活", "补上汇报"] and turn.final_text == "答1" and not turn.is_error
        assert 1 not in runner.live   # 连接用完就拿掉

    asyncio.run(go())


def test_cancel_while_waiting_for_slot_clears_busy(tmp_path):
    """在等并行名额时被取消（关机、重启）：不能一直算“在忙”。"""
    from anzhuo.sessions import Registry

    async def go():
        registry = Registry(tmp_path / "sessions.json")
        s = registry.add(Session(num=1, name="x", cwd=str(tmp_path)))
        r = Runner(registry, None, max_parallel=1)
        await r.sem.acquire()   # 名额被别的对话占着
        r.submit(s, Job(text="排着"))
        for _ in range(50):
            await asyncio.sleep(0.01)
            if 1 in r.waiting:
                break
        assert r.busy(1) and 1 in r.waiting
        r.workers[1].cancel()
        await asyncio.gather(r.workers[1], return_exceptions=True)
        assert 1 not in r.waiting and not r.busy(1)

    asyncio.run(go())


def test_steer_dispatch_by_capability(monkeypatch):
    """插话：Codex 连接开着才插，已停用的 Claude 和普通 ACP 一律排队。"""
    monkeypatch.setitem(acp.ENGINES, "kimi", {"name": "Kimi", "cmd": ["kimi", "acp"]})
    sent = []

    class Live:
        async def steer(self, text, images):
            sent.append(("codex", text))

    async def go():
        r = Runner(registry=None, on_done=None)
        for num, engine in ((1, "claude"), (2, "codex"), (3, "kimi")):
            r.turns[num], r.live[num] = Turn(started=time.time(), request="干活"), Live()
            r.workers[num] = asyncio.get_running_loop().create_future()   # 假装有人在干活
        assert r.submit(Session(num=1, name="a", cwd="/tmp", engine="claude"), Job(text="排队1")) == 1
        assert r.submit(Session(num=2, name="b", cwd="/tmp", engine="codex"), Job(text="也插")) == -1
        assert r.submit(Session(num=3, name="c", cwd="/tmp", engine="kimi"), Job(text="排队")) == 1
        await asyncio.sleep(0.05)
        r.live.pop(2)
        assert r.submit(Session(num=2, name="b", cwd="/tmp", engine="codex"), Job(text="没连上")) == 1
        assert sent == [("codex", "也插")]
        assert r.turns[2].injected == 1 and [j.text for j in r.queued(1)] == ["排队1"] and [j.text for j in r.queued(3)] == ["排队"]

    asyncio.run(go())


def test_other_engines_keep_their_model(tmp_path, monkeypatch):
    """GPT、Kimi 的对话不会被钉钉“模型 N opus”、定时任务改成 Claude 的型号（中途不换家）。"""
    import pytest

    from anzhuo.app import Bridge
    from anzhuo.config import Config
    from test_bridge import FakeDT, msg
    monkeypatch.setitem(acp.ENGINES, "kimi", {"name": "Kimi", "cmd": ["kimi", "acp"]})
    dt = FakeDT()

    async def go():
        b = Bridge(Config(client_id="x", allowed_user_ids=["me"], scratch_root=str(tmp_path / "s"), dingtalk_quiet=False),
                   dt, data_dir=tmp_path / "data")
        k = b.registry.add(Session(num=7, name="查资料", cwd=str(tmp_path), engine="kimi", model="k3"))
        await b.ding.on_raw(msg("模型 7 opus"))
        assert k.model == "k3" and "中途换不了" in dt.sent[-1][1]
        with pytest.raises(ValueError, match="不能切换"):
            b.jobs.create({"target": 7, "model": "opus", "prompt": "每天查一下", "kind": "daily", "time": "08:00"})
        c = b.registry.add(Session(num=8, name="写代码", cwd=str(tmp_path), engine="codex", model="gpt-6.2-sol"))
        await b.ding.on_raw(msg("模型 8 sonnet"))
        assert c.model == "gpt-6.2-sol" and "中途换不了" in dt.sent[-1][1]

    asyncio.run(go())


def test_legacy_deepseek_session_uses_default_codex_and_preserves_directory_limits():
    from anzhuo.codex import CodexConn
    old = Session(num=1, name="原对话", cwd="/tmp", engine="deepseek", model="deepseek-v4-pro", claude_id="old")
    assert (old.engine, old.model, old.claude_id) == ("codex", engines.CODEX.DEFAULT_MODEL, "old")
    for model in ("gpt-6-luna", "gpt-5.6-luna"):
        previous = Session(num=2, name="旧对话", cwd="/tmp", engine="codex", model=model, codex_id="keep")
        assert (previous.model, previous.codex_id) == (engines.CODEX.DEFAULT_MODEL, "keep")
    assert old.luna_handoff_pending and not engines.LUNA.has_quota
    assert engines.engine_of("deepseek") == "codex" and not engines.LUNA.fenced_ok
    cfg = NS(deepseek_block=["私密"])
    assert engines.LUNA.refuses(cfg, ["/work/私密资料/附件"]) == "私密"
    assert not engines.LUNA.refuses(cfg, ["/work/普通"])
    params = {"sandbox": "workspace-write", "config": {}}
    CodexConn("/work", lambda *a: None, blocked_prefixes=("私密",))._protect_directories(params)
    assert "sandbox" not in params
    profile = params["config"]["permissions"]["luna"]["filesystem"]
    assert profile["/**/私密*/**"] == "deny" and profile[":workspace_roots"] == "write"


def test_said_engine_model(monkeypatch):
    """旧的 Luna 和 DeepSeek 选择使用远窗的 GPT 执行型号。"""
    from anzhuo import codex
    from anzhuo.intent import inline_overrides, said_engine_model
    monkeypatch.setattr(codex, "MODELS_SEEN", {"gpt-6.1-sol": "", "gpt-6-luna": "", "gpt-5.6-luna": ""})
    assert said_engine_model("codex", "用 gpt luna 改个按钮") is None
    assert said_engine_model("codex", "交给 codex 做") is None
    assert said_engine_model("deepseek", "用 deepseek pro 查查") == engines.CODEX.DEFAULT_MODEL
    assert said_engine_model("deepseek", "用 deepseek 查查") == engines.CODEX.DEFAULT_MODEL
    assert said_engine_model("gemini", "用 gemini neon 写个脚本") == "gemini-4-neon"
    assert said_engine_model("gemini", "gemini 用 carbon 查一下") == "gemini-4-carbon"
    assert said_engine_model("gemini", "用 gemini hydrogen") == "gemini-4-hydrogen"
    for phrase in ("用 deepseek 查个资料", "模型用 Luna", "用 gpt-6-luna", "用 GPT Luna"):
        assert inline_overrides(phrase)[0] == "gpt"


def test_model_feedback_waits_and_does_not_merge(monkeypatch):
    from anzhuo.engines import MODELS
    async def go():
        runner = Runner(None, lambda *a: None)
        monkeypatch.setattr(runner, '_ensure_worker', lambda n: None)
        s = Session(num=1, name='课', cwd='/tmp', model=MODELS['opus'])
        runner.turns[1] = Turn(started=time.time(), request='正在做')
        runner.turns[1].accepting = True
        runner.submit(s, Job(text='第一批', via='feedback', model_override=MODELS['sonnet']))
        runner.submit(s, Job(text='第二批', via='feedback', model_override=MODELS['opus']))
        assert [j.model_override for j in runner.queued(1)] == [MODELS['sonnet'], MODELS['opus']]
        assert s.model == MODELS['opus'] and not runner.tasks
    asyncio.run(go())


def test_inherited_gpt_default_upgrades_without_overriding_explicit_choice(tmp_path):
    import json
    from anzhuo.sessions import Registry
    path = tmp_path / 'sessions.json'
    path.write_text(json.dumps({"sessions": {
        "1": {"num": 1, "name": "旧默认", "cwd": "/tmp", "engine": "codex", "codex_id": "old-thread"},
        "2": {"num": 2, "name": "手选", "cwd": "/tmp", "engine": "codex", "model": "gpt-6.1-sol"}}}))
    reg = Registry(path)
    assert reg.get(1).model == 'gpt-6.2-sol'
    assert reg.get(1).codex_id == 'old-thread'
    assert reg.get(2).model == 'gpt-6.1-sol'


def test_codex_turbo_mode_uses_unrestricted_sandbox_except_delegated_or_protected():
    """Codex 开启 turbo_mode 后使用 danger-full-access + never；委派和目录保护仍保留严格沙箱。"""
    from anzhuo.codex import CodexConn

    sent = []

    async def fake_request(self, method, params, timeout=None):
        sent.append((method, params))
        if method == "thread/start":
            return {"thread": {"id": "p1"}, "model": "gpt-6.2-sol"}
        if method == "thread/fork":
            return {"thread": {"id": "c1", "attachedToThreadId": "p1"}, "model": "gpt-6.2-sol"}
        return {}

    orig = CodexConn.request
    CodexConn.request = fake_request
    try:
        c = CodexConn("/work", lambda *a: None, turbo=True)
        asyncio.run(c.open_thread(None, "rules"))
        start_params = next(p for m, p in sent if m == "thread/start")
        assert start_params["sandbox"] == "danger-full-access"
        assert start_params["approvalPolicy"] == "never"

        sent.clear()
        d = CodexConn("/work", lambda *a: None, delegated=True, turbo=True)
        asyncio.run(d.open_thread(None, "rules"))
        del_params = next(p for m, p in sent if m == "thread/start")
        assert del_params["sandbox"] == "workspace-write"
        assert del_params["approvalPolicy"] == "on-request"
    finally:
        CodexConn.request = orig
