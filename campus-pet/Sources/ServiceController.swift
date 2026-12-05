import AppKit

// Alternative ports are exclusively for the isolated native integration verifier.
let assistantOrigin: URL = {
    let args = CommandLine.arguments
    if args.contains("--external-service"), args.contains("--smoke-test"),
       let index = args.firstIndex(of: "--port"), index + 1 < args.count,
       let port = Int(args[index + 1]), (1024...65535).contains(port), port != 5173 {
        return URL(string: "http://127.0.0.1:\(port)")!
    }
    return URL(string: "http://127.0.0.1:5173")!
}()

struct LaunchOptions {
    static let rememberedDataDirectoryKey = "rememberedDataDirectory"
    static let rememberedProjectModeKey = "rememberedProjectMode"

    var dataDirectory: URL
    var projectMode: Bool
    var externalService: Bool
    var smokeDirectory: URL?
    var rememberDataDirectory = false

    static func parse(args: [String] = CommandLine.arguments, defaults: UserDefaults = .standard) -> LaunchOptions {
        func argument(_ name: String) -> String? {
            guard let index = args.firstIndex(of: name), index + 1 < args.count else { return nil }
            return args[index + 1]
        }
        let marker = Bundle.main.resourceURL?.appendingPathComponent("source-project.txt")
        let source = marker.flatMap { try? String(contentsOf: $0, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines) }
        let explicit = argument("--data-dir")
        let sourceExists = source.map { FileManager.default.fileExists(atPath: $0 + "/backend/app/main.py") } ?? false
        let rememberedPath = defaults.string(forKey: rememberedDataDirectoryKey).flatMap { path in
            FileManager.default.fileExists(atPath: path) ? path : nil
        }
        let externalService = args.contains("--external-service")
        let smokeDirectory = argument("--smoke-test").map { URL(fileURLWithPath: $0) }
        let base: String
        let projectMode: Bool
        if let explicit {
            base = explicit
            projectMode = args.contains("--project")
        } else if let rememberedPath {
            base = rememberedPath
            projectMode = defaults.bool(forKey: rememberedProjectModeKey)
        } else {
            base = sourceExists ? source! : NSHomeDirectory() + "/Library/Application Support/CampusCompanion"
            projectMode = sourceExists
        }
        return LaunchOptions(
            dataDirectory: URL(fileURLWithPath: base).standardizedFileURL,
            projectMode: projectMode,
            externalService: externalService,
            smokeDirectory: smokeDirectory,
            rememberDataDirectory: explicit != nil && args.contains("--remember-data-dir") && !externalService && smokeDirectory == nil
        )
    }

    func persistSelectionIfNeeded(defaults: UserDefaults = .standard) {
        guard rememberDataDirectory, !externalService, smokeDirectory == nil else { return }
        defaults.set(dataDirectory.path, forKey: Self.rememberedDataDirectoryKey)
        defaults.set(projectMode, forKey: Self.rememberedProjectModeKey)
    }
}

enum ServiceError: LocalizedError {
    case message(String)
    var errorDescription: String? { if case .message(let value) = self { return value }; return nil }
}

struct ServiceInspection {
    let state: String
    let handoffToken: String?
    let differentData: Bool
    let oldVersion: Bool
    init(body: [String: Any]) {
        state = body["state"] as? String ?? "foreign"
        let token = body["token"] as? String ?? ""
        handoffToken = state == "conflict" && token.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil ? token : nil
        differentData = body["different_data"] as? Bool ?? false
        oldVersion = body["old_version"] as? Bool ?? false
    }
}

struct ServiceConflict: LocalizedError {
    let inspection: ServiceInspection
    var errorDescription: String? {
        inspection.differentData ? "另一份课间资料正在运行。可以停止旧后台，再打开当前选择的资料。" : "旧版本后台仍在运行。切换后即可使用当前版本的功能。"
    }
}

@MainActor
final class ServiceController {
    let options: LaunchOptions
    private var launcher: Process?
    private let healthTransport = LocalHealthTransport(origin: assistantOrigin)
    private(set) var healthDiagnostics: [HealthDiagnostic] = []
    init(options: LaunchOptions) { self.options = options }

    static func runtimeID(in bundle: URL = Bundle.main.bundleURL) -> String? {
        let file = bundle.appendingPathComponent("Contents/Resources/service/_internal/service-build.json")
        guard let data = try? Data(contentsOf: file),
              let body = try? JSONSerialization.jsonObject(with: data) as? [String:Any],
              let value = body["runtime_id"] as? String,
              value.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil else { return nil }
        return value
    }

    // Small, structured commands from our bundled launcher; never parse private logs.
    private func command(_ arguments: [String]) async throws -> [String:Any] {
        guard let executable = Bundle.main.resourceURL?.appendingPathComponent("service/CampusCompanion"),
              FileManager.default.isExecutableFile(atPath: executable.path) else {
            throw ServiceError.message("缺少助手服务，请重新构建安装包。")
        }
        let child = Process(), output = Pipe()
        child.executableURL = executable
        child.arguments = arguments + ["--no-browser", "--data-dir", options.dataDirectory.path] + (options.projectMode ? ["--project"] : [])
        var environment = ProcessInfo.processInfo.environment
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        child.environment = environment
        child.standardOutput = output; child.standardError = FileHandle.nullDevice
        try child.run()
        let deadline = ProcessInfo.processInfo.systemUptime + 40
        while child.isRunning {
            if ProcessInfo.processInfo.systemUptime > deadline {
                child.terminate()
                throw ServiceError.message("检查后台超时，请稍后重试。")
            }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        let data = output.fileHandleForReading.readDataToEndOfFile()
        guard data.count <= 65536, let reply = try? JSONSerialization.jsonObject(with: data) as? [String:Any] else {
            throw ServiceError.message("未能检查本机后台，请重新连接。")
        }
        guard child.terminationStatus == 0 else {
            throw ServiceError.message(reply["error"] as? String ?? "旧后台未能停止，原资料已保留。")
        }
        return reply
    }

    func inspect() async throws -> ServiceInspection {
        ServiceInspection(body: try await command(["--inspect-service"]))
    }

    func handoff(token: String) async throws {
        _ = try await command(["--handoff-service", token])
    }

    func persistSelectionIfNeeded(defaults: UserDefaults = .standard) {
        options.persistSelectionIfNeeded(defaults: defaults)
    }

    private func probeHealth(timeout: TimeInterval) async -> HealthProbe {
        let result = await healthTransport.fetch(timeout: timeout)
        healthDiagnostics.append(result.diagnostic)
        if healthDiagnostics.count > 64 { healthDiagnostics.removeFirst(healthDiagnostics.count - 64) }
        return result
    }

    // Runs in the trusted WKWebView so the existing selected profile, cookies,
    // Origin and CSRF protections apply exactly as they do in the web settings.
    static let shutdownJavaScript = """
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        try {
          const csrf = await fetch('/api/csrf', {credentials:'same-origin', signal:controller.signal});
          if (!csrf.ok) return {stopping:false, reason:'无法获取会话，请先重新连接助手。'};
          const token = (await csrf.json()).csrf_token;
          const response = await fetch('/api/local/shutdown', {
            method:'POST', credentials:'same-origin', signal:controller.signal,
            headers:{'Content-Type':'application/json', 'X-CSRF-Token':token}, body:'{}'
          });
          const result = await response.json();
          return {stopping:response.ok && result.stopping === true,
            reason:typeof result.detail === 'string' ? result.detail : '无法停止后台，请确认已进入本机资料。'};
        } finally { clearTimeout(timeout); }
        """

    func waitUntilStopped() async throws {
        let deadline = ProcessInfo.processInfo.systemUptime + 10
        var refused = 0
        while ProcessInfo.processInfo.systemUptime < deadline {
            do {
                _ = try await probeHealth(timeout: 1).get()
                refused = 0
            } catch let error as URLError where error.code == .cannotConnectToHost || error.code == .networkConnectionLost {
                refused += 1
                if refused >= 2 { return }
            } catch {
                throw ServiceError.message("无法确认后台是否已停止。请检查连接后重试，或选择仅退出桌宠。")
            }
            try await Task.sleep(nanoseconds: 250_000_000)
        }
        throw ServiceError.message("后台尚未停止，可能仍在结束任务。请稍后重试，或选择仅退出桌宠。")
    }

    func start() async throws {
        if options.externalService { try await verifyHealth(); return }
        let inspection = try await inspect()
        if inspection.handoffToken != nil { throw ServiceConflict(inspection: inspection) }
        if inspection.state == "foreign" {
            throw ServiceError.message("本机端口被其他服务占用。请先关闭冲突服务；课间不会停止其他软件。")
        }
        guard let executable = Bundle.main.resourceURL?.appendingPathComponent("service/CampusCompanion"),
              FileManager.default.isExecutableFile(atPath: executable.path) else {
            throw ServiceError.message("缺少助手服务，请重新运行构建脚本。")
        }
        try FileManager.default.createDirectory(at: options.dataDirectory, withIntermediateDirectories: true)
        let process = Process()
        process.executableURL = executable
        process.arguments = ["--no-browser", "--data-dir", options.dataDirectory.path]
        if options.projectMode { process.arguments!.append("--project") }
        process.currentDirectoryURL = options.dataDirectory
        var env = ProcessInfo.processInfo.environment
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        process.environment = env
        // The backend launcher owns desktop.log / desktop-error.txt. Opening a
        // protected Desktop file synchronously here can block the UI before a
        // macOS file-access prompt can be handled. Native startup needs no log.
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        launcher = process
        try process.run()
        // The existing launcher verifies database identity, serializes startup,
        // and refuses to attach to a service using a different data directory.
        for _ in 0..<650 {
            if !process.isRunning {
                guard process.terminationStatus == 0 else {
                    throw ServiceError.message("服务启动失败。请查看 \(options.dataDirectory.path)/desktop-error.txt。若旧助手仍运行，请先在其设置中停止服务。")
                }
                try await verifyHealth()
                return
            }
            try await Task.sleep(nanoseconds: 200_000_000)
        }
        process.terminate()
        throw ServiceError.message("服务启动超时，请查看 desktop.log 后重试。")
    }

    func verifyHealth() async throws {
        let (data, response) = try await probeHealth(timeout: 3).get()
        guard let body = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw ServiceError.message("本机端口返回了无法识别的服务。")
        }
        try Self.validateHealth(status: response?.statusCode ?? 0, body: body, expectedRuntime: options.externalService ? nil : Self.runtimeID())
    }

    nonisolated static func validateHealth(status: Int, body: [String: Any], expectedRuntime: String? = nil) throws {
        guard status == 200,
              body["application"] as? String == "campus-companion",
              body["mode"] as? String == "local" else {
            throw ServiceError.message("5173 端口不是本机个人助手。请先关闭冲突服务。")
        }
        let required: Set<String> = ["after-class-checkin", "calendar-course-entry", "pet-state", "schedule-reminders", "planning-constraints-once", "timetable-recognition", "timetable-text", "planning-today", "course-changes", "execution-timers-v1", "profiles-v1", "goals-v1", "weekly-review-v1", "planning-core-v1", "b-interaction-v1", "project-completion-v1", "desktop-workspace-v1", "campus-browser-bridge-v1", "timetable-ics-v1"]
        guard let available = body["capabilities"] as? [String], required.isSubset(of: Set(available)) else {
            throw ServiceError.message("检测到旧版后台，缺少新版桌宠功能。请在旧助手设置中停止服务，再点击「重新连接本机服务」。个人资料无需删除。")
        }
        if let expectedRuntime, body["runtime_id"] as? String != expectedRuntime {
            throw ServiceError.message("后台与当前版本不一致，请重新连接并切换到此版本。")
        }
    }
}
