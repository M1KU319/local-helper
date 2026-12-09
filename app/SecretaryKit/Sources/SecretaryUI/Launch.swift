import Foundation
import Observation
import SecretaryCore
import SecretaryLive

/// 界面在哪一页。
@MainActor
@Observable
public final class Router {
    public enum Tab: Hashable { case chats, reminders, settings }
    /// Mac 版侧栏里的一项。
    public enum Item: Hashable { case reminders, conversation(String) }

    public var tab: Tab = .chats
    /// iPhone：对话页的栈（对话编号）。
    public var path: [String] = []
    /// Mac：侧栏选中的。
    public var selection: Item?
    /// 正打开着的“发给云端的原文”。
    public var detail: TurnKey?

    public init() {}

    public func openConversation(_ id: String) {
        tab = .chats
        path = [id]
        selection = .conversation(id)
    }

    /// 新对话：App 先起一个编号，发第一条时后台才建。
    public func newConversation() {
        openConversation(UUID().uuidString.lowercased())
    }

    public func openReminders() {
        tab = .reminders
        selection = .reminders
    }

    /// 点开通知：本机有这个对话（而且有消息）就打开它；没有（比如 `push-test` 的测试推送，
    /// 后台不为它写消息，“秘书”对话可能还没建过）就打开对话列表，不停在空白的对话页上。
    public func openFromNotification(_ conversationID: String?, cache: Cache) {
        if let id = conversationID, cache.messages[id]?.isEmpty == false {
            openConversation(id)
        } else {
            tab = .chats
            path = []
            selection = nil
        }
    }
}

/// App 启动时装好的一套。
@MainActor
public struct Launched {
    public let model: AppModel
    public let router: Router
    public let notifications: NotificationRouter
    let screen: String?
    let fake: FakeSecretaryClient?
}

/// 默认连真的后台（`LiveSecretaryClient`，配对信息和钥匙在钥匙串里）。
///
/// 启动参数：
/// - `-LHDemo YES`：用假后台和演示数据（`FakeSecretaryClient`），当已配好对；缓存另放一处，不和真的混。
/// - `-LHScreen pairing|conversations|chat|stage|streaming|failed|outgoing|reminders|settings|followup|inbox`：
///   假后台，直接进某一页，先删掉演示的缓存（截图用）。
/// - `-LHFresh YES`：先删掉本机缓存（演示用的那一份）。
/// - `-LHOffline YES`：假后台连不上。
/// 真后台的联调参数（只用于测试：模拟器扫不了码，截图时也不点屏幕）：
/// - `-LHPairLine '<配对那一行>'`：还没配对就拿这一行配对。
/// - `-LHAsk '问题'`：同步完开一个新对话问这一句。
/// - `-LHOpen 对话编号`：打开这个对话。`-LHShowTurn 对话编号/轮次`：打开这一轮的“发给云端的原文”。
/// - `-LHTab reminders|settings`：切到提醒或设置。
@MainActor
public enum Launch {
    public static func make() -> Launched {
        let defaults = UserDefaults.standard
        let screen = defaults.string(forKey: "LHScreen")
        let device = DeviceInfo.thisDevice
        let router = Router()

        guard screen != nil || defaults.bool(forKey: "LHDemo") else {
            let credentials = KeychainCredentialStore.forThisApp()
            let pairing = try! credentials.load()?.credentials.pairing
            let client = try! LiveSecretaryClient(store: credentials)
            let model = try! AppModel(client: client, device: device, store: try! FileStore.standard(), pairing: pairing)
            let notifications = NotificationRouter(router: router, model: model)
            notifications.install()
            #if os(macOS)
            model.onArrival = { message, title in
                if model.notifications { SystemHooks.announce(message, conversationTitle: title) }
            }
            #endif
            return Launched(model: model, router: router, notifications: notifications, screen: nil, fake: nil)
        }

        let store = try! FileStore(directory: URL.applicationSupportDirectory.appending(path: "Secretary-demo"))
        if screen != nil || defaults.bool(forKey: "LHFresh") {
            try! store.reset()
        }
        let pairing = screen == "pairing" ? nil
            : Pairing(deviceID: device.platform == .ios ? "dev_3fa109bc77de0a1b" : "dev_5b2e8d14c9a07f36",
                      url: "https://s.example.org/lh", local: "http://127.0.0.1:8091/lh", pairedMs: Clock.nowMs)
        var options = FakeSecretaryClient.Options()
        options.offline = defaults.bool(forKey: "LHOffline")
        switch screen {
        case "stage": options.holdAfter = 2        // 停在“换代号”
        case "streaming": options.holdAfter = 30   // 停在回答到一半
        default: break
        }
        let fake = FakeSecretaryClient.demo(device: device, deviceID: pairing?.deviceID, options: options)
        let model = try! AppModel(client: fake, device: device, store: store, pairing: pairing)
        let notifications = NotificationRouter(router: router, model: model)
        notifications.install()
        return Launched(model: model, router: router, notifications: notifications, screen: screen ?? "", fake: fake)
    }

    /// 启动后：按启动参数配对、提问，或者把界面摆到那一页。
    public static func play(_ app: Launched) async {
        let model = app.model, router = app.router
        guard let fake = app.fake else {
            await SystemHooks.refreshPushRegistration(model)
            // 这几个参数原样从命令行取（配对那一行是 JSON，不经 UserDefaults 解析）。
            let args = ProcessInfo.processInfo.arguments
            func arg(_ name: String) -> String? {
                args.firstIndex(of: name).flatMap { $0 + 1 < args.count ? args[$0 + 1] : nil }
            }
            if !model.isPaired, let line = arg("-LHPairLine") {
                do {
                    try await model.pair(line: line)
                } catch {
                    print("配对失败：\(SecretaryError.message(error))")
                    return
                }
            }
            guard model.isPaired else { return }
            await synced(model)
            if let question = arg("-LHAsk") {
                router.newConversation()
                model.send(question, in: router.path[0])
            }
            if let id = arg("-LHOpen") {
                router.openConversation(id)
            }
            if let key = arg("-LHShowTurn")?.split(separator: "/"), key.count == 2, let turn = Int(key[1]) {
                router.openConversation(String(key[0]))
                router.detail = TurnKey(conversationID: String(key[0]), turn: turn)
            }
            switch arg("-LHTab") {
            case "reminders": router.openReminders()
            case "settings": router.tab = .settings
            default: break
            }
            return
        }
        switch app.screen {
        case "":
            // 演示同步：过 40 秒秘书主动发来一条。
            try? await fake.proactiveLater(after: .seconds(40))
        case "chat":
            router.openConversation(FakeDemo.trip)
        case "followup":
            // 秘书记下的事到点了，回头问一句（演示时马上发）。
            await synced(model)
            await fake.postProactive(in: FakeDemo.trip, text: "上次说周明会回接站的时间，他回了吗？要不要我替你记一条？",
                                     reason: "followup", reminderID: "rem-call")
            router.openConversation(FakeDemo.trip)
        case "inbox":
            router.openConversation(FakeDemo.inbox)
        case "failed":
            router.openConversation(FakeDemo.vaccine)
        case "outgoing":
            router.openConversation(FakeDemo.review)
            await synced(model)
            router.detail = TurnKey(conversationID: FakeDemo.review, turn: 1)
        case "stage", "streaming":
            router.openConversation(FakeDemo.review)
            await synced(model)
            model.send("林晓雨那边要的预算表，我改到哪了？", in: FakeDemo.review)
        case "reminders":
            router.openReminders()
        case "settings":
            router.tab = .settings
        default:
            break
        }
    }

    private static func synced(_ model: AppModel) async {
        while model.cache.syncedMs == nil {
            try? await Task.sleep(for: .milliseconds(100))
        }
    }
}

public extension DeviceInfo {
    /// 这台设备：名字、平台、App 和系统的版本。
    static var thisDevice: DeviceInfo {
        let info = Bundle.main.infoDictionary ?? [:]
        let app = "\(info["CFBundleShortVersionString"] as? String ?? "0") (\(info["CFBundleVersion"] as? String ?? "0"))"
        let v = ProcessInfo.processInfo.operatingSystemVersion
        #if os(iOS)
        return DeviceInfo(name: "我的 iPhone", platform: .ios, appVersion: app,
                          osVersion: "iOS \(v.majorVersion).\(v.minorVersion)")
        #else
        return DeviceInfo(name: "我的 Mac", platform: .macos, appVersion: app,
                          osVersion: "macOS \(v.majorVersion).\(v.minorVersion)")
        #endif
    }
}
