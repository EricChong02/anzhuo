"""对话记录：读 Claude / Codex 的历史、接力链、搜索、英文译中文、你发过的图。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import re
import time
from pathlib import Path

from aiohttp import web

from .. import engines, thread, translate
from ..cleanup import attachment_expired
from ..sessions import COMPACT
from ..cards import parse_decision, suggested_reply
from ..engines.base import same_reply, strip_handoff
from ..engines.claude import NOISE
from ..folders import display
from ..report import EFFORT_CN, live_agents
from ..relay import RELAY, display_items, relay_hint
from .common import _said_has, display_model, model_options, work_progress

ZH_CACHE_MAX = 10000   # 翻译缓存最多留多少条（约 6MB），淘汰最久没用到的
ZH_SAVE_GAP = 10       # 翻译缓存落盘的最短间隔（秒）

log = logging.getLogger(__name__)


def _main_reply(entry: dict) -> bool:
    return entry.get("kind") == "say" and not entry.get("sub") and not entry.get("filler")


def _progress_item(entry: dict, before: list[dict]) -> dict | None:
    text = strip_handoff(entry["text"])
    if not text:
        return None
    return {"who": "progress", "text": text, "ts": entry.get("t") or 0, "before": before}


def _process_entry(entry: dict, limit: int | None = None) -> dict:
    return {"k": entry["kind"], "text": str(entry.get("text", ""))[:limit],
            **({"detail": entry["detail"]} if entry.get("detail") else {}),
            **({"sub": entry["sub"]} if entry.get("sub") else {}),
            **({"status": entry["status"]} if entry.get("status") else {})}


def _insert_live_replies(items: list[dict], timeline: list[dict]) -> tuple[list[dict], list[dict]]:
    messages, process = [], []
    for entry in timeline:
        if _main_reply(entry):
            if item := _progress_item(entry, process):
                messages.append(item)
                process = []
        elif entry.get("kind") in ("think", "say", "do"):
            process.append(_process_entry(entry))
    replies = iter(messages)
    reply = next(replies, None)
    ordered = []
    for item in items:
        if item.get("who") == "you":
            while reply and 0 < reply["ts"] < (item.get("ts") or 0):
                ordered.append(reply)
                reply = next(replies, None)
        ordered.append(item)
    if reply:
        ordered.append(reply)
        ordered.extend(replies)
    return ordered, process


class ThreadsMixin:
    def _records(self, num: int) -> list[dict]:
        out = []
        for p in self._turn_paths(num):
            try:
                r = json.loads(p.read_text())
                fs = [{"name": f.name, "size": f.stat().st_size, "url": f"{self.web_prefix}/dl/{r['id']}/{i}"}
                      for i, f in self._attachments(r, "files").items()]
                out.append({"id": r["id"], "title": r.get("title", ""), "request": r.get("request", ""), "started": r.get("started"), "ended": r.get("ended"), "links": self.links_of(r), "files": fs,
                            "checkpoint_before": r.get("checkpoint_before", ""), "checkpoint_after": r.get("checkpoint_after", ""), "codex_turn_id": r.get("codex_turn_id", ""), "model": r.get("model", ""), "effort": r.get("effort", ""), "nfiles": len(r.get("changed_files") or []), "ncmds": len(r.get("commands") or []),
                            "images": [f"{self.px}/t/{r['id']}/img/{i}" for i in self._attachments(r, "images")],
                            "final_text": r.get("final_text", ""), "original_text": r.get("original_text", ""), "translated": r.get("translated", "")})
            except (OSError, json.JSONDecodeError, KeyError):
                continue
        return out

    def turn_records(self, num: int) -> list[dict]:
        """这个对话每轮的原始记录（旧的在前）：额度用完接力时，远窗按它拼交接材料。"""
        return [r for p in self._turn_paths(num) if (r := self._turn(p.stem))]

    def _codex_history(self, num: int, *, full: bool = False) -> list[dict]:
        """Codex 对话的一来一回：Codex 的记录格式不一样，直接用远窗自己记的每轮（你说的话 + 过程 + 最后的回复）。"""
        items: list[dict] = []
        for p in self._turn_paths(num):
            try:
                r = json.loads(p.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            tl = r.get("timeline") or []
            # 旧服务曾把接力首句截到 3000 字，原话另存于 said；恢复显示和待发比对。
            tl = [dict(e) for e in tl]
            first_you = next((e for e in tl if e.get("kind") == "you"), None)
            if (first_you and first_you.get("text", "").startswith("（这是接力的新对话")
                    and "用户这次说：\n\n" not in first_you["text"] and r.get("said")):
                first_you["text"] = r["said"]
            dialogue, before, proc = self._codex_dialogue(tl, r.get("original_text") or r.get("final_text") or "", p.stem)
            if first_you is None and r.get("request"):
                items.append({"who": "you", "text": r["request"]})
            items.extend(dialogue)
            items.append({"who": "claude", "end": r["id"], "ts": r.get("ended") or r.get("started"), "text": r.get("final_text") or r.get("error") or "（没有回复）",
                          "steps": sum(1 for e in proc if e["k"] == "do"), "process": proc,
                          "before": before})
        lt = getattr(self.bridge.runner, "last", {}).get(num) if self.bridge else None
        session = self.bridge.registry.get(num) if self.bridge and hasattr(self.bridge, "registry") else None
        if lt and f"{num}-{int(lt.started)}" not in getattr(session, "codex_hidden", []) and not any(p.stem == f"{num}-{int(lt.started)}" for p in self.turns_dir.glob(f"{num}-*.json")):
            # 刚做完、记录还没写好时，先用这一轮显示回复和进度说明。
            dialogue, before, proc = self._codex_dialogue(lt.timeline, lt.original_text or lt.final_text)
            items.extend(dialogue)
            items.append({"who": "claude", "text": lt.final_text or lt.error or "（没有回复）",
                          "ts": lt.ended, "elapsed": max(0, lt.ended - lt.started) if lt.ended >= lt.started else None,
                          "steps": sum(1 for e in proc if e["k"] == "do"), "process": proc,
                          "before": before})
        return items if full else items[-300:]

    def _codex_dialogue(self, timeline: list[dict], final: str, record: str = "") -> tuple[list[dict], list[dict], list[dict]]:
        dialogue, before, process = [], [], []
        final_seen = False
        image_index = 0
        for e in timeline:
            kind = e.get("kind")
            if kind == "you":
                text, paths = e["text"], e.get("imgs") or []
                refs = [f"{record}/{i}" for i, path in enumerate(paths, image_index)
                        if record and not self._inbox_expired(Path(path))]
                if record and paths and text == "（见图）":
                    text = "" if refs else "（图片已过期）"
                if text or refs:
                    dialogue.append({"who": "you", "text": text, **({"imgs": refs} if refs else {}),
                                     **({"ts": e["t"]} if e.get("t") else {})})
                image_index += len(paths)
            elif _main_reply(e):
                if e.get("phase") != "final_answer":
                    if item := _progress_item(e, process[-80:]):
                        dialogue.append(item)
                        process = []
                elif not final_seen:
                    final_seen = True
                    if any(item["who"] == "progress" for item in dialogue):
                        before, process = process[-80:], []
            elif kind in ("think", "say", "do"):
                process.append(_process_entry(e, 1500))
        if dialogue and dialogue[-1]["who"] == "progress" and same_reply(dialogue[-1]["text"], final):
            last = dialogue.pop()
            if any(item["who"] == "progress" for item in dialogue):
                before = last["before"]
            else:
                process = last["before"] + process
        return dialogue, before, process[-80:]

    def _search_key(self, s) -> str:
        """同时跟踪归档修改、分叉继承与回退隐藏。"""
        files = self._turn_paths(s.num)
        if s.claude_id and (path := thread.transcript_path(s.claude_id)):
            files.append(path)
        h = hashlib.sha256(f"v4:{s.owner}:{s.engine}:{s.claude_id}:{s.cwd}:{s.rewind_at}".encode())
        for path in files:
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            h.update(f"{path.name}:{st.st_mtime_ns}:{st.st_size}\n".encode())
        if engines.get(s.engine).history == "records":
            last = getattr(self.bridge.runner, "last", {}).get(s.num)
            if last and not any(p.stem == f"{s.num}-{int(last.started)}" for p in files):
                h.update(str(last.ended).encode())
        return h.hexdigest()

    def _read_history(self, s, *, full: bool = False) -> list[dict]:
        if engines.get(s.engine).history == "records":
            items = self._codex_history(s.num, full=full)
        elif s.claude_id:
            times: dict = {}
            msgs = thread.full_messages(s.claude_id, s.cwd, times)
            items = thread.history(msgs, limit=None if full else 300, times=times)
        else:
            return []
        items = thread.attach_records(items, self._records(s.num))
        return display_items(items)

    @staticmethod
    def _search_token(ordinal: int, text: str) -> str:
        return f"{ordinal}-{hashlib.sha256(text.encode()).hexdigest()[:16]}"

    def reindex(self, s, known: dict[int, str] | None = None) -> tuple[str | None, bool]:
        """返回可查询的索引版本及本次是否重建。"""
        index = self.search_index
        try:
            key = self._search_key(s)
            if known is not None and known.get(s.num) == key:
                return key, False
            with index.lock:
                key = self._search_key(s)
                if index.key(s.num) == key:
                    return key, False
                items = self._read_history(s, full=True)
                if s.rewind_at:
                    cut = next((i for i, it in enumerate(items) if it.get("end") == s.rewind_at), None)
                    if cut is not None:
                        items = items[:cut + 1]
                if self._search_key(s) == key:
                    index.put(s.num, key, items)
                    return key, True
        except Exception:  # noqa: BLE001 - 索引出错不影响别的功能
            log.debug("更新搜索索引失败", exc_info=True)
        return None, False

    def reindex_all(self) -> None:
        """启动时补一遍：只重抽记录变过的对话，已删的清掉。"""
        sessions = list(self.bridge.registry.sessions.values())
        self.search_index.drop_except({s.num for s in sessions})
        known = self.search_index.keys()
        n = sum(self.reindex(s, known)[1] for s in sessions)
        log.info("搜索索引已更新 %d / %d 个对话", n, len(sessions))

    def reindex_later(self, s) -> None:
        """一轮做完后在后台更新这个对话的索引。"""
        try:
            asyncio.get_running_loop().run_in_executor(None, self.reindex, s)
        except RuntimeError:
            pass

    async def _api_search(self, request: web.Request) -> web.Response:
        q = request.query.get("q", "").strip()
        page_arg = request.query.get("page", "1")
        if not re.fullmatch(r"[1-9][0-9]{0,8}", page_arg):
            raise web.HTTPBadRequest()
        page = int(page_arg)
        owner = request.get("owner", "admin")
        project = request.query.get("project")
        sessions = sorted((s for s in self.bridge.registry.sessions.values()
                           if s.owner == owner and (not project or s.task_group == project)),
                          key=lambda s: (-s.updated, -s.num))
        return web.json_response(await asyncio.to_thread(self._search, q, page, sessions))

    def _search(self, q: str, page: int, sessions) -> dict:
        ql = q.lower()
        out: dict[str, list] = {"title": [], "said": [], "deleted": []}
        counts = dict.fromkeys(out, 0)
        size = 30
        start = (page - 1) * size

        def on_page(category):
            counts[category] += 1
            return start < counts[category] <= start + size

        if q:
            known = self.search_index.keys()
            keys = {}
            for s in sessions:
                key, _ = self.reindex(s, known)
                if key:
                    keys[s.num] = key
            rows = {s.num: {"num": s.num, "name": s.name, "updated": s.updated, "hidden": s.hidden,
                            "hidden_at": s.hidden_at, "engine": s.engine} for s in sessions}
            for row in rows.values():
                if ql in row["name"].lower():
                    category = "deleted" if row["hidden"] else "title"
                    if on_page(category):
                        out[category].append(row)
            for num, ordinal, who, text in self.search_index.matches(q, keys):
                row = rows[num]
                category = "deleted" if row["hidden"] else "said"
                if on_page(category):
                    i = text.lower().find(ql)
                    lo, hi = max(0, i - 48), i + len(q) + 72
                    snippet = ("…" if lo else "") + text[lo:hi] + ("…" if hi < len(text) else "")
                    out[category].append({**row, "who": who, "snippet": snippet.replace("\n", " "),
                                          "target": self._search_token(ordinal, text)})
        return {"q": q, **out, "counts": counts, "more": any(n > start + size for n in counts.values())}

    def _relay_chain(self, session):
        chain, seen = [], set()
        while session and session.num not in seen:
            chain.append(session)
            seen.add(session.num)
            parent = self.bridge.registry.get(session.relay_from) if session.relay_from else None
            if not parent or parent.owner != session.owner:
                break
            session = parent
        return list(reversed(chain))

    def _relay_latest(self, session):
        seen = set()
        while session and session.relay_to and session.num not in seen:
            seen.add(session.num)
            child = self.bridge.registry.get(session.relay_to)
            if not child or child.owner != session.owner or child.num in seen:
                break
            session = child
        return session

    async def _saved_items(self, s, *, full: bool = False):
        num = s.num
        key = (await asyncio.to_thread(self._search_key, s), s.updated, full, int(time.time() // 3600))
        cached = self._threads.get(num)
        if cached and cached[0] == key:
            return [dict(it) for it in cached[1]]
        try:
            items = await asyncio.to_thread(self._read_history, s, full=full)
        except Exception:  # noqa: BLE001 - 读不到记录就只显示进行中的
            log.debug("读对话记录失败", exc_info=True)
            return []
        self._threads[num] = (key, items)
        return [dict(it) for it in items]

    async def _history_for_view(self, s, source, target):
        items = await self._saved_items(s, full=s.num == source)
        if s.num != source:
            return items
        ordinal = int(target.split("-", 1)[0])
        if (ordinal < len(items) and self._search_token(ordinal, items[ordinal]["text"]) == target):
            items[ordinal]["search_hit"] = True
            return items[min(max(0, ordinal - 20), max(0, len(items) - 300)):]
        return items[-300:]

    async def _api_thread(self, request: web.Request) -> web.Response:
        b = self.bridge
        num = int(request.match_info["num"])
        s = b.registry.get(num)
        if not s:
            raise web.HTTPNotFound()
        latest = self._relay_latest(s)
        if latest.num != num:
            return web.json_response({"num": num, "redirect": latest.num})
        chain = self._relay_chain(s)
        source_arg = request.query.get("source", "")
        target = request.query.get("target", "")
        source = int(source_arg) if re.fullmatch(r"[0-9]{1,12}", source_arg) and re.fullmatch(r"[0-9]{1,12}-[a-f0-9]{16}", target) else None
        items = await self._history_for_view(s, source, target)
        turn = b.runner.turns.get(num)
        if turn and engines.get(s.engine).history != "records":
            # Claude 会边写边落盘。在当前轮结束前，由实时消息负责展示这部分正文。
            items = [it for it in items if not (
                it["who"] == "claude" and not it.get("tid") and (it.get("ts") or 0) >= turn.started
            )]
        # 先把还没进历史的消息接在后面，等历史读到原话再移除临时气泡。
        # 带图的话在记录里是“[图片]\n原话”，比对时去掉图片占位、只看原话开头
        # 排队的几条可能以空行合并；收到时间精确到毫秒，同一句重发时只认本次发出后的记录。
        said = [(re.sub(r"^\[(?:\d+ 张)?图片\]\s*", "", it["text"].strip()), it.get("ts") or 0.0) for it in items if it["who"] == "you"]
        out = b.outgoing.get(num, [])
        if not b.runner.busy(num):
            out.clear()  # 中断或撤回后，没有进历史的临时气泡也已结束。
        out[:] = [o for o in out if not any((not ts or ts >= int(o["t"] * 1000) / 1000) and _said_has(x, o["text"]) for x, ts in said)]
        if s.rewind_at:   # 点过“回到这里”：那条之后的先收起来，下一句从那里接着；还没说下一句前能撤销
            cut = next((i for i, it in enumerate(items) if it.get("end") == s.rewind_at), None)
            if cut is not None:
                items = items[:cut + 1] + [{"who": "note", "rewind": True, "fork": s.forking, "text": s.rewind_note or "已回到这里"}]
        items += [{"who": "you", "text": o["text"], "pending": True, "ts": o["t"], "age": int(time.time() - o["t"])} for o in out]
        history = []
        for index, previous in enumerate(chain[:-1]):
            history += [{**it, "source_num": previous.num, "historical": True}
                        for it in await self._history_for_view(previous, source, target)]
            following = chain[index + 1]
            history.append({"who": "note", "text": "已接力 · 查看交接摘要", "handoff": following.relay_note})
        items = history + items
        previous_turn = getattr(b.runner, "last", {}).get(num)
        if not turn and previous_turn and previous_turn.request == RELAY and (previous_turn.is_error or previous_turn.interrupted):
            items.append({"who": "note", "text": "接力未完成，仍在原对话，可重试。"})
        if not turn and s.updated > s.seen:   # 打开了、看到最新一轮了，就不算没看
            s.seen = time.time()
            b.registry.save()
        live = None
        if turn and turn.request != RELAY:
            from ..agent_models import refresh as refresh_agent_models
            await asyncio.to_thread(refresh_agent_models, s, turn)
            items, proc = _insert_live_replies(items, turn.timeline)
            raw_th = getattr(turn, "partial_thought", "") or ""
            th_wait = bool(raw_th) and translate.needs_translation(raw_th)
            live = {"request": turn.request, "minutes": int((time.time() - turn.started) // 60),
                    "elapsed": int(time.time() - turn.started), "idle": int(time.time() - (turn.last_at or turn.started)),
                    "total": len(turn.steps), "steps": turn.steps[-8:], "injected": turn.injected, "process": proc,
                    "thought": "" if th_wait else raw_th, "thought_wait": th_wait,
                    "confirm": {"what": turn.confirm["what"], "cmd": turn.confirm["cmd"]} if turn.confirm else None,
                    "compact": b.runner.compacting(num) == "running",
                    "plan": turn.plan, "progress": work_progress(turn.plan, len(turn.steps)),
                    "agents": live_agents(turn)}
        # 最新的可见回复先占用翻译名额，翻译只作用于返回给网页的副本。
        for it in reversed(items):
            if it.get("search_hit"):
                continue
            if it["who"] == "progress":
                it.update(self._zh_proc(it))
            elif it["who"] == "claude":
                it["text"] = self._zh_or_later(it["text"])
                if it.get("updates"):
                    it["updates"] = [self._zh_proc(update) for update in it["updates"]]
        for it in reversed(items):
            if it.get("before"):
                it["before"] = self._zh_steps(it["before"])
            updates = it.get("updates") or []
            if updates:
                it["update_steps"] = [self._zh_steps(update["before"]) for update in updates]
                it["updates"] = ["翻译中…" if update.get("wait") else update["text"] for update in updates]
        for it in [i for i in items if i["who"] == "claude"][-2:]:
            if it.get("process"):
                it["process"] = self._zh_steps(it["process"])
        if live:
            live["process"] = self._zh_steps(live["process"])
        # 后台助手做完时它会再答一句空话（No response requested.），那句不算；跳过它找真正问你的那条
        last = next((it["text"] for it in reversed(items) if it["who"] == "claude" and not it.get("historical") and not NOISE.match(it["text"] or "")), "")
        if not last and not any(it["who"] == "you" and not it.get("historical") for it in items):
            last = s.relay_pending.get("text", "")
        d = parse_decision(last, loose=True) if s.awaiting and not turn else None
        decision = {"question": d.question, "options": d.options, "recommend": d.recommend, "reason": d.reason} if d else None
        recs = self._records(num)
        mid = (turn.model if turn and turn.model else "") or (recs[-1].get("model") if recs else "") or s.model or ""
        pick = s.model or mid
        # 选择器展示接下来要用的型号；历史轮次仍保留那轮的实际型号。
        eng = engines.get(s.engine)
        eff = s.effort or eng.default_effort or b.runner.default_effort
        selected = (s.model or mid) if eng.pick_model else mid   # 不选型号的（GPT）显示实际用的那个
        if eng.key == "gemini":
            selected = s.model or eng.models()[1]
        if not eng.pick_model and display_model(selected) in ("", "GPT"):
            selected = dict(model_options()).get(eng.key, selected or eng.label)
        for item in items:
            if item.get("model"):
                item["model_label"] = display_model(item["model"])
                item["effort_label"] = EFFORT_CN.get(item.get("effort"), "")
        relay_busy = bool(turn) or b.runner.busy(num)
        relaying = num in b.relays.writing
        recommendation = relay_hint(relaying)
        ctx_warn, auto_compact_tokens = 70, 0
        if eng.key == "gemini":
            tok_limit = max(0, int(getattr(b.cfg, "gemini_auto_compact_tokens", 300_000) or 0))
            pct_limit = max(0, int(getattr(b.cfg, "gemini_auto_compact_pct", 65) or 0))
            auto_compact_tokens = tok_limit
            win = (s.context_tokens / (s.context_pct / 100.0)) if (s.context_tokens and s.context_pct and s.context_pct > 0) else 1_048_576.0
            cands = []
            if tok_limit > 0:
                cands.append(100.0 * tok_limit / win)
            if pct_limit > 0:
                cands.append(float(pct_limit))
            if cands:
                ctx_warn = max(1, round(min(cands) * 0.8))
        usage = {"model": display_model(selected) if selected else "默认模型", "effort": EFFORT_CN.get(eff, eff or "默认"),
                 "mkey": eng.key if eng.pick_model != "menu" else next((k for k in ("opus", "sonnet", "haiku", "fable") if k in pick.lower()), ""),
                 "ekey": eff or "", "has_quota": eng.has_quota,
                 "emodel": (s.model or eng.models()[1]) if eng.name in (engines.CODEX.name, "gemini") else "",
                 "context": round(s.context_pct) if s.context_pct is not None else None,
                 "context_warn": ctx_warn, "auto_compact_tokens": auto_compact_tokens,
                 "tokens": s.context_tokens, "relay": recommendation,
                 "compacting": b.runner.compacting(num), "busy": b.runner.busy(num)}
        queue = ["压缩上下文" if j.text == COMPACT else (t[:80] or "（图片）") for j in b.runner.queued(num) for t in (j.parts or [j.text])]
        limit = {"until": s.limit_until, "at": time.strftime("%H:%M", time.localtime(s.limit_until)), "auto": s.auto_resume} \
            if s.limit_until > time.time() and not turn else None
        five = None
        can_relay_src = bool(s.claude_id or s.codex_id or s.acp_id)
        targets = b.relays.targets(s) if can_relay_src and not s.relay_to and not relaying else []
        return web.json_response({"num": num, "name": chain[0].name, "cwd": display(Path(s.cwd)), "items": items,
                                  "live": live, "queue": queue, "awaiting": "" if turn else s.awaiting,
                                  "awaiting_kind": "" if turn else s.awaiting_kind, "decision": decision, "usage": usage,
                                  "suggested_reply": suggested_reply(last) if not relay_busy and not d and items
                                  and items[-1]["who"] == "claude" and not items[-1].get("historical") else "",
                                  "limit": limit, "engine": s.engine, "readonly": s.engine == "claude", "ext": self._ext_data("thread_extra", s), "relay_to": s.relay_to or None,
                                  "can_relay": can_relay_src and not s.relay_to and not relay_busy and not relaying,
                                  "relay_targets": targets,
                                  "five_hour": {"pct": round(five[0] * 100), "reset": five[1] or ""} if five else None})

    def _zh_or_later(self, text: str) -> str:
        """英文的先原样给，后台译好存起来，下次刷新就是中文。"""
        if not translate.needs_translation(text):
            return text
        key = hashlib.sha1(text.encode()).hexdigest()
        if key in self._zh:
            if not translate.is_service_error(self._zh[key]):
                self._zh[key] = self._zh.pop(key)   # 用到就挪到最新，淘汰的是最久没用的
                return self._zh[key]
            self._zh.pop(key, None)
        if key not in self._zh_busy and key not in self._zh_failed and len(self._zh_busy) < 6:
            self._zh_busy.add(key)
            asyncio.create_task(self._translate(key, text))
        return text

    def _zh_steps(self, entries: list[dict]) -> list[dict]:
        return [self._zh_proc(e) if e["k"] in ("think", "say") else e for e in entries]

    def _zh_proc(self, e: dict) -> dict:
        """工作过程里的一条思考 / 说明：正在译的先不给英文（网页显示“翻译中…”），译好一次出中文，读着不会突然换字。"""
        text = self._zh_or_later(e["text"])
        if text == e["text"] and hashlib.sha1(text.encode()).hexdigest() in self._zh_busy:
            return dict(e, text="", wait=True)
        return dict(e, text=text)

    def _zh_save_later(self) -> None:
        """缓存文件较大，不每译一条就整份重写：最多每 ZH_SAVE_GAP 秒落盘一次。"""
        if self._zh_save_pending:
            return
        self._zh_save_pending = True

        def save() -> None:
            self._zh_save_pending = False
            try:
                self._zh_path.write_text(json.dumps(self._zh, ensure_ascii=False))
            except OSError:
                log.warning('翻译缓存写入失败')
        asyncio.get_running_loop().call_later(ZH_SAVE_GAP, save)

    async def _translate(self, key: str, text: str) -> None:
        """后台翻译使用 GPT Luna；失败照常显示原文，不影响正文。"""
        try:
            if done := await translate.to_chinese(text, purpose='translate_web'):
                self._zh[key] = done[0]
            else:
                self._zh_failed.add(key)
            while len(self._zh) > ZH_CACHE_MAX:
                self._zh.pop(next(iter(self._zh)))
            self._zh_save_later()
        except Exception as exc:
            self._zh_failed.add(key)
            log.warning('网页翻译失败，保留原文：%s', type(exc).__name__)
        finally:
            self._zh_busy.discard(key)
            self._zh_revision += 1

    def _inbox_expired(self, path: Path) -> bool:
        inbox = self.turns_dir.parent / "inbox"
        if not path.is_relative_to(inbox):
            return False
        try:
            return attachment_expired(path.stat().st_mtime)
        except OSError:
            return True

    def _record_image(self, num: int, ref: str) -> tuple[bytes, str] | None:
        """记录在远窗这边的对话（GPT、Kimi）里你发过的图：ref = 那一轮的编号/第几张；只认收件目录里的文件。"""
        stem, _, k = ref.partition("/")
        if not stem.startswith(f"{num}-") or not k.isdigit():
            return None
        try:
            r = json.loads((self.turns_dir / f"{stem}.json").read_text())
        except (OSError, json.JSONDecodeError):
            return None
        paths = [p for e in r.get("timeline") or [] if e.get("kind") == "you" for p in e.get("imgs") or []]
        if int(k) >= len(paths):
            return None
        f, inbox = Path(paths[int(k)]).resolve(), (self.turns_dir.parent / "inbox").resolve()
        if not f.is_relative_to(inbox) or self._inbox_expired(f):
            return None
        try:
            return f.read_bytes(), mimetypes.guess_type(f.name)[0] or "image/png"
        except OSError:
            return None

    async def _api_uimg(self, request: web.Request) -> web.Response:
        """对话里你发过的图。"""
        s = self.bridge.registry.get(int(request.match_info["num"]))
        ref = f"{request.match_info['uuid']}/{request.match_info['k']}"
        if not s or not (s.claude_id or engines.get(s.engine).history == "records"):
            raise web.HTTPNotFound()
        if engines.get(s.engine).history == "records":   # GPT、Kimi：图是远窗收件时存下的文件，路径记在那一轮里
            got = await asyncio.to_thread(self._record_image, s.num, ref)
        else:
            got = await asyncio.to_thread(thread.user_image, s.claude_id, s.cwd, ref)
        if not got:
            raise web.HTTPNotFound()
        return web.Response(body=got[0], content_type=got[1], headers={"Cache-Control": "private, no-cache"})
