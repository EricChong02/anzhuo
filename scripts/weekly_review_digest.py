"""汇总最近 N 天远窗对话与双引擎消耗，输出结构化 Markdown 摘要供每周个人复盘使用。"""
from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from anzhuo.config import DATA_DIR
from anzhuo.value_report import _engine_key, _load_engine_snaps


def _short(text: str, n: int = 120) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def build_digest(data_dir: Path = DATA_DIR, days: int = 7, now: float | None = None) -> str:
    now = now or time.time()
    since = now - days * 86400
    sessions_path = data_dir / "sessions.json"
    sessions_raw = json.loads(sessions_path.read_text(encoding="utf-8")).get("sessions", {}) if sessions_path.exists() else {}
    sessions = {int(k): v for k, v in sessions_raw.items() if (v.get("owner") or "admin") == "admin"}

    turns_dir = data_dir / "turns"
    by_session: dict[int, list[dict]] = defaultdict(list)
    engine_turns = {"gpt": 0, "gemini": 0, "other": 0}
    total_errors = 0
    total_stopped = 0

    if turns_dir.is_dir():
        for p in turns_dir.glob("*.json"):
            try:
                if p.stat().st_mtime < since - 86400:
                    continue
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            started = float(rec.get("started") or 0)
            if started < since or started > now:
                continue
            if rec.get("schedule_id"):
                continue
            try:
                num = int(str(rec.get("id", "0-")).split("-")[0])
            except ValueError:
                continue
            if num not in sessions:
                continue
            by_session[num].append(rec)
            s_obj = type("S", (), {"engine": sessions[num].get("engine", "codex")})()
            ek = _engine_key(rec, {num: s_obj})
            engine_turns[ek if ek in ("gpt", "gemini") else "other"] += 1
            if rec.get("title") == "停下了":
                total_stopped += 1
            elif rec.get("error") or rec.get("title") == "出错了":
                total_errors += 1

    # 按项目归组
    groups: dict[str, list[dict]] = defaultdict(list)
    for num, recs in by_session.items():
        recs.sort(key=lambda r: float(r.get("started") or 0))
        s = sessions[num]
        proj = (s.get("task_group") or "").strip() or "未归类"
        files = []
        for r in recs:
            for fp in r.get("changed_files") or []:
                name = Path(fp).name
                if name not in files:
                    files.append(name)
        first_said = _short(recs[0].get("said") or recs[0].get("request") or "", 100)
        last_reply = _short(recs[-1].get("final_text") or "", 140)
        errs = sum(1 for r in recs if r.get("error") or r.get("title") == "出错了")
        groups[proj].append({
            "num": num,
            "name": s.get("name") or f"#{num}",
            "engine": s.get("engine") or "codex",
            "turns": len(recs),
            "errors": errs,
            "files": files[:8],
            "first": first_said,
            "last": last_reply,
            "updated": max(float(r.get("ended") or r.get("started") or 0) for r in recs),
        })

    # 读取双引擎周额度峰值
    es = _load_engine_snaps(data_dir)
    peaks = {}
    for k in ("gpt", "gemini"):
        vals = [p for t, p in es.get(k, []) if since <= t <= now]
        peaks[k] = f"{max(vals):.1f}%" if vals else "暂无读数"

    start_s = datetime.fromtimestamp(since).strftime("%Y-%m-%d")
    end_s = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    lines = [
        f"# 近 {days} 天远窗活动摘要（{start_s} ～ {end_s}）",
        "",
        "## 概览",
        f"- 活跃对话：{len(by_session)} 个，有效轮次：{sum(len(v) for v in by_session.values())} 轮",
        f"- 双引擎分布：GPT {engine_turns['gpt']} 轮（周额度峰值 {peaks['gpt']}） / Gemini {engine_turns['gemini']} 轮（周额度峰值 {peaks['gemini']}）",
        f"- 异常情况：出错 {total_errors} 轮，中途叫停 {total_stopped} 轮",
        "",
        "## 按项目汇总",
    ]
    if not groups:
        lines.append("- 这段时间没有记录到主账号对话。")
    for proj, items in sorted(groups.items(), key=lambda kv: -sum(x["turns"] for x in kv[1])):
        items.sort(key=lambda x: (-x["turns"], -x["updated"]))
        proj_turns = sum(x["turns"] for x in items)
        lines.append(f"\n### {proj}（{len(items)} 个对话，{proj_turns} 轮）")
        for it in items[:10]:
            fnote = f"，改动：{'、'.join(it['files'])}" if it["files"] else ""
            enote = f"，出错 {it['errors']} 次" if it["errors"] else ""
            lines.append(f"- #{it['num']}《{it['name']}》[{it['engine']} · {it['turns']}轮{enote}{fnote}]")
            if it["first"]:
                lines.append(f"  - 起因：{it['first']}")
            if it["last"]:
                lines.append(f"  - 最近结果：{it['last']}")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    print(build_digest(days=max(1, min(30, args.days))))


if __name__ == "__main__":
    main()
