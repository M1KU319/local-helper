import Foundation
import SecretaryCore
import UserNotifications
#if os(iOS)
import UIKit
#else
import AppKit
import ServiceManagement
#endif

/// 和系统打交道的几件事：通知权限、推送令牌（iPhone）、本机通知和登录时打开（Mac）。
@MainActor
public enum SystemHooks {
    /// 打开通知：向系统申请权限（这一步会弹系统的框）；iPhone 上再登记推送令牌。
    public static func enableNotifications(_ model: AppModel) async throws {
        let granted = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound])
        model.setNotifications(granted)
        #if os(iOS)
        if granted { UIApplication.shared.registerForRemoteNotifications() }
        #endif
    }

    /// 还没问过才问（第一次点开始录的时候，配没配对都一样）；问过的（允许了、拒绝了）不再弹框。
    public static func askNotificationsOnce(_ model: AppModel) async {
        guard await UNUserNotificationCenter.current().notificationSettings().authorizationStatus == .notDetermined else { return }
        do {
            try await enableNotifications(model)
        } catch {
            print("问不了通知的权限：\(error.localizedDescription)")
        }
    }

    public static func disableNotifications(_ model: AppModel) {
        model.setNotifications(false)
        #if os(iOS)
        UIApplication.shared.unregisterForRemoteNotifications()
        #endif
    }

    /// 每次启动：通知开着、权限也给了，就重新登记推送令牌（令牌会变）。只读权限状态，不弹框。
    public static func refreshPushRegistration(_ model: AppModel) async {
        #if os(iOS)
        guard model.notifications else { return }
        if await UNUserNotificationCenter.current().notificationSettings().authorizationStatus == .authorized {
            UIApplication.shared.registerForRemoteNotifications()
        }
        #endif
    }

    /// 你自己扫码或点“配对”配好以后：打开通知；Mac 上设成登录时打开。
    public static func afterPairing(_ model: AppModel) async throws {
        #if os(macOS)
        try LoginItem.set(true)
        #endif
        try await enableNotifications(model)
    }

    #if os(macOS)
    /// Mac 版：秘书新发来的（那个对话不在前台显示时）弹一条本机通知。内容在本机，不另加密。
    public static func announce(_ message: Message, conversationTitle: String) {
        let content = UNMutableNotificationContent()
        content.title = message.proactive ? "秘书" : conversationTitle
        content.body = String(ConversationRow.plain(message.text).prefix(200))
        content.threadIdentifier = message.conversationID
        content.userInfo = ["conversation_id": message.conversationID, "message_id": message.id]
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: message.id, content: content, trigger: nil))
    }

    /// 登录时自动打开（`SMAppService.mainApp`）。
    public enum LoginItem {
        public static var isOn: Bool { SMAppService.mainApp.status == .enabled }

        public static func set(_ on: Bool) throws {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        }
    }
    #endif
}

/// 点开通知就跳到那个对话（本机还没有就打开对话列表）；带了页名的（录音停了）跳到那一页。App 在前台时也显示横幅。
public final class NotificationRouter: NSObject, UNUserNotificationCenterDelegate, Sendable {
    private let router: Router
    private let model: AppModel

    public init(router: Router, model: AppModel) {
        self.router = router
        self.model = model
        super.init()
    }

    /// 装上（不弹任何框）。
    @MainActor
    public func install() {
        UNUserNotificationCenter.current().delegate = self
    }

    public func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let info = response.notification.request.content.userInfo
        let id = info["conversation_id"] as? String, tab = info[Router.tabKey] as? String
        await MainActor.run { router.openFromNotification(id, tab: tab, cache: model.cache) }
    }

    public func userNotificationCenter(_ center: UNUserNotificationCenter,
                                       willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }
}
