"""Codex 的常驻连接（app-server，stdio 上一行一条 JSON-RPC）：开 / 接着一个会话、开一轮、
干活中途插话（turn/steer）、停下（turn/interrupt），边做边把事件交给回调。用的是 ChatGPT 桌面版自带的 Codex。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tomllib
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger(__name__)

CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")


def codex_bin() -> Path | None:
    """找 Codex：macOS 用 ChatGPT 桌面版自带的；别的系统用 PATH 里的 codex（npm 装的 @openai/codex）。
    Windows 上 npm 只放一个 codex.cmd 外壳，直接起它不行，要找它包里真正的 codex.exe。"""
    if CODEX.exists():
        return CODEX
    import shutil
    if os.name == "nt":
        for shim in filter(None, (shutil.which("codex.cmd"), shutil.which("codex"))):
            root = Path(shim).parent / "node_modules" / "@openai" / "codex"
            if exe := next(iter(sorted(root.glob("**/vendor/*/bin/codex.exe"))), None):
                return exe
            if exe := next(iter(sorted(root.glob("**/codex.exe"))), None):
                return exe
        found = shutil.which("codex.exe")
        return Path(found) if found else None
    found = shutil.which("codex")
    return Path(found) if found else None


def configured_model() -> str:
    """新会话未指定模型时，Codex 使用本机配置；只读取模型字段。"""
    home = main_home()
    try:
        model = tomllib.loads((home / "config.toml").read_text()).get("model")
        return model if isinstance(model, str) else ""
    except (OSError, ValueError):
        return ""


class CodexError(RuntimeError):
    pass


# 远窗自己的 Codex 目录：新开的 GPT 对话只记在这里，ChatGPT 客户端（读主目录）看不到。
# 登录凭据与锁、全局规则、技能、插件链接到主目录；配置每次启动从主目录复制一份。
SHARED_LINKS = ("auth.json", "auth.json.lock", "auth.lock", "AGENTS.md", "skills", "plugins")


def main_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


def isolated_home() -> Path:
    from .config import DATA_DIR
    return DATA_DIR / "codex-home"


LOCK_FILES = ("auth.json.lock", "auth.lock")
WINDOWS = os.name == "nt"


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _is_link(p: Path) -> bool:
    return p.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(p)


def _remove_link(p: Path) -> None:
    try:
        p.unlink()
    except OSError:   # Windows 上指向文件夹的链接、目录联接要用 rmdir 删（只删链接，不动里面的东西）
        os.rmdir(p)


def _link(src: Path, dst: Path) -> None:
    """优先符号链接；Windows 普通用户没有符号链接权限时，文件用硬链接、文件夹用目录联接（都不要管理员）。"""
    try:
        dst.symlink_to(src, target_is_directory=src.is_dir())
        return
    except OSError:
        if not WINDOWS:
            raise
    if src.is_dir():
        import subprocess
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True)
        if r.returncode or not dst.exists():
            raise OSError(f"建目录联接失败：{dst}")
    else:
        os.link(src, dst)


def _sanitize_isolated_config(text: str) -> str:
    """远窗独立 Codex 配置：保留办公插件和常用 MCP，去掉桌面端提醒脚本和桌面接管干扰。"""
    if not any(tok in text for tok in ("notify", "computer-use")):
        return text
    try:
        import tomlkit
        doc = tomlkit.parse(text)
    except Exception:  # noqa: BLE001 - 解析失败保留原样
        return text
    changed = False
    if "notify" in doc:
        del doc["notify"]
        changed = True
    plugins = doc.get("plugins")
    if isinstance(plugins, dict):
        cu = plugins.get("computer-use@openai-bundled")
        if isinstance(cu, dict) and cu.get("enabled") is not False:
            cu["enabled"] = False
            changed = True
    mcps = doc.get("mcp_servers")
    if isinstance(mcps, dict):
        cu_mcp = mcps.get("computer-use")
        if isinstance(cu_mcp, dict) and cu_mcp.get("enabled") is not False:
            cu_mcp["enabled"] = False
            changed = True
    return tomlkit.dumps(doc) if changed else text


def ensure_isolated_home(home: Path | None = None, main: Path | None = None) -> Path:
    home, main = home or isolated_home(), main or main_home()
    home.mkdir(parents=True, exist_ok=True)
    if (main / "auth.json").exists():   # 锁文件先在主目录建好，两边链到同一个，续期登录时互相等
        for name in LOCK_FILES:
            (main / name).touch(exist_ok=True)
    for name in SHARED_LINKS:
        src, dst = main / name, home / name
        if not src.exists():
            continue
        if dst.exists() and _same(src, dst):   # 符号链接、硬链接、目录联接都算已经连上
            continue
        if _is_link(dst):
            _remove_link(dst)
        elif dst.exists():   # 被写成了普通文件（或硬链接断了）：挪开，免得两份登录各自续期互相作废
            bak = dst.with_name(dst.name + ".bak")
            if bak.is_dir() and not _is_link(bak):
                import shutil
                shutil.rmtree(bak)
            elif bak.exists() or _is_link(bak):
                _remove_link(bak)
            dst.rename(bak)
        _link(src, dst)
    try:
        text = _sanitize_isolated_config((main / "config.toml").read_text(encoding="utf-8"))
        target = home / "config.toml"
        if not target.exists() or target.read_text(encoding="utf-8") != text:
            target.write_text(text, encoding="utf-8")
    except OSError:
        log.debug("复制 Codex 配置失败", exc_info=True)
    return home


def home_for(s) -> Path:
    """对话用哪个 Codex 目录：远窗新开的（或还没开的）用独立目录；改用独立目录前就有的老对话留在主目录接着聊。"""
    return isolated_home() if not getattr(s, "codex_id", None) or getattr(s, "codex_isolated", False) else main_home()


ALLOWED_MODELS = ("gpt-6.2-sol", "gpt-6.2-astra")
MODELS_SEEN: dict[str, str] = {}   # Codex 能用的型号 → 显示名（启动时问一次 model/list；新的排前面）


async def probe_models() -> None:
    """问 Codex 现在能用哪些型号（Sol / Terra / Luna / Astra 各代），网页菜单用。不花额度。"""
    c = CodexConn(str(Path.home()), lambda m, p: None)
    try:
        await c.start()
        r = await c.request("model/list", {}, timeout=30)
        items = r.get("data") if isinstance(r, dict) else r
        by_id = {str(x["id"]): str(x.get("displayName") or x["id"]) for x in items or []
                 if isinstance(x, dict) and x.get("id") in ALLOWED_MODELS and not x.get("hidden")}
        MODELS_SEEN.clear()
        MODELS_SEEN.update({mid: by_id[mid] for mid in ALLOWED_MODELS if mid in by_id})
    except Exception:  # noqa: BLE001 - 问不到就只用 Codex 自己配置的
        log.debug("读 Codex 型号失败", exc_info=True)
    finally:
        await c.close()


async def rate_limits() -> dict:
    """ChatGPT 会员的 Codex 额度：{"five_hour": (已用比例, "几月几日 几点"), "seven_day": (...)}；读不到返回空。"""
    import time
    c = CodexConn(str(Path.home()), lambda m, p: None)
    try:
        await c.start()
        r = (await c.request("account/rateLimits/read", {}, timeout=30)).get("rateLimits") or {}
    except Exception:  # noqa: BLE001 - 读不到额度不影响干活
        log.debug("读 Codex 额度失败", exc_info=True)
        return {}
    finally:
        await c.close()
    return limits_from(r)


def limits_from(r: dict) -> dict:
    import time
    out = {}
    for key, name in (("primary", "five_hour"), ("secondary", "seven_day")):
        w = r.get(key) or {}
        mins = w.get("windowDurationMins")
        if mins:   # 按窗口时长归类：只有周额度的账号，primary 其实是 7 天窗口
            name = "five_hour" if mins <= 360 else "seven_day"
        if w.get("usedPercent") is not None:
            at = w.get("resetsAt")
            t = time.localtime(at) if at else None   # 不用 %-m：Windows 的 strftime 不认
            out[name] = (float(w["usedPercent"]) / 100, f"{t.tm_mon}月{t.tm_mday}日 {t.tm_hour:02d}:{t.tm_min:02d}" if t else None)
    return out


class CodexConn:
    def __init__(self, cwd: str, on_event: Callable[[str, dict], Awaitable[None] | None],
                 on_request: Callable[[str, dict], Awaitable[dict]] | None = None, tools: list[dict] | None = None,
                 *, delegated: bool = False, blocked_prefixes: tuple[str, ...] = (), home: Path | None = None,
                 turbo: bool = False):
        self.cwd = cwd
        self.home = home
        self.blocked_prefixes = blocked_prefixes
        self.delegated = delegated
        self.turbo = turbo
        self.tools = tools or []   # 交给 Codex 的自定义工具（dynamicTools，实验接口）；调用时走 item/tool/call 反过来问
        self.on_event = on_event
        self.on_request = on_request  # Codex 反过来问（跑命令要不要批准之类）：返回要回给它的结果
        self.model = ""
        self.proc: asyncio.subprocess.Process | None = None
        self._id = 0
        self._wait: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()   # 读输出、读错误输出、回答它反过来问的：留着引用，关连接时一起收掉
        self._stderr = bytearray()
        self.thread_id = ""
        self.turn_id = ""
        self.done = asyncio.Event()   # 这一轮结束（完成 / 被停 / 失败）
        self.turn_status = ""
        self.turn_error = ""

    async def start(self) -> None:
        exe = codex_bin()
        if not exe:
            raise CodexError("没找到 Codex：macOS 装 ChatGPT 桌面版，其他系统用 npm i -g @openai/codex 装好并登录")
        isolated = isolated_home()
        home = self.home or isolated
        if home == isolated:
            try:
                ensure_isolated_home(home)
            except OSError:   # 建不了链接（如 Windows 没有符号链接权限）：退回主目录，照常能用，只是不隔离
                log.warning("远窗独立 Codex 目录建不起来，改用主目录", exc_info=True)
                home = main_home()
        self.home = home
        self.proc = await asyncio.create_subprocess_exec(
            str(exe), "app-server", cwd=self.cwd, env={**os.environ, "CODEX_HOME": str(home)}, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024)
        self._reader = self._spawn(self._read())
        self._spawn(self._drain())
        init = {"clientInfo": {"name": "anzhuo", "version": "1"}}
        init["capabilities"] = {"experimentalApi": True}  # 持久隐藏分支、动态工具和权限回执
        await self.request("initialize", init)
        await self._send({"jsonrpc": "2.0", "method": "initialized"})

    async def _send(self, msg: dict) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict, timeout: float = 120) -> dict:
        self._id += 1
        fut = asyncio.get_running_loop().create_future()
        self._wait[self._id] = fut
        await self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        msg = await asyncio.wait_for(fut, timeout)
        if "error" in msg:
            raise CodexError(f"{method}：{(msg['error'] or {}).get('message') or msg['error']}")
        return msg.get("result") or {}

    async def _drain(self) -> None:
        while self.proc and self.proc.stderr and (chunk := await self.proc.stderr.read(65536)):
            self._stderr = (self._stderr + chunk)[-20000:]

    async def _read(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            async for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "id" in msg and ("result" in msg or "error" in msg) and msg["id"] in self._wait:
                    self._wait.pop(msg["id"]).set_result(msg)
                    continue
                method, params = msg.get("method", ""), msg.get("params") or {}
                if "id" in msg and method:   # Codex 反过来问：另开一路处理（可能要等你点头），不挡住后面的消息
                    self._spawn(self._answer(msg["id"], method, params))
                    continue
                # app-server 也会推送子线程的正文和结束事件。它们没有结束主对话。
                thread_id = params.get("threadId")
                if self.thread_id and thread_id and thread_id != self.thread_id:
                    continue
                turn = params.get("turn") or {}
                event_turn_id = params.get("turnId") or turn.get("id")
                if self.turn_id and event_turn_id and event_turn_id != self.turn_id:
                    continue
                if method == "turn/started" and event_turn_id:
                    self.turn_id = event_turn_id
                if method == "turn/completed":
                    self.turn_status = turn.get("status") or ""
                    self.turn_error = str((turn.get("error") or {}).get("message") or "") if isinstance(turn.get("error"), dict) else str(turn.get("error") or "")
                if method:
                    try:
                        r = self.on_event(method, params)
                        if asyncio.iscoroutine(r):
                            await r
                    except Exception:  # noqa: BLE001 - 一条事件出错不影响整轮
                        log.exception("处理 Codex 事件失败：%s", method)
                if method in ("turn/completed", "thread/compacted"):
                    self.done.set()
        finally:
            self.done.set()
            for f in self._wait.values():
                if not f.done():
                    f.set_result({"error": {"message": "Codex 退出了：" + self.stderr_tail()}})

    async def _answer(self, rid, method: str, params: dict) -> None:
        try:
            result = await self.on_request(method, params) if self.on_request else None
        except Exception:  # noqa: BLE001
            log.exception("回答 Codex 的请求失败：%s", method)
            result = None
        if result is None:
            await self._send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "远窗不处理这个请求"}})
        else:
            await self._send({"jsonrpc": "2.0", "id": rid, "result": result})

    def stderr_tail(self) -> str:
        lines = bytes(self._stderr).decode("utf-8", "replace").strip().splitlines()
        return lines[-1] if lines else "没有更多信息"

    async def open_thread(self, thread_id: str | None, instructions: str, model: str | None = None) -> str:
        # untrusted：除了只读的命令，跑之前都来问一声 —— 远窗自动放行，只把危险的（删、推、改库……）交给你点头
        # turbo（且非委派/非目录隔离）：无限制模式（danger-full-access + never）
        unrestricted = self.turbo and not self.delegated and not self.blocked_prefixes
        common = {"cwd": self.cwd, "sandbox": "danger-full-access" if unrestricted else "workspace-write",
                  "approvalPolicy": "never" if unrestricted else "untrusted",
                  "config": {"sandbox_workspace_write": {"network_access": True}}, **({"model": model} if model else {})}
        if self.delegated:
            common["approvalPolicy"] = "on-request"
            config = common["config"]
            config.update(sandbox_workspace_write={"network_access": False, "writable_roots": [],
                                                    "exclude_slash_tmp": True, "exclude_tmpdir_env_var": True},
                          web_search="disabled", features={"multi_agent": False}, agents={"enabled": False})
            try:
                home = self.home or main_home()
                servers = tomllib.loads((home / "config.toml").read_text()).get("mcp_servers", {})
                config["mcp_servers"] = {name: {"enabled": False} for name in servers}
            except (OSError, ValueError):
                pass
        self._protect_directories(common)
        self._configure_memory(common)
        if thread_id:
            r = await self.request("thread/resume", {"threadId": thread_id, **common, "developerInstructions": instructions})
        else:
            r = await self.request("thread/start", {**common, "historyMode": "paginated", "developerInstructions": instructions,
                                                    **({"dynamicTools": self.tools} if self.tools else {})})
            self._verify_protection(r)
            parent = r["thread"]["id"]
            # 空线程尚未落盘，先用一条内部消息建立分支起点。用户输入只发往隐藏分支。
            await self.request("thread/inject_items", {"threadId": parent, "items": [{
                "type": "message", "role": "developer",
                "content": [{"type": "input_text", "text": "沿用当前对话的开发者指令。"}]}]})
            r = await self._attached_fork(parent, {**common, "developerInstructions": instructions})
        self._verify_protection(r)
        self.thread_id = (r.get("thread") or {}).get("id") or thread_id or ""
        self.model = str(r.get("model") or "")
        return self.thread_id

    async def _attached_fork(self, parent: str, params: dict) -> dict:
        result = await self.request("thread/fork", {**params, "threadId": parent, "attachToSource": True})
        thread = result.get("thread") or {}
        if thread.get("attachedToThreadId") != parent or not thread.get("id") or thread["id"] == parent:
            raise CodexError("Codex 未确认新对话已从普通列表隐藏，已停止本轮")
        return result

    def _configure_memory(self, params: dict) -> None:
        if getattr(self, "manage_native_memory", False):
            params["config"].setdefault("features", {})["memories"] = False
            params["config"]["memories"] = {"use_memories": False, "generate_memories": False}

    def _protect_directories(self, params: dict) -> None:
        if not self.blocked_prefixes:
            return
        from glob import escape
        filesystem = {":root": "read", ":workspace_roots": "write", ":tmpdir": "write", ":slash_tmp": "write"}
        for name in self.blocked_prefixes:
            pattern = "/**/" + escape(name) + "*"
            filesystem.update({pattern: "deny", pattern + "/**": "deny"})
        params.pop("sandbox", None)
        from .helpers import isolated_config
        isolated = isolated_config()
        # 外部 MCP 与插件工具可能在文件系统沙箱外运行。
        params["config"].update(mcp_servers=isolated.get("mcp_servers", {}),
                                features={k: False for k in ("plugins", "apps", "multi_agent", "computer_use", "browser_use")},
                                agents={"enabled": False})
        params["config"].pop("sandbox_workspace_write", None)
        params["config"].update(default_permissions="luna", permissions={"luna": {
            "filesystem": filesystem, "network": {"enabled": True}}})

    def _verify_protection(self, response: dict) -> None:
        if self.blocked_prefixes and (response.get("activePermissionProfile") or {}).get("id") != "luna":
            raise CodexError("Codex 未确认目录保护配置，已停止本轮")

    async def fork_thread(self, thread_id: str, last_turn_id: str) -> str:
        unrestricted = self.turbo and not self.delegated and not self.blocked_prefixes
        params = {"threadId": thread_id, "lastTurnId": last_turn_id,
            "cwd": self.cwd, "sandbox": "danger-full-access" if unrestricted else "workspace-write",
            "approvalPolicy": "never" if unrestricted else "untrusted",
            "config": {"sandbox_workspace_write": {"network_access": True}}}
        self._protect_directories(params)
        self._configure_memory(params)
        r = await self._attached_fork(thread_id, params)
        self._verify_protection(r)
        tid = (r.get("thread") or {}).get("id")
        if not tid or tid == thread_id:
            raise CodexError("分叉没有返回新的对话编号")
        self.thread_id = tid
        self.model = str(r.get("model") or "")
        return tid

    async def compact(self) -> None:
        """压缩这个会话的上下文；压完会发 thread/compacted。"""
        await self.request("thread/compact/start", {"threadId": self.thread_id})

    @staticmethod
    def _input(text: str, images: list[Path]) -> list[dict]:
        return [{"type": "text", "text": text or "（见图）"}] + [{"type": "localImage", "path": str(p)} for p in images]

    async def start_turn(self, text: str, images: list[Path], effort: str | None, model: str | None = None) -> str:
        params = {"threadId": self.thread_id, "input": self._input(text, images)}
        if effort:
            params["effort"] = effort
        if model:   # 指定了型号（Sol / Terra / Luna …）：这一轮起用它；不指定用 Codex 自己配置的
            params["model"] = model
        self.turn_id = ""
        r = await self.request("turn/start", params)
        self.turn_id = (r.get("turn") or {}).get("id") or ""
        return self.turn_id

    async def steer(self, text: str, images: list[Path]) -> None:
        """干活中途插话：交给正在进行的这一轮，它会在后面的步骤里考虑进去。"""
        await self.request("turn/steer", {"threadId": self.thread_id, "expectedTurnId": self.turn_id,
                                          "input": self._input(text, images)})

    async def interrupt(self) -> None:
        if self.thread_id and self.turn_id and not self.done.is_set():
            await self.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id}, timeout=20)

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
