#if os(macOS)
import AppKit
import Testing
@testable import SecretaryUI

/// Mac 版：主窗口在不在他眼前。窗口从不显示，App 也不真的到最前，照系统会发的通知走一遍。
@MainActor
struct WindowSightTests {
    final class FakeWindow: NSWindow {
        var shown = true, small = false, covered = false
        override var isVisible: Bool { shown }
        override var isMiniaturized: Bool { small }
        override var occlusionState: NSWindow.OcclusionState { covered ? [] : .visible }
    }

    @Test func whatCountsAsInView() throws {
        let window = FakeWindow(contentRect: NSRect(x: 0, y: 0, width: 100, height: 100), styleMask: [.titled, .closable], backing: .buffered, defer: true)
        window.isReleasedWhenClosed = false
        var active = false, told: [Bool] = []
        let view = WindowSightView(tell: { told.append($0) }, isActive: { active })
        func post(_ name: Notification.Name, _ object: Any? = nil) { NotificationCenter.default.post(name: name, object: object) }

        window.contentView!.addSubview(view)
        #expect(told.last == false)                                                             // App 不在最前
        active = true
        post(NSApplication.didBecomeActiveNotification)
        #expect(told.last == true)
        active = false
        post(NSApplication.didResignActiveNotification)                                          // 切去别的程序
        #expect(told.last == false)
        active = true
        post(NSApplication.didBecomeActiveNotification)
        window.small = true
        post(NSWindow.didMiniaturizeNotification, window)
        #expect(told.last == false)
        window.small = false
        post(NSWindow.didDeminiaturizeNotification, window)
        #expect(told.last == true)
        window.covered = true
        post(NSWindow.didChangeOcclusionStateNotification, window)                               // 整个被盖住、在另一个桌面
        #expect(told.last == false)
        window.covered = false
        post(NSWindow.didChangeOcclusionStateNotification, window)
        #expect(told.last == true)

        // 关窗口、只留菜单栏：说“马上关”的时候窗口还显示着。App 还在最前。
        post(NSWindow.willCloseNotification, window)
        #expect(told.last == false)
        window.shown = false
        post(NSApplication.didBecomeActiveNotification)
        #expect(told.last == false)
        window.shown = true
        post(NSWindow.didBecomeKeyNotification, window)                                          // 再打开
        #expect(told.last == true)

        // 页面从窗口里拿掉了；别的窗口的事不管。
        view.removeFromSuperview()
        #expect(told.last == false)
        let count = told.count
        post(NSWindow.didBecomeKeyNotification, window)
        #expect(told.count == count)
    }
}
#endif
