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
    private var webView: WKWebView?
    private var idleUnloadTimer: Timer?
    private var globalClickMonitor: Any?
    private var localKeyMonitor: Any?
    private var sigTermSource: DispatchSourceSignal?
    private var sigIntSource: DispatchSourceSignal?

    private let panelDefaultSize = NSSize(width: 476, height: 604)
    private let webViewIdleUnloadDelay: TimeInterval = 30.0
    private var isDarkTheme = true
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

    // MARK: - Floating Panel & Lazy WebView

    private func setupWebViewAndPopover() {
        let initRect = NSRect(origin: .zero, size: panelDefaultSize)
        panelContainer = NSView(frame: initRect)
        panelContainer.wantsLayer = true
        panelContainer.layer?.cornerRadius = 12
        panelContainer.layer?.masksToBounds = true
        panelContainer.layer?.borderWidth = 1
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
        panelContainer.addSubview(wv)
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
        guard let layer = panelContainer?.layer else { return }
        if isDarkTheme {
            layer.backgroundColor = NSColor(calibratedRed: 0.035, green: 0.039, blue: 0.051, alpha: 1.0).cgColor
            layer.borderColor = NSColor.white.withAlphaComponent(0.11).cgColor
        } else {
            layer.backgroundColor = NSColor(calibratedRed: 0.945, green: 0.953, blue: 0.965, alpha: 1.0).cgColor
            layer.borderColor = NSColor.black.withAlphaComponent(0.10).cgColor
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
                loadRemotePopover()
            } else if webReady {
                pushNativeState()
                evalJS("window.__onPopoverOpen && window.__onPopoverOpen();")
                if let tab = pendingTab {
                    pendingTab = nil
                    switchWebTab(tab)
                }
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
        let token = Int(Date().timeIntervalSince1970)
        guard let url = URL(string: "\(server.endpoint.baseURLString)/static/popover.html?v=\(token)") else { return }
        let wv = ensureWebView()
        installAuthUserScript()
        showingServerConfig = false
        webLoadedRemote = true
        webReady = false
        lastFallbackSignature = nil
        let req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 12)
        wv.load(req)
    }

    private func renderFallbackPage() {
        let baseCSS = """
        *{box-sizing:border-box;margin:0;padding:0}
        body{height:100vh;background:#090a0d;color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC",sans-serif;display:flex;flex-direction:column;justify-content:center;align-items:center;padding:28px;text-align:center;-webkit-font-smoothing:antialiased}
        .logo{width:48px;height:48px;border-radius:13px;background:linear-gradient(145deg,#1b2436,#0f141e);border:1px solid rgba(255,255,255,.12);box-shadow:0 4px 14px rgba(0,0,0,.35);display:grid;place-items:center;margin-bottom:16px}
        .spin{width:18px;height:18px;border:2px solid rgba(255,255,255,.14);border-top-color:#60a5fa;border-radius:50%;animation:s .8s linear infinite;margin:0 auto 12px}
        @keyframes s{to{transform:rotate(360deg)}}
        h2{font-size:15.5px;font-weight:650;letter-spacing:-.01em;margin-bottom:6px}
        p{font-size:12.5px;color:#8b98ae;line-height:1.55;max-width:360px}
        pre{margin-top:14px;width:100%;max-height:180px;overflow:auto;text-align:left;background:#121721;border:1px solid rgba(255,255,255,.085);border-radius:9px;padding:10px;font-size:11px;line-height:1.5;color:#cbd5e1;white-space:pre-wrap;word-break:break-all;font-family:ui-monospace,Menlo,monospace}
        .form{width:100%;max-width:308px;margin-top:16px;text-align:left;display:flex;flex-direction:column;gap:10px}
        label{display:flex;flex-direction:column;gap:5px;font-size:12px;font-weight:500;color:#8b98ae}
        input{height:36px;padding:0 11px;border-radius:8px;border:1px solid rgba(255,255,255,.12);background:#121721;color:#f1f5f9;font-size:13px;outline:none;width:100%;transition:border-color .15s}
        input:focus{border-color:#60a5fa}
        .err{min-height:16px;font-size:11.5px;color:#f05252;line-height:1.4;text-align:left}
        .btns{display:flex;flex-wrap:wrap;justify-content:center;gap:8px;margin-top:14px}
        button{height:32px;padding:0 13px;border-radius:8px;border:1px solid rgba(255,255,255,.11);background:#181e2b;color:#f1f5f9;font-size:12.5px;font-weight:500;cursor:pointer;transition:background-color .15s,border-color .15s}
        button:hover{background:#1e2636;border-color:rgba(96,165,250,.35)}
        button.primary{background:#3b82f6;border-color:#3b82f6;color:#ffffff;font-weight:600}
        button.primary:hover{background:#2563eb;border-color:#2563eb}
        button.full{width:100%;height:36px}
        button:disabled{opacity:.6;cursor:wait}
        button.danger{color:#f05252}
        """
        let logoSVG = "<div class=\"logo\"><svg width=\"24\" height=\"24\" viewBox=\"0 0 24 24\" fill=\"none\"><path d=\"M3 16.5L9 10.5L13 14.5L21 6.5\" stroke=\"#ef4444\" stroke-width=\"2.4\" stroke-linecap=\"round\" stroke-linejoin=\"round\"/></svg></div>"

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
            \(isErr ? "" : "<div class=\"spin\"></div>")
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

        if lastFallbackSignature == modeTag && !webLoadedRemote { return }
        lastFallbackSignature = modeTag

        let html = """
        <!DOCTYPE html>
        <html lang="zh-CN"><head><meta charset="utf-8"><style>\(baseCSS)</style></head><body>
        \(bodyHTML)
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

    private func escapeHTML(_ s: String) -> String {
        s.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code == NSURLErrorCancelled { return }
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
            guard let self = self, self.panel.isVisible, !self.showingServerConfig else { return }
            if !self.webLoadedRemote {
                self.loadRemotePopover()
            } else {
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
