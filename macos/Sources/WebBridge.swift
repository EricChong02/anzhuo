import Foundation
import WebKit

protocol WebBridgeDelegate: AnyObject {
    func webBridgeDidRequestWindowDrag()
    func webBridgeDidRequestWindowZoom()
    func webBridgeDidUpdateSnapshot(_ snapshot: WorkspaceSnapshot)
    func webBridgeDidTriggerNotification(num: Int, name: String, status: String, word: String, detail: String)
}

final class WebBridge: NSObject, WKScriptMessageHandler {
    static let handlerName = "remoteWindow"

    weak var delegate: WebBridgeDelegate?

    static var userScript: WKUserScript {
        WKUserScript(
            source: injectedJS,
            injectionTime: .atDocumentEnd,
            forMainFrameOnly: true
        )
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == Self.handlerName,
              let body = message.body as? [String: Any],
              let type = body["type"] as? String else { return }

        switch type {
        case "drag":
            delegate?.webBridgeDidRequestWindowDrag()
        case "zoom":
            delegate?.webBridgeDidRequestWindowZoom()
        case "snapshot":
            let awaiting = body["awaiting"] as? Int ?? 0
            let errors = body["errors"] as? Int ?? 0
            let running = body["running"] as? Int ?? 0
            let unread = body["unread"] as? Int ?? 0
            let activeNum = body["activeNum"] as? Int
            let rawItems = body["highlights"] as? [[String: Any]] ?? []
            let highlights = rawItems.compactMap { item -> SessionSummary? in
                guard let num = item["num"] as? Int else { return nil }
                return SessionSummary(
                    num: num,
                    name: item["name"] as? String ?? "#\(num)",
                    status: item["status"] as? String ?? "idle",
                    detail: item["detail"] as? String ?? "",
                    progress: item["progress"] as? String ?? "",
                    unread: item["unread"] as? Bool ?? false,
                    suggest: item["suggest"] as? Bool ?? false
                )
            }
            let snap = WorkspaceSnapshot(
                awaitingCount: awaiting,
                errorCount: errors,
                runningCount: running,
                unreadCount: unread,
                activeSessionNum: (activeNum ?? 0) > 0 ? activeNum : nil,
                highlights: highlights
            )
            delegate?.webBridgeDidUpdateSnapshot(snap)
        case "notify":
            let num = body["num"] as? Int ?? 0
            let name = body["name"] as? String ?? "远窗"
            let status = body["status"] as? String ?? "idle"
            let word = body["word"] as? String ?? "有新进展"
            let detail = body["detail"] as? String ?? ""
            delegate?.webBridgeDidTriggerNotification(
                num: num,
                name: name,
                status: status,
                word: word,
                detail: detail
            )
        default:
            break
        }
    }

    private static let injectedJS: String = #"""
(() => {
  if (window.__rwMacInstalled) return;
  window.__rwMacInstalled = true;

  const post = payload => {
    try {
      window.webkit?.messageHandlers?.remoteWindow?.postMessage(payload);
    } catch (_) {}
  };

  // 1. 标记 macOS 原生壳，优雅适配红绿灯与标题栏留白
  const root = document.documentElement;
  root.classList.add('macos-app');

  const style = document.createElement('style');
  style.id = 'rw-macos-shell-style';
  style.textContent = `
    html.macos-app:not(.macos-fullscreen) .side .brand {
      padding-top: 38px !important;
    }
    html.macos-app:not(.macos-fullscreen) .sidebar-hidden .desktop-tools {
      left: 82px !important;
      top: 12px !important;
    }
    html.macos-app:not(.macos-fullscreen) .sidebar-hidden .main .head {
      padding-left: 128px !important;
    }
    html.macos-app:not(.macos-fullscreen) .sidebar-hidden .newv-head,
    html.macos-app:not(.macos-fullscreen) .sidebar-hidden .adm-head {
      padding-left: 128px !important;
    }
    html.macos-app #pushBtn {
      display: none !important;
    }
    html.macos-app .side .brand,
    html.macos-app .main .head {
      -webkit-user-select: none;
    }
  `;
  (document.head || document.documentElement).appendChild(style);

  // 2. 顶部空白区域支持原生窗口拖动与双击缩放（不干扰按钮/输入/文本选择）
  const isInteractive = el => {
    if (!el || !el.closest) return false;
    return !!el.closest(
      'button, a, input, textarea, select, label, [role="button"], [contenteditable], ' +
      '.icon-btn, .pill, .pchip, .item, .desktop-tools, .sidebar-grip, .sheet, .amenu, .mmenu, .wmenu, .usage'
    );
  };
  const inDragZone = e => {
    if (isInteractive(e.target)) return false;
    if (e.clientY <= 34) return true;
    const brand = e.target?.closest?.('.brand');
    if (brand && e.clientY <= 78) return true;
    const head = e.target?.closest?.('.head');
    if (head && e.clientY <= 60) return true;
    return false;
  };
  document.addEventListener('mousedown', e => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
    if (!inDragZone(e)) return;
    if (e.detail === 2) {
      e.preventDefault();
      post({ type: 'zoom' });
    } else if (e.detail === 1) {
      e.preventDefault();
      post({ type: 'drag' });
    }
  }, true);

  // 3. 状态快照与原生系统通知桥接（零侵入挂载在远窗 XE 扩展点上）
  let prevMap = null;
  let lastNotified = new Map();

  const statusWord = s => {
    if (s.status === 'awaiting') return (s.detail || '').startsWith('等你确认') ? '等你确认' : '等你定';
    if (s.status === 'error') return '出错了';
    if (s.status === 'paused') return '额度用完了';
    if (s.status === 'idle') return s.suggest ? '做完了 · 有建议' : '做完了';
    return '有新进展';
  };

  const emitNotify = s => {
    if (!s || !s.num) return;
    const word = statusWord(s);
    const key = `${s.num}:${s.status}:${word}`;
    const now = Date.now();
    if (now - (lastNotified.get(key) || 0) < 5000) return;
    lastNotified.set(key, now);
    post({
      type: 'notify',
      num: Number(s.num) || 0,
      name: String(s.name || ''),
      status: String(s.status || 'idle'),
      word,
      detail: String(s.detail || '')
    });
  };

  const emitSnapshot = list => {
    if (!Array.isArray(list)) return;
    const activeNum = (() => {
      const m = location.hash.match(/^#s(\d+)/);
      return m ? Number(m[1]) : 0;
    })();

    let awaiting = 0, errors = 0, running = 0, unread = 0;
    const highlights = [];

    for (const s of list) {
      const st = s.status || 'idle';
      if (st === 'awaiting') awaiting++;
      else if (st === 'error') errors++;
      else if (st === 'running' || st === 'queued') running++;
      if (s.unread && s.num !== activeNum && st !== 'awaiting' && st !== 'error') unread++;

      if (['awaiting', 'error', 'running', 'queued', 'paused'].includes(st) || s.unread) {
        highlights.push({
          num: Number(s.num) || 0,
          name: String(s.name || ''),
          status: st,
          detail: String(s.detail || ''),
          progress: String(s.progress || s.last_step || ''),
          unread: !!s.unread,
          suggest: !!s.suggest
        });
      }
    }

    const rank = st => ({ awaiting: 0, error: 1, running: 2, queued: 3, paused: 4, idle: 5 }[st] ?? 6);
    highlights.sort((a, b) => rank(a.status) - rank(b.status));

    if (prevMap) {
      for (const s of list) {
        const was = prevMap[s.num];
        if ((was === 'running' || was === 'queued') && !['running', 'queued'].includes(s.status)) {
          emitNotify(s);
        }
      }
    }
    prevMap = Object.fromEntries(list.map(s => [s.num, s.status]));

    post({
      type: 'snapshot',
      awaiting,
      errors,
      running,
      unread,
      activeNum,
      highlights: highlights.slice(0, 8)
    });
  };

  const attachHooks = () => {
    if (window.XE && typeof window.XE.on === 'function' && !window.__rwXEHooks) {
      window.__rwXEHooks = true;
      window.XE.on('sessions', d => {
        if (d && Array.isArray(d.sessions)) emitSnapshot(d.sessions);
      });
    }
    if (typeof window.notice === 'function' && !window.__rwNoticeWrapped) {
      window.__rwNoticeWrapped = true;
      const origNotice = window.notice;
      window.notice = function(s) {
        emitNotify(s);
        return origNotice.apply(this, arguments);
      };
    }
  };

  attachHooks();
  let tries = 0;
  const timer = setInterval(() => {
    attachHooks();
    if (++tries > 20 || (window.__rwXEHooks && window.__rwNoticeWrapped)) clearInterval(timer);
  }, 250);

  // 供原生端调用的干净入口
  window.__rwMac = {
    setFullscreen(on) {
      root.classList.toggle('macos-fullscreen', !!on);
    },
    openSession(num) {
      if (num > 0 && typeof window.openSession === 'function') {
        window.openSession(num);
        return true;
      }
      return false;
    },
    openNew() {
      if (typeof window.openNew === 'function') {
        window.openNew();
        return true;
      }
      return false;
    },
    focusSearch() {
      const q = document.querySelector('#q');
      if (q) { q.focus(); q.select(); return true; }
      return false;
    },
    keepAliveTick() {
      try {
        if (typeof window.connectEvents === 'function') window.connectEvents();
        if (typeof window.loadSessions === 'function') window.loadSessions();
      } catch (_) {}
    }
  };
})();
"""#
}
