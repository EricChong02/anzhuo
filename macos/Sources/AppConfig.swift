import Foundation
import Carbon

enum HotKeyPreset: String, CaseIterable {
    case optionSpace = "option_space"
    case controlOptionSpace = "control_option_space"
    case commandShiftE = "command_shift_e"
    case optionW = "option_w"
    case disabled = "disabled"

    var title: String {
        switch self {
        case .optionSpace: return "⌥ Space（推荐）"
        case .controlOptionSpace: return "⌃⌥ Space"
        case .commandShiftE: return "⌘⇧ E"
        case .optionW: return "⌥ W"
        case .disabled: return "关闭全局快捷键"
        }
    }

    var shortLabel: String {
        switch self {
        case .optionSpace: return "⌥Space"
        case .controlOptionSpace: return "⌃⌥Space"
        case .commandShiftE: return "⌘⇧E"
        case .optionW: return "⌥W"
        case .disabled: return ""
        }
    }

    var keyCode: UInt32 {
        switch self {
        case .optionSpace, .controlOptionSpace: return UInt32(kVK_Space)
        case .commandShiftE: return UInt32(kVK_ANSI_E)
        case .optionW: return UInt32(kVK_ANSI_W)
        case .disabled: return 0
        }
    }

    var modifiers: UInt32 {
        switch self {
        case .optionSpace: return UInt32(optionKey)
        case .controlOptionSpace: return UInt32(controlKey | optionKey)
        case .commandShiftE: return UInt32(cmdKey | shiftKey)
        case .optionW: return UInt32(optionKey)
        case .disabled: return 0
        }
    }
}

final class AppConfig {
    static let shared = AppConfig()

    static let bundleIdentifier = "local.anzhuo.desktop"
    static let launchAgentLabel = "local.anzhuo.desktop"
    static let fallbackURLString = "https://your-domain.example.com/_x/"

    private let defaults = UserDefaults.standard
    private let customURLKey = "remoteWindow.customURL"
    private let hotKeyKey = "remoteWindow.hotKeyPreset"
    private let zoomKey = "remoteWindow.pageZoom"
    private let notifyEnabledKey = "remoteWindow.notifyEnabled"

    private init() {
        defaults.register(defaults: [
            hotKeyKey: HotKeyPreset.optionSpace.rawValue,
            zoomKey: 1.0,
            notifyEnabledKey: true
        ])
    }

    /// 优先使用用户手动指定的地址；否则自动读取 ~/.config/anzhuo/config.toml 中的 web_base + web_prefix
    var targetURL: URL {
        if let raw = defaults.string(forKey: customURLKey)?.trimmingCharacters(in: .whitespacesAndNewlines),
           !raw.isEmpty,
           let url = normalizedURL(from: raw) {
            return url
        }
        if let auto = detectURLFromLocalConfig() {
            return auto
        }
        return URL(string: Self.fallbackURLString)!
    }

    var customURLString: String? {
        get {
            let s = defaults.string(forKey: customURLKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
            return (s?.isEmpty == false) ? s : nil
        }
        set {
            let trimmed = newValue?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if trimmed.isEmpty {
                defaults.removeObject(forKey: customURLKey)
            } else {
                defaults.set(trimmed, forKey: customURLKey)
            }
        }
    }

    var hotKeyPreset: HotKeyPreset {
        get {
            let raw = defaults.string(forKey: hotKeyKey) ?? HotKeyPreset.optionSpace.rawValue
            return HotKeyPreset(rawValue: raw) ?? .optionSpace
        }
        set {
            defaults.set(newValue.rawValue, forKey: hotKeyKey)
        }
    }

    var pageZoom: CGFloat {
        get {
            let z = defaults.double(forKey: zoomKey)
            return z >= 0.7 && z <= 1.8 ? CGFloat(z) : 1.0
        }
        set {
            let clamped = min(max(Double(newValue), 0.7), 1.8)
            defaults.set(clamped, forKey: zoomKey)
        }
    }

    var notificationsEnabled: Bool {
        get { defaults.bool(forKey: notifyEnabledKey) }
        set { defaults.set(newValue, forKey: notifyEnabledKey) }
    }

    var launchAgentURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents/\(Self.launchAgentLabel).plist")
    }

    var launchAtLogin: Bool {
        FileManager.default.fileExists(atPath: launchAgentURL.path)
    }

    @discardableResult
    func setLaunchAtLogin(_ enabled: Bool) -> Bool {
        let fm = FileManager.default
        if !enabled {
            try? fm.removeItem(at: launchAgentURL)
            return true
        }
        let appPath = Bundle.main.bundlePath
        guard appPath.hasSuffix(".app") else { return false }
        let plist: [String: Any] = [
            "Label": Self.launchAgentLabel,
            "ProgramArguments": ["/usr/bin/open", "-a", appPath, "--args", "--background"],
            "RunAtLoad": true,
            "LimitLoadToSessionType": "Aqua"
        ]
        do {
            try fm.createDirectory(at: launchAgentURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            let data = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            try data.write(to: launchAgentURL, options: .atomic)
            return true
        } catch {
            return false
        }
    }

    func normalizedURL(from raw: String) -> URL? {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if !s.contains("://") {
            s = "https://" + s
        }
        guard var comp = URLComponents(string: s), comp.host != nil else { return nil }
        if comp.path.isEmpty || comp.path == "/" {
            comp.path = "/_x/"
        }
        return comp.url
    }

    private func detectURLFromLocalConfig() -> URL? {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let candidates = [
            home.appendingPathComponent(".config/anzhuo/config.toml"),
            home.appendingPathComponent(".config/anzhuo/config.toml")
        ]
        for file in candidates {
            guard let text = try? String(contentsOf: file, encoding: .utf8) else { continue }
            var webBase: String?
            var webPrefix = ""
            var inTopSection = true
            for rawLine in text.components(separatedBy: .newlines) {
                let line = rawLine.trimmingCharacters(in: .whitespaces)
                if line.isEmpty || line.hasPrefix("#") { continue }
                if line.hasPrefix("[") {
                    inTopSection = false
                    continue
                }
                guard inTopSection else { continue }
                if let val = parseTomlStringValue(line, key: "web_base") {
                    webBase = val
                } else if let val = parseTomlStringValue(line, key: "web_prefix") {
                    webPrefix = val
                }
            }
            if let base = webBase, !base.isEmpty {
                let cleanBase = base.hasSuffix("/") ? String(base.dropLast()) : base
                var cleanPrefix = webPrefix.trimmingCharacters(in: .whitespacesAndNewlines)
                if !cleanPrefix.isEmpty && !cleanPrefix.hasPrefix("/") {
                    cleanPrefix = "/" + cleanPrefix
                }
                if cleanPrefix.hasSuffix("/") {
                    cleanPrefix = String(cleanPrefix.dropLast())
                }
                if let url = URL(string: "\(cleanBase)\(cleanPrefix)/_x/") {
                    return url
                }
            }
        }
        return nil
    }

    private func parseTomlStringValue(_ line: String, key: String) -> String? {
        guard line.hasPrefix(key) else { return nil }
        let rest = line.dropFirst(key.count).trimmingCharacters(in: .whitespaces)
        guard rest.hasPrefix("=") else { return nil }
        let rhs = rest.dropFirst().trimmingCharacters(in: .whitespaces)
        guard let first = rhs.first, first == "\"" || first == "'" else { return nil }
        let afterFirst = rhs.dropFirst()
        guard let endIdx = afterFirst.firstIndex(of: first) else { return nil }
        return String(afterFirst[..<endIdx])
    }
}
