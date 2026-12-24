import SwiftUI
import SecretaryCore
import SecretaryCollect
import SecretaryUI

@main
struct SecretaryApp: App {
    @UIApplicationDelegateAdaptor(PushDelegate.self) private var push
    @State private var app: Launched
    @Environment(\.scenePhase) private var phase

    init() {
        let app = Launch.make()
        // 采集的后台任务要在启动完成前登记；系统在后台叫醒 App（定位、健康库变了、后台任务）时也走这里。
        app.start()
        _app = State(initialValue: app)
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(app.model)
                .environment(app.router)
                .environment(app.collect)
                .environment(\.collectFailure, app.collectFailure)
                .task {
                    push.model = app.model
                    await Launch.play(app)
                }
                // 在前台时一直同步（每次回到前台先 hello）；退到后台就停。回到前台时采集读一遍、送一遍。
                .onChange(of: phase, initial: true) { _, phase in
                    app.model.setActive(phase == .active)
                    app.model.setInView(phase == .active)
                    // 录音页的时长和音量只在前台刷新（后台录音时不白费电）。
                    app.collect?.recorder.setForeground(phase == .active)
                    switch phase {
                    case .active:
                        Task {
                            await app.reopen()      // 在后台启动时没读出来的，这时读得了
                            await app.collect?.run()
                        }
                        Task { await SystemHooks.withdrawErased(app.model) }
                    case .background: SystemHooks.enterBackground(app.model)
                    default: break
                    }
                }
        }
    }
}

/// 拿到推送令牌就登记（接口 3.4）：Xcode 直接装的一律是 Debug 编译，令牌是 sandbox 的。
final class PushDelegate: NSObject, UIApplicationDelegate {
    var model: AppModel?

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        #if DEBUG
        let env = "sandbox"
        #else
        let env = "production"
        #endif
        Task {
            do {
                try await model?.registerPush(token: deviceToken, env: env)
            } catch {
                print("推送令牌登记失败：\(SecretaryError.message(error))")
            }
        }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: any Error) {
        print("拿不到推送令牌：\(error.localizedDescription)")
    }
}
