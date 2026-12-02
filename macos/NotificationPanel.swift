import AppKit
import SQLite3

private let workdeskLinks = ["http://127.0.0.1:8765/", "http://127.0.0.1:8765/?view=notifications"]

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

private enum ExistingBrowserTab {
    // Match the conversation, ignoring query parameters, fragments and PR subpages.
    static func pageKey(_ address: String) -> String? {
        guard let parts = URLComponents(string: address), parts.user == nil, parts.password == nil else { return nil }
        let host = parts.host?.lowercased() ?? ""
        let path = parts.percentEncodedPath
        if parts.scheme == "http", parts.port == 8765, ["127.0.0.1", "localhost", "[::1]", "::1"].contains(host),
           path.isEmpty || path == "/" {
            return "workdesk"
        }
        guard parts.scheme == "https", host == "github.com", parts.port == nil else { return nil }
        let segments = path.lowercased().split(separator: "/")
        if segments.count >= 4, ["pull", "issues", "discussions"].contains(segments[2]),
           segments[3].range(of: "^[1-9][0-9]*$", options: .regularExpression) != nil {
            let isConversation = segments.count == 4
            let isPRSubpage = segments.count > 4 && segments[2] == "pull"
                && ["files", "changes", "commits", "checks", "activity"].contains(segments[4])
            if isConversation || isPRSubpage { return segments.prefix(4).joined(separator: "/") }
        }
        // Standalone commits and other GitHub pages match only their own path.
        return path.isEmpty ? "/" : path
    }

    static func candidates(_ tabs: [BrowserTab], for address: String) -> [BrowserTab] {
        guard let key = pageKey(address) else { return [] }
        let matching = tabs.filter { pageKey($0.address) == key }
        return matching.filter { $0.address == address } + matching.filter { $0.address != address }
    }

    static func focus(_ url: URL) -> Bool {
        let address = url.absoluteString
        guard pageKey(address) != nil else { return false }
        let workspace = NSWorkspace.shared
        let running = Set(workspace.runningApplications.compactMap(\.bundleIdentifier))
        var browsers = Browser.allCases.filter { running.contains($0.rawValue) }
        if let front = workspace.frontmostApplication?.bundleIdentifier,
           let browser = Browser(rawValue: front), let position = browsers.firstIndex(of: browser) {
            browsers.remove(at: position)
            browsers.insert(browser, at: 0)
        }
        for browser in browsers {
            for tab in candidates(tabs(in: browser), for: address) {
                if select(tab, in: browser, destination: address) { return true }
            }
        }
        return false
    }

    private static func execute(_ source: String) -> NSAppleEventDescriptor? {
        guard let script = NSAppleScript(source: source) else { return nil }
        var error: NSDictionary?
        let result = script.executeAndReturnError(&error)
        return error == nil ? result : nil
    }

    static func listScript(_ browser: Browser) -> String {
        """
        set tabsFound to {}
        if application id "\(browser.rawValue)" is not running then return tabsFound
        tell application id "\(browser.rawValue)"
            with timeout of 4 seconds
                repeat with browserWindow in every window
                    try
                        set windowID to (id of browserWindow) as text
                        set addresses to URL of every tab of browserWindow
                        repeat with tabIndex from 1 to (count of addresses)
                            set tabAddress to item tabIndex of addresses
                            if tabAddress is not missing value then set end of tabsFound to {windowID, tabIndex as integer, tabAddress}
                        end repeat
                    end try
                end repeat
            end timeout
        end tell
        return tabsFound
        """
    }

    private static func tabs(in browser: Browser) -> [BrowserTab] {
        guard let result = execute(listScript(browser)), result.numberOfItems > 0 else { return [] }
        return (1...result.numberOfItems).compactMap { offset in
            guard let tab = result.atIndex(offset), let windowID = tab.atIndex(1)?.stringValue,
                  let index = tab.atIndex(2)?.int32Value, index > 0,
                  let address = tab.atIndex(3)?.stringValue else { return nil }
            return BrowserTab(windowID: windowID, index: Int(index), address: address)
        }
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
        guard let numericID = Int(tab.windowID), numericID >= 0 else { return nil }
        let windowID = browser == .safari ? String(numericID) : quote(tab.windowID)
        let makeCurrent = browser == .safari ? "set current tab of matchedWindow to matchedTab"
            : "set active tab index of matchedWindow to \(tab.index)"
        return """
        if application id "\(browser.rawValue)" is not running then return false
        tell application id "\(browser.rawValue)"
            with timeout of 4 seconds
                set matchedWindow to window id \(windowID)
                set matchedTab to tab \(tab.index) of matchedWindow
                considering case
                    if (URL of matchedTab) is not \(quote(tab.address)) then return false
                end considering
                \(makeCurrent)
                try
                    set \(browser.minimizedProperty) of matchedWindow to false
                end try
                set index of matchedWindow to 1
                considering case
                    set currentAddress to URL of matchedTab
                    if currentAddress is not \(quote(tab.address)) then return false
                    if currentAddress is not \(quote(destination)) then set URL of matchedTab to \(quote(destination))
                end considering
                try
                    activate
                end try
                return true
            end timeout
        end tell
        """
    }

    private static func select(_ tab: BrowserTab, in browser: Browser, destination: String) -> Bool {
        guard let script = selectScript(tab, in: browser, destination: destination) else { return false }
        return execute(script)?.booleanValue == true
    }
}

@discardableResult
private func openWorkdeskLink(_ value: String, allowLocal: Bool = false) -> Bool {
    guard let url = URL(string: value), let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
          parts.user == nil, parts.password == nil else { return false }
    let github = parts.scheme == "https" && parts.host?.lowercased() == "github.com" && parts.port == nil
    guard github || (allowLocal && workdeskLinks.contains(value)) else { return false }
    return ExistingBrowserTab.focus(url) || NSWorkspace.shared.open(url)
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

    var isWorkdesk: Bool { workdeskLinks.contains(url) }
    var reasonLabel: String {
        switch reason {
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

    var contextLabel: String {
        if isWorkdesk { return detail }
        let segments = URL(string: url)?.pathComponents.dropFirst() ?? []
        let item: String
        if segments.count == 4, let number = segments.last, Int(number) != nil {
            switch segments[segments.startIndex + 2] {
            case "pull": item = "PR #\(number)"
            case "issues": item = "Issue #\(number)"
            case "discussions": item = "Discussion #\(number)"
            default: item = kind
            }
        } else {
            item = kind == "PullRequest" ? "Pull request" : kind == "Thread" ? "" : kind
        }
        return [detail, item].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var openLabel: String {
        if isWorkdesk { return "Open Workdesk" }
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
    formatter.timeStyle = .short
    formatter.doesRelativeDateFormatting = true
    return formatter
}()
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

    func alerts() -> [Alert]? {
        let sql = """
        SELECT id, title, detail, COALESCE(NULLIF(comment_url, ''), url), mode, reason, kind, updated_at
        FROM visible_mac_alerts
        ORDER BY id DESC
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
                cards.append(Alert(id: sqlite3_column_int64(statement, 0), title: string(1),
                                   detail: string(2), url: string(3), brief: string(4) == "brief",
                                   reason: string(5), kind: string(6), updatedAt: string(7)))
            case SQLITE_DONE: return cards
            default: return nil
            }
        }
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

final class AlertPanel: NSPanel {
    override var canBecomeKey: Bool { true }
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

final class Controller: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let rowHeight: CGFloat = 116
    private let rowSpacing: CGFloat = 8
    private let headerHeight: CGFloat = 46
    private let store: AlertStore
    private let panel = AlertPanel(contentRect: NSRect(x: 0, y: 0, width: 390, height: 140),
                                   styleMask: [.titled, .closable, .utilityWindow, .nonactivatingPanel, .fullSizeContentView],
                                   backing: .buffered, defer: false)
    private let scroll = NSScrollView()
    private let stack = NSStackView()
    private var cards: [Alert] = []
    private var expiry: [Int64: TimeInterval] = [:]
    private var idleSince: TimeInterval?
    private var timer: Timer?

    init(store: AlertStore) { self.store = store }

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
        refresh()
        let timer = Timer(timeInterval: 0.75, repeats: true) { [weak self] _ in self?.refresh() }
        self.timer = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    private func makeHeader() -> NSView {
        let header = NSView()
        let title = NSTextField(labelWithString: "Workdesk")
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        let icon = symbol("bell.badge", tint: .systemTeal)
        let clear = AlertButton("Clear all") { [weak self] in self?.dismissAll() }
        clear.isBordered = false
        clear.contentTintColor = metadataColor
        clear.font = .systemFont(ofSize: 11, weight: .medium)
        clear.toolTip = "Dismiss all displayed notification cards"
        for view in [icon, title, clear] {
            view.translatesAutoresizingMaskIntoConstraints = false
            header.addSubview(view)
        }
        NSLayoutConstraint.activate([
            icon.leadingAnchor.constraint(equalTo: header.leadingAnchor, constant: 19),
            icon.centerYAnchor.constraint(equalTo: header.centerYAnchor),
            icon.widthAnchor.constraint(equalToConstant: 17),
            icon.heightAnchor.constraint(equalToConstant: 17),
            title.leadingAnchor.constraint(equalTo: icon.trailingAnchor, constant: 8),
            title.centerYAnchor.constraint(equalTo: icon.centerYAnchor),
            clear.trailingAnchor.constraint(equalTo: header.trailingAnchor, constant: -19),
            clear.centerYAnchor.constraint(equalTo: icon.centerYAnchor),
            clear.heightAnchor.constraint(equalToConstant: 26)
        ])
        return header
    }

    private func symbol(_ name: String, tint: NSColor) -> NSImageView {
        let view = NSImageView()
        view.image = NSImage(systemSymbolName: name, accessibilityDescription: nil)
        view.contentTintColor = tint
        view.setAccessibilityElement(false)
        return view
    }

    private func refresh() {
        guard var next = store.alerts() else { return }
        let now = ProcessInfo.processInfo.systemUptime
        let briefIDs = Set(next.filter { $0.brief }.map { $0.id })
        expiry = expiry.filter { briefIDs.contains($0.key) }
        for id in briefIDs where expiry[id] == nil { expiry[id] = now + 8 }
        let expired = Set(expiry.filter { $0.value <= now }.keys)
        if !expired.isEmpty, store.dismiss(Array(expired)) {
            next.removeAll { expired.contains($0.id) }
        }
        if next.isEmpty {
            panel.orderOut(nil)
            if let idleSince, now - idleSince > 10 { NSApp.terminate(nil) }
            if idleSince == nil { idleSince = now }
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
        let visible = panel.screen?.visibleFrame ?? NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 800, height: 600)
        let contentHeight = CGFloat(cards.count) * rowHeight + CGFloat(cards.count - 1) * rowSpacing + 12
        let height = headerHeight + min(contentHeight, min(520, visible.height - headerHeight - 48))
        let wasVisible = panel.isVisible
        let old = panel.frame
        panel.setContentSize(NSSize(width: 416, height: max(headerHeight + rowHeight, height)))
        let top = wasVisible ? min(visible.maxY - 16, old.maxY) : visible.maxY - 16
        panel.setFrameOrigin(NSPoint(x: wasVisible ? old.minX : visible.maxX - panel.frame.width - 16,
                                     y: max(visible.minY, top - panel.frame.height)))
        panel.contentView?.layoutSubtreeIfNeeded()
        scroll.contentView.scroll(to: .zero)
        scroll.reflectScrolledClipView(scroll.contentView)
        if !wasVisible { panel.orderFrontRegardless() }
    }

    private func rowView(for card: Alert) -> NSView {
        let row = AlertSurface(fill: .controlBackgroundColor, radius: 13, outline: .separatorColor)
        let style = card.reasonStyle
        let badge = AlertSurface(fill: style.tint.withAlphaComponent(0.14), radius: 7)
        badge.toolTip = style.help
        let glyph = symbol(style.symbol, tint: style.tint)
        let reason = NSTextField(labelWithString: card.reasonLabel)
        reason.font = .systemFont(ofSize: 11, weight: .semibold)
        reason.lineBreakMode = .byTruncatingTail
        reason.toolTip = style.help
        for view in [glyph, reason] {
            view.translatesAutoresizingMaskIntoConstraints = false
            badge.addSubview(view)
        }

        let date = githubDateFormatter.date(from: card.updatedAt) ?? githubFractionalDateFormatter.date(from: card.updatedAt)
        let time = NSTextField(labelWithString: date.map(alertTimeFormatter.string(from:)) ?? "")
        time.font = .systemFont(ofSize: 10)
        time.textColor = metadataColor
        time.alignment = .right
        time.setContentCompressionResistancePriority(.required, for: .horizontal)
        if date != nil { time.setAccessibilityLabel("Updated " + time.stringValue) }

        let title = AlertButton(card.title) { [weak self] in self?.open(card.url) }
        title.isBordered = false
        title.alignment = .left
        title.cell?.wraps = true
        title.lineBreakMode = .byTruncatingTail
        title.attributedTitle = NSAttributedString(string: card.title, attributes: [
            .font: NSFont.systemFont(ofSize: 15, weight: .semibold),
            .foregroundColor: NSColor.labelColor
        ])
        title.toolTip = card.title + "\n" + card.openLabel
        title.setAccessibilityLabel("Open " + card.title)

        let detail = NSTextField(labelWithString: card.contextLabel)
        detail.font = .systemFont(ofSize: 11)
        detail.lineBreakMode = .byTruncatingTail
        detail.textColor = metadataColor
        detail.toolTip = card.contextLabel
        let open = AlertButton(card.openLabel + " ↗") { [weak self] in self?.open(card.url) }
        open.isBordered = false
        open.font = .systemFont(ofSize: 11, weight: .semibold)
        open.contentTintColor = .linkColor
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
        close.setAccessibilityLabel("Dismiss " + card.title)
        close.toolTip = "Dismiss this notification"
        for view in [badge, time, title, detail, open, close] {
            view.translatesAutoresizingMaskIntoConstraints = false
            row.addSubview(view)
        }
        NSLayoutConstraint.activate([
            row.heightAnchor.constraint(equalToConstant: rowHeight),
            badge.leadingAnchor.constraint(equalTo: row.leadingAnchor, constant: 13),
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
            title.leadingAnchor.constraint(equalTo: badge.leadingAnchor),
            title.trailingAnchor.constraint(equalTo: close.trailingAnchor),
            title.topAnchor.constraint(equalTo: close.bottomAnchor),
            title.heightAnchor.constraint(equalToConstant: 39),
            detail.leadingAnchor.constraint(equalTo: badge.leadingAnchor),
            detail.trailingAnchor.constraint(lessThanOrEqualTo: open.leadingAnchor, constant: -8),
            detail.centerYAnchor.constraint(equalTo: open.centerYAnchor),
            open.trailingAnchor.constraint(equalTo: close.trailingAnchor),
            open.heightAnchor.constraint(equalToConstant: 24),
            open.bottomAnchor.constraint(equalTo: row.bottomAnchor, constant: -10)
        ])
        return row
    }

    private func open(_ value: String) {
        openWorkdeskLink(value, allowLocal: true)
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

let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let arguments = CommandLine.arguments
if arguments.count == 3, arguments[1] == "--open-github-link" {
    exit(openWorkdeskLink(arguments[2]) ? 0 : 1)
}
guard arguments.count == 2, let store = AlertStore(path: arguments[1]) else { exit(1) }
let controller = Controller(store: store)
application.delegate = controller
application.run()
