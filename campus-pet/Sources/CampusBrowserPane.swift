import AppKit
import WebKit

/// Transparent drag strip that forwards synchronous AppKit mouse events to
/// `NSWindow.performDrag(with:)` and double-click `NSWindow.performZoom(_:)`.
@MainActor
final class WindowTitlebarDragView: NSView {
    var isDragEnabled = true

    override var mouseDownCanMoveWindow: Bool { false }

    override func mouseDown(with event: NSEvent) {
        guard isDragEnabled, let window, !window.styleMask.contains(.fullScreen) else {
            super.mouseDown(with: event)
            return
        }
        if event.clickCount == 2 {
            window.performZoom(nil)
            return
        }
        if event.clickCount == 1 {
            window.performDrag(with: event)
            return
        }
        super.mouseDown(with: event)
    }
}

enum CampusBrowserPolicy {
    static let persistentStoreIdentifier = UUID(uuidString: "7B9A6E6D-5C84-4C3A-9D5E-8B1E4F2C3A10")!

    static func validateURL(_ raw: String) -> URL? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.count <= 4096,
              let components = URLComponents(string: trimmed),
              let scheme = components.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = components.host, !host.isEmpty,
              components.user == nil, components.password == nil,
              let url = components.url else {
            return nil
        }
        return url
    }

    static func normalizeAddressInput(_ raw: String) -> URL? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if trimmed.contains("://") {
            return validateURL(trimmed)
        }
        if trimmed.contains(":") && !trimmed.contains("/") && !trimmed.contains(".") {
            return nil
        }
        return validateURL("https://" + trimmed)
    }

    static func validateDomain(_ raw: String) -> String? {
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "."))
            .lowercased()
        guard !cleaned.isEmpty, cleaned.count <= 253 else { return nil }
        let pattern = "^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
        guard cleaned.range(of: pattern, options: .regularExpression) != nil else { return nil }
        return cleaned
    }

    static func cookieMatches(cookieDomain: String, requestedDomain: String) -> Bool {
        guard let target = validateDomain(requestedDomain) else { return false }
        let cookie = cookieDomain.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "."))
            .lowercased()
        guard !cookie.isEmpty else { return false }
        if cookie == target { return true }
        if cookie.hasSuffix("." + target) { return true }
        if cookie.contains("."), target.hasSuffix("." + cookie) { return true }
        return false
    }

    static func sanitizeJSONValue(_ value: Any?) -> Any {
        guard let value else { return NSNull() }
        if value is NSNull { return NSNull() }
        if let string = value as? String { return string }
        if let number = value as? NSNumber {
            if let doubleValue = value as? Double, !doubleValue.isFinite {
                return NSNull()
            }
            return number
        }
        if let date = value as? Date {
            return ISO8601DateFormatter().string(from: date)
        }
        if let array = value as? [Any] {
            return array.map { sanitizeJSONValue($0) }
        }
        if let dict = value as? [String: Any] {
            var out: [String: Any] = [:]
            for (k, v) in dict { out[k] = sanitizeJSONValue(v) }
            return out
        }
        return String(describing: value)
    }

    @MainActor
    static func makeDataStore(isolatedNonPersistent: Bool, customIdentifier: UUID? = nil) -> WKWebsiteDataStore {
        if isolatedNonPersistent {
            return .nonPersistent()
        }
        if #available(macOS 14.0, *) {
            return WKWebsiteDataStore(forIdentifier: customIdentifier ?? persistentStoreIdentifier)
        }
        return .default()
    }
}

@MainActor
final class CampusBrowserPaneController: NSViewController, WKNavigationDelegate, WKUIDelegate, NSTextFieldDelegate {
    let browserWebView: WKWebView
    let toolbarView = WindowTitlebarDragView()
    let addressField = NSTextField()
    let refreshButton = NSButton()
    let closeButton = NSButton()
    private let separator = NSView()

    var onRequestClose: (() -> Void)?
    var onStateChange: (() -> Void)?
    var currentURLString: String { browserWebView.url?.absoluteString ?? "" }
    var currentTitle: String { browserWebView.title ?? "" }

    private var pendingNavigation: CheckedContinuation<Void, Error>?
    private var navigationTimeoutTask: Task<Void, Never>?

    init(isolatedNonPersistent: Bool = false, dataStoreIdentifier: UUID? = nil) {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = CampusBrowserPolicy.makeDataStore(
            isolatedNonPersistent: isolatedNonPersistent,
            customIdentifier: dataStoreIdentifier
        )
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        self.browserWebView = WKWebView(frame: .zero, configuration: config)
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func loadView() {
        let root = NSView(frame: NSRect(x: 0, y: 0, width: 460, height: 782))
        root.wantsLayer = true

        toolbarView.translatesAutoresizingMaskIntoConstraints = false
        toolbarView.wantsLayer = true
        toolbarView.layer?.backgroundColor = WorkspaceAppearance.soft.cgColor

        addressField.translatesAutoresizingMaskIntoConstraints = false
        addressField.placeholderString = "输入校内网址，如 https://jw.scut.edu.cn"
        addressField.font = NSFont.systemFont(ofSize: 12)
        addressField.isBezeled = true
        addressField.bezelStyle = .roundedBezel
        addressField.focusRingType = .default
        addressField.lineBreakMode = .byTruncatingTail
        addressField.usesSingleLineMode = true
        addressField.delegate = self
        addressField.target = self
        addressField.action = #selector(submitAddress)
        addressField.setAccessibilityLabel("校园浏览器地址栏")

        refreshButton.translatesAutoresizingMaskIntoConstraints = false
        refreshButton.bezelStyle = .texturedRounded
        refreshButton.isBordered = false
        refreshButton.image = NSImage(systemSymbolName: "arrow.clockwise", accessibilityDescription: "刷新页面")
        refreshButton.toolTip = "刷新页面"
        refreshButton.target = self
        refreshButton.action = #selector(toggleReloadOrStop)
        refreshButton.setAccessibilityLabel("刷新校园浏览器")

        closeButton.translatesAutoresizingMaskIntoConstraints = false
        closeButton.bezelStyle = .texturedRounded
        closeButton.isBordered = false
        closeButton.image = NSImage(systemSymbolName: "xmark", accessibilityDescription: "关闭校园浏览器")
        closeButton.toolTip = "收起校园浏览器"
        closeButton.target = self
        closeButton.action = #selector(closePane)
        closeButton.setAccessibilityLabel("关闭校园浏览器")

        separator.translatesAutoresizingMaskIntoConstraints = false
        separator.wantsLayer = true
        separator.layer?.backgroundColor = WorkspaceAppearance.line.cgColor

        browserWebView.translatesAutoresizingMaskIntoConstraints = false
        browserWebView.navigationDelegate = self
        browserWebView.uiDelegate = self
        browserWebView.allowsBackForwardNavigationGestures = true

        toolbarView.addSubview(addressField)
        toolbarView.addSubview(refreshButton)
        toolbarView.addSubview(closeButton)
        root.addSubview(toolbarView)
        root.addSubview(separator)
        root.addSubview(browserWebView)

        NSLayoutConstraint.activate([
            toolbarView.topAnchor.constraint(equalTo: root.topAnchor),
            toolbarView.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            toolbarView.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            toolbarView.heightAnchor.constraint(equalToConstant: 40),

            addressField.leadingAnchor.constraint(equalTo: toolbarView.leadingAnchor, constant: 10),
            addressField.centerYAnchor.constraint(equalTo: toolbarView.centerYAnchor),
            addressField.trailingAnchor.constraint(equalTo: refreshButton.leadingAnchor, constant: -6),

            refreshButton.trailingAnchor.constraint(equalTo: closeButton.leadingAnchor, constant: -4),
            refreshButton.centerYAnchor.constraint(equalTo: toolbarView.centerYAnchor),
            refreshButton.widthAnchor.constraint(equalToConstant: 26),
            refreshButton.heightAnchor.constraint(equalToConstant: 26),

            closeButton.trailingAnchor.constraint(equalTo: toolbarView.trailingAnchor, constant: -8),
            closeButton.centerYAnchor.constraint(equalTo: toolbarView.centerYAnchor),
            closeButton.widthAnchor.constraint(equalToConstant: 26),
            closeButton.heightAnchor.constraint(equalToConstant: 26),

            separator.topAnchor.constraint(equalTo: toolbarView.bottomAnchor),
            separator.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            separator.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            separator.heightAnchor.constraint(equalToConstant: 1),

            browserWebView.topAnchor.constraint(equalTo: separator.bottomAnchor),
            browserWebView.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            browserWebView.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            browserWebView.bottomAnchor.constraint(equalTo: root.bottomAnchor),
        ])

        self.view = root
    }

    override func viewDidLayout() {
        super.viewDidLayout()
        updateColors()
    }

    func updateColors() {
        view.effectiveAppearance.performAsCurrentDrawingAppearance {
            toolbarView.layer?.backgroundColor = WorkspaceAppearance.soft.cgColor
            separator.layer?.backgroundColor = WorkspaceAppearance.line.cgColor
        }
    }

    func setTitlebarDragEnabled(_ enabled: Bool) {
        toolbarView.isDragEnabled = enabled
    }

    @objc private func submitAddress() {
        guard let url = CampusBrowserPolicy.normalizeAddressInput(addressField.stringValue) else {
            NSSound.beep()
            return
        }
        addressField.stringValue = url.absoluteString
        browserWebView.load(URLRequest(url: url))
    }

    @objc private func toggleReloadOrStop() {
        if browserWebView.isLoading {
            browserWebView.stopLoading()
        } else if browserWebView.url != nil {
            browserWebView.reload()
        } else {
            submitAddress()
        }
    }

    @objc private func closePane() {
        onRequestClose?()
    }

    private func syncToolbarState() {
        if let url = browserWebView.url?.absoluteString, !url.isEmpty {
            if view.window?.firstResponder !== addressField.currentEditor() {
                addressField.stringValue = url
            }
        }
        refreshButton.image = NSImage(
            systemSymbolName: browserWebView.isLoading ? "xmark" : "arrow.clockwise",
            accessibilityDescription: browserWebView.isLoading ? "停止加载" : "刷新页面"
        )
        refreshButton.toolTip = browserWebView.isLoading ? "停止加载" : "刷新页面"
        onStateChange?()
    }

    // MARK: - Bridge Operations (Section 7.3)

    func openURL(_ url: URL, timeoutSeconds: Double = 25) async throws -> [String: Any] {
        finishPendingNavigation(error: CancellationError())
        addressField.stringValue = url.absoluteString

        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            pendingNavigation = continuation
            navigationTimeoutTask?.cancel()
            navigationTimeoutTask = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(timeoutSeconds * 1_000_000_000))
                guard let self, self.pendingNavigation != nil else { return }
                self.finishPendingNavigation(error: nil)
            }
            browserWebView.load(URLRequest(url: url))
        }
        syncToolbarState()
        return [
            "ok": true,
            "current_url": browserWebView.url?.absoluteString ?? url.absoluteString,
            "title": browserWebView.title ?? "",
        ]
    }

    func getCookies(domain: String) async throws -> [String: Any] {
        guard let validDomain = CampusBrowserPolicy.validateDomain(domain) else {
            throw ServiceError.message("域名格式无效")
        }
        let allCookies = await browserWebView.configuration.websiteDataStore.httpCookieStore.allCookies()
        let matched = allCookies
            .filter { CampusBrowserPolicy.cookieMatches(cookieDomain: $0.domain, requestedDomain: validDomain) }
            .sorted { ($0.domain, $0.path, $0.name) < ($1.domain, $1.path, $1.name) }
            .map { cookie -> [String: Any] in
                var entry: [String: Any] = [
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain,
                    "path": cookie.path,
                ]
                if let expires = cookie.expiresDate {
                    entry["expires"] = Int(expires.timeIntervalSince1970)
                } else {
                    entry["expires"] = NSNull()
                }
                return entry
            }
        return ["cookies": matched]
    }

    func evalJS(_ script: String) async -> [String: Any] {
        let trimmed = script.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.utf8.count <= 262_144 else {
            return ["ok": false, "result": NSNull(), "error": "脚本不能为空或超过 256 KB"]
        }
        let expressionWrapper = """
            const __value = await (
            \(trimmed)
            );
            if (__value === undefined) return null;
            return JSON.parse(JSON.stringify(__value));
            """
        do {
            let value = try await browserWebView.callAsyncJavaScript(
                expressionWrapper,
                arguments: [:],
                in: nil,
                contentWorld: .page
            )
            return [
                "ok": true,
                "result": CampusBrowserPolicy.sanitizeJSONValue(value),
                "error": NSNull(),
            ]
        } catch let firstError {
            let nsError = firstError as NSError
            let message = (nsError.userInfo["WKJavaScriptExceptionMessage"] as? String) ?? firstError.localizedDescription
            if message.contains("SyntaxError") {
                do {
                    let fallback = try await browserWebView.callAsyncJavaScript(
                        trimmed,
                        arguments: [:],
                        in: nil,
                        contentWorld: .page
                    )
                    return [
                        "ok": true,
                        "result": CampusBrowserPolicy.sanitizeJSONValue(fallback),
                        "error": NSNull(),
                    ]
                } catch let secondError {
                    let secondMessage = ((secondError as NSError).userInfo["WKJavaScriptExceptionMessage"] as? String)
                        ?? secondError.localizedDescription
                    return ["ok": false, "result": NSNull(), "error": secondMessage]
                }
            }
            return ["ok": false, "result": NSNull(), "error": message]
        }
    }

    func takeScreenshot(format: String = "png") async throws -> [String: Any] {
        let normalized = format.lowercased()
        guard normalized == "png" || normalized == "jpeg" else {
            throw ServiceError.message("仅支持 png 或 jpeg 截图格式")
        }
        if browserWebView.bounds.width < 1 || browserWebView.bounds.height < 1 {
            view.layoutSubtreeIfNeeded()
        }
        let image = try await browserWebView.takeSnapshot(configuration: nil)
        guard let tiff = image.tiffRepresentation,
              let bitmap = NSBitmapImageRep(data: tiff) else {
            throw ServiceError.message("校园浏览器截图失败")
        }
        let fileType: NSBitmapImageRep.FileType = normalized == "jpeg" ? .jpeg : .png
        let properties: [NSBitmapImageRep.PropertyKey: Any] = normalized == "jpeg" ? [.compressionFactor: 0.85] : [:]
        guard let encoded = bitmap.representation(using: fileType, properties: properties) else {
            throw ServiceError.message("校园浏览器截图编码失败")
        }
        return [
            "ok": true,
            "mime_type": normalized == "jpeg" ? "image/jpeg" : "image/png",
            "image_base64": encoded.base64EncodedString(),
        ]
    }

    private func finishPendingNavigation(error: Error?) {
        navigationTimeoutTask?.cancel()
        navigationTimeoutTask = nil
        guard let continuation = pendingNavigation else { return }
        pendingNavigation = nil
        if let error {
            continuation.resume(throwing: error)
        } else {
            continuation.resume(returning: ())
        }
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
        if url.absoluteString == "about:blank" || CampusBrowserPolicy.validateURL(url.absoluteString) != nil {
            decisionHandler(.allow)
            return
        }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        syncToolbarState()
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        syncToolbarState()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        syncToolbarState()
        finishPendingNavigation(error: nil)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        syncToolbarState()
        if (error as NSError).code != NSURLErrorCancelled {
            finishPendingNavigation(error: error)
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        syncToolbarState()
        if (error as NSError).code != NSURLErrorCancelled {
            finishPendingNavigation(error: error)
        }
    }

    // MARK: - WKUIDelegate

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url, CampusBrowserPolicy.validateURL(url.absoluteString) != nil {
            webView.load(URLRequest(url: url))
        }
        return nil
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        guard let window = view.window else { completionHandler(); return }
        let alert = NSAlert()
        alert.messageText = message
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard let window = view.window else { completionHandler(false); return }
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "确认")
        alert.addButton(withTitle: "取消")
        alert.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn) }
    }
}
