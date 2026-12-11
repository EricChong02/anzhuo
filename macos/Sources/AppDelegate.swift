import AppKit

final class AppDelegate: NSObject,
                         NSApplicationDelegate,
                         MainWindowControllerDelegate,
                         StatusBarControllerDelegate {
    private var mainWindowController: MainWindowController!
    private var statusBarController: StatusBarController!
    private let hotKeyManager = HotKeyManager()
    private var activityToken: NSObjectProtocol?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)

        // 防止后台隐藏窗口时被 App Nap 冻结 SSE 推送（仍允许系统正常休眠）
        activityToken = ProcessInfo.processInfo.beginActivity(
            options: [.userInitiatedAllowingIdleSystemSleep, .latencyCritical],
            reason: "Keep Remote Window status and notifications responsive"
        )

        setupMainMenu()

        NotificationManager.shared.configure()
        NotificationManager.shared.onOpenSession = { [weak self] num in
            if num > 0 {
                self?.mainWindowController.openSession(num)
            } else {
                self?.mainWindowController.showAndFocus()
            }
        }

        mainWindowController = MainWindowController()
        mainWindowController.delegate = self

        statusBarController = StatusBarController()
        statusBarController.delegate = self

        registerCurrentHotKey()

        let launchInBackground = CommandLine.arguments.contains("--background")
        if launchInBackground {
            statusBarController.updateWindowVisible(false)
        } else {
            mainWindowController.showAndFocus()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        hotKeyManager.unregister()
        if let token = activityToken {
            ProcessInfo.processInfo.endActivity(token)
            activityToken = nil
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        mainWindowController.showAndFocus()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        // 关闭主窗口后常驻菜单栏，不退出进程
        return false
    }

    private func registerCurrentHotKey() {
        hotKeyManager.register(preset: AppConfig.shared.hotKeyPreset) { [weak self] in
            self?.mainWindowController.toggleVisibility()
        }
    }

    // MARK: - 标准 macOS 顶部菜单栏（确保 WKWebView 内 ⌘C/⌘V/⌘A/⌘Z 等全部原生可用）

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // 远窗（应用菜单）
        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu(title: "远窗")
        appMenu.addItem(withTitle: "关于远窗", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        let urlItem = NSMenuItem(title: "连接地址…", action: #selector(onChangeURL), keyEquivalent: ",")
        urlItem.target = self
        appMenu.addItem(urlItem)
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏远窗", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = NSMenuItem(title: "隐藏其他", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(withTitle: "全部显示", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出远窗", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        // 文件
        let fileMenuItem = NSMenuItem()
        let fileMenu = NSMenu(title: "文件")
        let newSessionItem = NSMenuItem(title: "新建对话", action: #selector(onNewSession), keyEquivalent: "n")
        newSessionItem.target = self
        fileMenu.addItem(newSessionItem)
        let closeItem = NSMenuItem(title: "关闭窗口到菜单栏", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        fileMenu.addItem(closeItem)
        fileMenuItem.submenu = fileMenu
        mainMenu.addItem(fileMenuItem)

        // 编辑（关键：打通 WKWebView 剪贴板与撤销快捷键）
        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        let redoItem = NSMenuItem(title: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        redoItem.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(redoItem)
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        // 视图
        let viewMenuItem = NSMenuItem()
        let viewMenu = NSMenu(title: "视图")
        let reloadItem = NSMenuItem(title: "重新加载", action: #selector(onReload), keyEquivalent: "r")
        reloadItem.target = self
        viewMenu.addItem(reloadItem)
        viewMenu.addItem(.separator())
        let backItem = NSMenuItem(title: "后退", action: #selector(onGoBack), keyEquivalent: "[")
        backItem.target = self
        viewMenu.addItem(backItem)
        let forwardItem = NSMenuItem(title: "前进", action: #selector(onGoForward), keyEquivalent: "]")
        forwardItem.target = self
        viewMenu.addItem(forwardItem)
        viewMenu.addItem(.separator())
        let zoomInItem = NSMenuItem(title: "放大", action: #selector(onZoomIn), keyEquivalent: "+")
        zoomInItem.target = self
        viewMenu.addItem(zoomInItem)
        let zoomInEq = NSMenuItem(title: "放大", action: #selector(onZoomIn), keyEquivalent: "=")
        zoomInEq.target = self
        zoomInEq.isAlternate = true
        viewMenu.addItem(zoomInEq)
        let zoomOutItem = NSMenuItem(title: "缩小", action: #selector(onZoomOut), keyEquivalent: "-")
        zoomOutItem.target = self
        viewMenu.addItem(zoomOutItem)
        let zoomResetItem = NSMenuItem(title: "实际大小", action: #selector(onResetZoom), keyEquivalent: "0")
        zoomResetItem.target = self
        viewMenu.addItem(zoomResetItem)
        viewMenu.addItem(.separator())
        let fullScreenItem = NSMenuItem(title: "进入全屏幕", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fullScreenItem.keyEquivalentModifierMask = [.command, .control]
        viewMenu.addItem(fullScreenItem)
        viewMenuItem.submenu = viewMenu
        mainMenu.addItem(viewMenuItem)

        // 窗口
        let windowMenuItem = NSMenuItem()
        let windowMenu = NSMenu(title: "窗口")
        windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        windowMenu.addItem(.separator())
        windowMenu.addItem(withTitle: "前置全部窗口", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: "")
        windowMenuItem.submenu = windowMenu
        mainMenu.addItem(windowMenuItem)

        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = windowMenu
    }

    @objc private func onNewSession() { mainWindowController.openNewSession() }
    @objc private func onReload() { mainWindowController.reloadPage() }
    @objc private func onGoBack() { mainWindowController.goBack() }
    @objc private func onGoForward() { mainWindowController.goForward() }
    @objc private func onZoomIn() { mainWindowController.zoomIn() }
    @objc private func onZoomOut() { mainWindowController.zoomOut() }
    @objc private func onResetZoom() { mainWindowController.resetZoom() }

    @objc private func onChangeURL() {
        mainWindowController.showAndFocus()
        let alert = NSAlert()
        alert.messageText = "设置远窗连接地址"
        alert.informativeText = "留空则自动读取本机配置文件中的地址（当前：\(AppConfig.shared.targetURL.absoluteString)）。"
        alert.addButton(withTitle: "保存并连接")
        alert.addButton(withTitle: "恢复自动")
        alert.addButton(withTitle: "取消")

        let input = NSTextField(frame: NSRect(x: 0, y: 0, width: 340, height: 24))
        input.placeholderString = AppConfig.fallbackURLString
        input.stringValue = AppConfig.shared.customURLString ?? AppConfig.shared.targetURL.absoluteString
        alert.accessoryView = input

        let resp = alert.runModal()
        if resp == .alertFirstButtonReturn {
            let raw = input.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if raw.isEmpty {
                AppConfig.shared.customURLString = nil
                mainWindowController.loadTargetURL()
            } else if AppConfig.shared.normalizedURL(from: raw) != nil {
                AppConfig.shared.customURLString = raw
                mainWindowController.loadTargetURL()
            }
        } else if resp == .alertSecondButtonReturn {
            AppConfig.shared.customURLString = nil
            mainWindowController.loadTargetURL()
        }
    }

    // MARK: - MainWindowControllerDelegate

    func mainWindowDidUpdateSnapshot(_ snapshot: WorkspaceSnapshot) {
        let visible = (mainWindowController.window?.isVisible ?? false) && !(mainWindowController.window?.isMiniaturized ?? true)
        statusBarController.update(snapshot: snapshot, windowVisible: visible)
    }

    func mainWindowDidChangeVisibility(_ visible: Bool) {
        statusBarController.updateWindowVisible(visible)
    }

    // MARK: - StatusBarControllerDelegate

    func statusBarDidToggleWindow() { mainWindowController.toggleVisibility() }
    func statusBarDidRequestShowWindow() { mainWindowController.showAndFocus() }
    func statusBarDidRequestNewSession() { mainWindowController.openNewSession() }
    func statusBarDidRequestOpenSession(_ num: Int) { mainWindowController.openSession(num) }
    func statusBarDidRequestReload() { mainWindowController.reloadPage() }

    func statusBarDidSelectHotKey(_ preset: HotKeyPreset) {
        AppConfig.shared.hotKeyPreset = preset
        registerCurrentHotKey()
    }

    func statusBarDidToggleNotifications(_ enabled: Bool) {
        AppConfig.shared.notificationsEnabled = enabled
    }

    func statusBarDidRequestTestNotification() {
        NotificationManager.shared.sendTestNotification()
    }

    func statusBarDidToggleLaunchAtLogin(_ enabled: Bool) {
        AppConfig.shared.setLaunchAtLogin(enabled)
    }

    func statusBarDidRequestChangeURL() { onChangeURL() }
    func statusBarDidRequestQuit() { NSApp.terminate(nil) }
}
