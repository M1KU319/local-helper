import SwiftUI
import SecretaryCore
import SecretaryUI

@main
struct SecretaryApp: App {
    @State private var app = Launch.make()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(app.model)
                .environment(app.router)
                .task { await Launch.play(app) }
                // 在前台时一直同步（每次回到前台先 hello）；退到后台就停。
                .onChange(of: phase, initial: true) { _, phase in app.model.setActive(phase == .active) }
        }
    }
}
