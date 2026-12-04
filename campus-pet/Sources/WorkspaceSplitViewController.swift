import AppKit
import WebKit

/// Hosts the left React main `WKWebView` with a transparent top titlebar drag strip.
@MainActor
final class MainWebViewController: NSViewController {
    let webView: WKWebView
    let dragStrip = WindowTitlebarDragView()
    private var dragStripHeightConstraint: NSLayoutConstraint?

    init(webView: WKWebView) {
        self.webView = webView
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func loadView() {
        let root = NSView(frame: NSRect(x: 0, y: 0, width: 1280, height: 782))
        webView.translatesAutoresizingMaskIntoConstraints = false
        dragStrip.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(webView)
        root.addSubview(dragStrip)
        let heightConstraint = dragStrip.heightAnchor.constraint(equalToConstant: 28)
        dragStripHeightConstraint = heightConstraint
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: root.topAnchor),
            webView.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            webView.bottomAnchor.constraint(equalTo: root.bottomAnchor),

            dragStrip.topAnchor.constraint(equalTo: root.topAnchor),
            dragStrip.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            dragStrip.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            heightConstraint,
        ])
        self.view = root
    }

    func updateTitlebarChrome(height: CGFloat, fullscreen: Bool) {
        let effectiveHeight = fullscreen ? 0 : max(0, height)
        dragStripHeightConstraint?.constant = effectiveHeight
        dragStrip.isDragEnabled = !fullscreen && effectiveHeight > 0
        dragStrip.isHidden = fullscreen || effectiveHeight <= 0
    }
}

/// Manages the main left React pane (`WKWebView #1`) and collapsible right campus
/// browser pane (`WKWebView #2`) inside an `NSSplitViewController`.
@MainActor
final class WorkspaceSplitViewController: NSSplitViewController {
    static let minimumMainWidth: CGFloat = 420
    static let minimumBrowserWidth: CGFloat = 360
    static let defaultBrowserWidth: CGFloat = 460

    let mainPaneController: MainWebViewController
    let browserPaneController: CampusBrowserPaneController

    private(set) var mainSplitItem: NSSplitViewItem!
    private(set) var browserSplitItem: NSSplitViewItem!

    var onBrowserOpenChanged: ((Bool) -> Void)?
    var onMainPaneWidthChanged: ((CGFloat) -> Void)?

    var isBrowserOpen: Bool {
        !(browserSplitItem?.isCollapsed ?? true)
    }

    var mainPaneWidth: CGFloat {
        mainPaneController.view.bounds.width
    }

    init(mainWebView: WKWebView, isolatedBrowserStore: Bool = false, browserStoreIdentifier: UUID? = nil) {
        self.mainPaneController = MainWebViewController(webView: mainWebView)
        self.browserPaneController = CampusBrowserPaneController(
            isolatedNonPersistent: isolatedBrowserStore,
            dataStoreIdentifier: browserStoreIdentifier
        )
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func viewDidLoad() {
        super.viewDidLoad()
        splitView.isVertical = true
        splitView.dividerStyle = .thin

        mainSplitItem = NSSplitViewItem(viewController: mainPaneController)
        mainSplitItem.canCollapse = false
        mainSplitItem.minimumThickness = Self.minimumMainWidth
        mainSplitItem.holdingPriority = .defaultLow

        browserSplitItem = NSSplitViewItem(viewController: browserPaneController)
        browserSplitItem.canCollapse = true
        browserSplitItem.minimumThickness = Self.minimumBrowserWidth
        browserSplitItem.maximumThickness = 960
        browserSplitItem.isCollapsed = true
        browserSplitItem.holdingPriority = NSLayoutConstraint.Priority(260)

        addSplitViewItem(mainSplitItem)
        addSplitViewItem(browserSplitItem)

        browserPaneController.onRequestClose = { [weak self] in
            self?.setBrowserOpen(false, animated: true)
        }
    }

    func setBrowserOpen(_ open: Bool, animated: Bool = true) {
        _ = view // Ensure viewDidLoad has created split items.
        guard browserSplitItem.isCollapsed == open else {
            onBrowserOpenChanged?(isBrowserOpen)
            return
        }

        if open, let window = view.window {
            let visible = window.screen?.visibleFrame ?? NSScreen.main?.visibleFrame ?? window.frame
            let targetFrame = WorkspaceWindowLayout.expandedFrameForBrowser(
                currentFrame: window.frame,
                visibleFrame: visible,
                minimumMainWidth: Self.minimumMainWidth,
                desiredBrowserWidth: Self.defaultBrowserWidth
            )
            if targetFrame != window.frame, !window.styleMask.contains(.fullScreen) {
                window.setFrame(targetFrame, display: true, animate: animated)
            }
        }

        if animated {
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.18
                context.allowsImplicitAnimation = true
                browserSplitItem.animator().isCollapsed = !open
            }
        } else {
            browserSplitItem.isCollapsed = !open
        }

        if open {
            let totalWidth = splitView.bounds.width
            if totalWidth > Self.minimumMainWidth + Self.minimumBrowserWidth {
                let desiredBrowser = min(
                    Self.defaultBrowserWidth,
                    max(Self.minimumBrowserWidth, totalWidth - Self.minimumMainWidth)
                )
                let dividerX = max(Self.minimumMainWidth, totalWidth - desiredBrowser)
                splitView.setPosition(dividerX, ofDividerAt: 0)
            }
        }

        view.layoutSubtreeIfNeeded()
        onBrowserOpenChanged?(isBrowserOpen)
        onMainPaneWidthChanged?(mainPaneWidth)
    }

    func toggleBrowser(animated: Bool = true) {
        setBrowserOpen(!isBrowserOpen, animated: animated)
    }

    func updateTitlebarChrome(titlebarInset: CGFloat, fullscreen: Bool) {
        _ = view
        mainPaneController.updateTitlebarChrome(height: titlebarInset, fullscreen: fullscreen)
        browserPaneController.setTitlebarDragEnabled(!fullscreen)
    }

    override func splitViewDidResizeSubviews(_ notification: Notification) {
        super.splitViewDidResizeSubviews(notification)
        onBrowserOpenChanged?(isBrowserOpen)
        onMainPaneWidthChanged?(mainPaneWidth)
    }
}
