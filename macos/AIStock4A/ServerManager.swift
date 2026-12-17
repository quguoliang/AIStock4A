import Cocoa
import Foundation

enum ServerStatus: String {
    case starting
    case running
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
    private(set) var ownedPid: pid_t?
    private(set) var lastError: String?
    private(set) var stale = false
    private(set) var staleFile: String?
    private(set) var liveQuote: LiveQuote?
    private(set) var unreadCount = 0
    private(set) var isSyncRunning = false
    private(set) var isViewingAlertsTab = false
    private(set) var notificationAuth = "unknown"

    var onStateChange: (() -> Void)?
    var onServerReady: (() -> Void)?
    var onNewAlerts: (([IntradayAlertItem]) -> Void)?

    private var process: Process?
    private var logHandle: FileHandle?
    private var generation: Int = 0
    private var intentionallyStopping = false
    private var startAttemptActive = false
    private var consecutiveHealthFailures = 0

    private var pollTimer: Timer?
    private var lastQuotePollAt: Date = .distantPast
    private var lastAlertPollAt: Date = .distantPast
    private var lastCalendarPollAt: Date = .distantPast
    private var isTradingDay: Bool?

    private let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 4.0
        cfg.timeoutIntervalForResource = 6.0
        cfg.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        return URLSession(configuration: cfg)
    }()

    init(prefs: AppPreferences) {
        self.prefs = prefs
        self.repoPath = prefs.resolveRepoPath()
        if let rp = self.repoPath {
            self.endpoint = EnvReader.readEndpoint(repoPath: rp)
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
        onStateChange?()
    }

    func setViewingAlertsTab(_ viewing: Bool) {
        isViewingAlertsTab = viewing
        if viewing { clearUnread() }
    }

    func clearUnread() {
        guard unreadCount != 0 else { return }
        unreadCount = 0
        onStateChange?()
    }

    func setRepoPath(_ path: String) {
        prefs.repoPathOverride = path
        repoPath = prefs.resolveRepoPath()
        restart()
    }

    func updateSleepAssertion() {
        let shouldKeepAwake = prefs.preventIdleSleep && (status == .running || status == .starting)
        sleepInhibitor.setEnabled(shouldKeepAwake)
    }

    func statePayload() -> [String: Any] {
        var dict: [String: Any] = [
            "host": endpoint.connectHost,
            "port": endpoint.port,
            "baseUrl": endpoint.baseURLString,
            "status": status.rawValue,
            "attachedExternal": attachedExternal,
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

        repoPath = prefs.resolveRepoPath()
        guard let rp = repoPath else {
            status = .error
            lastError = "未找到 AIStock4A 项目目录（缺少 backend/main.py）。"
            updateSleepAssertion()
            onStateChange?()
            return
        }

        endpoint = EnvReader.readEndpoint(repoPath: rp)
        status = .starting
        lastError = nil
        attachedExternal = false
        consecutiveHealthFailures = 0
        startAttemptActive = true
        generation += 1
        let gen = generation
        updateSleepAssertion()
        onStateChange?()

        // First probe whether the configured port already hosts a healthy AIStock4A backend.
        checkHealth(timeout: 1.2) { [weak self] ok, info in
            DispatchQueue.main.async {
                guard let self = self, self.generation == gen else { return }
                if ok {
                    self.startAttemptActive = false
                    self.attachedExternal = true
                    self.applyHealth(info)
                    self.markReady()
                } else {
                    self.spawnBackend(repoPath: rp, generation: gen)
                }
            }
        }
    }

    func restart() {
        assert(Thread.isMainThread)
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
                        self.startAttemptActive = false
                        self.applyHealth(info)
                        self.markReady()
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
        onStateChange?()
        onServerReady?()
        pollNow(forceQuote: true)
    }

    // MARK: - Polling & System Observers

    private func installSystemObservers() {
        NSWorkspace.shared.notificationCenter.addObserver(
            self,
            selector: #selector(handleWakeOrUnlock),
            name: NSWorkspace.didWakeNotification,
            object: nil
        )
        DistributedNotificationCenter.default().addObserver(
            self,
            selector: #selector(handleWakeOrUnlock),
            name: Notification.Name("com.apple.screenIsUnlocked"),
            object: nil
        )
    }

    @objc private func handleWakeOrUnlock() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.updateSleepAssertion()
            if self.status == .running {
                self.pollNow(forceQuote: true)
            } else if self.status == .error && !self.startAttemptActive {
                self.start()
            }
        }
    }

    private func startPollingLoop() {
        pollTimer?.invalidate()
        let timer = Timer(timeInterval: 15.0, repeats: true) { [weak self] _ in
            self?.pollTick()
        }
        timer.tolerance = 3.0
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
        let gen = generation
        checkHealth(timeout: 2.5) { [weak self] ok, info in
            DispatchQueue.main.async {
                guard let self = self, self.generation == gen else { return }
                if ok {
                    let wasDown = (self.status != .running)
                    self.consecutiveHealthFailures = 0
                    self.applyHealth(info)
                    if wasDown {
                        self.status = .running
                        self.lastError = nil
                        self.updateSleepAssertion()
                        self.onServerReady?()
                    }
                    self.onStateChange?()
                    self.pollSecondaryData()
                } else {
                    self.consecutiveHealthFailures += 1
                    if self.consecutiveHealthFailures >= 3 && self.status == .running {
                        self.status = .error
                        self.lastError = self.attachedExternal
                            ? "外部服务已断开连接（:\(self.endpoint.port)）。"
                            : "无法连接本地后端（:\(self.endpoint.port)）。"
                        self.onStateChange?()
                    }
                }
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
        let quoteInterval: TimeInterval = trading ? 20 : 60
        if prefs.showIndexInMenuBar && now.timeIntervalSince(lastQuotePollAt) >= quoteInterval {
            lastQuotePollAt = now
            fetchIndexQuote(tryLive: trading)
        }
        let alertInterval: TimeInterval = trading ? 20 : 45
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
    }

    // MARK: - HTTP Helpers

    private func fetchJSON(path: String, timeout: TimeInterval = 4.0, completion: @escaping ([String: Any]?) -> Void) {
        guard let url = URL(string: endpoint.baseURLString + path) else {
            completion(nil)
            return
        }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: timeout)
        req.httpMethod = "GET"
        session.dataTask(with: req) { data, resp, _ in
            guard let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
                  let data = data,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                completion(nil)
                return
            }
            completion(obj)
        }.resume()
    }

    private func checkHealth(timeout: TimeInterval, completion: @escaping (Bool, [String: Any]?) -> Void) {
        fetchJSON(path: "/api/health", timeout: timeout) { obj in
            guard let obj = obj,
                  let data = obj["data"] as? [String: Any],
                  (data["ok"] as? Bool) == true else {
                completion(false, nil)
                return
            }
            completion(true, data)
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
                   let chg = Self.toDouble(data["chg"]) {
                    let quote = LiveQuote(
                        code: "sh000001",
                        name: (data["name"] as? String) ?? "上证指数",
                        price: price,
                        chg: chg,
                        time: (data["time"] as? String) ?? "",
                        isLive: (data["is_today"] as? Bool) ?? true
                    )
                    DispatchQueue.main.async {
                        self?.liveQuote = quote
                        self?.onStateChange?()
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
        fetchJSON(path: "/api/market", timeout: 3.0) { [weak self] obj in
            guard let data = obj?["data"] as? [String: Any],
                  let indices = data["indices"] as? [[String: Any]] else { return }
            let sse = indices.first(where: { ($0["code"] as? String) == "sh000001" }) ?? indices.first
            guard let row = sse,
                  let price = Self.toDouble(row["price"]),
                  let chg = Self.toDouble(row["chg"]) else { return }
            let gen = (data["date"] as? String) ?? ""
            let quote = LiveQuote(
                code: (row["code"] as? String) ?? "sh000001",
                name: (row["name"] as? String) ?? "上证指数",
                price: price,
                chg: chg,
                time: gen,
                isLive: false
            )
            DispatchQueue.main.async {
                self?.liveQuote = quote
                self?.onStateChange?()
            }
        }
    }

    private func fetchSyncRunning() {
        fetchJSON(path: "/api/sync/status", timeout: 2.5) { [weak self] obj in
            guard let data = obj?["data"] as? [String: Any],
                  let running = data["running"] as? Bool else { return }
            DispatchQueue.main.async {
                if self?.isSyncRunning != running {
                    self?.isSyncRunning = running
                    self?.onStateChange?()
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
        onStateChange?()
        onNewAlerts?(fresh)
    }

    func triggerQuickSync(mode: String = "quick", completion: ((Bool, String) -> Void)? = nil) {
        guard ["quick", "rebuild", "eod", "full"].contains(mode),
              let url = URL(string: endpoint.baseURLString + "/api/sync/run"),
              let body = try? JSONSerialization.data(withJSONObject: ["mode": mode]) else {
            completion?(false, "参数无效")
            return
        }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 5.0)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        session.dataTask(with: req) { [weak self] data, resp, err in
            DispatchQueue.main.async {
                if let err = err {
                    completion?(false, err.localizedDescription)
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
                self?.isSyncRunning = true
                self?.onStateChange?()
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
