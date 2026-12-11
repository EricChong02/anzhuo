import AppKit

protocol StatusBarControllerDelegate: AnyObject {
    func statusBarDidToggleWindow()
    func statusBarDidRequestShowWindow()
    func statusBarDidRequestNewSession()
    func statusBarDidRequestOpenSession(_ num: Int)
    func statusBarDidRequestReload()
    func statusBarDidSelectHotKey(_ preset: HotKeyPreset)
    func statusBarDidToggleNotifications(_ enabled: Bool)
    func statusBarDidRequestTestNotification()
    func statusBarDidToggleLaunchAtLogin(_ enabled: Bool)
    func statusBarDidRequestChangeURL()
    func statusBarDidRequestQuit()
}

final class StatusBarController: NSObject, NSMenuDelegate {
    weak var delegate: StatusBarControllerDelegate?

    private let statusItem: NSStatusItem
    private let menu = NSMenu()
    private var snapshot: WorkspaceSnapshot = .empty
    private var isWindowVisible: Bool = true

    override init() {
        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        super.init()
        menu.delegate = self
        setupButton()
        refreshIcon()
    }

    private func setupButton() {
        guard let button = statusItem.button else { return }
        button.imagePosition = .imageLeading
        button.target = self
        button.action = #selector(handleStatusButtonClick(_:))
        button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        button.toolTip = "远窗（Option+点击快速显示/隐藏）"
    }

    func update(snapshot: WorkspaceSnapshot, windowVisible: Bool) {
        self.snapshot = snapshot
        self.isWindowVisible = windowVisible
        refreshIcon()
    }

    func updateWindowVisible(_ visible: Bool) {
        self.isWindowVisible = visible
    }

    @objc private func handleStatusButtonClick(_ sender: NSStatusBarButton) {
        let flags = NSApp.currentEvent?.modifierFlags ?? []
        if flags.contains(.option) {
            delegate?.statusBarDidToggleWindow()
            return
        }
        rebuildMenu()
        statusItem.menu = menu
        statusItem.button?.performClick(nil)
        statusItem.menu = nil
    }

    private func refreshIcon() {
        guard let button = statusItem.button else { return }
        let attention = snapshot.awaitingCount + snapshot.errorCount
        let running = snapshot.runningCount

        button.image = drawPaneTemplateIcon(hasAttention: attention > 0, hasRunning: running > 0)

        if attention > 0 {
            button.title = " \(attention)"
            button.attributedTitle = NSAttributedString(
                string: " \(attention)",
                attributes: [
                    .font: NSFont.monospacedDigitSystemFont(ofSize: 11.5, weight: .semibold)
                ]
            )
        } else if running > 0 {
            button.attributedTitle = NSAttributedString(
                string: " \(running)",
                attributes: [
                    .font: NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .regular)
                ]
            )
        } else {
            button.title = ""
        }
    }

    /// 矢量绘制远窗四格窗标志（macOS 菜单栏 Template 图标，自动适配浅色/深色菜单栏）
    private func drawPaneTemplateIcon(hasAttention: Bool, hasRunning: Bool) -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let image = NSImage(size: size, flipped: false) { rect in
            NSColor.labelColor.setStroke()
            NSColor.labelColor.setFill()

            // 外框圆角正方形
            let insetRect = NSRect(x: 2.25, y: 2.25, width: 13.5, height: 13.5)
            let framePath = NSBezierPath(roundedRect: insetRect, xRadius: 3.4, yRadius: 3.4)
            framePath.lineWidth = 1.35
            framePath.stroke()

            // 十字窗棂
            let cross = NSBezierPath()
            cross.move(to: NSPoint(x: 9, y: 2.5))
            cross.line(to: NSPoint(x: 9, y: 15.5))
            cross.move(to: NSPoint(x: 2.5, y: 9))
            cross.line(to: NSPoint(x: 15.5, y: 9))
            cross.lineWidth = 1.0
            cross.stroke()

            // 右上窗格的“那盏灯”：空闲为精致小点，进行中略亮，等你定/出错更饱满
            let dotRadius: CGFloat = hasAttention ? 2.15 : (hasRunning ? 1.85 : 1.35)
            let dotCenter = NSPoint(x: 12.25, y: 12.25)
            let dotRect = NSRect(
                x: dotCenter.x - dotRadius,
                y: dotCenter.y - dotRadius,
                width: dotRadius * 2,
                height: dotRadius * 2
            )
            NSBezierPath(ovalIn: dotRect).fill()

            return true
        }
        image.isTemplate = true
        return image
    }

    private func rebuildMenu() {
        menu.removeAllItems()

        // 1. 显示/隐藏主窗口
        let hk = AppConfig.shared.hotKeyPreset.shortLabel
        let toggleTitle = isWindowVisible && NSApp.isActive
            ? "隐藏远窗\(hk.isEmpty ? "" : "  \(hk)")"
            : "打开远窗\(hk.isEmpty ? "" : "  \(hk)")"
        let toggleItem = NSMenuItem(title: toggleTitle, action: #selector(onToggleWindow), keyEquivalent: "")
        toggleItem.target = self
        menu.addItem(toggleItem)

        let newItem = NSMenuItem(title: "新建对话", action: #selector(onNewSession), keyEquivalent: "n")
        newItem.target = self
        menu.addItem(newItem)

        menu.addItem(.separator())

        // 2. 实时任务态势与快速跳转
        let summaryParts: [String] = [
            snapshot.awaitingCount > 0 ? "\(snapshot.awaitingCount) 个等你定" : nil,
            snapshot.errorCount > 0 ? "\(snapshot.errorCount) 个出错" : nil,
            snapshot.runningCount > 0 ? "\(snapshot.runningCount) 个进行中" : nil,
            snapshot.unreadCount > 0 ? "\(snapshot.unreadCount) 条未读" : nil
        ].compactMap { $0 }

        let statusHeader = NSMenuItem(
            title: summaryParts.isEmpty ? "当前无进行中任务" : summaryParts.joined(separator: " · "),
            action: nil,
            keyEquivalent: ""
        )
        statusHeader.isEnabled = false
        menu.addItem(statusHeader)

        if !snapshot.highlights.isEmpty {
            for s in snapshot.highlights.prefix(6) {
                let tag: String
                switch s.status {
                case "awaiting": tag = "等你定"
                case "error": tag = "出错"
                case "running": tag = s.progress.isEmpty ? "进行中" : s.progress
                case "queued": tag = "排队中"
                case "paused": tag = "已暂停"
                default: tag = s.suggest ? "有建议" : "已完成"
                }
                let shortName = s.name.count > 18 ? String(s.name.prefix(18)) + "…" : s.name
                let item = NSMenuItem(
                    title: "\(shortName)  —  \(tag)",
                    action: #selector(onOpenSession(_:)),
                    keyEquivalent: ""
                )
                item.target = self
                item.representedObject = s.num
                menu.addItem(item)
            }
        }

        menu.addItem(.separator())

        // 3. 全局快捷键子菜单
        let hkMenu = NSMenu()
        let currentHK = AppConfig.shared.hotKeyPreset
        for preset in HotKeyPreset.allCases {
            let item = NSMenuItem(title: preset.title, action: #selector(onSelectHotKey(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = preset.rawValue
            item.state = (preset == currentHK) ? .on : .off
            hkMenu.addItem(item)
        }
        let hkRoot = NSMenuItem(title: "全局快捷键", action: nil, keyEquivalent: "")
        hkRoot.submenu = hkMenu
        menu.addItem(hkRoot)

        // 4. 通知与启动偏好
        let notifyItem = NSMenuItem(title: "原生系统通知", action: #selector(onToggleNotifications), keyEquivalent: "")
        notifyItem.target = self
        notifyItem.state = AppConfig.shared.notificationsEnabled ? .on : .off
        menu.addItem(notifyItem)

        let testNotifyItem = NSMenuItem(title: "发送测试通知", action: #selector(onTestNotification), keyEquivalent: "")
        testNotifyItem.target = self
        menu.addItem(testNotifyItem)

        let loginItem = NSMenuItem(title: "开机自动启动", action: #selector(onToggleLaunchAtLogin), keyEquivalent: "")
        loginItem.target = self
        loginItem.state = AppConfig.shared.launchAtLogin ? .on : .off
        menu.addItem(loginItem)

        menu.addItem(.separator())

        // 5. 刷新与连接地址
        let reloadItem = NSMenuItem(title: "刷新页面", action: #selector(onReload), keyEquivalent: "r")
        reloadItem.target = self
        menu.addItem(reloadItem)

        let urlItem = NSMenuItem(title: "连接地址…", action: #selector(onChangeURL), keyEquivalent: "")
        urlItem.target = self
        menu.addItem(urlItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(title: "退出远窗", action: #selector(onQuit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)
    }

    @objc private func onToggleWindow() { delegate?.statusBarDidToggleWindow() }
    @objc private func onNewSession() { delegate?.statusBarDidRequestNewSession() }
    @objc private func onOpenSession(_ sender: NSMenuItem) {
        if let num = sender.representedObject as? Int {
            delegate?.statusBarDidRequestOpenSession(num)
        }
    }
    @objc private func onSelectHotKey(_ sender: NSMenuItem) {
        if let raw = sender.representedObject as? String,
           let preset = HotKeyPreset(rawValue: raw) {
            delegate?.statusBarDidSelectHotKey(preset)
        }
    }
    @objc private func onToggleNotifications() {
        let next = !AppConfig.shared.notificationsEnabled
        delegate?.statusBarDidToggleNotifications(next)
    }
    @objc private func onTestNotification() { delegate?.statusBarDidRequestTestNotification() }
    @objc private func onToggleLaunchAtLogin() {
        let next = !AppConfig.shared.launchAtLogin
        delegate?.statusBarDidToggleLaunchAtLogin(next)
    }
    @objc private func onReload() { delegate?.statusBarDidRequestReload() }
    @objc private func onChangeURL() { delegate?.statusBarDidRequestChangeURL() }
    @objc private func onQuit() { delegate?.statusBarDidRequestQuit() }
}
