import WebKit
import Cocoa
import Darwin

// Native shell: starts the Python engine (server.py), waits until it answers, then shows the UI in a WKWebView.
// Only one copy runs at a time: a second launch hands its links to the running one and quits.
class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    struct Backend {
        let port: Int
        let token: String?
        let parent: Int
    }

    var window: NSWindow!
    var webView: WKWebView!
    var process: Process?
    var ownsEngine = false
    var pythonPath: String?
    var sigSource: DispatchSourceSignal?
    var pendingBridgeURLs: [URL] = []
    var isReady = false
    var engineOutput = ""
    let outputLock = NSLock()

    // Local requests must never go through a system or environment proxy.
    lazy var localSession: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:]
        return URLSession(configuration: cfg)
    }()

    // MARK: - Launch

    func applicationDidFinishLaunching(_ aNotification: Notification) {
        collectLaunchArguments()

        if let existing = findActiveBackend() {
            if guiIsAlive(existing) {
                deliverPending(to: existing)
                exit(0)
            }
            buildWindow()
            ownsEngine = false
            loadWebApp(attempt: 0)
            return
        }

        guard let python = resolvePython3() else {
            showPythonMissing()
            return
        }
        pythonPath = python
        buildWindow()
        startEngine(python: python)
        loadWebApp(attempt: 0)
    }

    func buildWindow() {
        setupMenuBar()

        let rect = NSRect(x: 0, y: 0, width: 1250, height: 740)
        // No .fullSizeContentView: the web UI starts below the title bar, so the traffic-light buttons never overlap it.
        window = NSWindow(
            contentRect: rect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.isReleasedWhenClosed = false          // the window is re-shown from the Dock after it is closed
        window.minSize = NSSize(width: 880, height: 540)
        window.title = "Crimson Download Manager"
        window.center()
        window.setFrameAutosaveName("CrimsonMainWindow")

        let config = WKWebViewConfiguration()
        webView = WKWebView(frame: window.contentView?.bounds ?? rect, configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        window.contentView?.addSubview(webView)

        // The engine sends SIGUSR1 when a browser hands it a download, to bring this window forward.
        signal(SIGUSR1, SIG_IGN)
        let source = DispatchSource.makeSignalSource(signal: SIGUSR1, queue: .main)
        source.setEventHandler { [weak self] in self?.focusMainWindow() }
        source.resume()
        sigSource = source

        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func focusMainWindow() {
        NSApp.unhide(nil)
        if window?.isMiniaturized == true { window.deminiaturize(nil) }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func supportDirectory() -> URL {
        let custom = ProcessInfo.processInfo.environment["CDM_DATA_DIR"] ?? ""
        let dir: URL
        if !custom.isEmpty {
            dir = URL(fileURLWithPath: (custom as NSString).expandingTildeInPath)
        } else {
            let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            dir = base.appendingPathComponent("Crimson Download Manager")
        }
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true,
                                                 attributes: [.posixPermissions: 0o700])
        return dir
    }

    // MARK: - Links from the browser (crimson://download?url=...&referer=...)

    func collectLaunchArguments() {
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--open-url"), i + 1 < args.count, let url = URL(string: args[i + 1]) {
            pendingBridgeURLs.append(url)
        }
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        pendingBridgeURLs.append(contentsOf: urls.filter { $0.scheme == "crimson" })
        if isReady {
            flushPendingBridgeURLs()
            focusMainWindow()
        }
    }

    func bridgeItem(from url: URL) -> [String: Any]? {
        guard url.scheme == "crimson", let comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        guard comps.host == "download" || comps.host == "add" else { return nil }
        let query = comps.queryItems ?? []
        func value(_ names: String...) -> String? {
            for n in names {
                if let v = query.first(where: { $0.name == n })?.value, !v.isEmpty { return v }
            }
            return nil
        }
        guard let target = value("url"), target.lowercased().hasPrefix("http://") || target.lowercased().hasPrefix("https://") else { return nil }
        var item: [String: Any] = ["url": target]
        if let r = value("referer") { item["referer"] = r }
        if let f = value("filename") { item["filenameHint"] = f }
        if let ua = value("ua", "userAgent") { item["userAgent"] = ua }
        return item
    }

    func deliverPending(to backend: Backend) {
        let urls = pendingBridgeURLs
        pendingBridgeURLs = []
        var delivered = false
        for u in urls {
            if let item = bridgeItem(from: u),
               let r = request(backend.port, "/api/bridge", token: backend.token, body: item), r.0 == 200 {
                delivered = true
            }
        }
        if !delivered {
            _ = request(backend.port, "/api/focus", token: backend.token, body: [:])
        }
    }

    func flushPendingBridgeURLs() {
        guard !pendingBridgeURLs.isEmpty, let backend = readBackend() else { return }
        let batch = pendingBridgeURLs
        pendingBridgeURLs = []
        DispatchQueue.global().async { [weak self] in
            guard let self = self else { return }
            for u in batch {
                if let item = self.bridgeItem(from: u) {
                    _ = self.request(backend.port, "/api/bridge", token: backend.token, body: item)
                }
            }
        }
    }

    // MARK: - Finding a running engine

    func request(_ port: Int, _ path: String, token: String? = nil, body: [String: Any]? = nil,
                 timeout: TimeInterval = 2) -> (Int, Data?)? {
        guard let url = URL(string: "http://127.0.0.1:\(port)\(path)") else { return nil }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: timeout)
        if let body = body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        if let token = token { req.setValue(token, forHTTPHeaderField: "X-CDM-Token") }
        let done = DispatchSemaphore(value: 0)
        let box = NSMutableArray()
        localSession.dataTask(with: req) { data, response, error in
            if error == nil, let http = response as? HTTPURLResponse {
                box.add([http.statusCode, data ?? Data()])
            }
            done.signal()
        }.resume()
        _ = done.wait(timeout: .now() + timeout + 0.5)
        guard let first = box.firstObject as? [Any], let code = first[0] as? Int else { return nil }
        return (code, first[1] as? Data)
    }

    func readBackend() -> Backend? {
        let file = supportDirectory().appendingPathComponent("server.json")
        guard let data = try? Data(contentsOf: file),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let port = obj["port"] as? Int else { return nil }
        return Backend(port: port, token: obj["uiToken"] as? String, parent: obj["parent"] as? Int ?? 0)
    }

    func pingBackend(_ port: Int) -> Bool {
        guard let r = request(port, "/api/ping", timeout: 0.8), r.0 == 200, let data = r.1,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
        return obj["app"] as? String == "crimson-download-manager"
    }

    // The engine holds an exclusive lock on server.lock for as long as it runs.
    func engineLockIsHeld() -> Bool {
        let path = supportDirectory().appendingPathComponent("server.lock").path
        let fd = open(path, O_RDONLY)
        if fd < 0 { return false }
        defer { close(fd) }
        if flock(fd, LOCK_EX | LOCK_NB) == 0 {
            flock(fd, LOCK_UN)
            return false
        }
        return errno == EWOULDBLOCK
    }

    func findActiveBackend() -> Backend? {
        if let b = readBackend(), pingBackend(b.port) { return b }
        if engineLockIsHeld() {          // an engine is starting up and has not published its port yet
            let end = Date().addingTimeInterval(1.5)
            while Date() < end {
                if let b = readBackend(), pingBackend(b.port) { return b }
                usleep(150_000)
            }
        }
        return nil
    }

    // True when another copy of this app owns the engine (as opposed to a bare server.py run by hand).
    func guiIsAlive(_ b: Backend) -> Bool {
        let me = Int(ProcessInfo.processInfo.processIdentifier)
        return b.parent > 0 && b.parent != me && kill(pid_t(b.parent), 0) == 0
    }

    // MARK: - Python and the engine

    func isRealPython(_ path: String) -> Bool {
        guard FileManager.default.isExecutableFile(atPath: path) else { return false }
        // Without the command line tools /usr/bin/python3 is a stub that opens an installer dialog.
        if path == "/usr/bin/python3" {
            let fm = FileManager.default
            let hasTools = fm.fileExists(atPath: "/Library/Developer/CommandLineTools/usr/bin/python3")
                || fm.fileExists(atPath: "/Applications/Xcode.app/Contents/Developer/usr/bin/python3")
            if !hasTools { return false }
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = ["-c", "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)"]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        let done = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in done.signal() }
        do { try p.run() } catch { return false }
        if done.wait(timeout: .now() + 3) == .timedOut {
            p.terminate()
            return false
        }
        return p.terminationStatus == 0
    }

    func resolvePython3() -> String? {
        let env = ProcessInfo.processInfo.environment
        if let forced = env["CDM_PYTHON"], !forced.isEmpty {
            return isRealPython(forced) ? forced : nil
        }
        var candidates = [
            "\(Bundle.main.resourcePath ?? ".")/python3/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
        ]
        for dir in (env["PATH"] ?? "").split(separator: ":") {
            candidates.append("\(dir)/python3")
        }
        candidates.append("/usr/bin/python3")
        var seen = Set<String>()
        for path in candidates where seen.insert(path).inserted {
            if isRealPython(path) { return path }
        }
        return nil
    }

    func appendEngineOutput(_ data: Data) {
        outputLock.lock()
        defer { outputLock.unlock() }
        if let text = String(data: data, encoding: .utf8) {
            engineOutput += text
            if engineOutput.count > 8000 { engineOutput = String(engineOutput.suffix(8000)) }
        }
        let log = supportDirectory().appendingPathComponent("engine.log")
        if let handle = try? FileHandle(forWritingTo: log) {
            handle.seekToEndOfFile()
            handle.write(data)
            try? handle.close()
        }
    }

    func startEngine(python: String) {
        let dir = supportDirectory()
        // Forget a port file left behind by a crashed run, so we never connect to a stale address.
        try? FileManager.default.removeItem(at: dir.appendingPathComponent("server.json"))
        let log = dir.appendingPathComponent("engine.log")
        if let size = (try? FileManager.default.attributesOfItem(atPath: log.path))?[.size] as? Int, size > 1_000_000 {
            try? FileManager.default.removeItem(at: log)
        }
        if !FileManager.default.fileExists(atPath: log.path) {
            FileManager.default.createFile(atPath: log.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }

        let task = Process()
        task.executableURL = URL(fileURLWithPath: python)
        let resourcePath = Bundle.main.resourcePath ?? "."
        var childEnv = ProcessInfo.processInfo.environment
        let caBundle = "\(resourcePath)/cacert.pem"
        if FileManager.default.fileExists(atPath: caBundle) {
            childEnv["CDM_CA_BUNDLE"] = caBundle
            if (childEnv["SSL_CERT_FILE"] ?? "").isEmpty {
                childEnv["SSL_CERT_FILE"] = caBundle
            }
        }
        task.environment = childEnv
        task.arguments = [
            "\(resourcePath)/server.py",
            "--web-dir", "\(resourcePath)/web",
            "--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)",
            "--focus-sigusr1"
        ]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            self?.appendEngineOutput(data)
        }
        do {
            try task.run()
            process = task
            ownsEngine = true
        } catch {
            process = nil
            appendEngineOutput(Data("Could not run \(python): \(error.localizedDescription)\n".utf8))
        }
    }

    func loadWebApp(attempt: Int) {
        if let backend = readBackend(), let url = URL(string: "http://127.0.0.1:\(backend.port)/") {
            let request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 2.0)
            localSession.dataTask(with: request) { [weak self] _, response, error in
                if error == nil && (response as? HTTPURLResponse)?.statusCode == 200 {
                    DispatchQueue.main.async {
                        self?.webView.load(URLRequest(url: url))
                        self?.isReady = true
                        self?.flushPendingBridgeURLs()
                    }
                } else {
                    self?.retryLoad(attempt: attempt)
                }
            }.resume()
        } else {
            retryLoad(attempt: attempt)
        }
    }

    func retryLoad(attempt: Int) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            let engineDied = self.ownsEngine && (self.process == nil || self.process?.isRunning == false)
            if (engineDied && attempt > 4) || attempt >= 80 {
                self.showEngineError()
                return
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                self.loadWebApp(attempt: attempt + 1)
            }
        }
    }

    func engineFailureDetail() -> String {
        outputLock.lock()
        let lines = engineOutput.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        outputLock.unlock()
        var detail = lines.last(where: { $0.hasPrefix("CDM_ERROR") })?.replacingOccurrences(of: "CDM_ERROR ", with: "")
            ?? lines.last
            ?? "The engine exited without printing anything."
        if let p = process, !p.isRunning {
            detail += " (exit status \(p.terminationStatus))"
        }
        return detail
    }

    func showEngineError() {
        // Another copy may have finished starting while this one was waiting: join it instead of complaining.
        if let existing = findActiveBackend() {
            if guiIsAlive(existing) {
                deliverPending(to: existing)
                exit(0)
            }
            ownsEngine = false
            loadWebApp(attempt: 0)
            return
        }
        let alert = NSAlert()
        alert.messageText = "The download engine could not start"
        alert.informativeText = engineFailureDetail()
            + "\n\nPython: \(pythonPath ?? "not found")"
            + "\nLog: \(supportDirectory().appendingPathComponent("engine.log").path)"
        alert.addButton(withTitle: "Quit")
        alert.runModal()
        NSApp.terminate(nil)
    }

    func showPythonMissing() {
        let alert = NSAlert()
        alert.messageText = "Python 3 was not found"
        alert.informativeText = "Crimson Download Manager needs Python 3.8 or newer. "
            + "Install the Apple command line tools by running \"xcode-select --install\" in Terminal, "
            + "or install Python from python.org or Homebrew, then open the app again."
        alert.addButton(withTitle: "Quit")
        alert.runModal()
        exit(1)
    }

    // Links that point outside the app open in the default browser instead of replacing the UI.
    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if navigationAction.navigationType == .linkActivated,
           let url = navigationAction.request.url,
           let host = url.host, host != "127.0.0.1" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    // MARK: - Menu

    func setupMenuBar() {
        let mainMenu = NSMenu()
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenuItem.submenu = appMenu

        let aboutItem = NSMenuItem(title: "About Crimson Download Manager", action: #selector(showAboutPanel), keyEquivalent: "")
        aboutItem.target = self
        appMenu.addItem(aboutItem)
        appMenu.addItem(NSMenuItem.separator())
        let settingsItem = NSMenuItem(title: "Settings...", action: #selector(triggerSettings), keyEquivalent: ",")
        settingsItem.target = self
        appMenu.addItem(settingsItem)
        let browserItem = NSMenuItem(title: "Browser Integration...", action: #selector(triggerBrowser), keyEquivalent: "")
        browserItem.target = self
        appMenu.addItem(browserItem)
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(NSMenuItem(title: "Hide Crimson Download Manager", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h"))
        let hideOthers = NSMenuItem(title: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(NSMenuItem(title: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: ""))
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(NSMenuItem(title: "Quit Crimson Download Manager", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))
        let fileMenuItem = NSMenuItem()
        mainMenu.addItem(fileMenuItem)
        let fileMenu = NSMenu(title: "File")
        fileMenuItem.submenu = fileMenu

        let newDlItem = NSMenuItem(title: "New Download...", action: #selector(triggerNewDownload), keyEquivalent: "n")
        newDlItem.target = self
        fileMenu.addItem(newDlItem)
        let batchDlItem = NSMenuItem(title: "Add Batch Downloads...", action: #selector(triggerBatchDownload), keyEquivalent: "b")
        batchDlItem.target = self
        fileMenu.addItem(batchDlItem)
        let queuesItem = NSMenuItem(title: "Queues & Schedule...", action: #selector(triggerQueues), keyEquivalent: "")
        queuesItem.target = self
        fileMenu.addItem(queuesItem)
        fileMenu.addItem(NSMenuItem.separator())
        fileMenu.addItem(NSMenuItem(title: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w"))
        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "Edit")
        editMenuItem.submenu = editMenu
        editMenu.addItem(NSMenuItem(title: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x"))
        editMenu.addItem(NSMenuItem(title: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c"))
        editMenu.addItem(NSMenuItem(title: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v"))
        editMenu.addItem(NSMenuItem(title: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a"))
        editMenu.addItem(NSMenuItem.separator())
        let findItem = NSMenuItem(title: "Find...", action: #selector(triggerFind), keyEquivalent: "f")
        findItem.target = self
        editMenu.addItem(findItem)
        let viewMenuItem = NSMenuItem()
        mainMenu.addItem(viewMenuItem)
        let viewMenu = NSMenu(title: "View")
        viewMenuItem.submenu = viewMenu
        let reloadItem = NSMenuItem(title: "Reload", action: #selector(reloadWebView), keyEquivalent: "r")
        reloadItem.target = self
        viewMenu.addItem(reloadItem)
        viewMenu.addItem(NSMenuItem.separator())
        let fullScreen = NSMenuItem(title: "Toggle Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fullScreen.keyEquivalentModifierMask = [.command, .control]     // Command-F now belongs to Find
        viewMenu.addItem(fullScreen)
        let windowMenuItem = NSMenuItem()
        mainMenu.addItem(windowMenuItem)
        let windowMenu = NSMenu(title: "Window")
        windowMenuItem.submenu = windowMenu
        windowMenu.addItem(NSMenuItem(title: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m"))
        windowMenu.addItem(NSMenuItem(title: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: ""))
        windowMenu.addItem(NSMenuItem.separator())
        let centerItem = NSMenuItem(title: "Center Window", action: #selector(centerWindow), keyEquivalent: "c")
        centerItem.keyEquivalentModifierMask = [.control, .option]
        centerItem.target = self
        windowMenu.addItem(centerItem)
        windowMenu.addItem(NSMenuItem(title: "Bring All to Front", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: ""))
        NSApp.windowsMenu = windowMenu
        let helpMenuItem = NSMenuItem()
        mainMenu.addItem(helpMenuItem)
        let helpMenu = NSMenu(title: "Help")
        helpMenuItem.submenu = helpMenu
        let helpItem = NSMenuItem(title: "Crimson Download Manager Help", action: #selector(triggerHelp), keyEquivalent: "?")
        helpItem.target = self
        helpMenu.addItem(helpItem)

        NSApp.mainMenu = mainMenu
    }

    func runJS(_ script: String) {
        window?.makeKeyAndOrderFront(nil)
        webView?.evaluateJavaScript(script, completionHandler: nil)
    }

    @objc func triggerNewDownload() { runJS("window.cdm && window.cdm.openAdd && window.cdm.openAdd()") }
    @objc func triggerBatchDownload() { runJS("window.cdm && window.cdm.openBatch && window.cdm.openBatch()") }
    @objc func triggerQueues() { runJS("window.cdm && window.cdm.openQueues && window.cdm.openQueues()") }
    @objc func triggerSettings() { runJS("window.cdm && window.cdm.openSettings && window.cdm.openSettings()") }
    @objc func triggerHelp() { runJS("window.cdm && window.cdm.openHelp && window.cdm.openHelp()") }
    @objc func triggerBrowser() { runJS("window.cdm && window.cdm.openBrowser && window.cdm.openBrowser()") }
    @objc func triggerFind() {
        runJS("(function(){var e=document.querySelector('input[aria-label=\"Search downloads\"]'); if(e){e.focus(); e.select();}})()")
    }
    @objc func reloadWebView() { webView?.reload() }
    @objc func centerWindow() { window?.center() }

    @objc func showAboutPanel() {
        let creditsStr = NSMutableAttributedString(
            string: "Copyright © 2026 Arshan Najafi\nhttps://arshan-najafi.com/",
            attributes: [.font: NSFont.systemFont(ofSize: 11), .foregroundColor: NSColor.secondaryLabelColor]
        )
        let resourcePath = Bundle.main.resourcePath ?? "."
        let icon = NSImage(contentsOfFile: "\(resourcePath)/web/app_icon.png")
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "1.2.3"
        var options: [NSApplication.AboutPanelOptionKey: Any] = [
            .applicationName: "Crimson Download Manager",
            .applicationVersion: version,
            .version: version,
            .credits: creditsStr
        ]
        if let appIcon = icon {
            options[.applicationIcon] = appIcon
        }
        NSApp.orderFrontStandardAboutPanel(options: options)
    }

    // MARK: - Lifecycle

    // Keep running when the window is closed: schedules and browser capture keep working. Quit with Command-Q.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            window?.makeKeyAndOrderFront(nil)
        }
        return true
    }

    func applicationWillTerminate(_ aNotification: Notification) {
        // SIGTERM makes the engine pause running downloads and save its state; give it a moment to finish.
        guard ownsEngine else { return }
        process?.terminate()
        let deadline = Date().addingTimeInterval(4.0)
        while let p = process, p.isRunning, Date() < deadline {
            usleep(50_000)
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
