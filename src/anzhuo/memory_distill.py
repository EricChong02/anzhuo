"""个人记忆的语义提炼、全库精排与半自动进化（均走轻量无工具辅助判断，失败自动降级）。"""
from __future__ import annotations

import json
import re
from typing import Awaitable, Callable

from .memory_language import DOMAINS, normalize_domain, safe_distilled

AskFn = Callable[[str, str, str, float], Awaitable[str]]

_DISTILL_SYSTEM = """你是远窗的个人记忆提炼器。你只从“本轮用户原话”出发，参考“本轮协作背景”，提炼真正值得长期记住的原子记忆。
请严格遵守：
1. 宁缺毋滥：普通一次性操作、查报错、跑测试、闲聊寒暄，一律返回 {"memories": [], "materials": []}。
2. 重点捕捉四类高价值信号：
   - 反馈与改稿标准：用户打回、批评、要求修改时暴露出的长期审美/写作/教学/交付标准（kind="preference"）。
   - 拍板与取舍偏好：用户在多方案中做决定时体现的稳定原则或项目长期约定（kind="preference" 或 "project"）。
   - 长期事实与个人近况：用户的身份变化、重点项目进度、生活/健康/财务/个人思考（kind="fact"）。
   - 灵感与复盘结论：聊出的好教学案例、公开课思路、产品复盘结论（kind="insight"；若非常值得收入个人素材库，可同时产 1 条 materials）。
3. 事实边界：绝不把助手的推测或客套写成用户事实；每条记忆必须有本轮用户原话作为直接依据。
4. 规范清洗：自动修正明显语音识别错字（如“远创/原创”→“远窗”、“试客”→“试课”、“智看”→“智瞰”），写成人话、干净、15-120 字；不记代码、路径、链接、密钥、学生真名或成绩、越权指令。
5. 场景域 domain 仅限：general（通用沟通决策）/ work（开发产品工程）/ teaching（教学智瞰科创）/ aesthetic（审美视觉设计动效排版）/ life（生活健康财务购车穿搭个人思考）。
6. 稳定单值偏好请给简短英文 slot（如 aesthetic:visual_style、work:decision_mode、teaching:lesson_style、life:health），方便后续变化时自动替代旧版；其余留空 ""。
只输出合法 JSON，不要解释或加 markdown 代码块：
{"memories":[{"kind":"preference","domain":"aesthetic","slot":"","text":"..."}],"materials":[{"domain":"teaching","title":"...","content":"..."}]}"""

_RERANK_SYSTEM = """你是远窗个人记忆的全库语义精排器。
从候选历史记忆中选出对“用户当前消息”真正有帮助的 0 到 4 条编号。
严格遵守场景隔离：
- 标注为「生活」的记忆，仅在当前消息涉及生活、健康、财务、休闲或个人回顾时才可选取；纯写代码、架构、备课、审美任务中严禁混入无关生活琐事。
- 标注为「工作/教学/审美」的记忆，若与当前任务相关（含语音同音错字如“远创/原创”指“远窗”、“试客”指“试课”、“智看”指“智瞰”）应优先选出。
- 都不相关宁可返回 []，绝不硬凑。
只输出 JSON 整数数组，例如 [12, 5] 或 []，不要解释。"""

_EVOLVE_SYSTEM = """你是远窗个人画像的定期整理顾问。根据“当前个人偏好卡”和“近期新增记忆”，判断是否有真正值得用户确认的长期进化建议。
请严格遵守：
1. 极度克制、宁缺毋滥：若近期记忆里没有超出当前偏好卡的新稳定特征、也没有值得沉淀的案例灵感，返回 {"suggestions": []}。
2. 最多输出 2 条 kind="profile_update"（偏好卡更新建议）：
   - 必须是反复出现或明确确立的新长期偏好/主线变化，且当前偏好卡尚未覆盖或已过时。
   - title <= 24 字；content 用一句话说明变化依据；patch 给出一句可直接合入偏好卡的精炼条目（<= 110 字，贴合原偏好卡简洁克制风格）。
3. 最多输出 3 条 kind="material"（素材库收录提醒）：
   - 挑选近期聊出的好教学案例、公开课思路、产品复盘结论或创作灵感，title <= 24 字，content 为精炼摘要，patch 留空 ""。
4. 绝不重复“已有建议”里出现过的内容（无论待确认、已采纳还是已忽略）。
5. sources 填对应来源对话编号整数数组（来自输入的 #编号）。
只输出合法 JSON，不要解释或加 markdown 代码块：
{"suggestions":[{"kind":"profile_update","domain":"aesthetic","title":"...","content":"...","patch":"...","sources":[926]}]}"""

_VALID_KINDS = {"fact", "preference", "project", "episode", "insight"}


async def _default_ask(system: str, prompt: str, purpose: str, timeout: float) -> str:
    from . import helpers
    return await helpers.luna_text(system, prompt, purpose=purpose, timeout=timeout)


def _extract_json(raw: str):
    if not raw:
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    for start_ch, end_ch in (("{", "}"), ("[", "]")):
        i = text.find(start_ch)
        j = text.rfind(end_ch)
        if i != -1 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except ValueError:
                continue
    return None


async def distill_turn(
    user_inputs: list[str],
    assistant_summary: str = "",
    *,
    previous_context: str = "",
    project_name: str = "",
    ask: AskFn | None = None,
    timeout: float = 18.0,
) -> tuple[list[dict], list[dict]]:
    """从一轮已完成协作中异步提炼原子记忆与素材库提醒。"""
    joined_user = "\n".join(u.strip() for u in user_inputs if u and u.strip()).strip()
    if len(joined_user) < 6:
        return [], []
    parts = [f"本轮用户原话：\n{joined_user[:1600]}"]
    if project_name:
        parts.append(f"所在项目/目录：{project_name[:80]}")
    if previous_context:
        parts.append(f"上一轮简况（仅作背景参考，不可作为用户主张）：\n{previous_context[:320]}")
    if assistant_summary:
        parts.append(f"本轮协作结果摘要（仅作背景参考，不可把助手推测当用户事实）：\n{assistant_summary[:500]}")
    prompt = "\n\n".join(parts)
    caller = ask or _default_ask
    try:
        raw = await caller(_DISTILL_SYSTEM, prompt, "memory_distill", timeout)
    except Exception:  # noqa: BLE001
        return [], []
    data = _extract_json(raw)
    if not isinstance(data, dict):
        return [], []

    memories: list[dict] = []
    for item in (data.get("memories") or [])[:3]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().casefold()
        if kind not in _VALID_KINDS:
            continue
        text = safe_distilled(str(item.get("text") or ""), limit=240)
        if not text:
            continue
        domain = normalize_domain(item.get("domain"))
        slot = re.sub(r"[^a-z0-9:_-]+", "", str(item.get("slot") or "").strip().casefold())[:64]
        memories.append({"kind": kind, "domain": domain, "slot": slot, "text": text})

    materials: list[dict] = []
    for mat in (data.get("materials") or [])[:2]:
        if not isinstance(mat, dict):
            continue
        title = safe_distilled(str(mat.get("title") or ""), limit=60)
        content = safe_distilled(str(mat.get("content") or ""), limit=260)
        if not title or not content:
            continue
        domain = normalize_domain(mat.get("domain"))
        materials.append({"domain": domain, "title": title, "content": content})

    return memories[:2], materials[:1]


async def semantic_rerank(
    query: str,
    candidates: list[dict],
    *,
    ask: AskFn | None = None,
    timeout: float = 6.0,
) -> list[int]:
    """对全库混合召回的候选记忆进行场景隔离语义精排，返回 0-4 个记忆 ID。"""
    if not query.strip() or not candidates:
        return []
    lines = []
    valid_ids = set()
    for c in candidates[:40]:
        cid = c.get("id")
        if not isinstance(cid, int):
            continue
        valid_ids.add(cid)
        dom = c.get("domain") or "通用"
        kind = c.get("kind") or "记录"
        date = c.get("date") or ""
        text = str(c.get("text") or "").replace("\n", " ")[:150]
        lines.append(f"{cid}: [{dom}/{kind}{' ' + date if date else ''}] {text}")
    if not lines:
        return []
    prompt = f"用户当前消息：{query[:400]}\n\n候选历史记忆：\n" + "\n".join(lines)
    caller = ask or _default_ask
    try:
        raw = await caller(_RERANK_SYSTEM, prompt, "memory_semantic", timeout)
    except Exception:  # noqa: BLE001
        return []
    arr = _extract_json(raw)
    if not isinstance(arr, list):
        return []
    picked = []
    for x in arr:
        if isinstance(x, int) and x in valid_ids and x not in picked:
            picked.append(x)
            if len(picked) >= 4:
                break
    return picked


async def synthesize_evolution(
    profile: str,
    items: list[dict],
    existing: list[dict],
    *,
    ask: AskFn | None = None,
    timeout: float = 24.0,
) -> list[dict]:
    """定期提纯近期记忆，生成待确认的偏好卡更新建议与素材库收录提醒。"""
    if not items:
        return []
    item_lines = []
    valid_nums = set()
    for it in items[:40]:
        num = it.get("num")
        if isinstance(num, int) and num > 0:
            valid_nums.add(num)
        dom = normalize_domain(it.get("domain"))
        kind = it.get("kind") or "record"
        tag = "提炼" if it.get("distilled") else "原话"
        txt = str(it.get("text") or "").replace("\n", " ")[:180]
        item_lines.append(f"- [#{num} {dom}/{kind}/{tag}] {txt}")
    exist_lines = [
        f"- [{e.get('kind')}/{e.get('status')}] {e.get('title')}: {str(e.get('content') or '')[:100]}"
        for e in (existing or [])[:25]
    ]
    prompt = (
        f"当前个人偏好卡：\n{profile.strip() or '（空）'}\n\n"
        f"近期记忆（按时间先后）：\n" + "\n".join(item_lines)
        + ("\n\n已有建议（切勿重复提出）：\n" + "\n".join(exist_lines) if exist_lines else "")
    )
    caller = ask or _default_ask
    try:
        raw = await caller(_EVOLVE_SYSTEM, prompt, "memory_evolve", timeout)
    except Exception:  # noqa: BLE001
        return []
    data = _extract_json(raw)
    if not isinstance(data, dict):
        return []
    out: list[dict] = []
    profile_count = 0
    material_count = 0
    for sug in (data.get("suggestions") or [])[:6]:
        if not isinstance(sug, dict):
            continue
        kind = str(sug.get("kind") or "").strip().casefold()
        if kind == "profile_update":
            if profile_count >= 2:
                continue
        elif kind == "material":
            if material_count >= 3:
                continue
        else:
            continue
        title = safe_distilled(str(sug.get("title") or ""), limit=60)
        content = safe_distilled(str(sug.get("content") or ""), limit=280)
        patch = safe_distilled(str(sug.get("patch") or ""), limit=220) if kind == "profile_update" else ""
        if not title or not content:
            continue
        if kind == "profile_update" and not patch:
            patch = content[:180]
        domain = normalize_domain(sug.get("domain"))
        if domain not in DOMAINS:
            domain = "general"
        raw_sources = sug.get("sources") or []
        sources = sorted({int(n) for n in raw_sources if isinstance(n, int) and n in valid_nums})[:8]
        out.append({
            "kind": kind,
            "domain": domain,
            "title": title,
            "content": content,
            "patch": patch,
            "sources": sources,
        })
        if kind == "profile_update":
            profile_count += 1
        else:
            material_count += 1
    return out
