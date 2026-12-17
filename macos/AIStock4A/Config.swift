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
    let scheme: String
    let bindHost: String
    let connectHost: String
    let port: Int
    let isRemote: Bool

    init(scheme: String = "http", bindHost: String, connectHost: String, port: Int, isRemote: Bool = false) {
        self.scheme = scheme
        self.bindHost = bindHost
        self.connectHost = connectHost
        self.port = port
        self.isRemote = isRemote
    }

    var isDefaultPort: Bool {
        (scheme == "http" && port == 80) || (scheme == "https" && port == 443)
    }

    var baseURLString: String {
        let hostPart = (connectHost.contains(":") && !connectHost.hasPrefix("[")) ? "[\(connectHost)]" : connectHost
        if isDefaultPort {
            return "\(scheme)://\(hostPart)"
        }
        return "\(scheme)://\(hostPart):\(port)"
    }

    var displayLabel: String {
        if !isRemote { return ":\(port)" }
        return isDefaultPort ? connectHost : "\(connectHost):\(port)"
    }

    var baseURL: URL {
        URL(string: baseURLString)!
    }

    static func parseRemote(_ raw: String) -> ServerEndpoint? {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while trimmed.hasSuffix("/") { trimmed.removeLast() }
        guard !trimmed.isEmpty else { return nil }
        if !trimmed.contains("://") {
            trimmed = "https://\(trimmed)"
        }
        guard let comps = URLComponents(string: trimmed),
              let rawScheme = comps.scheme?.lowercased(),
              (rawScheme == "https" || rawScheme == "http"),
              let host = comps.host, !host.isEmpty else {
            return nil
        }
        let port = comps.port ?? (rawScheme == "https" ? 443 : 80)
        guard (1...65535).contains(port) else { return nil }
        return ServerEndpoint(scheme: rawScheme, bindHost: host, connectHost: host, port: port, isRemote: true)
    }
}

struct AuthSession: Codable, Equatable {
    let accessToken: String
    let refreshToken: String
    let username: String
    let role: String

    var webStorageJSONString: String? {
        var obj: [String: Any] = [
            "access_token": accessToken,
            "refresh_token": refreshToken,
            "saved_at": Int(Date().timeIntervalSince1970 * 1000),
        ]
        if !username.isEmpty {
            obj["user"] = [
                "username": username,
                "role": role.isEmpty ? "admin" : role,
            ]
        }
        guard let data = try? JSONSerialization.data(withJSONObject: obj) else { return nil }
        return String(data: data, encoding: .utf8)
    }
}

/// Persists per-server auth tokens in `~/Library/Application Support/AIStock4A/auth.json` (0600)
/// so ad-hoc signed rebuilds do not trigger repeated legacy macOS Keychain prompts.
enum AuthTokenStore {
    private static var fileURL: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
        return base.appendingPathComponent("AIStock4A", isDirectory: true).appendingPathComponent("auth.json")
    }

    private static func readAll() -> [String: AuthSession] {
        guard let data = try? Data(contentsOf: fileURL),
              let map = try? JSONDecoder().decode([String: AuthSession].self, from: data) else {
            return [:]
        }
        return map
    }

    private static func writeAll(_ map: [String: AuthSession]) {
        let fm = FileManager.default
        let url = fileURL
        let dir = url.deletingLastPathComponent()
        do {
            if !fm.fileExists(atPath: dir.path) {
                try fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            }
            if map.isEmpty {
                if fm.fileExists(atPath: url.path) {
                    try fm.removeItem(at: url)
                }
                return
            }
            let data = try JSONEncoder().encode(map)
            try data.write(to: url, options: .atomic)
            try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
        } catch {
            // Non-fatal: session remains in memory for current run.
        }
    }

    static func load(for baseURL: String) -> AuthSession? {
        readAll()[baseURL]
    }

    static func save(_ session: AuthSession, for baseURL: String) {
        var map = readAll()
        map[baseURL] = session
        writeAll(map)
    }

    static func clear(for baseURL: String) {
        var map = readAll()
        guard map.removeValue(forKey: baseURL) != nil else { return }
        writeAll(map)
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
        static let remoteServerURL = "remoteServerURL"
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

    /// Stored remote URL override. `nil` falls back to Info.plist `AIStockRemoteURL`; `""` forces local mode.
    var remoteServerURL: String? {
        get { defaults.object(forKey: Key.remoteServerURL) as? String }
        set {
            if let v = newValue {
                defaults.set(v, forKey: Key.remoteServerURL)
            } else {
                defaults.removeObject(forKey: Key.remoteServerURL)
            }
        }
    }

    var resolvedRemoteURL: String? {
        let raw: String?
        if let override = remoteServerURL {
            raw = override
        } else {
            raw = Bundle.main.object(forInfoDictionaryKey: "AIStockRemoteURL") as? String
        }
        let trimmed = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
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
