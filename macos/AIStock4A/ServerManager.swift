import Cocoa
import Foundation

enum ServerStatus: String {
    case starting
    case running
    case authRequired
    case error
    case stopped
}

struct LiveQuote: Equatable {
    let code: String
    let name: String
    let price: Double
    let chg: Double
    let time: String
    let isLive: Bool

    var dictionary: [String: Any] {
        [
            "code": code,
            "name": name,
            "price": price,
            "chg": chg,
            "time": time,
            "isLive": isLive,
        ]
    }
}

struct IntradayAlertItem {
    let key: String
    let code: String
    let name: String
    let side: String
    let group: String
    let label: String
    let reason: String
    let grade: String
    let priceText: String
    let time: String

    var targetPath: String {
        if code == "SUMMARY" { return "/?tab=market" }
        let encoded = code.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? code
        if group == "holding" { return "/?hold=\(encoded)" }
        return "/?tab=focus&focus=\(encoded)"
    }
}

final class ServerManager {
    let prefs: AppPreferences
    let sleepInhibitor = SleepInhibitor()

    private(set) var endpoint = ServerEndpoint(bindHost: AppConstants.defaultHost, connectHost: AppConstants.defaultHost, port: AppConstants.defaultPort)
    private(set) var repoPath: String?
    private(set) var status: ServerStatus = .starting
    private(set) var attachedExternal = false
    private(set) var isRemote = false
    private(set) var serverAuthEnabled = false
    private(set) var serverAuthRequired = false
    private(set) var authSession: AuthSession?
    private(set) var ownedPid: pid_t?
    private(set) var lastError: String?
    private(set) var stale = false
    private(set) var staleFile: String?
    private(set) var liveQuote: LiveQuote?
    private(set) var unreadCount = 0
    private(set) var isSyncRunning = false
    private(set) var isViewingAlertsTab = false
    private(set) var isPopoverVisible = false
    private(set) var notificationAuth = "unknown"

    var onStateChange: (() -> Void)?
    var onServerReady: (() -> Void)?
    var onAuthChange: (() -> Void)?
    var onNewAlerts: (([IntradayAlertItem]) -> Void)?

    private var process: Process?
    private var logHandle: FileHandle?
    private var generation: Int = 0
    private var intentionallyStopping = false
    private var startAttemptActive = false
    private var consecutiveHealthFailures = 0
    private var isRefreshingAuth = false
    private var refreshWaiters: [(Bool) -> Void] = []

    private var pollTimer: Timer?
    private var lastQuotePollAt: Date = .distantPast
    private var lastAlertPollAt: Date = .distantPast
    private var lastCalendarPollAt: Date = .distantPast
    private var isTradingDay: Bool?
    private var isSystemAsleep = false
    private var isDisplayAsleep = false
    private var isScreenLocked = false
    private var lastEmittedStateKey: String?

    private let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 6.0
        cfg.timeoutIntervalForResource = 12.0
        cfg.httpMaximumConnectionsPerHost = 2
        cfg.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        return URLSession(configuration: cfg)
    }()

    init(prefs: AppPreferences) {
        self.prefs = prefs
        if let raw = prefs.resolvedRemoteURL, let remote = ServerEndpoint.parseRemote(raw) {
            self.endpoint = remote
            self.isRemote = true
            self.attachedExternal = true
            self.repoPath = nil
            self.authSession = AuthTokenStore.load(for: remote.baseURLString)
        } else {
            self.repoPath = prefs.resolveRepoPath()
            if let rp = self.repoPath {
                self.endpoint = EnvReader.readEndpoint(repoPath: rp)
            }
            self.authSession = AuthTokenStore.load(for: self.endpoint.baseURLString)
        }
        installSystemObservers()
    }

    deinit {
        pollTimer?.invalidate()
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        DistributedNotificationCenter.default().removeObserver(self)
    }

    var logFileURL: URL? {
        guard let rp = repoPath else { return nil }
        return URL(fileURLWithPath: rp).appendingPathComponent("backend/data/logs/server.log")
    }

    func setNotificationAuth(_ auth: String) {
        guard notificationAuth != auth else { return }
        notificationAuth = auth
        emitStateChange()
    }

    func setPopoverVisible(_ visible: Bool) {
        guard isPopoverVisible != visible else { return }
        isPopoverVisible = visible
        if status == .running {
            scheduleNextPoll()
        }
    }

    func setViewingAlertsTab(_ viewing: Bool) {
        isViewingAlertsTab = viewing
        if viewing { clearUnread() }
    }

    func clearUnread() {
        guard unreadCount != 0 else { return }
        unreadCount = 0
        emitStateChange()
    }

    private func computeStateKey() -> String {
        let qStr: String
        if let q = liveQuote {
            qStr = String(format: "%@|%.2f|%.2f|%@|%d", q.code, q.price, q.chg, q.time, q.isLive ? 1 : 0)
        } else {
            qStr = ""
        }
        return [
            status.rawValue,
            endpoint.baseURLString,
            isRemote ? "1" : "0",
            attachedExternal ? "1" : "0",
            serverAuthEnabled ? "1" : "0",
            serverAuthRequired ? "1" : "0",
            authSession?.username ?? "",
            stale ? "1" : "0",
            staleFile ?? "",
            qStr,
            String(unreadCount),
            isSyncRunning ? "1" : "0",
            notificationAuth,
            lastError ?? "",
            prefs.showIndexInMenuBar ? "1" : "0",
            prefs.desktopNotifications ? "1" : "0",
            prefs.preventIdleSleep ? "1" : "0",
        ].joined(separator: "\u{1F}")
    }

    private func emitStateChange(force: Bool = false) {
        let key = computeStateKey()
        if !force && key == lastEmittedStateKey { return }
        lastEmittedStateKey = key
        onStateChange?()
    }

    func setRepoPath(_ path: String) {
        prefs.remoteServerURL = ""
        prefs.repoPathOverride = path
        repoPath = prefs.resolveRepoPath()
        restart()
    }

    func setRemoteServerURL(_ raw: String?) {
        assert(Thread.isMainThread)
        pollTimer?.invalidate()
        pollTimer = nil
        startAttemptActive = false
        stopOwned(wait: true)
        liveQuote = nil
        unreadCount = 0
        isSyncRunning = false
        stale = false
        staleFile = nil
        serverAuthEnabled = false
        serverAuthRequired = false
        authSession = nil
        isRefreshingAuth = false
        let waiters = refreshWaiters
        refreshWaiters = []
        waiters.forEach { $0(false) }

        let trimmed = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        prefs.remoteServerURL = trimmed
        status = .stopped
        onAuthChange?()
        emitStateChange(force: true)
        start()
    }

    func updateSleepAssertion() {
        let shouldKeepAwake = !isRemote && prefs.preventIdleSleep && (status == .running || status == .starting)
        sleepInhibitor.setEnabled(shouldKeepAwake)
    }

    func statePayload() -> [String: Any] {
        var dict: [String: Any] = [
            "scheme": endpoint.scheme,
            "host": endpoint.connectHost,
            "port": endpoint.port,
            "baseUrl": endpoint.baseURLString,
            "serverLabel": endpoint.displayLabel,
            "isRemote": isRemote,
            "status": status.rawValue,
            "attachedExternal": attachedExternal,
            "authEnabled": serverAuthEnabled,
            "authRequired": serverAuthRequired,
            "authUser": authSession?.username ?? "",
            "remoteServerURL": prefs.resolvedRemoteURL ?? "",
            "repoPath": repoPath ?? "",
            "appVersion": AppConstants.appVersion,
            "launchAtLogin": LaunchAgentManager.isEnabled,
            "desktopNotifications": prefs.desktopNotifications,
            "notificationAuth": notificationAuth,
            "preventIdleSleep": prefs.preventIdleSleep,
            "showIndexInMenuBar": prefs.showIndexInMenuBar,
            "unreadCount": unreadCount,
            "stale": stale,
            "staleFile": staleFile ?? "",
            "isSyncRunning": isSyncRunning,
            "lastError": lastError ?? "",
        ]
        if let pid = ownedPid { dict["ownedPid"] = Int(pid) }
        if let lq = liveQuote { dict["liveQuote"] = lq.dictionary }
        return dict
    }

    // MARK: - Lifecycle

    func start() {
        assert(Thread.isMainThread)
        if startAttemptActive { return }
        if status == .running, process?.isRunning == true || attachedExternal { return }

        if let raw = prefs.resolvedRemoteURL {
            guard let remote = ServerEndpoint.parseRemote(raw) else {
                isRemote = true
                attachedExternal = true
                repoPath = nil
                status = .error
                lastError = "远程服务器地址格式无效：\(raw)"
                updateSleepAssertion()
                emitStateChange(force: true)
                return
            }
            isRemote = true
            attachedExternal = true
            repoPath = nil
            endpoint = remote
            authSession = AuthTokenStore.load(for: remote.baseURLString)
            status = .starting
            lastError = nil
            consecutiveHealthFailures = 0
            startAttemptActive = true
            generation += 1
            let gen = generation
            updateSleepAssertion()
            onAuthChange?()
            emitStateChange(force: true)

            checkHealthWithError(timeout: 5.0) { [weak self] ok, info, err in
                DispatchQueue.main.async {
                    guard let self = self, self.generation == gen else { return }
                    if ok {
                        self.applyHealth(info)
                        self.finishConnectAfterHealth(generation: gen)
                    } else {
                        self.startAttemptActive = false
                        self.status = .error
                        self.lastError = Self.formatNetworkError(err, baseURL: remote.baseURLString)
                        self.updateSleepAssertion()
                        self.emitStateChange(force: true)
                    }
                }
            }
            return
        }

        isRemote = false
        repoPath = prefs.resolveRepoPath()
        guard let rp = repoPath else {
            status = .error
            lastError = "未找到 AIStock4A 项目目录（缺少 backend/main.py）。"
            updateSleepAssertion()
            emitStateChange(force: true)
            return
        }

        endpoint = EnvReader.readEndpoint(repoPath: rp)
        authSession = AuthTokenStore.load(for: endpoint.baseURLString)
        status = .starting
        lastError = nil
        attachedExternal = false
        consecutiveHealthFailures = 0
        startAttemptActive = true
        generation += 1
        let gen = generation
        updateSleepAssertion()
        onAuthChange?()
        emitStateChange(force: true)

        // First probe whether the configured port already hosts a healthy AIStock4A backend.
        checkHealth(timeout: 1.2) { [weak self] ok, info in
            DispatchQueue.main.async {
                guard let self = self, self.generation == gen else { return }
                if ok {
                    self.attachedExternal = true
                    self.applyHealth(info)
                    self.finishConnectAfterHealth(generation: gen)
                } else {
                    self.spawnBackend(repoPath: rp, generation: gen)
                }
            }
        }
    }

    private func finishConnectAfterHealth(generation gen: Int) {
        guard self.generation == gen else { return }
        if !serverAuthRequired {
            startAttemptActive = false
            markReady()
            return
        }
        guard let sess = authSession, !sess.accessToken.isEmpty else {
            startAttemptActive = false
            transitionToAuthRequired()
            return
        }
        guard let url = URL(string: endpoint.baseURLString + "/api/auth/me") else {
            startAttemptActive = false
            transitionToAuthRequired()
            return
        }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 5.0)
        req.httpMethod = "GET"
        req.setValue("Bearer \(sess.accessToken)", forHTTPHeaderField: "Authorization")
        session.dataTask(with: req) { [weak self] _, resp, err in
            DispatchQueue.main.async {
                guard let self = self, self.generation == gen else { return }
                if let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode) {
                    self.startAttemptActive = false
                    self.markReady()
                } else if let http = resp as? HTTPURLResponse, http.statusCode == 401 {
                    self.refreshAccessToken { ok in
                        guard self.generation == gen else { return }
                        self.startAttemptActive = false
                        if ok {
                            self.markReady()
                        } else {
                            self.clearStoredSession()
                            self.transitionToAuthRequired()
                        }
                    }
                } else {
                    self.startAttemptActive = false
                    self.status = .error
                    self.lastError = Self.formatNetworkError(err, baseURL: self.endpoint.baseURLString)
                    self.updateSleepAssertion()
                    self.onStateChange?()
                }
            }
        }.resume()
    }

    private func transitionToAuthRequired() {
        pollTimer?.invalidate()
        pollTimer = nil
        startAttemptActive = false
        liveQuote = nil
        unreadCount = 0
        isSyncRunning = false
        status = .authRequired
        lastError = nil
        updateSleepAssertion()
        onAuthChange?()
        emitStateChange(force: true)
    }

    private func clearStoredSession() {
        AuthTokenStore.clear(for: endpoint.baseURLString)
        authSession = nil
    }

    func login(username: String, password: String, completion: @escaping (Bool, String?) -> Void) {
        assert(Thread.isMainThread)
        let u = username.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !u.isEmpty, !password.isEmpty else {
            completion(false, "请填写用户名和密码")
            return
        }
        guard let url = URL(string: endpoint.baseURLString + "/api/auth/login"),
              let body = try? JSONSerialization.data(withJSONObject: ["username": u, "password": password]) else {
            completion(false, "服务器地址无效")
            return
        }
        let targetBase = endpoint.baseURLString
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 10.0)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        session.dataTask(with: req) { [weak self] data, resp, err in
            DispatchQueue.main.async {
                guard let self = self, self.endpoint.baseURLString == targetBase else { return }
                if let err = err {
                    completion(false, Self.formatNetworkError(err, baseURL: targetBase))
                    return
                }
                let obj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
                guard let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
                      let obj = obj,
                      let sess = Self.parseAuthSession(obj, fallbackRefresh: "", fallbackUser: u) else {
                    let detail = (obj?["detail"] as? String) ?? (obj?["message"] as? String)
                    let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                    completion(false, detail ?? "登录失败（HTTP \(code)）")
                    return
                }
                self.authSession = sess
                AuthTokenStore.save(sess, for: targetBase)
                self.generation += 1
                self.startAttemptActive = false
                self.onAuthChange?()
                self.markReady()
                completion(true, nil)
            }
        }.resume()
    }

    func logout(notifyServer: Bool = true) {
        assert(Thread.isMainThread)
        if notifyServer, let tok = authSession?.accessToken,
           let url = URL(string: endpoint.baseURLString + "/api/auth/logout") {
            var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 4.0)
            req.httpMethod = "POST"
            req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
            session.dataTask(with: req) { _, _, _ in }.resume()
        }
        clearStoredSession()
        liveQuote = nil
        unreadCount = 0
        isSyncRunning = false
        generation += 1
        if serverAuthRequired {
            transitionToAuthRequired()
        } else {
            onAuthChange?()
            onStateChange?()
        }
    }

    func handleWebAuthRequired() {
        assert(Thread.isMainThread)
        guard status != .authRequired else { return }
        clearStoredSession()
        if serverAuthRequired {
            generation += 1
            transitionToAuthRequired()
        } else {
            onAuthChange?()
            onStateChange?()
        }
    }

    func updateAuthFromWeb(accessToken: String, refreshToken: String, username: String, role: String) {
        assert(Thread.isMainThread)
        guard !accessToken.isEmpty else { return }
        let sess = AuthSession(
            accessToken: accessToken,
            refreshToken: refreshToken.isEmpty ? (authSession?.refreshToken ?? "") : refreshToken,
            username: username.isEmpty ? (authSession?.username ?? "") : username,
            role: role.isEmpty ? (authSession?.role ?? "admin") : role
        )
        authSession = sess
        AuthTokenStore.save(sess, for: endpoint.baseURLString)
        onStateChange?()
    }

    private func refreshAccessToken(completion: @escaping (Bool) -> Void) {
        assert(Thread.isMainThread)
        if isRefreshingAuth {
            refreshWaiters.append(completion)
            return
        }
        guard let rt = authSession?.refreshToken, !rt.isEmpty,
              let url = URL(string: endpoint.baseURLString + "/api/auth/refresh"),
              let body = try? JSONSerialization.data(withJSONObject: ["refresh_token": rt]) else {
            completion(false)
            return
        }
        let targetBase = endpoint.baseURLString
        let gen = generation
        let prevUser = authSession?.username ?? ""
        isRefreshingAuth = true
        refreshWaiters.append(completion)

        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 8.0)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        session.dataTask(with: req) { [weak self] data, resp, _ in
            DispatchQueue.main.async {
                guard let self = self else { return }
                let waiters = self.refreshWaiters
                self.refreshWaiters = []
                self.isRefreshingAuth = false

                guard self.generation == gen, self.endpoint.baseURLString == targetBase,
                      let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
                      let data = data,
                      let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let sess = Self.parseAuthSession(obj, fallbackRefresh: rt, fallbackUser: prevUser) else {
                    waiters.forEach { $0(false) }
                    return
                }
                self.authSession = sess
                AuthTokenStore.save(sess, for: targetBase)
                self.onAuthChange?()
                self.onStateChange?()
                waiters.forEach { $0(true) }
            }
        }.resume()
    }

    private static func parseAuthSession(_ obj: [String: Any], fallbackRefresh: String, fallbackUser: String) -> AuthSession? {
        guard let access = obj["access_token"] as? String, !access.isEmpty else { return nil }
        let refresh = (obj["refresh_token"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallbackRefresh
        let userDict = obj["user"] as? [String: Any]
        let username = (userDict?["username"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallbackUser
        let role = (userDict?["role"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "admin"
        return AuthSession(accessToken: access, refreshToken: refresh, username: username, role: role)
    }

    private static func formatNetworkError(_ err: Error?, baseURL: String) -> String {
        if let ns = err as NSError?, ns.domain == NSURLErrorDomain {
            switch ns.code {
            case NSURLErrorSecureConnectionFailed,
                 NSURLErrorServerCertificateHasBadDate,
                 NSURLErrorServerCertificateUntrusted,
                 NSURLErrorServerCertificateHasUnknownRoot,
                 NSURLErrorServerCertificateNotYetValid:
                return "HTTPS 证书不受信任（\(baseURL)）。请先将自签 CA 根证书导入 macOS「钥匙串访问」并设为始终信任。"
            case NSURLErrorAppTransportSecurityRequiresSecureConnection:
                return "系统禁止明文 HTTP 连接（\(baseURL)），请改用 https:// 地址。"
            case NSURLErrorTimedOut:
                return "连接远程服务器超时（\(baseURL)），请检查网络或云端防火墙端口。"
            case NSURLErrorCannotConnectToHost, NSURLErrorCannotFindHost, NSURLErrorNetworkConnectionLost, NSURLErrorNotConnectedToInternet:
                return "无法连接远程服务器（\(baseURL)），请确认地址、端口和服务已启动。"
            default:
                break
            }
        }
        return "无法连接远程服务器（\(baseURL)），请检查服务状态或网络。"
    }

    func restart() {
        assert(Thread.isMainThread)
        if isRemote {
            pollTimer?.invalidate()
            pollTimer = nil
            startAttemptActive = false
            status = .stopped
            onStateChange?()
            start()
            return
        }
        if attachedExternal { return }
        pollTimer?.invalidate()
        pollTimer = nil
        startAttemptActive = false
        stopOwned(wait: true)
        status = .stopped
        onStateChange?()
        start()
    }

    func stopOwned(wait: Bool = true) {
        pollTimer?.invalidate()
        pollTimer = nil
        guard let pid = ownedPid else {
            sleepInhibitor.setEnabled(false)
            return
        }
        intentionallyStopping = true
        generation += 1

        // Terminate the dedicated process group created via os.setsid() so FastAPI shutdown runs cleanly.
        _ = Darwin.kill(-pid, SIGTERM)
        _ = Darwin.kill(pid, SIGTERM)

        if wait {
            let deadline = Date().addingTimeInterval(4.0)
            while Date() < deadline {
                if Darwin.kill(pid, 0) != 0 && errno == ESRCH {
                    break
                }
                Thread.sleep(forTimeInterval: 0.05)
            }
            if Darwin.kill(pid, 0) == 0 {
                _ = Darwin.kill(-pid, SIGKILL)
                _ = Darwin.kill(pid, SIGKILL)
            }
        }

        try? logHandle?.close()
        logHandle = nil
        process = nil
        ownedPid = nil
        intentionallyStopping = false
        sleepInhibitor.setEnabled(false)
    }

    private func resolvePython(repoPath: String) -> String? {
        let fm = FileManager.default
        let candidates = [
            URL(fileURLWithPath: repoPath).appendingPathComponent(".venv/bin/python").path,
            URL(fileURLWithPath: repoPath).appendingPathComponent(".venv/bin/python3").path,
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/usr/bin/python3",
        ]
        return candidates.first { fm.isExecutableFile(atPath: $0) }
    }

    private func spawnBackend(repoPath: String, generation gen: Int) {
        guard let pythonPath = resolvePython(repoPath: repoPath) else {
            startAttemptActive = false
            status = .error
            lastError = "未找到可用的 Python 解释器（请先创建 .venv 或安装 Python 3.10+）。"
            updateSleepAssertion()
            onStateChange?()
            return
        }

        let fm = FileManager.default
        let logsDir = URL(fileURLWithPath: repoPath).appendingPathComponent("backend/data/logs", isDirectory: true)
        let logURL = logsDir.appendingPathComponent("server.log")
        do {
            try fm.createDirectory(at: logsDir, withIntermediateDirectories: true)
            if !fm.fileExists(atPath: logURL.path) {
                fm.createFile(atPath: logURL.path, contents: nil)
            }
            // Rotate if server.log grows beyond 5 MB.
            if let attrs = try? fm.attributesOfItem(atPath: logURL.path),
               let size = attrs[.size] as? UInt64, size > 5 * 1024 * 1024 {
                let backup = logsDir.appendingPathComponent("server.log.1")
                try? fm.removeItem(at: backup)
                try? fm.moveItem(at: logURL, to: backup)
                fm.createFile(atPath: logURL.path, contents: nil)
            }
            let handle = try FileHandle(forWritingTo: logURL)
            try handle.seekToEnd()
            let stamp = ISO8601DateFormatter().string(from: Date())
            if let header = "\n===== AIStock4A.app start \(stamp) (\(endpoint.bindHost):\(endpoint.port)) =====\n".data(using: .utf8) {
                try handle.write(contentsOf: header)
            }
            self.logHandle = handle
        } catch {
            startAttemptActive = false
            status = .error
            lastError = "无法写入日志文件：\(error.localizedDescription)"
            updateSleepAssertion()
            onStateChange?()
            return
        }

        let backendDir = URL(fileURLWithPath: repoPath).appendingPathComponent("backend").path
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonPath)
        // Ensure uvicorn leads its own process group (Foundation.Process usually sets this already,
        // in which case setsid() raises EPERM) with zero shell interpolation.
        let bootstrap = "import os, sys\nif os.getpgrp() != os.getpid(): os.setsid()\nos.execv(sys.executable, [sys.executable, '-m', 'uvicorn', 'main:app', '--host', sys.argv[1], '--port', sys.argv[2], '--app-dir', sys.argv[3]])"
        proc.arguments = ["-c", bootstrap, endpoint.bindHost, String(endpoint.port), backendDir]
        proc.currentDirectoryURL = URL(fileURLWithPath: repoPath)

        var env = ProcessInfo.processInfo.environment
        let venvBin = URL(fileURLWithPath: repoPath).appendingPathComponent(".venv/bin").path
        let existingPath = env["PATH"] ?? "/usr/bin:/bin"
        env["PATH"] = "\(venvBin):/opt/homebrew/bin:/usr/local/bin:\(existingPath)"
        env["PYTHONUNBUFFERED"] = "1"
        env["HOST"] = endpoint.bindHost
        env["PORT"] = String(endpoint.port)
        env["LANG"] = env["LANG"] ?? "en_US.UTF-8"
        env["LC_ALL"] = env["LC_ALL"] ?? "en_US.UTF-8"
        proc.environment = env
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = logHandle
        proc.standardError = logHandle

        proc.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self = self, self.generation == gen else { return }
                try? self.logHandle?.close()
                self.logHandle = nil
                self.process = nil
                self.ownedPid = nil
                if !self.intentionallyStopping {
                    self.startAttemptActive = false
                    self.status = .error
                    self.lastError = "后端进程已退出（退出码 \(p.terminationStatus)），请查看运行日志。"
                    self.pollTimer?.invalidate()
                    self.pollTimer = nil
                    self.updateSleepAssertion()
                    self.onStateChange?()
                }
            }
        }

        do {
            try proc.run()
            self.process = proc
            self.ownedPid = proc.processIdentifier
            self.attachedExternal = false
            self.waitForHealth(generation: gen, remaining: 60)
        } catch {
            try? logHandle?.close()
            logHandle = nil
            startAttemptActive = false
            status = .error
            lastError = "启动后端失败：\(error.localizedDescription)"
            updateSleepAssertion()
            onStateChange?()
        }
    }

    private func waitForHealth(generation gen: Int, remaining: Int) {
        guard self.generation == gen else { return }
        if remaining <= 0 {
            startAttemptActive = false
            status = .error
            lastError = "等待后端就绪超时（\(endpoint.baseURLString)），请查看运行日志。"
            updateSleepAssertion()
            onStateChange?()
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            guard let self = self, self.generation == gen else { return }
            if self.process?.isRunning == false { return }
            self.checkHealth(timeout: 1.5) { ok, info in
                DispatchQueue.main.async {
                    guard self.generation == gen else { return }
                    if ok {
                        self.applyHealth(info)
                        self.finishConnectAfterHealth(generation: gen)
                    } else {
                        self.waitForHealth(generation: gen, remaining: remaining - 1)
                    }
                }
            }
        }
    }

    private func markReady() {
        status = .running
        lastError = nil
        consecutiveHealthFailures = 0
        updateSleepAssertion()
        startPollingLoop()
        emitStateChange(force: true)
        onServerReady?()
        pollNow(forceQuote: true)
    }

    // MARK: - Polling & System Observers

    private func shouldPausePolling() -> Bool {
        if isSystemAsleep { return true }
        if isDisplayAsleep || isScreenLocked {
            // 仅在本地模式显式开启锁屏保活且处于交易时段时保持锁屏巡检；
            // 远程模式或休市时段一律停表，避免无谓耗电。
            let keepLocalAlive = !isRemote && prefs.preventIdleSleep && isCurrentlyTradingHours()
            return !keepLocalAlive
        }
        return false
    }

    private func installSystemObservers() {
        let ws = NSWorkspace.shared.notificationCenter
        ws.addObserver(self, selector: #selector(handleSystemSleep), name: NSWorkspace.willSleepNotification, object: nil)
        ws.addObserver(self, selector: #selector(handleSystemWake), name: NSWorkspace.didWakeNotification, object: nil)
        ws.addObserver(self, selector: #selector(handleDisplaySleep), name: NSWorkspace.screensDidSleepNotification, object: nil)
        ws.addObserver(self, selector: #selector(handleDisplayWake), name: NSWorkspace.screensDidWakeNotification, object: nil)

        let dc = DistributedNotificationCenter.default()
        dc.addObserver(self, selector: #selector(handleScreenLocked), name: Notification.Name("com.apple.screenIsLocked"), object: nil)
        dc.addObserver(self, selector: #selector(handleScreenUnlocked), name: Notification.Name("com.apple.screenIsUnlocked"), object: nil)
    }

    @objc private func handleSystemSleep() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.isSystemAsleep = true
            self.pollTimer?.invalidate()
            self.pollTimer = nil
        }
    }

    @objc private func handleDisplaySleep() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.isDisplayAsleep = true
            if self.shouldPausePolling() {
                self.pollTimer?.invalidate()
                self.pollTimer = nil
            }
        }
    }

    @objc private func handleScreenLocked() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.isScreenLocked = true
            if self.shouldPausePolling() {
                self.pollTimer?.invalidate()
                self.pollTimer = nil
            }
        }
    }

    @objc private func handleSystemWake() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.isSystemAsleep = false
            self.resumePollingIfReady()
        }
    }

    @objc private func handleDisplayWake() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.isDisplayAsleep = false
            self.resumePollingIfReady()
        }
    }

    @objc private func handleScreenUnlocked() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.isScreenLocked = false
            self.isDisplayAsleep = false
            self.isSystemAsleep = false
            self.resumePollingIfReady()
        }
    }

    private func resumePollingIfReady() {
        updateSleepAssertion()
        guard !shouldPausePolling() else { return }
        if status == .running {
            pollNow(forceQuote: true)
        } else if status == .error && !startAttemptActive {
            start()
        }
    }

    private func startPollingLoop() {
        scheduleNextPoll()
    }

    private func currentPollInterval() -> (interval: TimeInterval, tolerance: TimeInterval) {
        if isSyncRunning { return (12.0, 2.0) }
        if isPopoverVisible { return (20.0, 5.0) }
        if isCurrentlyTradingHours() { return (25.0, 5.0) }
        // 休市 / 夜间 / 周末且面板关闭：拉长至 3 分钟并允许 30 秒系统合并唤醒（App Nap 友好）
        return (180.0, 30.0)
    }

    private func scheduleNextPoll() {
        pollTimer?.invalidate()
        pollTimer = nil
        guard status == .running || status == .error else { return }
        if shouldPausePolling() { return }
        let (interval, tol) = currentPollInterval()
        let timer = Timer(timeInterval: interval, repeats: false) { [weak self] _ in
            self?.pollTick()
        }
        timer.tolerance = tol
        RunLoop.main.add(timer, forMode: .common)
        pollTimer = timer
    }

    func pollNow(forceQuote: Bool) {
        if forceQuote {
            lastQuotePollAt = .distantPast
            lastAlertPollAt = .distantPast
        }
        pollTick()
    }

    private func pollTick() {
        if status == .authRequired || shouldPausePolling() {
            pollTimer?.invalidate()
            pollTimer = nil
            return
        }
        let gen = generation
        checkHealth(timeout: isRemote ? 4.0 : 2.5) { [weak self] ok, info in
            DispatchQueue.main.async {
                guard let self = self, self.generation == gen, self.status != .authRequired else { return }
                if ok {
                    let wasDown = (self.status != .running)
                    self.consecutiveHealthFailures = 0
                    self.applyHealth(info)
                    if self.serverAuthRequired && self.authSession == nil {
                        self.transitionToAuthRequired()
                        return
                    }
                    if wasDown {
                        self.status = .running
                        self.lastError = nil
                        self.updateSleepAssertion()
                        self.onServerReady?()
                    }
                    self.emitStateChange()
                    self.pollSecondaryData()
                } else {
                    self.consecutiveHealthFailures += 1
                    if self.consecutiveHealthFailures >= 3 && self.status == .running {
                        self.status = .error
                        if self.isRemote {
                            self.lastError = "无法连接远程服务器（\(self.endpoint.displayLabel)）。"
                        } else {
                            self.lastError = self.attachedExternal
                                ? "外部服务已断开连接（:\(self.endpoint.port)）。"
                                : "无法连接本地后端（:\(self.endpoint.port)）。"
                        }
                        self.emitStateChange()
                    }
                }
                self.scheduleNextPoll()
            }
        }
    }

    private func pollSecondaryData() {
        let now = Date()
        if now.timeIntervalSince(lastCalendarPollAt) > 1800 {
            lastCalendarPollAt = now
            fetchTradingCalendar()
        }
        let trading = isCurrentlyTradingHours()
        let active = trading || isPopoverVisible
        let quoteInterval: TimeInterval = active ? 20 : (liveQuote == nil ? 60 : (isTradingDay != false ? 300 : 1800))
        if (prefs.showIndexInMenuBar || isPopoverVisible) && now.timeIntervalSince(lastQuotePollAt) >= quoteInterval {
            lastQuotePollAt = now
            fetchIndexQuote(tryLive: trading)
        }
        let alertInterval: TimeInterval = isSyncRunning ? 12 : (active ? 25 : 180)
        if now.timeIntervalSince(lastAlertPollAt) >= alertInterval {
            lastAlertPollAt = now
            fetchIntradayAlerts()
            fetchSyncRunning()
        }
    }

    private func isCurrentlyTradingHours() -> Bool {
        if isTradingDay == false { return false }
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "Asia/Shanghai") ?? .current
        let now = Date()
        let wd = cal.component(.weekday, from: now)
        if wd == 1 || wd == 7 { return false }
        let mins = cal.component(.hour, from: now) * 60 + cal.component(.minute, from: now)
        let morning = (9 * 60 + 20)...(11 * 60 + 35)
        let afternoon = (12 * 60 + 55)...(15 * 60 + 5)
        return morning.contains(mins) || afternoon.contains(mins)
    }

    private func applyHealth(_ info: [String: Any]?) {
        guard let info = info else { return }
        stale = (info["stale"] as? Bool) ?? false
        staleFile = info["code_file"] as? String
        if let enabled = info["auth_enabled"] as? Bool {
            serverAuthEnabled = enabled
        }
        if let required = info["auth_required"] as? Bool {
            serverAuthRequired = required
        }
    }

    // MARK: - HTTP Helpers

    private func fetchJSON(path: String, timeout: TimeInterval = 5.0, allowRetry: Bool = true, completion: @escaping ([String: Any]?) -> Void) {
        let targetBase = endpoint.baseURLString
        let gen = generation
        guard let url = URL(string: targetBase + path) else {
            completion(nil)
            return
        }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: timeout)
        req.httpMethod = "GET"
        if path != "/api/health", let tok = authSession?.accessToken, !tok.isEmpty {
            req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
        }
        session.dataTask(with: req) { [weak self] data, resp, _ in
            guard let self = self else { completion(nil); return }
            if let http = resp as? HTTPURLResponse, http.statusCode == 401, path != "/api/health" {
                if allowRetry {
                    DispatchQueue.main.async {
                        guard self.generation == gen, self.endpoint.baseURLString == targetBase else {
                            completion(nil)
                            return
                        }
                        self.refreshAccessToken { ok in
                            if ok {
                                self.fetchJSON(path: path, timeout: timeout, allowRetry: false, completion: completion)
                            } else {
                                if self.serverAuthRequired {
                                    self.handleWebAuthRequired()
                                }
                                completion(nil)
                            }
                        }
                    }
                } else {
                    DispatchQueue.main.async {
                        if self.generation == gen && self.serverAuthRequired {
                            self.handleWebAuthRequired()
                        }
                    }
                    completion(nil)
                }
                return
            }
            guard let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
                  let data = data,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                completion(nil)
                return
            }
            completion(obj)
        }.resume()
    }

    private func checkHealthWithError(timeout: TimeInterval, completion: @escaping (Bool, [String: Any]?, Error?) -> Void) {
        guard let url = URL(string: endpoint.baseURLString + "/api/health") else {
            completion(false, nil, nil)
            return
        }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: timeout)
        req.httpMethod = "GET"
        session.dataTask(with: req) { data, resp, err in
            guard let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
                  let data = data,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let inner = obj["data"] as? [String: Any],
                  (inner["ok"] as? Bool) == true else {
                completion(false, nil, err)
                return
            }
            completion(true, inner, nil)
        }.resume()
    }

    private func checkHealth(timeout: TimeInterval, completion: @escaping (Bool, [String: Any]?) -> Void) {
        checkHealthWithError(timeout: timeout) { ok, info, _ in
            completion(ok, info)
        }
    }

    private func fetchTradingCalendar() {
        fetchJSON(path: "/api/jobs/calendar", timeout: 3.0) { [weak self] obj in
            guard let data = obj?["data"] as? [String: Any],
                  let flag = data["is_trading_day"] as? Bool else { return }
            DispatchQueue.main.async { self?.isTradingDay = flag }
        }
    }

    private func fetchIndexQuote(tryLive: Bool) {
        if tryLive {
            fetchJSON(path: "/api/live/sh000001", timeout: 4.0) { [weak self] obj in
                if let data = obj?["data"] as? [String: Any],
                   let price = Self.toDouble(data["price"]),
                   let chg = Self.toDouble(data["chg"]),
                   ((data["is_today"] as? Bool) ?? false) {
                    let quote = LiveQuote(
                        code: "sh000001",
                        name: (data["name"] as? String) ?? "上证指数",
                        price: price,
                        chg: chg,
                        time: (data["time"] as? String) ?? "",
                        isLive: true
                    )
                    DispatchQueue.main.async {
                        guard let self = self else { return }
                        if self.liveQuote != quote {
                            self.liveQuote = quote
                            self.emitStateChange()
                        }
                    }
                } else {
                    self?.fetchSnapshotIndexQuote()
                }
            }
        } else {
            fetchSnapshotIndexQuote()
        }
    }

    private func fetchSnapshotIndexQuote() {
        fetchJSON(path: "/api/market", timeout: 3.5) { [weak self] obj in
            guard let data = obj?["data"] as? [String: Any],
                  let indices = data["indices"] as? [[String: Any]] else { return }
            let sse = indices.first(where: { ($0["code"] as? String) == "sh000001" }) ?? indices.first
            guard let row = sse,
                  let price = Self.toDouble(row["price"]),
                  let chg = Self.toDouble(row["chg"]) else { return }
            let isLive = (row["is_live"] as? Bool) ?? false
            let qTime = (row["quote_time"] as? String) ?? ""
            let gen = (data["date"] as? String) ?? ""
            let quote = LiveQuote(
                code: (row["code"] as? String) ?? "sh000001",
                name: (row["name"] as? String) ?? "上证指数",
                price: price,
                chg: chg,
                time: (isLive && !qTime.isEmpty) ? qTime : gen,
                isLive: isLive
            )
            DispatchQueue.main.async {
                guard let self = self else { return }
                if self.liveQuote != quote {
                    self.liveQuote = quote
                    self.emitStateChange()
                }
            }
        }
    }

    private func fetchSyncRunning() {
        fetchJSON(path: "/api/sync/status", timeout: 2.5) { [weak self] obj in
            guard let data = obj?["data"] as? [String: Any],
                  let running = data["running"] as? Bool else { return }
            DispatchQueue.main.async {
                guard let self = self else { return }
                if self.isSyncRunning != running {
                    self.isSyncRunning = running
                    self.emitStateChange()
                    self.scheduleNextPoll()
                }
            }
        }
    }

    private func fetchIntradayAlerts() {
        fetchJSON(path: "/api/alerts/intraday/history", timeout: 3.0) { [weak self] obj in
            guard let self = self,
                  let data = obj?["data"] as? [String: Any],
                  let rawItems = data["items"] as? [[String: Any]] else { return }
            let dateStr = (data["date"] as? String) ?? Self.todayCN()
            let parsed: [IntradayAlertItem] = rawItems.compactMap { it in
                let key = (it["key"] as? String) ?? (it["id"] as? String) ?? ""
                guard !key.isEmpty else { return nil }
                let priceText: String
                if let p = Self.toDouble(it["price"]) {
                    priceText = String(format: "%.2f", p)
                } else {
                    priceText = (it["price"] as? String) ?? "—"
                }
                return IntradayAlertItem(
                    key: key,
                    code: (it["code"] as? String) ?? "",
                    name: (it["name"] as? String) ?? "",
                    side: (it["side"] as? String) ?? "info",
                    group: (it["group"] as? String) ?? "",
                    label: (it["label"] as? String) ?? "",
                    reason: (it["reason"] as? String) ?? "",
                    grade: (it["grade"] as? String) ?? "",
                    priceText: priceText,
                    time: (it["time"] as? String) ?? ""
                )
            }

            DispatchQueue.main.async {
                self.reconcileAlerts(dateStr: dateStr, items: parsed)
            }
        }
    }

    private func reconcileAlerts(dateStr: String, items: [IntradayAlertItem]) {
        if prefs.seenAlertDate != dateStr {
            prefs.seenAlertDate = dateStr
            prefs.seenAlertKeys = []
            if !prefs.hasSeededAlerts {
                prefs.seenAlertKeys = Set(items.map(\.key))
                prefs.hasSeededAlerts = true
                onStateChange?()
                return
            }
        }
        var seen = prefs.seenAlertKeys
        if !prefs.hasSeededAlerts {
            seen.formUnion(items.map(\.key))
            prefs.seenAlertKeys = seen
            prefs.hasSeededAlerts = true
            return
        }
        let fresh = items.filter { !seen.contains($0.key) }
        guard !fresh.isEmpty else { return }
        seen.formUnion(fresh.map(\.key))
        prefs.seenAlertKeys = seen
        if !isViewingAlertsTab {
            unreadCount += fresh.count
        }
        emitStateChange(force: true)
        onNewAlerts?(fresh)
    }

    func triggerQuickSync(mode: String = "quick", allowRetry: Bool = true, completion: ((Bool, String) -> Void)? = nil) {
        guard ["quick", "rebuild", "eod", "full"].contains(mode),
              let url = URL(string: endpoint.baseURLString + "/api/sync/run"),
              let body = try? JSONSerialization.data(withJSONObject: ["mode": mode]) else {
            completion?(false, "参数无效")
            return
        }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 8.0)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let tok = authSession?.accessToken, !tok.isEmpty {
            req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
        }
        req.httpBody = body
        session.dataTask(with: req) { [weak self] data, resp, err in
            DispatchQueue.main.async {
                if let err = err {
                    completion?(false, err.localizedDescription)
                    return
                }
                if let http = resp as? HTTPURLResponse, http.statusCode == 401 {
                    if allowRetry, let self = self {
                        self.refreshAccessToken { ok in
                            if ok {
                                self.triggerQuickSync(mode: mode, allowRetry: false, completion: completion)
                            } else {
                                if self.serverAuthRequired { self.handleWebAuthRequired() }
                                completion?(false, "请先登录")
                            }
                        }
                    } else {
                        if self?.serverAuthRequired == true { self?.handleWebAuthRequired() }
                        completion?(false, "请先登录")
                    }
                    return
                }
                guard let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
                      let data = data,
                      let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let inner = obj["data"] as? [String: Any] else {
                    completion?(false, "同步请求失败")
                    return
                }
                let started = (inner["started"] as? Bool) ?? false
                let reason = (inner["reason"] as? String) ?? ""
                if started {
                    self?.isSyncRunning = true
                    self?.emitStateChange(force: true)
                    self?.scheduleNextPoll()
                }
                completion?(started, reason)
            }
        }.resume()
    }

    func readLogTail(maxBytes: Int = 2400) -> String {
        guard let url = logFileURL,
              let handle = try? FileHandle(forReadingFrom: url) else {
            return ""
        }
        defer { try? handle.close() }
        do {
            let size = try handle.seekToEnd()
            let offset = size > UInt64(maxBytes) ? size - UInt64(maxBytes) : 0
            try handle.seek(toOffset: offset)
            let data = try handle.readToEnd() ?? Data()
            var text = String(data: data, encoding: .utf8) ?? ""
            if offset > 0, let nl = text.firstIndex(of: "\n") {
                text = String(text[text.index(after: nl)...])
            }
            return text.trimmingCharacters(in: .whitespacesAndNewlines)
        } catch {
            return ""
        }
    }

    private static func toDouble(_ v: Any?) -> Double? {
        if let d = v as? Double { return d }
        if let n = v as? NSNumber { return n.doubleValue }
        if let s = v as? String { return Double(s) }
        return nil
    }

    private static func todayCN() -> String {
        let df = DateFormatter()
        df.dateFormat = "yyyy-MM-dd"
        df.timeZone = TimeZone(identifier: "Asia/Shanghai") ?? .current
        return df.string(from: Date())
    }
}
