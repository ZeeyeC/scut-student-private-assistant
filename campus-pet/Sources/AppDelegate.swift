import AppKit
import WebKit
import UniformTypeIdentifiers

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, NSWindowDelegate {
    static let pages = ["助手", "今日", "日程", "任务", "课程资料", "设置"]
    static func displayPage(_ value: String) -> String {
        ["课表": "日程", "作业": "任务", "目标与复盘": "任务"][value] ?? value
    }
    let options = LaunchOptions.parse()
    lazy var service = ServiceController(options: options)
    let pet = PetView(frame: NSRect(x: 0, y: 0, width: 190, height: 240))
    var panel: PetPanel!
    var taskRingOpen = false
    var todoPanel: PetTodoPanel?
    var todoSession=UUID()
    var todoSelection: String?
    var todoDetail: [String:Any]?
    var todoError: String?
    var detailGeneration=0
    var completedTaskIDs=Set<String>()
    var completionKeys:[String:(revision:Int,key:String)]=[:]
    var todayTasks: [PetScheduledTask] = []
    var taskTimezone = "Asia/Shanghai"
    var ringGeneration = 0
    var loadingTaskRing = false
    var completingTasks = Set<String>()
    var demoStage: NSWindow?
    var bubbleLocalMonitor: Any?
    var bubbleGlobalMonitor: Any?
    lazy var browserLaunchPolicy = BrowserLaunchPolicy()
    var launchingImports = Set<String>()
    var assistant: NSWindow!
    var webView: WKWebView!
    var splitController: WorkspaceSplitViewController!
    var browserBridgeServer: CampusBrowserBridgeServer?
    var bridgeRegistrationTask: Task<Void, Never>?
    var statusItem: NSStatusItem!
    var lastAnimationTime = ProcessInfo.processInfo.systemUptime
    var timer: Timer?
    var reminderTimer: Timer?
    var pendingReminders: [ScheduleReminder] = []
    var announcedReminders = Set<String>()
    var dismissedReminders = Set<String>()
    var checkingReminders = false
    var openingReminder = false
    var sleeping = false
    var latestAssistantMood: PetMood = .starting
    var ready = false
    var starting = false
    var compact = false
    var dragInProgress = false
    var requestedPage = "助手"
    var requestedTaskID:String?
    var segments: NSSegmentedControl!
    var smokeStarted = false
    var automaticActions = true
    var stoppingService = false
    var bypassServiceShutdownOnTerminate = false
    var lastStopError: String?
    var stopBackendOperation: (() async throws -> Void)?
    var terminationReplyHandler: ((Bool) -> Void)?
    var exitConfirmation: NSAlert?
    var serviceConflictAlert: NSAlert?
    var nextPerformanceAt = ProcessInfo.processInfo.systemUptime + 20

    func applicationDidFinishLaunching(_ notification: Notification) {
        if options.smokeDirectory != nil {
            guard !options.projectMode, options.externalService, assistantOrigin.port != 5173,
                  FileManager.default.fileExists(atPath: options.dataDirectory.appendingPathComponent(".pet-smoke-isolated").path) else {
                finishSmoke(error: "验收仅允许独立端口、带隔离标记的临时目录和测试服务。")
                return
            }
        }
        // One pet per app bundle, while allowing isolated smoke-test instances.
        if options.smokeDirectory == nil,
           let identifier = Bundle.main.bundleIdentifier,
           let existing = NSRunningApplication.runningApplications(withBundleIdentifier: identifier)
            .first(where: {
                guard $0.processIdentifier != ProcessInfo.processInfo.processIdentifier else { return false }
                if $0.bundleURL?.standardizedFileURL == Bundle.main.bundleURL.standardizedFileURL { return true }
                guard let other = $0.bundleURL, let runtime = ServiceController.runtimeID() else { return false }
                return ServiceController.runtimeID(in: other) == runtime
            }) {
            existing.activate(options: [.activateAllWindows])
            bypassServiceShutdownOnTerminate = true
            NSApp.terminate(nil); return
        }
        NSApp.setActivationPolicy(.regular)
        if options.smokeDirectory == nil {
            automaticActions = UserDefaults.standard.object(forKey: "automaticActions") as? Bool ?? true
        } else { automaticActions = false }
        installMenus()
        makePet()
        makeAssistant()
        startBrowserBridge()
        NotificationCenter.default.addObserver(self, selector: #selector(screenChanged), name: NSApplication.didChangeScreenParametersNotification, object: nil)
        timer = Timer.scheduledTimer(withTimeInterval: 1.0 / 60.0, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.animate() }
        }
        reminderTimer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            Task { @MainActor in
                await self?.refreshReminders()
                await self?.refreshTaskRing()
            }
        }
        beginService()
    }

    func makePet() {
        panel = PetPanel(contentRect: pet.bounds, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.title = "课间桌宠"
        panel.isOpaque = false; panel.backgroundColor = .clear
        panel.hasShadow = false; panel.hidesOnDeactivate = false
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.isReleasedWhenClosed = false
        panel.contentView = pet
        pet.setAccessibilityElement(true)
        pet.setAccessibilityRole(.button)
        pet.setAccessibilityLabel("奶蛙，点击展开或收起今日待办，拖动移动，右键打开菜单")
        pet.onClick = { [weak self] in
            guard let self else { return }
            self.scheduleNextPerformance()
            if self.sleeping { self.toggleSleep() }
            self.togglePetBubbles()
        }
        pet.onReminderClick = { [weak self] in self?.togglePetBubbles() }
        pet.onMenu = { [weak self] event in
            guard let self else { return }
            self.hidePetBubbles()
            NSMenu.popUpContextMenu(self.petMenu(), with: event, for: self.pet)
        }
        pet.onDragStart = { [weak self] in self?.hidePetBubbles() }
        pet.onMove = { [weak self] in self?.constrainAndSave(); self?.scheduleNextPerformance() }
        if options.smokeDirectory == nil, let stored = UserDefaults.standard.string(forKey: "petOrigin") {
            panel.setFrameOrigin(NSPointFromString(stored))
        } else {
            let visible = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1200, height: 800)
            panel.setFrameOrigin(NSPoint(x: visible.maxX - 215, y: visible.minY + 40))
        }
        constrainAndSave()
        panel.orderFrontRegardless()
    }

    func makeAssistant() {
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 1280, height: 782))
        assistant = NSWindow(
            contentRect: content.bounds,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        assistant.title = "课间 · 桌宠助手"
        assistant.titlebarAppearsTransparent = true
        assistant.titleVisibility = .hidden
        assistant.isMovableByWindowBackground = false
        assistant.minSize = NSSize(width: 440, height: 500)
        assistant.isReleasedWhenClosed = false
        assistant.delegate = self
        assistant.contentView = content
        assistant.center()
        let visible = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let chrome = assistant.frame.height - content.bounds.height
        assistant.setFrame(WorkspaceWindowLayout.initialFrame(visibleFrame: visible, chromeInsets: NSEdgeInsets(top: chrome, left: 0, bottom: 0, right: 0)), display: false)
        if options.smokeDirectory == nil {
            _ = assistant.setFrameUsingName("CampusPetWorkspaceV2")
            var frame = assistant.frame
            frame.size.width = min(frame.width, visible.width); frame.size.height = min(frame.height, visible.height)
            frame.origin.x = min(max(frame.minX, visible.minX), visible.maxX - frame.width)
            frame.origin.y = min(max(frame.minY, visible.minY), visible.maxY - frame.height)
            assistant.setFrame(frame, display: false)
        }
        assistant.setFrameAutosaveName("CampusPetWorkspaceV2")
        let config = WKWebViewConfiguration()
        config.websiteDataStore = options.smokeDirectory == nil ? .default() : .nonPersistent()
        let scripts = config.userContentController
        scripts.add(self, name: "petState")
        if let scriptURL = Bundle.main.url(forResource: "Bridge", withExtension: "js"),
           let js = try? String(contentsOf: scriptURL, encoding: .utf8) {
            scripts.addUserScript(WKUserScript(source: js, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
        }
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self; webView.uiDelegate = self
        splitController = WorkspaceSplitViewController(
            mainWebView: webView,
            isolatedBrowserStore: options.smokeDirectory != nil
        )
        splitController.view.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(splitController.view)
        segments = NSSegmentedControl(labels: Self.pages, trackingMode: .selectOne, target: self, action: #selector(changePage))
        segments.selectedSegment = 3
        segments.isHidden = true // The App content provides the shared main/compact navigation.
        NSLayoutConstraint.activate([
            splitController.view.topAnchor.constraint(equalTo: content.topAnchor),
            splitController.view.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            splitController.view.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            splitController.view.bottomAnchor.constraint(equalTo: content.bottomAnchor),
        ])
        splitController.onBrowserOpenChanged = { [weak self] _ in
            self?.pushCampusBrowserState()
        }
        splitController.onMainPaneWidthChanged = { [weak self] width in
            self?.syncCompactLayout(mainWidth: width)
        }
        splitController.browserPaneController.onStateChange = { [weak self] in
            self?.pushCampusBrowserState()
        }
        syncTitlebarChrome()
    }

    func titlebarInset(fullscreenOverride: Bool? = nil) -> (inset: CGFloat, fullscreen: Bool) {
        let fullscreen = fullscreenOverride ?? assistant?.styleMask.contains(.fullScreen) ?? false
        guard !fullscreen else { return (0, true) }
        guard let assistant else { return (28, false) }
        let measured = max(0, assistant.frame.height - assistant.contentLayoutRect.height)
        return (measured > 0 ? measured : 28, false)
    }

    func syncTitlebarChrome(fullscreenOverride: Bool? = nil) {
        let chrome = titlebarInset(fullscreenOverride: fullscreenOverride)
        splitController?.updateTitlebarChrome(titlebarInset: chrome.inset, fullscreen: chrome.fullscreen)
        let payload: [String: Any] = ["titlebarInset": Int(round(chrome.inset)), "fullscreen": chrome.fullscreen]
        if let data = try? JSONSerialization.data(withJSONObject: payload),
           let literal = String(data: data, encoding: .utf8) {
            webView?.evaluateJavaScript("window.__campusPet?.windowChrome(\(literal));") { _, _ in }
        }
    }

    func syncCompactLayout(mainWidth: CGFloat? = nil) {
        let measured = mainWidth ?? splitController?.mainPaneWidth ?? assistant?.contentView?.bounds.width ?? 1280
        let width = measured > 0 ? measured : (assistant?.contentView?.bounds.width ?? 1280)
        compact = width < 640
        webView?.evaluateJavaScript("window.__campusPet?.layout(\(compact));") { _, _ in }
    }

    func pushCampusBrowserState() {
        let pane = splitController?.browserPaneController
        let state: [String: Any] = [
            "open": splitController?.isBrowserOpen ?? false,
            "url": pane?.currentURLString ?? "",
            "title": pane?.currentTitle ?? "",
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: state),
              let literal = String(data: data, encoding: .utf8) else { return }
        webView?.evaluateJavaScript("window.dispatchEvent(new CustomEvent('campus-browser-state',{detail:\(literal)}));") { _, _ in }
    }

    func startBrowserBridge() {
        guard browserBridgeServer == nil else { return }
        let server = CampusBrowserBridgeServer { [weak self] request in
            guard let self else { return .error("桌面应用已退出", statusCode: 503, reasonPhrase: "Service Unavailable") }
            return await self.handleBrowserBridgeRequest(request)
        }
        browserBridgeServer = server
        Task { @MainActor [weak self] in
            do {
                _ = try await server.start()
                self?.scheduleBrowserBridgeRegistration()
            } catch {
                // Bridge failure must never crash the main workspace.
            }
        }
    }

    func scheduleBrowserBridgeRegistration() {
        bridgeRegistrationTask?.cancel()
        bridgeRegistrationTask = Task { @MainActor [weak self] in
            guard let self,
                  let server = self.browserBridgeServer,
                  let bridgeURL = server.baseURL else { return }
            for _ in 0..<12 {
                guard !Task.isCancelled else { return }
                if self.ready, self.trusted(self.webView?.url) {
                    let outcome = try? await self.webView.callAsyncJavaScript("""
                        const csrfResp = await fetch('/api/csrf', { credentials: 'same-origin' });
                        if (!csrfResp.ok) return { ok: false, status: csrfResp.status };
                        const csrf = (await csrfResp.json()).csrf_token;
                        const resp = await fetch('/api/local/browser-bridge/register', {
                          method: 'POST',
                          credentials: 'same-origin',
                          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
                          body: JSON.stringify({ url, token })
                        });
                        return { ok: resp.ok, status: resp.status };
                        """,
                        arguments: ["url": bridgeURL.absoluteString, "token": server.token],
                        in: nil,
                        contentWorld: .page
                    ) as? [String: Any]
                    if outcome?["ok"] as? Bool == true { return }
                }
                try? await Task.sleep(nanoseconds: 400_000_000)
            }
        }
    }

    func handleBrowserBridgeRequest(_ request: BridgeHTTPRequest) async -> BridgeHTTPResponse {
        guard let splitController else {
            return .error("校园浏览器尚未初始化", statusCode: 503, reasonPhrase: "Service Unavailable")
        }
        let pane = splitController.browserPaneController
        switch (request.method, request.path) {
        case ("POST", "/bridge/browser/open"):
            guard let object = try? JSONSerialization.jsonObject(with: request.body) as? [String: Any],
                  let rawURL = object["url"] as? String,
                  let url = CampusBrowserPolicy.validateURL(rawURL) else {
                return .error("url 必须为有效的 http/https 地址", statusCode: 400)
            }
            splitController.setBrowserOpen(true, animated: true)
            do {
                let result = try await pane.openURL(url)
                return .json(result)
            } catch {
                return .error(error.localizedDescription, statusCode: 502, reasonPhrase: "Bad Gateway")
            }

        case ("GET", "/bridge/browser/cookies"):
            guard let rawDomain = request.queryItems["domain"],
                  let domain = CampusBrowserPolicy.validateDomain(rawDomain) else {
                return .error("缺少有效的 domain 查询参数", statusCode: 400)
            }
            do {
                let result = try await pane.getCookies(domain: domain)
                return .json(result)
            } catch {
                return .error(error.localizedDescription, statusCode: 500, reasonPhrase: "Internal Server Error")
            }

        case ("POST", "/bridge/browser/eval_js"):
            guard let object = try? JSONSerialization.jsonObject(with: request.body) as? [String: Any],
                  let script = object["script"] as? String,
                  !script.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                return .error("缺少有效的 script 字段", statusCode: 400)
            }
            let result = await pane.evalJS(script)
            return .json(result)

        case ("GET", "/bridge/browser/screenshot"):
            let format = (request.queryItems["format"] ?? "png").lowercased()
            guard format == "png" || format == "jpeg" else {
                return .error("format 仅支持 png 或 jpeg", statusCode: 400)
            }
            guard splitController.isBrowserOpen else {
                return .error("校园浏览器当前已收起，请先打开目标页面后再截图", statusCode: 409, reasonPhrase: "Conflict")
            }
            do {
                let result = try await pane.takeScreenshot(format: format)
                return .json(result)
            } catch {
                return .error(error.localizedDescription, statusCode: 500, reasonPhrase: "Internal Server Error")
            }

        default:
            return .error("未找到桥接接口", statusCode: 404, reasonPhrase: "Not Found")
        }
    }

    @objc func toggleCampusBrowser(_ sender: Any?) {
        showAssistant()
        splitController?.toggleBrowser(animated: true)
    }

    func handleCampusBrowserMessage(_ body: [String: Any]) {
        guard let command = body["command"] as? String else { return }
        switch command {
        case "toggle":
            splitController?.toggleBrowser(animated: true)
        case "open":
            splitController?.setBrowserOpen(true, animated: true)
            if let payload = body["payload"] as? [String: Any],
               let rawURL = payload["url"] as? String,
               let url = CampusBrowserPolicy.validateURL(rawURL) {
                splitController?.browserPaneController.browserWebView.load(URLRequest(url: url))
            }
        case "close":
            splitController?.setBrowserOpen(false, animated: true)
        case "state":
            pushCampusBrowserState()
        default:
            break
        }
    }

    func installMenus() {
        let mainMenu = NSMenu()
        let appItem = NSMenuItem(); mainMenu.addItem(appItem)
        let menu = NSMenu()
        menu.addItem(item("打开助手", #selector(openChat), "1"))
        menu.addItem(item("显示桌宠", #selector(showPet), "0"))
        menu.addItem(item("切换校园浏览器", #selector(toggleCampusBrowser(_:)), "\\"))
        menu.addItem(item("切换窗口大小", #selector(toggleLayout(_:)), ""))
        menu.addItem(.separator())
        menu.addItem(item("关闭助手面板", #selector(closePanel), "w"))
        menu.addItem(item("仅退出桌宠（后台继续运行）", #selector(quit)))
        menu.addItem(item("退出课间", #selector(normalQuit), "q"))
        appItem.submenu = menu
        let editItem = NSMenuItem(title: "编辑", action: nil, keyEquivalent: "")
        let edit = NSMenu(title: "编辑")
        for (title, selector, key) in [("撤销", "undo:", "z"), ("剪切", "cut:", "x"), ("复制", "copy:", "c"), ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            edit.addItem(NSMenuItem(title: title, action: Selector(selector), keyEquivalent: key))
        }
        editItem.submenu = edit; mainMenu.addItem(editItem)
        NSApp.mainMenu = mainMenu
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.image = NSImage(systemSymbolName: "sparkles", accessibilityDescription: "课间桌宠")
        statusItem.button?.toolTip = "课间 · 桌宠助手"
        statusItem.menu = petMenu()
    }

    func item(_ title: String, _ action: Selector, _ key: String = "") -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = self
        return item
    }

    func petMenu() -> NSMenu {
        let menu = NSMenu(title: "课间")
        menu.addItem(item("和我聊聊", #selector(openChat)))
        menu.addItem(item("今日安排", #selector(openToday)))
        menu.addItem(item("课后作业询问", #selector(openHomework)))
        menu.addItem(item("模型与设置", #selector(openSettings)))
        menu.addItem(item("显示桌宠", #selector(showPet)))
        menu.addItem(item("隐藏桌宠（菜单栏可恢复）", #selector(hidePet)))
        menu.addItem(item("暂停 / 恢复动画", #selector(toggleSleep)))
        let actionItem = NSMenuItem(title: "表演动作", action: nil, keyEquivalent: "")
        let actions = NSMenu(title: "表演动作")
        for action in pet.availableActions {
            let entry = item(action.title, #selector(performAction(_:)))
            entry.representedObject = action.id
            actions.addItem(entry)
        }
        actions.addItem(.separator())
        actions.addItem(item("停止当前动作", #selector(stopPerformance)))
        actionItem.submenu = actions; menu.addItem(actionItem)
        let automatic = item("自由表演（空闲时随机动作）", #selector(toggleAutomaticActions))
        automatic.state = automaticActions ? .on : .off
        menu.addItem(automatic)
        menu.addItem(.separator())
        menu.addItem(item("重新连接本机服务", #selector(reconnect)))
        let exit = NSMenuItem(title: "关闭与退出", action: nil, keyEquivalent: "")
        let exits = NSMenu(title: "关闭与退出")
        exits.addItem(item("仅退出桌宠（后台继续运行）", #selector(quit)))
        exits.addItem(item("停止后台并退出…", #selector(stopServiceAndQuit)))
        exit.submenu = exits; menu.addItem(exit)
        return menu
    }

    func beginService() {
        guard !starting, serviceConflictAlert == nil else { return }
        starting = true; ready = false; receiveAssistantMood(.starting)
        let startingHTML = "<html lang='zh'><meta charset='utf-8'><body style='font:15px -apple-system;padding:36px;background:white;color:#303640'><h2>课间</h2><p>正在连接助手…</p></body></html>"
        webView.loadHTMLString(startingHTML, baseURL: nil)
        Task {
            do {
                try await service.start()
                service.persistSelectionIfNeeded()
                ready = true; starting = false; receiveAssistantMood(.idle)
                webView.load(URLRequest(url: assistantOrigin))
            } catch {
                starting = false; receiveAssistantMood(.error)
                let safe = error.localizedDescription.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
                webView.loadHTMLString("<meta charset='utf-8'><body style='font:15px -apple-system;padding:32px'><h2>暂时没有连接成功</h2><p>\(safe)</p><p>处理后，点击菜单栏「重新连接本机服务」。</p></body>", baseURL: nil)
                showAssistant()
                if let conflict = error as? ServiceConflict, options.smokeDirectory == nil {
                    presentServiceConflict(conflict.inspection)
                }
                if options.smokeDirectory != nil { finishSmoke(error: error.localizedDescription) }
            }
        }
    }

    func presentServiceConflict(_ inspection: ServiceInspection) {
        guard let token = inspection.handoffToken, serviceConflictAlert == nil else { return }
        let alert = NSAlert()
        alert.messageText = "另一份课间正在运行"
        alert.informativeText = "切换会正常退出旧版本并停止其后台，再启动当前版本。请先保存旧窗口中未提交的内容。\n\n当前将使用的资料：\n\(options.dataDirectory.path)\n\n各资料目录都会保留，不会合并或覆盖。"
        alert.addButton(withTitle: "切换到此版本")
        alert.addButton(withTitle: "取消")
        alert.buttons.last?.keyEquivalent = "\u{1b}"
        serviceConflictAlert = alert
        alert.beginSheetModal(for: assistant) { [weak self] response in
            guard let self else { return }
            self.serviceConflictAlert = nil
            guard response == .alertFirstButtonReturn else { return }
            self.starting = true
            Task { @MainActor in
                do {
                    // Ask other versions to quit normally; never force terminate.
                    let others = NSRunningApplication.runningApplications(withBundleIdentifier: Bundle.main.bundleIdentifier ?? "cn.campuscompanion.pet")
                        .filter { $0.processIdentifier != ProcessInfo.processInfo.processIdentifier }
                    for old in others { _ = old.terminate() }
                    let deadline = ProcessInfo.processInfo.systemUptime + 12
                    while others.contains(where: { !$0.isTerminated }) {
                        guard ProcessInfo.processInfo.systemUptime < deadline else {
                            throw ServiceError.message("旧版本尚未退出，可能正在处理请求。请在旧窗口完成操作后重试，个人资料已保留。")
                        }
                        try await Task.sleep(nanoseconds: 200_000_000)
                    }
                    // A normal quit may have already stopped it. If not, stop only
                    // the exact service snapshot approved in this sheet.
                    let current = try await self.service.inspect()
                    if current.state != "absent" { try await self.service.handoff(token: token) }
                    self.starting = false
                    self.beginService()
                } catch {
                    self.starting = false
                    self.showStopError(error.localizedDescription)
                }
            }
        }
    }

    func showAssistant(page: String? = nil) {
        hidePetBubbles()
        if let page { requestedPage = page;requestedTaskID=nil }
        NSApp.activate(ignoringOtherApps: true)
        assistant.makeKeyAndOrderFront(nil)
        navigate()
        checkAfterClass()
    }

    func navigate() {
        guard let index = Self.pages.firstIndex(of: Self.displayPage(requestedPage)) else { return }
        segments.selectedSegment = index
        let target:Any=requestedTaskID.flatMap{WorkspaceNavigation.taskTarget(id:$0)} ?? (requestedPage as Any)
        let literal = String(data: try! JSONSerialization.data(withJSONObject: [target]), encoding: .utf8)!
        webView.evaluateJavaScript("window.__campusPet?.navigate(\(literal)[0]);") { _, _ in }
    }

    func animate() {
        let now = ProcessInfo.processInfo.systemUptime
        let delta = min(0.25, max(0, now - lastAnimationTime))
        lastAnimationTime = now
        guard let panel else { return }
        pet.animationsVisible = panel.isVisible
        guard panel.isVisible else { return }
        pet.reducedMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if pet.reducedMotion, pet.hasActiveAction { pet.stopAction() }
        if !sleeping && !pet.reducedMotion {
            pet.advanceAnimation(by: delta)
            if automaticActions, !taskRingOpen, pet.reminderText == nil, pet.mood == .idle, !pet.hasActiveAction,
               NSEvent.pressedMouseButtons == 0,
               ProcessInfo.processInfo.systemUptime >= nextPerformanceAt {
                if let action = pet.availableActions.randomElement() { pet.playAction(action.id) }
                scheduleNextPerformance()
            }
        }
        // A transparent rectangle must not steal clicks from apps below it.
        // Keep mouse events enabled while dragging, even beyond our old frame.
        let point = panel.convertPoint(fromScreen: NSEvent.mouseLocation)
        if NSEvent.pressedMouseButtons == 0 {
            panel.ignoresMouseEvents = !pet.isInteractive(point)

        }
    }

    func constrainAndSave() {
        let frames = NSScreen.screens.map(\.visibleFrame)
        let frame = panel.frame
        let best = frames.max { a, b in
            let ia = a.intersection(frame), ib = b.intersection(frame)
            return ia.width * ia.height < ib.width * ib.height
        } ?? NSRect(x: 0, y: 0, width: 1200, height: 800)
        panel.setFrameOrigin(NSPoint(x: min(max(frame.minX, best.minX), best.maxX - frame.width), y: min(max(frame.minY, best.minY), best.maxY - frame.height)))
        if options.smokeDirectory == nil {
            UserDefaults.standard.set(NSStringFromPoint(panel.frame.origin), forKey: "petOrigin")
        }
    }

    @objc func screenChanged() { hidePetBubbles(); constrainAndSave() }
    @objc func openChat() { showAssistant(page: "助手") }
    @objc func openToday() { showAssistant(page: "今日") }
    @objc func openHomework() { showAssistant(page: "今日"); checkAfterClass(manual: true) }
    func checkAfterClass(manual: Bool = false) {
        guard ready else { return }
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('campus-after-class-open', {detail:{manual:\(manual ? "true" : "false")}}));") { _, _ in }
    }
    func applicationDidBecomeActive(_ notification: Notification) { checkAfterClass() }
    @objc func openSettings() { showAssistant(page: "设置") }
    @objc func showReview() {
        showAssistant(page: "助手")
        webView.evaluateJavaScript("window.__campusPet?.showReview();")
    }
    @objc func showPet() { pet.animationsVisible = true; lastAnimationTime = ProcessInfo.processInfo.systemUptime; panel.orderFrontRegardless(); constrainAndSave(); scheduleNextPerformance() }
    @objc func hidePet() { hidePetBubbles(); pet.animationsVisible = false; panel.orderOut(nil) }
    @objc func closePanel() { assistant.orderOut(nil) }
    @objc func normalQuit() { NSApp.terminate(nil) }
    @objc func quit() {
        bypassServiceShutdownOnTerminate = true
        NSApp.terminate(nil)
    }
    @objc func stopServiceAndQuit() {
        guard !stoppingService, exitConfirmation == nil else { return }
        guard ready, trusted(webView?.url) else {
            showStopError(starting ? "正在启动后台，请稍后重试；也可以选择仅退出桌宠。" : "尚未连接本机助手。请先重新连接，或选择仅退出桌宠。")
            return
        }
        let alert = NSAlert()
        alert.messageText = "停止后台并退出桌宠？"
        alert.informativeText = "浏览器中的 Web UI 也会断开。请先保存正在编辑或校对的内容。个人资料和模型配置会保留。"
        alert.addButton(withTitle: "停止后台并退出")
        alert.addButton(withTitle: "取消")
        // Cancelling, including Escape or closing the sheet, is side-effect free.
        alert.buttons.last?.keyEquivalent = "\u{1b}"
        exitConfirmation = alert
        NSApp.activate(ignoringOtherApps: true)
        assistant.makeKeyAndOrderFront(nil)
        alert.beginSheetModal(for: assistant) { [weak self] response in
            guard let self else { return }
            self.exitConfirmation = nil
            guard response == .alertFirstButtonReturn else { return }
            Task {
                do {
                    try await self.stopBackend()
                    self.bypassServiceShutdownOnTerminate = true
                    self.normalQuit()
                }
                catch { self.showStopError(error.localizedDescription) }
            }
        }
    }
    func stopBackend() async throws {
        if let stopBackendOperation {
            try await stopBackendOperation()
            ready = false
            return
        }
        guard !stoppingService else { throw ServiceError.message("正在停止后台，请稍候。") }
        guard ready, trusted(webView?.url) else { throw ServiceError.message("尚未连接本机助手，请先重新连接。") }
        stoppingService = true
        defer { stoppingService = false }
        let result: Any?
        do {
            result = try await webView.callAsyncJavaScript(ServiceController.shutdownJavaScript, arguments: [:], in: nil, contentWorld: .page)
        } catch {
            throw ServiceError.message("停止请求未能完成。请检查助手连接后重试；桌宠已保留，也可选择仅退出桌宠。")
        }
        guard let reply = result as? [String: Any], reply["stopping"] as? Bool == true else {
            throw ServiceError.message((result as? [String: Any])?["reason"] as? String ?? "后台没有接受停止请求，请稍后重试。")
        }
        try await service.waitUntilStopped()
        ready = false
    }
    func showStopError(_ message: String) {
        lastStopError = message
        guard let assistant else { return }
        let alert = NSAlert()
        alert.messageText = "未能停止后台"
        alert.informativeText = message
        alert.addButton(withTitle: "知道了")
        NSApp.activate(ignoringOtherApps: true)
        assistant.makeKeyAndOrderFront(nil)
        alert.beginSheetModal(for: assistant) { _ in }
    }
    @objc func reconnect() { beginService() }
    @objc func toggleSleep() {
        if !sleeping { latestAssistantMood = pet.mood }
        sleeping.toggle(); pet.mood = sleeping ? .sleeping : latestAssistantMood
        scheduleNextPerformance()
    }
    func receiveAssistantMood(_ mood: PetMood) {
        latestAssistantMood = mood
        if mood != .idle { pet.stopAction(); scheduleNextPerformance() }
        if !sleeping { pet.mood = mood }
    }
    func scheduleNextPerformance() {
        nextPerformanceAt = ProcessInfo.processInfo.systemUptime + Double.random(in: 18...32)
    }
    @objc func performAction(_ sender: NSMenuItem) {
        guard let key = sender.representedObject as? String else { return }
        pet.reducedMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if sleeping { toggleSleep() }
        pet.animationsVisible = true
        pet.playAction(key)
        scheduleNextPerformance()
        panel.orderFrontRegardless()
    }
    @objc func stopPerformance() { pet.stopAction(); scheduleNextPerformance() }
    @objc func toggleAutomaticActions() {
        automaticActions.toggle()
        if options.smokeDirectory == nil { UserDefaults.standard.set(automaticActions, forKey: "automaticActions") }
        scheduleNextPerformance()
        statusItem.menu = petMenu()
    }
    @objc func changePage() {
        requestedPage = Self.pages[segments.selectedSegment];requestedTaskID=nil
        navigate()
    }
    @objc func toggleLayout(_ sender: Any?) {
        compact.toggle()
        if compact, splitController?.isBrowserOpen == true {
            splitController.setBrowserOpen(false, animated: false)
        }
        webView.evaluateJavaScript("window.__campusPet?.layout(\(compact));")
        var frame = assistant.frame
        frame.size = assistant.frameRect(forContentRect: NSRect(origin: .zero, size: compact ? NSSize(width: 560, height: 720) : NSSize(width: 1280, height: 782))).size
        let visible = assistant.screen?.visibleFrame ?? NSScreen.main!.visibleFrame
        frame.size.width = min(frame.width, visible.width)
        frame.size.height = min(frame.height, visible.height)
        frame.origin.x = min(max(visible.minX, frame.minX), visible.maxX - frame.width)
        frame.origin.y = min(max(visible.minY, frame.minY), visible.maxY - frame.height)
        assistant.setFrame(frame, display: true, animate: true)
    }
    func windowDidResize(_ notification: Notification) {
        guard let window = notification.object as? NSWindow, window === assistant else { return }
        syncCompactLayout()
        syncTitlebarChrome()
    }
    func windowWillEnterFullScreen(_ notification: Notification) {
        guard let window = notification.object as? NSWindow, window === assistant else { return }
        syncTitlebarChrome(fullscreenOverride: true)
    }
    func windowDidEnterFullScreen(_ notification: Notification) {
        guard let window = notification.object as? NSWindow, window === assistant else { return }
        syncTitlebarChrome(fullscreenOverride: true)
    }
    func windowDidExitFullScreen(_ notification: Notification) {
        guard let window = notification.object as? NSWindow, window === assistant else { return }
        syncTitlebarChrome(fullscreenOverride: false)
    }
    @objc func openBrowser() {
        hidePetBubbles()
        showAssistant(page: "日程")
        webView.evaluateJavaScript("window.dispatchEvent(new Event('campus-start-import'));")
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showPet(); showAssistant(); return true
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if bypassServiceShutdownOnTerminate {
            bypassServiceShutdownOnTerminate = false
            return .terminateNow
        }
        // A failed connection owns no backend. Quitting its window must neither
        // be blocked nor stop the conflicting profile/version.
        if !ready && !starting { return .terminateNow }
        Task { @MainActor in
            do {
                try await self.stopBackend()
                if let handler = self.terminationReplyHandler {
                    handler(true)
                } else {
                    sender.reply(toApplicationShouldTerminate: true)
                }
            } catch {
                self.showStopError(error.localizedDescription)
                if let handler = self.terminationReplyHandler {
                    handler(false)
                } else {
                    sender.reply(toApplicationShouldTerminate: false)
                }
            }
        }
        return .terminateLater
    }
    func applicationWillTerminate(_ notification: Notification) {
        timer?.invalidate()
        reminderTimer?.invalidate()
        bridgeRegistrationTask?.cancel()
        browserBridgeServer?.stop()
        hidePetBubbles()
        // The service may be shared with the original app/browser. Do not kill it.
    }
    func windowShouldClose(_ sender: NSWindow) -> Bool { sender.orderOut(nil); return false }

    func trusted(_ url: URL?) -> Bool {
        guard let url else { return false }
        return url.scheme == "http" && url.host == "127.0.0.1" && url.port == assistantOrigin.port
    }
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
        if trusted(url) || url.absoluteString == "about:blank" { decisionHandler(.allow); return }
        if navigationAction.navigationType == .linkActivated { presentWebReference(url) }
        decisionHandler(.cancel)
    }
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url { presentWebReference(url) }
        return nil
    }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, trusted(message.frameInfo.request.url) else { return }
        if let body = message.body as? [String: Any] {
            if body["channel"] as? String == "campus-browser-v1" {
                handleCampusBrowserMessage(body)
                return
            }
            handleImportMessage(body)
            return
        }
        guard let value = message.body as? String else { return }
        if value == "choose-reminder-file" { chooseReminderFile(); return }
        if value == "after-class-due" {
            pet.stopAction(); showAssistant(); return
        }
        if value == "calendar-saved" {
            requestedPage = "日程"; segments.selectedSegment = 1; return
        }
        guard let mood = PetMood(rawValue: value) else { return }
        receiveAssistantMood(mood)
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard trusted(webView.url) else { return }
        navigate()
        syncCompactLayout()
        syncTitlebarChrome()
        pushCampusBrowserState()
        scheduleBrowserBridgeRegistration()
        if taskRingOpen { Task { await refreshTaskRing() } }
        if options.smokeDirectory != nil && !smokeStarted { smokeStarted = true; runSmoke() }
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled { receiveAssistantMood(.error) }
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { receiveAssistantMood(.error); webView.reload() }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert(); alert.messageText = message
        alert.addButton(withTitle: "确认"); alert.addButton(withTitle: "取消")
        alert.beginSheetModal(for: assistant) { completionHandler($0 == .alertFirstButtonReturn) }
    }
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert(); alert.messageText = message
        alert.beginSheetModal(for: assistant) { _ in completionHandler() }
    }
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard webView === self.webView, frame.isMainFrame, trusted(frame.request.url) else {
            completionHandler(nil); return
        }
        let picker = NSOpenPanel()
        picker.canChooseDirectories = false; picker.allowsMultipleSelection = parameters.allowsMultipleSelection
        picker.allowedContentTypes = [.png, .jpeg, .webP, .pdf, .plainText] + ["docx", "pptx", "xlsx", "md", "bib", "ris"].compactMap { UTType(filenameExtension: $0) }
        picker.beginSheetModal(for: assistant) { completionHandler($0 == .OK ? picker.urls : nil) }
    }
}
