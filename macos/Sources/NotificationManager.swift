import AppKit
import UserNotifications

struct SessionSummary: Equatable {
    let num: Int
    let name: String
    let status: String
    let detail: String
    let progress: String
    let unread: Bool
    let suggest: Bool
}

struct WorkspaceSnapshot: Equatable {
    let awaitingCount: Int
    let errorCount: Int
    let runningCount: Int
    let unreadCount: Int
    let activeSessionNum: Int?
    let highlights: [SessionSummary]

    var badgeCount: Int {
        awaitingCount + errorCount + unreadCount
    }

    static let empty = WorkspaceSnapshot(
        awaitingCount: 0,
        errorCount: 0,
        runningCount: 0,
        unreadCount: 0,
        activeSessionNum: nil,
        highlights: []
    )
}

final class NotificationManager: NSObject, UNUserNotificationCenterDelegate {
    static let shared = NotificationManager()

    var onOpenSession: ((Int) -> Void)?
    private var center: UNUserNotificationCenter?
    private var recentSent: [String: Date] = [:]

    private override init() {
        super.init()
    }

    func configure() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        let c = UNUserNotificationCenter.current()
        c.delegate = self
        self.center = c
        c.requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
    }

    func updateDockBadge(count: Int) {
        DispatchQueue.main.async {
            NSApp.dockTile.badgeLabel = count > 0 ? "\(count)" : nil
        }
    }

    func postSessionNotification(
        num: Int,
        name: String,
        status: String,
        word: String,
        detail: String,
        force: Bool = false
    ) {
        guard force || AppConfig.shared.notificationsEnabled else { return }
        guard let center else { return }

        // 短时间内同一对话同一状态不重复打扰
        let dedupKey = "\(num):\(status):\(word)"
        let now = Date()
        if !force, let last = recentSent[dedupKey], now.timeIntervalSince(last) < 6 {
            return
        }
        recentSent[dedupKey] = now

        let content = UNMutableNotificationContent()
        content.title = name.isEmpty ? "远窗 #\(num)" : name
        if !detail.isEmpty && detail != word {
            content.subtitle = word
            content.body = detail
        } else {
            content.body = word
        }
        content.sound = .default
        content.userInfo = ["sessionNum": num]
        content.threadIdentifier = "anzhuo-session-\(num)"

        let req = UNNotificationRequest(
            identifier: "rw-\(num)-\(Int(now.timeIntervalSince1970 * 1000))",
            content: content,
            trigger: nil
        )
        center.add(req) { _ in }
    }

    func sendTestNotification() {
        guard let center else { return }
        center.requestAuthorization(options: [.alert, .sound, .badge]) { granted, _ in
            guard granted else {
                DispatchQueue.main.async {
                    let alert = NSAlert()
                    alert.messageText = "系统通知尚未开启"
                    alert.informativeText = "请前往「系统设置 → 通知 → 远窗」开启允许通知，以便在后台及时收到任务进展与确认提醒。"
                    alert.addButton(withTitle: "打开通知设置")
                    alert.addButton(withTitle: "稍后")
                    if alert.runModal() == .alertFirstButtonReturn,
                       let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension") {
                        NSWorkspace.shared.open(url)
                    }
                }
                return
            }
            self.postSessionNotification(
                num: 0,
                name: "远窗",
                status: "idle",
                word: "原生通知已就绪",
                detail: "以后对话完成、出错或等你拍板时，会第一时间在右上角提醒你。",
                force: true
            )
        }
    }

    // MARK: - UNUserNotificationCenterDelegate

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound, .list])
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let num = response.notification.request.content.userInfo["sessionNum"] as? Int ?? 0
        DispatchQueue.main.async {
            self.onOpenSession?(num)
        }
        completionHandler()
    }
}
