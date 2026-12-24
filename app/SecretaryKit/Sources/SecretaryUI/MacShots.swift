#if os(macOS) && DEBUG
import AppKit
import SwiftUI
import SecretaryCore

/// Mac 版每一页画成 PNG，不露窗口（`make mac-shots`）：页面放在一个从不显示的窗口里，把窗口自己画的那一份存下来。
/// 不进 App 的几个 Scene，所以菜单栏上也没有图标。
///
/// 启动参数：`-LHShot 目录/文件名`（不带扩展名），页面用 `-LHScreen` 选（见 `Launch`）；浅色深色各一张，`文件名-light.png`、`-dark.png`。
/// `-LHShotSize 宽x高`（默认 980x680）；`-LHShotView menubar|settings`：菜单栏的小窗、设置窗口，不给就是主窗口。
/// 主窗口上打开的一页（“为什么”、一轮的留底、问原因）单独画：窗口不显示，它也就不会滑出来。
@MainActor
public enum MacShots {
    public static var wanted: Bool { UserDefaults.standard.string(forKey: "LHShot") != nil }

    public static func run() -> Never {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        Task {
            await shoot()
            exit(0)
        }
        app.run()
        exit(0)
    }

    private static func shoot() async {
        let defaults = UserDefaults.standard
        let out = defaults.string(forKey: "LHShot")!
        let part = defaults.string(forKey: "LHShotView")
        let size = (defaults.string(forKey: "LHShotSize") ?? "980x680").split(separator: "x").map { Double($0)! }
        let app = Launch.make()
        app.model.setActive(true)
        app.model.setInView(true)           // 窗口从不显示，画的是正看着时的样子

        let window = Window(contentRect: NSRect(x: 0, y: 0, width: size[0], height: size[1]),
                            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
        let host: NSHostingController<AnyView>
        switch part {
        case "menubar":
            window.styleMask = [.borderless]
            host = NSHostingController(rootView: AnyView(MenuBarView().environment(app.model).environment(app.router)))
        case "settings":
            host = NSHostingController(rootView: AnyView(SettingsView().environment(app.model).environment(app.router).frame(width: 520, height: 600)))
        default:
            host = NSHostingController(rootView: AnyView(RootView().environment(app.model).environment(app.router)))
            host.sizingOptions = []
        }
        host.sceneBridgingOptions = [.toolbars, .title]
        window.contentViewController = host
        if part == nil { window.setContentSize(NSSize(width: size[0], height: size[1])) }
        host.view.layoutSubtreeIfNeeded()

        await Launch.play(app)
        while app.model.isPaired, app.model.cache.syncedMs == nil {       // -LHOffline：连不上，等不到同步
            if case .offline = app.model.connection { break }
            try? await Task.sleep(for: .milliseconds(100))
        }
        for (name, look) in [("light", NSAppearance.Name.aqua), ("dark", .darkAqua)] {
            NSApp.appearance = NSAppearance(named: look)
            try? await Task.sleep(for: .seconds(2))
            if defaults.bool(forKey: "LHScrollBottom"), let list = window.presented.map({ all(in: $0.contentView!).compactMap { $0 as? NSTableView }.first! }) {
                list.scrollRowToVisible(list.numberOfRows - 1)
            }
            save(window.presented ?? window, to: "\(out)-\(name).png", dark: look == .darkAqua)
        }
    }

    private static func save(_ window: NSWindow, to path: String, dark: Bool) {
        let root = window.contentView!.superview!        // 连标题栏、工具栏一起
        root.layoutSubtreeIfNeeded()
        let image = bitmap(root)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: image)
        // 侧栏垫着一层玻璃，不在屏幕上时画不出来，里面的字也只画成黑的：垫上底色，把字、列表的每一格、标题栏的按钮各画一遍
        // 盖上去，深色时字换成浅的（侧栏里的颜色因此只在浅色那张里对）。
        NSApp.effectiveAppearance.performAsCurrentDrawingAppearance {
            for glass in all(in: root) where kind(glass) == "NSGlassEffectView" && glass.frame.height > 200 {
                NSColor.windowBackgroundColor.setFill()
                rect(glass, in: root).fill()
                for v in all(in: glass) {
                    if kind(v).hasPrefix("NSHostingView<ModifiedContent<ColumnView") {
                        draw(v, in: root)
                    } else if let row = v as? NSTableRowView {
                        if row.isSelected {
                            NSColor.unemphasizedSelectedContentBackgroundColor.setFill()
                            NSBezierPath(roundedRect: rect(row, in: root).insetBy(dx: 10, dy: 0), xRadius: 8, yRadius: 8).fill()
                        }
                        for cell in row.subviews where kind(cell).hasPrefix("ListTable") { draw(cell, in: root, tint: dark ? .labelColor : nil) }
                    }
                }
            }
            for bar in all(in: root) where kind(bar) == "NSTitlebarContainerView" { draw(bar, in: root) }
        }
        NSGraphicsContext.restoreGraphicsState()
        try! image.representation(using: .png, properties: [:])!.write(to: URL(filePath: path))
        print("\(path)  \(Int(root.bounds.width))x\(Int(root.bounds.height))")
    }

    /// 把一块画到它在整张图里的位置（图的原点在左下）。`tint`：只留形状，换成这个颜色。
    private static func draw(_ v: NSView, in root: NSView, tint: NSColor? = nil) {
        let part = NSImage(size: v.bounds.size)
        part.addRepresentation(bitmap(v))
        if let tint {
            part.lockFocus()
            tint.setFill()
            v.bounds.fill(using: .sourceAtop)
            part.unlockFocus()
        }
        part.draw(in: rect(v, in: root))
    }

    private static func bitmap(_ view: NSView) -> NSBitmapImageRep {
        let image = view.bitmapImageRepForCachingDisplay(in: view.bounds)!
        view.cacheDisplay(in: view.bounds, to: image)
        return image
    }

    private static func kind(_ view: NSView) -> String { String(describing: type(of: view)) }

    private static func all(in view: NSView) -> [NSView] { view.subviews.flatMap { [$0] + all(in: $0) } }

    private static func rect(_ v: NSView, in root: NSView) -> NSRect {
        let r = v.convert(v.bounds, to: root)
        return root.isFlipped ? NSRect(x: r.minX, y: root.bounds.height - r.maxY, width: r.width, height: r.height) : r
    }

    /// 从不显示的窗口。上面要滑出来的那一页（sheet、问一句的框）也不显示，留着单独画。
    private final class Window: NSWindow {
        var presented: NSWindow?
        /// 不说自己看得见，SwiftUI 就不拿出那一页来。
        override var isVisible: Bool { true }

        override func beginSheet(_ sheet: NSWindow, completionHandler: ((NSApplication.ModalResponse) -> Void)? = nil) {
            presented = sheet
        }
    }
}
#endif
