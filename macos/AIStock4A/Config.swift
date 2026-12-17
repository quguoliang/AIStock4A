import Foundation
import IOKit.pwr_mgt

enum AppConstants {
    static let bundleId = "com.aistock4a.menubar"
    static let launchAgentLabel = "com.aistock4a.menubar"
    static let showPopoverNotification = Notification.Name("com.aistock4a.menubar.showPopover")
    static let defaultHost = "127.0.0.1"
    static let defaultPort = 8100
    static let appVersion = (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? "1.0.0"
}

struct ServerEndpoint: Equatable {
    let bindHost: String
    let connectHost: String
    let port: Int

    var baseURLString: String {
        "http://\(connectHost):\(port)"
    }

    var baseURL: URL {
        URL(string: baseURLString)!
    }
}

enum EnvReader {
    /// Reads only HOST and PORT from the repository `.env` (never secrets),
    /// matching the quote / inline-comment rules of `backend/env_loader.py`.
    static func readEndpoint(repoPath: String) -> ServerEndpoint {
        let candidates = [
            URL(fileURLWithPath: repoPath).appendingPathComponent(".env").path,
            URL(fileURLWithPath: repoPath).appendingPathComponent("backend/.env").path,
        ]
        var values: [String: String] = [:]
        for path in candidates {
            guard FileManager.default.isReadableFile(atPath: path),
                  let content = try? String(contentsOfFile: path, encoding: .utf8) else {
                continue
            }
            values = parse(content)
            break
        }

        let rawHost = (values["HOST"] ?? AppConstants.defaultHost).trimmingCharacters(in: .whitespacesAndNewlines)
        let bindHost = rawHost.isEmpty ? AppConstants.defaultHost : rawHost
        let connectHost: String
        switch bindHost {
        case "0.0.0.0", "::", "":
            connectHost = "127.0.0.1"
        default:
            connectHost = bindHost
        }

        let parsedPort = Int((values["PORT"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)) ?? AppConstants.defaultPort
        let port = (1...65535).contains(parsedPort) ? parsedPort : AppConstants.defaultPort
        return ServerEndpoint(bindHost: bindHost, connectHost: connectHost, port: port)
    }

    private static func parse(_ text: String) -> [String: String] {
        var result: [String: String] = [:]
        for rawLine in text.split(whereSeparator: \.isNewline) {
            var line = String(rawLine).trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("\u{FEFF}") { line.removeFirst() }
            if line.isEmpty || line.hasPrefix("#") { continue }
            if line.hasPrefix("export ") {
                line = String(line.dropFirst(7)).trimmingCharacters(in: .whitespaces)
            }
            guard let eq = line.firstIndex(of: "=") else { continue }
            let key = String(line[..<eq]).trimmingCharacters(in: .whitespaces)
            guard key == "HOST" || key == "PORT" else { continue }
            var val = String(line[line.index(after: eq)...]).trimmingCharacters(in: .whitespaces)
            let quoted = val.count >= 2 && ((val.hasPrefix("\"") && val.hasSuffix("\"")) || (val.hasPrefix("'") && val.hasSuffix("'")))
            if quoted {
                val = String(val.dropFirst().dropLast())
            } else if let range = val.range(of: #"\s+#"#, options: .regularExpression) {
                val = String(val[..<range.lowerBound]).trimmingCharacters(in: .whitespaces)
            }
            result[key] = val.trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
        }
        return result
    }
}

final class AppPreferences {
    private let defaults = UserDefaults.standard

    private enum Key {
        static let desktopNotifications = "desktopNotifications"
        static let preventIdleSleep = "preventIdleSleep"
        static let showIndexInMenuBar = "showIndexInMenuBar"
        static let repoPathOverride = "repoPathOverride"
        static let hasSeededAlerts = "hasSeededAlerts"
        static let seenAlertDate = "seenAlertDate"
        static let seenAlertKeys = "seenAlertKeys"
    }

    init() {
        defaults.register(defaults: [
            Key.desktopNotifications: true,
            Key.preventIdleSleep: true,
            Key.showIndexInMenuBar: true,
            Key.hasSeededAlerts: false,
        ])
    }

    var desktopNotifications: Bool {
        get { defaults.bool(forKey: Key.desktopNotifications) }
        set { defaults.set(newValue, forKey: Key.desktopNotifications) }
    }

    var preventIdleSleep: Bool {
        get { defaults.bool(forKey: Key.preventIdleSleep) }
        set { defaults.set(newValue, forKey: Key.preventIdleSleep) }
    }

    var showIndexInMenuBar: Bool {
        get { defaults.bool(forKey: Key.showIndexInMenuBar) }
        set { defaults.set(newValue, forKey: Key.showIndexInMenuBar) }
    }

    var repoPathOverride: String? {
        get { defaults.string(forKey: Key.repoPathOverride) }
        set {
            if let v = newValue, !v.isEmpty {
                defaults.set(v, forKey: Key.repoPathOverride)
            } else {
                defaults.removeObject(forKey: Key.repoPathOverride)
            }
        }
    }

    var hasSeededAlerts: Bool {
        get { defaults.bool(forKey: Key.hasSeededAlerts) }
        set { defaults.set(newValue, forKey: Key.hasSeededAlerts) }
    }

    var seenAlertDate: String {
        get { defaults.string(forKey: Key.seenAlertDate) ?? "" }
        set { defaults.set(newValue, forKey: Key.seenAlertDate) }
    }

    var seenAlertKeys: Set<String> {
        get { Set(defaults.stringArray(forKey: Key.seenAlertKeys) ?? []) }
        set { defaults.set(Array(newValue), forKey: Key.seenAlertKeys) }
    }

    func resolveRepoPath() -> String? {
        let candidates = [
            repoPathOverride,
            Bundle.main.object(forInfoDictionaryKey: "AIStockRepoPath") as? String,
        ].compactMap { $0 }.filter { !$0.isEmpty }

        for path in candidates {
            let mainPy = URL(fileURLWithPath: path).appendingPathComponent("backend/main.py").path
            if FileManager.default.fileExists(atPath: mainPy) {
                return path
            }
        }
        return nil
    }
}

enum LaunchAgentManager {
    static var plistURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents", isDirectory: true)
            .appendingPathComponent("\(AppConstants.launchAgentLabel).plist")
    }

    static var isEnabled: Bool {
        FileManager.default.fileExists(atPath: plistURL.path)
    }

    @discardableResult
    static func setEnabled(_ enabled: Bool) -> Bool {
        let fm = FileManager.default
        if !enabled {
            if fm.fileExists(atPath: plistURL.path) {
                try? fm.removeItem(at: plistURL)
            }
            return true
        }

        let execPath: String
        let installedExec = "/Applications/AIStock4A.app/Contents/MacOS/AIStock4A"
        if Bundle.main.bundlePath == "/Applications/AIStock4A.app", let p = Bundle.main.executablePath {
            execPath = p
        } else if fm.isExecutableFile(atPath: installedExec) {
            execPath = installedExec
        } else if let p = Bundle.main.executablePath {
            execPath = p
        } else {
            return false
        }

        let dir = plistURL.deletingLastPathComponent()
        do {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            let plist: [String: Any] = [
                "Label": AppConstants.launchAgentLabel,
                "ProgramArguments": [execPath],
                "RunAtLoad": true,
                "KeepAlive": false,
                "ProcessType": "Interactive",
            ]
            let data = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            try data.write(to: plistURL, options: .atomic)
            return true
        } catch {
            return false
        }
    }
}

/// Keeps the background FastAPI service and timers alive while the screen is locked
/// or the display is asleep (without blocking display sleep, manual sleep, or lid close).
final class SleepInhibitor {
    private var assertionID: IOPMAssertionID = 0
    private var hasAssertion = false
    private var activityToken: NSObjectProtocol?

    func setEnabled(_ enabled: Bool) {
        if enabled {
            enable()
        } else {
            disable()
        }
    }

    private func enable() {
        if !hasAssertion {
            let reason = "AIStock4A 后台服务与盘中巡检运行中" as CFString
            let type = kIOPMAssertionTypePreventUserIdleSystemSleep as CFString
            let res = IOPMAssertionCreateWithName(
                type,
                IOPMAssertionLevel(kIOPMAssertionLevelOn),
                reason,
                &assertionID
            )
            hasAssertion = (res == kIOReturnSuccess)
        }
        if activityToken == nil {
            activityToken = ProcessInfo.processInfo.beginActivity(
                options: [.userInitiated, .idleSystemSleepDisabled],
                reason: "AIStock4A 后台服务保活"
            )
        }
    }

    private func disable() {
        if hasAssertion {
            IOPMAssertionRelease(assertionID)
            assertionID = 0
            hasAssertion = false
        }
        if let token = activityToken {
            ProcessInfo.processInfo.endActivity(token)
            activityToken = nil
        }
    }

    deinit {
        disable()
    }
}
