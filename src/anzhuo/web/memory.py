"""当前账号的个人记忆管理。历史整理只接受已登记的本人对话编号。"""
from __future__ import annotations

import asyncio
import json

from aiohttp import web


def _reply(data, status=200):
    return web.json_response(data, status=status, headers={"Cache-Control": "private, no-store"})


class MemoryMixin:
    async def _api_memory(self, request: web.Request) -> web.Response:
        owner = request["owner"]
        store = self.bridge.memory
        if request.method == "GET":
            items = await asyncio.to_thread(store.list_items, owner)
            profile = await asyncio.to_thread(getattr(store, "get_profile", lambda o: ""), owner)
            list_sugs = getattr(store, "list_suggestions", None)
            suggestions = await asyncio.to_thread(list_sugs, owner) if list_sugs else []
            stats_fn = getattr(store, "stats", None)
            stats = await asyncio.to_thread(stats_fn, owner) if stats_fn else {}
            sessions = sorted((s for s in self.bridge.registry.sessions.values() if s.owner == owner),
                              key=lambda s: (s.updated, s.num), reverse=True)
            return _reply({"ok": True, "enabled": store.enabled(owner), "profile": profile, "items": items,
                           "suggestions": suggestions, "stats": stats,
                           "sessions": [{"num": s.num, "name": s.name} for s in sessions]})

        # 远窗可同时从反向代理与局域网直接打开；两种情况下都只接受同站浏览器。
        origin = request.headers.get("Origin")
        if origin and origin not in (self.base, str(request.url.origin())):
            raise web.HTTPForbidden()
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        try:
            raw = bytearray()
            async for chunk in request.content.iter_chunked(4096):
                raw.extend(chunk)
                if len(raw) > 8192:
                    raise web.HTTPRequestEntityTooLarge(max_size=8192, actual_size=len(raw))
            data = json.loads(raw)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return _reply({"ok": False, "error": "参数格式不正确"}, 400)
        if not isinstance(data, dict):
            return _reply({"ok": False, "error": "参数格式不正确"}, 400)

        action = data.get("action")
        if action == "toggle" and set(data) == {"action", "enabled"} and isinstance(data["enabled"], bool):
            await asyncio.to_thread(store.set_enabled, owner, data["enabled"])
            return _reply({"ok": True})
        if action == "profile" and set(data) == {"action", "text"} and isinstance(data["text"], str):
            setter = getattr(store, "set_profile", None)
            if not setter:
                return _reply({"ok": False, "error": "当前记忆存储不支持个人偏好卡"}, 400)
            try:
                saved = await asyncio.to_thread(setter, owner, data["text"])
            except ValueError as error:
                return _reply({"ok": False, "error": str(error)}, 400)
            return _reply({"ok": True, "profile": saved})
        if action == "import" and set(data) == {"action", "num"} and _positive_id(data["num"]):
            if not self.bridge.registry.mine(data["num"], owner):
                return _reply({"ok": False, "error": "找不到这个对话"}, 404)
            if not store.enabled(owner):
                return _reply({"ok": False, "error": "请先开启个人记忆"}, 409)
            try:
                count = await self.bridge.import_memories(owner, data["num"])
            except ValueError as error:
                return _reply({"ok": False, "error": str(error)}, 400)
            return _reply({"ok": True, "count": count})
        if action == "evolve" and set(data) == {"action"}:
            if not store.enabled(owner):
                return _reply({"ok": False, "error": "请先开启个人记忆"}, 409)
            evolver = getattr(self.bridge, "evolve_memories", None)
            if not evolver:
                return _reply({"ok": False, "error": "当前记忆服务暂不支持整理建议"}, 400)
            added = await evolver(owner, force=True)
            return _reply({"ok": True, "added": added})
        if action in ("accept_suggestion", "dismiss_suggestion") and set(data) == {"action", "id"} and _positive_id(data.get("id")):
            if action == "accept_suggestion":
                acceptor = getattr(store, "accept_suggestion", None)
                if not acceptor:
                    return _reply({"ok": False, "error": "当前记忆存储不支持建议确认"}, 400)
                try:
                    res = await asyncio.to_thread(acceptor, owner, data["id"])
                except ValueError as error:
                    return _reply({"ok": False, "error": str(error)}, 400)
                if not res:
                    return _reply({"ok": False, "error": "找不到这条待确认建议"}, 404)
                return _reply({"ok": True, "profile": res["profile"], "suggestion": res["suggestion"]})
            dismisser = getattr(store, "dismiss_suggestion", None)
            if not dismisser:
                return _reply({"ok": False, "error": "当前记忆存储不支持建议确认"}, 400)
            changed = await asyncio.to_thread(dismisser, owner, data["id"])
            return _reply({"ok": True}) if changed else _reply({"ok": False, "error": "找不到这条待确认建议"}, 404)
        if action in ("edit", "forget") and _positive_id(data.get("id")):
            if action == "edit" and set(data) == {"action", "id", "text"} and isinstance(data["text"], str):
                text = data["text"].strip()
                if not 1 <= len(text) <= 600:
                    return _reply({"ok": False, "error": "记忆内容需为 1 至 600 字"}, 400)
                try:
                    changed = await asyncio.to_thread(store.edit, owner, data["id"], text)
                except ValueError as error:
                    return _reply({"ok": False, "error": str(error)}, 400)
            elif action == "forget" and set(data) == {"action", "id"}:
                changed = await asyncio.to_thread(store.forget, owner, data["id"])
            else:
                return _reply({"ok": False, "error": "参数格式不正确"}, 400)
            return _reply({"ok": True}) if changed else _reply({"ok": False, "error": "找不到这条记忆"}, 404)
        return _reply({"ok": False, "error": "参数格式不正确"}, 400)


def _positive_id(value):
    return type(value) is int and 0 < value < 2**63
