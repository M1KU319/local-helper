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
        setup.clear(.notifications)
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

    /// 配好以后没打开成的，主页面上写着（`SetupProblem`）。
    static let setup = Setup()

    /// 你自己扫码或点“配对”配好以后：打开通知；Mac 上再设成登录时打开。哪一件没成都不挡另一件：配对已经成了。
    public static func afterPairing(_ model: AppModel) async {
        var steps: [(Setup.Step, @MainActor () async throws -> Void)] = [(.notifications, { try await enableNotifications(model) })]
        #if os(macOS)
        steps.append((.loginItem, { try LoginItem.set(true) }))
        #endif
        await setup.run(steps)
    }

    /// 撤掉通知中心里说的东西已经彻底删了的通知（推送来的、本机弹的都有）；忘掉了配对，对话的全撤
    /// （钥匙只是读不出来的不算忘掉）。
    /// 有东西删了时、回到前台时各做一次：App 没在跑的时候到的推送，那时才看得到。
    public static func withdrawErased(_ model: AppModel) async {
        let center = UNUserNotificationCenter.current()
        let shown = await center.deliveredNotifications().map { ($0.request.identifier, Notice($0.request.content)) }
        let gone = shown.filter { _, n in
            model.isPaired || model.keysProblem != nil ? model.cache.isErased(message: n.message, in: n.conversation) : n.conversation != nil
        }
        center.removeDeliveredNotifications(withIdentifiers: gone.map(\.0))
    }

    /// 通知里带着的编号（本机弹的、通知扩展解开的推送，写法一样）。
    struct Notice: Sendable {
        var conversation: String?
        var message: String?

        init(_ content: UNNotificationContent) {
            conversation = content.userInfo["conversation_id"] as? String
            message = content.userInfo["message_id"] as? String
        }
    }

    #if os(iOS)
    /// 退到后台：跟系统要一点时间，断开正在收的流（`AppModel.enterBackground`）。
    public static func enterBackground(_ model: AppModel) {
        let app = UIApplication.shared
        var id = UIBackgroundTaskIdentifier.invalid
        func end() {
            app.endBackgroundTask(id)
            id = .invalid
        }
        id = app.beginBackgroundTask {
            model.backgroundTimeEnded()
            end()
        }
        Task {
            await model.enterBackground()
            end()
        }
    }
    #endif

    #if os(macOS)
    /// Mac 版：秘书新发来的（不是他正看着的那个对话里的）弹一条本机通知，写什么先问 Mac（`AppModel.banner(for:)`）。
    /// 交给系统以后再看一眼：等的时候彻底删了就撤掉。
    public static func announce(_ message: Message, _ model: AppModel) async {
        guard model.notifications, let banner = await model.banner(for: message), model.notifications else { return }
        do {
            try await UNUserNotificationCenter.current().add(request(banner, message: message.id, in: message.conversationID))
        } catch {
            print("弹不了通知：\(error.localizedDescription)")
        }
        await withdrawErased(model)
    }

    /// 交给系统的那一条。这里拿不到消息的正文和对话的标题：通知上只有 Mac 给的字。
    static func request(_ banner: Banner, message id: String, in conversationID: String) -> UNNotificationRequest {
        let content = UNMutableNotificationContent()
        content.title = banner.title
        content.body = String(ConversationRow.plain(banner.body).prefix(200))
        content.threadIdentifier = conversationID
        content.userInfo = ["conversation_id": conversationID, "message_id": id]
        return UNNotificationRequest(identifier: id, content: content, trigger: nil)
    }

    /// 登录时自动打开（`SMAppService.mainApp`）。
    @MainActor
    public enum LoginItem {
        public static var isOn: Bool { SMAppService.mainApp.status == .enabled }

        public static func set(_ on: Bool) throws {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            setup.clear(.loginItem)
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
        let notice = SystemHooks.Notice(notification.request.content)
        return await model.shows(notificationFor: notice.message, in: notice.conversation) ? [.banner, .list, .sound] : []
    }
}
