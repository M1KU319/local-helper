#if os(macOS)
import AppKit
import SwiftUI
import SecretaryCore

extension View {
    /// Mac 版主窗口：在不在他眼前告诉 `model`（`AppModel.setInView`）。
    public func tellsWhenInView(_ model: AppModel) -> some View {
        background(WindowSight { model.setInView($0) })
    }
}

/// 看着自己所在的窗口：App 在最前、窗口显示着（没有最小化、隐藏、关掉、被别的窗口整个盖住）才算在他眼前。
/// 照窗口和 App 自己的通知认，不靠页面的出现和消失：窗口关了，SwiftUI 不一定把里面的页面收掉。
private struct WindowSight: NSViewRepresentable {
    let tell: (Bool) -> Void

    func makeNSView(context: Context) -> WindowSightView { WindowSightView(tell: tell) }
    func updateNSView(_ view: WindowSightView, context: Context) {}
}

final class WindowSightView: NSView {
    private let tell: (Bool) -> Void
    private let isActive: () -> Bool

    /// `isActive`：App 在不在最前。测试里换掉它，不真的把谁拿到最前。
    init(tell: @escaping (Bool) -> Void, isActive: @escaping () -> Bool = { NSApp.isActive }) {
        self.tell = tell
        self.isActive = isActive
        super.init(frame: .zero)
        for name in [NSApplication.didBecomeActiveNotification, NSApplication.didResignActiveNotification,
                     NSApplication.didHideNotification, NSApplication.didUnhideNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(look), name: name, object: nil)
        }
    }

    required init?(coder: NSCoder) { fatalError() }

    override func viewWillMove(toWindow new: NSWindow?) {
        for name in Self.changes + [NSWindow.willCloseNotification] {
            NotificationCenter.default.removeObserver(self, name: name, object: window)
        }
    }

    override func viewDidMoveToWindow() {
        if let window {
            for name in Self.changes { NotificationCenter.default.addObserver(self, selector: #selector(look), name: name, object: window) }
            NotificationCenter.default.addObserver(self, selector: #selector(closing), name: NSWindow.willCloseNotification, object: window)
        }
        look()
    }

    private static let changes = [NSWindow.didChangeOcclusionStateNotification, NSWindow.didMiniaturizeNotification,
                                  NSWindow.didDeminiaturizeNotification, NSWindow.didBecomeKeyNotification]

    @objc private func look() {
        guard let window else { return tell(false) }
        tell(isActive() && window.isVisible && !window.isMiniaturized && window.occlusionState.contains(.visible))
    }

    /// 这时窗口还显示着，马上就没了。再打开时它会重新成为当前窗口。
    @objc private func closing() { tell(false) }
}
#endif
