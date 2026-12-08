import Cocoa
import Foundation

final class CompanionAppDelegate: NSObject, NSApplicationDelegate {
    private let bundleId = Bundle.main.bundleIdentifier ?? "top.xunux.prompt-workbench-companion"
    private let workbenchURL = URL(string: "https://workbench.xunux.top/")!
    private let launchAgentLabel = "top.xunux.prompt-workbench-companion"

    private var statusItem: NSStatusItem!
    private var statusMenuItem: NSMenuItem!
    private var dirMenuItem: NSMenuItem!
    private var autostartMenuItem: NSMenuItem!

    private var supervisorProcess: Process?
    private var stdoutPipe: Pipe?
    private var lineBuffer = Data()
    private var isQuitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        if hasOtherRunningInstance() {
            NSApp.terminate(nil)
            return
        }

        setupStatusBar()
        startSupervisor()
    }

    func applicationWillTerminate(_ notification: Notification) {
        isQuitting = true
        stopSupervisor()
    }

    private func hasOtherRunningInstance() -> Bool {
        let running = NSRunningApplication.runningApplications(withBundleIdentifier: bundleId)
        let currentPid = ProcessInfo.processInfo.processIdentifier
        return running.contains { $0.processIdentifier != currentPid }
    }

    private func setupStatusBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        updateStatusIcon(online: false, warning: false)

        let menu = NSMenu()

        statusMenuItem = NSMenuItem(title: "本机代理：正在启动…", action: nil, keyEquivalent: "")
        statusMenuItem.isEnabled = false
        menu.addItem(statusMenuItem)

        dirMenuItem = NSMenuItem(title: "产物目录：读取中…", action: nil, keyEquivalent: "")
        dirMenuItem.isEnabled = false
        menu.addItem(dirMenuItem)

        menu.addItem(NSMenuItem.separator())

        let openWeb = NSMenuItem(title: "打开工作台网页", action: #selector(openWorkbench), keyEquivalent: "o")
        openWeb.target = self
        menu.addItem(openWeb)

        let chooseDir = NSMenuItem(title: "设置产物目录…", action: #selector(chooseArtifactDir), keyEquivalent: "d")
        chooseDir.target = self
        menu.addItem(chooseDir)

        let setupMcp = NSMenuItem(title: "一键配置智能体（阶段 3）", action: #selector(showMcpPlaceholder), keyEquivalent: "")
        setupMcp.target = self
        menu.addItem(setupMcp)

        menu.addItem(NSMenuItem.separator())

        let restartItem = NSMenuItem(title: "重启本机代理", action: #selector(restartSupervisor), keyEquivalent: "r")
        restartItem.target = self
        menu.addItem(restartItem)

        let openLogs = NSMenuItem(title: "打开日志目录", action: #selector(openLogDir), keyEquivalent: "")
        openLogs.target = self
        menu.addItem(openLogs)

        autostartMenuItem = NSMenuItem(title: "开机自动启动", action: #selector(toggleAutostart), keyEquivalent: "")
        autostartMenuItem.target = self
        autostartMenuItem.state = isAutostartEnabled() ? .on : .off
        menu.addItem(autostartMenuItem)

        menu.addItem(NSMenuItem.separator())

        let quitItem = NSMenuItem(title: "退出本机伴侣", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem.menu = menu
    }

    private func updateStatusIcon(online: Bool, warning: Bool) {
        guard let button = statusItem?.button else { return }
        let symbolName: String
        if online && !warning {
            symbolName = "checkmark.circle.fill"
        } else if online && warning {
            symbolName = "exclamationmark.circle.fill"
        } else {
            symbolName = "bolt.horizontal.circle"
        }
        if let img = NSImage(systemSymbolName: symbolName, accessibilityDescription: "提示词工作台伴侣") {
            img.isTemplate = true
            button.image = img
            button.title = ""
        } else {
            button.title = online ? "工作台●" : "工作台○"
        }
        button.toolTip = online ? "提示词工作台本机代理在线" : "提示词工作台本机代理未就绪"
    }

    private func resolvePythonExecutable() -> String {
        let candidates = [
            ProcessInfo.processInfo.environment["PW_COMPANION_PYTHON"] ?? "",
            (NSHomeDirectory() as NSString).appendingPathComponent(".local/bin/python3.13"),
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/usr/bin/python3",
        ]
        for path in candidates where !path.isEmpty && FileManager.default.isExecutableFile(atPath: path) {
            return path
        }
        return "/usr/bin/python3"
    }

    private func resolveSupervisorBinary() -> String? {
        guard let resPath = Bundle.main.resourcePath else { return nil }
        let bin = (resPath as NSString).appendingPathComponent("bin/pw-agent-supervisor")
        return FileManager.default.isExecutableFile(atPath: bin) ? bin : nil
    }

    private func resolveSupervisorScript() -> String? {
        if let resPath = Bundle.main.resourcePath {
            let bundled = (resPath as NSString).appendingPathComponent("supervisor.py")
            if FileManager.default.fileExists(atPath: bundled) {
                return bundled
            }
        }
        if let envScript = ProcessInfo.processInfo.environment["PW_COMPANION_SUPERVISOR"],
           FileManager.default.fileExists(atPath: envScript) {
            return envScript
        }
        return nil
    }

    private func resolveBundledAgentScript() -> String? {
        guard let resPath = Bundle.main.resourcePath else { return nil }
        let path = (resPath as NSString).appendingPathComponent("agent/local-artifact-sync.py")
        return FileManager.default.fileExists(atPath: path) ? path : nil
    }

    private func resolveBundledFfmpegDir() -> String? {
        guard let resPath = Bundle.main.resourcePath else { return nil }
        let dir = (resPath as NSString).appendingPathComponent("bin")
        let ffmpeg = (dir as NSString).appendingPathComponent("ffmpeg")
        return FileManager.default.isExecutableFile(atPath: ffmpeg) ? dir : nil
    }

    private func makeSupervisorProcess(subArgs: [String]) -> Process? {
        let proc = Process()
        if let bin = resolveSupervisorBinary() {
            proc.executableURL = URL(fileURLWithPath: bin)
            proc.arguments = subArgs
            return proc
        }
        if let supScript = resolveSupervisorScript() {
            proc.executableURL = URL(fileURLWithPath: resolvePythonExecutable())
            proc.arguments = [supScript] + subArgs
            return proc
        }
        return nil
    }

    private func startSupervisor() {
        stopSupervisor()
        var args = ["run"]
        if let agent = resolveBundledAgentScript() {
            args.append(contentsOf: ["--agent-script", agent])
        }
        if let ffDir = resolveBundledFfmpegDir() {
            args.append(contentsOf: ["--ffmpeg-dir", ffDir])
        }
        guard let proc = makeSupervisorProcess(subArgs: args) else {
            statusMenuItem.title = "本机代理：缺少内置守护程序"
            updateStatusIcon(online: false, warning: true)
            return
        }

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        stdoutPipe = pipe
        lineBuffer.removeAll()

        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty, let self = self else { return }
            self.handleSupervisorChunk(chunk)
        }

        proc.terminationHandler = { [weak self] p in
            guard let self = self, !self.isQuitting else { return }
            DispatchQueue.main.async {
                self.statusMenuItem.title = "本机代理：守护已停止（退出码 \(p.terminationStatus)）"
                self.updateStatusIcon(online: false, warning: true)
            }
        }

        do {
            try proc.run()
            supervisorProcess = proc
            statusMenuItem.title = "本机代理：正在启动…"
        } catch {
            statusMenuItem.title = "本机代理：启动失败"
            updateStatusIcon(online: false, warning: true)
        }
    }

    private func handleSupervisorChunk(_ chunk: Data) {
        lineBuffer.append(chunk)
        while let range = lineBuffer.range(of: Data([0x0A])) {
            let lineData = lineBuffer.subdata(in: 0..<range.lowerBound)
            lineBuffer.removeSubrange(0...range.lowerBound)
            guard let obj = try? JSONSerialization.jsonObject(with: lineData) as? [String: Any] else {
                continue
            }
            DispatchQueue.main.async { [weak self] in
                self?.applyStatusPayload(obj)
            }
        }
    }

    private func applyStatusPayload(_ payload: [String: Any]) {
        let state = payload["state"] as? String ?? "offline"
        let port = payload["port"] as? Int ?? 18793
        let ffmpeg = payload["ffmpeg"] as? Bool ?? false
        let errorMsg = payload["error"] as? String ?? ""
        if let dir = payload["artifact_dir"] as? String, !dir.isEmpty {
            dirMenuItem.title = "产物目录：\(dir)"
        }

        switch state {
        case "online":
            if ffmpeg {
                statusMenuItem.title = "本机代理在线（\(port)）· ffmpeg 就绪"
                updateStatusIcon(online: true, warning: false)
            } else {
                statusMenuItem.title = "本机代理在线（\(port)）· 缺 ffmpeg"
                updateStatusIcon(online: true, warning: true)
            }
        case "port_conflict":
            statusMenuItem.title = "端口 \(port) 被占用，请检查冲突"
            updateStatusIcon(online: false, warning: true)
        case "restarting":
            statusMenuItem.title = "本机代理正在自动重启…"
            updateStatusIcon(online: false, warning: true)
        default:
            statusMenuItem.title = errorMsg.isEmpty ? "本机代理未启动" : "异常：\(errorMsg)"
            updateStatusIcon(online: false, warning: true)
        }
    }

    private func stopSupervisor() {
        stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        stdoutPipe = nil
        if let proc = supervisorProcess, proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(3.0)
            while proc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
        }
        supervisorProcess = nil
    }

    @objc private func openWorkbench() {
        NSWorkspace.shared.open(workbenchURL)
    }

    @objc private func chooseArtifactDir() {
        let panel = NSOpenPanel()
        panel.title = "选择本机产物保存目录"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false

        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK, let url = panel.url,
           let proc = makeSupervisorProcess(subArgs: ["set-dir", "--new-dir", url.path]) {
            try? proc.run()
            proc.waitUntilExit()
            dirMenuItem.title = "产物目录：\(url.path)"
            restartSupervisor()
        }
    }

    @objc private func showMcpPlaceholder() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "一键配置智能体"
        alert.informativeText = "该功能将在阶段 3 接入，计划支持 Antigravity、Cursor、Codex 自动写入，以及豆包工作、DeepSeek Harness 配置导出。"
        alert.addButton(withTitle: "知道了")
        alert.runModal()
    }

    @objc private func restartSupervisor() {
        startSupervisor()
    }

    @objc private func openLogDir() {
        let logDir = (NSHomeDirectory() as NSString).appendingPathComponent("Library/Logs/PromptWorkbenchCompanion")
        try? FileManager.default.createDirectory(atPath: logDir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(URL(fileURLWithPath: logDir))
    }

    private func launchAgentPlistPath() -> String {
        return (NSHomeDirectory() as NSString)
            .appendingPathComponent("Library/LaunchAgents/\(launchAgentLabel).plist")
    }

    private func isAutostartEnabled() -> Bool {
        return FileManager.default.fileExists(atPath: launchAgentPlistPath())
    }

    @objc private func toggleAutostart() {
        let plistPath = launchAgentPlistPath()
        if isAutostartEnabled() {
            try? FileManager.default.removeItem(atPath: plistPath)
            autostartMenuItem.state = .off
            return
        }

        guard let execPath = Bundle.main.executablePath else { return }
        let plistDir = (plistPath as NSString).deletingLastPathComponent
        try? FileManager.default.createDirectory(atPath: plistDir, withIntermediateDirectories: true)
        let plist: [String: Any] = [
            "Label": launchAgentLabel,
            "ProgramArguments": [execPath],
            "RunAtLoad": true,
            "KeepAlive": false,
        ]
        if let data = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) {
            try? data.write(to: URL(fileURLWithPath: plistPath), options: .atomic)
            autostartMenuItem.state = .on
        }
    }

    @objc private func quitApp() {
        isQuitting = true
        stopSupervisor()
        NSApp.terminate(nil)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = CompanionAppDelegate()
app.delegate = delegate
app.run()
