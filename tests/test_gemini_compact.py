"""Gemini 手动压缩修复、自动压缩双保险阈值与防死循环、警戒线换算测试。"""
import asyncio

from anzhuo.app import Bridge
from anzhuo.config import Config
from anzhuo.sessions import COMPACT, Job, Runner, Session


def _add_session(b: Bridge, cwd: str, name: str, engine: str) -> Session:
    return b.registry.add(Session(num=b.registry.reserve_num(), name=name, cwd=cwd, engine=engine))


class _FakeDT:
    secret = "x"

    def __init__(self):
        self.sent = []

    async def send_markdown(self, uid, title, text):
        self.sent.append((title, text))

    async def send_image(self, uid, path):
        self.sent.append(("图片", str(path)))


def _make_bridge(tmp_path, monkeypatch, **cfg_kw):
    cfg = Config(
        client_id="",
        allowed_user_ids=["me"],
        scratch_root=str(tmp_path / "scratch"),
        auto_route=False,
        **cfg_kw,
    )

    async def no_usage(self, force=False):
        pass

    monkeypatch.setattr(Runner, "refresh_usage", no_usage)
    monkeypatch.setattr(Runner, "refresh_gpt_usage", no_usage)
    monkeypatch.setattr(Runner, "refresh_gemini_usage", no_usage)
    return Bridge(cfg, _FakeDT(), data_dir=tmp_path / "data")


def test_gemini_manual_compact_accepts_acp_id(tmp_path, monkeypatch):
    seen = []

    async def fake_run(self, s, job, turn):
        seen.append((s.num, job.text, job.via))
        if job.text == COMPACT:
            s.context_tokens = 25_000
            s.context_pct = 2.4
            turn.final_text = ""

    monkeypatch.setattr(Runner, "_run", fake_run)
    b = _make_bridge(tmp_path, monkeypatch)

    async def go():
        s = _add_session(b, str(tmp_path), "Gemini 测试", "gemini")
        s.acp_id = "acp-sess-1"
        s.context_tokens = 180_000
        s.context_pct = 17.2
        b.registry.save()

        msg = await b.compact(s.num, via="web")
        assert "开始压缩上下文" in msg
        await asyncio.sleep(0.05)
        assert seen == [(s.num, COMPACT, "web")]
        assert s.context_tokens == 25_000

    asyncio.run(go())


def test_gemini_auto_compact_on_token_threshold_and_floor_guard(tmp_path, monkeypatch):
    seen = []
    compact_calls = 0

    async def fake_run(self, s, job, turn):
        nonlocal compact_calls
        seen.append((job.text, job.via))
        s.acp_id = "acp-sess-2"
        if job.text == COMPACT:
            compact_calls += 1
            # 模拟极端情况：压缩后依然偏高（31万），验证 floor 防死循环
            s.context_tokens = 310_000 if compact_calls == 1 else 40_000
            s.context_pct = 100.0 * s.context_tokens / 1_048_576
            turn.final_text = ""
            return
        if job.text == "第一轮":
            s.context_tokens = 305_000
            s.context_pct = 29.1
            turn.final_text = "第一轮完成"
        elif job.text == "第二轮小幅增长":
            s.context_tokens = 330_000  # 未超过 floor(310k) + 50k，不应再次自动压
            s.context_pct = 31.5
            turn.final_text = "第二轮完成"
        elif job.text == "第三轮明显增长":
            s.context_tokens = 370_000  # 超过 floor(310k) + 50k，应再次自动压
            s.context_pct = 35.3
            turn.final_text = "第三轮完成"

    monkeypatch.setattr(Runner, "_run", fake_run)
    b = _make_bridge(tmp_path, monkeypatch)

    async def go():
        s = _add_session(b, str(tmp_path), "长任务", "gemini")
        b.runner.submit(s, Job(text="第一轮", via="web"))
        await asyncio.sleep(0.08)
        assert seen == [("第一轮", "web"), (COMPACT, "auto")]
        assert b._auto_compact_floor[s.num] == 310_000

        b.runner.submit(s, Job(text="第二轮小幅增长", via="web"))
        await asyncio.sleep(0.08)
        assert seen == [("第一轮", "web"), (COMPACT, "auto"), ("第二轮小幅增长", "web")]

        b.runner.submit(s, Job(text="第三轮明显增长", via="web"))
        await asyncio.sleep(0.08)
        assert seen == [
            ("第一轮", "web"),
            (COMPACT, "auto"),
            ("第二轮小幅增长", "web"),
            ("第三轮明显增长", "web"),
            (COMPACT, "auto"),
        ]
        assert s.context_tokens == 40_000

    asyncio.run(go())


def test_gemini_auto_compact_pct_fallback_and_non_gemini_ignored(tmp_path, monkeypatch):
    seen = []

    async def fake_run(self, s, job, turn):
        seen.append((s.engine, job.text, job.via))
        if s.engine == "gemini":
            s.acp_id = "acp-pct"
            if job.text == COMPACT:
                s.context_tokens = 20_000
                s.context_pct = 10.0
                turn.final_text = ""
            else:
                # 假设小窗口（20万），13万已达 65%，虽未到 30万 token 也应触发
                s.context_tokens = 130_000
                s.context_pct = 65.0
                turn.final_text = "完成"
        else:
            s.codex_id = "codex-1"
            s.context_tokens = 350_000
            s.context_pct = 80.0
            turn.final_text = "完成"

    monkeypatch.setattr(Runner, "_run", fake_run)
    b = _make_bridge(tmp_path, monkeypatch)

    async def go():
        sg = _add_session(b, str(tmp_path), "小窗口Gemini", "gemini")
        b.runner.submit(sg, Job(text="干活", via="web"))
        await asyncio.sleep(0.08)
        assert ("gemini", COMPACT, "auto") in seen

        sc = _add_session(b, str(tmp_path), "GPT对话", "codex")
        b.runner.submit(sc, Job(text="干活", via="web"))
        await asyncio.sleep(0.08)
        assert ("codex", COMPACT, "auto") not in seen

    asyncio.run(go())
