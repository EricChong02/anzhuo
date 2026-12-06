"""把一个对话的 Claude 记录（含桌面端开的）整理成网页对话框里的一来一回：你说的话、它每轮最后的回复。
中间的工具调用不逐条列，只记步数；完整过程另有过程页。"""
from __future__ import annotations

import time
import math
from pathlib import Path

from .cards import step_label
from .cleanup import attachment_expired
from .report import split_updates

PROCESS_KEEP = 15  # 最近几轮带“工作过程”（再早的看过程页），免得一个长对话整页太重

IMG_PATHS = "本轮参考图片的本机路径"   # sessions._prompt 给带图的话加的一段图片路径说明，不是你说的话
_SKIP_PREFIX = ("<command-", "<local-command", "<system-reminder", "Caveat:", "<bash-", "<task-notification",
                "[SYSTEM NOTIFICATION")
_SKIP_REPLY = {"No response requested.", "No response requested"}  # 系统通知那一轮的自动回复，不是给你的


def _user_text(content) -> str | None:
    """用户这一条要显示的文字；只有工具结果（不是你说的话）时返回 None。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
             and not b.get("text", "").startswith((IMG_PATHS, "【远窗个人记忆参考】\n"))]
    images = sum(1 for b in content if isinstance(b, dict) and b.get("type") == "image")
    if not texts and not images:
        return None
    head = [f"[{images} 张图片]" if images > 1 else "[图片]"] if images else []
    return "\n".join(p for p in head + texts if p)


def full_messages(session_id: str, cwd: str | None, times: dict | None = None):
    """读整段对话记录，压缩过的也接上压缩前的部分。
    SDK 的 get_session_messages 只从最近一次压缩往后读（压缩点之前的被摘要顶替），网页上就看不到早先的对话了；
    这里顺着压缩点的 logicalParentUuid 把前面几段接回去，压缩摘要本身显示成一条“已压缩”提示。"""
    from claude_agent_sdk._internal import sessions as sdk

    content = sdk._read_session_file(session_id, cwd)
    if not content:
        return []
    entries = sdk._parse_transcript_entries(content)
    by_uuid = {e["uuid"]: e for e in entries}
    chain = sdk._build_conversation_chain(entries)
    seen = {e["uuid"] for e in chain}
    while chain:
        first = chain[0]
        boundary = first if first.get("logicalParentUuid") else by_uuid.get(first.get("parentUuid") or "")
        prev = by_uuid.get((boundary or {}).get("logicalParentUuid") or "")
        if prev is None and boundary and boundary.get("logicalParentUuid"):
            # 压缩点指向的“上一条”有时没写进记录文件（2026-11 起偶发）：改取文件里压缩点前面最近的一条正常消息
            at = next((i for i, e in enumerate(entries) if e.get("uuid") == boundary["uuid"]), 0)
            prev = next((e for e in reversed(entries[:at]) if e.get("type") in ("user", "assistant", "attachment")
                         and not e.get("isSidechain") and e.get("uuid") not in seen), None)
        if not prev or prev["uuid"] in seen:
            break
        part, cur = [], prev
        while cur is not None and cur["uuid"] not in seen:
            seen.add(cur["uuid"])
            part.append(cur)
            cur = by_uuid.get(cur.get("parentUuid") or "")
        chain = part[::-1] + chain
    if times is not None:   # 每条的时间（uuid → 秒），网页按时间把每轮记录对到回复上
        from datetime import datetime
        for e in chain:
            try:
                times[e["uuid"]] = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError, AttributeError):
                pass
    out = []
    for e in chain:
        att = e.get("attachment") if e.get("type") == "attachment" else None
        if isinstance(att, dict) and att.get("type") == "queued_command" and att.get("prompt"):
            # 干活中途插的话：记录里存成“附件”，不是普通的一条，照样当你说的话显示
            prompt = att["prompt"]
            out.append(sdk.SessionMessage(type="user", uuid=e.get("uuid", ""), session_id=e.get("sessionId", ""),
                                          message={"role": "user", "content": prompt}, parent_tool_use_id=None))
        elif sdk._is_visible_message(e):
            out.append(sdk._to_session_message(e))
    return out


def _remote_image_expired(content: list, sent_at: float) -> bool:
    return bool(sent_at and attachment_expired(sent_at) and any(
        isinstance(block, dict) and block.get("type") == "text" and block.get("text", "").startswith(IMG_PATHS)
        for block in content
    ))


def user_image(session_id: str, cwd: str | None, ref: str) -> tuple[bytes, str] | None:
    """你发过的某张图（ref = 消息编号/第几张）：从对话记录里取出来给网页显示。"""
    import base64
    uuid, _, k = ref.partition("/")
    times: dict = {}
    for m in full_messages(session_id, cwd, times):
        if getattr(m, "uuid", "") == uuid and isinstance(m.message, dict) and isinstance(m.message.get("content"), list):
            if _remote_image_expired(m.message["content"], times.get(uuid, 0)):
                return None
            imgs = [b for b in m.message["content"] if isinstance(b, dict) and b.get("type") == "image"]
            if k.isdigit() and int(k) < len(imgs):
                src = imgs[int(k)].get("source") or {}
                if src.get("type") == "base64":
                    return base64.b64decode(src.get("data", "")), src.get("media_type") or "image/png"
    return None


def _detail(name: str, inp: dict) -> str:
    if name == "Bash":
        return str(inp.get("command", ""))[:400]
    for key in ("file_path", "notebook_path", "pattern", "query", "url", "description", "skill"):
        if inp.get(key):
            return str(inp[key])[:300]
    return ""


def history(messages, limit: int | None = 300, times: dict | None = None) -> list[dict]:
    items: list[dict] = []
    reply, steps, process = "", 0, []
    ts = 0.0  # 回复那段话的时间
    end = ""  # 这一轮最后一条记录的编号：“回到这里”从它接着
    reply_entries = []
    continuing = False

    def flush():
        nonlocal reply, steps, process, reply_entries, continuing
        if reply and reply.strip() not in _SKIP_REPLY:
            # 最后一段正文之前的步骤只在有中途回复时放到正文前。
            first = next((i for i, e in enumerate(process) if reply_entries and e is reply_entries[0]), len(process))
            updates, preceding = split_updates(process[:first])
            remaining = [e for e in process[first:] if not any(e is part for part in reply_entries)]
            if not updates:
                remaining = preceding + remaining
            items.append({"who": "claude", "text": reply,
                          "steps": sum(e["k"] == "do" for e in remaining) if updates else steps,
                          "updates": updates, **({"before": preceding[-80:]} if updates and preceding else {}),
                          "process": remaining[-80:], **({"end": end} if end else {})})
            if times is not None:
                items[-1]["ts"] = ts
        reply, steps, process = "", 0, []
        reply_entries, continuing = [], False

    for m in messages:
        msg = m.message if isinstance(m.message, dict) else {}
        content = msg.get("content")
        if m.type == "user":
            text = _user_text(content)
            if text is None or not text.strip() or text.lstrip().startswith(_SKIP_PREFIX):
                continue
            flush()
            if text.startswith("This session is being continued"):
                items.append({"who": "note", "text": "（更早的对话内容已压缩）"})
                continue
            n_img = sum(1 for b in content if isinstance(b, dict) and b.get("type") == "image") if isinstance(content, list) else 0
            if n_img and getattr(m, "uuid", ""):
                # 带图的话：网页上直接显示图（/_x/api/uimg/…），文字里去掉“[图片]”占位
                body = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
                                 and not b.get("text", "").startswith((IMG_PATHS, "【远窗个人记忆参考】\n"))).strip()
                if _remote_image_expired(content, (times or {}).get(m.uuid, 0)):
                    items.append({"who": "you", "text": body or "（图片已过期）"})
                else:
                    items.append({"who": "you", "text": body, "imgs": [f"{m.uuid}/{k}" for k in range(n_img)]})
            else:
                items.append({"who": "you", "text": text.strip()})
            if getattr(m, "uuid", ""):
                items[-1]["uuid"] = m.uuid
                if times is not None:
                    items[-1]["ts"] = (times or {}).get(m.uuid, 0.0)
        elif m.type == "assistant" and isinstance(content, list):
            if getattr(m, 'parent_tool_use_id', None):
                continue
            end = getattr(m, "uuid", "") or end
            texts = [b['text'] for b in content if isinstance(b, dict) and b.get('type') == 'text' and b.get('text', '').strip()]
            if texts:
                text = '\n\n'.join(texts)
                reply = reply + '\n\n' + text if continuing else text
                if not continuing:
                    reply_entries = []
                ts = (times or {}).get(getattr(m, 'uuid', ''), 0.0)
                entry = {'k': 'say', 'text': text}
                reply_entries.append(entry)
                continuing = True
            text_added = False
            for b in content:
                kind = b.get("type") if isinstance(b, dict) else None
                if kind == "thinking" and (b.get("thinking") or "").strip():
                    process.append({"k": "think", "text": b["thinking"][:1500]})
                elif kind == 'text' and b.get('text', '').strip() and not text_added:
                    process.append(entry)
                    text_added = True
                elif kind == "tool_use":
                    continuing = False
                    steps += 1
                    label = step_label(b.get("name", ""), b.get("input") or {})
                    if label:
                        process.append({"k": "do", "text": label, "detail": _detail(b.get("name", ""), b.get("input") or {})})
    flush()
    # 压缩点之前的回复不能“回到这里”（要把压缩前的整段重新带上，上下文会撑爆）
    last_note = max((i for i, it in enumerate(items) if it["who"] == "note"), default=-1)
    for it in items[:last_note + 1]:
        it.pop("end", None)
    out = items if limit is None else items[-limit:]
    replies = [it for it in out if it["who"] == "claude"]
    for it in replies[:-PROCESS_KEEP]:
        it.pop("process", None)
    return out


def attach_records(items: list[dict], records: list[dict]) -> list[dict]:
    """把远窗记下的每轮记录（过程页编号、扩展附的链接）按先后对到最近几轮回复上。"""
    replies = [it for it in items if it["who"] == "claude"]
    if replies and all(it.get("ts") for it in replies):
        # 按时间对：回复写在哪一轮的起止时间里就是哪一轮的（正在做的那轮还没记录，按顺序对会整体错一位）
        pairs, free = [], list(reversed(replies))
        for rec in reversed(records):
            lo, hi = rec.get("started") or 0, (rec.get("ended") or time.time()) + 10
            hit = next((it for it in free if it.get("end") == rec["id"]), None)
            if hit is None:
                hit = next((it for it in free if lo - 2 <= it["ts"] <= hi), None)
            if hit:
                free.remove(hit)
                pairs.append((hit, rec))
    else:
        pairs = list(zip(reversed(replies), reversed(records)))
    for it, rec in pairs:
        it["model"], it["effort"] = rec.get("model", ""), rec.get("effort", "")
        started, ended = rec.get("started"), rec.get("ended")
        if all(isinstance(t, (int, float)) and math.isfinite(t) for t in (started, ended)) and ended >= started:
            it["elapsed"] = ended - started
        it["tid"] = rec["id"]
        it["links"] = rec.get("links", [])
        it["title"] = rec.get("title", "")
        it["images"] = rec.get("images", [])
        it["files"] = rec.get("files", [])
        it["nfiles"], it["ncmds"] = rec.get("nfiles", 0), rec.get("ncmds", 0)
        if rec.get("final_text"):
            from .translate import is_service_error
            # 兼容旧记录：翻译报错曾覆盖正文，不能再用这类“译文”替换完整历史。
            if not (rec.get('translated') and is_service_error(rec['final_text'])):
                # Claude 一轮内收到插话时，归档可能把分开说的几段合成一份报告。
                # 原始对话已有这些回复时，保留每段在对应插话旁的位置。
                original = rec.get("original_text") or rec["final_text"]
                prefix, separator, last = original.rpartition("\n\n---\n\n")
                if separator and last == it["text"] and started:
                    earlier = {reply["text"] for reply in replies
                               if started <= (reply.get("ts") or 0) < (it.get("ts") or 0)}
                    if all(part in earlier for part in prefix.split(separator)):
                        continue
                it["text"] = rec["final_text"]
    return items


_PATHS: dict[str, Path] = {}


def transcript_path(session_id: str) -> Path | None:
    """Claude 对话记录文件在哪（搜索时按它的修改时间判断要不要重读）。"""
    p = _PATHS.get(session_id)
    if p and p.exists():
        return p
    hits = list((Path.home() / ".claude" / "projects").glob(f"*/{session_id}.jsonl"))
    if hits:
        _PATHS[session_id] = hits[0]
        return hits[0]
    return None
