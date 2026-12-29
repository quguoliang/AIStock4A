import Cocoa
import UserNotifications
import WebKit

private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
    weak var delegate: WKScriptMessageHandler?
    init(delegate: WKScriptMessageHandler) { self.delegate = delegate }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        delegate?.userContentController(userContentController, didReceive: message)
    }
}

private final class FloatingPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate, UNUserNotificationCenterDelegate {
    private let prefs = AppPreferences()
    private lazy var server = ServerManager(prefs: prefs)

    private var statusItem: NSStatusItem!
    private var appearanceObservation: NSKeyValueObservation?
    private var panel: FloatingPanel!
    private var panelContainer: NSView!
    private var nativeLoadingOverlay: NSView!
    private var nativeLoadingBrandLabel: NSTextField!
    private var nativeLoadingEyebrowLabel: NSTextField!
    private var nativeLoadingStatusLabel: NSTextField!
    private var nativeLoadingRuleLayer: CALayer?
    private var nativeLoadingCandleLayers: [CALayer] = []
    private var webView: WKWebView?
    private var idleUnloadTimer: Timer?
    private var webReadyTimeoutTimer: Timer?
    private var globalClickMonitor: Any?
    private var localKeyMonitor: Any?
    private var sigTermSource: DispatchSourceSignal?
    private var sigIntSource: DispatchSourceSignal?

    private let panelDefaultSize = NSSize(width: 476, height: 604)
    private let webViewIdleUnloadDelay: TimeInterval = 1800.0
    private var isDarkTheme: Bool = {
        let saved = UserDefaults.standard.string(forKey: "astock_theme")
        if saved == "light" { return false }
        if saved == "dark" { return true }
        return true
    }()
    private var webLoadedRemote = false
    private var webReady = false
    private var showingServerConfig = false
    private var pendingTab: String?
    private var lastFallbackSignature: String?
    private var lastStatusBarSignature: String?
    private var lastClosedByGlobalAt: Date = .distantPast
    private var lastClosedByGlobalPoint: NSPoint = .zero

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Keep only one instance running; ask existing instance to reveal its popover.
        if let bid = Bundle.main.bundleIdentifier {
            let others = NSRunningApplication.runningApplications(withBundleIdentifier: bid)
                .filter { $0 != NSRunningApplication.current }
            if !others.isEmpty {
                DistributedNotificationCenter.default().postNotificationName(
                    AppConstants.showPopoverNotification,
                    object: nil,
                    userInfo: nil,
                    deliverImmediately: true
                )
                NSApp.terminate(nil)
                return
            }
        }

        NSApp.setActivationPolicy(.accessory)
        installSignalHandlers()
        setupStatusItem()
        setupWebViewAndPopover()
        setupNotifications()
        bindServerCallbacks()

        DistributedNotificationCenter.default().addObserver(
            self,
            selector: #selector(handleShowPopoverNotification),
            name: AppConstants.showPopoverNotification,
            object: nil
        )
        NSWorkspace.shared.notificationCenter.addObserver(
            self,
            selector: #selector(handleSpaceOrScreenChange),
            name: NSWorkspace.activeSpaceDidChangeNotification,
            object: nil
        )
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleSpaceOrScreenChange),
            name: NSApplication.didChangeScreenParametersNotification,
            object: nil
        )

        // 延迟创建 WKWebView：启动时零 WebKit 辅助进程，首次点击菜单栏才加载。
        server.start()
        updateStatusBar()
    }

    func applicationWillTerminate(_ notification: Notification) {
        stopEventMonitors()
        teardownWebView()
        server.stopOwned(wait: true)
    }

    private func installSignalHandlers() {
        signal(SIGTERM, SIG_IGN)
        let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        term.setEventHandler { NSApp.terminate(nil) }
        term.resume()
        sigTermSource = term

        signal(SIGINT, SIG_IGN)
        let intr = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
        intr.setEventHandler { NSApp.terminate(nil) }
        intr.resume()
        sigIntSource = intr
    }

    // MARK: - Status Bar

    private func setupStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        guard let button = statusItem.button else { return }
        button.image = makeMenuBarIcon()
        button.imagePosition = .imageLeading
        button.target = self
        button.action = #selector(handleStatusBarClick(_:))
        button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        appearanceObservation = button.observe(\.effectiveAppearance, options: [.new]) { [weak self] _, _ in
            DispatchQueue.main.async { self?.updateStatusBar() }
        }
    }

    private func makeMenuBarIcon() -> NSImage {
        let size = NSSize(width: 16, height: 16)
        let img = NSImage(size: size, flipped: false) { _ in
            let stroke = NSColor.black
            stroke.setStroke()

            let frame = NSBezierPath(roundedRect: NSRect(x: 1.25, y: 1.25, width: 13.5, height: 13.5), xRadius: 3.2, yRadius: 3.2)
            frame.lineWidth = 1.25
            frame.stroke()

            let line = NSBezierPath()
            line.lineWidth = 1.65
            line.lineCapStyle = .round
            line.lineJoinStyle = .round
            line.move(to: NSPoint(x: 3.6, y: 5.2))
            line.line(to: NSPoint(x: 6.7, y: 8.6))
            line.line(to: NSPoint(x: 9.1, y: 6.7))
            line.line(to: NSPoint(x: 12.6, y: 10.9))
            line.stroke()

            return true
        }
        img.isTemplate = true
        return img
    }

    private func updateStatusBar() {
        guard let button = statusItem?.button else { return }
        let isDark = button.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        let attr = NSMutableAttributedString()

        let upColor = isDark
            ? NSColor(calibratedRed: 1.0, green: 0.37, blue: 0.35, alpha: 1.0)
            : NSColor(calibratedRed: 0.85, green: 0.18, blue: 0.13, alpha: 1.0)
        let downColor = isDark
            ? NSColor(calibratedRed: 0.22, green: 0.84, blue: 0.45, alpha: 1.0)
            : NSColor(calibratedRed: 0.06, green: 0.54, blue: 0.36, alpha: 1.0)
        let warnColor = isDark
            ? NSColor(calibratedRed: 0.98, green: 0.69, blue: 0.22, alpha: 1.0)
            : NSColor(calibratedRed: 0.78, green: 0.47, blue: 0.0, alpha: 1.0)
        let mutedColor = isDark
            ? NSColor.white.withAlphaComponent(0.75)
            : NSColor.black.withAlphaComponent(0.72)

        switch server.status {
        case .starting:
            attr.append(NSAttributedString(string: server.isRemote ? " 连接中" : " 启动中", attributes: [.font: font, .foregroundColor: mutedColor]))
        case .authRequired:
            attr.append(NSAttributedString(string: " 未登录", attributes: [.font: font, .foregroundColor: warnColor]))
        case .error, .stopped:
            attr.append(NSAttributedString(string: " 离线", attributes: [.font: font, .foregroundColor: warnColor]))
        case .running:
            if prefs.showIndexInMenuBar, let q = server.liveQuote {
                let sign = q.chg > 0 ? "+" : ""
                let text = String(format: " %@%.2f%%", sign, q.chg)
                let col = q.chg > 0 ? upColor : (q.chg < 0 ? downColor : mutedColor)
                attr.append(NSAttributedString(string: text, attributes: [.font: font, .foregroundColor: col]))
            }
            if server.unreadCount > 0 {
                let badge = server.unreadCount > 9 ? " ●9+" : (server.unreadCount > 1 ? " ●\(server.unreadCount)" : " ●")
                attr.append(NSAttributedString(string: badge, attributes: [
                    .font: NSFont.monospacedDigitSystemFont(ofSize: 10, weight: .semibold),
                    .foregroundColor: upColor,
                    .baselineOffset: 1.0,
                ]))
            } else if server.stale || server.isSyncRunning {
                attr.append(NSAttributedString(string: " ●", attributes: [
                    .font: NSFont.systemFont(ofSize: 8),
                    .foregroundColor: warnColor,
                    .baselineOffset: 1.5,
                ]))
            }
        }

        let barSig = "\(isDark)|\(attr.string)|\(server.status.rawValue)|\(server.unreadCount)|\(server.stale)|\(server.isSyncRunning)|\(server.liveQuote?.chg ?? 0)"
        if lastStatusBarSignature != barSig {
            lastStatusBarSignature = barSig
            button.attributedTitle = attr
        }

        var tipParts = ["AIStock4A"]
        switch server.status {
        case .running:
            if server.isRemote {
                tipParts.append("远程 \(server.endpoint.displayLabel)")
            } else {
                tipParts.append(server.attachedExternal ? "已接管 :\(server.endpoint.port)" : "运行中 :\(server.endpoint.port)")
            }
            if let q = server.liveQuote {
                let sign = q.chg > 0 ? "+" : ""
                tipParts.append(String(format: "%@ %.2f (%@%.2f%%)", q.name, q.price, sign, q.chg))
            }
            if server.unreadCount > 0 { tipParts.append("未读提醒 \(server.unreadCount) 条") }
            if server.stale { tipParts.append("后端代码已更新，可重启生效") }
        case .starting:
            tipParts.append(server.isRemote ? "正在连接远程服务…" : "正在启动后端…")
        case .authRequired:
            tipParts.append("需要登录 (\(server.endpoint.displayLabel))")
        case .error:
            tipParts.append(server.lastError ?? "服务异常")
        case .stopped:
            tipParts.append("已停止")
        }
        let newTip = tipParts.joined(separator: " · ")
        if button.toolTip != newTip {
            button.toolTip = newTip
        }
    }

    @objc private func handleStatusBarClick(_ sender: NSStatusBarButton) {
        let mouse = NSEvent.mouseLocation
        guard let event = NSApp.currentEvent else {
            togglePopover(fromClick: true, clickPoint: mouse)
            return
        }
        if event.type == .rightMouseUp || event.modifierFlags.contains(.control) {
            closePopover()
            let menu = buildContextMenu()
            statusItem.menu = menu
            statusItem.button?.performClick(nil)
            statusItem.menu = nil
        } else {
            togglePopover(fromClick: true, clickPoint: mouse)
        }
    }

    private func buildContextMenu() -> NSMenu {
        let menu = NSMenu()
        let statusLabel: String
        switch server.status {
        case .running:
            if server.isRemote {
                statusLabel = "AIStock4A · 远程 (\(server.endpoint.displayLabel))"
            } else {
                statusLabel = server.attachedExternal
                    ? "AIStock4A · 已接管 (:\(server.endpoint.port))"
                    : "AIStock4A · 运行中 (:\(server.endpoint.port))"
            }
        case .starting: statusLabel = server.isRemote ? "AIStock4A · 连接中…" : "AIStock4A · 启动中…"
        case .authRequired: statusLabel = "AIStock4A · 未登录 (\(server.endpoint.displayLabel))"
        case .error: statusLabel = "AIStock4A · 服务异常"
        case .stopped: statusLabel = "AIStock4A · 已停止"
        }
        let head = NSMenuItem(title: statusLabel, action: nil, keyEquivalent: "")
        head.isEnabled = false
        menu.addItem(head)
        menu.addItem(.separator())

        menu.addItem(makeItem("打开完整应用", action: #selector(menuOpenWeb)))
        menu.addItem(makeItem("显示快捷面板", action: #selector(menuShowPopover)))
        menu.addItem(.separator())

        menu.addItem(makeItem("刷新数据", action: #selector(menuRefresh)))
        let syncItem = makeItem(server.isSyncRunning ? "数据同步进行中…" : "快速同步行情", action: #selector(menuQuickSync))
        syncItem.isEnabled = (server.status == .running && !server.isSyncRunning)
        menu.addItem(syncItem)

        if server.isRemote {
            menu.addItem(makeItem("重新连接远程服务", action: #selector(menuRestart)))
        } else {
            let restartItem = makeItem("重启后台服务", action: #selector(menuRestart))
            restartItem.isEnabled = !server.attachedExternal
            menu.addItem(restartItem)
        }
        menu.addItem(.separator())

        let launchItem = makeItem("开机自动启动", action: #selector(menuToggleLaunch))
        launchItem.state = LaunchAgentManager.isEnabled ? .on : .off
        menu.addItem(launchItem)

        if !server.isRemote {
            let sleepItem = makeItem("锁屏保活（防空闲睡眠）", action: #selector(menuToggleSleep))
            sleepItem.state = prefs.preventIdleSleep ? .on : .off
            menu.addItem(sleepItem)
        }

        let notifItem = makeItem("桌面弹窗通知", action: #selector(menuToggleNotif))
        notifItem.state = prefs.desktopNotifications ? .on : .off
        menu.addItem(notifItem)

        let idxItem = makeItem("菜单栏显示上证涨跌幅", action: #selector(menuToggleIdxBar))
        idxItem.state = prefs.showIndexInMenuBar ? .on : .off
        menu.addItem(idxItem)
        menu.addItem(.separator())

        menu.addItem(makeItem("配置远程服务器…", action: #selector(menuOpenServerConfig)))
        if let user = server.authSession?.username, !user.isEmpty {
            menu.addItem(makeItem("退出登录（\(user)）", action: #selector(menuLogout)))
        }
        if !server.isRemote {
            menu.addItem(makeItem("查看运行日志", action: #selector(menuOpenLog)))
            menu.addItem(makeItem("打开项目目录", action: #selector(menuOpenRepo)))
            menu.addItem(makeItem("重新指定项目目录…", action: #selector(menuChooseRepo)))
        }
        menu.addItem(.separator())

        let quitTitle = (!server.isRemote && server.attachedExternal) ? "退出图标（保留外部服务）" : "退出 AIStock4A"
        menu.addItem(makeItem(quitTitle, action: #selector(menuQuit)))
        return menu
    }

    private func makeItem(_ title: String, action: Selector) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = self
        return item
    }

    @objc private func menuOpenWeb() { openExternalPath("/") }
    @objc private func menuShowPopover() { showPopover(fromClick: false, clickPoint: nil) }
    @objc private func menuRefresh() {
        server.pollNow(forceQuote: true)
        if panel.isVisible && webReady { evalJS("window.__onPopoverOpen && window.__onPopoverOpen();") }
    }
    @objc private func menuQuickSync() {
        server.triggerQuickSync(mode: "quick") { [weak self] started, reason in
            if !started && !reason.isEmpty {
                self?.postLocalNotification(title: "AIStock4A", body: reason, path: "/")
            }
        }
    }
    @objc private func menuRestart() {
        webLoadedRemote = false
        webReady = false
        lastFallbackSignature = nil
        if panel.isVisible { renderFallbackPage() }
        server.restart()
    }
    @objc private func menuToggleLaunch() { applyPref(key: "launchAtLogin", value: !LaunchAgentManager.isEnabled) }
    @objc private func menuToggleSleep() { applyPref(key: "preventIdleSleep", value: !prefs.preventIdleSleep) }
    @objc private func menuToggleNotif() { applyPref(key: "desktopNotifications", value: !prefs.desktopNotifications) }
    @objc private func menuToggleIdxBar() { applyPref(key: "showIndexInMenuBar", value: !prefs.showIndexInMenuBar) }
    @objc private func menuOpenLog() { openLogFile() }
    @objc private func menuOpenRepo() { openRepoFolder() }
    @objc private func menuChooseRepo() { chooseRepoFolder() }
    @objc private func menuOpenServerConfig() {
        showingServerConfig = true
        webLoadedRemote = false
        webReady = false
        lastFallbackSignature = nil
        showPopover(fromClick: false, clickPoint: nil)
        renderFallbackPage()
    }
    @objc private func menuLogout() {
        showingServerConfig = false
        webLoadedRemote = false
        webReady = false
        lastFallbackSignature = nil
        server.logout()
        if panel.isVisible { renderFallbackPage() }
    }
    @objc private func menuQuit() { NSApp.terminate(nil) }

    // MARK: - Floating Panel & Warm WebView

    private func setupWebViewAndPopover() {
        let initRect = NSRect(origin: .zero, size: panelDefaultSize)
        panelContainer = NSView(frame: initRect)
        panelContainer.wantsLayer = true
        panelContainer.layer?.cornerRadius = 8
        panelContainer.layer?.masksToBounds = true
        panelContainer.layer?.borderWidth = 1

        setupNativeLoadingOverlay(in: initRect)
        applyPanelChrome()

        panel = FloatingPanel(
            contentRect: initRect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = false
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        panel.contentView = panelContainer
    }

    private func setupNativeLoadingOverlay(in bounds: NSRect) {
        let overlay = NSView(frame: bounds)
        overlay.autoresizingMask = [.width, .height]
        overlay.wantsLayer = true

        let stack = NSView(frame: NSRect(x: 0, y: 0, width: 280, height: 156))
        stack.translatesAutoresizingMaskIntoConstraints = false
        overlay.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: overlay.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: overlay.centerYAnchor, constant: -8),
            stack.widthAnchor.constraint(equalToConstant: 280),
            stack.heightAnchor.constraint(equalToConstant: 156),
        ])

        let eyebrow = NSTextField(labelWithString: "量 化 投 研 简 报")
        eyebrow.alignment = .center
        eyebrow.font = NSFont.systemFont(ofSize: 10.5, weight: .medium)
        eyebrow.frame = NSRect(x: 0, y: 132, width: 280, height: 16)
        stack.addSubview(eyebrow)
        nativeLoadingEyebrowLabel = eyebrow

        let brand = NSTextField(labelWithString: "")
        brand.alignment = .center
        brand.frame = NSRect(x: 0, y: 98, width: 280, height: 30)
        stack.addSubview(brand)
        nativeLoadingBrandLabel = brand

        let candlesHost = NSView(frame: NSRect(x: 100, y: 54, width: 80, height: 32))
        candlesHost.wantsLayer = true
        stack.addSubview(candlesHost)

        let specs: [(x: CGFloat, y: CGFloat, h: CGFloat, up: Bool, delay: CFTimeInterval)] = [
            (6, 5, 13, false, 0.0),
            (20, 8, 15, true, 0.11),
            (34, 6, 11, false, 0.22),
            (48, 10, 17, true, 0.33),
            (62, 13, 18, true, 0.44),
        ]
        nativeLoadingCandleLayers = []
        for spec in specs {
            let wick = CALayer()
            wick.frame = CGRect(x: spec.x + 2, y: max(0, spec.y - 4), width: 1, height: spec.h + 8)
            wick.opacity = 0.32
            wick.setValue(spec.up, forKey: "aistockUp")
            candlesHost.layer?.addSublayer(wick)
            nativeLoadingCandleLayers.append(wick)

            let body = CALayer()
            body.frame = CGRect(x: spec.x, y: spec.y, width: 5, height: spec.h)
            body.cornerRadius = 1
            body.setValue(spec.up, forKey: "aistockUp")

            let scale = CABasicAnimation(keyPath: "transform.scale.y")
            scale.fromValue = 0.38
            scale.toValue = 1.0
            scale.duration = 0.62
            scale.autoreverses = true
            scale.repeatCount = .infinity
            scale.beginTime = CACurrentMediaTime() + spec.delay
            scale.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)

            let fade = CABasicAnimation(keyPath: "opacity")
            fade.fromValue = 0.45
            fade.toValue = 1.0
            fade.duration = 0.62
            fade.autoreverses = true
            fade.repeatCount = .infinity
            fade.beginTime = CACurrentMediaTime() + spec.delay
            fade.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)

            body.add(scale, forKey: "candleScale")
            body.add(fade, forKey: "candleOpacity")
            candlesHost.layer?.addSublayer(body)
            nativeLoadingCandleLayers.append(body)
        }

        let ruleHost = NSView(frame: NSRect(x: 68, y: 38, width: 144, height: 1.5))
        ruleHost.wantsLayer = true
        stack.addSubview(ruleHost)
        nativeLoadingRuleLayer = ruleHost.layer

        let status = NSTextField(labelWithString: "正在载入盘面简报…")
        status.alignment = .center
        status.font = NSFont.systemFont(ofSize: 11.5, weight: .regular)
        status.frame = NSRect(x: 0, y: 12, width: 280, height: 18)
        stack.addSubview(status)
        nativeLoadingStatusLabel = status

        panelContainer.addSubview(overlay)
        nativeLoadingOverlay = overlay
    }

    private func showNativeLoadingOverlay(status: String = "正在载入盘面简报…") {
        nativeLoadingStatusLabel?.stringValue = status
        nativeLoadingOverlay?.layer?.speed = 1
        nativeLoadingOverlay?.isHidden = false
        nativeLoadingOverlay?.alphaValue = 1
        if let overlay = nativeLoadingOverlay, overlay.superview === panelContainer {
            panelContainer.addSubview(overlay, positioned: .above, relativeTo: webView)
        }
    }

    private func revealWebViewIfNeeded() {
        webReadyTimeoutTimer?.invalidate()
        webReadyTimeoutTimer = nil
        guard let wv = webView else { return }
        if wv.alphaValue >= 0.99 && (nativeLoadingOverlay?.isHidden ?? true) { return }
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.16
            ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
            wv.animator().alphaValue = 1
            nativeLoadingOverlay?.animator().alphaValue = 0
        }, completionHandler: { [weak self] in
            if self?.webReady == true || self?.webLoadedRemote == false {
                self?.nativeLoadingOverlay?.isHidden = true
                self?.nativeLoadingOverlay?.layer?.speed = 0
            }
        })
    }

    private func scheduleWebReadyTimeout() {
        webReadyTimeoutTimer?.invalidate()
        let timer = Timer(timeInterval: 6.0, repeats: false) { [weak self] _ in
            guard let self = self, self.webLoadedRemote, !self.webReady else { return }
            self.webLoadedRemote = false
            self.webReady = false
            self.lastFallbackSignature = nil
            if self.panel.isVisible {
                self.renderFallbackPage()
            } else {
                self.nativeLoadingOverlay?.isHidden = true
                self.nativeLoadingOverlay?.layer?.speed = 0
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        webReadyTimeoutTimer = timer
    }

    @discardableResult
    private func ensureWebView() -> WKWebView {
        if let existing = webView { return existing }
        let contentController = WKUserContentController()
        contentController.add(WeakScriptMessageHandler(delegate: self), name: "aistock")

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        config.websiteDataStore = .default()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false

        let wv = WKWebView(frame: panelContainer.bounds, configuration: config)
        wv.navigationDelegate = self
        wv.autoresizingMask = [.width, .height]
        wv.setValue(false, forKey: "drawsBackground")
        wv.alphaValue = 0
        panelContainer.addSubview(wv, positioned: .below, relativeTo: nativeLoadingOverlay)
        webView = wv
        return wv
    }

    private func scheduleIdleWebViewUnload() {
        idleUnloadTimer?.invalidate()
        let timer = Timer(timeInterval: webViewIdleUnloadDelay, repeats: false) { [weak self] _ in
            guard let self = self, !self.panel.isVisible else { return }
            self.teardownWebView()
        }
        timer.tolerance = 5.0
        RunLoop.main.add(timer, forMode: .common)
        idleUnloadTimer = timer
    }

    private func teardownWebView() {
        idleUnloadTimer?.invalidate()
        idleUnloadTimer = nil
        webReadyTimeoutTimer?.invalidate()
        webReadyTimeoutTimer = nil
        guard let wv = webView else { return }
        wv.stopLoading()
        wv.navigationDelegate = nil
        wv.configuration.userContentController.removeScriptMessageHandler(forName: "aistock")
        wv.configuration.userContentController.removeAllUserScripts()
        wv.removeFromSuperview()
        webView = nil
        webLoadedRemote = false
        webReady = false
        lastFallbackSignature = nil
    }

    private func applyPanelChrome() {
        let bgColor: NSColor
        let borderColor: NSColor
        let inkColor: NSColor
        let mutedColor: NSColor
        let upColor: NSColor
        let downColor: NSColor
        let ruleColor: NSColor

        if isDarkTheme {
            // Broadsheet Charcoal Ink (#121210 / #25231e)
            bgColor = NSColor(srgbRed: 0.0706, green: 0.0706, blue: 0.0627, alpha: 1.0)
            borderColor = NSColor(srgbRed: 0.1451, green: 0.1373, blue: 0.1176, alpha: 1.0)
            inkColor = NSColor(srgbRed: 0.9529, green: 0.9373, blue: 0.9020, alpha: 1.0)
            mutedColor = NSColor(srgbRed: 0.6588, green: 0.6275, blue: 0.5647, alpha: 1.0)
            upColor = NSColor(srgbRed: 0.9373, green: 0.4235, blue: 0.3490, alpha: 1.0)
            downColor = NSColor(srgbRed: 0.2902, green: 0.7216, blue: 0.5333, alpha: 1.0)
            ruleColor = NSColor(srgbRed: 0.18, green: 0.17, blue: 0.145, alpha: 1.0)
        } else {
            // Broadsheet Warm Ivory Paper (#f6f3ec / #ddd7c9)
            bgColor = NSColor(srgbRed: 0.9647, green: 0.9529, blue: 0.9255, alpha: 1.0)
            borderColor = NSColor(srgbRed: 0.8667, green: 0.8431, blue: 0.7882, alpha: 1.0)
            inkColor = NSColor(srgbRed: 0.0863, green: 0.0824, blue: 0.0706, alpha: 1.0)
            mutedColor = NSColor(srgbRed: 0.3647, green: 0.3412, blue: 0.2980, alpha: 1.0)
            upColor = NSColor(srgbRed: 0.7059, green: 0.1373, blue: 0.0941, alpha: 1.0)
            downColor = NSColor(srgbRed: 0.0706, green: 0.4196, blue: 0.2824, alpha: 1.0)
            ruleColor = NSColor(srgbRed: 0.8667, green: 0.8431, blue: 0.7882, alpha: 1.0)
        }

        if let layer = panelContainer?.layer {
            layer.backgroundColor = bgColor.cgColor
            layer.borderColor = borderColor.cgColor
        }
        nativeLoadingOverlay?.layer?.backgroundColor = bgColor.cgColor
        nativeLoadingEyebrowLabel?.textColor = mutedColor
        nativeLoadingStatusLabel?.textColor = mutedColor
        nativeLoadingRuleLayer?.backgroundColor = ruleColor.cgColor

        if let brand = nativeLoadingBrandLabel {
            let serif = NSFont(name: "Iowan Old Style Bold", size: 22)
                ?? NSFont(name: "Georgia-Bold", size: 22)
                ?? NSFont.systemFont(ofSize: 22, weight: .bold)
            let attr = NSMutableAttributedString(
                string: "AIStock",
                attributes: [.font: serif, .foregroundColor: inkColor]
            )
            attr.append(NSAttributedString(
                string: "4A",
                attributes: [.font: serif, .foregroundColor: upColor]
            ))
            brand.attributedStringValue = attr
        }

        for layer in nativeLoadingCandleLayers {
            let isUp = (layer.value(forKey: "aistockUp") as? Bool) ?? true
            layer.backgroundColor = (isUp ? upColor : downColor).cgColor
        }
    }

    @objc private func handleShowPopoverNotification() {
        DispatchQueue.main.async { [weak self] in self?.showPopover(fromClick: false, clickPoint: nil) }
    }

    @objc private func handleSpaceOrScreenChange() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self, self.panel.isVisible else { return }
            self.closePopover()
        }
    }

    private func statusButtonScreenRect() -> NSRect? {
        guard let button = statusItem?.button, let win = button.window else { return nil }
        let inWindow = button.convert(button.bounds, to: nil)
        let inScreen = win.convertToScreen(inWindow)
        return inScreen.width > 1 ? inScreen : nil
    }

    private func isPointNearStatusButton(_ point: NSPoint) -> Bool {
        guard let rect = statusButtonScreenRect() else { return false }
        return rect.insetBy(dx: -6, dy: -6).contains(point)
    }

    private func computePanelFrame(fromClick: Bool, clickPoint: NSPoint?) -> NSRect {
        let mouse = clickPoint ?? NSEvent.mouseLocation
        let buttonRect = statusButtonScreenRect()

        let screen: NSScreen?
        if fromClick {
            screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) })
                ?? statusItem?.button?.window?.screen
                ?? NSScreen.main
                ?? NSScreen.screens.first
        } else {
            screen = statusItem?.button?.window?.screen
                ?? NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) })
                ?? NSScreen.main
                ?? NSScreen.screens.first
        }

        let screenFrame = screen?.frame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let visible = screen?.visibleFrame ?? screenFrame
        let gap: CGFloat = 6
        let margin: CGFloat = 10
        let menuThickness = max(NSStatusBar.system.thickness, screenFrame.maxY - visible.maxY)
        let fallbackTopY = min(visible.maxY, screenFrame.maxY - max(menuThickness, 24)) - gap

        let anchorX: CGFloat
        let topY: CGFloat
        if fromClick {
            if let rect = buttonRect, rect.intersects(screenFrame), rect.insetBy(dx: -24, dy: -24).contains(mouse) {
                anchorX = rect.midX
                topY = min(rect.minY, visible.maxY) - gap
            } else {
                // Guard against stale/proxied NSStatusBarWindow frames (e.g. menu bar managers or macOS regressions).
                anchorX = mouse.x
                topY = fallbackTopY
            }
        } else if let rect = buttonRect, rect.intersects(screenFrame) {
            anchorX = rect.midX
            topY = min(rect.minY, visible.maxY) - gap
        } else {
            anchorX = visible.maxX - margin - panelDefaultSize.width / 2
            topY = fallbackTopY
        }

        let width = min(panelDefaultSize.width, max(360, visible.width - margin * 2))
        let height = min(panelDefaultSize.height, max(360, topY - (visible.minY + margin)))
        let x = round(max(visible.minX + margin, min(anchorX - width / 2, visible.maxX - width - margin)))
        let y = round(topY - height)
        return NSRect(x: x, y: y, width: width, height: height)
    }

    private func togglePopover(fromClick: Bool, clickPoint: NSPoint?) {
        if panel.isVisible {
            closePopover()
            return
        }
        if fromClick, let pt = clickPoint {
            let elapsed = Date().timeIntervalSince(lastClosedByGlobalAt)
            let dist = hypot(pt.x - lastClosedByGlobalPoint.x, pt.y - lastClosedByGlobalPoint.y)
            if elapsed < 0.35 && dist < 8 {
                return
            }
        }
        showPopover(fromClick: fromClick, clickPoint: clickPoint)
    }

    private func showPopover(fromClick: Bool = false, clickPoint: NSPoint? = nil) {
        idleUnloadTimer?.invalidate()
        idleUnloadTimer = nil
        refreshNotificationAuth()
        _ = ensureWebView()
        let frame = computePanelFrame(fromClick: fromClick, clickPoint: clickPoint)
        panel.setFrame(frame, display: true)
        panel.invalidateShadow()

        let needsInputFocus = showingServerConfig || server.status == .authRequired
        if needsInputFocus {
            NSApp.activate(ignoringOtherApps: true)
        }
        if !panel.isVisible {
            panel.alphaValue = 0
            panel.orderFrontRegardless()
            panel.makeKey()
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.10
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().alphaValue = 1
            }
            statusItem?.button?.highlight(true)
            startEventMonitors()
        } else {
            panel.alphaValue = 1
            panel.makeKey()
        }
        server.setPopoverVisible(true)

        if showingServerConfig {
            renderFallbackPage()
        } else if server.status == .running {
            if !webLoadedRemote {
                showNativeLoadingOverlay(status: server.isRemote ? "正在连接远程简报…" : "正在载入盘面简报…")
                loadRemotePopover()
            } else if webReady {
                revealWebViewIfNeeded()
                evalJS("window.__onPopoverOpen && window.__onPopoverOpen();")
                pushNativeState()
                if let tab = pendingTab {
                    pendingTab = nil
                    switchWebTab(tab)
                }
            } else {
                showNativeLoadingOverlay(status: server.isRemote ? "正在连接远程简报…" : "正在载入盘面简报…")
            }
        } else {
            renderFallbackPage()
        }
    }

    private func closePopover() {
        if webReady {
            evalJS("window.__onPopoverClose && window.__onPopoverClose();")
        }
        if panel.isVisible {
            panel.orderOut(nil)
            panel.alphaValue = 1
        }
        statusItem?.button?.highlight(false)
        server.setViewingAlertsTab(false)
        server.setPopoverVisible(false)
        stopEventMonitors()
        if webView != nil {
            scheduleIdleWebViewUnload()
        }
    }

    private func startEventMonitors() {
        stopEventMonitors()
        globalClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            guard let self = self, self.panel.isVisible else { return }
            let pt = NSEvent.mouseLocation
            if self.isPointNearStatusButton(pt) { return }
            self.lastClosedByGlobalAt = Date()
            self.lastClosedByGlobalPoint = pt
            self.closePopover()
        }
        localKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown]) { [weak self] event in
            guard let self = self, self.panel.isVisible else { return event }
            if event.keyCode == 53 { // Esc
                self.closePopover()
                return nil
            }
            if event.modifierFlags.contains(.command),
               let chars = event.charactersIgnoringModifiers?.lowercased() {
                switch chars {
                case "v": if NSApp.sendAction(#selector(NSText.paste(_:)), to: nil, from: nil) { return nil }
                case "c": if NSApp.sendAction(#selector(NSText.copy(_:)), to: nil, from: nil) { return nil }
                case "x": if NSApp.sendAction(#selector(NSText.cut(_:)), to: nil, from: nil) { return nil }
                case "a": if NSApp.sendAction(#selector(NSResponder.selectAll(_:)), to: nil, from: nil) { return nil }
                default: break
                }
            }
            return event
        }
    }

    private func stopEventMonitors() {
        if let m = globalClickMonitor {
            NSEvent.removeMonitor(m)
            globalClickMonitor = nil
        }
        if let m = localKeyMonitor {
            NSEvent.removeMonitor(m)
            localKeyMonitor = nil
        }
    }

    private func installAuthUserScript() {
        guard let wv = webView else { return }
        let controller = wv.configuration.userContentController
        controller.removeAllUserScripts()
        guard let jsonStr = server.authSession?.webStorageJSONString,
              let encoded = try? JSONSerialization.data(withJSONObject: [jsonStr]),
              let literal = String(data: encoded, encoding: .utf8) else {
            let clearScript = WKUserScript(
                source: "try{localStorage.removeItem('astock_auth_v2');}catch(e){}",
                injectionTime: .atDocumentStart,
                forMainFrameOnly: true
            )
            controller.addUserScript(clearScript)
            return
        }
        let source = "try{localStorage.setItem('astock_auth_v2', (\(literal))[0]);}catch(e){}"
        controller.addUserScript(WKUserScript(source: source, injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    private func loadRemotePopover() {
        guard let url = URL(string: "\(server.endpoint.baseURLString)/static/popover.html") else { return }
        let wv = ensureWebView()
        installAuthUserScript()
        showingServerConfig = false
        webLoadedRemote = true
        webReady = false
        lastFallbackSignature = nil
        wv.alphaValue = 0
        if panel.isVisible {
            showNativeLoadingOverlay(status: server.isRemote ? "正在连接远程简报…" : "正在载入盘面简报…")
        }
        let req = URLRequest(url: url, cachePolicy: .useProtocolCachePolicy, timeoutInterval: 12)
        scheduleWebReadyTimeout()
        wv.load(req)
    }

    private func renderFallbackPage() {
        let themeAttr = isDarkTheme ? "dark" : "light"
        let baseCSS = """
        *{box-sizing:border-box;margin:0;padding:0}
        html[data-theme="dark"]{--bg:#121210;--panel:#161613;--panel2:#1f1e19;--line:#25231e;--line-strong:#3d3930;--text:#f3efe6;--muted:#a8a090;--up:#ef6c59;--down:#4ab888;--accent:#8ec2d8;--action:#f3efe6;--action-ink:#121210}
        html[data-theme="light"]{--bg:#f6f3ec;--panel:#faf8f2;--panel2:#eeeae0;--line:#ddd7c9;--line-strong:#686154;--text:#161512;--muted:#5d574c;--up:#b42318;--down:#126b48;--accent:#1d4e63;--action:#161512;--action-ink:#faf8f2}
        body{position:relative;height:100vh;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB",sans-serif;display:flex;flex-direction:column;justify-content:center;align-items:center;padding:28px;text-align:center;-webkit-font-smoothing:antialiased;overflow:hidden}
        .hex-bg{position:fixed;inset:0;pointer-events:none;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='52' height='90' viewBox='0 0 52 90'%3E%3Cpath d='M26 0L52 15V45L26 60L0 45V15Z M26 90L52 75V45 M0 45V75L26 90' fill='none' stroke='%238a8272' stroke-opacity='0.2' stroke-width='0.9'/%3E%3C/svg%3E");background-size:52px 90px;-webkit-mask-image:radial-gradient(circle at 50% 45%,rgba(0,0,0,.85) 0%,rgba(0,0,0,.22) 45%,transparent 75%)}
        .wrap{position:relative;z-index:1;width:100%;max-width:340px;display:flex;flex-direction:column;align-items:center}
        .eyebrow{font-size:10.5px;letter-spacing:.22em;color:var(--muted);margin-bottom:6px}
        .brand{font-family:"Iowan Old Style","New York",Georgia,"PingFang SC",serif;font-size:24px;font-weight:700;letter-spacing:-.025em;line-height:1;margin-bottom:14px}
        .brand span{color:var(--up)}
        .candles{display:flex;align-items:flex-end;gap:5px;height:32px;margin:4px 0 14px}
        .c{position:relative;display:flex;align-items:center;justify-content:center;width:4.5px}
        .c::before{content:'';position:absolute;top:0;bottom:0;width:1px;background:currentColor;opacity:.34}
        .c i{position:relative;display:block;width:100%;border-radius:1px;background:currentColor;transform-origin:center center;animation:cp 1.2s cubic-bezier(.45,.05,.55,.95) infinite}
        .c.up{color:var(--up)}.c.dn{color:var(--down)}
        @keyframes cp{0%,100%{transform:scaleY(.36);opacity:.42}45%{transform:scaleY(1);opacity:1}}
        h2{font-family:"Iowan Old Style",Georgia,"PingFang SC",serif;font-size:16px;font-weight:700;letter-spacing:-.01em;margin-bottom:6px}
        p{font-size:12px;color:var(--muted);line-height:1.58;max-width:320px}
        pre{margin-top:12px;width:100%;max-height:164px;overflow:auto;text-align:left;background:var(--panel);border:1px solid var(--line);border-radius:2px;padding:9px;font-size:10.5px;line-height:1.48;color:var(--muted);white-space:pre-wrap;word-break:break-all;font-family:ui-monospace,Menlo,monospace}
        .form{width:100%;max-width:300px;margin-top:14px;text-align:left;display:flex;flex-direction:column;gap:10px}
        label{display:flex;flex-direction:column;gap:5px;font-size:11.5px;font-weight:500;color:var(--muted)}
        input{height:34px;padding:0 10px;border-radius:2px;border:1px solid var(--line);background:var(--panel);color:var(--text);font-size:12.5px;outline:none;width:100%;transition:border-color .15s}
        input:focus{border-color:var(--line-strong)}
        .err{min-height:16px;font-size:11.5px;color:var(--up);line-height:1.4;text-align:left}
        .btns{display:flex;flex-wrap:wrap;justify-content:center;gap:7px;margin-top:14px}
        button{height:30px;padding:0 12px;border-radius:2px;border:1px solid var(--line);background:var(--panel);color:var(--text);font-size:12px;font-weight:500;cursor:pointer;transition:background-color .14s,border-color .14s}
        button:hover{background:var(--panel2);border-color:var(--line-strong)}
        button.primary{background:var(--action);border-color:var(--action);color:var(--action-ink);font-weight:600}
        button.primary:hover{opacity:.9}
        button.full{width:100%;height:34px}
        button:disabled{opacity:.55;cursor:wait}
        button.danger{color:var(--up)}
        """
        let logoSVG = "<div class=\"eyebrow\">量化投研简报</div><div class=\"brand\">AIStock<span>4A</span></div>"
        let candleLoader = """
        <div class="candles" aria-hidden="true">
          <span class="c dn" style="height:18px"><i style="height:9px;animation-delay:0ms"></i></span>
          <span class="c up" style="height:22px"><i style="height:12px;animation-delay:110ms"></i></span>
          <span class="c dn" style="height:17px"><i style="height:8px;animation-delay:220ms"></i></span>
          <span class="c up" style="height:25px"><i style="height:14px;animation-delay:330ms"></i></span>
          <span class="c up" style="height:29px"><i style="height:16px;animation-delay:440ms"></i></span>
        </div>
        """

        let modeTag: String
        let bodyHTML: String
        let extraJS: String

        if showingServerConfig {
            let currentURL = prefs.resolvedRemoteURL ?? ""
            modeTag = "cfg|\(currentURL)"
            bodyHTML = """
            \(logoSVG)
            <h2>配置服务器地址</h2>
            <p>填写云端 HTTPS 地址（如 https://1.2.3.4:18443）。使用自签证书前请先在「钥匙串访问」信任根证书；留空则切回本地模式。</p>
            <form class="form" id="cfgForm">
              <label>远程服务器 URL
                <input id="srvUrl" type="text" placeholder="https://公网IP:18443" value="\(escapeHTML(currentURL))" autocomplete="off" spellcheck="false" />
              </label>
              <div class="err" id="srvErr"></div>
              <button type="submit" class="primary full">保存并连接</button>
            </form>
            <div class="btns">
              \(server.isRemote ? "<button onclick=\"send('saveServerConfig',{url:''})\">切回本地模式</button>" : "")
              <button onclick="send('cancelServerConfig')">取消</button>
            </div>
            """
            extraJS = """
            setTimeout(function(){var el=document.getElementById('srvUrl');if(el){el.focus();el.select();}},40);
            document.getElementById('cfgForm').addEventListener('submit',function(e){
              e.preventDefault();
              var v=(document.getElementById('srvUrl').value||'').trim();
              document.getElementById('srvErr').textContent='';
              send('saveServerConfig',{url:v});
            });
            window.__onServerConfigError=function(m){document.getElementById('srvErr').textContent=m||'地址格式无效';};
            """
        } else if server.status == .authRequired {
            modeTag = "auth|\(server.endpoint.baseURLString)"
            bodyHTML = """
            \(logoSVG)
            <h2>登录 AIStock4A</h2>
            <p>\(escapeHTML(server.isRemote ? "远程服务：\(server.endpoint.displayLabel)" : "本地服务：\(server.endpoint.displayLabel)"))</p>
            <form class="form" id="loginForm">
              <label>用户名
                <input id="loginUser" type="text" value="admin" placeholder="用户名" autocomplete="username" required />
              </label>
              <label>密码
                <input id="loginPass" type="password" placeholder="请输入密码" autocomplete="current-password" required />
              </label>
              <div class="err" id="loginErr"></div>
              <button type="submit" class="primary full" id="loginBtn">登录</button>
            </form>
            <div class="btns">
              <button onclick="send('openServerConfig')">更换服务器</button>
              <button class="danger" onclick="send('quitApp')">退出</button>
            </div>
            """
            extraJS = """
            setTimeout(function(){var el=document.getElementById('loginPass');if(el)el.focus();},40);
            document.getElementById('loginForm').addEventListener('submit',function(e){
              e.preventDefault();
              var u=(document.getElementById('loginUser').value||'').trim();
              var p=document.getElementById('loginPass').value||'';
              var btn=document.getElementById('loginBtn');
              document.getElementById('loginErr').textContent='';
              btn.disabled=true;btn.textContent='登录中…';
              send('login',{username:u,password:p});
            });
            window.__onLoginError=function(m){
              var btn=document.getElementById('loginBtn');
              if(btn){btn.disabled=false;btn.textContent='登录';}
              var err=document.getElementById('loginErr');
              if(err)err.textContent=m||'登录失败，请重试';
            };
            """
        } else {
            let isErr = (server.status == .error || server.status == .stopped)
            let title: String
            let detail: String
            if isErr {
                title = server.isRemote ? "无法连接远程服务" : "AIStock4A 启动失败"
                detail = server.lastError ?? (server.isRemote ? "无法连接到 \(server.endpoint.baseURLString)。" : "无法连接到本地服务。")
            } else {
                title = server.isRemote ? "正在连接 AIStock4A…" : "正在启动 AIStock4A…"
                detail = server.isRemote
                    ? "正在连接远程服务（\(server.endpoint.baseURLString)），就绪后将自动加载面板。"
                    : "正在后台拉起本地服务（\(server.endpoint.baseURLString)），就绪后将自动加载面板。"
            }
            let tail = (isErr && !server.isRemote) ? server.readLogTail(maxBytes: 1800) : ""
            modeTag = "\(server.status.rawValue)|\(server.isRemote)|\(server.endpoint.baseURLString)|\(detail)|\(tail.count)"
            let localBtns = server.isRemote ? "" : """
              <button onclick="send('openLog')">查看日志</button>
              <button onclick="send('chooseRepo')">指定项目目录</button>
            """
            let retryLabel = server.isRemote ? "重试连接" : "重试启动"
            bodyHTML = """
            \(logoSVG)
            \(isErr ? "" : candleLoader)
            <h2>\(escapeHTML(title))</h2>
            <p>\(escapeHTML(detail))</p>
            \(tail.isEmpty ? "" : "<pre>\(escapeHTML(tail))</pre>")
            <div class="btns">
              \(isErr ? "<button class=\"primary\" onclick=\"send('startServer')\">\(retryLabel)</button>" : "")
              <button onclick="send('openServerConfig')">配置服务器</button>
              \(localBtns)
              <button class="danger" onclick="send('quitApp')">退出</button>
            </div>
            """
            extraJS = ""
        }

        let themeSignature = "\(themeAttr)|\(modeTag)"
        if lastFallbackSignature == themeSignature && !webLoadedRemote {
            revealWebViewIfNeeded()
            return
        }
        lastFallbackSignature = themeSignature

        let html = """
        <!DOCTYPE html>
        <html lang="zh-CN" data-theme="\(themeAttr)"><head><meta charset="utf-8"><style>\(baseCSS)</style></head><body>
        <div class="hex-bg" aria-hidden="true"></div>
        <div class="wrap">
        \(bodyHTML)
        </div>
        <script>
        function send(a,extra){
          var msg=Object.assign({action:a},extra||{});
          window.webkit&&window.webkit.messageHandlers&&window.webkit.messageHandlers.aistock&&window.webkit.messageHandlers.aistock.postMessage(msg);
        }
        \(extraJS)
        </script></body></html>
        """
        let wv = ensureWebView()
        wv.loadHTMLString(html, baseURL: nil)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if !webLoadedRemote || webReady {
            revealWebViewIfNeeded()
        } else {
            scheduleWebReadyTimeout()
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code == NSURLErrorCancelled { return }
        webReadyTimeoutTimer?.invalidate()
        webReadyTimeoutTimer = nil
        webLoadedRemote = false
        webReady = false
        if panel.isVisible {
            renderFallbackPage()
        }
    }

    private func escapeHTML(_ s: String) -> String {
        s.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code == NSURLErrorCancelled { return }
        webReadyTimeoutTimer?.invalidate()
        webReadyTimeoutTimer = nil
        webLoadedRemote = false
        webReady = false
        if panel.isVisible {
            renderFallbackPage()
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if url.absoluteString == "about:blank" {
            decisionHandler(.allow)
            return
        }
        if let scheme = url.scheme?.lowercased(), scheme == server.endpoint.scheme,
           let host = url.host?.lowercased(),
           (host == server.endpoint.connectHost.lowercased() || (!server.isRemote && (host == "127.0.0.1" || host == "localhost"))),
           (url.port ?? (scheme == "https" ? 443 : 80)) == server.endpoint.port,
           url.path.hasPrefix("/static/popover.html") {
            decisionHandler(.allow)
            return
        }
        if url.scheme == "http" || url.scheme == "https" {
            NSWorkspace.shared.open(url)
            closePopover()
        }
        decisionHandler(.cancel)
    }

    // MARK: - JS Bridge

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "aistock",
              let body = message.body as? [String: Any],
              let action = body["action"] as? String else { return }

        switch action {
        case "ready":
            webReady = true
            revealWebViewIfNeeded()
            if panel.isVisible {
                pushNativeState()
                if let tab = pendingTab {
                    pendingTab = nil
                    switchWebTab(tab)
                }
            } else {
                evalJS("window.__onPopoverClose && window.__onPopoverClose();")
            }
        case "openExternal":
            if let path = body["path"] as? String {
                openExternalPath(path)
            } else if let urlStr = body["url"] as? String {
                openExternalURL(urlStr)
            }
        case "restartServer":
            menuRestart()
        case "startServer":
            showingServerConfig = false
            webLoadedRemote = false
            webReady = false
            lastFallbackSignature = nil
            server.start()
            renderFallbackPage()
        case "openServerConfig":
            menuOpenServerConfig()
        case "cancelServerConfig":
            showingServerConfig = false
            lastFallbackSignature = nil
            if server.status == .running {
                loadRemotePopover()
            } else {
                renderFallbackPage()
            }
        case "saveServerConfig":
            let raw = (body["url"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !raw.isEmpty && ServerEndpoint.parseRemote(raw) == nil {
                if let d = try? JSONSerialization.data(withJSONObject: ["地址格式无效，请输入如 https://1.2.3.4:18443"]),
                   let lit = String(data: d, encoding: .utf8) {
                    evalJS("window.__onServerConfigError && window.__onServerConfigError((\(lit))[0]);")
                }
                return
            }
            showingServerConfig = false
            webLoadedRemote = false
            webReady = false
            lastFallbackSignature = nil
            server.setRemoteServerURL(raw)
            renderFallbackPage()
        case "login":
            let u = (body["username"] as? String) ?? ""
            let p = (body["password"] as? String) ?? ""
            server.login(username: u, password: p) { [weak self] ok, errMsg in
                guard let self = self, !ok else { return }
                let msg = errMsg ?? "登录失败"
                if let d = try? JSONSerialization.data(withJSONObject: [msg]),
                   let lit = String(data: d, encoding: .utf8) {
                    self.evalJS("window.__onLoginError && window.__onLoginError((\(lit))[0]);")
                }
            }
        case "logout":
            menuLogout()
        case "authRequired":
            server.handleWebAuthRequired()
        case "authUpdated":
            if let at = body["access_token"] as? String, !at.isEmpty {
                let rt = (body["refresh_token"] as? String) ?? ""
                let userDict = body["user"] as? [String: Any]
                let un = (userDict?["username"] as? String) ?? ""
                let role = (userDict?["role"] as? String) ?? ""
                server.updateAuthFromWeb(accessToken: at, refreshToken: rt, username: un, role: role)
                installAuthUserScript()
            }
        case "quitApp", "detachAndQuit":
            NSApp.terminate(nil)
        case "openLog":
            openLogFile()
        case "openRepo":
            openRepoFolder()
        case "chooseRepo":
            chooseRepoFolder()
        case "refreshNative":
            server.pollNow(forceQuote: true)
        case "clearUnread":
            server.clearUnread()
        case "setTab":
            let tab = (body["tab"] as? String) ?? ""
            server.setViewingAlertsTab(tab == "alerts" && panel.isVisible)
        case "setTheme":
            let theme = (body["theme"] as? String) ?? "dark"
            isDarkTheme = (theme != "light")
            UserDefaults.standard.set(isDarkTheme ? "dark" : "light", forKey: "astock_theme")
            applyPanelChrome()
        case "setPref":
            if let key = body["key"] as? String, let val = body["value"] as? Bool {
                applyPref(key: key, value: val)
            }
        case "testNotification":
            postLocalNotification(
                title: "AIStock4A 测试通知",
                body: "桌面弹窗通知已就绪；盘中触发新买卖点时会自动提醒，点击可直达浏览器。",
                path: "/?tab=focus",
                force: true
            )
        case "openNotificationSettings":
            if let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension") {
                NSWorkspace.shared.open(url)
            }
        default:
            break
        }
    }

    private func applyPref(key: String, value: Bool) {
        switch key {
        case "launchAtLogin":
            _ = LaunchAgentManager.setEnabled(value)
        case "preventIdleSleep":
            prefs.preventIdleSleep = value
            server.updateSleepAssertion()
        case "desktopNotifications":
            prefs.desktopNotifications = value
            if value { requestNotificationAuthorization() }
        case "showIndexInMenuBar":
            prefs.showIndexInMenuBar = value
            if value && server.liveQuote == nil {
                server.pollNow(forceQuote: true)
            }
        default:
            break
        }
        updateStatusBar()
        pushNativeState()
    }

    private func pushNativeState() {
        guard panel.isVisible, webReady, webView != nil,
              let data = try? JSONSerialization.data(withJSONObject: server.statePayload()),
              let json = String(data: data, encoding: .utf8) else { return }
        evalJS("window.__onNativeState && window.__onNativeState(\(json));")
    }

    private func switchWebTab(_ tab: String) {
        guard panel.isVisible, ["market", "alerts", "portfolio", "news", "service"].contains(tab) else { return }
        evalJS("window.__onSwitchTab && window.__onSwitchTab('\(tab)');")
    }

    private func evalJS(_ script: String) {
        webView?.evaluateJavaScript(script, completionHandler: nil)
    }

    // MARK: - Server Callbacks

    private func bindServerCallbacks() {
        server.onStateChange = { [weak self] in
            guard let self = self else { return }
            self.updateStatusBar()
            guard self.panel.isVisible else { return }
            if self.showingServerConfig { return }
            if self.server.status == .authRequired {
                self.webLoadedRemote = false
                self.webReady = false
                self.renderFallbackPage()
                return
            }
            if self.webReady && self.server.status == .running {
                self.pushNativeState()
            } else if !self.webLoadedRemote {
                self.renderFallbackPage()
            } else if self.server.status == .error || self.server.status == .starting {
                self.pushNativeState()
            }
        }
        server.onAuthChange = { [weak self] in
            guard let self = self else { return }
            self.installAuthUserScript()
            guard self.panel.isVisible, self.webReady else { return }
            if let jsonStr = self.server.authSession?.webStorageJSONString,
               let encoded = try? JSONSerialization.data(withJSONObject: [jsonStr]),
               let lit = String(data: encoded, encoding: .utf8) {
                self.evalJS("window.__onNativeAuth && window.__onNativeAuth(JSON.parse((\(lit))[0]));")
            } else {
                self.evalJS("window.__onNativeAuth && window.__onNativeAuth(null);")
            }
        }
        server.onServerReady = { [weak self] in
            guard let self = self, !self.showingServerConfig else { return }
            if !self.webLoadedRemote {
                // Pre-warm WKWebView in background as soon as server is ready so first click opens instantaneously.
                self.loadRemotePopover()
            } else if self.panel.isVisible {
                self.pushNativeState()
            }
        }
        server.onNewAlerts = { [weak self] items in
            guard let self = self, self.prefs.desktopNotifications else { return }
            for item in items.prefix(3) {
                let sideTag = item.side == "buy" ? "买点" : (item.side == "sell" ? "卖点/止损" : "提醒")
                let gradeTag = item.grade.isEmpty ? "" : "[\(item.grade)档] "
                let title = "AIStock4A · \(sideTag) \(gradeTag)\(item.name)"
                let detail = item.label.isEmpty ? item.reason : item.label
                let body = item.priceText == "—" ? detail : "现价 \(item.priceText) · \(detail)"
                self.postLocalNotification(title: title, body: body, path: item.targetPath)
            }
            if items.count > 3 {
                self.postLocalNotification(
                    title: "AIStock4A · 新增 \(items.count) 条盘中提醒",
                    body: "点击打开完整关注页面查看全部信号。",
                    path: "/?tab=focus"
                )
            }
        }
    }

    // MARK: - Notifications

    private func setupNotifications() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        if prefs.desktopNotifications {
            requestNotificationAuthorization()
        } else {
            refreshNotificationAuth()
        }
    }

    private func requestNotificationAuthorization() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        let center = UNUserNotificationCenter.current()
        center.requestAuthorization(options: [.alert, .sound, .badge]) { [weak self] _, _ in
            self?.refreshNotificationAuth()
        }
    }

    private func refreshNotificationAuth() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        UNUserNotificationCenter.current().getNotificationSettings { [weak self] settings in
            let str: String
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral: str = "authorized"
            case .denied: str = "denied"
            default: str = "notDetermined"
            }
            DispatchQueue.main.async { self?.server.setNotificationAuth(str) }
        }
    }

    private func postLocalNotification(title: String, body: String, path: String, force: Bool = false) {
        guard Bundle.main.bundleIdentifier != nil else { return }
        if !force && !prefs.desktopNotifications { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        content.userInfo = ["path": path]
        let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req, withCompletionHandler: nil)
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification, withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound, .list])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse, withCompletionHandler completionHandler: @escaping () -> Void) {
        server.clearUnread()
        if let path = response.notification.request.content.userInfo["path"] as? String {
            openExternalPath(path)
        } else {
            openExternalPath("/")
        }
        completionHandler()
    }

    // MARK: - External Actions

    private func openExternalPath(_ path: String) {
        guard path.hasPrefix("/") else { return }
        openExternalURL(server.endpoint.baseURLString + path)
    }

    private func openExternalURL(_ urlString: String) {
        guard let url = URL(string: urlString),
              let scheme = url.scheme?.lowercased(),
              scheme == "http" || scheme == "https" else { return }
        NSWorkspace.shared.open(url)
        closePopover()
    }

    private func openLogFile() {
        guard let url = server.logFileURL else { return }
        if !FileManager.default.fileExists(atPath: url.path) {
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            FileManager.default.createFile(atPath: url.path, contents: nil)
        }
        NSWorkspace.shared.open(url)
        closePopover()
    }

    private func openRepoFolder() {
        guard let rp = server.repoPath else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: rp))
        closePopover()
    }

    private func chooseRepoFolder() {
        closePopover()
        let panel = NSOpenPanel()
        panel.title = "选择 AIStock4A 项目根目录"
        panel.message = "请选择包含 backend/main.py 的目录"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK, let url = panel.url {
            let mainPy = url.appendingPathComponent("backend/main.py").path
            if FileManager.default.fileExists(atPath: mainPy) {
                webLoadedRemote = false
                webReady = false
                server.setRepoPath(url.path)
            } else {
                let alert = NSAlert()
                alert.messageText = "目录无效"
                alert.informativeText = "所选目录中未找到 backend/main.py。"
                alert.alertStyle = .warning
                alert.runModal()
            }
        }
    }
}
