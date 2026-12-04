import Foundation
import Network

struct BridgeHTTPResponse: Sendable {
    let statusCode: Int
    let reasonPhrase: String
    let body: Data

    static func json(_ object: Any, statusCode: Int = 200, reasonPhrase: String = "OK") -> BridgeHTTPResponse {
        let data = (try? JSONSerialization.data(withJSONObject: object, options: [])) ?? Data("{}".utf8)
        return BridgeHTTPResponse(statusCode: statusCode, reasonPhrase: reasonPhrase, body: data)
    }

    static func error(_ message: String, statusCode: Int = 400, reasonPhrase: String = "Bad Request") -> BridgeHTTPResponse {
        json(["ok": false, "error": message], statusCode: statusCode, reasonPhrase: reasonPhrase)
    }
}

struct BridgeHTTPRequest: Sendable {
    let method: String
    let path: String
    let queryItems: [String: String]
    let headers: [String: String]
    let body: Data
}

private final class OneShotPortContinuation: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<UInt16, Error>?

    init(_ continuation: CheckedContinuation<UInt16, Error>) {
        self.continuation = continuation
    }

    func resume(_ result: Result<UInt16, Error>) {
        lock.lock()
        let pending = continuation
        continuation = nil
        lock.unlock()
        pending?.resume(with: result)
    }
}

/// Loopback-only HTTP/1.1 bridge server powered by macOS Network.framework (0 MB overhead).
final class CampusBrowserBridgeServer: @unchecked Sendable {
    typealias Handler = @MainActor (BridgeHTTPRequest) async -> BridgeHTTPResponse

    static let maxBodyBytes = 512 * 1024
    static let maxHeaderBytes = 32 * 1024

    let token: String
    private let queue = DispatchQueue(label: "cn.campuscompanion.pet.browser-bridge")
    private let handler: Handler
    private var listener: NWListener?
    private(set) var port: UInt16?

    var baseURL: URL? {
        guard let port else { return nil }
        return URL(string: "http://127.0.0.1:\(port)")
    }

    init(token: String = CampusBrowserBridgeServer.generateToken(), handler: @escaping Handler) {
        self.token = token
        self.handler = handler
    }

    static func generateToken() -> String {
        var generator = SystemRandomNumberGenerator()
        var bytes = [UInt8](repeating: 0, count: 32)
        for index in bytes.indices {
            bytes[index] = UInt8.random(in: 0...255, using: &generator)
        }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    static func constantTimeEquals(_ lhs: String, _ rhs: String) -> Bool {
        let left = Array(lhs.utf8)
        let right = Array(rhs.utf8)
        guard left.count == right.count, !left.isEmpty else { return false }
        var diff: UInt8 = 0
        for index in left.indices {
            diff |= left[index] ^ right[index]
        }
        return diff == 0
    }

    func start() async throws -> URL {
        if let existing = baseURL { return existing }
        let parameters = NWParameters.tcp
        parameters.allowLocalEndpointReuse = true
        parameters.acceptLocalOnly = true
        parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        let listener = try NWListener(using: parameters)
        self.listener = listener

        listener.newConnectionHandler = { [weak self] connection in
            self?.handleConnection(connection)
        }

        let boundPort: UInt16 = try await withCheckedThrowingContinuation { continuation in
            let oneShot = OneShotPortContinuation(continuation)
            listener.stateUpdateHandler = { [weak self] state in
                switch state {
                case .ready:
                    if let port = listener.port?.rawValue {
                        self?.port = port
                        oneShot.resume(.success(port))
                    } else {
                        oneShot.resume(.failure(ServiceError.message("无法分配本地桥接端口")))
                    }
                case .failed(let error):
                    oneShot.resume(.failure(error))
                case .cancelled:
                    oneShot.resume(.failure(ServiceError.message("本地桥接服务已取消")))
                default:
                    break
                }
            }
            listener.start(queue: queue)
        }
        return URL(string: "http://127.0.0.1:\(boundPort)")!
    }

    func stop() {
        listener?.cancel()
        listener = nil
        port = nil
    }

    private func handleConnection(_ connection: NWConnection) {
        connection.start(queue: queue)
        readLoop(connection: connection, buffer: Data())
    }

    private func readLoop(connection: NWConnection, buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] chunk, _, isComplete, error in
            guard let self else { connection.cancel(); return }
            if error != nil {
                connection.cancel()
                return
            }
            var accumulated = buffer
            if let chunk { accumulated.append(chunk) }

            let headerDelimiter = Data("\r\n\r\n".utf8)
            if let delimiterRange = accumulated.range(of: headerDelimiter) {
                let headerData = accumulated[..<delimiterRange.lowerBound]
                if headerData.count > Self.maxHeaderBytes {
                    self.send(.error("请求头过大", statusCode: 431, reasonPhrase: "Request Header Fields Too Large"), over: connection)
                    return
                }
                guard let headerText = String(data: headerData, encoding: .utf8) else {
                    self.send(.error("请求头编码无效", statusCode: 400), over: connection)
                    return
                }
                let lines = headerText.components(separatedBy: "\r\n")
                guard let requestLine = lines.first else {
                    self.send(.error("请求格式无效", statusCode: 400), over: connection)
                    return
                }
                let parts = requestLine.split(separator: " ", maxSplits: 2)
                guard parts.count >= 2 else {
                    self.send(.error("请求行格式无效", statusCode: 400), over: connection)
                    return
                }
                let method = String(parts[0]).uppercased()
                let rawTarget = String(parts[1])

                var headers: [String: String] = [:]
                for line in lines.dropFirst() {
                    guard let colon = line.firstIndex(of: ":") else { continue }
                    let key = line[..<colon].trimmingCharacters(in: .whitespaces).lowercased()
                    let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
                    headers[key] = value
                }

                let contentLength = Int(headers["content-length"] ?? "0") ?? -1
                if contentLength < 0 || contentLength > Self.maxBodyBytes {
                    self.send(.error("请求体长度无效或超出限制", statusCode: 413, reasonPhrase: "Payload Too Large"), over: connection)
                    return
                }
                let bodyStart = delimiterRange.upperBound
                let availableBody = accumulated.count - bodyStart
                if availableBody < contentLength {
                    if isComplete {
                        self.send(.error("请求体不完整", statusCode: 400), over: connection)
                    } else {
                        self.readLoop(connection: connection, buffer: accumulated)
                    }
                    return
                }

                let bodyData = accumulated.subdata(in: bodyStart..<(bodyStart + contentLength))
                self.dispatchRequest(method: method, rawTarget: rawTarget, headers: headers, body: bodyData, connection: connection)
                return
            }

            if accumulated.count > Self.maxHeaderBytes {
                self.send(.error("请求头过大", statusCode: 431, reasonPhrase: "Request Header Fields Too Large"), over: connection)
                return
            }
            if isComplete {
                connection.cancel()
            } else {
                self.readLoop(connection: connection, buffer: accumulated)
            }
        }
    }

    private func dispatchRequest(
        method: String,
        rawTarget: String,
        headers: [String: String],
        body: Data,
        connection: NWConnection
    ) {
        let suppliedToken: String
        if let headerToken = headers["x-campus-bridge-token"] {
            suppliedToken = headerToken
        } else if let auth = headers["authorization"], auth.lowercased().hasPrefix("bearer ") {
            suppliedToken = String(auth.dropFirst(7)).trimmingCharacters(in: .whitespaces)
        } else {
            suppliedToken = ""
        }
        guard Self.constantTimeEquals(suppliedToken, token) else {
            send(.error("未授权的桥接请求", statusCode: 401, reasonPhrase: "Unauthorized"), over: connection)
            return
        }

        guard let components = URLComponents(string: "http://127.0.0.1" + rawTarget) else {
            send(.error("请求路径无效", statusCode: 400), over: connection)
            return
        }
        var query: [String: String] = [:]
        for item in components.queryItems ?? [] {
            query[item.name] = item.value ?? ""
        }
        let request = BridgeHTTPRequest(
            method: method,
            path: components.path,
            queryItems: query,
            headers: headers,
            body: body
        )
        Task {
            let response = await self.handler(request)
            self.queue.async {
                self.send(response, over: connection)
            }
        }
    }

    private func send(_ response: BridgeHTTPResponse, over connection: NWConnection) {
        let header = "HTTP/1.1 \(response.statusCode) \(response.reasonPhrase)\r\n"
            + "Content-Type: application/json; charset=utf-8\r\n"
            + "Content-Length: \(response.body.count)\r\n"
            + "Cache-Control: no-store\r\n"
            + "Connection: close\r\n\r\n"
        var packet = Data(header.utf8)
        packet.append(response.body)
        connection.send(content: packet, completion: .contentProcessed { _ in
            connection.cancel()
        })
    }
}
