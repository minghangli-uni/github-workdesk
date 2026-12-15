import AppKit
import Darwin
import SQLite3

private let workdeskLinks = ["http://127.0.0.1:8765/", "http://127.0.0.1:8765/?view=notifications"]
private let alertOpacityRange = 70...100
private let defaultAlertOpacity = 92

private enum Browser: String, CaseIterable {
    case chrome = "com.google.Chrome"
    case safari = "com.apple.Safari"

    var minimizedProperty: String { self == .safari ? "miniaturized" : "minimized" }
}

private struct BrowserTab {
    let windowID: String
    let index: Int
    let address: String
}

private struct BrowserSearch {
    var outcome: String?
    var mayHaveWindows = false
    var blockedBrowser: Browser?
    var details: [String] = []
}

private enum ExistingBrowserTab {
    static func pageKey(_ address: String) -> String? {
        guard var parts = URLComponents(string: address), let host = parts.host?.lowercased(), !host.isEmpty,
              let scheme = parts.scheme?.lowercased(), ["http", "https"].contains(scheme),
              parts.user == nil, parts.password == nil else { return nil }
        parts.scheme = scheme
        parts.host = host
        if parts.percentEncodedPath.isEmpty { parts.percentEncodedPath = "/" }
        if parts.port == (scheme == "https" ? 443 : 80) { parts.port = nil }
        if scheme == "http", parts.port == 8765, ["127.0.0.1", "localhost", "[::1]", "::1"].contains(host) {
            parts.host = "127.0.0.1"
        }
        if scheme == "https", host == "github.com", parts.port == nil {
            // A comment anchor selects a position on the same GitHub page.
            // Keep the path and query so views like Files and Conversation stay separate.
            parts.fragment = nil
            if parts.percentEncodedPath == "/" { return parts.string }
            var path = parts.percentEncodedPath.split(separator: "/", omittingEmptySubsequences: false)
            if path.count >= 3 {
                path[1] = Substring(path[1].lowercased())
                path[2] = Substring(path[2].lowercased())
                if path.last == "" { path.removeLast() }
                parts.percentEncodedPath = path.joined(separator: "/")
            }
        }
        return parts.string
    }

    static func candidates(_ tabs: [BrowserTab], for address: String) -> [BrowserTab] {
        guard let key = pageKey(address) else { return [] }
        let matching = tabs.filter { pageKey($0.address) == key }
        return matching.filter { $0.address == address } + matching.filter { $0.address != address }
    }

    static func open(_ url: URL) -> BrowserSearch {
        var search = BrowserSearch()
        let address = url.absoluteString
        guard pageKey(address) != nil else { return search }
        let workspace = NSWorkspace.shared
        let running = Set(workspace.runningApplications.compactMap(\.bundleIdentifier))
        let defaultBrowser = workspace.urlForApplication(toOpen: url).flatMap { Bundle(url: $0)?.bundleIdentifier }
        var browsers = Browser.allCases.filter { running.contains($0.rawValue) }
        let front = workspace.frontmostApplication?.bundleIdentifier
        if let preferred = [front, defaultBrowser].compactMap({ $0 }).compactMap(Browser.init(rawValue:)).first,
           let position = browsers.firstIndex(of: preferred) {
            browsers.remove(at: position)
            browsers.insert(preferred, at: 0)
        }
        if let defaultBrowser, Browser(rawValue: defaultBrowser) == nil, running.contains(defaultBrowser) {
            search.mayHaveWindows = true
            search.details.append("The default browser is running and does not expose scriptable tabs.")
        }

        var availableBrowsers: [Browser] = []
        var existingWindows: [(Browser, String)] = []
        for browser in browsers {
            guard let windows = windows(in: browser, search: &search) else {
                search.mayHaveWindows = true
                continue
            }
            let matches = candidates(windows.tabs, for: address)
            search.mayHaveWindows = search.mayHaveWindows || !windows.ids.isEmpty
            search.details.append("\(browser.rawValue): \(windows.ids.count) windows, \(windows.tabs.count) tabs, \(matches.count) matching.")
            for tab in matches {
                if select(tab, in: browser, destination: address, search: &search) {
                    search.outcome = "Reused an existing browser tab."
                    return search
                }
            }
            availableBrowsers.append(browser)
            existingWindows.append(contentsOf: windows.ids.map { (browser, $0) })
        }

        for (browser, windowID) in existingWindows {
            let script = newTabScript(in: browser, windowID: windowID, destination: address)
            if execute(script, in: browser, stage: "new tab", search: &search)?.booleanValue == true {
                search.outcome = "Opened a new tab in an existing browser window."
                return search
            }
        }

        guard !search.mayHaveWindows else { return search }
        for browser in availableBrowsers {
            let script = newWindowScript(in: browser, destination: address)
            if execute(script, in: browser, stage: "new window", search: &search)?.booleanValue == true {
                search.outcome = "Opened a new browser window."
                return search
            }
        }
        return search
    }

    private static func execute(_ source: String, in browser: Browser, stage: String,
                                search: inout BrowserSearch) -> NSAppleEventDescriptor? {
        guard let script = NSAppleScript(source: source) else { return nil }
        var error: NSDictionary?
        let result = script.executeAndReturnError(&error)
        if let error {
            // AppleScript error messages can contain browser URLs. Keep only the code.
            let code = error[NSAppleScript.errorNumber] as? NSNumber
            if code?.intValue == -1743, search.blockedBrowser == nil { search.blockedBrowser = browser }
            search.details.append("\(browser.rawValue) \(stage): Apple event error \(code?.stringValue ?? "unknown").")
            return nil
        }
        return result
    }

    static func listScript(_ browser: Browser) -> String {
        """
        set windowsFound to {}
        set tabsFound to {}
        if application id "\(browser.rawValue)" is not running then return {windowsFound, tabsFound}
        tell application id "\(browser.rawValue)"
            with timeout of 4 seconds
                repeat with browserWindow in every window
                    set windowID to (id of browserWindow) as text
                    set end of windowsFound to windowID
                    set addresses to URL of every tab of browserWindow
                    repeat with tabIndex from 1 to (count of addresses)
                        set tabAddress to item tabIndex of addresses
                        if tabAddress is missing value then set tabAddress to ""
                        set end of tabsFound to {windowID, tabIndex as integer, tabAddress}
                    end repeat
                end repeat
            end timeout
        end tell
        return {windowsFound, tabsFound}
        """
    }

    private static func windows(in browser: Browser, search: inout BrowserSearch) -> (ids: [String], tabs: [BrowserTab])? {
        guard let result = execute(listScript(browser), in: browser, stage: "listing", search: &search),
              let windowIDs = result.atIndex(1), let browserTabs = result.atIndex(2) else { return nil }
        var ids: [String] = []
        for offset in 0..<windowIDs.numberOfItems {
            guard let id = windowIDs.atIndex(offset + 1)?.stringValue else { return nil }
            ids.append(id)
        }
        var tabs: [BrowserTab] = []
        for offset in 0..<browserTabs.numberOfItems {
            guard let tab = browserTabs.atIndex(offset + 1), let windowID = tab.atIndex(1)?.stringValue,
                  let index = tab.atIndex(2)?.int32Value, index > 0,
                  let address = tab.atIndex(3)?.stringValue else { return nil }
            tabs.append(BrowserTab(windowID: windowID, index: Int(index), address: address))
        }
        return (ids, tabs)
    }

    private static func quote(_ value: String) -> String {
        let escaped = value.replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
            .replacingOccurrences(of: "\r", with: "\\r")
            .replacingOccurrences(of: "\n", with: "\\n")
        return "\"" + escaped + "\""
    }

    static func selectScript(_ tab: BrowserTab, in browser: Browser, destination: String) -> String? {
        // Window IDs remain stable when the front window changes. Recheck the
        // URL because tabs can move or navigate between listing and selection.
        guard !tab.windowID.isEmpty, tab.index > 0,
              let destinationKey = pageKey(destination), pageKey(tab.address) == destinationKey else { return nil }
        let makeCurrent = browser == .safari ? "set current tab of matchedWindow to matchedTab"
            : "set active tab index of matchedWindow to \(tab.index)"
        let action = """
        set matchedTab to tab \(tab.index) of matchedWindow
        set currentAddress to URL of matchedTab
        if currentAddress is missing value then set currentAddress to ""
        considering case
            if currentAddress is not \(quote(tab.address)) then return false
            if currentAddress is not \(quote(destination)) or \(destination.contains("#") ? "true" : "false") then set URL of matchedTab to \(quote(destination))
        end considering
        \(makeCurrent)
        """
        return windowScript(browser, windowID: tab.windowID, action: action)
    }

    static func newTabScript(in browser: Browser, windowID: String, destination: String) -> String {
        let makeCurrent = browser == .safari ? "set current tab of matchedWindow to createdTab"
            : "set active tab index of matchedWindow to (count of tabs of matchedWindow)"
        let action = """
        set createdTab to make new tab at end of tabs of matchedWindow with properties {URL:\(quote(destination))}
        try
            \(makeCurrent)
        end try
        """
        return windowScript(browser, windowID: windowID, action: action)
    }

    static func newWindowScript(in browser: Browser, destination: String) -> String {
        let create = browser == .safari
            ? "make new document with properties {URL:\(quote(destination))}"
            : """
            set createdWindow to make new window
            set URL of active tab of createdWindow to \(quote(destination))
            """
        return """
        if application id "\(browser.rawValue)" is not running then return false
        tell application id "\(browser.rawValue)"
            with timeout of 4 seconds
                if (count of windows) is not 0 then return false
                \(create)
                try
                    activate
                end try
                return true
            end timeout
        end tell
        """
    }

    private static func windowScript(_ browser: Browser, windowID: String, action: String) -> String {
        """
        if application id "\(browser.rawValue)" is not running then return false
        tell application id "\(browser.rawValue)"
            with timeout of 4 seconds
                set matchedWindow to missing value
                repeat with candidateWindow in every window
                    if ((id of candidateWindow) as text) is \(quote(windowID)) then
                        set matchedWindow to contents of candidateWindow
                        exit repeat
                    end if
                end repeat
                if matchedWindow is missing value then return false
                \(action)
                try
                    set \(browser.minimizedProperty) of matchedWindow to false
                end try
                try
                    set index of matchedWindow to 1
                end try
                try
                    activate
                end try
                return true
            end timeout
        end tell
        """
    }

    private static func select(_ tab: BrowserTab, in browser: Browser, destination: String,
                               search: inout BrowserSearch) -> Bool {
        guard let script = selectScript(tab, in: browser, destination: destination) else { return false }
        return execute(script, in: browser, stage: "selection", search: &search)?.booleanValue == true
    }
}

private func saveBrowserSearch(_ search: BrowserSearch, outcome: String, fromPanel: Bool) {
    let reportURL = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("browser-search.txt")
    let source = fromPanel ? "Source: notification panel." : "Source: dashboard link."
    try? ([source] + search.details + [outcome]).joined(separator: "\n")
        .write(to: reportURL, atomically: true, encoding: .utf8)
}

// An installed desktop client may only activate its window and ignore incoming links.
// Prefer it only when Launch Services advertises a matching URL handler.
private func zulipDestination(_ web: URL, handlers: (URL) -> [URL]) -> (URL, URL)? {
    guard var parts = URLComponents(url: web, resolvingAgainstBaseURL: false),
          parts.scheme == "https", parts.host != nil, parts.user == nil, parts.password == nil,
          parts.path == "/", parts.fragment?.hasPrefix("narrow/") == true else { return nil }
    for scheme in ["https", "zulip"] {
        parts.scheme = scheme
        guard let target = parts.url else { continue }
        for app in handlers(target) where Bundle(url: app)?.bundleIdentifier == "org.zulip.zulip-electron" {
            return (target, app)
        }
    }
    return nil
}

// A nil result means the browser took the link.
private func openWorkdeskLink(_ value: String, allowLocal: Bool = false, allowWeb: Bool = false) -> String? {
    guard let url = URL(string: value), let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
          ExistingBrowserTab.pageKey(value) != nil else { return "The link is invalid." }
    let github = parts.scheme == "https" && parts.host?.lowercased() == "github.com" && parts.port == nil
    guard github || allowWeb || (allowLocal && workdeskLinks.contains(value)) else { return "The link is invalid." }

    // The panel and dashboard helpers share a lock so two clicks cannot both
    // miss an existing tab and create separate copies of it.
    let lockPath = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("browser.lock").path
    let lock = Darwin.open(lockPath, O_RDWR | O_CREAT, S_IRUSR | S_IWUSR)
    guard lock >= 0 else { return "Couldn’t start the browser helper." }
    defer { Darwin.close(lock) }
    guard flock(lock, LOCK_EX) == 0 else { return "Couldn’t start the browser helper." }

    let search = ExistingBrowserTab.open(url)
    if let outcome = search.outcome {
        saveBrowserSearch(search, outcome: outcome, fromPanel: allowLocal)
        return nil
    }
    // For a Zulip card, still open the web link if browser scripting is unavailable.
    if search.mayHaveWindows && !(allowLocal && allowWeb) {
        saveBrowserSearch(search, outcome: "Could not reuse an existing page or open a tab.", fromPanel: allowLocal)
        if let browser = search.blockedBrowser {
            let name = browser == .chrome ? "Google Chrome" : "Safari"
            return "Check that Workdesk Notifications can control \(name) in System Settings → Privacy & Security → Automation, then try again."
        }
        return "Try again with a Chrome or Safari window open, or copy the link and paste it into your browser."
    }
    let opened = NSWorkspace.shared.open(url)
    saveBrowserSearch(search, outcome: opened ? "Opened the link in the default browser." : "The default browser could not open the link.",
                      fromPanel: allowLocal)
    return opened ? nil : "The default browser could not open the link."
}

struct Alert: Equatable {
    let id: Int64
    let title: String
    let detail: String
    let url: String
    let brief: Bool
    let reason: String
    let kind: String
    let updatedAt: String
    let focusNumber: Int64?
    let activity: String

    var isQueued: Bool { focusNumber == 0 }
    var isWorkdesk: Bool { workdeskLinks.contains(url) }
    var isZulip: Bool { kind == "Zulip" && reason.hasPrefix("zulip_") }
    var activityLines: [String] {
        if isZulip && detail == "Direct message" { return [] }
        return activity.split(separator: "\n").map(String.init)
    }
    var isCommit: Bool {
        guard let parts = URL(string: url)?.pathComponents else { return false }
        return parts.count == 7 && parts[3] == "pull" && parts[5] == "commits"
    }
    var reasonLabel: String {
        switch reason {
        case "zulip_direct": return "Zulip · Personal"
        case "zulip_team": return "Zulip · Team"
        case "zulip_both": return "Zulip · You + team"
        case "zulip_channel": return "Zulip · Channel"
        case "zulip_topic": return "Zulip · Topic"
        case "zulip_mention": return "Zulip · Mention"
        case "review_requested": return "Reviewer · Requested"
        case "assign": return "Assigned to you"
        case "mention": return "Direct @mention"
        case "team_mention": return "Team @mention"
        case "comment": return "Conversation you joined"
        case "contribution": return "Followed PR updated"
        case "author": return "Update on your work"
        case "state_change": return "Status changed"
        case "ci_activity": return "GitHub Actions activity"
        case "security_alert": return "GitHub security alert"
        case "manual", "subscribed": return "Subscribed conversation"
        case "daily_sync", "sync_failed": return "Daily sync"
        case "notification_check_failed": return "Notification checks"
        default: return isWorkdesk ? "Workdesk update" : "GitHub update"
        }
    }

    var reasonStyle: (symbol: String, tint: NSColor, help: String) {
        if isZulip {
            if reason == "zulip_channel" || reason == "zulip_topic" {
                return ("megaphone.fill", zulipTint, reasonLabel)
            }
            let team = reason == "zulip_team" || reason == "zulip_both"
            return (team ? "person.2.fill" : "at", zulipTint, reasonLabel)
        }
        switch reason {
        case "mention":
            return ("at", .systemPink, "GitHub lists a direct mention of your account as the reason for this thread.")
        case "team_mention":
            return ("person.2.fill", .systemBlue, "GitHub lists a mention of a team you belong to as the reason for this thread.")
        case "review_requested":
            return ("eye", .systemPurple, "A review was requested from you or a team you belong to.")
        case "assign":
            return ("person.crop.circle", .systemOrange, "Assigned to you")
        case "contribution":
            return ("bell", .systemTeal, "A pull request you follow changed.")
        case "security_alert", "sync_failed", "notification_check_failed":
            return ("exclamationmark.triangle", .systemOrange, reasonLabel)
        default:
            return ("bell", .secondaryLabelColor, reasonLabel)
        }
    }

    private var githubItem: (type: String, number: String)? {
        guard let address = URL(string: url), address.host == "github.com" else { return nil }
        let parts = address.pathComponents
        guard parts.count >= 5, let number = Int(parts[4]), number > 0 else { return nil }
        return (parts[3], parts[4])
    }

    var prLabel: String? {
        guard let item = githubItem, item.type == "pull" else { return nil }
        return "PR #\(item.number)"
    }

    var zulipChat: (label: String, symbol: String)? {
        guard isZulip else { return nil }
        switch detail {
        case "Direct message", "1:1 DM": return ("1:1 DM", "person.fill")
        case "Group DM": return ("Group DM", "person.2.fill")
        case let name where name.hasPrefix("#"): return ("Channel · " + name, "number")
        default: return ("Private chat", "bubble.left.fill")
        }
    }

    var contextLabel: String {
        if let chat = zulipChat { return chat.label }
        if isWorkdesk { return detail }
        let item: String
        switch githubItem {
        case ("pull", _)?: return detail
        case ("issues", let number)?: item = "Issue #\(number)"
        case ("discussions", let number)?: item = "Discussion #\(number)"
        default: item = kind == "PullRequest" ? "Pull request" : kind == "Thread" ? "" : kind
        }
        return [detail, item].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var openLabel: String {
        if isWorkdesk { return "Open Workdesk" }
        if isZulip { return "Open in Zulip" }
        if isCommit { return "Open commit" }
        if URL(string: url)?.fragment != nil { return "Open comment" }
        if url == "https://github.com/notifications" { return "Open GitHub inbox" }
        return "Open GitHub"
    }
}

private let githubDateFormatter = ISO8601DateFormatter()
private let githubFractionalDateFormatter: ISO8601DateFormatter = {
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions.insert(.withFractionalSeconds)
    return formatter
}()
private let alertTimeFormatter: DateFormatter = {
    let formatter = DateFormatter()
    formatter.dateStyle = .medium
    formatter.timeStyle = .medium
    return formatter
}()
private let zulipTint = NSColor(name: nil) { appearance in
    appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
        ? NSColor(srgbRed: 0.39, green: 0.84, blue: 0.78, alpha: 1)
        : NSColor(srgbRed: 0.02, green: 0.40, blue: 0.38, alpha: 1)
}

private let zulipFill = NSColor(name: nil) { appearance in
    appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
        ? NSColor(srgbRed: 0.12, green: 0.20, blue: 0.21, alpha: 1)
        : NSColor(srgbRed: 0.92, green: 0.975, blue: 0.97, alpha: 1)
}

private let metadataColor = NSColor(name: nil) { appearance in
    let dark = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
    return dark ? NSColor(srgbRed: 0.67, green: 0.71, blue: 0.76, alpha: 1)
                : NSColor(srgbRed: 0.32, green: 0.36, blue: 0.42, alpha: 1)
}

final class AlertStore {
    private let db: OpaquePointer

    init?(path: String) {
        var connection: OpaquePointer?
        guard sqlite3_open_v2(path, &connection, SQLITE_OPEN_READWRITE, nil) == SQLITE_OK,
              let connection else {
            sqlite3_close(connection)
            return nil
        }
        db = connection
        sqlite3_busy_timeout(db, 400)
    }

    deinit { sqlite3_close(db) }

    func opacity() -> Int? {
        var statement: OpaquePointer?
        let sql = "SELECT value FROM settings WHERE key='desktop_alert_opacity'"
        guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(statement) }
        switch sqlite3_step(statement) {
        case SQLITE_ROW:
            if let value = sqlite3_column_text(statement, 0),
               let percent = Int(String(cString: value)), alertOpacityRange.contains(percent) {
                return percent
            }
            return defaultAlertOpacity
        case SQLITE_DONE: return defaultAlertOpacity
        default: return nil
        }
    }

    func setOpacity(_ percent: Int) -> Bool {
        guard alertOpacityRange.contains(percent) else { return false }
        let sql = """
        INSERT INTO settings(key, value) VALUES ('desktop_alert_opacity', ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK else { return false }
        defer { sqlite3_finalize(statement) }
        guard sqlite3_bind_int(statement, 1, Int32(percent)) == SQLITE_OK else { return false }
        return sqlite3_step(statement) == SQLITE_DONE
    }

    func alerts() -> [Alert]? {
        let sql = """
        SELECT id, title, detail, COALESCE(NULLIF(comment_url, ''), NULLIF(commit_url, ''), url),
               mode, reason, kind, updated_at, focus_number, activity
        FROM visible_mac_alerts
        ORDER BY julianday(updated_at) DESC, id DESC
        """
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(statement) }
        func string(_ index: Int32) -> String {
            sqlite3_column_text(statement, index).map { String(cString: $0) } ?? ""
        }
        var cards: [Alert] = []
        while true {
            switch sqlite3_step(statement) {
            case SQLITE_ROW:
                let focusNumber = sqlite3_column_type(statement, 8) == SQLITE_NULL ? nil : sqlite3_column_int64(statement, 8)
                cards.append(Alert(id: sqlite3_column_int64(statement, 0), title: string(1),
                                   detail: string(2), url: string(3), brief: string(4) == "brief",
                                   reason: string(5), kind: string(6), updatedAt: string(7),
                                   focusNumber: focusNumber, activity: string(9)))
            case SQLITE_DONE: return cards
            default: return nil
            }
        }
    }

    func releaseNextQueuedAlert() -> Bool {
        guard sqlite3_exec(db, "BEGIN IMMEDIATE", nil, nil, nil) == SQLITE_OK else { return false }
        var committed = false
        defer { if !committed { sqlite3_exec(db, "ROLLBACK", nil, nil, nil) } }
        let release = """
        UPDATE mac_alerts
        SET focus_number = (SELECT CAST(value AS INTEGER) FROM settings WHERE key='notification_focus_next')
        WHERE id = (SELECT id FROM visible_mac_alerts WHERE focus_number=0
                    ORDER BY julianday(updated_at), id LIMIT 1)
        """
        guard sqlite3_exec(db, release, nil, nil, nil) == SQLITE_OK, sqlite3_changes(db) == 1 else { return false }
        let advance = "UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='notification_focus_next'"
        guard sqlite3_exec(db, advance, nil, nil, nil) == SQLITE_OK else { return false }
        committed = sqlite3_exec(db, "COMMIT", nil, nil, nil) == SQLITE_OK
        return committed
    }

    @discardableResult
    func dismiss(_ ids: [Int64]) -> Bool {
        guard !ids.isEmpty else { return true }
        guard sqlite3_exec(db, "BEGIN IMMEDIATE", nil, nil, nil) == SQLITE_OK else { return false }
        var committed = false
        defer { if !committed { sqlite3_exec(db, "ROLLBACK", nil, nil, nil) } }
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(db, "DELETE FROM mac_alerts WHERE id=?", -1, &statement, nil) == SQLITE_OK else {
            return false
        }
        defer { sqlite3_finalize(statement) }
        for id in ids {
            sqlite3_bind_int64(statement, 1, id)
            guard sqlite3_step(statement) == SQLITE_DONE else { return false }
            sqlite3_reset(statement)
        }
        committed = sqlite3_exec(db, "COMMIT", nil, nil, nil) == SQLITE_OK
        return committed
    }
}

final class AlertButton: NSButton {
    var handler: (() -> Void)?
    @objc private func pressed() { handler?() }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    convenience init(_ title: String, handler: @escaping () -> Void) {
        self.init(frame: .zero)
        self.title = title
        self.handler = handler
        target = self
        action = #selector(pressed)
    }
}

private final class AlertOpacitySlider: NSSlider {
    private(set) var isTrackingMouse = false
    var onMouseUp: (() -> Void)?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    override func mouseDown(with event: NSEvent) {
        isTrackingMouse = true
        defer {
            isTrackingMouse = false
            onMouseUp?()
        }
        super.mouseDown(with: event)
    }
}

final class AlertPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override func animationResizeTime(_ newFrame: NSRect) -> TimeInterval { 0.14 }
}

final class AlertSurface: NSView {
    private let fill: NSColor
    private let radius: CGFloat
    private let outline: NSColor?

    init(fill: NSColor, radius: CGFloat, outline: NSColor? = nil) {
        self.fill = fill
        self.radius = radius
        self.outline = outline
        super.init(frame: .zero)
    }

    required init?(coder: NSCoder) { nil }

    override func draw(_ dirtyRect: NSRect) {
        let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: radius, yRadius: radius)
        fill.setFill()
        path.fill()
        if let outline {
            outline.setStroke()
            path.lineWidth = 1
            path.stroke()
        }
    }
}

final class AlertDocument: NSView {
    override var isFlipped: Bool { true }
}

struct AlertPanelLayout: Codable {
    var topLeft: NSPoint?
    // Keep the last manual size intact while the content grows and shrinks.
    var size: NSSize?
    private var widthOnly: CGFloat?
    private var fixedHeight: Bool?

    var isAutomatic: Bool { fixedHeight != true }

    mutating func toggleHeight(current: NSSize) {
        if size == nil {
            size = current
            widthOnly = nil
        }
        fixedHeight = isAutomatic
    }

    mutating func resize(from initial: NSSize, to final: NSSize) {
        if abs(final.height - initial.height) >= 1 {
            size = final
            widthOnly = nil
            fixedHeight = true
        } else if final.width != initial.width {
            if size == nil { widthOnly = final.width }
            else { size?.width = final.width }
        }
    }

    func frame(in screen: NSRect, contentHeight: CGFloat, minimumSize: NSSize) -> NSRect {
        let width = min(screen.width, max(minimumSize.width, size?.width ?? widthOnly ?? 416))
        let fitted = min(contentHeight, floor(screen.height * 0.5))
        let requested = isAutomatic ? fitted : (size?.height ?? fitted)
        let height = min(screen.height, max(minimumSize.height, requested))
        let left = topLeft?.x ?? screen.maxX - width - 16
        let top = topLeft?.y ?? screen.maxY - 16
        return NSRect(x: min(max(left, screen.minX), screen.maxX - width),
                      y: min(max(top - height, screen.minY), screen.maxY - height),
                      width: width, height: height)
    }
}

final class Controller: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let rowHeight: CGFloat = 116
    private let activityHeight: CGFloat = 19
    private let rowSpacing: CGFloat = 8
    private let headerHeight: CGFloat = 46
    private let store: AlertStore
    private let layoutURL: URL
    private var layout: AlertPanelLayout
    private var applyingFrame = false
    private var resizeStart: NSSize?
    private var pendingMove = false
    private var minimumSize: NSSize { NSSize(width: 340, height: headerHeight + rowHeight + 12) }
    private let panel = AlertPanel(contentRect: NSRect(x: 0, y: 0, width: 416, height: 174),
                                   styleMask: [.titled, .closable, .resizable, .utilityWindow, .nonactivatingPanel, .fullSizeContentView],
                                   backing: .buffered, defer: false)
    private let scroll = NSScrollView()
    private let stack = NSStackView()
    private let sizingButton = AlertButton(frame: .zero)
    private let opacitySlider = AlertOpacitySlider(frame: .zero)
    private let opacityValue = NSTextField(labelWithString: "")
    private var savedOpacity = defaultAlertOpacity
    private var cards: [Alert] = []
    private var expiry: [Int64: TimeInterval] = [:]
    private var nextReplayAt: TimeInterval = 0
    private var idleSince: TimeInterval?
    private var timer: Timer?

    init(store: AlertStore, layoutURL: URL) {
        self.store = store
        self.layoutURL = layoutURL
        let saved = try? Data(contentsOf: layoutURL)
        layout = saved.flatMap { try? JSONDecoder().decode(AlertPanelLayout.self, from: $0) } ?? AlertPanelLayout()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        panel.title = "Workdesk Notifications"
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.delegate = self
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isMovableByWindowBackground = true
        for button in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] {
            panel.standardWindowButton(button)?.isHidden = true
        }

        let surface = NSVisualEffectView()
        surface.material = .popover
        surface.blendingMode = .behindWindow
        surface.state = .active

        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        scroll.drawsBackground = false
        let document = AlertDocument()
        scroll.documentView = document
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = rowSpacing
        stack.edgeInsets = NSEdgeInsets(top: 0, left: 12, bottom: 12, right: 12)
        stack.translatesAutoresizingMaskIntoConstraints = false
        document.translatesAutoresizingMaskIntoConstraints = false
        document.addSubview(stack)
        let header = makeHeader()
        for view in [header, scroll] {
            view.translatesAutoresizingMaskIntoConstraints = false
            surface.addSubview(view)
        }
        NSLayoutConstraint.activate([
            surface.widthAnchor.constraint(greaterThanOrEqualToConstant: minimumSize.width),
            surface.heightAnchor.constraint(greaterThanOrEqualToConstant: minimumSize.height),
            header.leadingAnchor.constraint(equalTo: surface.leadingAnchor),
            header.trailingAnchor.constraint(equalTo: surface.trailingAnchor),
            header.topAnchor.constraint(equalTo: surface.topAnchor),
            header.heightAnchor.constraint(equalToConstant: headerHeight),
            scroll.leadingAnchor.constraint(equalTo: surface.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: surface.trailingAnchor),
            scroll.topAnchor.constraint(equalTo: header.bottomAnchor),
            scroll.bottomAnchor.constraint(equalTo: surface.bottomAnchor),
            document.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
            stack.leadingAnchor.constraint(equalTo: document.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: document.trailingAnchor),
            stack.topAnchor.constraint(equalTo: document.topAnchor),
            stack.bottomAnchor.constraint(equalTo: document.bottomAnchor)
        ])
        panel.contentView = surface
        displayOpacity(savedOpacity)
        refresh()
        let timer = Timer(timeInterval: 0.75, repeats: true) { [weak self] _ in self?.refresh() }
        self.timer = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    private func makeHeader() -> NSView {
        let header = NSView()
        header.toolTip = "Drag to move. Resize vertically to fix the height, or change just the width to keep Auto."
        let title = NSTextField(labelWithString: "Workdesk")
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        let icon = symbol("bell.badge", tint: .systemTeal)
        let clear = AlertButton("Clear all") { [weak self] in self?.dismissAll() }
        clear.isBordered = false
        clear.contentTintColor = metadataColor
        clear.font = .systemFont(ofSize: 11, weight: .medium)
        clear.toolTip = "Dismiss all displayed notification cards"
        sizingButton.isBordered = false
        sizingButton.font = .systemFont(ofSize: 11, weight: .medium)
        sizingButton.imagePosition = .imageLeading
        sizingButton.target = self
        sizingButton.action = #selector(togglePanelHeight)
        updateSizingButton()
        let opacity = makeOpacityControl()
        for view in [icon, title, sizingButton, opacity, clear] {
            view.translatesAutoresizingMaskIntoConstraints = false
            header.addSubview(view)
        }
        NSLayoutConstraint.activate([
            icon.leadingAnchor.constraint(equalTo: header.leadingAnchor, constant: 13),
            icon.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            icon.widthAnchor.constraint(equalToConstant: 17),
            icon.heightAnchor.constraint(equalToConstant: 17),
            title.leadingAnchor.constraint(equalTo: icon.trailingAnchor, constant: 5),
            title.centerYAnchor.constraint(equalTo: icon.centerYAnchor),
            sizingButton.leadingAnchor.constraint(greaterThanOrEqualTo: title.trailingAnchor, constant: 6),
            sizingButton.centerYAnchor.constraint(equalTo: icon.centerYAnchor),
            sizingButton.heightAnchor.constraint(equalToConstant: 26),
            sizingButton.widthAnchor.constraint(equalToConstant: 52),
            opacity.leadingAnchor.constraint(equalTo: sizingButton.trailingAnchor, constant: 8),
            opacity.trailingAnchor.constraint(equalTo: clear.leadingAnchor, constant: -10),
            opacity.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            clear.trailingAnchor.constraint(equalTo: header.trailingAnchor, constant: -13),
            clear.centerYAnchor.constraint(equalTo: icon.centerYAnchor),
            clear.heightAnchor.constraint(equalToConstant: 26)
        ])
        return header
    }

    private func updateSizingButton() {
        let auto = layout.isAutomatic
        sizingButton.title = auto ? "Auto" : "Fixed"
        sizingButton.image = NSImage(systemSymbolName: auto ? "arrow.up.and.down" : "lock.fill",
                                     accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 10, weight: .semibold))
        sizingButton.contentTintColor = auto ? .systemTeal : metadataColor
        sizingButton.toolTip = auto ? "Fit alerts up to half the screen height. Click to restore a fixed height."
                                    : "Height locked. Click to fit the panel to your alerts."
        sizingButton.setAccessibilityLabel(auto ? "Automatic height. Switch to fixed height" :
                                                 "Fixed height. Switch to automatic height")
    }

    @objc private func togglePanelHeight() {
        layout.toggleHeight(current: panel.frame.size)
        updateSizingButton()
        savePanelLayout()
        applyPanelFrame(animated: true)
    }

    private func makeOpacityControl() -> NSView {
        let icon = symbol("circle.lefthalf.filled", tint: metadataColor)
        opacitySlider.minValue = Double(alertOpacityRange.lowerBound)
        opacitySlider.maxValue = Double(alertOpacityRange.upperBound)
        opacitySlider.controlSize = .small
        opacitySlider.isContinuous = true
        opacitySlider.setAccessibilityLabel("Notification opacity")
        opacitySlider.toolTip = "Notification opacity. Lower values show more of the background."
        opacitySlider.target = self
        opacitySlider.action = #selector(opacityChanged(_:))
        opacitySlider.onMouseUp = { [weak self] in self?.saveOpacity() }

        opacityValue.font = .monospacedDigitSystemFont(ofSize: 11, weight: .medium)
        opacityValue.textColor = metadataColor
        opacityValue.alignment = .right
        opacityValue.setAccessibilityElement(false)
        let controls = NSStackView(views: [icon, opacitySlider, opacityValue])
        controls.orientation = .horizontal
        controls.alignment = .centerY
        controls.spacing = 5
        let preferredWidth = opacitySlider.widthAnchor.constraint(equalToConstant: 76)
        preferredWidth.priority = .defaultLow
        opacitySlider.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        NSLayoutConstraint.activate([
            icon.widthAnchor.constraint(equalToConstant: 13),
            icon.heightAnchor.constraint(equalToConstant: 13),
            opacitySlider.widthAnchor.constraint(greaterThanOrEqualToConstant: 44),
            preferredWidth,
            opacityValue.widthAnchor.constraint(equalToConstant: 35)
        ])
        return controls
    }

    private func previewOpacity(_ percent: Int) {
        panel.alphaValue = CGFloat(percent) / 100
        opacityValue.stringValue = "\(percent)%"
    }

    private func displayOpacity(_ percent: Int) {
        opacitySlider.integerValue = percent
        previewOpacity(percent)
    }

    @objc private func opacityChanged(_ slider: NSSlider) {
        previewOpacity(slider.integerValue)
        if !opacitySlider.isTrackingMouse { saveOpacity() }
    }

    private func saveOpacity() {
        let percent = opacitySlider.integerValue
        guard percent != savedOpacity else { return }
        if store.setOpacity(percent) {
            savedOpacity = percent
            opacityValue.toolTip = nil
        } else {
            savedOpacity = store.opacity() ?? savedOpacity
            displayOpacity(savedOpacity)
            opacityValue.toolTip = "Couldn’t save opacity. Try again."
            NSSound.beep()
        }
    }

    private func symbol(_ name: String, tint: NSColor) -> NSImageView {
        let view = NSImageView()
        view.image = NSImage(systemSymbolName: name, accessibilityDescription: nil)
        view.contentTintColor = tint
        view.setAccessibilityElement(false)
        return view
    }

    private func refresh() {
        // Wait for the drag to finish before fitting to a different display.
        if pendingMove {
            guard NSEvent.pressedMouseButtons & 1 == 0 else { return }
            pendingMove = false
            if panel.isVisible { applyPanelFrame() }
        }
        if !opacitySlider.isTrackingMouse, let opacity = store.opacity(), opacity != savedOpacity {
            savedOpacity = opacity
            displayOpacity(opacity)
        }
        guard var next = store.alerts() else { return }
        let now = ProcessInfo.processInfo.systemUptime
        if next.contains(where: \.isQueued) {
            if now >= nextReplayAt, store.releaseNextQueuedAlert() {
                nextReplayAt = now + 1.5
                if let updated = store.alerts() { next = updated }
            }
        } else {
            nextReplayAt = 0
        }
        let waitingForReplay = next.contains(where: \.isQueued)
        next.removeAll(where: \.isQueued)
        let briefIDs = Set(next.filter { $0.brief }.map { $0.id })
        expiry = expiry.filter { briefIDs.contains($0.key) }
        for id in briefIDs where expiry[id] == nil { expiry[id] = now + 8 }
        let expired = Set(expiry.filter { $0.value <= now }.keys)
        if !expired.isEmpty, store.dismiss(Array(expired)) {
            next.removeAll { expired.contains($0.id) }
        }
        if next.isEmpty {
            panel.orderOut(nil)
            if waitingForReplay {
                idleSince = nil
            } else {
                if let idleSince, now - idleSince > 10 { NSApp.terminate(nil) }
                if idleSince == nil { idleSince = now }
            }
        } else {
            idleSince = nil
        }
        guard next != cards else { return }
        cards = next
        for child in stack.arrangedSubviews {
            stack.removeArrangedSubview(child)
            child.removeFromSuperview()
        }
        for card in cards {
            let row = rowView(for: card)
            stack.addArrangedSubview(row)
            row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24).isActive = true
        }
        guard !cards.isEmpty else { return }
        let wasVisible = panel.isVisible
        applyPanelFrame(animated: wasVisible)
        panel.contentView?.layoutSubtreeIfNeeded()
        scroll.contentView.scroll(to: .zero)
        scroll.reflectScrolledClipView(scroll.contentView)
        if !wasVisible { panel.orderFrontRegardless() }
    }

    private func applyPanelFrame(animated: Bool = false) {
        guard !panel.inLiveResize else { return }
        let savedScreen = layout.topLeft.flatMap { point in
            NSScreen.screens.first { $0.frame.contains(NSPoint(x: point.x + 1, y: point.y - 1)) }
        }
        let screen = savedScreen ?? (panel.isVisible ? panel.screen : nil) ?? NSScreen.main
        let visible = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 800, height: 600)
        let contentHeight = cards.reduce(CGFloat(0)) { $0 + height(for: $1) }
            + CGFloat(max(cards.count - 1, 0)) * rowSpacing + 12
        let target = layout.frame(in: visible, contentHeight: headerHeight + contentHeight, minimumSize: minimumSize)
        guard target != panel.frame else { return }
        let animate = animated && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        applyingFrame = true
        panel.setFrame(target, display: true, animate: animate)
        applyingFrame = false
    }

    func applicationDidChangeScreenParameters(_ notification: Notification) {
        if panel.isVisible { applyPanelFrame() }
    }

    func windowDidMove(_ notification: Notification) {
        guard panel.isVisible, !panel.inLiveResize, !applyingFrame else { return }
        savePanelPosition()
        pendingMove = true
    }

    func windowWillStartLiveResize(_ notification: Notification) {
        resizeStart = panel.frame.size
    }

    func windowDidEndLiveResize(_ notification: Notification) {
        guard let start = resizeStart else { return }
        resizeStart = nil
        layout.resize(from: start, to: panel.frame.size)
        updateSizingButton()
        savePanelPosition()
        applyPanelFrame()
    }

    private func savePanelPosition() {
        layout.topLeft = NSPoint(x: panel.frame.minX, y: panel.frame.maxY)
        savePanelLayout()
    }

    private func savePanelLayout() {
        if let data = try? JSONEncoder().encode(layout) {
            try? data.write(to: layoutURL, options: .atomic)
        }
    }

    private func height(for card: Alert) -> CGFloat {
        rowHeight + CGFloat(card.activityLines.count) * activityHeight
    }

    private func rowView(for card: Alert) -> NSView {
        let row = AlertSurface(fill: card.isZulip ? zulipFill : .controlBackgroundColor, radius: 13,
                               outline: card.isZulip ? zulipTint.withAlphaComponent(0.3) : .separatorColor)
        let style = card.reasonStyle
        let badge = AlertSurface(fill: style.tint.withAlphaComponent(0.14), radius: 7)
        badge.toolTip = style.help
        let glyph = symbol(style.symbol, tint: style.tint)
        let reason = NSTextField(labelWithString: card.reasonLabel)
        if card.isZulip { reason.textColor = zulipTint }
        reason.font = .systemFont(ofSize: 11, weight: .semibold)
        reason.lineBreakMode = .byTruncatingTail
        reason.toolTip = style.help
        for view in [glyph, reason] {
            view.translatesAutoresizingMaskIntoConstraints = false
            badge.addSubview(view)
        }

        let date = githubDateFormatter.date(from: card.updatedAt) ?? githubFractionalDateFormatter.date(from: card.updatedAt)
        let time = NSTextField(labelWithString: date.map(alertTimeFormatter.string(from:)) ?? "Time unavailable")
        time.toolTip = time.stringValue
        time.font = .systemFont(ofSize: 10)
        time.textColor = metadataColor
        time.alignment = .right
        time.setContentCompressionResistancePriority(.required, for: .horizontal)
        if date != nil { time.setAccessibilityLabel("Updated " + time.stringValue) }

        let heading = NSMutableAttributedString()
        let prLabel = card.prLabel
        if let label = prLabel {
            heading.append(NSAttributedString(string: label + "  ", attributes: [
                .font: NSFont.monospacedDigitSystemFont(ofSize: 15, weight: .bold),
                .foregroundColor: NSColor.systemBlue
            ]))
        }
        heading.append(NSAttributedString(string: card.title, attributes: [
            .font: NSFont.systemFont(ofSize: 15, weight: .semibold),
            .foregroundColor: NSColor.labelColor
        ]))
        let title = AlertButton(heading.string) { [weak self] in self?.open(card) }
        title.isBordered = false
        title.alignment = .left
        let keepBothEnds = prLabel != nil || card.isZulip
        title.cell?.wraps = !keepBothEnds
        title.lineBreakMode = keepBothEnds ? .byTruncatingMiddle : .byTruncatingTail
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        title.attributedTitle = heading
        title.toolTip = heading.string + "\n" + card.openLabel
        title.setAccessibilityLabel("Open " + heading.string)

        let detail = NSTextField(labelWithString: card.contextLabel)
        detail.font = .systemFont(ofSize: 11)
        detail.lineBreakMode = .byTruncatingTail
        detail.textColor = metadataColor
        detail.toolTip = card.contextLabel
        let open = AlertButton(card.openLabel + " ↗") { [weak self] in self?.open(card) }
        open.isBordered = false
        open.font = .systemFont(ofSize: 11, weight: .semibold)
        open.contentTintColor = card.isZulip ? zulipTint : .linkColor
        open.setContentCompressionResistancePriority(.required, for: .horizontal)
        let close = AlertButton("×") { [weak self] in
            self?.store.dismiss([card.id])
            self?.refresh()
        }
        close.isBordered = false
        close.image = NSImage(systemSymbolName: "xmark", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 10, weight: .semibold))
        close.imagePosition = .imageOnly
        close.contentTintColor = .secondaryLabelColor
        close.setAccessibilityLabel("Dismiss " + heading.string)
        close.toolTip = "Dismiss this notification"
        for view in [badge, time, title, detail, open, close] {
            view.translatesAutoresizingMaskIntoConstraints = false
            row.addSubview(view)
        }
        var detailLeading = detail.leadingAnchor.constraint(equalTo: title.leadingAnchor)
        if let chat = card.zulipChat {
            let icon = symbol(chat.symbol, tint: zulipTint)
            icon.translatesAutoresizingMaskIntoConstraints = false
            row.addSubview(icon)
            NSLayoutConstraint.activate([
                icon.leadingAnchor.constraint(equalTo: title.leadingAnchor),
                icon.centerYAnchor.constraint(equalTo: detail.centerYAnchor),
                icon.widthAnchor.constraint(equalToConstant: 14),
                icon.heightAnchor.constraint(equalToConstant: 14)
            ])
            detailLeading = detail.leadingAnchor.constraint(equalTo: icon.trailingAnchor, constant: 5)
            detail.font = .systemFont(ofSize: 12, weight: .semibold)
            detail.textColor = zulipTint
        }
        for (index, line) in card.activityLines.enumerated() {
            let activity = NSTextField(labelWithString: line)
            activity.font = .systemFont(ofSize: 11, weight: .semibold)
            activity.textColor = card.isCommit && index > 0 ? .secondaryLabelColor : .labelColor
            activity.lineBreakMode = .byTruncatingTail
            activity.toolTip = card.activity
            activity.translatesAutoresizingMaskIntoConstraints = false
            row.addSubview(activity)
            NSLayoutConstraint.activate([
                activity.leadingAnchor.constraint(equalTo: title.leadingAnchor),
                activity.trailingAnchor.constraint(equalTo: title.trailingAnchor),
                activity.topAnchor.constraint(equalTo: title.bottomAnchor, constant: CGFloat(index) * activityHeight),
                activity.heightAnchor.constraint(equalToConstant: activityHeight)
            ])
        }
        let left = row.leadingAnchor
        var badgeLeading = badge.leadingAnchor.constraint(equalTo: left, constant: 13)
        if let number = card.focusNumber {
            let sequence = NSTextField(labelWithString: "#\(number)")
            sequence.font = .monospacedDigitSystemFont(ofSize: 11, weight: .semibold)
            sequence.textColor = .systemTeal
            sequence.toolTip = "Focus Mode replay order"
            sequence.setAccessibilityLabel("Focus Mode notification \(number)")
            sequence.setContentCompressionResistancePriority(.required, for: .horizontal)
            sequence.translatesAutoresizingMaskIntoConstraints = false
            row.addSubview(sequence)
            NSLayoutConstraint.activate([
                sequence.leadingAnchor.constraint(equalTo: left, constant: 13),
                sequence.centerYAnchor.constraint(equalTo: badge.centerYAnchor)
            ])
            badgeLeading = badge.leadingAnchor.constraint(equalTo: sequence.trailingAnchor, constant: 8)
        }
        NSLayoutConstraint.activate([
            row.heightAnchor.constraint(equalToConstant: height(for: card)),
            badgeLeading,
            badge.centerYAnchor.constraint(equalTo: close.centerYAnchor),
            badge.heightAnchor.constraint(equalToConstant: 23),
            badge.trailingAnchor.constraint(lessThanOrEqualTo: time.leadingAnchor, constant: -8),
            glyph.leadingAnchor.constraint(equalTo: badge.leadingAnchor, constant: 7),
            glyph.centerYAnchor.constraint(equalTo: badge.centerYAnchor),
            glyph.widthAnchor.constraint(equalToConstant: 12),
            glyph.heightAnchor.constraint(equalToConstant: 12),
            reason.leadingAnchor.constraint(equalTo: glyph.trailingAnchor, constant: 5),
            reason.trailingAnchor.constraint(equalTo: badge.trailingAnchor, constant: -7),
            reason.centerYAnchor.constraint(equalTo: badge.centerYAnchor),
            time.trailingAnchor.constraint(equalTo: close.leadingAnchor, constant: -8),
            time.centerYAnchor.constraint(equalTo: close.centerYAnchor),
            close.trailingAnchor.constraint(equalTo: row.trailingAnchor, constant: -12),
            close.topAnchor.constraint(equalTo: row.topAnchor, constant: 6),
            close.widthAnchor.constraint(equalToConstant: 28),
            close.heightAnchor.constraint(equalToConstant: 28),
            title.leadingAnchor.constraint(equalTo: left, constant: 13),
            title.trailingAnchor.constraint(equalTo: close.trailingAnchor),
            title.topAnchor.constraint(equalTo: close.bottomAnchor),
            title.heightAnchor.constraint(equalToConstant: 39),
            detailLeading,
            detail.trailingAnchor.constraint(lessThanOrEqualTo: open.leadingAnchor, constant: -8),
            detail.centerYAnchor.constraint(equalTo: open.centerYAnchor),
            open.trailingAnchor.constraint(equalTo: close.trailingAnchor),
            open.heightAnchor.constraint(equalToConstant: 24),
            open.bottomAnchor.constraint(equalTo: row.bottomAnchor, constant: -10)
        ])
        return row
    }

    private func open(_ card: Alert) {
        let workspace = NSWorkspace.shared
        if card.isZulip, let web = URL(string: card.url),
           let (target, app) = zulipDestination(web, handlers: { workspace.urlsForApplications(toOpen: $0) }) {
            workspace.open([target], withApplicationAt: app, configuration: .init()) { [weak self] _, error in
                if error != nil { DispatchQueue.main.async { self?.openInBrowser(card) } }
            }
            return
        }
        openInBrowser(card)
    }

    private func openInBrowser(_ card: Alert) {
        let value = card.url
        let zulip = card.isZulip && value.hasPrefix("https://") && URL(string: value)?.fragment?.hasPrefix("narrow/") == true
        guard let message = openWorkdeskLink(value, allowLocal: true, allowWeb: zulip) else { return }
        let alert = NSAlert()
        alert.messageText = "Couldn’t open this link"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Copy Link")
        if #available(macOS 14.0, *) {
            NSApp.activate()
        } else {
            NSApp.activate(ignoringOtherApps: true)
        }
        if alert.runModal() == .alertSecondButtonReturn {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(value, forType: .string)
        }
    }

    private func dismissAll() {
        store.dismiss(cards.map { $0.id })
        refresh()
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        dismissAll()
        return false
    }
}

#if PANEL_LAYOUT_TESTS
try testAlertPanelLayout()
#else
let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let arguments = CommandLine.arguments
if arguments.count == 4, ["--open-github-link", "--open-web-link"].contains(arguments[1]) {
    guard openWorkdeskLink(arguments[2], allowWeb: arguments[1] == "--open-web-link") == nil else { exit(1) }
    do {
        try Data().write(to: URL(fileURLWithPath: arguments[3]), options: .atomic)
        exit(0)
    } catch {
        exit(1)
    }
}
guard arguments.count == 2 else { exit(1) }
let panelFolder = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
let lock = Darwin.open(panelFolder.appendingPathComponent("panel.lock").path, O_RDWR | O_CREAT, S_IRUSR | S_IWUSR)
guard lock >= 0, flock(lock, LOCK_EX | LOCK_NB) == 0, let store = AlertStore(path: arguments[1]) else { exit(1) }
let controller = Controller(store: store, layoutURL: panelFolder.appendingPathComponent("panel-layout.json"))
application.delegate = controller
application.run()
#endif
