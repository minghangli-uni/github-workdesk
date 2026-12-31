import Foundation

func testAlertPanelLayout() throws {
    for (fragment, action) in [("pullrequestreview-123", "Open review"), ("discussion_r123", "Open comment"),
                               ("issuecomment-123", "Open comment")] {
        let card = Alert(id: 1, title: "Example PR", detail: "example/project",
                         url: "https://github.com/example/project/pull/12#" + fragment,
                         brief: false, reason: "author", kind: "PullRequest", updatedAt: "", focusNumber: nil,
                         activity: "Approved by @reviewer\nPR opened by @author")
        precondition(card.openLabel == action)
        precondition(card.activityLines == ["Approved by @reviewer", "PR opened by @author"])
    }

    for (anchor, line, label) in [
        ("", "PR opened by @creator", "PR update"),
        ("#pullrequestreview-123", "Commented by @reviewer", "PR review"),
        ("#discussion_r123", "Review comment by @reviewer", "Review comment"),
        ("#issuecomment-123", "Comment by @user", "PR comment"),
        ("#discussion_r123", "Reply by @reviewer · mentioned you", "Direct @mention"),
        ("#pullrequestreview-123", "Approved by @reviewer · mentioned you", "Direct @mention")
    ] {
        let card = Alert(id: 1, title: "Example PR", detail: "example/project",
                         url: "https://github.com/example/project/pull/12" + anchor,
                         brief: false, reason: "mention", kind: "PullRequest", updatedAt: "", focusNumber: nil,
                         activity: line + "\nPR opened by @creator")
        precondition(card.reasonLabel == label)
        precondition((card.reasonStyle.symbol == "at") == (label == "Direct @mention"))
    }

    let origin = "https://chat.example.test/"
    for path in ["id/42", "channel/123/topic/Two.20words/near/42", "dm/8,9/near/42"] {
        let url = URL(string: origin + "#narrow/" + path)!
        let link = ZulipMessageLink(url)!
        precondition(link.query == "with:42 near:42")
        precondition(link.matches(url))
        precondition(link.matches(URL(string: origin + "#narrow/with/42/near/42")!))
        precondition(!link.matches(URL(string: origin + "#narrow/id/420")!))
        precondition(!link.matches(URL(string: origin + "#narrow/channel/1/topic/near/42")!))
        precondition(!link.sameOrganization(URL(string: "https://chat.example.test.other.test/")!))
        precondition(!link.sameOrganization(URL(string: "https://chat.example.test:444/")!))
    }
    for invalid in ["http://chat.example.test/#narrow/id/42", "https://name@chat.example.test/#narrow/id/42",
                    origin + "#narrow/id/0", origin + "#narrow/id/42%0A", origin + "#narrow/search/42",
                    origin + "#narrow/dm/8/near/42/extra", origin + "#narrow/id/9007199254740992"] {
        precondition(ZulipMessageLink(URL(string: invalid)!) == nil)
    }

    for (location, expected, icon) in [
        ("Direct message", "1:1 DM", "person.fill"), ("1:1 DM", "1:1 DM", "person.fill"),
        ("Group DM", "Group DM", "person.2.fill"), ("#science", "Channel · #science", "number"),
        ("Private chat", "Private chat", "bubble.left.fill")
    ] {
        let card = Alert(id: 1, title: "Example Peer mentioned you", detail: location, url: "https://example.test",
                         brief: false, reason: "zulip_direct", kind: "Zulip", updatedAt: "", focusNumber: nil, activity: "")
        precondition(card.reasonLabel == "Zulip · Personal")
        precondition(card.contextLabel == expected && card.zulipChat?.symbol == icon)
    }

    let dm = Alert(id: 2, title: "Example Peer sent you a message", detail: "1:1 DM",
                   url: origin + "#narrow/dm/8/near/42", brief: false, reason: "zulip_dm",
                   kind: "Zulip", updatedAt: "", focusNumber: nil, activity: "")
    precondition(dm.contextLabel == "1:1 DM" && dm.reasonLabel == "Zulip · Direct message")
    precondition(dm.reasonStyle.symbol == "bubble.left.fill" && dm.openLabel == "Open in Zulip")

    let minimum = NSSize(width: 340, height: 174)
    let desktop = NSRect(x: 0, y: 0, width: 1600, height: 1000)
    let laptop = NSRect(x: -1200, y: -100, width: 1200, height: 801)
    let saved = Data(#"{"size":[450,371],"topLeft":[1140,980]}"#.utf8)
    var layout = try JSONDecoder().decode(AlertPanelLayout.self, from: saved)
    func fit(_ height: CGFloat, on screen: NSRect = desktop) -> NSRect {
        layout.frame(in: screen, contentHeight: height, minimumSize: minimum)
    }

    // Upgrade existing layouts without losing the previous manual size.
    precondition(layout.isAutomatic)
    precondition(fit(193) == NSRect(x: 1140, y: 787, width: 450, height: 193))
    precondition(fit(336).height == 336)
    precondition(fit(2000).height == 500)
    precondition(fit(193).maxY == fit(2000).maxY)
    precondition(fit(2000, on: laptop).height == 400)
    precondition(laptop.contains(fit(2000, on: laptop)))

    layout.resize(from: fit(193).size, to: NSSize(width: 390, height: 193))
    precondition(layout.isAutomatic && fit(336).width == 390)
    layout.toggleHeight(current: fit(193).size)
    precondition(!layout.isAutomatic && fit(900).height == 371)
    layout.toggleHeight(current: fit(900).size)
    layout.resize(from: fit(336).size, to: NSSize(width: 420, height: 620))
    layout = try JSONDecoder().decode(AlertPanelLayout.self, from: JSONEncoder().encode(layout))
    precondition(!layout.isAutomatic && fit(193).height == 620 && fit(900).height == 620)
    layout.toggleHeight(current: fit(900).size)
    precondition(fit(900).height == 500 && fit(193).height == 193)
    precondition(fit(193).width == 420)

    layout = AlertPanelLayout()
    precondition(fit(0).size == NSSize(width: 416, height: 174))
    layout.resize(from: fit(193).size, to: NSSize(width: 380, height: 193))
    precondition(layout.isAutomatic && fit(336).width == 380)
    layout.toggleHeight(current: fit(336).size)
    precondition(fit(900).height == 336 && fit(900).width == 380)
}
