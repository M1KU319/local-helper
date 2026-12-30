import Foundation
#if os(iOS)
import UserNotifications
#else
import ServiceManagement
#endif

/// 和系统打交道的几件事：录音停了时的本机通知（iPhone）、登录时打开（Mac）。没有推送。
@MainActor
public enum SystemHooks {
    #if os(iOS)
    /// 第一次点开始录时问一次通知权限（录音在后台停了，要能说一声）。问过的（允许了、拒绝了）不再弹框。
    public static func askNotificationsOnce() async {
        guard await UNUserNotificationCenter.current().notificationSettings().authorizationStatus == .notDetermined else { return }
        do {
            _ = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound])
        } catch {
            print("问不了通知的权限：\(error.localizedDescription)")
        }
    }
    #else
    /// 登录时自动打开（`SMAppService.mainApp`）。你在设置里点了才开。
    @MainActor
    public enum LoginItem {
        public static var isOn: Bool { SMAppService.mainApp.status == .enabled }

        public static func set(_ on: Bool) throws {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        }
    }
    #endif
}

#if os(iOS)
/// 点开本机通知（录音停了）跳到通知里写的那一页。App 在前台时也显示横幅。
public final class NotificationRouter: NSObject, UNUserNotificationCenterDelegate, Sendable {
    private let router: Router

    public init(router: Router) {
        self.router = router
        super.init()
    }

    /// 装上（不弹任何框）。
    @MainActor
    public func install() {
        UNUserNotificationCenter.current().delegate = self
    }

    public func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let tab = response.notification.request.content.userInfo[Router.tabKey] as? String
        await MainActor.run { router.open(tab: tab) }
    }

    public func userNotificationCenter(_ center: UNUserNotificationCenter,
                                       willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }
}
#endif
