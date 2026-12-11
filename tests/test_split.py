"""分工表（split.py）：老写法兼容、首选用不了换备选、受限账号、点名了哪家，以及设置页存回 config.toml。"""
from pathlib import Path

import pytest

from anzhuo import acp, prefs, split
from anzhuo.config import Config, load_config
from anzhuo.engines import CODEX, LUNA


@pytest.fixture
def both(monkeypatch):
    """本机可以使用 Codex 与 Gemini。"""
    monkeypatch.setattr(type(CODEX), "available", lambda self: True)
    monkeypatch.setattr(acp, "available", lambda name: name == "gemini")


def cfg(**rows) -> Config:
    return Config(split=split.normalize(rows))


def test_normalize_and_legacy():
    t = split.normalize(None)
    assert t["design"]["use"] == "gemini" and t["dev"]["use"] == "gemini" and t["simple"]["use"] == "gemini"
    assert t["design"]["backup"] == "gpt" and t["dev"]["backup"] == "gpt"
    assert split.normalize(None, {"dev_model": "haiku"})["dev"]["use"] == "gemini"           # 已下线 Claude 老写法洗回默认
    assert split.normalize({"dev": "gpt"}, {"dev_model": "haiku"})["dev"]["use"] == "gpt"    # 新写法优先，简写也认
    assert split.normalize({"dev": {"model": "x"}})["dev"] == {"use": "gemini", "model": "x", "effort": "", "backup": ""}
    assert split.normalize({"dev": {"use": "deepseek", "backup": "sonnet"}})["dev"] == {
        "use": "gpt", "model": "", "effort": "", "backup": ""}


def test_load_config_reads_split(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('design_model = "fable"\n[split.dev]\nuse = "gpt"\nmodel = "gpt-5.5-terra"\nbackup = "gemini"\n', encoding="utf-8")
    c = load_config(p)
    assert c.split["design"]["use"] == "gemini"
    assert c.split["dev"] == {"use": "gpt", "model": "gpt-5.5-terra", "effort": "", "backup": "gemini"}


def test_choose_primary_backup_fallback(both, monkeypatch):
    c = cfg(dev={"use": "gpt", "model": "gpt-5.5-terra", "effort": "high", "backup": "gemini"})
    got = split.choose(c, "dev", ["/tmp"])
    assert (got.pick, got.engine, got.full_model, got.effort, got.note) == ("gpt", "codex", "gpt-5.5-terra", "high", "")
    monkeypatch.setattr(type(CODEX), "available", lambda self: False)   # Codex 没装：换备选，并说清为什么
    got = split.choose(c, "dev", ["/tmp"])
    assert got.pick == "gemini" and got.engine == "gemini" and "没装" in got.note and "备选" in got.note
    monkeypatch.setattr(acp, "available", lambda name: False)           # 没设备选且首选不可用：退回 GPT
    got = split.choose(cfg(dev={"use": "gemini"}), "dev", ["/tmp"])
    assert got.pick == "gpt" and "备选" not in got.note
    monkeypatch.setattr(acp, "available", lambda name: name == "gemini")
    assert split.choose(c, None).pick == "gemini"                       # 档位不明当简单任务


def test_choose_respects_deepseek_block_and_fenced(both):
    c = Config(split=split.normalize({"simple": {"use": "deepseek", "backup": "gemini"}}), deepseek_block=["私密资料"])
    assert split.choose(c, "simple", ["/x/notes"]).pick == "gpt"
    got = split.choose(c, "simple", ["/x/私密资料/日记"])
    assert got.pick == "gpt"
    got_fenced = split.choose(c, "simple", ["/x/notes"], fenced=True)
    assert got_fenced.pick == "gpt" and "受限账号" in got_fenced.note


def test_choose_within_named_engine(both):
    c = cfg(dev={"use": "gpt", "backup": "gemini"})
    got = split.choose(c, "dev", engine="claude")
    assert got.pick == "gpt" and "Claude 已卸载" in got.note
    assert split.choose(c, "dev", engine="gemini").pick == "gemini"
    assert split.choose(cfg(dev={"use": "gemini"}), "dev", engine="deepseek").pick == "gpt"


def test_choose_by_quota(both):
    """质量优先：首选这家偏紧照用；告急 / 撞线才换备选，备选得更宽裕。"""
    c = cfg(dev={"use": "gpt", "backup": "gemini"}, design={"use": "gemini", "backup": "gpt"})
    assert split.choose(c, "dev", levels={"gpt": "偏紧"}).pick == "gpt"
    got = split.choose(c, "dev", levels={"gpt": "告急"})
    assert got.pick == "gemini" and "额度告急" in got.note
    assert split.choose(c, "dev", levels={"gpt": "告急", "gemini": "告急"}).pick == "gpt"     # 备选那家也一样紧：不换
    assert split.choose(c, "dev", levels={"gpt": "撞线", "gemini": "撞线"}).pick == "gpt"
    got = split.choose(cfg(simple={"use": "gemini", "backup": ""}), "simple", levels={"gemini": "撞线"})  # 没备选撞线：退回 GPT
    assert got.pick == "gpt" and "额度撞线" in got.note
    assert split.choose(c, "dev", engine="gpt", levels={"gpt": "撞线"}).pick == "gpt"         # 点名了哪家：不看额度


def test_check(both):
    ok = split.normalize({"dev": {"use": "gpt", "backup": "gemini", "effort": "high"}})
    assert split.check(ok) == ""
    assert "首选" in split.check({"dev": {"use": "gpt-9"}})
    assert "首选" in split.check({"dev": {"use": "opus"}})
    assert "备选" in split.check({"dev": {"use": "gpt", "backup": "nope"}})
    assert "档位" in split.check({"other": {"use": "gpt"}})


def test_describe():
    s = split.describe(cfg(dev={"use": "gpt", "backup": "gemini"}))
    assert "设计与前端用 gemini（备选 gpt）" in s and "开发用 gpt（备选 gemini）" in s


def test_prefs_saves_split_and_drops_legacy(both, tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('dev_model = "sonnet"  # 老写法\nreply_language = "简体中文"\n', encoding="utf-8")
    cur = load_config(p)
    changes = prefs.parse({"split": {"dev": {"use": "gpt", "model": "", "effort": "", "backup": "gemini"}}}, cur)
    assert changes["split"]["dev"]["use"] == "gpt" and changes["split"]["design"]["use"] == "gemini"
    prefs.save(p, changes)
    text = p.read_text(encoding="utf-8")
    assert "dev_model" not in text and "[split.dev]" in text and 'reply_language = "简体中文"' in text
    assert 'model = ""' not in text                                       # 空的项不写
    assert load_config(p).split["dev"] == {"use": "gpt", "model": "", "effort": "", "backup": "gemini"}
    with pytest.raises(prefs.Invalid, match="分工表"):
        prefs.parse({"split": {"dev": {"use": "gpt-9", "model": "gpt-5"}}}, cur)
    f = next(x for x in prefs.schema() if x["key"] == "split")
    assert [r[0] for r in f["rows"]] == ["design", "work", "dev", "simple"] and ["gpt", "GPT（Codex）"] in f["picks"]
    assert LUNA.key not in f["engine_models"]
    assert LUNA.key not in dict(f["picks"])
    assert Path(p).exists()


def test_new_session_follows_split(both, tmp_path, monkeypatch):
    """新开对话没点名：照分工表选引擎，开工卡片写明是分工表定的；点名了就照你说的。"""
    import asyncio
    router = pytest.importorskip("anzhuo.router")
    from anzhuo.app import Bridge
    from anzhuo.dingtalk import Incoming
    from anzhuo.sessions import Runner
    from test_bridge import FakeDT

    async def classify(text, timeout=15):
        return "dev"
    monkeypatch.setattr(router, "classify_kind", classify)
    submitted = []

    async def fake_submit(self, s, text, inc, opening=""):
        submitted.append(opening)
    monkeypatch.setattr(Bridge, "submit", fake_submit)
    monkeypatch.setattr(Runner, "_run", lambda *a, **k: None)
    (tmp_path / "w").mkdir()
    c = Config(scratch_root=str(tmp_path / "s"),
               split=split.normalize({"dev": {"use": "gpt", "model": "gpt-5.5-terra", "effort": "high", "backup": "gemini"}}))
    inc = lambda t: Incoming(sender_id="me", sender_nick="", conversation_type="1", kind="text", text=t, via="web")

    async def go():
        b = Bridge(c, FakeDT(), data_dir=tmp_path / "data")
        n = b.registry.reserve_num()
        await b.start_session(n, tmp_path / "w", [], "修个 bug", inc("修个 bug"))
        s = b.registry.get(n)
        assert (s.engine, s.model, s.effort) == ("codex", "gpt-5.5-terra", "high")
        assert "分工表 · 开发" in submitted[-1]
        n = b.registry.reserve_num()
        await b.start_session(n, tmp_path / "w", [], "修个 bug 用 gemini", inc("修个 bug 用 gemini"))
        s = b.registry.get(n)
        assert s.engine == "gemini" and "Gemini" in submitted[-1] and "分工表" not in submitted[-1]
        b.quota.levels["gpt"] = "撞线"
        n = b.registry.reserve_num()
        await b.start_session(n, tmp_path / "w", [], "用 gpt 写方案", inc("用 gpt 写方案"))
        s = b.registry.get(n)
        assert s.engine == "codex" and "GPT · Codex" in submitted[-1] and "分工表" not in submitted[-1]
    asyncio.run(go())


@pytest.mark.parametrize("window", ["five_hour", "seven_day"])
@pytest.mark.parametrize("used,expected", [(.799, "gpt"), (.8, "gpt"), (.95, "gpt")])
def test_work_keeps_gpt_across_eighty_percent(both, window, used, expected):
    c = cfg(work={"use": "gpt", "backup": ""})
    got = split.choose(c, "work", limits_gpt={window: (used, None)}, levels={"gpt": "告急"})
    assert got.pick == expected
    assert split.choose(c, "work", engine="gpt", limits_gpt={window: (used, None)}).pick == "gpt"


def test_quota_fallback_preserves_access_boundaries(both):
    c = cfg(work={"use": "gpt", "backup": "gemini"})
    c.deepseek_block = ["私密资料"]
    limits = {"five_hour": (.8, None)}
    assert split.choose(c, "work", ["/tmp/私密资料"], limits_gpt=limits).pick == "gpt"
    assert split.choose(c, "design", limits_gpt=limits).pick == "gemini"
    assert split.choose(c, "work", levels={"gpt": "撞线"}).pick == "gemini"


def test_auto_choice_refreshes_and_recovers_gpt(both):
    import asyncio
    from types import SimpleNamespace as NS

    async def go():
        runner = NS(limits_gpt={})
        bridge = NS(cfg=cfg(work={"use": "gpt", "backup": ""}), runner=runner, quota_levels={})
        readings = [.8, .2]

        async def refresh():
            runner.limits_gpt = {"seven_day": (readings.pop(0), None)}
        runner.refresh_gpt_usage = refresh
        assert (await split.auto_choose(bridge, "work")).pick == "gpt"
        bridge.quota_levels["gpt"] = "撞线"  # 刷新后的实际恢复读数优先于旧档位。
        assert (await split.auto_choose(bridge, "work")).pick == "gpt"
        # 点名模型时不读取、也不覆盖。
        assert (await split.auto_choose(bridge, "work", engine="gpt")).pick == "gpt"
        assert not readings
    asyncio.run(go())


@pytest.mark.parametrize("used", [.799, .8])
def test_new_work_session_and_explicit_models(both, tmp_path, monkeypatch, used):
    import asyncio
    from anzhuo.app import Bridge
    from anzhuo.dingtalk import Incoming
    from test_bridge import FakeDT

    async def go():
        b = Bridge(cfg(work={"use": "gpt", "backup": ""}), FakeDT(), data_dir=tmp_path / "data")
        b.runner.limits_gpt = {"seven_day": (used, None)}
        b.quota.levels.update(gpt="偏紧")
        submitted = []

        async def submit(s, text, inc, opening=""):
            submitted.append(opening)
        monkeypatch.setattr(b, "submit", submit)
        inc = Incoming(sender_id="me", sender_nick="", conversation_type="1", kind="text", text="", via="web")
        for text, kind, model, expected in [
            ("整理工作通知", "work", None, "codex"),
            ("用 GPT 写工作总结", "work", None, "codex"),
            ("用 gemini 设计网页", "design", None, "gemini"),
        ]:
            n = b.registry.reserve_num()
            await b.start_session(n, tmp_path, [], text, inc, kind=kind, model=model)
            assert b.registry.get(n).engine == expected
            if text == "整理工作通知" and used >= .8:
                assert b.registry.get(n).model in (None, CODEX.DEFAULT_MODEL)
        assert "Gemini" in submitted[-1] and "分工表" not in submitted[-1]
    asyncio.run(go())
