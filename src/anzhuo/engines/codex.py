"""GPT 引擎：ChatGPT 自带的 Codex（常驻连接 app-server，见 anzhuo/codex.py）。
事件翻成和 Claude 一样的步骤、说明、回复；中途插话用 turn/steer；跑命令要批准时走 policy；每轮前后记文件快照（回退用）。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import codex as codex_conn
from .. import memory_tool
from ..helpers import LUNA_MODEL
from ..cards import step_label
from ..checkpoints import Checkpoints
from ..report import brief
from . import policy
from .base import COMPACT, Engine, check_folders, codex_instructions, handoff, role, sync_timeline_handoff

if TYPE_CHECKING:
    from ..report import Turn
    from ..sessions import Job, Runner, Session

log = logging.getLogger(__name__)

COMMAND_APPROVALS = ("item/commandExecution/requestApproval", "execCommandApproval")


async def approve_command(runner: "Runner", s: "Session", turn: "Turn", method: str, prm: dict, stopped: bool = False) -> dict:
    """Codex 跑命令前来问：危险的交给 policy 问人，其余直接放行（只能写这个文件夹，本来就出不去）。
    没带命令的（往已开的终端里写输入之类）照旧放行。stopped：原任务已停，一律不批。对话的命令批准和生图委派共用。"""
    cmd = prm.get("command") or ""
    cmd = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
    ok = not stopped and await policy.approve(runner, s, turn, policy.EXECUTE, cmd) is not False
    if method == "execCommandApproval":
        return {"decision": "approved" if ok else "denied"}
    return {"decision": "accept" if ok else "decline"}


class CodexEngine(Engine):
    DEFAULT_MODEL = "gpt-6.2-sol"
    name, label, tool, key = "codex", "GPT", "Codex", "gpt"
    pick_model = "own"   # 型号用 Codex 自己报的（model/list）；新对话未指定时用 DEFAULT_MODEL
    can_steer = can_rewind = can_fork = has_quota = has_tools = stop_hook = True

    def available(self) -> bool:
        return codex_conn.codex_bin() is not None

    def models(self) -> tuple[list[str], str]:
        return [m for m in codex_conn.MODELS_SEEN if "luna" not in m.lower()], self.DEFAULT_MODEL

    def limits(self, runner: "Runner") -> dict:
        return runner.limits_gpt

    async def refresh_quota(self, runner: "Runner", force: bool = False) -> None:
        await (runner.refresh_gpt_usage(force=True) if force else runner.refresh_gpt_usage())

    async def halt(self, conn: Any) -> None:
        try:
            await conn.interrupt()
        except Exception:  # noqa: BLE001 - 停不下来就直接关掉
            await conn.close()

    def steer(self, runner, s, turn, job):
        # 只在连接还开着时插（turn/steer）；没连上就排到下一轮
        return self._steer(runner, s, job) if s.num in runner.live else None

    async def _steer(self, runner: "Runner", s: "Session", job: "Job") -> None:
        try:
            turn = runner.turns.get(s.num)
            if job.personal and runner.prepare_memory:
                job.memory_reference = await runner.prepare_memory(s, [job.text])
            await runner.live[s.num].steer(job.for_engine(), job.images)
            if job.personal and turn and turn is runner.turns.get(s.num):
                turn.memory_inputs.append(job.text)
                turn.memory_referenced |= bool(job.memory_reference)
            job.finished = True
        except Exception:  # noqa: BLE001 - 这一轮刚好结束、插不进去：排到下一轮
            log.warning("插话给 Codex #%s 失败，排到下一轮", s.num, exc_info=True)
            runner.requeue(s.num, job)

    async def run(self, runner: "Runner", s: "Session", job: "Job", turn: "Turn") -> None:
        """开或接着会话 → 开一轮 → 把事件翻成和 Claude 一样的步骤、说明、回复；正在写的回复边写边给网页。
        只能写对话所在的文件夹（workspace-write，可联网）。"""
        if not s.model or "luna" in s.model.lower():
            s.model = self.DEFAULT_MODEL
        protected = tuple(n for n in (getattr(runner.cfg, "deepseek_block", []) or []) if n) if s.model == LUNA_MODEL else ()
        if protected and (hit := LunaEngine().refuses(runner.cfg, [s.cwd, *s.add_dirs, *job.images])):
            raise ValueError(f"工作目录或附件位于“{hit}”，无法交给 GPT-6 Luna")
        await check_folders(s)
        delegated = job.delegation_result is not None
        if delegated and turn.interrupted:
            return
        checkpoints = None if delegated else Checkpoints(runner.registry.path.parent / "checkpoints")
        if checkpoints and job.text != COMPACT:
            try:
                turn.checkpoint_before = await asyncio.to_thread(checkpoints.capture, [s.cwd, *s.add_dirs])
            except OSError:
                log.warning("#%s 文件快照未建立", s.num)
        effort = s.effort or runner.default_effort or "medium"
        texts: list[str] = []
        finals: list[str] = []
        started_cmds: set[str] = set()

        def on_event(method: str, prm: dict) -> None:
            turn.last_at = time.time()
            item = prm.get("item") or {}
            kind = item.get("type")
            if method == "item/agentMessage/delta":
                turn.partial += str(prm.get("delta") or "")
            elif method == "item/started" and kind == "commandExecution":
                cmd = str(item.get("command") or "")
                cmd = re.sub(r"^/bin/(?:zsh|bash) -lc ", "", cmd).strip("'\"")
                started_cmds.add(item.get("id") or cmd)
                label = "跑命令：" + brief(cmd, 18)
                turn.steps.append(label)
                turn.commands.append(cmd[:200])
                turn.timeline.append({"t": time.time(), "kind": "do", "text": label, "detail": cmd[:3000]})
            elif method == "item/completed" and kind == "agentMessage" and (item.get("text") or "").strip():
                turn.partial = ""
                texts.append(item["text"].strip())
                if item.get('phase') == 'final_answer':
                    finals.append(item['text'])
                turn.timeline.append({"t": time.time(), "kind": "say", "text": item["text"],
                                      **({'phase': item['phase']} if item.get('phase') else {})})
            elif method == "item/completed" and kind == "reasoning":
                summ = item.get("summary") or []
                text = "\n".join(x if isinstance(x, str) else str(x.get("text", "")) for x in summ).strip()
                if text:
                    turn.timeline.append({"t": time.time(), "kind": "think", "text": text[:4000]})
            elif method == "item/completed" and kind == "fileChange":
                for ch in item.get("changes") or []:
                    fp = ch.get("path") if isinstance(ch, dict) else None
                    if fp:
                        turn.changed_files.append(fp)
                        label = f"改 {Path(fp).name}"
                        turn.steps.append(label)
                        turn.timeline.append({"t": time.time(), "kind": "do", "text": label, "detail": fp})
            elif method == "item/completed" and kind == "webSearch":
                q = str(item.get("query") or "")
                label = "上网查：" + brief(q, 18)
                turn.steps.append(label)
                turn.timeline.append({"t": time.time(), "kind": "do", "text": label, "detail": q})
            elif method == "turn/plan/updated":   # Codex 自己列的步骤清单
                st = {"completed": "done", "inProgress": "doing", "in_progress": "doing"}
                turn.plan = [{"text": str(x.get("step", ""))[:60], "status": st.get(x.get("status"), "pending")} for x in (prm.get("plan") or [])[:20]]
            elif method == "thread/tokenUsage/updated":
                u = prm.get("tokenUsage") or {}
                if total := (u.get("total") or {}).get("totalTokens"):
                    tot = u["total"]
                    turn.usage = {"codex": {"input": int(tot.get("inputTokens") or 0), "cached": int(tot.get("cachedInputTokens") or 0),
                                            "output": int(tot.get("outputTokens") or 0), "total": int(total)}}
                win, last = u.get("modelContextWindow"), (u.get("last") or {}).get("totalTokens")
                if win and last:
                    turn.context_pct = s.context_pct = min(100.0, 100.0 * last / win)
                    s.context_tokens = int(last)
            elif method == "account/rateLimits/updated":
                if got := codex_conn.limits_from(prm.get("rateLimits") or {}):
                    runner.limits_gpt = got
            elif method == "error":
                msg = str((prm.get("error") or {}).get("message") or prm.get("message") or "")
                if msg and not prm.get("willRetry"):
                    turn.error = msg[:300]

        async def on_request(method: str, prm: dict) -> dict | None:
            if method == "item/tool/call" and prm.get('tool') == memory_tool.NAME:
                # app-server 也会把子线程的请求交给同一个连接。动态工具还可能从早先的轮次继承。
                if (not recall or not conn.thread_id or prm.get('threadId') != conn.thread_id
                        or not conn.turn_id or prm.get('turnId') != conn.turn_id):
                    return {'success': False, 'contentItems': [{'type': 'inputText', 'text': '当前对话不能查阅个人记忆。'}]}
            if protected and any(n in json.dumps(prm, ensure_ascii=False) for n in protected):
                if method == "item/tool/call":
                    return {"success": False, "contentItems": [{"type": "inputText", "text": "目录访问受限"}]}
                return {"decision": "denied" if method in ("execCommandApproval", "applyPatchApproval") else "decline"}
            if delegated or protected:
                if method in ("execCommandApproval", "applyPatchApproval"):
                    return {"decision": "denied"}
                if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                    return {"decision": "decline"}
                if delegated:
                    return None
            if method in COMMAND_APPROVALS:
                if turbo:
                    return {"decision": "approved" if method == "execCommandApproval" else "accept"}
                return await approve_command(runner, s, turn, method, prm)
            if method == "item/fileChange/requestApproval":
                return {"decision": "accept"}
            if method == "applyPatchApproval":
                return {"decision": "approved"}
            if method == "item/tool/call" and (h := handlers.get(str(prm.get("tool") or ""))):   # 远窗给它的工具
                args = prm.get("arguments") if isinstance(prm.get("arguments"), dict) else {}
                if label := step_label(f"mcp__anzhuo__{prm.get('tool')}", args):
                    turn.steps.append(label)
                    turn.timeline.append({"t": time.time(), "kind": "do", "text": label, "detail": json.dumps(args, ensure_ascii=False)[:500]})
                res = await h(args)
                text = "".join(str(c.get("text") or "") for c in res.get("content") or [])
                return {"contentItems": [{"type": "inputText", "text": text}], "success": not res.get("isError")}
            return None

        # 特殊角色的工具和约定：Codex 用 dynamicTools 交给它（只在新开会话时能带上）
        rl = dict(role(runner, s))
        recall = None if rl or protected else memory_tool.recall_tool(runner, s, turn, job)
        from ..collaboration import tools as collaboration_tools, RULES as collaboration_rules
        if delegated:
            from ..code_delegate import RULES
            rl["tools"], rl["append"] = [], RULES
        else:
            rl["tools"] = [*(rl.get("tools") or []), *collaboration_tools(runner, s, turn)]
            if recall:
                rl["tools"].append(recall)
            rl["append"] = rl.get("append", "") + collaboration_rules
        handlers = {t.name: t.handler for t in rl.get("tools") or []}
        specs = [{"type": "function", "name": t.name, "description": t.description, "inputSchema": t.input_schema}
                 for t in rl.get("tools") or []]
        turbo = bool(getattr(getattr(runner, "cfg", None), "turbo_mode", False)) and not delegated and not protected and not getattr(s, "root", "")
        options = {"tools": specs} if specs else {}
        if protected:
            options["blocked_prefixes"] = protected
        if delegated:
            options["delegated"] = True
        if turbo:
            options["turbo"] = True
        conn = codex_conn.CodexConn(s.cwd, on_event, on_request, home=codex_conn.home_for(s), **options)
        conn.manage_native_memory = job.manage_native_memory
        runner.live[s.num] = conn
        turn.model = "GPT（Codex）"
        turn.timeline.append({"t": time.time(), "kind": "you", "text": (job.text or "（见图）"),
                              **({"imgs": [str(p) for p in job.images]} if job.images else {})})   # 记下图在哪，网页上才能把你发的图再显示出来
        try:
            await conn.start()
            if s.rewind_at:
                if not s.codex_id or not s.codex_cut_turn:
                    raise codex_conn.CodexError("找不到回退位置，原对话未改动")
                new_id = await conn.fork_thread(s.codex_id, s.codex_cut_turn)
                s.codex_id = new_id
                s.rewind_at = s.rewind_note = s.codex_cut_turn = ""
                s.forking = False
                s.codex_pending_hidden = []
                s.codex_file_undo = ""
                s.context_pct = s.context_tokens = None
                runner.registry.save()
            else:
                if not s.codex_id:
                    s.codex_isolated = True
                s.codex_id = await conn.open_thread(s.codex_id, codex_instructions(runner.language, "" if delegated else runner.extra_instructions) + "\n" + rl.get("append", ""),
                                                    s.model or None)
            turn.model = f"GPT（{conn.model}）" if conn.model else turn.model
            if job.text == COMPACT:   # 压缩上下文
                before = s.context_pct
                await conn.compact()
                await asyncio.wait_for(conn.done.wait(), 600)
                conn.turn_status = conn.turn_status or "completed"
                turn.final_text = "压缩好了。"
                if before is not None:
                    s.context_pct = turn.context_pct = s.context_tokens = None   # 压完的用量等下一轮再报
            else:
                if delegated and turn.interrupted:
                    return
                text = job.for_engine()
                if s.luna_handoff_pending:
                    from .. import relay
                    records = []
                    for path in sorted((runner.registry.path.parent / "turns").glob(f"{s.num}-*.json"))[-6:]:
                        try:
                            records.append(json.loads(path.read_text()))
                        except (ValueError, OSError):
                            continue
                    context = relay.handoff(s, records) + "\n" + s.last_summary
                    text = "历史对话参考资料：\n" + context + "\n\n用户这次说：\n" + text
                turn.codex_turn_id = await conn.start_turn(text, job.images, effort, s.model or None)
                if delegated and turn.interrupted:
                    await conn.interrupt()
                await conn.done.wait()
                # Codex 没有 Stop 钩子：做完再看一眼（unfinished），该汇报没汇报就接着补一轮；回复仍用补之前那段
                if conn.turn_status == "completed" and not turn.interrupted and (why := self.unfinished(runner, s, turn, False)):
                    kept = list(texts)
                    kept_finals = list(finals)
                    conn.done.clear()
                    conn.turn_status = ""
                    turn.codex_turn_id = await conn.start_turn(why, [], effort, s.model or None)
                    await conn.done.wait()
                    if kept:
                        texts[:] = kept
                        finals[:] = kept_finals
        except codex_conn.CodexError as e:
            turn.is_error = True
            turn.error = str(e)[:300]
        finally:
            turn.accepting = False
            runner.live.pop(s.num, None)
            await conn.close()
            if checkpoints and turn.checkpoint_before:
                try:
                    turn.checkpoint_after = await asyncio.to_thread(checkpoints.capture, [s.cwd, *s.add_dirs])
                except OSError:
                    log.warning("#%s 文件结束快照未建立", s.num)
        if conn.turn_status == "failed" and not turn.interrupted:
            turn.is_error = True
            turn.error = (conn.turn_error or turn.error or "Codex 这一轮失败了")[:300]
        elif not conn.turn_status and not turn.is_error and not turn.interrupted:
            turn.is_error = True
            turn.error = ("Codex 中途退出了：" + conn.stderr_tail())[:300]
        if s.luna_handoff_pending and job.text != COMPACT and conn.turn_status == 'completed' and not turn.interrupted and not turn.is_error:
            s.luna_handoff_pending = False
        turn.partial = ""
        raw_final = ""
        if job.text != COMPACT:
            raw_final = '\n\n'.join(finals) if finals else (texts[-1] if texts else "")
            turn.final_text = raw_final
        turn.final_text, imgs, files = handoff(turn.final_text, s.cwd)
        if raw_final:
            sync_timeline_handoff(turn.timeline, raw_final, turn.final_text)
        turn.images += imgs
        turn.files += files
        turn.effort = effort


class LunaEngine(CodexEngine):
    """固定型号的 Codex 入口，与其它 GPT 型号共用登录和额度。"""
    key, label = LUNA_MODEL, "GPT-6 Luna"
    has_quota = False  # 这是固定型号的入口，实际对话统一由 CODEX 查询同一份额度

    def models(self):
        return [self.key], self.key

    def refuses(self, cfg, paths):
        prefixes = getattr(cfg, "deepseek_block", []) or []
        return next((name for path in paths for part in Path(path).expanduser().resolve().parts
                     for name in prefixes if name and part.startswith(name)), "")
