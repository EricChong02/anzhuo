"""钉钉卡片：干活时的进度卡（同一张卡原地更新，带“停下”按钮）和“要你定”按钮卡（点一下就把选择交回对话）。"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .report import Turn

SHOW_STEPS = 6  # 进度卡只列最近几步，手机一屏看得完


def _short(text: str, n: int = 22) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def step_label(name: str, inp: dict) -> str | None:
    """把一次工具调用说成一句人话；不值得给你看的返回 None。"""
    def fname(key: str = "file_path") -> str:
        return Path(str(inp.get(key) or inp.get("notebook_path") or "")).name or "文件"

    if name == "Read":
        return f"看 {fname()}"
    if name in ("Edit", "MultiEdit", "NotebookEdit"):
        return f"改 {fname()}"
    if name == "Write":
        return f"写 {fname()}"
    if name == "Bash":
        return "跑命令：" + _short(inp.get("description") or inp.get("command") or "", 18)
    if name in ("Grep", "Glob"):
        return "搜：" + _short(inp.get("pattern") or "", 18)
    if name == "WebSearch":
        return "上网查：" + _short(inp.get("query") or "", 18)
    if name == "WebFetch":
        return "读网页"
    if name in ("Task", "Agent"):
        return "派助手：" + _short(inp.get("description") or "", 18)
    if name == "Skill":
        return "按流程：" + _short(inp.get("skill") or "", 18)
    if name.endswith("update_plan"):
        return None
    if name.endswith("send_images"):
        return "交截图"
    if name in ("ToolSearch", "ListAgents", "TaskStop"):
        return None
    return _short(name.split("__")[-1], 22)


def _buttons(buttons: list[dict]) -> str:
    return json.dumps({"msgButtons": buttons}, ensure_ascii=False)


def board_data(items: list[tuple[str, int, Turn | None]], moved: bool = False) -> dict:
    """工作台卡：所有在做、排队的对话一张卡列全，每件带“停”按钮。items 是 (标签, 编号, 这一轮；排队的为 None)。
    moved=True 是被挪到下面后留下的那张旧卡；items 为空表示都做完了。"""
    now = time.strftime("%H:%M")
    if moved:
        return {"title": "工作台", "markdown": "进展挪到下面了 ↓", "tips": "", "sys_full_json_obj": _buttons([])}
    if not items:
        return {"title": "工作台 · 都做完了", "markdown": f"现在没有在做的活（{now}）", "tips": "",
                "sys_full_json_obj": _buttons([])}
    lines, buttons = [], []
    for label, num, turn in items:
        if turn is None:
            lines.append(f"**{_short(label, 18)}**　排队中")
            continue
        mins = int((time.time() - turn.started) // 60)
        last = turn.steps[-1] if turn.steps else "刚开始，正在看情况"
        lines.append(f"**{_short(label, 18)}**　{mins} 分钟 · 第 {len(turn.steps)} 步  \n"
                     f"在做：{_short(turn.request or '看图', 24)}  \n最新：{last}")
        buttons.append({"text": f"停 #{num}", "color": "gray", "id": f"stop:{num}", "request": True})
    running = sum(1 for _, _, t in items if t is not None)
    return {"title": f"工作台 · {running} 件在做", "markdown": "\n\n".join(lines), "tips": f"{now} 更新",
            "sys_full_json_obj": _buttons(buttons)}


@dataclass
class Decision:
    question: str
    options: list[tuple[str, str]]  # (字母, 选项说明)
    recommend: str | None = None
    reason: str = ""


_OPTION = re.compile(r"^\s*(?:\|\s*)?(?:[-*]\s*)?(?:方案|选项)?\s*([A-D1-4])\s*(?:[.．、:：)）]|\|)\s*(.+)$")
_RECOMMEND = re.compile(r"(?:我推荐|推荐)(?:选|方案|选项|\s|[：:])*([A-D1-4])(?:[，,：:。 .、]\s*)?(.*)$")
_CHOICE_QUESTION = re.compile(r"要你定|选哪|选一[个项种]|选其一|二选一|哪(?:个|种|项|套|条|一).*?[？?]")


def reply_lines(text: str) -> list[str]:
    """只取正文，代码块里的示例不作为可点回复。"""
    lines = []
    fence = ""
    for raw in text.splitlines():
        line = raw.strip()
        if fence:
            if line.startswith(fence):
                fence = ""
        elif match := re.match(r"^(\x60{3,}|~{3,})", line):
            fence = match[1]
        else:
            lines.append(line.replace("**", "").strip())
    return lines


def parse_decision(text: str, loose: bool = False) -> Decision | None:
    lines = reply_lines(text)
    marker = next((i for i, line in enumerate(lines) if line.lstrip("# ").startswith("要你定")), None)
    if marker is None and not loose:
        return None
    if marker is not None:
        lines = lines[marker:]
    question = next((line for line in reversed(lines) if _CHOICE_QUESTION.search(line)
                     and not _OPTION.match(line)), "")
    options = {}
    rec = None
    # 问题也可能写在列表后面。只接受与选择问句相邻的编号项。
    before_question = set()
    in_choices = False
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i]
        if not line or _RECOMMEND.fullmatch(line):
            continue
        if _OPTION.match(line):
            if in_choices:
                before_question.add(i)
        else:
            in_choices = bool(_CHOICE_QUESTION.search(line))

    numeric_choices = False
    for i, line in enumerate(lines):
        if not line:
            continue
        if _CHOICE_QUESTION.search(line) and not _OPTION.match(line):
            numeric_choices = True
            continue
        if match := _OPTION.match(line):
            key, label = match.groups()
            if key.isdigit() and not (numeric_choices or i in before_question):
                continue
            options.setdefault(key, label.split("|")[0].strip() if line.startswith("|") else label.strip())
        elif match := _RECOMMEND.fullmatch(line):
            rec = match
        else:
            numeric_choices = False
    if len(options) < 2:
        return None
    if not question:
        question = next((line for line in reversed(lines) if line.endswith(("？", "?"))), "选哪个？")
    question = re.sub(r"^[#\s]*要你定[：:\s]*", "", question) or "选哪个？"
    shown = list(options.items())[:4]
    recommended = rec is not None and rec[1] in dict(shown)
    return Decision(_short(question, 60), shown, rec[1] if recommended else None,
                    rec[2].strip() if recommended else "")


def suggested_reply(text: str) -> str:
    """只提取回复末尾明确给用户的下一步，允许交付路径跟在后面。"""
    lines = [line for line in reply_lines(text) if line and not line.startswith("交给你：")]
    if not lines:
        return ""
    match = re.fullmatch(
        r"(?:可选下一步[：:]\s*|(?:要不要|是否需要)我(?:再|帮你)?|如果(?:你愿意|需要)[，,]我可以(?:再|帮你)?)"
        r"([^。！？?\n]{2,60})[？?。]?", lines[-1])
    return match[1].strip() if match else ""


def decision_data(label: str, d: Decision, picked: str | None = None) -> dict:
    lines = [f"**{d.question}**"] + [f"**{k}**　{_short(v, 60)}" for k, v in d.options]
    if d.recommend:
        lines.append(f"推荐 {d.recommend}")
    if picked:
        lines.append(f"**你选了 {picked}**，已交给 {label}")
    buttons = [] if picked else [
        {"text": f"选 {k}" + ("（推荐）" if k == d.recommend else ""), "color": "blue" if k == d.recommend else "gray",
         "id": f"pick:{k}", "request": True} for k, _ in d.options]
    return {"title": f"{'已选 ' + picked if picked else '要你定'} · {label}", "markdown": "  \n".join(lines),
            "tips": "" if picked else "点按钮，或直接回字说别的想法",
            "sys_full_json_obj": _buttons(buttons)}


def confirm_data(label: str, what: str, cmd: str, num: int, result: str = "") -> dict:
    """危险操作等你点头的卡片：允许 / 不允许；点过了显示结果、按钮收起。"""
    md = f"**{what}**  \n要执行：`{_short(cmd, 120)}`"
    if result:
        md += f"  \n\n**{result}**"
    buttons = [] if result else [{"text": "允许", "color": "blue", "id": f"allow:{num}", "request": True},
                                 {"text": "不允许", "color": "gray", "id": f"deny:{num}", "request": True}]
    return {"title": f"等你确认 · {label}", "markdown": md,
            "tips": "" if result else "20 分钟不回就当不允许", "sys_full_json_obj": _buttons(buttons)}


def reply_data(answer: str, label: str, forwarded: bool = False) -> dict:
    """远窗直接回答的卡片：附“交给 #N”按钮，判断错了一点就把原话转给那个对话。"""
    tips = f"已转给 {label}" if forwarded else "远窗直接回的（Haiku），没占用对话。这句其实是说给对话的？点下面"
    buttons = [] if forwarded else [{"text": f"交给 {_short(label, 14)}", "color": "blue", "id": "fwd", "request": True}]
    return {"title": "远窗回复", "markdown": answer, "tips": tips, "sys_full_json_obj": _buttons(buttons)}


_OUR_ID = re.compile(r"^(stop(?::\d+)?|fwd|pick:[A-D]|allow:\d+|deny:\d+)$")


def _strings(x):
    """把回调里所有字符串都摊开（里面套着的 JSON 字符串也拆开）。"""
    if isinstance(x, str):
        t = x.strip()
        if t[:1] in "{[":
            try:
                yield from _strings(json.loads(t))
                return
            except json.JSONDecodeError:
                pass
        yield t
    elif isinstance(x, dict):
        for k, v in x.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _strings(v)


def action_of(data: dict | str) -> str | None:
    """按钮回调里找出点的是哪个按钮。钉钉把模板自己的节点名（single_button_node_…）放在 actionIds 里，
    我们设的按钮 id 在别处，所以把整个回调摊开找我们认得的 id；找不到返回 None。"""
    for t in _strings(data):
        if _OUR_ID.match(t):
            return t
    return None
