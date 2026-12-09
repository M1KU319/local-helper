import Foundation
import Observation
import SecretaryCore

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
}

/// App 启动时装好的一套。
@MainActor
public struct Launched {
    public let model: AppModel
    public let router: Router
    let screen: String?
    let fake: FakeSecretaryClient
}

/// 第一阶段只有假后台（`FakeSecretaryClient`），带演示数据，第一次打开就当已配好对。
///
/// 启动参数（截图、演示用）：
/// - `-LHScreen pairing|conversations|chat|stage|streaming|failed|outgoing|reminders|settings`：直接进某一页；
///   给了它就先删掉本机缓存，从头开始。
/// - `-LHFresh YES`：删掉本机缓存，从头开始。
/// - `-LHOffline YES`：假后台连不上（看离线时的样子）。
@MainActor
public enum Launch {
    public static func make() -> Launched {
        let defaults = UserDefaults.standard
        let screen = defaults.string(forKey: "LHScreen")
        let device = DeviceInfo.thisDevice
        let store = try! FileStore.standard()
        if screen != nil || defaults.bool(forKey: "LHFresh") {
            try! store.reset()
        }
        var state = try! store.loadDevice()
        if state.pairing == nil, screen != "pairing" {
            state.pairing = Pairing(deviceID: device.platform == .ios ? "dev_3fa109bc77de0a1b" : "dev_5b2e8d14c9a07f36",
                                    url: "https://s.example.org/lh", local: "http://127.0.0.1:8091/lh",
                                    pairedMs: Clock.nowMs)
            try! store.save(state)
        }
        var options = FakeSecretaryClient.Options()
        options.offline = defaults.bool(forKey: "LHOffline")
        switch screen {
        case "stage": options.holdAfter = 2        // 停在“换代号”
        case "streaming": options.holdAfter = 30   // 停在回答到一半
        default: break
        }
        let fake = FakeSecretaryClient.demo(device: device, deviceID: state.pairing?.deviceID, options: options)
        let model = try! AppModel(client: fake, device: device, store: store)
        return Launched(model: model, router: Router(), screen: screen, fake: fake)
    }

    /// 按启动参数把界面摆到那一页。没给参数时：过 40 秒秘书主动发来一条（演示同步）。
    public static func play(_ app: Launched) async {
        let model = app.model, router = app.router
        guard let screen = app.screen else {
            try? await app.fake.proactiveLater(after: .seconds(40))
            return
        }
        switch screen {
        case "chat":
            router.openConversation(FakeDemo.trip)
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
        while model.cache.cursor == "0" {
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
