import AppKit
import SQLite3

struct Alert: Equatable {
    let id: Int64
    let title: String
    let detail: String
    let url: String
    let brief: Bool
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
        SELECT id, title, detail, url, mode FROM visible_mac_alerts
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
                                   detail: string(2), url: string(3), brief: string(4) == "brief"))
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

final class Controller: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let store: AlertStore
    private let panel = AlertPanel(contentRect: NSRect(x: 0, y: 0, width: 390, height: 140),
                                   styleMask: [.titled, .closable, .utilityWindow, .nonactivatingPanel],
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
        panel.standardWindowButton(.closeButton)?.toolTip = "Dismiss all visible cards"

        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        let document = NSView()
        scroll.documentView = document
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 0
        stack.translatesAutoresizingMaskIntoConstraints = false
        document.translatesAutoresizingMaskIntoConstraints = false
        document.addSubview(stack)
        NSLayoutConstraint.activate([
            document.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
            stack.leadingAnchor.constraint(equalTo: document.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: document.trailingAnchor),
            stack.topAnchor.constraint(equalTo: document.topAnchor),
            stack.bottomAnchor.constraint(equalTo: document.bottomAnchor)
        ])
        panel.contentView = scroll
        refresh()
        let timer = Timer(timeInterval: 0.75, repeats: true) { [weak self] _ in self?.refresh() }
        self.timer = timer
        RunLoop.main.add(timer, forMode: .common)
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
            row.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        }
        guard !cards.isEmpty else { return }
        let visible = panel.screen?.visibleFrame ?? NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 800, height: 600)
        let height = min(CGFloat(cards.count) * 75, min(520, visible.height - 70))
        let wasVisible = panel.isVisible
        let old = panel.frame
        panel.setContentSize(NSSize(width: 390, height: max(75, height)))
        let top = wasVisible ? min(visible.maxY - 16, old.maxY) : visible.maxY - 16
        panel.setFrameOrigin(NSPoint(x: wasVisible ? old.minX : visible.maxX - panel.frame.width - 16,
                                     y: max(visible.minY, top - panel.frame.height)))
        scroll.layoutSubtreeIfNeeded()
        if let document = scroll.documentView {
            scroll.contentView.scroll(to: NSPoint(x: 0, y: document.isFlipped ? 0 : max(0, document.bounds.height - scroll.contentView.bounds.height)))
            scroll.reflectScrolledClipView(scroll.contentView)
        }
        if !wasVisible { panel.orderFrontRegardless() }
    }

    private func rowView(for card: Alert) -> NSView {
        let row = NSView()
        let open = AlertButton(card.title) { [weak self] in self?.open(card.url) }
        open.isBordered = false
        open.alignment = .left
        open.lineBreakMode = .byTruncatingTail
        open.font = .systemFont(ofSize: 14, weight: .semibold)
        open.contentTintColor = .linkColor
        open.toolTip = card.title + "\nOpen in browser"
        open.setAccessibilityLabel("Open " + card.title)

        let detail = NSTextField(labelWithString: card.detail)
        detail.lineBreakMode = .byTruncatingTail
        detail.textColor = .secondaryLabelColor
        let close = AlertButton("×") { [weak self] in
            self?.store.dismiss([card.id])
            self?.refresh()
        }
        close.isBordered = false
        close.font = .systemFont(ofSize: 19)
        close.setAccessibilityLabel("Dismiss " + card.title)
        close.toolTip = "Dismiss this notification"
        let separator = NSBox()
        separator.boxType = .separator
        for view in [open, detail, close, separator] {
            view.translatesAutoresizingMaskIntoConstraints = false
            row.addSubview(view)
        }
        NSLayoutConstraint.activate([
            row.heightAnchor.constraint(equalToConstant: 75),
            open.leadingAnchor.constraint(equalTo: row.leadingAnchor, constant: 14),
            open.trailingAnchor.constraint(equalTo: close.leadingAnchor, constant: -8),
            open.topAnchor.constraint(equalTo: row.topAnchor, constant: 9),
            open.heightAnchor.constraint(equalToConstant: 28),
            close.trailingAnchor.constraint(equalTo: row.trailingAnchor, constant: -12),
            close.centerYAnchor.constraint(equalTo: open.centerYAnchor),
            close.widthAnchor.constraint(equalToConstant: 28),
            close.heightAnchor.constraint(equalToConstant: 28),
            detail.leadingAnchor.constraint(equalTo: open.leadingAnchor),
            detail.trailingAnchor.constraint(equalTo: open.trailingAnchor),
            detail.topAnchor.constraint(equalTo: open.bottomAnchor, constant: 6),
            separator.leadingAnchor.constraint(equalTo: row.leadingAnchor),
            separator.trailingAnchor.constraint(equalTo: row.trailingAnchor),
            separator.bottomAnchor.constraint(equalTo: row.bottomAnchor)
        ])
        return row
    }

    private func open(_ value: String) {
        guard let url = URL(string: value), let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.user == nil, parts.password == nil else { return }
        let github = parts.scheme == "https" && parts.host == "github.com" && parts.port == nil
        let dashboard = value == "http://127.0.0.1:8765/"
        if github || dashboard { NSWorkspace.shared.open(url) }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        store.dismiss(cards.map { $0.id })
        refresh()
        return false
    }
}

guard CommandLine.arguments.count == 2, let store = AlertStore(path: CommandLine.arguments[1]) else { exit(1) }
let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let controller = Controller(store: store)
application.delegate = controller
application.run()
