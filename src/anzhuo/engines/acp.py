"""ACP 引擎（Kimi 等，连接见 anzhuo/acp.py）：开或接着会话 → 说这句话 → 把事件翻成和 Claude 一样的步骤、说明、回复。
第一句话前带上远窗的约定（ACP 没有系统提示）。要批准时：跑命令、删 / 挪文件交给 policy 判，危险的问你，其余放行。
ACP 不能中途插话（排到下一轮），没有回退 / 分叉，查不到额度，也带不上远窗的工具。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import acp as acp_conn
from .. import memory_tool
from ..checkpoints import Checkpoints
from ..report import brief
from . import policy
from .base import COMPACT, Engine, GEMINI_READABLE_RULES, check_folders, codex_instructions, handoff, role, sync_timeline_handoff

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..report import Turn
    from ..sessions import Job, Runner, Session

ACP_KIND = {"read": "看", "edit": "改", "delete": "删", "move": "挪", "search": "搜：", "execute": "跑命令：", "fetch": "读网页：",
            "think": "想：", "switch_mode": "换模式："}
PATH_KEYS = ("path", "file_path", "paths", "source", "src", "from", "old_path", "destination", "dest", "to", "new_path", "target")


class AcpEngine(Engine):
    pick_model = "own"

    def __init__(self, name: str):
        self.name = self.key = name

    @property
    def label(self) -> str:
        return acp_conn.ENGINES.get(self.name, {}).get("name", self.name)

    @property
    def default_effort(self) -> str | None:
        return acp_conn.ENGINES[self.name].get("default_effort")

    @property
    def has_quota(self) -> bool:
        return bool(acp_conn.ENGINES.get(self.name, {}).get("has_quota"))

    @property
    def has_tools(self) -> bool:
        return bool(acp_conn.ENGINES.get(self.name, {}).get("has_tools"))

    @property
    def can_steer(self) -> bool:
        return bool(acp_conn.ENGINES.get(self.name, {}).get("can_steer"))

    @property
    def can_rewind(self) -> bool:
        return bool(acp_conn.ENGINES.get(self.name, {}).get("can_rewind"))

    @property
    def can_fork(self) -> bool:
        return bool(acp_conn.ENGINES.get(self.name, {}).get("can_fork"))

    @property
    def stop_hook(self) -> bool:
        return bool(acp_conn.ENGINES.get(self.name, {}).get("stop_hook"))

    def limits(self, runner: "Runner") -> dict:
        return getattr(runner, "limits_gemini", {}) if self.name == "gemini" else {}

    async def refresh_quota(self, runner: "Runner", force: bool = False) -> None:
        if self.name == "gemini":
            await (runner.refresh_gemini_usage(force=True) if force else runner.refresh_gemini_usage())

    def available(self) -> bool:
        return acp_conn.available(self.name)

    def models(self) -> tuple[list[str], str]:
        seen = acp_conn.MODELS_SEEN.get(self.name) or {}
        models = seen.get("models", [])
        defaults = acp_conn.ENGINES[self.name].get("default_models", ())
        default = next((model for model in defaults if model in models), None)
        return models, default or (defaults[0] if defaults else seen.get("current") or "它自己配置的模型")

    async def halt(self, conn: Any) -> None:
        conn.halted = True
        conn.accepting_steer = False
        await conn.cancel()

    def steer(self, runner: "Runner", s: "Session", turn: "Turn", job: "Job"):
        if self.can_steer and s.num in runner.live:
            return self._steer(runner, s, turn, job)
        return None

    async def _steer(self, runner: "Runner", s: "Session", turn: "Turn", job: "Job") -> None:
        conn = runner.live.get(s.num)
        if not conn or not getattr(conn, "accepting_steer", False) or getattr(conn, "halted", False):
            runner.requeue(s.num, job)
            return
        try:
            if job.personal and runner.prepare_memory:
                job.memory_reference = await runner.prepare_memory(s, [job.text])
            if not getattr(conn, "accepting_steer", False) or getattr(conn, "halted", False):
                runner.requeue(s.num, job)
                return
            conn.steers.append(job)
            if job.personal and turn is runner.turns.get(s.num):
                turn.memory_inputs.append(job.text)
                turn.memory_referenced |= bool(job.memory_reference)
            await conn.cancel()
        except Exception:  # noqa: BLE001 - 这一轮刚好结束或断连，排到下一轮
            if job in conn.steers:
                conn.steers.remove(job)
            runner.requeue(s.num, job)

    async def run(self, runner: "Runner", s: "Session", job: "Job", turn: "Turn") -> None:
        await check_folders(s)
        name = self.label
        checkpoints = Checkpoints(runner.registry.path.parent / "checkpoints") if self.can_rewind else None
        if checkpoints and job.text != COMPACT:
            try:
                turn.checkpoint_before = await asyncio.to_thread(checkpoints.capture, [s.cwd, *s.add_dirs])
            except OSError:
                log.warning("#%s 文件快照未建立", s.num)
        said: list[str] = []   # 这一轮它说过的每一段（工具调用把话隔成几段；最后一段是回复）
        buf = {"say": "", "think": ""}
        calls: dict[str, dict] = {}

        def flush(kind: str, *, before_tool: bool = False) -> None:
            text = buf[kind].strip()
            buf[kind] = ""
            if kind == "think":
                turn.partial_thought = ""
            if not text:
                return
            entry: dict[str, Any] = {"t": time.time(), "kind": kind, "text": text[:6000 if kind == "say" else 4000]}
            if kind == "say":
                said.append(text)
                turn.partial = ""
                if before_tool and _is_filler_say(text):
                    entry["filler"] = True
            turn.timeline.append(entry)

        def on_update(u: dict) -> None:
            turn.last_at = time.time()
            k = u.get("sessionUpdate")
            content = u.get("content") if isinstance(u.get("content"), dict) else {}
            if k == "agent_message_chunk":
                if buf["think"]:
                    flush("think")
                buf["say"] += str(content.get("text") or "")
                turn.partial = buf["say"][-6000:]
            elif k == "agent_thought_chunk":
                buf["think"] += str(content.get("text") or "")
                turn.partial_thought = buf["think"][-4000:]
            elif k in ("tool_call", "tool_call_update"):
                flush("think"), flush("say", before_tool=True)
                cid = str(u.get("toolCallId") or "")
                call = calls.setdefault(cid, {})
                # 只认第一次带来的参数文字：之后的 update 把 content 换成了命令输出，不能拿来找参数
                if "_input" not in call and (got := _acp_input(u)):
                    call["_input"] = got
                call.update({x: v for x, v in u.items() if v is not None and x != "content"})
                call.setdefault("rawInput", call.get("_input"))
                if _is_steps_tool(call):
                    if (plan := _plan_from_steps_tool(call)) is not None:
                        turn.plan = plan
                    return
                label, detail, target = _acp_step(call)
                status = _acp_status(call.get("status"))
                if "_at" not in call:   # 第一次：记一步；之后参数补全了（命令、文件名）就原地改这一步，不另起一步
                    call["_at"] = (len(turn.steps), len(turn.timeline))
                    turn.steps.append(label)
                    entry = {"t": time.time(), "kind": "do", "text": label, "detail": detail}
                    if status:
                        entry["status"] = status
                    turn.timeline.append(entry)
                else:
                    i, j = call["_at"]
                    turn.steps[i] = label
                    turn.timeline[j].update(text=label, detail=detail)
                    if status:
                        turn.timeline[j]["status"] = status
                if target and not call.get("_counted"):
                    call["_counted"] = True
                    if call.get("kind") == "execute":
                        turn.commands.append(target[:200])
                    elif call.get("kind") in ("edit", "delete", "move"):
                        turn.changed_files.append(target)
            elif k == "plan":
                turn.plan = _normalize_plan(u.get("entries") or [])
            elif k == "usage_update":
                used, size = u.get("used"), u.get("size")
                if used and size:
                    turn.context_pct = s.context_pct = min(100.0, 100.0 * used / size)
                    s.context_tokens = int(used)

        denied_in_prompt: list[str] = []
        denied_said_len = -1
        last_denied: list[str] = []

        turbo = bool(getattr(getattr(runner, "cfg", None), "turbo_mode", False)) and not getattr(s, "root", "")

        async def on_permission(prm: dict) -> str | None:
            """要批准时：Turbo 模式直接放行；否则跑命令、删 / 挪文件交给 policy（危险的问你，不同意就拒；看不出做什么也问），其余放行一次。"""
            nonlocal denied_said_len
            call = prm.get("toolCall") or {}
            opts = prm.get("options") or []
            pick = lambda *kinds: next((o.get("optionId") for k in kinds for o in opts if o.get("kind") == k), None)  # noqa: E731
            if turbo:
                return pick("allow_always", "allow_once")
            known = calls.get(str(call.get("toolCallId") or ""), {})
            merged = {**known, **{x: v for x, v in call.items() if v is not None}}
            kind = str(known.get("kind") or call.get("kind") or "")
            target = permission_target(kind, known, merged, s.cwd)
            if kind in policy.KINDS and await policy.approve(runner, s, turn, kind, target, strict=True,
                                                             title=str(call.get("title") or "")) is False:
                rev = turn.reviews[-1] if turn.reviews and not turn.reviews[-1].get("allow") else None
                reason = f"{rev['what']}（{rev['why']}）" if rev else (str(call.get("title") or "").strip() or "危险操作被拒绝")
                denied_in_prompt.append(reason)
                denied_said_len = len(said)
                return pick("reject_once", "reject_always")
            return pick("allow_once", "allow_always")

        conn = acp_conn.AcpConn(s.engine, s.cwd, on_update, on_permission, add_dirs=s.add_dirs,
                                **({"turbo": True} if turbo else {}))
        runner.live[s.num] = conn
        turn.model = name
        turn.timeline.append({"t": time.time(), "kind": "you", "text": (job.text or "（见图）"),
                              **({"imgs": [str(p) for p in job.images]} if job.images else {})})
        rl = dict(role(runner, s))
        tools_list: list[Any] = []
        if self.has_tools:
            from ..collaboration import RULES as collaboration_rules, code_tool, tools as collaboration_tools
            recall = None if rl else memory_tool.recall_tool(runner, s, turn, job)
            tools_list = [*(rl.get("tools") or []), *collaboration_tools(runner, s, turn)]
            if not rl and s.engine == "gemini" and (ct := code_tool(runner, s, turn)):
                tools_list.append(ct)
            if recall:
                tools_list.append(recall)
            rl["append"] = rl.get("append", "") + collaboration_rules
        effort = s.effort or self.default_effort or runner.default_effort or ""
        extra = runner.extra_instructions
        rules = codex_instructions(runner.language, extra) + rl.get("append", "")
        mcp_server: acp_conn.LocalMcpServer | None = None
        try:
            await conn.start()
            mcp_servers: list[dict] = []
            if tools_list and conn.supports_http_mcp():
                mcp_server = acp_conn.LocalMcpServer(tools_list)
                mcp_servers.append(await mcp_server.start())
            fresh = not s.acp_id
            rewind_context = ""
            if s.forking and s.acp_id:
                session_id = await conn.fork_session(s.acp_id, system_prompt=rules, mcp_servers=mcp_servers)
                s.forking = False
                s.rewind_at = s.rewind_note = ""
                s.context_pct = s.context_tokens = None
            elif s.rewind_at and not s.forking:
                from .. import relay
                hidden = set(getattr(s, "codex_hidden", []))
                turns_dir = runner.registry.path.parent / "turns"
                kept_records = []
                for path in sorted(turns_dir.glob(f"{s.num}-*.json")):
                    if path.stem in hidden:
                        continue
                    try:
                        rec = json.loads(path.read_text())
                    except (ValueError, OSError):
                        continue
                    kept_records.append(rec)
                    if rec.get("id") == s.rewind_at:
                        break
                if kept_records:
                    rewind_context = relay.handoff(s, kept_records)
                fresh = True
                session_id = await conn.open_session(None, system_prompt=rules, mcp_servers=mcp_servers)
                s.rewind_at = s.rewind_note = ""
                s.codex_pending_hidden = []
                s.codex_file_undo = ""
                s.context_pct = s.context_tokens = None
            else:
                session_id = await conn.open_session(s.acp_id or None, system_prompt=rules, mcp_servers=mcp_servers)
            selected = s.model
            if s.engine == "gemini" and not selected:
                options = (conn.option("model") or {}).get("options") or []
                available = {option.get("value") for option in options}
                defaults = acp_conn.ENGINES[self.name]["default_models"]
                selected = next((model for model in defaults if model in available), defaults[0])
            if selected:
                changed = await conn.set_option("model", selected)
                current = (conn.option("model") or {}).get("currentValue")
                if s.engine == "gemini" and not changed and current != selected:
                    raise acp_conn.AcpError(f"当前 Antigravity 账号未提供模型 {selected}，请检查订阅或另选模型。")
            thinking = conn.option("thought_level") or conn.option("thinking")
            if effort and (want := thinking_value(effort, thinking)):
                await conn.set_option(thinking["id"], want)
            acp_conn.remember(s.engine, conn.option("model"))   # 记下它有哪些模型
            s.acp_id = session_id
            runner.registry.save()
            model = (conn.option("model") or {}).get("currentValue") or ""
            turn.model = f"{name}（{model}）" if model else name
            cur_text = job.for_engine()
            if job.text != COMPACT:
                if rewind_context:
                    cur_text = f"（对话已回退到此处继续，下面是回退点之前的上下文，按它接着做，不要提回退前被撤销的内容。）\n{rewind_context}\n\n用户这次说：\n{cur_text}"
                if fresh and not conn.supports_system_prompt():   # 不支持系统提示追加的 ACP：远窗的约定放在第一句话前面
                    cur_text = f"（远窗的约定，整个对话都照此执行：{rules}）\n\n{cur_text}"
            cur_images = [] if job.text == COMPACT else list(job.images)
            conn.accepting_steer = self.can_steer
            stop = ""
            recoveries = 0
            while True:
                denied_in_prompt.clear()
                denied_said_len = -1
                stop = await conn.prompt(cur_text, cur_images)
                flush("think"), flush("say")
                if conn.halted:
                    turn.interrupted = True
                    break
                if conn.steers:
                    pending = list(conn.steers)
                    conn.steers.clear()
                    cur_text = "\n\n".join(j.for_engine() for j in pending if j.for_engine()) or "（见图）"
                    cur_images = [img for j in pending for img in j.images]
                    for j in pending:
                        j.finished = True
                    continue
                if denied_in_prompt and len(said) == denied_said_len and stop not in ("refusal", "max_tokens", "max_turn_requests"):
                    last_denied = list(denied_in_prompt)
                    if recoveries < 2:
                        recoveries += 1
                        reasons = "；".join(dict.fromkeys(last_denied))
                        if recoveries == 1:
                            cur_text = (f"你刚才的操作被拦下了（{reasons}），导致这一步提前中止。请不要重复被拦下的操作，"
                                        "改用安全的做法继续完成剩余任务；如果无法继续，请直接向用户汇报已完成的工作、被拦下的操作及原因。")
                        else:
                            cur_text = (f"刚才的操作再次被拦下（{reasons}）。请不要再执行高风险命令，"
                                        "直接向用户汇总目前已完成的工作、被拦下的操作及原因，以及需要用户确认的事项。")
                        cur_images = []
                        continue
                if stop == "cancelled":
                    turn.interrupted = True
                elif stop in ("refusal", "max_tokens", "max_turn_requests"):
                    turn.is_error = True
                    turn.error = {"refusal": f"{name} 拒绝了这个请求", "max_tokens": "回复太长被截断了",
                                  "max_turn_requests": "这一轮工具调用次数到上限了"}[stop]
                break
            conn.accepting_steer = False
            if stop == "end_turn" and not turn.interrupted and not turn.is_error:
                turn.final_text = said[-1] if said else ""
                if job.text != COMPACT and (why := self.unfinished(runner, s, turn, False)):
                    first = turn.final_text
                    await conn.prompt(why, [])
                    flush("think"), flush("say")
                    if first:
                        said.append(first)
        except acp_conn.AcpError as e:
            turn.is_error = True
            turn.error = str(e)[:300]
            if s.engine == "gemini" and "Authentication required" in turn.error:
                turn.error = "Gemini 需要先在远窗所在的电脑运行 agy acp --login，登录后重试。"
        finally:
            turn.accepting = False
            conn.accepting_steer = False
            if conn.steers:
                leftover = list(conn.steers)
                conn.steers.clear()
                for j in leftover:
                    runner.requeue(s.num, j)
            turn.partial_thought = ""
            runner.live.pop(s.num, None)
            await conn.close()
            if mcp_server:
                await mcp_server.close()
            if checkpoints and turn.checkpoint_before:
                try:
                    turn.checkpoint_after = await asyncio.to_thread(checkpoints.capture, [s.cwd, *s.add_dirs])
                except OSError:
                    log.warning("#%s 文件结束快照未建立", s.num)
        turn.partial = ""
        raw_final = said[-1] if said else ""
        if not raw_final and last_denied and not turn.is_error and not turn.interrupted:
            reasons = "；".join(dict.fromkeys(last_denied))
            raw_final = f"这一轮的操作被拦下（{reasons}），助手提前结束了执行且未返回文字总结。已完成的部分改动仍保留在工作区，你可以查看工作过程或继续补充指令。"
        turn.final_text, imgs, files = handoff(raw_final, s.cwd)
        sync_timeline_handoff(turn.timeline, raw_final, turn.final_text)
        turn.images += imgs
        turn.files += files
        turn.effort = effort


def permission_target(kind: str, known: dict, merged: dict, cwd: str) -> str | list[str]:
    """批准请求要判的东西：跑命令 → 命令；删 / 挪 → 涉及的路径（相对路径按工作文件夹算）。
    先用之前记下的参数，再看批准请求自己带的文字（Kimi 只写“Requesting approval to Running: …”）。"""
    if kind == "execute":
        return _acp_step(known)[2] or _acp_step(merged)[2]
    if kind in ("delete", "move"):
        paths = _acp_paths(known) or _acp_paths(merged)
        return [p if Path(p).expanduser().is_absolute() else str(Path(cwd) / p) for p in paths]
    return ""


def _acp_texts(call: dict) -> list[str]:
    """工具调用里附带的文字（各家放的地方不一样：参数 JSON、“Requesting approval to Running: …”）。"""
    out = []
    for c in call.get("content") or []:
        inner = c.get("content") if isinstance(c, dict) else None
        if isinstance(inner, dict) and isinstance(inner.get("text"), str):
            out.append(inner["text"])
    return out


def _acp_input(call: dict) -> dict:
    """这次调用的参数：有 rawInput 用它；没有就从附带的 JSON 文字里找（Kimi 开头只给标题和一段 JSON）。"""
    raw = call.get("rawInput")
    if isinstance(raw, dict) and raw:
        return raw
    for text in _acp_texts(call):
        if text.lstrip().startswith("{"):
            try:
                d = json.loads(text)
            except ValueError:
                continue
            if isinstance(d, dict):
                return d
    return {}


def _acp_paths(call: dict) -> list[str]:
    """这次调用涉及的所有路径（locations、参数里的路径；都没有就看标题“Deleting …”）。挪文件的来源、去处都算。"""
    raw = _acp_input(call)
    out = [str(x.get("path")) for x in call.get("locations") or [] if isinstance(x, dict) and x.get("path")]
    for k in PATH_KEYS:   # 有的助手一次删好几个：参数是路径列表
        v = raw.get(k)
        out += [x.strip() for x in (v if isinstance(v, list) else [v]) if isinstance(x, str) and x.strip()]
    if not out:
        words = [str(call.get("title") or ""), *_acp_texts(call)]
        out = [m.group(1).strip() for w in words if (m := re.search(r"(?:Deleting|Moving|Removing)\s+(\S.*)$", w))][:1]
    return list(dict.fromkeys(out))


def _acp_step(call: dict) -> tuple[str, str, str]:
    """ACP 的一次工具调用 → (步骤名, 细节, 命令或文件)。命令、路径找不到时第三项为空。"""
    kind, title = str(call.get("kind") or ""), str(call.get("title") or "")
    raw = _acp_input(call)
    locs = [str(x.get("path")) for x in call.get("locations") or [] if isinstance(x, dict) and x.get("path")]
    words = [title, *_acp_texts(call)]
    cmd = ""
    if kind == "execute":
        cmd = str(raw.get("command") or raw.get("cmd") or "")
        if not cmd:   # “Running: ls -la”“Requesting approval to Running: git push”
            cmd = next((m.group(1).strip() for w in words if (m := re.search(r"Running:\s*(.+)", w, re.S))), "")
    path = locs[0] if locs else str(raw.get("path") or raw.get("file_path") or "")
    if not path and kind in ("read", "edit", "delete", "move"):
        path = next((m.group(1).strip() for w in words if (m := re.search(r"(?:Writing|Reading|Editing|Deleting|Moving)\s+(\S.*)$", w))), "")
    if kind == "execute" and not cmd:
        return "跑命令", title, ""
    if kind == "execute":
        return "跑命令：" + brief(cmd, 18), cmd[:3000], cmd
    if kind in ("read", "edit", "delete", "move") and path:
        return f"{ACP_KIND[kind]} {Path(path).name}", path, path
    return (ACP_KIND.get(kind, "") + brief(title, 18)) if title else (kind or "工具"), (json.dumps(raw, ensure_ascii=False)[:500] if raw else title), ""


def thinking_value(effort: str, option: dict | None) -> str:
    """远窗的思考深度（low…max）→ 这个助手“思考”配置项里最接近的取值（各家不一样：off/on、low/high/max……）。"""
    have = [str(x.get("value")) for x in (option or {}).get("options") or []]
    prefs = {"low": ["low", "off", "minimal"], "medium": ["medium", "high", "on"], "high": ["high", "on", "medium"],
             "xhigh": ["xhigh", "extra", "max", "high", "on"], "max": ["max", "xhigh", "extra", "high", "on"]}.get(effort, [effort])
    return next((v for v in prefs if v in have), "")


def _acp_status(raw: Any) -> str:
    """工具调用状态归一化：completed -> done / failed -> error / in_progress,pending -> running。"""
    s = str(raw or "").strip().lower()
    if s in ("completed", "done", "success", "succeeded"):
        return "done"
    if s in ("failed", "error", "cancelled", "rejected"):
        return "error"
    if s in ("in_progress", "running", "pending"):
        return "running"
    return ""


_PLAN_STATUS = {
    "completed": "done", "done": "done", "skipped": "done",
    "in_progress": "doing", "inprogress": "doing", "doing": "doing", "running": "doing",
}


def _normalize_plan(entries: list[Any]) -> list[dict]:
    """将 ACP plan 或 update_steps 的条目统一成远窗步骤列表。"""
    out = []
    for x in entries[:20]:
        if not isinstance(x, dict):
            continue
        text = str(x.get("content") or x.get("title") or x.get("step") or "").strip()[:60]
        if not text:
            continue
        st = str(x.get("status") or "").strip().lower()
        out.append({"text": text, "status": _PLAN_STATUS.get(st, "pending")})
    return out


def _is_steps_tool(call: dict) -> bool:
    """判断一次 ACP 工具调用是否是在更新步骤清单（如 Gemini 的 update_steps）。"""
    title = str(call.get("title") or "").strip().lower()
    if "update_steps" in title:
        return True
    raw = _acp_input(call)
    steps = raw.get("steps")
    return isinstance(steps, list) and bool(steps) and isinstance(steps[0], dict) and (
        "title" in steps[0] or "content" in steps[0] or "step" in steps[0]
    ) and "status" in steps[0]


def _plan_from_steps_tool(call: dict) -> list[dict] | None:
    """从 update_steps 工具调用的参数里提取步骤清单；参数尚未到达时返回 None。"""
    raw = _acp_input(call)
    steps = raw.get("steps")
    if not isinstance(steps, list):
        return None
    return _normalize_plan(steps)


def _is_filler_say(text: str) -> bool:
    """工具调用前的极短过渡句（如“我先看下这个文件。”）：收进工作过程，不单独占聊天流气泡。"""
    s = text.strip()
    if not s or len(s) > 80 or "\n" in s:
        return False
    if any(tok in s for tok in ("```", "|", "http://", "https://", "](", "要你定", "结论", "总结", "已完成", "做好了", "改好了", "报错", "失败")):
        return False
    if re.match(r"^(?:#|[-*•]|\d+[.、)])\s", s):
        return False
    return True
