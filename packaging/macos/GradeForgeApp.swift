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
    private var bootTimestampMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000)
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
        showLoading(isZh ? "加载中" : "Loading")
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
        showLoading(isZh ? "重启中" : "Restarting")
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
        let initialDark = resolvedBackgroundStyle().isDark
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

    private func resolvedBackgroundStyle() -> (isDark: Bool, nsColor: NSColor, cssColor: String) {
        let defaults = UserDefaults.standard
        let mode = defaults.string(forKey: "gfThemeMode") ?? "auto"
        let savedTheme = defaults.string(forKey: "gfTheme")
        let sysDark = NSApp.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        let isDark: Bool = (mode == "dark") ? true : ((mode == "light") ? false : (savedTheme == "dark" ? true : (savedTheme == "light" ? false : sysDark)))
        let accent = defaults.string(forKey: "gfAccent") ?? "blue"
        let vibrance = defaults.string(forKey: "gfHighlightIntensity") ?? "balanced"
        let mix: CGFloat = (vibrance == "subtle") ? 0.0 : ((vibrance == "vivid") ? (isDark ? 0.08 : 0.065) : 0.02)
        let lightMap: [String: (CGFloat, CGFloat, CGFloat)] = [
            "blue": (0, 122, 255), "purple": (175, 82, 222), "pink": (255, 45, 85), "red": (255, 59, 48),
            "orange": (255, 149, 0), "amber": (255, 204, 0), "green": (52, 199, 89), "graphite": (142, 142, 147)
        ]
        let darkMap: [String: (CGFloat, CGFloat, CGFloat)] = [
            "blue": (10, 132, 255), "purple": (191, 90, 242), "pink": (255, 55, 95), "red": (255, 69, 58),
            "orange": (255, 159, 10), "amber": (255, 214, 10), "green": (48, 209, 88), "graphite": (152, 152, 157)
        ]
        let ac = (isDark ? darkMap[accent] : lightMap[accent]) ?? (isDark ? (10, 132, 255) : (0, 122, 255))
        let base: CGFloat = isDark ? 22.0 : 255.0
        let r = base + (ac.0 - base) * mix
        let g = base + (ac.1 - base) * mix
        let b = base + (ac.2 - base) * mix
        let ns = NSColor(srgbRed: r / 255.0, green: g / 255.0, blue: b / 255.0, alpha: 1.0)
        return (isDark, ns, String(format: "rgb(%.0f, %.0f, %.0f)", r.rounded(), g.rounded(), b.rounded()))
    }

    private func applyNativeWindowTheme(_ theme: String) {
        let defaults = UserDefaults.standard
        defaults.set(theme, forKey: "gfTheme")
        let style = resolvedBackgroundStyle()
        let isDark = (theme == "dark")
        window?.appearance = NSAppearance(named: isDark ? .darkAqua : .aqua)
        window?.backgroundColor = style.nsColor
        if #available(macOS 12.0, *) {
            webView?.underPageBackgroundColor = style.nsColor
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        if message.name == "gradeforgeSetTheme" {
            if let dict = message.body as? [String: Any] {
                let defaults = UserDefaults.standard
                if let mode = dict["themeMode"] as? String { defaults.set(mode, forKey: "gfThemeMode") }
                if let accent = dict["accent"] as? String { defaults.set(accent, forKey: "gfAccent") }
                if let vibrance = dict["vibrance"] as? String { defaults.set(vibrance, forKey: "gfHighlightIntensity") }
                if let theme = dict["theme"] as? String { applyNativeWindowTheme(theme) }
            } else if let theme = message.body as? String {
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

        let statusURL = URL(string: "http://\(host):\(port)/api/status")!
        var statusReq = URLRequest(url: statusURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5)
        statusReq.setValue(vaultSessionToken, forHTTPHeaderField: "X-GradeForge-Seal")
        URLSession.shared.dataTask(with: statusReq) { _, response, _ in
            if let http = response as? HTTPURLResponse, http.statusCode == 200 {
                DispatchQueue.main.async {
                    let appURL = URL(string: "http://\(self.host):\(self.port)/?gf_seal=\(self.vaultSessionToken)#t0=\(self.bootTimestampMs)")!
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
        bootTimestampMs = Int64(Date().timeIntervalSince1970 * 1000)
        let bgStyle = resolvedBackgroundStyle()
        let themeAttr = bgStyle.isDark ? "dark" : "light"
        let escaped = message
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
        let html = """
        <!doctype html>
        <html data-theme="\(themeAttr)">
          <head>
            <meta charset="utf-8">
            <style>
              :root { color-scheme: \(themeAttr); }
              * { box-sizing: border-box; }
              body {
                font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "PingFang SC", sans-serif;
                margin: 0;
                min-height: 100vh;
                overflow: hidden;
                position: relative;
                display: grid;
                place-items: center;
                color: #111111;
                background: \(bgStyle.cssColor);
                -webkit-font-smoothing: antialiased;
              }
              body::before {
                content: "";
                position: fixed;
                inset: -18%;
                pointer-events: none;
                background:
                  radial-gradient(42% 38% at 34% 36%, rgb(0 0 0 / 0.085), transparent 72%),
                  radial-gradient(46% 40% at 67% 64%, rgb(0 0 0 / 0.065), transparent 74%),
                  radial-gradient(34% 30% at 50% 48%, rgb(255 255 255 / 0.95), transparent 70%);
                filter: blur(28px);
                will-change: transform;
                animation: gfHazeDrift 7.2s ease-in-out infinite alternate;
              }
              body::after {
                content: "";
                position: fixed;
                inset: 0;
                pointer-events: none;
                background: radial-gradient(circle at 50% 48%, transparent 32%, rgb(0 0 0 / 0.05) 100%);
              }
              .splash { position: relative; z-index: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 24px; animation: gfSplashIn 240ms cubic-bezier(0.22, 1, 0.36, 1) both; }
              @keyframes gfSplashIn { from { opacity: 0; transform: scale(0.986); } to { opacity: 1; transform: none; } }
              .boot-write-svg { width: min(336px, 82vw); height: auto; overflow: visible; display: block; filter: drop-shadow(0 8px 20px rgb(0 0 0 / 0.04)); }
              .boot-ink-path { fill: none; stroke: #18181b; stroke-width: 2.75; stroke-linecap: round; stroke-linejoin: round; stroke-dasharray: 1200; stroke-dashoffset: 1200; }
              .boot-ink-shadow-path { fill: none; stroke: rgb(0 0 0 / 0.13); stroke-width: 3.4; stroke-linecap: round; stroke-linejoin: round; stroke-dasharray: 1200; stroke-dashoffset: 1200; filter: blur(1.1px); }
              .boot-pen-cast { fill: rgb(0 0 0 / 0.85); filter: blur(2.2px); }
              .gf-b-s1 { stop-color: #525258; } .gf-b-s2 { stop-color: #ffffff; } .gf-b-s3 { stop-color: #dcdce2; } .gf-b-s4 { stop-color: #8a8a92; } .gf-b-s5 { stop-color: #bebec6; }
              .gf-n-s1 { stop-color: #6e6e76; } .gf-n-s2 { stop-color: #f4f4f7; } .gf-n-s3 { stop-color: #3a3a40; }
              .boot-pen-collar { fill: #2c2c30; }
              .boot-pen-tip { fill: #141416; }
              .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
              html[data-theme="dark"] body { background: \(bgStyle.cssColor); color: #f5f5f7; }
              html[data-theme="dark"] body::before {
                background:
                  radial-gradient(42% 38% at 34% 36%, rgb(255 255 255 / 0.11), transparent 72%),
                  radial-gradient(46% 40% at 67% 64%, rgb(255 255 255 / 0.07), transparent 74%),
                  radial-gradient(34% 30% at 50% 48%, rgb(255 255 255 / 0.05), transparent 68%);
              }
              html[data-theme="dark"] body::after { background: radial-gradient(circle at 50% 48%, transparent 28%, rgb(0 0 0 / 0.62) 100%); }
              html[data-theme="dark"] .boot-ink-path { stroke: #f2f2f5; }
              html[data-theme="dark"] .boot-ink-shadow-path { stroke: rgb(0 0 0 / 0.65); }
              html[data-theme="dark"] .boot-pen-cast { fill: rgb(0 0 0 / 0.95); filter: blur(2.6px); }
              html[data-theme="dark"] .gf-b-s1 { stop-color: #3a3a40; } html[data-theme="dark"] .gf-b-s2 { stop-color: #e8e8ee; } html[data-theme="dark"] .gf-b-s3 { stop-color: #8c8c96; } html[data-theme="dark"] .gf-b-s4 { stop-color: #202024; } html[data-theme="dark"] .gf-b-s5 { stop-color: #56565e; }
              html[data-theme="dark"] .gf-n-s1 { stop-color: #56565e; } html[data-theme="dark"] .gf-n-s2 { stop-color: #ffffff; } html[data-theme="dark"] .gf-n-s3 { stop-color: #1c1c20; }
              html[data-theme="dark"] .boot-pen-collar { fill: #d8d8df; }
              html[data-theme="dark"] .boot-pen-tip { fill: #ffffff; }
              @media (prefers-reduced-motion: reduce) {
                *, *::before, *::after { animation-duration: 0.01ms !important; animation-iteration-count: 1 !important; }
              }
              @keyframes gfHazeDrift {
                0% { transform: translate3d(-2.5%, -1.5%, 0) scale(1); }
                100% { transform: translate3d(2.5%, 1.8%, 0) scale(1.05); }
              }
            </style>
          </head>
          <body>
            <div class="splash">
              <svg class="boot-write-svg" viewBox="4 4 356 126" aria-hidden="true">
                <defs>
                  <linearGradient id="gfBarrelGrad" x1="-3.3" y1="0" x2="3.3" y2="0" gradientUnits="userSpaceOnUse">
                    <stop offset="0%" class="gf-b-s1"/><stop offset="28%" class="gf-b-s2"/><stop offset="56%" class="gf-b-s3"/><stop offset="84%" class="gf-b-s4"/><stop offset="100%" class="gf-b-s5"/>
                  </linearGradient>
                  <linearGradient id="gfNibGrad" x1="-3.1" y1="0" x2="3.1" y2="0" gradientUnits="userSpaceOnUse">
                    <stop offset="0%" class="gf-n-s1"/><stop offset="35%" class="gf-n-s2"/><stop offset="100%" class="gf-n-s3"/>
                  </linearGradient>
                </defs>
                <g id="gfInkGroup">
                  <g transform="translate(1.2,2.6)">
                    <path id="gfShadowGrade" class="boot-ink-shadow-path" d="M20.0,71.0 C23.3,68.7 30.0,69.0 31.0,63.0 C32.0,57.0 48.0,54.0 53.0,55.0 C48.0,54.0 32.0,57.0 31.0,63.0 C30.0,69.0 36.0,78.7 41.0,78.0 C46.0,77.3 51.0,61.0 53.0,55.0 C50.0,69.0 46.3,111.3 42.0,113.0 C37.7,114.7 33.0,106.0 34.0,98.0 C35.0,90.0 62.0,56.7 66.0,48.0 C67.0,50.0 73.7,51.7 76.0,52.0 C74.7,58.0 71.3,77.7 75.0,78.0 C78.7,78.3 87.0,69.0 88.0,63.0 C89.0,57.0 104.0,54.0 109.0,55.0 C104.0,54.0 89.0,57.0 88.0,63.0 C87.0,69.0 92.5,78.7 97.5,78.0 C102.5,77.3 107.0,61.0 109.0,55.0 C107.3,62.3 104.3,77.7 108.0,78.0 C111.7,78.3 120.0,69.0 121.0,63.0 C122.0,57.0 137.0,54.0 142.0,55.0 C137.0,54.0 122.0,57.0 121.0,63.0 C120.0,69.0 125.5,78.7 130.5,78.0 C135.5,77.3 142.7,59.3 145.0,48.0 C147.3,36.7 150.3,24.3 152.0,17.0 C149.7,26.3 138.7,77.0 143.0,78.0 C147.3,79.0 166.3,65.3 169.0,60.0 C171.7,54.7 163.7,49.0 159.0,50.0 C154.3,51.0 151.3,62.0 152.0,68.0 C152.7,74.0 164.3,78.7 171.0,77.0"/>
                    <path id="gfShadowForge" class="boot-ink-shadow-path" d="M193.0,74.0 C197.0,68.7 216.7,32.3 218.0,25.0 C219.3,17.7 213.0,12.3 210.0,17.0 C207.0,21.7 202.7,59.3 200.0,74.0 C197.3,88.7 192.7,111.0 196.0,113.0 C199.3,115.0 206.7,102.0 207.0,94.0 C207.3,86.0 204.3,71.3 202.0,68.0 C206.7,67.0 218.0,69.0 219.0,63.0 C220.0,57.0 235.0,54.0 240.0,55.0 C235.0,54.0 220.0,57.0 219.0,63.0 C218.0,69.0 223.5,78.7 228.5,78.0 C233.5,77.3 238.7,60.0 240.0,54.0 C242.0,57.3 245.7,61.3 248.0,60.0 C250.3,58.7 254.3,52.0 256.0,48.0 C257.0,50.0 263.7,51.7 266.0,52.0 C264.7,58.0 261.3,77.7 265.0,78.0 C268.7,78.3 277.0,69.0 278.0,63.0 C279.0,57.0 294.0,54.0 299.0,55.0 C294.0,54.0 279.0,57.0 278.0,63.0 C277.0,69.0 282.5,78.7 287.5,78.0 C292.5,77.3 297.0,61.0 299.0,55.0 C296.0,69.0 292.3,111.3 288.0,113.0 C283.7,114.7 279.0,106.0 280.0,98.0 C281.0,90.0 317.7,65.3 321.0,60.0 C324.3,54.7 315.7,49.0 311.0,50.0 C306.3,51.0 303.3,62.0 304.0,68.0 C304.7,74.0 315.7,79.3 323.0,78.0 C330.3,76.7 336.7,73.3 342.0,71.0"/>
                  </g>
                  <path id="gfInkGrade" class="boot-ink-path" d="M20.0,71.0 C23.3,68.7 30.0,69.0 31.0,63.0 C32.0,57.0 48.0,54.0 53.0,55.0 C48.0,54.0 32.0,57.0 31.0,63.0 C30.0,69.0 36.0,78.7 41.0,78.0 C46.0,77.3 51.0,61.0 53.0,55.0 C50.0,69.0 46.3,111.3 42.0,113.0 C37.7,114.7 33.0,106.0 34.0,98.0 C35.0,90.0 62.0,56.7 66.0,48.0 C67.0,50.0 73.7,51.7 76.0,52.0 C74.7,58.0 71.3,77.7 75.0,78.0 C78.7,78.3 87.0,69.0 88.0,63.0 C89.0,57.0 104.0,54.0 109.0,55.0 C104.0,54.0 89.0,57.0 88.0,63.0 C87.0,69.0 92.5,78.7 97.5,78.0 C102.5,77.3 107.0,61.0 109.0,55.0 C107.3,62.3 104.3,77.7 108.0,78.0 C111.7,78.3 120.0,69.0 121.0,63.0 C122.0,57.0 137.0,54.0 142.0,55.0 C137.0,54.0 122.0,57.0 121.0,63.0 C120.0,69.0 125.5,78.7 130.5,78.0 C135.5,77.3 142.7,59.3 145.0,48.0 C147.3,36.7 150.3,24.3 152.0,17.0 C149.7,26.3 138.7,77.0 143.0,78.0 C147.3,79.0 166.3,65.3 169.0,60.0 C171.7,54.7 163.7,49.0 159.0,50.0 C154.3,51.0 151.3,62.0 152.0,68.0 C152.7,74.0 164.3,78.7 171.0,77.0"/>
                  <path id="gfInkForge" class="boot-ink-path" d="M193.0,74.0 C197.0,68.7 216.7,32.3 218.0,25.0 C219.3,17.7 213.0,12.3 210.0,17.0 C207.0,21.7 202.7,59.3 200.0,74.0 C197.3,88.7 192.7,111.0 196.0,113.0 C199.3,115.0 206.7,102.0 207.0,94.0 C207.3,86.0 204.3,71.3 202.0,68.0 C206.7,67.0 218.0,69.0 219.0,63.0 C220.0,57.0 235.0,54.0 240.0,55.0 C235.0,54.0 220.0,57.0 219.0,63.0 C218.0,69.0 223.5,78.7 228.5,78.0 C233.5,77.3 238.7,60.0 240.0,54.0 C242.0,57.3 245.7,61.3 248.0,60.0 C250.3,58.7 254.3,52.0 256.0,48.0 C257.0,50.0 263.7,51.7 266.0,52.0 C264.7,58.0 261.3,77.7 265.0,78.0 C268.7,78.3 277.0,69.0 278.0,63.0 C279.0,57.0 294.0,54.0 299.0,55.0 C294.0,54.0 279.0,57.0 278.0,63.0 C277.0,69.0 282.5,78.7 287.5,78.0 C292.5,77.3 297.0,61.0 299.0,55.0 C296.0,69.0 292.3,111.3 288.0,113.0 C283.7,114.7 279.0,106.0 280.0,98.0 C281.0,90.0 317.7,65.3 321.0,60.0 C324.3,54.7 315.7,49.0 311.0,50.0 C306.3,51.0 303.3,62.0 304.0,68.0 C304.7,74.0 315.7,79.3 323.0,78.0 C330.3,76.7 336.7,73.3 342.0,71.0"/>
                </g>
                <g id="gfPenShadow" transform="translate(21.5,72.5)">
                  <g transform="rotate(74)"><path class="boot-pen-cast" d="M0,0 L-3.6,-12 L-3.6,-52 A3.6,3.6 0 0,1 3.6,-52 L3.6,-12 Z"/></g>
                </g>
                <g id="gfPenBody" transform="translate(20,71)">
                  <g transform="rotate(38)">
                    <path fill="url(#gfNibGrad)" d="M0,0 L-3.1,-11.2 Q0,-12.2 3.1,-11.2 Z"/>
                    <path fill="url(#gfBarrelGrad)" d="M-3.25,-11.2 L-3.25,-51 A3.25,3.25 0 0,1 3.25,-51 L3.25,-11.2 Z"/>
                    <rect x="-3.25" y="-12.5" width="6.5" height="1.7" rx="0.4" class="boot-pen-collar"/>
                    <circle cx="0" cy="-0.4" r="0.95" class="boot-pen-tip"/>
                  </g>
                </g>
              </svg>
              <p class="sr-only">\(escaped)</p>
            </div>
            <script>
              (function () {
                var g1 = document.getElementById("gfInkGrade"), g2 = document.getElementById("gfInkForge");
                var s1 = document.getElementById("gfShadowGrade"), s2 = document.getElementById("gfShadowForge"), ig = document.getElementById("gfInkGroup");
                var pen = document.getElementById("gfPenBody"), psh = document.getElementById("gfPenShadow");
                if (!g1 || !g2 || !pen || !psh) return;
                var L1 = g1.getTotalLength(), L2 = g2.getTotalLength();
                g1.style.strokeDasharray = s1.style.strokeDasharray = String(L1);
                g2.style.strokeDasharray = s2.style.strokeDasharray = String(L2);
                var red = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
                if (red) { g1.style.strokeDashoffset = s1.style.strokeDashoffset = g2.style.strokeDashoffset = s2.style.strokeDashoffset = "0"; var ep = g2.getPointAtLength(L2); pen.setAttribute("transform", "translate(" + ep.x + "," + ep.y + ")"); psh.setAttribute("transform", "translate(" + (ep.x + 1.5) + "," + (ep.y + 1.5) + ")"); return; }
                var p1E = g1.getPointAtLength(L1), p2S = g2.getPointAtLength(0), p2E = g2.getPointAtLength(L2), t0 = \(bootTimestampMs), TAU = 2700, curP = 0;
                var ease = function (u) { return u - 0.055 * Math.sin(6.283185 * u); };
                function renderAt(P) {
                  var x = p2E.x, y = p2E.y, lift = 0, a = 1, tilt = 0;
                  if (P < 0.45) {
                    var d = L1 * ease(P / 0.45), pt = g1.getPointAtLength(d), pr = g1.getPointAtLength(Math.max(0, d - 2.5));
                    g1.style.strokeDashoffset = s1.style.strokeDashoffset = String(L1 - d); g2.style.strokeDashoffset = s2.style.strokeDashoffset = String(L2);
                    x = pt.x; y = pt.y; tilt = Math.max(-5, Math.min(5, (pt.y - pr.y) * 1.4)); if (P < 0.03) a = P / 0.03;
                  } else if (P < 0.52) {
                    var u = (P - 0.45) / 0.07, sm = u * u * (3 - 2 * u);
                    g1.style.strokeDashoffset = s1.style.strokeDashoffset = "0"; g2.style.strokeDashoffset = s2.style.strokeDashoffset = String(L2);
                    x = p1E.x + (p2S.x - p1E.x) * sm; y = p1E.y + (p2S.y - p1E.y) * sm; lift = Math.sin(3.14159 * u); tilt = -3.5 * lift;
                  } else if (P < 0.96) {
                    var d2 = L2 * ease((P - 0.52) / 0.44), pt2 = g2.getPointAtLength(d2), pr2 = g2.getPointAtLength(Math.max(0, d2 - 2.5));
                    g1.style.strokeDashoffset = s1.style.strokeDashoffset = "0"; g2.style.strokeDashoffset = s2.style.strokeDashoffset = String(L2 - d2);
                    x = pt2.x; y = pt2.y; tilt = Math.max(-5, Math.min(5, (pt2.y - pr2.y) * 1.4));
                  } else {
                    var uf = Math.min(1, (P - 0.96) / 0.04);
                    g1.style.strokeDashoffset = s1.style.strokeDashoffset = g2.style.strokeDashoffset = s2.style.strokeDashoffset = "0";
                    x = p2E.x + uf * 9; y = p2E.y - uf * 4; lift = uf * 1.25; tilt = -4 * uf; a = Math.max(0, 1 - uf);
                  }
                  if (ig) ig.style.opacity = "1";
                  pen.style.opacity = a.toFixed(3); psh.style.opacity = (a * (0.20 - 0.09 * Math.min(1, lift))).toFixed(3);
                  pen.setAttribute("transform", "translate(" + x.toFixed(2) + "," + (y - lift * 7.5).toFixed(2) + ") rotate(" + tilt.toFixed(2) + ")");
                  psh.setAttribute("transform", "translate(" + (x + 1.5 + lift * 5.5).toFixed(2) + "," + (y + 1.5 + lift * 4.0).toFixed(2) + ") scale(" + (1 + lift * 0.14).toFixed(3) + ")");
                }
                function tick() {
                  var el = Math.max(0, Date.now() - t0);
                  curP = Math.max(curP, 0.88 * (1 - Math.exp(-el / TAU)));
                  renderAt(curP);
                  requestAnimationFrame(tick);
                }
                requestAnimationFrame(tick);
              })();
            </script>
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
