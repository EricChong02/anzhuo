"""个人记忆在真人对话、引擎提示、后台语义提炼和半自动进化之间的边界。"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
from pathlib import Path

from . import memory_distill, thread
from .memory_language import eligible, sanitize_for_distill
from .relay import GO, RELAY

log = logging.getLogger(__name__)
PREFIX = "【远窗个人记忆参考】\n"
_PAST_QUERY = re.compile(r"还记得|记不记得|你记得|你对我.*了解|我们.{0,8}(以前|上次|当时|聊过)|what do you (remember|know) about me", re.I)
_FORGET = re.compile(r"^(?:请(?:你)?|帮我)?(?:从(?:你的)?(?:个人|长期)?记忆(?:中|里)?(?:删掉|删除|移除)|忘(?:记|掉)|别再记(?:住)?|以后别再提)\s*[:：]?\s*(.{1,240}?)\s*[。！!]*$", re.I)
_BY_ID = re.compile(r"(?:第|编号|记忆|这条记忆|个人记忆|#|＃|\s)*(\d{1,12})(?:号|条|这条)?(?:记忆)?")
_FAIL = (sqlite3.Error, OSError)


def _project(session):
    return str(Path(session.cwd).expanduser().resolve()) if session.cwd else ""


def _strip_attachment_tail(text: str) -> str:
    return (text or "").split("\n\n（附件已存到")[0].strip()


class MemoryTurns:
    def __init__(self, bridge):
        self.bridge = bridge
        self.store = bridge.memory
        self._bg_tasks: set[asyncio.Task] = set()
        # 测试可注入异步 LLM 回调，默认生产环境走 helpers.luna_text
        self.ask_override = None

    def human(self, s, text, inc, images):
        # 直接调用 Runner 的定时/委派/额度续跑不会拥有这个标记。
        # 带图片或文件时，只要用户附了本人文字说明，同样允许检索记忆与后台提炼（不会记录附件本身）。
        clean = _strip_attachment_tail(text)
        return (inc.via in ("web", "dingtalk") and not s.ext
                and not inc.quoted_text and clean not in ("", "（见图）", RELAY, GO, "/compact")
                and not getattr(inc, "model_override", "") and 0 < len(clean) <= 4000
                and "（下面是引用的内容" not in (text or ""))

    def _allowed_engine(self, session):
        engine = session.engine or "claude"
        if self.bridge.cfg.deepseek_block and (session.model == "gpt-6-luna" or engine in ("deepseek", "gpt-6-luna")):
            return False
        return engine in ("claude", "codex", "gemini", "gpt-6-luna") or engine in self.bridge.cfg.memory_extra_engines

    def _luna_allowed(self, dirs: list[str] = ()) -> bool:
        if self.ask_override is not None:
            return True
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        from .engines import LUNA
        return not LUNA.refuses(self.bridge.cfg, [Path(d) for d in dirs if d])

    def _forget_request(self, s, query):
        match = _FORGET.fullmatch(query.strip())
        if not match:
            return None
        target = match[1].strip("‘’“”\"'。 ")
        if by_id := _BY_ID.fullmatch(target):
            item_ids = [int(by_id[1])]
        else:
            if len(target) < 2 or target in ("这个", "这段", "这件事", "这条", "它", "那条", "刚才说的"):
                return "尚未删除。请从「个人记忆」选择具体条目，或指定记忆编号。"
            scope = _project(s)
            items = self.store.list_items(s.owner)
            item_ids = [item["id"] for item in items if item["project"] in ("", scope) and target in item["text"]]
        if len(item_ids) == 1 and self.store.forget(s.owner, item_ids[0]):
            return f"远窗已移除个人记忆 #{item_ids[0]}，原会话仍可查看。"
        return "没有唯一匹配，尚未删除。请从「个人记忆」选择条目或指定记忆编号。"

    def _semantic_picker(self, s):
        """全库场景隔离语义精排：由轻模型从全库混合候选（最多 40 条）中挑出真正相关的 0-4 条。"""
        if not self._luna_allowed([s.cwd, *s.add_dirs]):
            return None
        ask = self.ask_override

        def pick(query: str, cands: list[dict]) -> list[int]:
            return asyncio.run(memory_distill.semantic_rerank(query, cands, ask=ask, timeout=6.0))

        return pick

    def _reference(self, s, inputs):
        if not inputs or not self.store.enabled(s.owner):
            return ""
        cleaned = [_strip_attachment_tail(v) for v in inputs if isinstance(v, str)]
        cleaned = [v for v in cleaned if v]
        if not cleaned:
            return ""
        notices = [notice for value in cleaned if (notice := self._forget_request(s, value))]
        if notices:
            return PREFIX + "\n".join(notices)
        if not self._allowed_engine(s):
            return ""
        query = " ".join(cleaned)
        context = self.store.context(s.owner, _project(s), query, s.num, semantic=self._semantic_picker(s))
        if not context and _PAST_QUERY.search(query):
            context = "本次查找没有找到可引用的旧对话。若当前对话也没有线索，直接说明并询问一个细节。"
        return PREFIX + context if context else ""

    async def controls_native(self, owner):
        try:
            return await asyncio.to_thread(self.store.controls_native, owner)
        except _FAIL:
            return True  # 数据库故障时也不向另一套记忆写入。

    async def enabled(self, s):
        if s.ext or not self._allowed_engine(s):
            return False
        try:
            return await asyncio.to_thread(self.store.enabled, s.owner)
        except _FAIL:
            return False

    async def lookup(self, s, query):
        """模型只有查阅权；管理及遗忘只由本人消息或已登录界面发起。支持全库混合与语义深查。"""
        if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 320
                or _FORGET.fullmatch(query.strip()) or s.ext or not self._allowed_engine(s)):
            return ""
        try:
            return await asyncio.to_thread(
                self.store.context, s.owner, _project(s), query, s.num,
                explicit=True, semantic=self._semantic_picker(s),
            )
        except _FAIL:
            return ""

    async def reference(self, s, inputs):
        try:
            return await asyncio.to_thread(self._reference, s, tuple(inputs))
        except _FAIL:
            log.warning("个人记忆暂不可读，对话继续", exc_info=False)
            return ""

    def _capture(self, s, stem, stamp, inputs, answer):
        added = 0
        for index, value in enumerate(inputs):
            if not isinstance(value, str):
                continue
            clean = _strip_attachment_tail(value)
            if clean and not _FORGET.fullmatch(clean):
                # 一轮含插话时，最终回复的所指不确定，保留用户可归因的部分。
                added += self.store.capture(s.owner, _project(s), s.num, f"{stem}/{index+1}", stamp,
                                            clean, answer if len(inputs) == 1 else "")
        return added

    @staticmethod
    def _assistant_summary(turn) -> str:
        bits = []
        if getattr(turn, "changed_files", None):
            names = [Path(p).name for p in turn.changed_files[:6]]
            bits.append("改动文件：" + "、".join(names))
        if getattr(turn, "images", None):
            bits.append(f"生成/处理图片 {len(turn.images)} 张")
        # 若本轮未注入旧记忆，附带简短回复结论；若注入了旧记忆，仅附非常短的动作概要，避免复述旧记忆
        text = (getattr(turn, "original_text", "") or getattr(turn, "final_text", "") or "").strip()
        if text:
            cap = 200 if getattr(turn, "memory_referenced", False) else 340
            bits.append("助手处理结果：" + " ".join(text.split())[:cap])
        return "；".join(bits)

    async def _run_distill(self, s, stem: str, stamp: float, sanitized_inputs: list[str],
                           assistant_summary: str, prev_summary: str) -> int:
        try:
            project = _project(s)
            project_name = Path(project).name if project else ""
            memories, materials = await memory_distill.distill_turn(
                sanitized_inputs,
                assistant_summary,
                previous_context=prev_summary,
                project_name=project_name,
                ask=self.ask_override,
            )
            added = 0
            if memories:
                added = await asyncio.to_thread(
                    self.store.capture_distilled, s.owner, project, s.num, stem, stamp, memories
                )
            for mat in materials:
                await asyncio.to_thread(
                    self.store.add_suggestion, s.owner, "material", mat["domain"],
                    mat["title"], mat["content"], sources=(s.num,),
                )
            return added
        except Exception:  # noqa: BLE001 - 后台提炼失败不影响主对话
            log.debug("后台记忆提炼跳过 #%s", s.num, exc_info=True)
            return 0

    def _spawn_distill(self, s, turn) -> asyncio.Task | None:
        if not self._allowed_engine(s) or not self._luna_allowed([s.cwd, *s.add_dirs]):
            return None
        if not self.store.enabled(s.owner):
            return None
        sanitized = []
        for value in (turn.memory_inputs or ()):
            if not isinstance(value, str):
                continue
            clean = _strip_attachment_tail(value)
            if not clean or _FORGET.fullmatch(clean):
                continue
            safe = sanitize_for_distill(clean)
            if safe:
                sanitized.append(safe)
        if not sanitized:
            return None
        stem = f"{s.num}-{int(turn.started)}"
        summary = self._assistant_summary(turn)
        prev = (getattr(s, "last_summary", "") or "")[:240]
        task = asyncio.create_task(self._run_distill(s, stem, turn.started, sanitized, summary, prev))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def completed(self, s, turn):
        if not turn.memory_inputs or turn.is_error or turn.interrupted:
            return
        try:
            # 1) 同步快速规则摘录（零延迟、保持确定性溯源）
            answer = "" if (turn.injected or turn.memory_referenced or turn.steps or turn.commands or turn.files or turn.images or turn.changed_files) else turn.final_text
            await asyncio.to_thread(self._capture, s, f"{s.num}-{int(turn.started)}", turn.started,
                                    tuple(turn.memory_inputs), answer)
        except _FAIL:
            log.warning("个人记忆未写入，对话仍可查看", exc_info=False)
            return
        # 2) 异步后台语义提炼（不阻塞回复推送；可从改稿/拍板/多行口述/带路径协作中学习）
        try:
            self._spawn_distill(s, turn)
        except RuntimeError:
            pass

    async def evolve(self, owner: str, *, force: bool = False) -> int:
        """定期或手动提纯近期记忆，生成待确认的偏好卡更新建议与素材库收录提醒。"""
        if not self._luna_allowed():
            return 0
        try:
            cand = await asyncio.to_thread(self.store.evolution_candidates, owner, force=force)
        except _FAIL:
            return 0
        if not cand:
            return 0
        suggestions = await memory_distill.synthesize_evolution(
            cand["profile"], cand["items"], cand["existing"], ask=self.ask_override
        )
        added = 0
        for sug in suggestions:
            try:
                sid = await asyncio.to_thread(
                    self.store.add_suggestion,
                    owner,
                    sug["kind"],
                    sug["domain"],
                    sug["title"],
                    sug["content"],
                    patch=sug.get("patch", ""),
                    sources=sug.get("sources", ()),
                )
                if sid:
                    added += 1
            except _FAIL:
                continue
        try:
            await asyncio.to_thread(self.store.mark_evolved, owner, cand["max_item_id"])
        except _FAIL:
            pass
        return added

    async def import_session(self, owner, num):
        s = self.bridge.registry.mine(num, owner)
        if not s or s.ext:
            raise ValueError("这个对话不可整理。")
        if not self.store.enabled(owner):
            raise ValueError("请先开启个人记忆。")
        return await asyncio.to_thread(self._import, s)

    def _import(self, s):
        added = 0
        first_remote = None
        for path in self.bridge.web._turn_paths(s.num):
            # 分叉的继承记录只由原对话导入，保证同一来源可永久撤回。
            if not path.stem.startswith(f"{s.num}-"):
                continue
            record = self.bridge.web._turn(path.stem)
            if not record:
                continue
            stamp = record.get("started")
            if not isinstance(stamp, (int, float)) or stamp <= 0:
                continue
            first_remote = min(first_remote, stamp) if first_remote else stamp
            if (record.get("id") != path.stem or record.get("error") or record.get("interrupted")
                    or record.get("schedule_id") or record.get("via") not in (None, "web", "dingtalk")):
                continue
            inputs = record.get("memory_inputs")
            if inputs is None:  # 用户主动指定的旧版远窗轮次
                asked = record.get("said") or ""
                if asked in (GO, RELAY, "/compact") or not eligible(asked):
                    continue
                inputs = [asked]
            if not isinstance(inputs, list):
                continue
            worked = (record.get("injected") or record.get("memory_referenced") or record.get("commands") or record.get("changed_files") or record.get("images") or record.get("files")
                      or any(it.get("kind") == "do" for it in record.get("timeline", []) if isinstance(it, dict)))
            answer = "" if worked else record.get("original_text") or record.get("final_text") or ""
            added += self._capture(s, path.stem, stamp, inputs, answer)
        # 接入远窗前的桌面原话没有 turns 文件。按交接时间补齐前段，避免同一轮生成两个来源。
        if s.from_desktop and s.claude_id and not s.fork_from:
            times = {}
            rows = thread.history(thread.full_messages(s.claude_id, s.cwd, times), limit=None, times=times)
            for i, row in enumerate(rows):
                if row.get("who") != "you" or not row.get("uuid") or not row.get("ts") or row.get("imgs"):
                    continue
                if first_remote is not None and row["ts"] >= first_remote:
                    continue
                following = rows[i+1] if i+1 < len(rows) else {}
                answer = following.get("text", "") if following.get("who") == "claude" and not following.get("steps") else ""
                added += self._capture(s, row["uuid"], row["ts"], [row["text"]], answer)
        return added
