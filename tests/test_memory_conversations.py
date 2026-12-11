"""经过真人输入、队列、引擎提示边界、历史回填的验收，样本均为虚构。"""
import asyncio
import json

import pytest

from anzhuo.app import Bridge
from anzhuo.config import Config
from anzhuo.dingtalk import Incoming, NoDingTalk
from anzhuo.engines import CODEX
from anzhuo.memory_turns import PREFIX
from anzhuo.sessions import Job, Runner, Session


def setup_bridge(path):
    bridge = Bridge(Config(dingtalk=False, auto_route=False), NoDingTalk(), path / "data")
    bridge.runner.auto_title = False
    bridge.memory.set_enabled("admin", True)
    return bridge


def session(bridge, num, *, owner="admin", engine="codex", name="普通聊天"):
    return bridge.registry.add(Session(num=num, name=name, cwd=str(bridge.data_dir.parent / "chat"),
                                       owner=owner, engine=engine, titled=True))


def test_two_fresh_conversations_and_inert_history(tmp_path, monkeypatch):
    wire = []

    async def fake_run(runner, s, job, turn):
        wire.append((s.num, job.text, job.for_engine(), list(turn.memory_inputs)))
        turn.final_text = "好的。"

    monkeypatch.setattr(Runner, "_run", fake_run)
    async def no_quota(*args, **kwargs):
        pass
    monkeypatch.setattr(Runner, "refresh_usage", no_quota)
    monkeypatch.setattr(Runner, "refresh_gpt_usage", no_quota)
    monkeypatch.setattr(Runner, "refresh_gemini_usage", no_quota)

    async def go():
        b = setup_bridge(tmp_path)
        def incoming(text, via="web"):
            return Incoming("local", "", "1", "text", text=text, via=via)
        for num, text, owner, via in [
            (1, "我喜欢简短的回答。", "admin", "web"),
            (2, "我喜欢什么样的回答？", "admin", "web"),
            (3, "我喜欢什么样的回答？", "someone", "web"),
            (4, "我叫虚构访客。", "admin", "auto"),
        ]:
            s = session(b, num, owner=owner, engine="codex" if num == 2 else "gemini")
            await b.submit(s, text, incoming(text, via))
            await b.runner.workers[num]
        assert "简短" in wire[1][2] and "简短" not in wire[1][1]
        assert wire[1][3] == [wire[1][1]]
        assert not any("虚构访客" in x["text"] for x in b.memory.list_items("admin"))
        assert PREFIX not in wire[2][2] and not wire[3][3]
    asyncio.run(go())


def test_backfill_specific_history_correction_and_forgetting(tmp_path):
    async def go():
        b = setup_bridge(tmp_path)
        s = session(b, 17)
        session(b, 18, owner="guest")
        b.web.turns_dir.mkdir(exist_ok=True)
        def record(num, stamp, said, **fields):
            stem = f"{num}-{stamp}"
            obj = dict(id=stem, started=stamp, said=said, original_text="收到。", **fields)
            (b.web.turns_dir / f"{stem}.json").write_text(json.dumps(obj, ensure_ascii=False))
        record(17, 1700000100, "我叫秋树。")
        record(17, 1700000101, "我叫山坡。", via="auto")
        record(17, 1700000102, "我叫小松。", via="web", memory_inputs=[], interrupted=True)
        record(18, 1700000103, "我叫秋月。")
        assert await b.import_memories("admin", 17) == 1
        assert await b.import_memories("admin", 17) == 0
        with pytest.raises(ValueError):
            await b.import_memories("admin", 18)
        rows = b.memory.list_items("admin")
        assert len(rows) == 1 and "秋树" in rows[0]["text"]
        s2 = session(b, 19)
        assert "秋树" in await b.memory_turns.lookup(s2, "我的名字是什么")
        assert not await b.memory_turns.lookup(s2, "忘记秋树")
        answer = await b.memory_turns.reference(s2, ["忘记个人记忆 #" + str(rows[0]["id"])])
        assert "已移除" in answer and not b.memory.list_items("admin")
        assert await b.import_memories("admin", s.num) == 0
        assert "秋树" not in await b.memory_turns.reference(s2, ["你还记得我的名字吗？"])
    asyncio.run(go())


def test_opt_in_for_other_engines_and_protected_model(tmp_path):
    async def go():
        b = setup_bridge(tmp_path)
        b.memory.capture("admin", "", 1, "1-1/1", 1700000100, "我叫冬树。")
        s = session(b, 2, engine="custom")
        q = "我的名字是什么？"
        assert not await b.memory_turns.lookup(s, q)
        b.cfg.memory_extra_engines = ["custom"]
        assert "冬树" in await b.memory_turns.lookup(s, q)
        s.engine, s.model = "codex", "gpt-6-luna"
        b.cfg.deepseek_block = ["校内"]
        assert not await b.memory_turns.lookup(s, q)
    asyncio.run(go())


def test_model_explicit_keyword_search_and_no_resave_from_memory(tmp_path):
    async def go():
        from anzhuo.report import Turn
        b = setup_bridge(tmp_path)
        s = session(b, 3)
        b.memory.capture("admin", "", 1, "1-1/1", 1700000100, "帮我给云杉地图起一个名字。", "我提议叫流光谷。")
        assert "流光谷" in await b.memory_turns.lookup(s, "云杉地图")
        turn = Turn(started=1700000101, memory_inputs=["这句话该怎么表达更清楚？"], memory_referenced=True)
        turn.final_text = "当时我提议叫流光谷。"
        await b.memory_turns.completed(s, turn)
        assert len(b.memory.list_items("admin")) == 1
    asyncio.run(go())


def test_native_memory_managed_only_for_enrolled_users(tmp_path):
    from anzhuo.codex import CodexConn
    from anzhuo.personal_memory import MemoryStore
    store = MemoryStore(tmp_path / "memory.db", default_admin=False)
    assert not store.controls_native("admin")
    store.set_enabled("admin", True)
    store.set_enabled("admin", False)
    assert store.controls_native("admin") and not store.controls_native("guest")
    client = CodexConn(str(tmp_path), lambda *args: None)
    config = {"config": {"features": {"other": True}}}
    client._configure_memory(config)
    assert config == {"config": {"features": {"other": True}}}
    client.manage_native_memory = True
    client._configure_memory(config)
    assert config["config"]["features"] == {"other": True, "memories": False}
    assert config["config"]["memories"] == {"use_memories": False, "generate_memories": False}


@pytest.mark.parametrize("picture_first", [True, False])
def test_web_picture_and_text_can_steer_same_turn(tmp_path, monkeypatch, picture_first):
    from anzhuo.report import Turn

    async def go():
        bridge = setup_bridge(tmp_path)
        s = session(bridge, 1)
        runner = bridge.runner
        turn = Turn(started=1, via="web", memory_inputs=[] if picture_first else ["先说一句"])
        runner.turns[s.num] = turn
        delivered = []

        async def receive(runner, session, turn, job):
            delivered.append(job)

        monkeypatch.setattr(CODEX, "steer", receive)
        job = Job("补充", via="web", personal=picture_first,
                  images=[] if picture_first else [tmp_path / "picture.png"])
        assert runner.submit(s, job) == -1
        await asyncio.gather(*runner.tasks)
        assert delivered == [job]

    asyncio.run(go())
