import AppKit
import Foundation
import WebKit

@MainActor
private func awaitAsync<T>(_ operation: @escaping @MainActor () async throws -> T) -> T {
    var result: Result<T, Error>?
    Task { @MainActor in
        do {
            result = .success(try await operation())
        } catch {
            result = .failure(error)
        }
    }
    let deadline = Date(timeIntervalSinceNow: 15)
    while result == nil && Date() < deadline {
        RunLoop.current.run(mode: .default, before: Date(timeIntervalSinceNow: 0.01))
    }
    guard let final = result else {
        preconditionFailure("Async native test timed out")
    }
    switch final {
    case .success(let value): return value
    case .failure(let error): preconditionFailure("Async native test failed: \(error)")
    }
}

private func httpRequest(
    url: URL,
    method: String = "GET",
    token: String? = nil,
    jsonBody: [String: Any]? = nil
) async throws -> (Int, [String: Any]) {
    let config = URLSessionConfiguration.ephemeral
    config.connectionProxyDictionary = [:]
    config.httpCookieStorage = nil
    let session = URLSession(configuration: config)
    defer { session.invalidateAndCancel() }
    var request = URLRequest(url: url)
    request.httpMethod = method
    request.timeoutInterval = 10
    if let token {
        request.setValue(token, forHTTPHeaderField: "X-Campus-Bridge-Token")
    }
    if let jsonBody {
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: jsonBody, options: [])
    }
    let (data, response) = try await session.data(for: request)
    let status = (response as? HTTPURLResponse)?.statusCode ?? 0
    let body = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
    return (status, body)
}

@MainActor
func runCampusBrowserTests() {
    // 1. URL & domain validation guardrails
    precondition(CampusBrowserPolicy.validateURL("https://jw.scut.edu.cn/home") != nil)
    precondition(CampusBrowserPolicy.validateURL("http://127.0.0.1:5189/test") != nil)
    precondition(CampusBrowserPolicy.validateURL("file:///etc/passwd") == nil, "file:// must be rejected")
    precondition(CampusBrowserPolicy.validateURL("javascript:alert(1)") == nil, "javascript: must be rejected")
    precondition(CampusBrowserPolicy.validateURL("https://user:pass@scut.edu.cn") == nil, "Embedded credentials must be rejected")
    precondition(CampusBrowserPolicy.normalizeAddressInput("jw.scut.edu.cn")?.absoluteString == "https://jw.scut.edu.cn")
    precondition(CampusBrowserPolicy.normalizeAddressInput("javascript:alert(1)") == nil)

    precondition(CampusBrowserPolicy.cookieMatches(cookieDomain: "scut.edu.cn", requestedDomain: "scut.edu.cn"))
    precondition(CampusBrowserPolicy.cookieMatches(cookieDomain: ".scut.edu.cn", requestedDomain: "scut.edu.cn"))
    precondition(CampusBrowserPolicy.cookieMatches(cookieDomain: "jw.scut.edu.cn", requestedDomain: "scut.edu.cn"))
    precondition(CampusBrowserPolicy.cookieMatches(cookieDomain: ".scut.edu.cn", requestedDomain: "jw.scut.edu.cn"))
    precondition(!CampusBrowserPolicy.cookieMatches(cookieDomain: "evilscut.edu.cn", requestedDomain: "scut.edu.cn"), "Suffix spoofing must not match")
    precondition(!CampusBrowserPolicy.cookieMatches(cookieDomain: "example.com", requestedDomain: "scut.edu.cn"))

    // 2. Independent persistent WKWebsiteDataStore cookie isolation vs main WKWebView #1
    let tempStoreID = UUID()
    let leftConfig = WKWebViewConfiguration()
    leftConfig.websiteDataStore = .nonPersistent()
    let leftWebView = WKWebView(frame: NSRect(x: 0, y: 0, width: 800, height: 600), configuration: leftConfig)

    let split = WorkspaceSplitViewController(
        mainWebView: leftWebView,
        isolatedBrowserStore: false,
        browserStoreIdentifier: tempStoreID
    )
    let testWindow = NSWindow(
        contentRect: NSRect(x: 0, y: 0, width: 1200, height: 760),
        styleMask: [.titled, .closable, .resizable, .fullSizeContentView],
        backing: .buffered,
        defer: false
    )
    testWindow.contentView = split.view
    split.view.layoutSubtreeIfNeeded()

    let pane = split.browserPaneController
    precondition(
        pane.browserWebView.configuration.websiteDataStore !== leftWebView.configuration.websiteDataStore,
        "Campus browser WKWebView #2 must use an isolated WKWebsiteDataStore separate from WKWebView #1"
    )

    defer {
        if #available(macOS 14.0, *) {
            awaitAsync {
                try? await WKWebsiteDataStore.remove(forIdentifier: tempStoreID)
            }
        }
    }

    awaitAsync {
        let expectedExpiry = Int(Date().timeIntervalSince1970) + 3600
        let ssoCookie = HTTPCookie(properties: [
            .domain: ".scut.edu.cn",
            .path: "/",
            .name: "CASTGC",
            .value: "TGT-test-session-123",
            .expires: Date(timeIntervalSince1970: TimeInterval(expectedExpiry)),
            .secure: true,
        ])!
        let decoyCookie = HTTPCookie(properties: [
            .domain: "evilscut.edu.cn",
            .path: "/",
            .name: "DECOY",
            .value: "should-not-match",
        ])!
        let mainCookie = HTTPCookie(properties: [
            .domain: "127.0.0.1",
            .path: "/",
            .name: "campus_session",
            .value: "main-ui-only",
        ])!

        await pane.browserWebView.configuration.websiteDataStore.httpCookieStore.setCookie(ssoCookie)
        await pane.browserWebView.configuration.websiteDataStore.httpCookieStore.setCookie(decoyCookie)
        await leftWebView.configuration.websiteDataStore.httpCookieStore.setCookie(mainCookie)

        let rightResult = try await pane.getCookies(domain: "scut.edu.cn")
        let cookies = rightResult["cookies"] as? [[String: Any]] ?? []
        precondition(cookies.count == 1, "Expected exactly 1 matching SCUT cookie, got \(cookies.count)")
        precondition(cookies[0]["name"] as? String == "CASTGC")
        precondition(cookies[0]["value"] as? String == "TGT-test-session-123")
        precondition(cookies[0]["domain"] as? String == ".scut.edu.cn")
        precondition(cookies[0]["path"] as? String == "/")
        let actualExpiry = cookies[0]["expires"] as? Int ?? 0
        precondition(abs(actualExpiry - expectedExpiry) <= 5, "Expected expiry near \(expectedExpiry), got \(actualExpiry)")

        let leftCookies = await leftWebView.configuration.websiteDataStore.httpCookieStore.allCookies()
        precondition(!leftCookies.contains(where: { $0.name == "CASTGC" }), "Right browser SSO cookie must not leak into left main WKWebView #1")

        let rightLocal = try await pane.getCookies(domain: "127.0.0.1")
        let rightLocalCookies = rightLocal["cookies"] as? [[String: Any]] ?? []
        precondition(rightLocalCookies.isEmpty, "Left main WKWebView #1 cookie must not appear in right browser store")
    }

    // 3. Local Bridge Server HTTP contract (auth + 4 Section 7.3 endpoints)
    let app = AppDelegate()
    app.makeAssistant()
    app.splitController = split
    app.assistant.contentView = split.view

    let server = CampusBrowserBridgeServer { request in
        await app.handleBrowserBridgeRequest(request)
    }

    awaitAsync {
        let baseURL = try await server.start()
        defer { server.stop() }

        // Unauthorized request must be rejected with 401
        let (unauthStatus, _) = try await httpRequest(
            url: baseURL.appendingPathComponent("bridge/browser/cookies"),
            token: "wrong-token"
        )
        precondition(unauthStatus == 401, "Missing/invalid bridge token must return 401, got \(unauthStatus)")

        // GET /bridge/browser/cookies?domain=scut.edu.cn
        var cookiesComponents = URLComponents(url: baseURL.appendingPathComponent("bridge/browser/cookies"), resolvingAgainstBaseURL: false)!
        cookiesComponents.queryItems = [URLQueryItem(name: "domain", value: "scut.edu.cn")]
        let (cookieStatus, cookieBody) = try await httpRequest(url: cookiesComponents.url!, token: server.token)
        precondition(cookieStatus == 200, "cookies endpoint must return 200")
        let returnedCookies = cookieBody["cookies"] as? [[String: Any]] ?? []
        precondition(returnedCookies.count == 1 && returnedCookies[0]["name"] as? String == "CASTGC")

        // POST /bridge/browser/open rejects unsafe scheme
        let (badOpenStatus, _) = try await httpRequest(
            url: baseURL.appendingPathComponent("bridge/browser/open"),
            method: "POST",
            token: server.token,
            jsonBody: ["url": "javascript:alert(1)"]
        )
        precondition(badOpenStatus == 400, "Unsafe URL scheme must return 400")

        // Screenshot while collapsed must return 409
        let (collapsedShotStatus, _) = try await httpRequest(
            url: baseURL.appendingPathComponent("bridge/browser/screenshot"),
            token: server.token
        )
        precondition(collapsedShotStatus == 409, "Screenshot while collapsed must return 409")

        // Expand browser, load controlled HTML directly into right pane, then test eval_js + screenshot
        split.setBrowserOpen(true, animated: false)
        pane.browserWebView.loadHTMLString("<!doctype html><html><head><title>SCUT Test</title></head><body style='background:#f0f4ff'><h1>Campus Bridge</h1></body></html>", baseURL: nil)
        for _ in 0..<60 {
            let check = await pane.evalJS("document.title")
            if check["result"] as? String == "SCUT Test" { break }
            try await Task.sleep(nanoseconds: 50_000_000)
        }

        // POST /bridge/browser/eval_js (success)
        let (evalStatus, evalBody) = try await httpRequest(
            url: baseURL.appendingPathComponent("bridge/browser/eval_js"),
            method: "POST",
            token: server.token,
            jsonBody: ["script": "(() => ({ title: document.title, heading: document.querySelector('h1')?.textContent }))()"]
        )
        precondition(evalStatus == 200, "eval_js must return 200")
        precondition(evalBody["ok"] as? Bool == true)
        precondition(evalBody["error"] is NSNull)
        let evalResult = evalBody["result"] as? [String: Any]
        precondition(evalResult?["title"] as? String == "SCUT Test")
        precondition(evalResult?["heading"] as? String == "Campus Bridge")

        // POST /bridge/browser/eval_js (JS runtime error returns structured error)
        let (errEvalStatus, errEvalBody) = try await httpRequest(
            url: baseURL.appendingPathComponent("bridge/browser/eval_js"),
            method: "POST",
            token: server.token,
            jsonBody: ["script": "(() => { throw new Error('boom'); })()"]
        )
        precondition(errEvalStatus == 200)
        precondition(errEvalBody["ok"] as? Bool == false)
        precondition((errEvalBody["error"] as? String)?.contains("boom") == true)

        // GET /bridge/browser/screenshot
        let (shotStatus, shotBody) = try await httpRequest(
            url: baseURL.appendingPathComponent("bridge/browser/screenshot"),
            token: server.token
        )
        precondition(shotStatus == 200, "screenshot must return 200 when expanded")
        precondition(shotBody["ok"] as? Bool == true)
        precondition(shotBody["mime_type"] as? String == "image/png")
        let base64 = shotBody["image_base64"] as? String ?? ""
        let pngData = Data(base64Encoded: base64)
        precondition(pngData != nil && pngData!.count > 100 && pngData!.starts(with: [0x89, 0x50, 0x4E, 0x47]), "Screenshot must be valid PNG data")
    }
}
