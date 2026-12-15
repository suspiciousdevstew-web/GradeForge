// GradeForge - local paper marking assistant.
// Copyright (C) 2026 Kairui Su (苏恺瑞)
// SPDX-License-Identifier: GPL-3.0-or-later

import Cocoa
import Foundation
import WebKit
import Darwin
import Security

final class GradeForgeAppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKDownloadDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var backend: Process?
    private var host = "127.0.0.1"
    private var port = 38931
    private var pageZoom: CGFloat = 1.0
    private var pendingDownloadURLs: [ObjectIdentifier: URL] = [:]
    private let vaultSessionToken: String = GradeForgeAppDelegate.generateSessionSeal()

    private static func generateSessionSeal() -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        let status = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        if status != errSecSuccess {
            for idx in 0..<bytes.count {
                bytes[idx] = UInt8.random(in: 0...255)
            }
        }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        setupMenuBar()
        buildWindow()
        let isZh = (Locale.preferredLanguages.first ?? "").lowercased().hasPrefix("zh")
        showLoading(isZh ? "正在启动本地阅卷引擎…" : "Starting local engine...")
        startBackend()
        loadWhenReady(attempt: 0)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        backend?.terminate()
        backend = nil
    }

    private func setupMenuBar() {
        let mainMenu = NSMenu()
        NSApp.mainMenu = mainMenu

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu(title: "GradeForge")
        appMenuItem.submenu = appMenu
        addMenuItem(appMenu, title: "About GradeForge", action: #selector(showAboutPanel), key: "")
        addMenuItem(appMenu, title: "Check for Updates...", action: #selector(checkUpdatesFromMenu), key: "")
        appMenu.addItem(NSMenuItem.separator())
        addMenuItem(appMenu, title: "Settings...", action: #selector(openAppSettings), key: ",")
        addMenuItem(appMenu, title: "API & Engine...", action: #selector(showApiTab), key: ",", modifiers: [.command, .shift])
        appMenu.addItem(NSMenuItem.separator())
        let servicesItem = NSMenuItem(title: "Services", action: nil, keyEquivalent: "")
        let servicesMenu = NSMenu(title: "Services")
        servicesItem.submenu = servicesMenu
        appMenu.addItem(servicesItem)
        NSApp.servicesMenu = servicesMenu
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(NSMenuItem(title: "Hide GradeForge", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h"))
        let hideOthers = NSMenuItem(title: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(NSMenuItem(title: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: ""))
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(NSMenuItem(title: "Quit GradeForge", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))

        let fileMenu = addTopLevelMenu(mainMenu, title: "File")
        addMenuItem(fileMenu, title: "New Marking Session", action: #selector(newMarkingSession), key: "n")
        #if !SHAREABLE_BUILD
        addMenuItem(fileMenu, title: "Open in Browser", action: #selector(openInBrowser), key: "l")
        #endif
        addMenuItem(fileMenu, title: "Open Data Folder", action: #selector(openDataFolder), key: "")
        fileMenu.addItem(NSMenuItem.separator())
        addMenuItem(fileMenu, title: "Export PDF Report", action: #selector(exportPdfReport), key: "E", modifiers: [.command, .shift])
        addMenuItem(fileMenu, title: "Export Word Report", action: #selector(exportReport), key: "e")
        addMenuItem(fileMenu, title: "Print", action: #selector(printCurrentPage), key: "p")

        let editMenu = addTopLevelMenu(mainMenu, title: "Edit")
        addResponderMenuItem(editMenu, title: "Undo", action: Selector(("undo:")), key: "z")
        addResponderMenuItem(editMenu, title: "Redo", action: Selector(("redo:")), key: "Z", modifiers: [.command, .shift])
        editMenu.addItem(NSMenuItem.separator())
        addResponderMenuItem(editMenu, title: "Cut", action: #selector(NSText.cut(_:)), key: "x")
        addResponderMenuItem(editMenu, title: "Copy", action: #selector(NSText.copy(_:)), key: "c")
        addResponderMenuItem(editMenu, title: "Paste", action: #selector(NSText.paste(_:)), key: "v")
        addResponderMenuItem(editMenu, title: "Select All", action: #selector(NSText.selectAll(_:)), key: "a")

        let viewMenu = addTopLevelMenu(mainMenu, title: "View")
        addMenuItem(viewMenu, title: "Reload", action: #selector(reloadWebView), key: "r")
        addMenuItem(viewMenu, title: "Toggle Dark Mode", action: #selector(toggleDarkMode), key: "D", modifiers: [.command, .shift])
        addMenuItem(viewMenu, title: "Toggle Language (EN / 中文)", action: #selector(toggleLanguage), key: "L", modifiers: [.command, .shift])
        addMenuItem(viewMenu, title: "Actual Size", action: #selector(actualSize), key: "0")
        addMenuItem(viewMenu, title: "Zoom In", action: #selector(zoomIn), key: "+")
        addMenuItem(viewMenu, title: "Zoom Out", action: #selector(zoomOut), key: "-")
        viewMenu.addItem(NSMenuItem.separator())
        addMenuItem(viewMenu, title: "Workbench", action: #selector(showMarkTab), key: "1")
        addMenuItem(viewMenu, title: "Batch Marking", action: #selector(showBatchTab), key: "2")
        addMenuItem(viewMenu, title: "History", action: #selector(showHistoryTab), key: "3")
        addMenuItem(viewMenu, title: "API & Engine", action: #selector(showApiTab), key: "4")
        addMenuItem(viewMenu, title: "Rules", action: #selector(showHeuristicsTab), key: "5")
        addMenuItem(viewMenu, title: "System & Logs", action: #selector(showLogsTab), key: "6")

        let toolsMenu = addTopLevelMenu(mainMenu, title: "Tools")
        addMenuItem(toolsMenu, title: "Start Marking", action: #selector(startMarkingFromMenu), key: "\r", modifiers: [.command])
        toolsMenu.addItem(NSMenuItem.separator())
        addMenuItem(toolsMenu, title: "Restart Local Backend", action: #selector(restartBackend), key: "")

        let windowMenu = addTopLevelMenu(mainMenu, title: "Window")
        windowMenu.addItem(NSMenuItem(title: "Minimize", action: #selector(NSWindow.miniaturize(_:)), keyEquivalent: "m"))
        windowMenu.addItem(NSMenuItem(title: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: ""))
        windowMenu.addItem(NSMenuItem.separator())
        windowMenu.addItem(NSMenuItem(title: "Bring All to Front", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: ""))
        NSApp.windowsMenu = windowMenu

        let helpMenu = addTopLevelMenu(mainMenu, title: "Help")
        addMenuItem(helpMenu, title: "Welcome & API Setup Guide...", action: #selector(openWelcomeGuide), key: "")
        #if !SHAREABLE_BUILD
        addMenuItem(helpMenu, title: "GradeForge Documentation", action: #selector(openReadme), key: "?")
        #endif
        addMenuItem(helpMenu, title: "Open GPL-3.0 License", action: #selector(openLicense), key: "")
        NSApp.helpMenu = helpMenu
    }

    @discardableResult
    private func addTopLevelMenu(_ mainMenu: NSMenu, title: String) -> NSMenu {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let menu = NSMenu(title: title)
        item.submenu = menu
        mainMenu.addItem(item)
        return menu
    }

    @discardableResult
    private func addMenuItem(
        _ menu: NSMenu,
        title: String,
        action: Selector?,
        key: String,
        modifiers: NSEvent.ModifierFlags = [.command]
    ) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = self
        item.keyEquivalentModifierMask = key.isEmpty ? [] : modifiers
        menu.addItem(item)
        return item
    }

    @discardableResult
    private func addResponderMenuItem(
        _ menu: NSMenu,
        title: String,
        action: Selector,
        key: String,
        modifiers: NSEvent.ModifierFlags = [.command]
    ) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = nil
        item.keyEquivalentModifierMask = key.isEmpty ? [] : modifiers
        menu.addItem(item)
        return item
    }

    @objc private func showAboutPanel() {
        let credits = NSAttributedString(
            string: "Local paper marking assistant\nCopyright (C) 2026 Kairui Su (苏恺瑞)\nLicensed under GPL-3.0-or-later."
        )
        NSApp.orderFrontStandardAboutPanel(options: [
            .applicationName: "GradeForge",
            .applicationVersion: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "",
            .version: Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "",
            .credits: credits
        ])
    }

    @objc private func checkUpdatesFromMenu() {
        runJavaScript("document.getElementById('checkUpdatesButton')?.click();")
    }

    @objc private func newMarkingSession() {
        showTab("mark")
        runJavaScript("window.resetMarkSession && window.resetMarkSession();")
    }

    @objc private func openInBrowser() {
        if let url = URL(string: "http://\(host):\(port)/") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func openDataFolder() {
        NSWorkspace.shared.open(applicationSupportDirectory())
    }

    @objc private func exportPdfReport() {
        runJavaScript("document.getElementById('exportPdfButton')?.click();")
    }

    @objc private func exportReport() {
        runJavaScript("document.getElementById('exportButton')?.click();")
    }

    @objc private func toggleDarkMode() {
        runJavaScript("document.getElementById('themeToggle')?.click();")
    }

    @objc private func toggleLanguage() {
        runJavaScript("document.getElementById('langToggle')?.click();")
    }

    @objc private func printCurrentPage() {
        runJavaScript("window.print();")
    }

    @objc private func reloadWebView() {
        webView.reloadFromOrigin()
    }

    @objc private func actualSize() {
        pageZoom = 1.0
        webView.pageZoom = pageZoom
    }

    @objc private func zoomIn() {
        pageZoom = min(1.6, pageZoom + 0.1)
        webView.pageZoom = pageZoom
    }

    @objc private func zoomOut() {
        pageZoom = max(0.7, pageZoom - 0.1)
        webView.pageZoom = pageZoom
    }

    @objc private func openAppSettings() {
        runJavaScript("window.openAppleSettingsModal ? window.openAppleSettingsModal() : document.getElementById('openSettingsBtn')?.click();")
    }

    @objc private func openWelcomeGuide() {
        runJavaScript("window.openAppleOnboardingModal && window.openAppleOnboardingModal(true);")
    }

    @objc private func showMarkTab() { showTab("mark") }
    @objc private func showBatchTab() { showTab("batch") }
    @objc private func showHistoryTab() { showTab("history") }
    @objc private func showApiTab() { showTab("api") }
    @objc private func showHeuristicsTab() { showTab("heuristics") }
    @objc private func showLogsTab() { showTab("logs") }

    @objc private func startMarkingFromMenu() {
        showTab("mark")
        runJavaScript("document.getElementById('markButton')?.click();")
    }

    @objc private func restartBackend() {
        backend?.terminate()
        backend = nil
        let isZh = (Locale.preferredLanguages.first ?? "").lowercased().hasPrefix("zh")
        showLoading(isZh ? "正在重启本地阅卷引擎…" : "Restarting local engine...")
        startBackend()
        loadWhenReady(attempt: 0)
    }

    @objc private func openReadme() {
        openBundledFile("README.md", fallbackURL: "http://\(host):\(port)/")
    }

    @objc private func openLicense() {
        openBundledFile("LICENSE", fallbackURL: "https://www.gnu.org/licenses/gpl-3.0.html")
    }

    private func showTab(_ name: String) {
        runJavaScript("document.querySelector('[data-tab=\"\(name)\"]')?.click();")
    }

    private func runJavaScript(_ script: String) {
        DispatchQueue.main.async {
            self.webView?.evaluateJavaScript(script, completionHandler: nil)
        }
    }

    private func openBundledFile(_ filename: String, fallbackURL: String) {
        if let resources = Bundle.main.resourceURL {
            let fileURL = resources.appendingPathComponent("gradeforge_app").appendingPathComponent(filename)
            if FileManager.default.fileExists(atPath: fileURL.path) {
                NSWorkspace.shared.open(fileURL)
                return
            }
        }
        if let url = URL(string: fallbackURL) {
            NSWorkspace.shared.open(url)
        }
    }

    private func buildWindow() {
        let cacheTypes: Set<String> = [WKWebsiteDataTypeDiskCache, WKWebsiteDataTypeMemoryCache]
        WKWebsiteDataStore.default().removeData(ofTypes: cacheTypes, modifiedSince: Date(timeIntervalSince1970: 0)) {}
        let configuration = WKWebViewConfiguration()
        #if SHAREABLE_BUILD
        configuration.preferences.setValue(false, forKey: "developerExtrasEnabled")
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        #else
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = true
        #endif
        configuration.userContentController.add(self, name: "gradeforgeSaveFile")
        configuration.userContentController.add(self, name: "gradeforgeWindowDrag")
        configuration.userContentController.add(self, name: "gradeforgeWindowZoom")
        configuration.userContentController.add(self, name: "gradeforgeSetTheme")
        let nativeScript = WKUserScript(
            source: "document.documentElement.setAttribute('data-native-macos-window', 'true');",
            injectionTime: .atDocumentStart,
            forMainFrameOnly: true
        )
        configuration.userContentController.addUserScript(nativeScript)
        #if SHAREABLE_BUILD
        let guardScript = WKUserScript(
            source: "document.addEventListener('contextmenu', function(e){ var t = e.target; if (!t || !t.closest('input, textarea, [contenteditable]')) e.preventDefault(); }, true);",
            injectionTime: .atDocumentStart,
            forMainFrameOnly: true
        )
        configuration.userContentController.addUserScript(guardScript)
        #endif

        webView = WKWebView(frame: .zero, configuration: configuration)
        #if SHAREABLE_BUILD
        if #available(macOS 13.3, *) {
            webView.isInspectable = false
        }
        #endif
        webView.navigationDelegate = self
        webView.uiDelegate = self

        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1380, height: 880),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        let initialDark = NSApp.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        applyNativeWindowTheme(initialDark ? "dark" : "light")
        window.isOpaque = true
        window.title = "GradeForge"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        if #available(macOS 11.0, *) {
            window.titlebarSeparatorStyle = .none
        }
        window.contentView = webView
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func applyNativeWindowTheme(_ theme: String) {
        let isDark = (theme == "dark")
        let bg: NSColor = isDark
            ? NSColor(srgbRed: 22.0 / 255.0, green: 22.0 / 255.0, blue: 24.0 / 255.0, alpha: 1.0)
            : .white
        window?.appearance = NSAppearance(named: isDark ? .darkAqua : .aqua)
        window?.backgroundColor = bg
        if #available(macOS 12.0, *) {
            webView?.underPageBackgroundColor = bg
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        if message.name == "gradeforgeSetTheme" {
            if let theme = message.body as? String {
                applyNativeWindowTheme(theme)
            }
            return
        }
        if message.name == "gradeforgeWindowDrag" {
            if let event = NSApp.currentEvent {
                window?.performDrag(with: event)
            }
            return
        }
        if message.name == "gradeforgeWindowZoom" {
            window?.performZoom(nil)
            return
        }
        guard message.name == "gradeforgeSaveFile",
              let payload = message.body as? [String: Any],
              let base64 = payload["base64"] as? String else {
            return
        }
        let rawName = (payload["filename"] as? String) ?? "Marked_Report.pdf"
        let requestId = (payload["requestId"] as? String) ?? ""
        let safeName = sanitizeFilename(rawName)

        guard let fileData = Data(base64Encoded: base64, options: .ignoreUnknownCharacters) else {
            notifyWebSaveResult(requestId: requestId, ok: false, message: "Could not decode exported file data.")
            return
        }

        DispatchQueue.main.async {
            self.presentSavePanel(defaultName: safeName) { chosenURL in
                guard let targetURL = chosenURL else {
                    self.notifyWebSaveResult(requestId: requestId, ok: false, cancelled: true, message: "")
                    return
                }
                do {
                    try fileData.write(to: targetURL, options: .atomic)
                    self.notifyWebSaveResult(
                        requestId: requestId,
                        ok: true,
                        savedPath: targetURL.path,
                        message: "Saved \(targetURL.lastPathComponent)"
                    )
                } catch {
                    self.notifyWebSaveResult(
                        requestId: requestId,
                        ok: false,
                        message: "Could not save file: \(error.localizedDescription)"
                    )
                }
            }
        }
    }

    private func sanitizeFilename(_ name: String) -> String {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let invalid = CharacterSet(charactersIn: "/:\\?%*|\"<>")
        let cleaned = trimmed.components(separatedBy: invalid).joined(separator: "_")
        return cleaned.isEmpty ? "Marked_Export" : cleaned
    }

    private func presentSavePanel(defaultName: String, completion: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.canCreateDirectories = true
        panel.isExtensionHidden = false
        panel.nameFieldStringValue = defaultName
        panel.prompt = "Save"
        if let downloadsDir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first {
            panel.directoryURL = downloadsDir
        }

        if let hostWindow = self.window {
            panel.beginSheetModal(for: hostWindow) { response in
                completion(response == .OK ? panel.url : nil)
            }
        } else {
            let response = panel.runModal()
            completion(response == .OK ? panel.url : nil)
        }
    }

    private func notifyWebSaveResult(
        requestId: String,
        ok: Bool,
        cancelled: Bool = false,
        savedPath: String = "",
        message: String = ""
    ) {
        let payload: [String: Any] = [
            "requestId": requestId,
            "ok": ok,
            "cancelled": cancelled,
            "path": savedPath,
            "message": message
        ]
        guard let jsonData = try? JSONSerialization.data(withJSONObject: payload),
              let jsonString = String(data: jsonData, encoding: .utf8) else {
            return
        }
        runJavaScript("window.__onGradeForgeNativeSave && window.__onGradeForgeNativeSave(\(jsonString));")
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let targetURL = navigationAction.request.url {
            if targetURL.path.contains("/download") {
                webView.load(navigationAction.request)
            } else {
                NSWorkspace.shared.open(targetURL)
            }
        }
        return nil
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        preferences: WKWebpagePreferences,
        decisionHandler: @escaping (WKNavigationActionPolicy, WKWebpagePreferences) -> Void
    ) {
        if navigationAction.shouldPerformDownload {
            decisionHandler(.download, preferences)
            return
        }
        decisionHandler(.allow, preferences)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        if let http = navigationResponse.response as? HTTPURLResponse {
            let disposition = (http.value(forHTTPHeaderField: "Content-Disposition") ?? "").lowercased()
            let mime = (http.mimeType ?? "").lowercased()
            let downloadableMimes: Set<String> = [
                "application/pdf",
                "application/zip",
                "text/csv",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ]
            if disposition.contains("attachment") || downloadableMimes.contains(mime) {
                decisionHandler(.download)
                return
            }
        }
        if !navigationResponse.canShowMIMEType {
            decisionHandler(.download)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(
        _ download: WKDownload,
        decideDestinationUsing response: URLResponse,
        suggestedFilename: String,
        completionHandler: @escaping (URL?) -> Void
    ) {
        let safeName = sanitizeFilename(suggestedFilename)
        DispatchQueue.main.async {
            self.presentSavePanel(defaultName: safeName) { chosenURL in
                if let url = chosenURL {
                    try? FileManager.default.removeItem(at: url)
                    self.pendingDownloadURLs[ObjectIdentifier(download)] = url
                }
                completionHandler(chosenURL)
            }
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        let savedURL = pendingDownloadURLs.removeValue(forKey: ObjectIdentifier(download))
        let name = savedURL?.lastPathComponent ?? "file"
        notifyWebSaveResult(requestId: "", ok: true, savedPath: savedURL?.path ?? "", message: "Saved \(name)")
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        pendingDownloadURLs.removeValue(forKey: ObjectIdentifier(download))
        notifyWebSaveResult(requestId: "", ok: false, message: "Download failed: \(error.localizedDescription)")
    }

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.resolvesAliases = true
        panel.prompt = "Choose"

        panel.beginSheetModal(for: window) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }

    private func startBackend() {
        guard let resources = Bundle.main.resourceURL else {
            showFailure("Resources were not found inside the app bundle.")
            return
        }

        let appRoot = resources.appendingPathComponent("gradeforge_app")
        let runScript = appRoot.appendingPathComponent("run.py")
        let vaultModule = appRoot.appendingPathComponent("_gf_vault.so")
        let useSealedVault = FileManager.default.fileExists(atPath: vaultModule.path)
        if !useSealedVault && !FileManager.default.fileExists(atPath: runScript.path) {
            showFailure("The bundled Python backend was not found at \(runScript.path).")
            return
        }

        guard let python = findPython(resources: resources) else {
            showFailure("No bundled Python runtime was found. Rebuild the app without --skip-venv.")
            return
        }

        port = availablePort(startingAt: port)
        let supportDir = applicationSupportDirectory()
        let dataDir = supportDir.appendingPathComponent("data")
        try? FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)

        let process = Process()
        process.executableURL = python
        process.currentDirectoryURL = appRoot
        if useSealedVault {
            process.arguments = [
                "-B",
                "-c", "import sys; sys.path.insert(0, '.'); import _gf_vault; _gf_vault.boot()",
                "--host", host,
                "--port", String(port),
                "--no-browser"
            ]
        } else {
            process.arguments = [
                "-B",
                runScript.path,
                "--host", host,
                "--port", String(port),
                "--no-browser"
            ]
        }

        var environment = ProcessInfo.processInfo.environment
        var hadEphemeralProxyCert = false
        for caKey in ["SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"] {
            if let caPath = environment[caKey], !caPath.isEmpty {
                if caPath.contains("proxy_cert_") || !FileManager.default.fileExists(atPath: caPath) {
                    if caPath.contains("proxy_cert_") {
                        hadEphemeralProxyCert = true
                    }
                    environment.removeValue(forKey: caKey)
                }
            }
        }
        if hadEphemeralProxyCert {
            for proxyKey in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"] {
                if let pval = environment[proxyKey]?.lowercased(),
                   pval.contains("127.0.0.1") || pval.contains("localhost") {
                    environment.removeValue(forKey: proxyKey)
                }
            }
        }
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["PYTHONPATH"] = appRoot.path
        environment["GRADEFORGE_HOST"] = host
        environment["GRADEFORGE_PORT"] = String(port)
        environment["GRADEFORGE_DATA_DIR"] = dataDir.path
        environment["GRADEFORGE_MODELS_DIR"] = dataDir.deletingLastPathComponent().appendingPathComponent("models").path
        environment["GRADEFORGE_PACKAGED_APP"] = "1"
        if useSealedVault {
            environment["GRADEFORGE_SEALED_VAULT"] = "1"
            environment["GRADEFORGE_VAULT_SESSION_TOKEN"] = vaultSessionToken
        }
        #if SHAREABLE_BUILD
        for secretKey in [
            "GRADEFORGE_API_KEY", "GRADEFORGE_API_PROVIDER", "GRADEFORGE_API_BASE_URL",
            "GRADEFORGE_API_MODEL", "GRADEFORGE_API_WIRE", "DEEPSEEK_API_KEY",
            "OPENAI_API_KEY", "GEMINI_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY", "ANTHROPIC_API_KEY"
        ] {
            environment.removeValue(forKey: secretKey)
        }
        environment["GRADEFORGE_SHAREABLE_BUILD"] = "1"
        environment["GRADEFORGE_IGNORE_BUNDLED_KEYS"] = "1"
        environment["GRADEFORGE_DISABLE_CODEX_AUTH"] = "1"
        environment["GRADEFORGE_KEYCHAIN_SERVICE"] = "app.gradeforge.workbench.secrets"
        #endif
        let homeDir = FileManager.default.homeDirectoryForCurrentUser
        environment["CODEX_AUTH_FILE"] = homeDir.appendingPathComponent(".codex/auth.json").path
        environment["CODEX_CONFIG_TOML"] = homeDir.appendingPathComponent(".codex/config.toml").path
        let bundledPython = resources.appendingPathComponent("python")
        if python.path.hasPrefix(bundledPython.path) {
            environment["PYTHONHOME"] = bundledPython.path
            environment["PYTHONNOUSERSITE"] = "1"
            let bundledCertifi = bundledPython.appendingPathComponent("lib/python3.12/site-packages/certifi/cacert.pem")
            if environment["SSL_CERT_FILE"] == nil && FileManager.default.fileExists(atPath: bundledCertifi.path) {
                environment["SSL_CERT_FILE"] = bundledCertifi.path
                environment["REQUESTS_CA_BUNDLE"] = bundledCertifi.path
            }
        }
        let ocrRoot = resources.appendingPathComponent("ocr")
        let tesseract = ocrRoot.appendingPathComponent("bin/tesseract")
        let tessdata = ocrRoot.appendingPathComponent("tessdata")
        if FileManager.default.isExecutableFile(atPath: tesseract.path) {
            environment["GRADEFORGE_TESSERACT_BINARY"] = tesseract.path
            environment["GRADEFORGE_TESSDATA_DIR"] = tessdata.path
            environment["TESSDATA_PREFIX"] = tessdata.path
        }
        let llmRoot = resources.appendingPathComponent("llm")
        let llamaServer = llmRoot.appendingPathComponent("bin/llama-server")
        if FileManager.default.isExecutableFile(atPath: llamaServer.path) {
            environment["GRADEFORGE_LLAMA_SERVER_BINARY"] = llamaServer.path
        }
        let bundledPath = [
            llmRoot.appendingPathComponent("bin").path,
            ocrRoot.appendingPathComponent("bin").path,
            resources.appendingPathComponent("python/bin").path,
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin"
        ].joined(separator: ":")
        environment["PATH"] = bundledPath
        process.environment = environment

        if let nullDevice = FileHandle(forWritingAtPath: "/dev/null") {
            process.standardOutput = nullDevice
            process.standardError = nullDevice
        }

        do {
            try process.run()
            backend = process
        } catch {
            showFailure("Could not start the local backend: \(error.localizedDescription)")
        }
    }

    private func loadWhenReady(attempt: Int) {
        guard attempt < 120 else {
            showFailure("The local backend did not become ready in time.")
            return
        }
        if attempt == 8 {
            showLoading("Preparing OCR & hybrid vision engine...")
        } else if attempt == 22 {
            showLoading("Loading marking workspace & history...")
        }

        let statusURL = URL(string: "http://\(host):\(port)/api/status")!
        var statusReq = URLRequest(url: statusURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5)
        statusReq.setValue(vaultSessionToken, forHTTPHeaderField: "X-GradeForge-Seal")
        URLSession.shared.dataTask(with: statusReq) { _, response, _ in
            if let http = response as? HTTPURLResponse, http.statusCode == 200 {
                DispatchQueue.main.async {
                    let appURL = URL(string: "http://\(self.host):\(self.port)/?gf_seal=\(self.vaultSessionToken)")!
                    var req = URLRequest(url: appURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
                    req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
                    self.webView.load(req)
                }
                return
            }

            DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                self.loadWhenReady(attempt: attempt + 1)
            }
        }.resume()
    }

    private func findPython(resources: URL) -> URL? {
        let candidates = [
            resources.appendingPathComponent("python/bin/python3"),
            resources.appendingPathComponent("python/bin/python"),
            URL(fileURLWithPath: "/opt/homebrew/bin/python3.12"),
            URL(fileURLWithPath: "/opt/homebrew/bin/python3"),
            URL(fileURLWithPath: "/usr/local/bin/python3"),
            URL(fileURLWithPath: "/usr/bin/python3")
        ]
        return candidates.first { FileManager.default.isExecutableFile(atPath: $0.path) }
    }

    private func applicationSupportDirectory() -> URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        #if SHAREABLE_BUILD
        let folderName = "GradeForgeApp"
        #else
        let folderName = "GradeForge"
        #endif
        let directory = base.appendingPathComponent(folderName, isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        return directory
    }

    private func showLoading(_ message: String) {
        let escaped = message
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
        let html = """
        <!doctype html>
        <html>
          <head>
            <meta charset="utf-8">
            <style>
              :root { color-scheme: light dark; }
              * { box-sizing: border-box; }
              body {
                font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "PingFang SC", sans-serif;
                margin: 0;
                min-height: 100vh;
                display: grid;
                place-items: center;
                color: #111111;
                background: #ffffff;
                -webkit-font-smoothing: antialiased;
              }
              .splash {
                width: min(360px, calc(100vw - 48px));
                display: flex;
                flex-direction: column;
                align-items: center;
                text-align: center;
                gap: 14px;
              }
              .track {
                width: 220px;
                height: 3.5px;
                border-radius: 999px;
                background: #ebebef;
                overflow: hidden;
                position: relative;
                margin: 4px 0 2px;
              }
              .bar {
                width: 42%;
                height: 100%;
                border-radius: inherit;
                background: #0071e3;
                will-change: transform, opacity;
                animation: swing 1.7s cubic-bezier(0.4, 0, 0.2, 1) infinite;
              }
              p {
                margin: 0;
                color: #6b6b6b;
                font-size: 12.5px;
                letter-spacing: 0.01em;
              }
              @media (prefers-color-scheme: dark) {
                body { background: #161618; color: #f5f5f7; }
                .track { background: #2c2c30; }
                .bar { background: #0a84ff; }
                p { color: rgb(235 235 245 / 0.60); }
              }
              @keyframes swing {
                0% { transform: translateX(-112%); opacity: 0.55; }
                20%, 80% { opacity: 1; }
                100% { transform: translateX(250%); opacity: 0.55; }
              }
            </style>
          </head>
          <body>
            <div class="splash">
              <div class="track" aria-hidden="true"><div class="bar"></div></div>
              <p>\(escaped)</p>
            </div>
          </body>
        </html>
        """
        DispatchQueue.main.async {
            self.webView.loadHTMLString(html, baseURL: nil)
        }
    }

    private func showFailure(_ message: String) {
        let escaped = message
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
        let html = """
        <!doctype html>
        <html>
          <head>
            <meta charset="utf-8">
            <style>
              body { font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif; margin: 0; min-height: 100vh; display: grid; place-items: center; color: #111111; background: #ffffff; }
              .box { max-width: 520px; padding: 28px 30px; background: #ffffff; border: 1px solid #e4e4e4; border-radius: 18px; }
              h1 { margin-top: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", sans-serif; font-size: 24px; font-weight: 700; letter-spacing: -0.02em; color: #111111; }
              p { color: #525252; font-size: 13.5px; line-height: 1.55; }
              @media (prefers-color-scheme: dark) {
                body { background: #161618; color: #f5f5f7; }
                .box { background: #1e1e20; border-color: rgb(255 255 255 / 0.11); }
                h1 { color: #f5f5f7; }
                p { color: rgb(235 235 245 / 0.65); }
              }
            </style>
          </head>
          <body>
            <div class="box">
              <h1>Could not start</h1>
              <p>\(escaped)</p>
            </div>
          </body>
        </html>
        """
        DispatchQueue.main.async {
            self.webView.loadHTMLString(html, baseURL: nil)
        }
    }

    private func availablePort(startingAt start: Int) -> Int {
        for candidate in start..<(start + 80) {
            if canBind(port: candidate) {
                return candidate
            }
        }
        return start
    }

    private func canBind(port: Int) -> Bool {
        let socketFD = socket(AF_INET, SOCK_STREAM, 0)
        if socketFD < 0 {
            return false
        }
        defer { close(socketFD) }

        var yes: Int32 = 1
        setsockopt(socketFD, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))

        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = in_port_t(UInt16(port).bigEndian)
        address.sin_addr.s_addr = inet_addr(host)

        let result = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { socketAddress in
                Darwin.bind(socketFD, socketAddress, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        return result == 0
    }
}

let application = NSApplication.shared
let delegate = GradeForgeAppDelegate()
application.delegate = delegate
application.run()
