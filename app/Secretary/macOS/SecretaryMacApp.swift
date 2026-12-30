import SwiftUI
import SecretaryCore
import SecretaryUI

@main
struct SecretaryMacApp: App {
    @State private var app: Launched

    init() {
        let app = Launch.make()
        app.start()
        // Mac 版开着就一直连着，窗口关了也是（菜单栏常驻）：写下的随时送得出去。
        app.model.setActive(true)
        _app = State(initialValue: app)
    }

    var body: some Scene {
        // 装着用的叫「秘书」，测试构建叫 local-helper-test（Config/App.xcconfig）。
        Window(Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as! String, id: "main") {
            RootView()
                .modifier(AppEnvironment(app: app))
                .frame(minWidth: 480, minHeight: 420)
                .task { await app.reopen() }
        }
        .defaultSize(width: 640, height: 680)

        Settings {
            SettingsView()
                .modifier(AppEnvironment(app: app))
                .frame(width: 520, height: 600)
        }

        MenuBarExtra {
            MenuBarView()
                .modifier(AppEnvironment(app: app))
        } label: {
            Image(systemName: "square.and.pencil")
        }
        .menuBarExtraStyle(.window)
    }
}
