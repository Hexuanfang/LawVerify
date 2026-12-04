import AppKit
import WebKit

@main
final class WKWebViewHost: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKScriptMessageHandler, WKDownloadDelegate {
    let origin = URL(string: "http://127.0.0.1:38087/")!
    let app = NSApplication.shared
    let output = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
    let backendPID = Int(CommandLine.arguments[2])!
    let hostPID = Int(ProcessInfo.processInfo.processIdentifier)
    var window: NSWindow!
    var view: WKWebView!
    var downloads = 0
    var finished = false

    static func main() {
        let host = WKWebViewHost()
        host.app.delegate = host
        host.app.setActivationPolicy(.regular)
        host.app.run()
        exit(host.finished ? 0 : 1)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController.add(self, name: "probe")
        config.userContentController.addUserScript(WKUserScript(source: """
            window.__qaHost = {
              addEventListener(_name, callback) {
                window.__qaReceive = data => callback({data});
              },
              postMessage(data) {
                window.webkit.messageHandlers.probe.postMessage(data);
              }
            };
            """, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        view = WKWebView(frame: NSRect(x: 0, y: 0, width: 1440, height: 900), configuration: config)
        view.navigationDelegate = self
        window = NSWindow(contentRect: view.frame, styleMask: [.titled, .closable, .resizable],
                          backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.title = "LawVerify WKWebView QA"
        window.contentView = view
        window.makeKeyAndOrderFront(nil)
        app.activate(ignoringOtherApps: true)
        try? ProcessInfo.processInfo.operatingSystemVersionString.write(
            to: output.appendingPathComponent("runtime.txt"), atomically: true, encoding: .utf8)
        startSampling()
        view.load(URLRequest(url: origin))
        DispatchQueue.main.asyncAfter(deadline: .now() + 195) { [weak self] in self?.app.stop(nil) }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame,
              message.frameInfo.securityOrigin.host == "127.0.0.1",
              message.frameInfo.securityOrigin.port == 38087,
              let data = message.body as? [String: Any],
              let id = data["id"] as? Int, let method = data["method"] as? String else { return }
        let params = data["params"] as? [String: Any] ?? [:]
        switch method {
        case "done":
            finished = true
            app.terminate(nil)
        case "capture":
            let name = URL(fileURLWithPath: data["params"] as? String ?? "layout").lastPathComponent
            view.takeSnapshot(with: nil) { [weak self] image, error in
                guard let self else { return }
                if let tiff = image?.tiffRepresentation,
                   let bitmap = NSBitmapImageRep(data: tiff),
                   let png = bitmap.representation(using: .png, properties: [:]) {
                    try? png.write(to: self.output.appendingPathComponent(name + ".png"))
                    self.reply(id)
                } else {
                    self.reply(id, error?.localizedDescription ?? "Snapshot unavailable")
                }
            }
        case "Input.dispatchMouseEvent":
            guard let x = params["x"] as? Double, let y = params["y"] as? Double else {
                reply(id, "Missing mouse coordinates"); return
            }
            let type: NSEvent.EventType = (params["type"] as? String == "mousePressed") ? .leftMouseDown : .leftMouseUp
            let point = view.convert(NSPoint(x: x, y: view.isFlipped ? y : view.bounds.height - y), to: nil)
            guard let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                context: nil, eventNumber: id, clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0) else {
                reply(id, "Cannot create input event"); return
            }
            window.sendEvent(event)
            reply(id)
        case "Input.imeSetComposition", "Input.insertText":
            guard let input = window.firstResponder as? NSTextInputClient,
                  let value = params["text"] as? String else {
                reply(id, "WKWebView first responder has no NSTextInputClient"); return
            }
            let selection = NSRange(location: (value as NSString).length, length: 0)
            let currentSelection = NSRange(location: NSNotFound, length: 0)
            if method == "Input.imeSetComposition" {
                input.setMarkedText(value, selectedRange: selection, replacementRange: currentSelection)
            } else {
                input.insertText(value, replacementRange: currentSelection)
            }
            reply(id)
        default:
            reply(id, "Unsupported bridge method")
        }
    }

    func reply(_ id: Int, _ error: String? = nil) {
        let result: [String: Any] = ["id": id, "ok": error == nil, "error": error ?? ""]
        guard let data = try? JSONSerialization.data(withJSONObject: result),
              let json = String(data: data, encoding: .utf8) else { return }
        view.evaluateJavaScript("window.__qaReceive(\(json))")
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        decisionHandler(action.shouldPerformDownload ? .download : .allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        downloads += 1
        completionHandler(output.appendingPathComponent("export-\(downloads).docx"))
    }

    struct Entry {
        let pid: Int
        let parent: Int
        let resident: Int
        let name: String
    }

    static func processes() -> [Entry] {
        let ps = Process()
        let pipe = Pipe()
        ps.executableURL = URL(fileURLWithPath: "/bin/ps")
        ps.arguments = ["-axo", "pid=,ppid=,rss=,comm="]
        ps.standardOutput = pipe
        guard (try? ps.run()) != nil else { return [] }
        let bytes = pipe.fileHandleForReading.readDataToEndOfFile()
        ps.waitUntilExit()
        guard let text = String(data: bytes, encoding: .utf8) else { return [] }
        return text.split(separator: "\n").compactMap { line in
            let fields = line.split(maxSplits: 3, whereSeparator: \.isWhitespace)
            guard fields.count == 4, let pid = Int(fields[0]), let parent = Int(fields[1]),
                  let rss = Int(fields[2]) else { return nil }
            return Entry(pid: pid, parent: parent, resident: rss * 1024, name: String(fields[3]))
        }
    }

    var sampler: DispatchSourceTimer?

    func startSampling() {
        let names = Self.processes().filter { $0.name.contains("com.apple.WebKit.") }
        let existingWebKit = Set(names.map(\.pid))
        let file = output.appendingPathComponent("memory.jsonl")
        FileManager.default.createFile(atPath: file.path, contents: nil)
        guard let fileHandle = try? FileHandle(forWritingTo: file) else { return }
        let timer = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "probe.memory"))
        timer.schedule(deadline: .now(), repeating: .milliseconds(200))
        let root = hostPID
        let backend = backendPID
        timer.setEventHandler {
            let rows = Self.processes()
            var ids: Set<Int> = [root, backend]
            for row in rows where row.name.contains("com.apple.WebKit.") && !existingWebKit.contains(row.pid) {
                ids.insert(row.pid)
            }
            for _ in 0..<4 {
                for row in rows where ids.contains(row.parent) && row.name != "/bin/ps" { ids.insert(row.pid) }
            }
            let group = rows.filter { ids.contains($0.pid) }
            let date = ISO8601DateFormatter()
            date.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            let record: [String: Any] = ["at": date.string(from: Date()),
                "total": group.reduce(0) { $0 + $1.resident },
                "processes": group.map { ["id": $0.pid, "name": $0.name, "rss": $0.resident] }]
            if let json = try? JSONSerialization.data(withJSONObject: record) {
                fileHandle.write(json)
                fileHandle.write(Data([10]))
            }
        }
        timer.resume()
        sampler = timer
    }
}
