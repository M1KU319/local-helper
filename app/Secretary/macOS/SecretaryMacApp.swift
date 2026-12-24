import SwiftUI
import SecretaryCore
import SecretaryUI

@main
enum Main {
    static func main() {
        #if DEBUG
        if MacShots.wanted { MacShots.run() }
        #endif
        SecretaryMacApp.main()
    }
}

struct SecretaryMacApp: App {
    @State private var app: Launched

    init() {
        let app = Launch.make()
        app.start()
        // Mac 版开着就一直同步，窗口关了也是（菜单栏常驻）。
        app.model.setActive(true)
        _app = State(initialValue: app)
    }

    var body: some Scene {
        // 装着用的叫「秘书」，测试构建叫 local-helper-test（Config/App.xcconfig）。
        Window(Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as! String, id: "main") {
            RootView()
                .environment(app.model)
                .environment(app.router)
                .frame(minWidth: 640, minHeight: 480)
                .tellsWhenInView(app.model)
                .task { await Launch.play(app) }
        }
        .defaultSize(width: 980, height: 680)

        Settings {
            SettingsView()
                .environment(app.model)
                .environment(app.router)
                .frame(width: 520, height: 600)
        }

        MenuBarExtra {
            MenuBarView()
                .environment(app.model)
                .environment(app.router)
        } label: {
            Image(systemName: "bubble.left.and.text.bubble.right")
        }
        .menuBarExtraStyle(.window)
    }
}
