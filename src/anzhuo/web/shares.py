"""只读对话分享快照：按轮次脱敏导出静态阅读页，可选同步到外网静态目录，支持随时撤销。"""
from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import mimetypes
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from aiohttp import web

from .. import engines, thread
from ..engines.base import strip_handoff
from ..engines.claude import NOISE
from .common import display_model

log = logging.getLogger(__name__)

SHARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,32}$")
ASSET_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+\.(?:jpg|jpeg|png|webp|gif)$")
REMOTE_SHARES_DIR = "/var/www/anzhuo-shares"
_MEMORY_PREFIX_RE = re.compile(r"^【远窗个人记忆参考】[\s\S]*?用户本轮原话：\s*", re.M)
_LOCAL_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:file://[^)]+|/(?:Users|private|tmp|var|Volumes|opt)/[^)\s]+)\)", re.I)
_LOCAL_RAW_PATH_RE = re.compile(r"(?:file://(?:localhost)?)?/(?:Users|private|tmp|var|Volumes|opt)/[^\s`'\"<>)\]]+", re.I)

_LOGO_SVG = (
    '<svg viewBox="0 0 512 512" aria-hidden="true">'
    '<defs><linearGradient id="slsk" x1=".18" y1="0" x2=".92" y2="1">'
    '<stop offset="0%" stop-color="#10151c"/><stop offset="50%" stop-color="#1c2531"/>'
    '<stop offset="84%" stop-color="#334254"/><stop offset="100%" stop-color="#596c82"/>'
    '</linearGradient><linearGradient id="slpn" x1="0" y1="0" x2="1" y2=".92">'
    '<stop offset="0%" stop-color="#ffffff"/><stop offset="58%" stop-color="#f2f4f7"/>'
    '<stop offset="100%" stop-color="#dde3eb"/></linearGradient></defs>'
    '<rect width="512" height="512" rx="112" fill="url(#slsk)"/>'
    '<path d="M-16 -16 L246 40 C278 46.8 300 74.8 300 107.5 L300 404.5 '
    'C300 437.2 278 465.2 246 472 L-16 528 Z" fill="url(#slpn)"/></svg>'
)


def _sanitize_text(text: str, *, is_user: bool = False) -> str:
    """去掉个人记忆注入、交接标记与本机绝对路径，保留干净可读的正文。"""
    s = str(text or "")
    if is_user:
        s = _MEMORY_PREFIX_RE.sub("", s)
    else:
        s = strip_handoff(s)
    s = _LOCAL_MD_LINK_RE.sub(r"**\1**", s)
    s = _LOCAL_RAW_PATH_RE.sub(lambda m: Path(m.group(0).split("#", 1)[0]).name or "文件", s)
    return s.strip()


def _snippet(text: str, limit: int = 56) -> str:
    clean = re.sub(r"\s+", " ", re.sub(r"[#*`>\[\]()]", "", text or "")).strip()
    return clean[:limit] + ("…" if len(clean) > limit else "")


def _compress_image(raw: bytes, content_type: str, dest_dir: Path, stem: str) -> str:
    """大截图用 macOS sips 压成 1600px 以内的 JPEG，控制在 ~100-200KB；小图或无 sips 时原样保存。"""
    ext = (mimetypes.guess_extension((content_type or "").split(";")[0].strip()) or ".png").lower()
    if ext == ".jpe":
        ext = ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".png"
    # 已经很小（<=180KB）或动图直接原样保存
    if len(raw) <= 180 * 1024 or ext == ".gif" or not shutil.which("sips"):
        name = f"{stem}{ext}"
        (dest_dir / name).write_bytes(raw)
        return name
    out_name = f"{stem}.jpg"
    out_path = dest_dir / out_name
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(raw)
        tmp_path = Path(tmp.name)
    try:
        r = subprocess.run(
            ["sips", "-Z", "1600", "-s", "format", "jpeg", "-s", "formatOptions", "80",
             str(tmp_path), "--out", str(out_path)],
            capture_output=True, timeout=12,
        )
        if r.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            if out_path.stat().st_size < len(raw):
                return out_name
        out_path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        out_path.unlink(missing_ok=True)
    finally:
        tmp_path.unlink(missing_ok=True)
    fallback = f"{stem}{ext}"
    (dest_dir / fallback).write_bytes(raw)
    return fallback


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _safe_json_for_script(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def render_share_html(payload: dict) -> str:
    """生成独立、极简、高审美的只读分享静态页（零登录、支持深浅色、公式、流程图、代码与引用复制）。"""
    title = str(payload.get("title") or "远窗对话分享")
    turns = payload.get("turns") or []
    created = float(payload.get("created") or time.time())
    date_str = time.strftime("%Y年%-m月%-d日", time.localtime(created))
    desc = ""
    for t in turns:
        if t.get("user"):
            desc = _snippet(t["user"], 80)
            break
    if not desc and turns:
        desc = _snippet(turns[0].get("assistant", ""), 80)
    meta_parts = [date_str, f"{len(turns)} 轮对话"]
    models = []
    for t in turns:
        m = (t.get("model") or "").strip()
        if m and m not in models:
            models.append(m)
    if len(models) == 1:
        meta_parts.append(models[0])
    meta_line = " · ".join(meta_parts)
    noscript_blocks = []
    for t in turns:
        if t.get("user"):
            noscript_blocks.append(f"<p><strong>问：</strong>{html.escape(t['user'])}</p>")
        if t.get("assistant"):
            noscript_blocks.append(f"<div>{html.escape(t['assistant'])}</div>")
    data_json = _safe_json_for_script(payload)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<meta property="og:type" content="article">
<meta property="og:title" content="{html.escape(title)} · 远窗">
<meta property="og:description" content="{html.escape(desc or '来自远窗的只读对话快照')}">
<meta name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0b0d10" media="(prefers-color-scheme: dark)">
<title>{html.escape(title)} · 远窗</title>
<style>
:root{{
  --bg:#ffffff;--ink:#161b22;--mute:#636a75;--faint:#8c95a3;
  --line:rgba(15,23,42,.08);--card-border:rgba(0,0,0,.07);
  --you-bg:#f3f5f8;--code-bg:#f7f8fa;--table-head:#f5f7fa;
  --acc:#2b5ea8;--acc-soft:rgba(43,94,168,.10);--amber:#b86b00;--red:#c0392b;
  --ff:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;
}}
@media (prefers-color-scheme:dark){{
  :root{{
    --bg:#0b0d10;--ink:#e7ecf2;--mute:#98a0ab;--faint:#6f7885;
    --line:rgba(255,255,255,.08);--card-border:rgba(255,255,255,.09);
    --you-bg:#1a1f27;--code-bg:#14171c;--table-head:#171b22;
    --acc:#7ab0ff;--acc-soft:rgba(122,176,255,.14);--amber:#f0a848;--red:#ef6b63;
  }}
}}
*{{box-sizing:border-box}}
html,body{{margin:0;padding:0;background:var(--bg);color:var(--ink);font:16px/1.75 var(--ff);-webkit-font-smoothing:antialiased;text-size-adjust:100%}}
.wrap{{max-width:740px;margin:0 auto;padding:max(24px,env(safe-area-inset-top)) 20px calc(56px + env(safe-area-inset-bottom))}}
.top{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:24px}}
.brand{{display:inline-flex;align-items:center;gap:9px;font-size:14px;font-weight:600;color:var(--ink);letter-spacing:-.01em}}
.brand svg{{width:24px;height:24px;border-radius:6px;display:block;flex:none}}
.brand span.tag{{font-size:12px;font-weight:500;color:var(--mute);background:var(--code-bg);border:1px solid var(--card-border);padding:2px 8px;border-radius:999px}}
.top-copy{{
  display:inline-flex;align-items:center;gap:6px;height:34px;padding:0 13px;border-radius:999px;
  border:1px solid var(--card-border);background:var(--code-bg);color:var(--ink);
  font:500 13px/1 var(--ff);cursor:pointer;transition:transform .14s ease,background .15s ease;
}}
.top-copy:active{{transform:scale(.95)}}
.top-copy svg{{width:14px;height:14px;stroke:currentColor;fill:none;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}}
header.hero{{margin:0 0 28px;padding-bottom:20px;border-bottom:1px solid var(--line)}}
header.hero h1{{margin:0 0 8px;font-size:clamp(22px,4.5vw,28px);font-weight:650;line-height:1.32;letter-spacing:-.02em}}
header.hero .meta{{font-size:13.5px;color:var(--mute)}}
.thread{{display:flex;flex-direction:column;gap:26px}}
.turn{{display:flex;flex-direction:column;gap:18px}}
.you-wrap{{display:flex;flex-direction:column;align-items:flex-end;gap:8px}}
.you{{
  max-width:86%;background:var(--you-bg);border-radius:22px;padding:11px 17px;
  font-size:16px;line-height:1.64;white-space:pre-wrap;word-break:break-word;
}}
.imgs{{display:flex;flex-wrap:wrap;gap:8px}}
.you-wrap .imgs{{justify-content:flex-end;max-width:86%}}
.imgs img{{
  max-width:260px;max-height:260px;width:auto;height:auto;border-radius:14px;
  border:1px solid var(--card-border);cursor:zoom-in;display:block;object-fit:cover;
}}
.ai{{display:flex;flex-direction:column;gap:10px}}
.ai-meta{{font-size:12.5px;color:var(--faint)}}
.md{{font-size:16px;line-height:1.8;word-break:break-word}}
.md>:first-child{{margin-top:0}} .md>:last-child{{margin-bottom:0}}
.md p{{margin:0 0 .85em}}
.md h2{{font-size:1.32em;font-weight:650;line-height:1.34;margin:1.5em 0 .55em;letter-spacing:-.015em}}
.md h3{{font-size:1.15em;font-weight:600;line-height:1.4;margin:1.35em 0 .45em}}
.md h4{{font-size:1.04em;font-weight:600;margin:1.15em 0 .35em}}
.md h5{{font-size:.94em;font-weight:600;color:var(--mute);margin:1.1em 0 .3em}}
.md ul,.md ol{{margin:0 0 .95em;padding-left:1.4em}}
.md li{{margin:.32em 0;line-height:1.74}}
.md li.task{{list-style:none;margin-left:-1.2em;display:flex;align-items:flex-start;gap:8px}}
.md li.task .tbox{{width:16px;height:16px;margin-top:5px;border-radius:5px;border:1.5px solid var(--faint);display:inline-grid;place-items:center;font-size:11px;flex:none}}
.md li.task.done .tbox{{background:var(--acc);border-color:var(--acc);color:#fff}}
.md hr{{border:0;border-top:1px solid var(--line);margin:1.5em 0}}
.md a{{color:var(--acc);text-decoration:underline;text-underline-offset:3px}}
.md code{{font-family:var(--mono);font-size:.86em;background:var(--code-bg);box-shadow:inset 0 0 0 .5px var(--card-border);border-radius:6px;padding:1.5px 6px}}
.md blockquote{{
  position:relative;margin:.3em 0 1em;padding:12px 42px 12px 16px;border-radius:14px;
  background:var(--code-bg);box-shadow:inset 0 0 0 1px var(--card-border);color:var(--mute);line-height:1.68;
}}
.md .cw{{position:relative;margin:.3em 0 1.05em}}
.md pre,.md details.code{{border-radius:14px;background:var(--code-bg);box-shadow:inset 0 0 0 1px var(--card-border)}}
.md pre{{margin:0;padding:14px 16px;font:13.5px/1.64 var(--mono);overflow-x:auto;white-space:pre;-webkit-overflow-scrolling:touch}}
.md .cw pre{{padding-top:36px}}
.md .clang-pill{{position:absolute;top:10px;left:16px;font:500 11.5px/1 var(--ff);color:var(--mute);text-transform:lowercase}}
.md details.code summary{{display:flex;align-items:center;gap:10px;padding:11px 14px;cursor:pointer;font:12.5px/1.5 var(--mono);color:var(--mute);list-style:none}}
.md details.code summary::-webkit-details-marker{{display:none}}
.md details.code summary span{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.md details.code summary em{{font-style:normal;margin-right:8px;color:var(--ink);font-weight:600}}
.md details.code pre{{border-radius:0 0 14px 14px;box-shadow:none;border-top:1px solid var(--line)}}
.cpy{{
  position:absolute;top:6px;right:6px;z-index:1;width:28px;height:28px;border-radius:8px;border:0;
  background:transparent;color:var(--mute);display:grid;place-items:center;cursor:pointer;opacity:.75;
  transition:opacity .15s,background .15s,color .15s;
}}
details.code summary .cpy{{position:static;flex:none}}
.cpy svg{{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}}
.cpy:hover,.cpy:active,.cpy.done{{opacity:1;background:var(--line);color:var(--ink)}}
.cpy.done{{color:var(--acc)}}
.md .tw{{margin:.35em 0 1.1em;border-radius:14px;overflow-x:auto;border:1px solid var(--card-border)}}
.md table{{width:max-content;min-width:100%;border-collapse:collapse;font-size:.92em;line-height:1.58}}
.md th{{background:var(--table-head);font-weight:600;padding:10px 14px;border-bottom:1px solid var(--card-border);text-align:left;white-space:nowrap}}
.md td{{padding:10px 14px;border-bottom:1px solid var(--line)}}
.md tr:last-child td{{border-bottom:0}}
.md .callout{{margin:.35em 0 1.05em;padding:12px 16px;border-radius:14px;background:var(--code-bg);box-shadow:inset 0 0 0 1px var(--card-border)}}
.md .callout-hd{{font-size:13px;font-weight:600;margin-bottom:4px;color:var(--acc)}}
.md .callout-warning .callout-hd{{color:var(--amber)}}
.md .callout-caution .callout-hd{{color:var(--red)}}
.md .math-block{{margin:1.1em 0;overflow-x:auto;text-align:center}}
.md .mermaid-box{{margin:.4em 0 1.1em;border-radius:16px;border:1px solid var(--card-border);overflow:hidden}}
.md .mermaid-bar{{display:flex;justify-content:space-between;align-items:center;padding:8px 14px;background:var(--table-head);border-bottom:1px solid var(--card-border);font-size:12.5px;color:var(--mute)}}
.md .mermaid-stage{{padding:16px;overflow-x:auto;text-align:center}}
footer.foot{{margin-top:44px;padding-top:18px;border-top:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:13px;color:var(--faint)}}
.lb{{position:fixed;inset:0;z-index:50;background:rgba(0,0,0,.84);display:grid;place-items:center;padding:20px;cursor:zoom-out}}
.lb img{{max-width:100%;max-height:100%;border-radius:12px;box-shadow:0 16px 48px rgba(0,0,0,.5)}}
.toast{{position:fixed;left:50%;bottom:28px;transform:translateX(-50%);background:#161b22;color:#fff;padding:8px 16px;border-radius:999px;font-size:13.5px;z-index:60;box-shadow:0 8px 24px rgba(0,0,0,.22)}}
@media (prefers-color-scheme:dark){{.toast{{background:#f3f4f6;color:#111318}}}}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div class="brand">{_LOGO_SVG}<span>远窗</span><span class="tag">只读分享</span></div>
    <button type="button" class="top-copy" id="copyLink"><svg viewBox="0 0 24 24"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg><span>复制链接</span></button>
  </div>
  <header class="hero">
    <h1>{html.escape(title)}</h1>
    <div class="meta">{html.escape(meta_line)}</div>
  </header>
  <main class="thread" id="thread"><noscript>{"".join(noscript_blocks)}</noscript></main>
  <footer class="foot">
    <span>由 远窗 分享 · 只读快照</span>
    <span>{html.escape(date_str)}</span>
  </footer>
</div>
<script id="share-data" type="application/json">{data_json}</script>
<script>
(() => {{
  const data = JSON.parse(document.getElementById('share-data').textContent);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
  const ICON_COPY = '<svg viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2.5"/><path d="M15 9V6.5A2.5 2.5 0 0 0 12.5 4h-6A2.5 2.5 0 0 0 4 6.5v6A2.5 2.5 0 0 0 6.5 15H9"/></svg>';
  const ICON_OK = '<svg viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>';
  const CPY_BTN = '<button type="button" class="cpy" aria-label="复制">' + ICON_COPY + '</button>';
  const CALLOUT = {{note:'说明',tip:'提示',important:'重点',warning:'注意',caution:'警告'}};
  function md(src) {{
    const lines = esc(src).split('\\n'), out = [];
    const inline = t => {{
      const slots = [], stash = h => '\\u0000S' + (slots.push(h) - 1) + '\\u0000';
      let s = t.replace(/`([^`\\n]+)`/g, (_, c) => stash('<code>' + c + '</code>'));
      s = s.replace(/\\\\\\((.+?)\\\\\\)/g, (m, e) => e.trim() ? stash('<span class="math-inline" data-tex="' + e.trim() + '">' + e.trim() + '</span>') : m);
      s = s.replace(/(^|[^\\\\$])\\$([^\\s$](?:[^$\\n]*?[^\\s$])?)\\$(?!\\d)/g, (m, pre, e) => {{
        if (/^\\d+(?:[.,]\\d+)?$/.test(e) || (e.includes(' ') && !/[\\\\^_{{}}=+\\-*/<>()a-zA-Z]/.test(e))) return m;
        return pre + stash('<span class="math-inline" data-tex="' + e + '">' + e + '</span>');
      }});
      s = s.replace(/\\*\\*(.+?)\\*\\*/g, '<b>$1</b>')
        .replace(/(^|[^*])\\*([^\\s*](?:[^*\\n]*?[^\\s*])?)\\*(?!\\*)/g, '$1<em>$2</em>')
        .replace(/~~([^~\\n]+?)~~/g, '<del>$1</del>')
        .replace(/\\[([^\\]]+)\\]\\((https?:\\/\\/[^)\\s]+)\\)/gi, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      return s.replace(/\\u0000S(\\d+)\\u0000/g, (_, i) => slots[+i]);
    }};
    let para = [], list = [], tbl = [], code = null, codeLang = '', quote = [], math = null, mathEnd = null;
    const pushMath = arr => {{ const tex = arr.join('\\n').trim(); if (tex) out.push('<div class="math-block" data-tex="' + tex + '">' + tex + '</div>'); }};
    const endPara = () => {{ if (para.length) out.push('<p>' + para.map(inline).join('<br>') + '</p>'); para = []; }};
    const renderList = (items, start = 0, min = 0) => {{
      let i = start, tag = items[i].t, h = '<' + tag + '>';
      while (i < items.length) {{
        const cur = items[i];
        if (cur.indent < min) break;
        if (cur.indent > min) {{ const sub = renderList(items, i, cur.indent); h = h.replace(/<\\/li>$/, sub.h + '</li>'); i = sub.next; continue; }}
        if (cur.t !== tag) {{ h += '</' + tag + '><' + cur.t + '>'; tag = cur.t; }}
        const tm = cur.text.match(/^\\[([ xX])\\]\\s+(.*)$/);
        if (tm) {{ const d = tm[1].toLowerCase() === 'x'; h += '<li class="task' + (d ? ' done' : '') + '"><span class="tbox">' + (d ? '✓' : '') + '</span><span>' + inline(tm[2]) + '</span></li>'; }}
        else h += '<li>' + inline(cur.text) + '</li>';
        i++;
      }}
      return {{h: h + '</' + tag + '>', next: i}};
    }};
    const endList = () => {{ if (list.length) out.push(renderList(list, 0, list[0].indent).h); list = []; }};
    const endTbl = () => {{
      if (!tbl.length) return;
      const rows = tbl.filter(r => !/^\\|\\s*:?-{2,}/.test(r)).map(r => r.replace(/^\\||\\|$/g, '').split('|'));
      out.push('<div class="tw"><table>' + rows.map((r, i) => '<tr>' + r.map(c => '<' + (i ? 'td' : 'th') + '>' + inline(c.trim()) + '</' + (i ? 'td' : 'th') + '>').join('') + '</tr>').join('') + '</table></div>');
      tbl = [];
    }};
    const endQuote = () => {{
      if (!quote.length) return;
      const cm = quote[0].match(/^\\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\\]\\s*(.*)$/i);
      if (cm) {{
        const k = cm[1].toLowerCase(), body = [cm[2], ...quote.slice(1)].filter((x, i) => i > 0 || x);
        out.push('<div class="callout callout-' + k + '"><div class="callout-hd">' + (CALLOUT[k] || '说明') + '</div>' + (body.length ? '<div>' + body.map(inline).join('<br>') + '</div>' : '') + '</div>');
      }} else {{
        out.push('<blockquote>' + CPY_BTN + '<div class="bq-bd">' + quote.map(inline).join('<br>') + '</div></blockquote>');
      }}
      quote = [];
    }};
    const endAll = () => {{ endPara(); endList(); endTbl(); endQuote(); }};
    const pre = (c, lang) => {{
      const body = c.join('\\n');
      if (lang === 'mermaid') return '<div class="mermaid-box" data-mermaid="' + body + '"><div class="mermaid-bar"><span>流程图</span></div><div class="mermaid-stage"><pre>' + body + '</pre></div></div>';
      const first = (c[0] || '').trim().slice(0, 60) || '代码';
      if (c.length > 10) return '<details class="code"><summary><span>' + (lang ? '<em>' + lang + '</em>' : '') + first + '</span><small>' + c.length + ' 行</small>' + CPY_BTN + '</summary><pre>' + body + '</pre></details>';
      return '<div class="cw">' + (lang ? '<span class="clang-pill">' + lang + '</span>' : '') + CPY_BTN + '<pre>' + body + '</pre></div>';
    }};
    for (const l of lines) {{
      if (code) {{ if (/^\\s*```/.test(l)) {{ out.push(pre(code, codeLang)); code = null; codeLang = ''; }} else code.push(l); continue; }}
      if (math) {{ if (mathEnd.test(l)) {{ const b = l.replace(mathEnd, '').trim(); if (b) math.push(b); pushMath(math); math = null; mathEnd = null; }} else math.push(l); continue; }}
      const f = l.match(/^\\s*```([a-zA-Z0-9_+-]*)/); if (f) {{ endAll(); code = []; codeLang = (f[1] || '').toLowerCase(); continue; }}
      const m1 = l.match(/^\\s*\\$\\$(.+)\\$\\$\\s*$/) || l.match(/^\\s*\\\\\\[(.+)\\\\\\]\\s*$/); if (m1) {{ endAll(); pushMath([m1[1]]); continue; }}
      if (/^\\s*\\$\\$\\s*$/.test(l)) {{ endAll(); math = []; mathEnd = /\\$\\$\\s*$/; continue; }}
      if (/^\\s*\\\\\\[\\s*$/.test(l)) {{ endAll(); math = []; mathEnd = /\\\\\\]\\s*$/; continue; }}
      if (/^\\s*\\|.*\\|\\s*$/.test(l)) {{ endPara(); endList(); endQuote(); tbl.push(l.trim()); continue; }}
      endTbl();
      if (!l.trim()) {{ endPara(); endQuote(); continue; }}
      if (/^\\s*-{{3,}}\\s*$/.test(l)) {{ endAll(); out.push('<hr>'); continue; }}
      const h = l.match(/^(#{{1,4}})\\s+(.*)/); if (h) {{ endAll(); const lv = Math.min(5, h[1].length + 1); out.push('<h' + lv + '>' + inline(h[2]) + '</h' + lv + '>'); continue; }}
      const q = l.match(/^&gt;\\s?(.*)/); if (q) {{ endPara(); endList(); quote.push(q[1]); continue; }}
      const u = l.match(/^(\\s*)[-*•]\\s+(.*)/), o = l.match(/^(\\s*)\\d+[.、)]\\s+(.*)/);
      if (u || o) {{ endPara(); endQuote(); const m = u || o, ind = Math.floor(m[1].replace(/\\t/g, '  ').length / 2); list.push({{indent: ind, t: u ? 'ul' : 'ol', text: m[2]}}); continue; }}
      if (list.length && /^\\s{{2,}}\\S/.test(l)) {{ list[list.length - 1].text += '<br>' + l.trim(); continue; }}
      endList(); endQuote(); para.push(l);
    }}
    if (code) out.push(pre(code, codeLang));
    if (math) pushMath(math);
    endAll();
    return out.join('');
  }}
  const root = document.getElementById('thread');
  root.innerHTML = (data.turns || []).map(t => {{
    const uImgs = (t.user_imgs || []).length ? '<div class="imgs">' + t.user_imgs.map(s => '<img src="' + esc(s) + '" loading="lazy" alt="附图">').join('') + '</div>' : '';
    const uPart = (t.user || uImgs) ? '<div class="you-wrap">' + uImgs + (t.user ? '<div class="you">' + esc(t.user) + '</div>' : '') + '</div>' : '';
    const aImgs = (t.assistant_imgs || []).length ? '<div class="imgs">' + t.assistant_imgs.map(s => '<img src="' + esc(s) + '" loading="lazy" alt="配图">').join('') + '</div>' : '';
    const aPart = (t.assistant || aImgs) ? '<div class="ai">' + aImgs + (t.assistant ? '<div class="md">' + md(t.assistant) + '</div>' : '') + (t.model ? '<div class="ai-meta">' + esc(t.model) + '</div>' : '') + '</div>' : '';
    return '<section class="turn">' + uPart + aPart + '</section>';
  }}).join('');
  function toast(msg) {{
    const el = document.createElement('div'); el.className = 'toast'; el.textContent = msg;
    document.body.appendChild(el); setTimeout(() => el.remove(), 1800);
  }}
  document.getElementById('copyLink').onclick = () => {{
    navigator.clipboard.writeText(location.href).then(() => toast('链接已复制'), () => toast('复制失败'));
  }};
  document.addEventListener('click', e => {{
    const b = e.target.closest('.cpy');
    if (b) {{
      e.preventDefault(); e.stopPropagation();
      const box = b.closest('.cw, details.code, blockquote'); if (!box) return;
      const pre = box.querySelector('pre');
      const txt = pre ? pre.textContent : (((box.querySelector('.bq-bd') || box).innerText || '').trim());
      navigator.clipboard.writeText(txt).then(() => {{
        b.innerHTML = ICON_OK; b.classList.add('done');
        setTimeout(() => {{ b.innerHTML = ICON_COPY; b.classList.remove('done'); }}, 1500);
      }}, () => toast('复制失败'));
      return;
    }}
    const img = e.target.closest('.imgs img');
    if (img) {{
      const lb = document.createElement('div'); lb.className = 'lb';
      lb.innerHTML = '<img src="' + esc(img.src) + '" alt="">';
      lb.onclick = () => lb.remove();
      document.body.appendChild(lb);
    }}
  }});
  if (root.querySelector('.math-inline, .math-block')) {{
    const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = 'https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css'; document.head.appendChild(l);
    const s = document.createElement('script'); s.src = 'https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js';
    s.onload = () => root.querySelectorAll('.math-inline, .math-block').forEach(el => {{
      try {{ window.katex.render(el.dataset.tex || el.textContent, el, {{displayMode: el.classList.contains('math-block'), throwOnError: false}}); }} catch (_) {{}}
    }});
    document.head.appendChild(s);
  }}
  if (root.querySelector('.mermaid-box')) {{
    const s = document.createElement('script'); s.src = 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js';
    s.onload = async () => {{
      const dark = matchMedia('(prefers-color-scheme:dark)').matches;
      window.mermaid.initialize({{startOnLoad: false, theme: dark ? 'dark' : 'default'}});
      let idx = 0;
      for (const box of root.querySelectorAll('.mermaid-box')) {{
        try {{
          const {{svg}} = await window.mermaid.render('sm-' + (++idx), box.dataset.mermaid || '');
          box.querySelector('.mermaid-stage').innerHTML = svg;
        }} catch (_) {{}}
      }}
    }};
    document.head.appendChild(s);
  }}
}})();
</script>
</body>
</html>
"""


class SharesMixin:
    def _shares_dir(self) -> Path:
        return self.store_path.parent / "shares"

    def _shares_meta_path(self) -> Path:
        return self.store_path.parent / "shares.json"

    def _load_shares(self) -> dict[str, dict]:
        try:
            data = json.loads(self._shares_meta_path().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _save_shares(self, shares: dict[str, dict]) -> None:
        p = self._shares_meta_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(shares, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    def _share_public_url(self, sid: str) -> str:
        if self.base:
            return f"{self.base}/s/{sid}"
        return f"{self.web_prefix}/s/{sid}"

    def _sync_share_remote(self, sid: str, local_dir: Path) -> bool:
        host = getattr(self, "watch_host", "") or ""
        if not host or not SHARE_ID_RE.fullmatch(sid):
            return False
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for item in sorted(local_dir.rglob("*")):
                if item.is_file():
                    tf.add(item, arcname=str(item.relative_to(local_dir)))
        remote_dir = f"{REMOTE_SHARES_DIR}/{sid}"
        cmd = [
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
            host, f"mkdir -p {remote_dir} && tar -xf - -C {remote_dir}",
        ]
        try:
            r = subprocess.run(cmd, input=buf.getvalue(), capture_output=True, timeout=25)
            if r.returncode != 0:
                log.warning("同步分享快照 %s 到 %s 失败: %s", sid, host, r.stderr.decode(errors="ignore").strip()[:200])
                return False
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("同步分享快照 %s 异常: %s", sid, exc)
            return False

    def _delete_share_remote(self, sid: str) -> bool:
        host = getattr(self, "watch_host", "") or ""
        if not host or not SHARE_ID_RE.fullmatch(sid):
            return False
        remote_dir = f"{REMOTE_SHARES_DIR}/{sid}"
        cmd = [
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
            host, f"rm -rf {remote_dir}",
        ]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=15)
            return r.returncode == 0
        except Exception:  # noqa: BLE001
            return False

    async def _prune_expired_shares(self) -> dict[str, dict]:
        shares = self._load_shares()
        now = time.time()
        expired = [sid for sid, meta in shares.items() if meta.get("expires_at") and float(meta["expires_at"]) <= now]
        if not expired:
            return shares
        for sid in expired:
            shares.pop(sid, None)
            shutil.rmtree(self._shares_dir() / sid, ignore_errors=True)
            await asyncio.to_thread(self._delete_share_remote, sid)
        self._save_shares(shares)
        return shares

    async def _resolve_share_image(self, url: str, sessions_by_num: dict[int, object]) -> tuple[bytes, str] | None:
        """根据前端图片 URL 读取原始字节，供压缩后写入静态快照。"""
        m_u = re.search(r"/api/uimg/(\d+)/([^/]+)/(\d+)$", url or "")
        if m_u:
            num, uuid, k = int(m_u.group(1)), m_u.group(2), m_u.group(3)
            s = sessions_by_num.get(num) or (self.bridge.registry.get(num) if self.bridge else None)
            if not s:
                return None
            ref = f"{uuid}/{k}"
            if engines.get(s.engine).history == "records":
                return await asyncio.to_thread(self._record_image, s.num, ref)
            if s.claude_id:
                return await asyncio.to_thread(thread.user_image, s.claude_id, s.cwd, ref)
            return None
        m_t = re.search(r"/t/([^/]+)/img/(\d+)$", url or "")
        if m_t:
            tid, idx = m_t.group(1), int(m_t.group(2))
            r = self._turn(tid)
            if not r:
                return None
            p = self._attachments(r, "images").get(idx)
            if not p or not p.is_file():
                return None
            ctype = mimetypes.guess_type(p.name)[0] or "image/png"
            return (await asyncio.to_thread(p.read_bytes), ctype)
        return None

    async def _collect_share_turns(self, num: int) -> tuple[str, list[dict], dict[int, object]]:
        b = self.bridge
        s = b.registry.get(num)
        if not s:
            raise web.HTTPNotFound()
        latest = self._relay_latest(s)
        chain = self._relay_chain(latest)
        by_num = {cur.num: cur for cur in chain}
        raw_items: list[dict] = []
        for cur in chain:
            raw_items.extend(await self._saved_items(cur, full=True))
        turns: list[dict] = []
        cur_turn: dict | None = None
        for it in raw_items:
            who = it.get("who")
            if who == "you":
                if cur_turn is not None:
                    turns.append(cur_turn)
                cur_turn = {
                    "user": _sanitize_text(it.get("text", ""), is_user=True),
                    "user_img_urls": list(it.get("imgs") or []),
                    "assistant": "",
                    "assistant_img_urls": [],
                    "model": "",
                    "ts": it.get("ts") or 0,
                }
            elif who == "claude":
                text = _sanitize_text(it.get("text", ""), is_user=False)
                if NOISE.match(text) and not (it.get("images") or []):
                    continue
                if cur_turn is None:
                    cur_turn = {"user": "", "user_img_urls": [], "assistant": "", "assistant_img_urls": [], "model": "", "ts": it.get("ts") or 0}
                if cur_turn["assistant"]:
                    cur_turn["assistant"] += "\n\n" + text
                else:
                    cur_turn["assistant"] = text
                cur_turn["assistant_img_urls"].extend(list(it.get("images") or []))
                if it.get("model"):
                    cur_turn["model"] = display_model(it["model"])
                if not cur_turn["ts"] and it.get("ts"):
                    cur_turn["ts"] = it["ts"]
        if cur_turn is not None:
            turns.append(cur_turn)
        turns = [t for t in turns if t["user"] or t["assistant"] or t["user_img_urls"] or t["assistant_img_urls"]]
        for i, t in enumerate(turns):
            t["index"] = i
        return chain[0].name or f"对话 #{num}", turns, by_num

    async def _api_share_preview(self, request: web.Request) -> web.Response:
        num = int(request.match_info["num"])
        title, turns, _ = await self._collect_share_turns(num)
        preview = [
            {
                "index": t["index"],
                "user": _snippet(t["user"], 64),
                "assistant": _snippet(t["assistant"], 72),
                "has_images": bool(t["user_img_urls"] or t["assistant_img_urls"]),
                "model": t["model"],
                "ts": t["ts"],
            }
            for t in turns
        ]
        return web.json_response({"num": num, "title": title, "turns": preview, "remote_enabled": bool(getattr(self, "watch_host", ""))})

    async def _api_shares_list(self, request: web.Request) -> web.Response:
        shares = await self._prune_expired_shares()
        owner = request.get("owner", "admin")
        admin = self.role(request.get("acct", "")) == "admin"
        items = [meta for meta in shares.values() if admin or meta.get("owner") == owner]
        items.sort(key=lambda x: float(x.get("created") or 0), reverse=True)
        total_bytes = sum(int(x.get("bytes") or 0) for x in items)
        return web.json_response({
            "shares": items,
            "total_bytes": total_bytes,
            "remote_enabled": bool(getattr(self, "watch_host", "")),
        })

    async def _api_shares_create(self, request: web.Request) -> web.Response:
        if not self._same_origin(request):
            raise web.HTTPForbidden()
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"ok": False, "error": "参数格式不对"}, status=400)
        num = int(body.get("num") or 0)
        owner = request.get("owner", "admin")
        s = self.bridge.registry.get(num) if (self.bridge and num) else None
        if not s or (s.owner != owner and self.role(request.get("acct", "")) != "admin"):
            raise web.HTTPNotFound()
        default_title, turns, by_num = await self._collect_share_turns(num)
        if not turns:
            return web.json_response({"ok": False, "error": "这段对话还没有可分享的内容"}, status=400)
        raw_indices = body.get("indices")
        if isinstance(raw_indices, list):
            wanted = {int(i) for i in raw_indices if isinstance(i, int) or (isinstance(i, str) and i.isdigit())}
            selected = [t for t in turns if t["index"] in wanted]
        else:
            selected = turns
        if not selected:
            return web.json_response({"ok": False, "error": "请至少选择一轮对话"}, status=400)
        title = str(body.get("title") or "").strip()[:80] or default_title
        expires_days = body.get("expires_days", 0)
        try:
            days = int(expires_days or 0)
        except (TypeError, ValueError):
            days = 0
        now = time.time()
        expires_at = (now + days * 86400) if days > 0 else None

        sid = secrets.token_urlsafe(9).replace("_", "a").replace("-", "b")[:12]
        snap_dir = self._shares_dir() / sid
        assets_dir = snap_dir / "assets"
        snap_dir.mkdir(parents=True, exist_ok=True)
        img_counter = 0
        rendered_turns = []
        for t in selected:
            u_imgs = []
            for u in t["user_img_urls"]:
                got = await self._resolve_share_image(u, by_num)
                if got:
                    assets_dir.mkdir(parents=True, exist_ok=True)
                    img_counter += 1
                    fname = await asyncio.to_thread(_compress_image, got[0], got[1], assets_dir, f"img-{img_counter}")
                    u_imgs.append(f"/s/{sid}/assets/{fname}" if not self.web_prefix else f"{self.web_prefix}/s/{sid}/assets/{fname}")
            a_imgs = []
            for u in t["assistant_img_urls"]:
                got = await self._resolve_share_image(u, by_num)
                if got:
                    assets_dir.mkdir(parents=True, exist_ok=True)
                    img_counter += 1
                    fname = await asyncio.to_thread(_compress_image, got[0], got[1], assets_dir, f"img-{img_counter}")
                    a_imgs.append(f"/s/{sid}/assets/{fname}" if not self.web_prefix else f"{self.web_prefix}/s/{sid}/assets/{fname}")
            rendered_turns.append({
                "user": t["user"],
                "user_imgs": u_imgs,
                "assistant": t["assistant"],
                "assistant_imgs": a_imgs,
                "model": t["model"],
                "ts": t["ts"],
            })

        payload = {"id": sid, "title": title, "created": now, "turns": rendered_turns}
        html_doc = render_share_html(payload)
        (snap_dir / "index.html").write_text(html_doc, encoding="utf-8")
        size = _dir_size(snap_dir)
        synced = await asyncio.to_thread(self._sync_share_remote, sid, snap_dir)
        meta = {
            "id": sid,
            "session_num": num,
            "owner": owner,
            "title": title,
            "created": now,
            "expires_at": expires_at,
            "turn_count": len(rendered_turns),
            "bytes": size,
            "synced": synced,
            "url": self._share_public_url(sid),
        }
        shares = await self._prune_expired_shares()
        shares[sid] = meta
        self._save_shares(shares)
        return web.json_response({"ok": True, "share": meta})

    async def _api_shares_revoke(self, request: web.Request) -> web.Response:
        if not self._same_origin(request):
            raise web.HTTPForbidden()
        sid = request.match_info["sid"]
        if not SHARE_ID_RE.fullmatch(sid):
            raise web.HTTPNotFound()
        shares = self._load_shares()
        meta = shares.get(sid)
        owner = request.get("owner", "admin")
        admin = self.role(request.get("acct", "")) == "admin"
        if not meta or (not admin and meta.get("owner") != owner):
            raise web.HTTPNotFound()
        shares.pop(sid, None)
        self._save_shares(shares)
        shutil.rmtree(self._shares_dir() / sid, ignore_errors=True)
        await asyncio.to_thread(self._delete_share_remote, sid)
        return web.json_response({"ok": True})

    async def _share_public_page(self, request: web.Request) -> web.StreamResponse:
        sid = request.match_info["sid"]
        if not SHARE_ID_RE.fullmatch(sid):
            raise web.HTTPNotFound()
        shares = await self._prune_expired_shares()
        if sid not in shares:
            raise web.HTTPNotFound()
        p = self._shares_dir() / sid / "index.html"
        if not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "public, max-age=300"})

    async def _share_public_asset(self, request: web.Request) -> web.StreamResponse:
        sid = request.match_info["sid"]
        name = request.match_info["name"]
        if not SHARE_ID_RE.fullmatch(sid) or not ASSET_NAME_RE.fullmatch(name):
            raise web.HTTPNotFound()
        shares = await self._prune_expired_shares()
        if sid not in shares:
            raise web.HTTPNotFound()
        p = self._shares_dir() / sid / "assets" / name
        if not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "public, max-age=86400"})
