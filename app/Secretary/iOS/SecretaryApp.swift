import SwiftUI
import SecretaryCore
import SecretaryUI

@main
struct SecretaryApp: App {
    @UIApplicationDelegateAdaptor(PushDelegate.self) private var push
    @State private var app = Launch.make()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(app.model)
                .environment(app.router)
                .task {
                    push.model = app.model
                    await Launch.play(app)
                }
                // 在前台时一直同步（每次回到前台先 hello）；退到后台就停。
                .onChange(of: phase, initial: true) { _, phase in app.model.setActive(phase == .active) }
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
