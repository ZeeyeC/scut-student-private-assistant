import AppKit

enum WorkspaceDirectoryPicker {
    static func configurePanel(_ panel: NSOpenPanel) {
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.resolvesAliases = true
        panel.prompt = "授权此作业目录"
        panel.message = "请选择具体的作业文件夹（请勿选择整个用户主目录或系统目录）。"
    }

    static func responsePayload(result: NSApplication.ModalResponse, url: URL?) -> [String: Any] {
        guard result == .OK, let path = url?.standardizedFileURL.path, !path.isEmpty else {
            return ["cancelled": true]
        }
        return ["cancelled": false, "path": path]
    }
}

extension AppDelegate {
    func presentWebReference(_ url: URL, title: String = "资料链接") {
        guard ["http", "https"].contains(url.scheme ?? ""), url.host != nil, url.user == nil, url.password == nil else { return }
        showAssistant(page: "日程")
        let data = try! JSONSerialization.data(withJSONObject: ["url": url.absoluteString, "title": title])
        let literal = String(data: data, encoding: .utf8)!
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('campus-web-reference',{detail:\(literal)}));")
    }

    func importReply(_ requestId: String, result: [String: Any] = [:], error: Error? = nil) {
        let body: [String: Any] = ["requestId": requestId, "ok": error == nil, "result": result, "error": error?.localizedDescription ?? ""]
        guard let data = try? JSONSerialization.data(withJSONObject: body), let literal = String(data: data, encoding: .utf8) else { return }
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('campus-native-import-result',{detail:\(literal)}));")
    }

    func chooseWorkspaceDirectory(requestId: String) {
        let picker = NSOpenPanel()
        WorkspaceDirectoryPicker.configurePanel(picker)
        picker.beginSheetModal(for: assistant) { [weak self] result in
            guard let self else { return }
            let payload = WorkspaceDirectoryPicker.responsePayload(result: result, url: picker.url)
            self.importReply(requestId, result: payload)
        }
    }

    func handleImportMessage(_ body: [String: Any]) {
        guard body["channel"] as? String == "school-import-v1",
              let requestId = body["requestId"] as? String, UUID(uuidString: requestId) != nil,
              let command = body["command"] as? String,
              let payload = body["payload"] as? [String: Any] else { return }
        if command == "get-pet-attribution" {
            importReply(requestId, result: PetAttribution.read(resources: Bundle.main.resourceURL))
            return
        }
        if command == "choose-workspace-directory" {
            chooseWorkspaceDirectory(requestId: requestId)
            return
        }
        if command == "show-import-review", let id = payload["importId"] as? String, UUID(uuidString: id) != nil {
            Task {
                do {
                    let literal = String(data: try JSONSerialization.data(withJSONObject: [id]), encoding: .utf8)!
                    guard let result = try await js("const r=await fetch('/api/browser-imports/'+encodeURIComponent(\(literal)[0]));if(!r.ok)throw new Error('导入不可用');return r.json()") as? [String: Any],
                          let data = result["data"] as? [String: Any],
                          data["status"] as? String == "preview_ready" else {
                        throw ServiceError.message("课表尚未回传")
                    }
                    showAssistant(page: "日程")
                    _ = try await webView.evaluateJavaScript("window.dispatchEvent(new Event('campus-start-import'))")
                    importReply(requestId, result: ["opened": true])
                } catch {
                    importReply(requestId, error: error)
                }
            }
            return
        }
        importReply(requestId, error: ServiceError.message("不支持的桌面桥接命令：\(command)"))
    }
}
