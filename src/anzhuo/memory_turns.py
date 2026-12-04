"""个人记忆在真人对话、引擎提示和用户选定的历史记录之间的边界。"""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from pathlib import Path

from . import thread
from .memory_language import eligible
from .relay import GO, RELAY

log = logging.getLogger(__name__)
PREFIX = "【远窗个人记忆参考】\n"
_PAST_QUERY = re.compile(r"还记得|记不记得|你记得|你对我.*了解|我们.{0,8}(以前|上次|当时|聊过)|what do you (remember|know) about me", re.I)
_FORGET = re.compile(r"^(?:请(?:你)?|帮我)?(?:从(?:你的)?(?:个人|长期)?记忆(?:中|里)?(?:删掉|删除|移除)|忘(?:记|掉)|别再记(?:住)?|以后别再提)\s*[:：]?\s*(.{1,240}?)\s*[。！!]*$", re.I)
_BY_ID = re.compile(r"(?:第|编号|记忆|这条记忆|个人记忆|#|＃|\s)*(\d{1,12})(?:号|条|这条)?(?:记忆)?")
_FAIL = (sqlite3.Error, OSError)


def _project(session):
    return str(Path(session.cwd).expanduser().resolve()) if session.cwd else ""


class MemoryTurns:
    def __init__(self, bridge):
        self.bridge = bridge
        self.store = bridge.memory

    def human(self, s, text, inc, images):
        # 直接调用 Runner 的定时/委派/额度续跑不会拥有这个标记。
        return (inc.via in ("web", "dingtalk") and not s.ext and not images and not inc.files
                and not inc.quoted_text and text not in (RELAY, GO, "/compact")
                and not getattr(inc, "model_override", "") and 0 < len(text.strip()) <= 2000
                and "（附件已存到" not in text and "（下面是引用的内容" not in text)

    def _allowed_engine(self, session):
        engine = session.engine or "claude"
        if self.bridge.cfg.deepseek_block and (session.model == "gpt-6-luna" or engine in ("deepseek", "gpt-6-luna")):
            return False
        return engine in ("claude", "codex", "gpt-6-luna") or engine in self.bridge.cfg.memory_extra_engines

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

    def _reference(self, s, inputs):
        if not inputs or not self.store.enabled(s.owner):
            return ""
        notices = [notice for value in inputs if (notice := self._forget_request(s, value))]
        if notices:
            return PREFIX + "\n".join(notices)
        if not self._allowed_engine(s):
            return ""
        query = " ".join(inputs)
        context = self.store.context(s.owner, _project(s), query, s.num)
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
        """模型只有查阅权；管理及遗忘只由本人消息或已登录界面发起。"""
        if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 320
                or _FORGET.fullmatch(query.strip()) or s.ext or not self._allowed_engine(s)):
            return ""
        try:
            return await asyncio.to_thread(self.store.context, s.owner, _project(s), query, s.num, explicit=True)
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
            if isinstance(value, str) and not _FORGET.fullmatch(value.strip()):
                # 一轮含插话时，最终回复的所指不确定，保留用户可归因的部分。
                added += self.store.capture(s.owner, _project(s), s.num, f"{stem}/{index+1}", stamp,
                                            value, answer if len(inputs) == 1 else "")
        return added

    async def completed(self, s, turn):
        if not turn.memory_inputs or turn.is_error or turn.interrupted:
            return
        try:
            # 有工具、命令或附件的回复包含外部来源；保留合格的用户原话即可。
            answer = "" if (turn.memory_referenced or turn.steps or turn.commands or turn.files or turn.images or turn.changed_files) else turn.final_text
            await asyncio.to_thread(self._capture, s, f"{s.num}-{int(turn.started)}", turn.started,
                                    tuple(turn.memory_inputs), answer)
        except _FAIL:
            log.warning("个人记忆未写入，对话仍可查看", exc_info=False)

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
            worked = (record.get("memory_referenced") or record.get("commands") or record.get("changed_files") or record.get("images") or record.get("files")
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
