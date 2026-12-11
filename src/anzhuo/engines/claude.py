"""已停用的 Claude 引擎占位：本机已彻底卸载 Claude 与 claude-agent-sdk。
保留极简类定义仅供加载既有历史 Claude 对话（只读回看 turns/*.json，不允许再发送新消息）。"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from .base import Engine

if TYPE_CHECKING:
    from ..report import Turn
    from ..sessions import Job, Runner, Session

NOISE = re.compile(r"^\s*(No response requested\.?)?\s*$", re.I)
RETIRED_MSG = "本机已卸载 Claude，历史 Claude 对话为只读状态；请改用 GPT 或 Gemini 新开对话，或点右上角接力到 GPT / Gemini。"


class ClaudeEngine(Engine):
    name, label, key = "claude", "Claude", "claude"
    pick_model = ""
    history = "records"  # 从远窗自己的 turns/*.json 只读渲染历史，不再依赖 ~/.claude 或 claude-agent-sdk
    can_steer = can_rewind = can_fork = has_quota = has_tools = stop_hook = fenced_ok = cache_hint = cum_usage = False

    def available(self) -> bool:
        return False

    def limits(self, runner: "Runner") -> dict:
        return {}

    async def refresh_quota(self, runner: "Runner", force: bool = False) -> None:
        return None

    async def run(self, runner: "Runner", s: "Session", job: "Job", turn: "Turn") -> None:
        raise RuntimeError(RETIRED_MSG)

    async def halt(self, conn: Any) -> None:
        return None
