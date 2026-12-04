import AppKit

@MainActor
func runWorkspaceWindowTests() {
    for chrome: CGFloat in [0, 28, 38] {
        let frame = WorkspaceWindowLayout.initialFrame(visibleFrame: NSRect(x: 0, y: 0, width: 1440, height: 900), chromeInsets: NSEdgeInsets(top: chrome, left: 0, bottom: 0, right: 0))
        precondition(frame.size == NSSize(width: 1280, height: 782 + chrome), "Full workspace must match the reference product area")
    }
    let screen = NSRect(x: -850, y: 100, width: 850, height: 640)
    let limited = WorkspaceWindowLayout.initialFrame(visibleFrame: screen, chromeInsets: NSEdgeInsets(top: 28, left: 0, bottom: 0, right: 0))
    precondition(screen.contains(limited), "Small and negative-origin screens must contain the complete window")

    let visible = NSRect(x: 0, y: 0, width: 1440, height: 900)
    let narrow = NSRect(x: 100, y: 80, width: 560, height: 720)
    let expanded = WorkspaceWindowLayout.expandedFrameForBrowser(
        currentFrame: narrow,
        visibleFrame: visible,
        minimumMainWidth: WorkspaceSplitViewController.minimumMainWidth,
        desiredBrowserWidth: WorkspaceSplitViewController.defaultBrowserWidth
    )
    precondition(expanded.width == 880, "Expanding browser from narrow window must protect minimum main and browser widths")
    precondition(visible.contains(expanded), "Expanded window must remain inside visible screen bounds")

    let alreadyWide = NSRect(x: 50, y: 50, width: 1280, height: 782)
    let unchanged = WorkspaceWindowLayout.expandedFrameForBrowser(
        currentFrame: alreadyWide,
        visibleFrame: visible,
        minimumMainWidth: WorkspaceSplitViewController.minimumMainWidth,
        desiredBrowserWidth: WorkspaceSplitViewController.defaultBrowserWidth
    )
    precondition(unchanged == alreadyWide, "Wide window should not grow unnecessarily when opening campus browser")

    let app = AppDelegate()
    precondition(!app.compact, "First launch opens the complete window")
    app.makeAssistant()

    // Immersive fused titlebar invariants
    precondition(app.assistant.styleMask.contains(.titled), "Main window must retain .titled for macOS traffic lights")
    precondition(app.assistant.styleMask.contains(.fullSizeContentView), "Main window must enable .fullSizeContentView")
    precondition(app.assistant.titlebarAppearsTransparent, "Titlebar must be transparent")
    precondition(app.assistant.titleVisibility == .hidden, "Native title text must be hidden")
    precondition(!app.assistant.isMovableByWindowBackground, "Window background must not hijack WebView dragging")

    guard let contentView = app.assistant.contentView else {
        preconditionFailure("Main window must have a contentView")
    }
    contentView.layoutSubtreeIfNeeded()
    precondition(app.splitController.view.superview === contentView, "NSSplitViewController must be mounted directly in contentView")
    precondition(app.splitController.view.frame == contentView.bounds, "Split view must pin edge-to-edge to contentView")

    // Split view collapse / expand and compact layout invariants
    precondition(!app.splitController.isBrowserOpen, "Right campus browser pane must start collapsed")
    app.splitController.setBrowserOpen(true, animated: false)
    precondition(app.splitController.isBrowserOpen, "Right campus browser pane must expand cleanly")
    app.splitController.setBrowserOpen(false, animated: false)
    precondition(!app.splitController.isBrowserOpen, "Right campus browser pane must collapse cleanly")

    // Fullscreen traffic-light avoidance toggling
    app.syncTitlebarChrome(fullscreenOverride: false)
    precondition(app.titlebarInset(fullscreenOverride: false).inset > 0, "Windowed mode must reserve top titlebar inset")
    precondition(!app.splitController.mainPaneController.dragStrip.isHidden, "Windowed drag strip must be active")
    app.syncTitlebarChrome(fullscreenOverride: true)
    precondition(app.titlebarInset(fullscreenOverride: true).inset == 0, "Fullscreen mode must clear top titlebar inset")
    precondition(app.splitController.mainPaneController.dragStrip.isHidden, "Fullscreen drag strip must be hidden")

    // Compact layout tracks main left pane width
    app.syncCompactLayout(mainWidth: 520)
    precondition(app.compact, "Narrow main pane (<640) must enter compact layout")
    app.syncCompactLayout(mainWidth: 760)
    precondition(!app.compact, "Wide main pane (>=640) must stay in full layout")
}
