import SwiftUI
import SecretaryCore
import SecretaryCollect
import SecretaryUI

@main
struct SecretaryApp: App {
    @State private var app: Launched
    @Environment(\.scenePhase) private var phase

    init() {
        let app = Launch.make()
        // 后台任务要在启动完成前登记；系统在后台叫醒 App（到访、后台任务）时也走这里。
        app.start()
        _app = State(initialValue: app)
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .modifier(AppEnvironment(app: app))
                .task { await app.reopen() }
                // 在前台时连着（每次回到前台先 hello，再送一轮）；退到后台就停。
                .onChange(of: phase, initial: true) { _, phase in
                    app.model.setActive(phase == .active)
                    // 录音页的时长和音量只在前台刷新（后台录音时不白费电）。
                    app.collect?.recorder.setForeground(phase == .active)
                    if phase == .active {
                        Task {
                            await app.reopen()      // 在后台启动时没读出来的，这时读得了
                            await app.collect?.run()
                        }
                    }
                }
        }
    }
}
