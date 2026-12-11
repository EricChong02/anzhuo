"""引擎接口（Strategy）：一轮怎么跑、中途怎么插话、怎么停，各家自己实现；能力差异集中写在类属性上，别处只查这里。
另有几家共用的小工具：文件夹探测、“交给你：”的约定与解析。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import unquote, urlsplit

from ..folders import blocked, display

if TYPE_CHECKING:
    from ..report import Turn
    from ..sessions import Job, Runner, Session

COMPACT = "/compact"  # 压缩上下文指令（Codex 换成它自己的压缩）
CONFIRM_WAIT = 20 * 60  # 等你确认危险操作最多多久，过了当你不同意


@dataclass(frozen=True)
class ToolSpec:
    """本地工具定义：给 Codex dynamicTools 等复用，不依赖 claude-agent-sdk。"""
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def tool(name: str, description: str, input_schema: dict[str, Any]):
    """轻量 @tool 装饰器，替代原 claude_agent_sdk.tool。"""
    def wrap(fn: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]) -> ToolSpec:
        return ToolSpec(name=name, description=description, input_schema=input_schema, handler=fn)
    return wrap


class FolderBlocked(Exception):
    """要用的文件夹打不开：多半是 macOS 隐私保护在等你点“允许”。"""


async def check_folders(s: "Session") -> None:
    if stuck := await asyncio.to_thread(blocked, [Path(s.cwd), *map(Path, s.add_dirs)]):
        raise FolderBlocked("、".join(display(p) for p in stuck))


def role(runner: "Runner", s: "Session") -> dict:
    """特殊角色的额外工具和约定：{"tools", "append", "disallowed", "on_stop", …}；普通对话是空的。"""
    fn = getattr(runner, "role", None)
    return (fn(s) if fn else None) or {}


class Engine:
    name = ""          # 登记名（Session.engine）
    label = ""         # 显示名：Claude / GPT / Kimi
    tool = ""          # 干活的工具（GPT 是 Codex 在干）；空 = 就是它自己
    key = ""           # 选它用的键（网页模型菜单、话里“用 gpt”）
    default_effort: str | None = None
    pick_model = ""    # 型号怎么选：menu = 远窗的型号表（opus…，存全名）；own = 它自己报的型号；空 = 不选，用它自己配置的
    history = "records"   # 对话记录在哪：transcript = 引擎自己的会话记录（~/.claude）；records = 远窗的每轮记录
    can_steer = False   # 干活中途能插话
    can_rewind = False  # 能“回到这里”
    can_fork = False    # 能分叉
    has_quota = False   # 能查额度
    has_tools = False   # 能带远窗给的工具（交图、交文件）
    stop_hook = False   # 支持角色的 on_stop（该汇报没汇报就让它补上再结束）
    fenced_ok = False   # 受限账号能用（要有护栏和沙箱）
    cache_hint = False  # 隔久了再聊要提示“缓存过期”
    cum_usage = False   # 报的消耗是会话累计的金额（要和上一轮相减）

    @property
    def full(self) -> str:
        return f"{self.label}（{self.tool}）" if self.tool else self.label

    @property
    def brand(self) -> str:
        return f"{self.label} · {self.tool}" if self.tool else self.label

    def available(self) -> bool:
        return True

    def refuses(self, cfg, paths: list) -> str:
        """这些文件夹能不能交给它（按配置）；不能就返回拦下它的那个文件夹名。"""
        return ""

    def models(self) -> tuple[list[str], str]:
        """pick_model = own 时能选的型号和不选时用哪个（给你看的说明）。"""
        return [], f"{self.tool or self.label} 自己配置的模型"

    async def run(self, runner: "Runner", s: "Session", job: "Job", turn: "Turn") -> None:
        """跑一轮：连接放进 runner.live[s.num]（插话、停下用），结束时自己拿掉；结果写进 turn。"""
        raise NotImplementedError

    def steer(self, runner: "Runner", s: "Session", turn: "Turn", job: "Job") -> Awaitable[None] | None:
        """干活中途插话：能插就返回要在后台跑的协程（插不进去由它自己排到下一轮）；不能插返回 None，排队。"""
        return None

    async def halt(self, conn: Any) -> None:
        """停下正在跑的这一轮（conn 是 run 放进 runner.live 的连接）。"""

    def limits(self, runner: "Runner") -> dict:
        return {}

    async def refresh_quota(self, runner: "Runner", force: bool = False) -> None:
        pass

    def unfinished(self, runner: "Runner", s: "Session", turn: "Turn", again: bool) -> str:
        """这一轮要结束时再看一眼（角色的 on_stop）：返回一句话 = 还差什么，让它补上再结束；空 = 可以结束。
        again：已经拦过一次了。Claude 用 Stop 钩子问，Codex 做完后问、要补就再开一轮。"""
        check = role(runner, s).get("on_stop") if self.stop_hook else None
        return check(turn, again) if check else ""


# ---------- 没有远窗工具的引擎（GPT、ACP）共用：约定写在说明里，交图交文件靠最后一行“交给你：” ----------

CODEX_RULES = ("需要用户在几个方案里选时，第一行写“要你定：”加一句问题，选项写成“A. …”，每个选项用具体动作说明差别，推荐写成“推荐：A，具体理由”。需要用户决定才出题。"
               "任务完成后，如果确有值得用户另行决定的具体下一步，可单列‘可选下一步：’加一句可直接发送的短请求，放在交付路径之前。"
               "要把截图或文件（PDF、表格等）交给用户看，在回复最后单独一行写“交给你：”加文件的绝对路径（多个用顿号隔开）；"
               "用户在手机上看，点不开本机路径，不要只写成 Markdown 下载链接。")

GEMINI_READABLE_RULES = ""


def codex_instructions(language: str = "简体中文", extra: str = "") -> str:
    lang = f"回复一律用{language}，工作进度步骤标题也用{language}；专有名词、代码、命令、路径保持原样。" if language else ""
    return (lang + CODEX_RULES + (" " + extra.strip() if extra.strip() else "")).strip()


IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")
# 回复里写成下载链接的本机文件，这几类当作要交给你的（源码、说明文档之类的链接只是出处，不发）
GIVE_EXT = IMG_EXT + (".zip", ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".csv", ".pptx", ".ppt", ".mp4", ".mov", ".mp3", ".7z", ".tar", ".gz")
LINK = re.compile(r"\[([^\]]+)\]\((file://[^\n)]+|/[^)\s]+|~/[^)\s]+|[A-Za-z]:[\\/][^)\s]+)\)", re.I)
HANDOFF_LINE = re.compile(r"^\s*交给你[:：]\s*(.*)$")


def _local_path(raw: str) -> str:
    raw = raw.strip("`'\"")
    if raw.lower().startswith("file://"):
        parsed = urlsplit(raw)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return ""
        path = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:[\\/]", path):
            path = path[1:]
        return path
    return raw


def strip_handoff(text: str) -> str:
    """去掉给远窗解析用的“交给你：本机路径”指令行，避免本机绝对路径暴露在聊天正文或流式输出里。"""
    if not text or "交给你" not in text:
        return text
    lines = [line for line in text.splitlines() if not HANDOFF_LINE.match(line)]
    return "\n".join(lines).strip()


def _normalize_reply(text: str) -> str:
    cleaned = strip_handoff(text)
    def _plain_give_link(m: re.Match[str]) -> str:
        local = _local_path(m.group(2))
        if local and Path(local).suffix.lower() in GIVE_EXT:
            return f"**{m.group(1)}**"
        return m.group(0)
    return LINK.sub(_plain_give_link, cleaned).strip()


def same_reply(a: str, b: str) -> bool:
    """判断两段回复在剥离“交给你：”指令行及本机文件下载链接后是否为同一条回复。"""
    a_s, b_s = (a or "").strip(), (b or "").strip()
    if not a_s or not b_s:
        return a_s == b_s
    return a_s == b_s or _normalize_reply(a_s) == _normalize_reply(b_s)


def sync_timeline_handoff(timeline: list[dict], raw_final: str, cleaned_final: str) -> None:
    """handoff 清洗 final_text 后，同步清理 timeline 里对应的最后一条主回复，避免存档与过程页残留本机路径。"""
    if not raw_final:
        return
    for entry in reversed(timeline):
        if entry.get("kind") == "say" and not entry.get("sub") and not entry.get("filler"):
            if same_reply(entry.get("text", ""), raw_final):
                entry["text"] = cleaned_final
                entry.setdefault("phase", "final_answer")
            break


def handoff(text: str, cwd: str) -> tuple[str, list[str], list[str]]:
    """GPT / Gemini 回复里要交给你的截图和文件：最后一行“交给你：路径”；它们常写成 [下载…](/本机/路径 或 file:///…) 链接，
    这种链接你在手机上点不开，指向能交的文件就拿出来照常发（网页、钉钉），链接只留文字。"""
    imgs: list[str] = []
    files: list[str] = []

    def take(raw: str) -> bool:
        local = _local_path(raw)
        if not local:
            return False
        fp = Path(local).expanduser()
        if not fp.is_absolute():
            fp = Path(cwd) / fp
        if not fp.is_file() or str(fp) in imgs + files:
            return fp.is_file()
        (imgs if fp.suffix.lower() in IMG_EXT else files).append(str(fp))
        return True

    def replace_link(m: re.Match[str]) -> str:
        local = _local_path(m.group(2))
        if local and Path(local).suffix.lower() in GIVE_EXT and take(local):
            return f"**{m.group(1)}**"
        return m.group(0)

    keep = []
    for line in text.splitlines():
        m = HANDOFF_LINE.match(line)
        if m:
            for raw in re.split(r"[,，、;；\s]+", m.group(1)):
                if raw:
                    take(raw)
            continue
        keep.append(LINK.sub(replace_link, line))
    return "\n".join(keep).strip(), imgs, files
