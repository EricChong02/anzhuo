"""ACP 引擎：用 Agent Client Protocol（stdio 上一行一条 JSON-RPC）让别家的编程助手干活。

Claude（claude-agent-sdk）和 GPT（Codex app-server）照旧走各自的连接；新加的助手都走这里。
Kimi 和 Gemini 走这里；要加别的，在 ENGINES 里登记启动命令。
ACP 没有“干活中途插话”，中途说的话排到下一轮；也没有回退 / 分叉。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
import secrets
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import web

log = logging.getLogger(__name__)

# 引擎 → 名字、启动命令（第一个词在 PATH 里找）
ENGINES: dict[str, dict] = {
    "kimi": {"name": "Kimi", "cmd": ["kimi", "acp"]},
    "gemini": {
        "name": "Gemini", "cmd": ["agy", "acp"],
        "allowed_models": ("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"),
        "default_models": ("gemini-4-neon", "gemini-4-neon-high"),
        "default_effort": "medium",
        "has_quota": True,
        "has_tools": True,
        "can_steer": True,
        "can_rewind": True,
        "can_fork": True,
        "stop_hook": True,
    },
}


# 各引擎见过的模型：{引擎: {"models": [...], "current": 默认}}（开会话时它会报一次；启动时探一下）
MODELS_SEEN: dict[str, dict] = {}


def remember(engine: str, option: dict | None) -> None:
    if option and option.get("options"):
        raw = [str(x.get("value")) for x in option["options"] if x.get("value")]
        allowed = ENGINES.get(engine, {}).get("allowed_models")
        if allowed:
            have = set(raw)
            models = [m for m in allowed if m in have]
        else:
            models = raw
        MODELS_SEEN[engine] = {"models": models, "current": str(option.get("currentValue") or "")}


async def probe(engine: str, cwd: str) -> None:
    """开一个空会话看看它有哪些模型（不说话、不花额度），看完能删就删掉这个空会话。"""
    conn = AcpConn(engine, cwd, lambda u: None)
    try:
        await conn.start()
        await conn.open_session(None)
        remember(engine, conn.option("model"))
        scaps = conn.caps.get("sessionCapabilities") or {}
        for m in ("close", "delete"):
            if scaps.get(m) is not None:
                try:
                    await conn.request(f"session/{m}", {"sessionId": conn.session_id}, timeout=20)
                except AcpError:
                    pass
                break
    except Exception:  # noqa: BLE001 - 探不到就算了，派活时照样能用默认模型
        log.debug("探 %s 的模型失败", engine, exc_info=True)
    finally:
        await conn.close()


def command(engine: str, turbo: bool = False) -> list[str] | None:
    spec = ENGINES.get(engine)
    if not spec:
        return None
    exe = shutil.which(spec["cmd"][0])
    if not exe:
        return None
    args = list(spec["cmd"][1:])
    if turbo and engine == "gemini" and "--dangerously-skip-permissions" not in args:
        args.append("--dangerously-skip-permissions")
    return [exe, *args]


def available(engine: str) -> bool:
    return command(engine) is not None


def _format_reset_time(raw: str | None) -> str | None:
    """ISO 8601 UTC 或 YYYY-MM-DD HH:MM → 远窗本地时间格式“12月17日 08:21”。"""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return f"{dt.month}月{dt.day}日 {dt.hour:02d}:{dt.minute:02d}"
    except ValueError:
        pass
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", text)
    if m:
        _, mo, d, h, mm = m.groups()
        return f"{int(mo)}月{int(d)}日 {int(h):02d}:{int(mm):02d}"
    return None


def parse_gemini_usage(text: str) -> dict[str, tuple[float, str | None]]:
    """解析 `agy -p /usage --output-format json`（或纯文本）中的 Gemini Models 额度。
    agy 报的是剩余比例（remaining），统一换算成远窗的已用比例（used = 1 - remaining）。"""
    out: dict[str, tuple[float, str | None]] = {}
    raw = (text or "").strip()
    if not raw:
        return out
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, dict):
        groups = ((data.get("command") or {}).get("data") or {}).get("groups") or []
        for g in groups:
            if not isinstance(g, dict):
                continue
            gname = str(g.get("name") or "")
            buckets = g.get("buckets") or []
            if "gemini" not in gname.lower() and not any(
                isinstance(b, dict) and str(b.get("id") or "").startswith("gemini-") for b in buckets
            ):
                continue
            for b in buckets:
                if not isinstance(b, dict) or b.get("remaining_fraction") is None:
                    continue
                bid = str(b.get("id") or "").lower()
                bwin = str(b.get("window") or "").lower()
                bname = str(b.get("name") or "").lower()
                if bwin == "5h" or bid == "gemini-5h" or "five hour" in bname:
                    key = "five_hour"
                elif bwin == "weekly" or bid == "gemini-weekly" or "weekly" in bname:
                    key = "seven_day"
                else:
                    continue
                try:
                    rem = float(b["remaining_fraction"])
                except (TypeError, ValueError):
                    continue
                used = max(0.0, min(1.0, 1.0 - rem))
                out[key] = (used, _format_reset_time(b.get("reset_time")))
        if out:
            return {k: out[k] for k in ("five_hour", "seven_day") if k in out}
    for line in raw.splitlines():
        if not re.match(r"^\s*Gemini\s+Models\b", line, re.I):
            continue
        m = re.search(r"(Weekly|Five Hour)\s+Limit\s+Remaining\s+(\d+(?:\.\d+)?)%(?:\s+(.+))?", line, re.I)
        if not m:
            continue
        kind, pct_s, tail = m.groups()
        key = "five_hour" if kind.lower().startswith("five") else "seven_day"
        used = max(0.0, min(1.0, 1.0 - float(pct_s) / 100.0))
        out[key] = (used, _format_reset_time(tail))
    return {k: out[k] for k in ("five_hour", "seven_day") if k in out}


async def gemini_rate_limits() -> dict[str, tuple[float, str | None]]:
    """用本机 agy -p /usage 查 Gemini 订阅额度（不建对话、不耗额度）；读不到返回空。"""
    cmd = command("gemini")
    if not cmd or Path(cmd[0]).name != "agy":
        return {}
    try:
        proc = await asyncio.create_subprocess_exec(
            cmd[0], "-p", "/usage", "--output-format", "json", "--print-timeout", "30s",
            cwd=str(Path.home()), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 45)
        return parse_gemini_usage(out.decode(errors="replace"))
    except Exception:  # noqa: BLE001 - 读不到额度不影响干活
        log.debug("读 Gemini 额度失败", exc_info=True)
        return {}


class LocalMcpServer:
    """仅限本机回环的轻量 HTTP MCP 服务：把远窗 ToolSpec（个人记忆、协作、角色工具）暴露给支持 HTTP MCP 的 ACP 引擎。"""

    def __init__(self, tools: list[Any]):
        self._tools = {t.name: t for t in tools}
        self.token = secrets.token_urlsafe(24)
        self._runner: web.AppRunner | None = None
        self.url = ""

    async def start(self) -> dict:
        app = web.Application()
        app.router.add_post("/mcp", self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
        self.url = f"http://127.0.0.1:{port}/mcp"
        return {
            "type": "http",
            "name": "anzhuo",
            "url": self.url,
            "headers": [{"name": "Authorization", "value": f"Bearer {self.token}"}],
        }

    async def close(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    async def _handle(self, req: web.Request) -> web.StreamResponse:
        if req.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        try:
            body = await req.json()
        except ValueError:
            return web.Response(status=400)
        method = body.get("method") or ""
        rid = body.get("id")
        if rid is None or method.startswith("notifications/"):
            return web.Response(status=202)
        if method == "initialize":
            proto = (body.get("params") or {}).get("protocolVersion") or "2025-03-26"
            return web.json_response({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "anzhuo", "version": "1"},
            }})
        if method == "tools/list":
            listed = [{"name": t.name, "description": t.description, "inputSchema": t.input_schema}
                      for t in self._tools.values()]
            return web.json_response({"jsonrpc": "2.0", "id": rid, "result": {"tools": listed}})
        if method == "tools/call":
            prm = body.get("params") or {}
            spec = self._tools.get(str(prm.get("name") or ""))
            if not spec:
                return web.json_response({"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": "未找到对应工具"}], "isError": True,
                }})
            args = prm.get("arguments") if isinstance(prm.get("arguments"), dict) else {}
            try:
                res = await spec.handler(args)
                content = res.get("content") or [{"type": "text", "text": ""}]
                return web.json_response({"jsonrpc": "2.0", "id": rid, "result": {
                    "content": content, "isError": bool(res.get("isError")),
                }})
            except Exception as exc:  # noqa: BLE001 - 工具执行异常转为 MCP 工具错误
                log.warning("ACP 本地 MCP 工具 %s 执行失败: %s", spec.name, exc)
                return web.json_response({"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": f"工具执行失败：{exc}"}], "isError": True,
                }})
        if method in ("ping", "server/discover"):
            return web.json_response({"jsonrpc": "2.0", "id": rid, "result": {}})
        return web.json_response({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found"}})


class AcpError(RuntimeError):
    pass


Update = Callable[[dict], Awaitable[None] | None]
Permission = Callable[[dict], Awaitable[str | None]]   # 返回选中的 optionId；None = 拒绝 / 取消


class AcpConn:
    def __init__(self, engine: str, cwd: str, on_update: Update, on_permission: Permission | None = None,
                 add_dirs: list[str] | None = None, *, turbo: bool = False):
        self.engine, self.cwd, self.add_dirs = engine, cwd, add_dirs or []
        self.turbo = turbo
        self.on_update, self.on_permission = on_update, on_permission
        self.proc: asyncio.subprocess.Process | None = None
        self._id = 0
        self._wait: dict[int, asyncio.Future] = {}
        self._stderr = bytearray()
        self.caps: dict = {}
        self.session_id = ""
        self.options: list[dict] = []   # 会话的配置项（模型、思考、模式……）
        self.quiet = False   # 载入旧会话时它会把历史重放一遍：这期间的事件不算这一轮的
        self._tasks: set[asyncio.Task] = set()   # 读输出、读错误输出、回答它反过来问的：留着引用，关连接时一起收掉
        self.steers: list = []   # 中途插话队列（can_steer 时使用）
        self.halted = False
        self.accepting_steer = False

    async def start(self) -> None:
        cmd = command(self.engine, turbo=self.turbo)
        if not cmd:
            raise AcpError(f"没找到 {ENGINES.get(self.engine, {}).get('name', self.engine)} 的命令行（{ENGINES.get(self.engine, {}).get('cmd', ['?'])[0]}）")
        self.proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=self.cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024)
        self._spawn(self._read())
        self._spawn(self._drain())
        r = await self.request("initialize", {
            "protocolVersion": 1, "clientInfo": {"name": "anzhuo", "version": "1"},
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, timeout=60)
        self.caps = r.get("agentCapabilities") or {}

    async def _send(self, msg: dict) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict, timeout: float | None = 120) -> dict:
        self._id += 1
        fut = asyncio.get_running_loop().create_future()
        self._wait[self._id] = fut
        await self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        msg = await (asyncio.wait_for(fut, timeout) if timeout else fut)
        if "error" in msg:
            err = msg["error"] or {}
            raise AcpError(f"{method}：{err.get('message') or err}")
        return msg.get("result") or {}

    async def _drain(self) -> None:
        while self.proc and self.proc.stderr and (chunk := await self.proc.stderr.read(65536)):
            self._stderr = (self._stderr + chunk)[-20000:]

    def stderr_tail(self) -> str:
        lines = bytes(self._stderr).decode("utf-8", "replace").strip().splitlines()
        return lines[-1] if lines else "没有更多信息"

    async def _read(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            async for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "id" in msg and ("result" in msg or "error" in msg) and msg["id"] in self._wait:
                    fut = self._wait.pop(msg["id"])
                    if not fut.done():
                        fut.set_result(msg)
                    continue
                method, params = msg.get("method", ""), msg.get("params") or {}
                if "id" in msg and method:   # 它反过来问（要不要批准）：另开一路，不挡住后面的消息
                    self._spawn(self._answer(msg["id"], method, params))
                elif method == "session/update" and not self.quiet:
                    try:
                        r = self.on_update(params.get("update") or {})
                        if asyncio.iscoroutine(r):
                            await r
                    except Exception:  # noqa: BLE001 - 一条事件出错不影响整轮
                        log.exception("处理 ACP 事件失败")
        finally:
            for f in self._wait.values():
                if not f.done():
                    f.set_result({"error": {"message": "助手退出了：" + self.stderr_tail()}})

    async def _answer(self, rid, method: str, params: dict) -> None:
        if method == "session/request_permission":
            try:
                pick = await self.on_permission(params) if self.on_permission else None
            except Exception:  # noqa: BLE001 - 出错就当不批准
                log.exception("处理批准请求失败")
                pick = None
            outcome = {"outcome": "selected", "optionId": pick} if pick else {"outcome": "cancelled"}
            await self._send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": outcome}})
            return
        await self._send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "远窗不处理这个请求"}})

    def supports_system_prompt(self) -> bool:
        return bool((((self.caps.get("_meta") or {}).get("antigravity") or {}).get("systemPrompt") or {}).get("append"))

    def supports_http_mcp(self) -> bool:
        return bool((self.caps.get("mcpCapabilities") or {}).get("http"))

    def _session_params(self, system_prompt: str = "", mcp_servers: list[dict] | None = None) -> dict:
        base: dict = {"cwd": self.cwd, "mcpServers": list(mcp_servers) if (mcp_servers and self.supports_http_mcp()) else []}
        if self.add_dirs and (self.caps.get("sessionCapabilities") or {}).get("additionalDirectories") is not None:
            base["additionalDirectories"] = self.add_dirs
        if system_prompt and self.supports_system_prompt():
            base["_meta"] = {"antigravity": {"systemPrompt": {"append": system_prompt}}}
        return base

    async def open_session(self, session_id: str | None, system_prompt: str = "", mcp_servers: list[dict] | None = None) -> str:
        """接着旧会话（能 resume 就 resume，不行就 load），没有就新开。返回会话编号。"""
        base = self._session_params(system_prompt, mcp_servers)
        r: dict = {}
        if session_id and (self.caps.get("sessionCapabilities") or {}).get("resume") is not None:
            r = await self.request("session/resume", {"sessionId": session_id, **base})
            self.session_id = session_id
        elif session_id and self.caps.get("loadSession"):
            self.quiet = True
            try:
                r = await self.request("session/load", {"sessionId": session_id, **base}, timeout=300)
            finally:
                self.quiet = False
            self.session_id = session_id
        else:
            r = await self.request("session/new", base)
            self.session_id = r.get("sessionId") or ""
        self.options = r.get("configOptions") or self.options
        if not self.session_id:
            raise AcpError("没拿到会话编号")
        return self.session_id

    async def fork_session(self, session_id: str, system_prompt: str = "", mcp_servers: list[dict] | None = None) -> str:
        """从已有会话分叉出新会话（原会话不动）。"""
        if (self.caps.get("sessionCapabilities") or {}).get("fork") is None:
            raise AcpError("当前助手不支持会话分叉")
        base = self._session_params(system_prompt, mcp_servers)
        r = await self.request("session/fork", {"sessionId": session_id, **base})
        self.session_id = r.get("sessionId") or ""
        self.options = r.get("configOptions") or self.options
        if not self.session_id:
            raise AcpError("分叉后没拿到新会话编号")
        return self.session_id

    def option(self, oid: str) -> dict | None:
        return next((o for o in self.options if o.get("id") == oid or o.get("category") == oid), None)

    async def set_option(self, oid: str, value: str) -> bool:
        """改一个配置项（模型、思考……）。没有这个配置项、没有这个取值、或已经是它，就什么都不做。"""
        o = self.option(oid)
        if not o or o.get("currentValue") == value or value not in [x.get("value") for x in o.get("options") or []]:
            return False
        r = await self.request("session/set_config_option", {"sessionId": self.session_id, "configId": o["id"], "value": value})
        self.options = r.get("configOptions") or self.options
        return True

    @staticmethod
    def blocks(text: str, images: list[Path]) -> list[dict]:
        out: list[dict] = [{"type": "text", "text": text or "（见图）"}]
        for p in images:
            mime = mimetypes.guess_type(str(p))[0] or "image/png"
            out.append({"type": "image", "mimeType": mime, "data": base64.b64encode(Path(p).read_bytes()).decode()})
        return out

    async def prompt(self, text: str, images: list[Path]) -> str:
        """说一句话，等这一轮做完；返回结束原因（end_turn / cancelled / max_tokens / refusal …）。"""
        r = await self.request("session/prompt", {"sessionId": self.session_id, "prompt": self.blocks(text, images)}, timeout=None)
        return str(r.get("stopReason") or "")

    async def cancel(self) -> None:
        if self.session_id and self.proc and self.proc.returncode is None:
            await self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session_id}})

    def _spawn(self, coro) -> asyncio.Task:
        """开一个后台任务并留住引用（只靠事件循环的弱引用，任务可能半路被回收）；做完自己从集合里拿掉。"""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()
        # 进程没了，读输出的、还在等你点头的回答都收掉，免得挂在事件循环里
        me = asyncio.current_task()
        tasks = [t for t in self._tasks if t is not me and not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
