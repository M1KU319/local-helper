import Foundation
import Observation
import SwiftUI
import SecretaryCore
import SecretaryLive
import SecretaryCollect
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// 界面在哪一页。
@MainActor
@Observable
public final class Router {
    public enum Tab: String, Hashable { case notes, voice, settings }
    /// 本机通知里写这个键（值是 `Tab` 的名字）：点开就跳到那一页（录音停了的通知跳到录音页）。
    public nonisolated static let tabKey = "tab"
    /// iPhone：设置页里点进去的。
    public enum SettingsPage: Hashable { case collect }

    public var tab: Tab = .notes
    /// iPhone：设置页的栈。
    public var settingsPath: [SettingsPage] = []
    /// 手写页上还没存下的草稿和标签：切到别的页、关了窗口再回来还在。App 退了就没有了。
    public var draft = ""
    public var draftRef = ""
    /// 正开着配对页。
    public var pairing = false
    /// Mac：设置里正开着“添加 iPhone”。
    public var addingPhone = false

    public init() {}

    /// 点开本机通知：跳到它写的那一页；没写、认不出（旧版发的）的，停在现在这一页。
    public func open(tab name: String?) {
        if let page = name.flatMap(Tab.init(rawValue:)) { tab = page }
    }
}

/// App 启动时装好的一套。
///
/// 启动时可能什么都还读不出来：iPhone 重启后、第一次解锁以前，系统会因为到访、后台任务在后台把 App 叫起来。
/// 这时配对的钥匙、发件箱都先空着，不当成没有；能读了（手机解锁、回到前台）再读一次（`reopen`），接着用。
@MainActor
@Observable
public final class Launched {
    public let model: AppModel
    public let router: Router
    #if os(iOS)
    let notifications: NotificationRouter
    #endif
    /// 发件箱、手写、录音、到访。没打开成时是 nil。
    public private(set) var collect: CollectHub?
    /// 没打开成的原因：每一页上说一句。
    public private(set) var collectFailure: String?
    /// 旧版留下、这一版不用的文件：设置里说一句还在。
    public let leftovers: [String]
    @ObservationIgnored private let makeCollect: () throws -> CollectHub
    @ObservationIgnored private var started = false

    init(model: AppModel, router: Router, leftovers: [String] = [], makeCollect: @escaping () throws -> CollectHub) {
        self.model = model
        self.router = router
        self.leftovers = leftovers
        self.makeCollect = makeCollect
        #if os(iOS)
        notifications = NotificationRouter(router: router)
        #endif
        // 连上了就送一轮、问一遍。另起一个任务：退到后台时 hello 那边停下，正在传的录音不跟着断。
        model.onOnline = { [weak self] in await Task { await self?.collect?.sync() }.value }
        openCollect()
    }

    /// App 的 `init` 里调一次。
    public func start() {
        #if os(iOS)
        // 后台任务要在启动完成前登记，这时发件箱打没打开都一样。
        CollectHub.registerBackgroundTasks { [weak self] in
            await self?.reopen()
            await self?.collect?.run()
        }
        let readable = UIApplication.protectedDataDidBecomeAvailableNotification
        #else
        let readable = NSApplication.didBecomeActiveNotification
        #endif
        NotificationCenter.default.addObserver(forName: readable, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in await self?.reopen() }
        }
        started = true
        collect?.start()
    }

    /// 启动时没读出来的，再读一次；都读出来过的什么都不做。
    public func reopen() async {
        await model.reopen()
        openCollect()
    }

    /// 没打开过才打开。
    private func openCollect() {
        guard collect == nil else { return }
        do {
            let hub = try makeCollect()
            collect = hub
            collectFailure = nil
            if started { hub.start() }
        } catch {
            collectFailure = "这台设备上存的记录打不开：\(CollectError.message(error))"
        }
    }
}

/// 每个窗口都要的几样。
public struct AppEnvironment: ViewModifier {
    let app: Launched

    public init(app: Launched) { self.app = app }

    public func body(content: Content) -> some View {
        content
            .environment(app.model)
            .environment(app.router)
            .environment(app.collect)
            .environment(\.collectFailure, app.collectFailure)
            .environment(\.leftoverFiles, app.leftovers)
    }
}

/// 连真的后台（`LiveSecretaryClient`；配对信息和钥匙 iPhone 存在钥匙串里，Mac 版存在文件里）。不读启动参数。
@MainActor
public enum Launch {
    public static func make() -> Launched {
        let device = DeviceInfo.thisDevice
        let router = Router()
        let store = FileStore.standard()
        #if os(macOS)
        let credentials = FileCredentialStore(url: store.directory.appending(path: "credentials.json"))
        #else
        let credentials = KeychainCredentialStore.forThisApp()
        #endif
        let client = LiveSecretaryClient(store: credentials)
        let model = AppModel(client: client, device: device, pairing: client.atLaunch.pairing, keysProblem: client.atLaunch.problem)
        #if os(macOS)
        return Launched(model: model, router: router, leftovers: store.leftovers) {
            try CollectHub.mac(root: store.directory, uploader: client)
        }
        #else
        let app = Launched(model: model, router: router, leftovers: store.leftovers) {
            let hub = try CollectHub.real(root: store.directory, uploader: client)
            hub.recorder.notify = { VoiceText.notify($0) }
            hub.recorder.askNotifications = { await SystemHooks.askNotificationsOnce() }
            return hub
        }
        app.notifications.install()
        return app
        #endif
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
