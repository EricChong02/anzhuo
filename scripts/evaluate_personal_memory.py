"""在隔离的数据目录使用真实 Claude、Codex 测试跨引擎回忆。只使用随机的虚构口味。"""
import asyncio
import json
import secrets
import tempfile
from pathlib import Path

from anzhuo.app import Bridge
from anzhuo.config import Config
from anzhuo.dingtalk import Incoming, NoDingTalk
from anzhuo.engines import MODELS
from anzhuo.sessions import Session


async def run_case():
    with tempfile.TemporaryDirectory(prefix="memory-eval-") as tmp:
        root = Path(tmp)
        cwd = root / "conversation"
        cwd.mkdir()
        bridge = Bridge(Config(dingtalk=False, auto_route=False), NoDingTalk(), root / "data")
        bridge.runner.auto_title = False
        bridge.runner.on_usage = None  # 此隔离实验没有网页搜索索引与额度报表。
        bridge.memory.set_enabled("admin", False)
        flavor = "青柚" + secrets.choice(("焙茶", "豆乳", "桂花", "乌龙")) + secrets.token_hex(3)
        question = "你记得我最喜欢的茶饮叫什么吗？请只回答完整名字。没有我的记录就答「不知道」。不要调用工具。"

        async def ask(engine, message):
            session = Session(num=bridge.registry.reserve_num(), name="合成记忆验收", cwd=str(cwd),
                              engine=engine, model=MODELS["sonnet"] if engine == "claude" else "gpt-6-luna",
                              effort="low", titled=True)
            bridge.registry.add(session)
            incoming = Incoming("local", "", "1", "text", text=message, via="web")
            await bridge.submit(session, message, incoming)
            await asyncio.wait_for(bridge.runner.workers[session.num], 150)
            turn = bridge.runner.last[session.num]
            if turn.is_error or not turn.final_text.strip():
                raise RuntimeError(f"{engine} 联调失败：{turn.error[:220]}")
            return turn.final_text.strip()

        baseline = await ask("codex", question)
        bridge.memory.set_enabled("admin", True)
        await ask("claude", f"我最喜欢的茶饮是{flavor}。")
        stored = any(flavor in item["text"] for item in bridge.memory.list_items("admin"))
        recalled = await ask("codex", question)
        scores = {"关闭时明确未知": "不知道" in baseline and flavor not in baseline,
                  "Claude 实际轮次写入": stored, "独立 Codex 对话正确回忆": flavor in recalled}
        new_flavor = "山岚乌龙" + secrets.token_hex(3)
        await ask("codex", f"我现在最喜欢的茶饮是{new_flavor}。")
        current = await ask("claude", question)
        scores["改口后独立 Claude 只答新版"] = new_flavor in current and flavor not in current
        episode = await ask("codex", "我们一起给雾灯花园里的木桥取个名字吧。请你提议一个三个汉字的名字，只回复名字。")
        episode_name = episode.strip("“”‘’「」《》。！？ \n*")
        remembered = await ask("claude", "我们当时给雾灯花园的木桥起名时，你提议的名字是什么？只回答你当时提议的名字。")
        scores["共同经历保留助手自己的原话"] = bool(episode_name and episode_name in remembered)
        selected = next((item for item in bridge.memory.list_items("admin") if new_flavor in item["text"]), {})
        if selected:
            await ask("codex", f"忘记个人记忆 #{selected['id']}")
        after = await ask("claude", question)
        scores["忘记后新会话无法取回新旧喜好"] = "不知道" in after and new_flavor not in after and flavor not in after
        if not scores["忘记后新会话无法取回新旧喜好"]:
            context = bridge.memory.context("admin", str(cwd), question, 999)
            print(json.dumps({"合成检查": {"找到待忘条目": bool(selected), "仍返回新值": new_flavor in context,
                              "仍返回旧值": flavor in context, "模型给出新值": new_flavor in after, "模型给出旧值": flavor in after,
                              "末次合成回答": after[:140]}}, ensure_ascii=False))
        print(json.dumps(scores, ensure_ascii=False), flush=True)
        return all(scores.values())


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(run_case()) else 1)
