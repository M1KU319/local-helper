import Foundation
import Observation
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
    public enum Tab: String, Hashable { case chats, reminders, decisions, voice, settings }
    /// 本机通知里写这个键（值是 `Tab` 的名字）：点开就跳到那一页（录音停了的通知跳到录音页）。
    public nonisolated static let tabKey = "tab"
    /// Mac 版侧栏里的一项。
    public enum Item: Hashable { case reminders, decisions, memory, consent, conversation(String) }
    /// iPhone：设置页里点进去的。
    public enum SettingsPage: Hashable { case collect, consent }

    public var tab: Tab = .chats
    /// iPhone：对话页的栈（对话编号）。
    public var path: [String] = []
    /// iPhone：设置页的栈。
    public var settingsPath: [SettingsPage] = []
    /// “它替你定的”点进去的：办的一件事、名字；iPhone 上“记住的事”、它里面的“发不发云端”也从这里进。
    public enum DecisionsPage: Hashable { case errand(String), names(mine: Bool), memory, consent }
    public var decisionsPath: [DecisionsPage] = []
    /// iPhone：录音页里点开的那一条（备忘编号）。
    public var voicePath: [String] = []
    /// Mac：侧栏选中的。
    public var selection: Item?
    /// 正打开着的“发给云端的原文”。
    public var detail: TurnKey?
    /// 正打开着的“为什么”（截图用的启动参数直接打开它；平常由各页自己的按钮打开）。
    public var why: DecisionQuery?
    /// 截图用：提醒页一打开就问“取消这条提醒？”（提醒编号）。
    public var cancelling: String?
    /// 截图用：“记住的事”一打开就在改这一条（编号）。
    public var editingMemory: String?
    /// 截图用：“它替你定的”一打开就只看它自己定的。
    public var decisionsMine = false
    /// 截图用：都好了的后台毛病收成的那一行一打开就展开着。
    public var showFixed = false
    /// Mac：设置里正开着“添加 iPhone”。
    public var addingPhone = false
    /// 截图用：替你点一下配对页上的“配对”。
    public var pressPair = false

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

    /// 有东西在 Mac 上彻底删了：正开着那个对话就退回列表；那一轮的“发给云端的原文”、它的“为什么”也关掉。
    public func closeErased(_ cache: Cache) {
        if path.contains(where: cache.isErased(conversation:)) { path = [] }
        if case .conversation(let id)? = selection, cache.isErased(conversation: id) { selection = nil }
        if let key = detail, cache.isErased(turn: key) { detail = nil }
        if let query = why, cache.isErased(query) { why = nil }
    }

    public func openReminders() {
        tab = .reminders
        selection = .reminders
    }

    public func openDecisions() {
        tab = .decisions
        selection = .decisions
    }

    public func openConsent() {
        tab = .decisions
        #if os(iOS)
        decisionsPath = [.memory, .consent]
        #endif
        selection = .consent
    }

    public func openMemory() {
        tab = .decisions
        #if os(iOS)
        decisionsPath = [.memory]
        #endif
        selection = .memory
    }

    /// 点“它替你定的”里的一条：说的是一条还在的提醒，去提醒页；不然去它所在的对话（一轮建的、跟进问的、看清单说的）。
    public func open(_ d: Decision, cache: Cache) {
        if let id = d.reminderID, ["remind", "heard", "followup", "time", "late"].contains(d.point),
           cache.reminders[id]?.status == .active {
            openReminders()
        } else if let c = d.conversationID {
            openConversation(c)
        } else {
            openReminders()
        }
    }

    /// 点开通知：本机有这个对话（而且有消息）就打开它；没有（比如 `push-test` 的测试推送，
    /// 后台不为它写消息，“秘书”对话可能还没建过）就打开对话列表，不停在空白的对话页上。
    public func openFromNotification(_ conversationID: String?, tab page: String? = nil, cache: Cache) {
        if let page = page.flatMap(Tab.init(rawValue:)) {
            tab = page
        } else if let id = conversationID, cache.messages[id]?.isEmpty == false {
            openConversation(id)
        } else {
            tab = .chats
            path = []
            selection = nil
        }
    }
}

/// App 启动时装好的一套。
///
/// 启动时可能什么都还读不出来：iPhone 重启后、第一次解锁以前，系统会因为位置、健康数据在后台把 App 叫起来。
/// 这时存的内容、配对的钥匙、采集都先空着，不当成没有；能读了（手机解锁、回到前台）再读一次（`reopen`），接着用。
@MainActor
@Observable
public final class Launched {
    public let model: AppModel
    public let router: Router
    public let notifications: NotificationRouter
    /// iPhone 上的采集（Mac 上没有）。没打开成时是 nil。
    public private(set) var collect: CollectHub?
    /// 采集没打开成的原因：设置和录音页上说一句，App 照常能聊天。
    public private(set) var collectFailure: String?
    let screen: String?
    let fake: FakeSecretaryClient?
    @ObservationIgnored private let makeCollect: (() throws -> CollectHub)?
    @ObservationIgnored private var started = false

    init(model: AppModel, router: Router, screen: String?, fake: FakeSecretaryClient?, makeCollect: (() throws -> CollectHub)?) {
        self.model = model
        self.router = router
        self.screen = screen
        self.fake = fake
        self.makeCollect = makeCollect
        notifications = NotificationRouter(router: router, model: model)
        openCollect()
    }

    /// App 的 `init` 里调一次。
    public func start() {
        #if os(iOS)
        // 后台任务要在启动完成前登记，这时采集打没打开都一样。
        if makeCollect != nil {
            CollectHub.registerBackgroundTasks { [weak self] in
                await self?.reopen()
                await self?.collect?.run()
            }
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

    /// 打开采集，没打开过才打开。先要读出本机存的内容：在 Mac 上删了、手机上还没清完的录音记在里面，
    /// 不知道就打开，会把它们当成没传的找回来。
    private func openCollect() {
        guard collect == nil, let makeCollect else { return }
        guard model.isLoaded else {
            collectFailure = "采集还没打开：先要读出这台设备上存的内容。"
            return
        }
        do {
            let hub = try makeCollect()
            Launch.connect(model, hub)
            collect = hub
            collectFailure = nil
            if started { hub.start() }
        } catch {
            collectFailure = "采集打不开：\(CollectError.message(error))"
        }
    }
}

/// 默认连真的后台（`LiveSecretaryClient`；配对信息和钥匙 iPhone 存在钥匙串里，Mac 版存在文件里）。
///
/// 启动参数：
/// - `-LHDemo YES`：用假后台和演示数据（`FakeSecretaryClient`），当已配好对；缓存另放一处，不和真的混。
/// - `-LHScreen pairing|conversations|chat|stage|streaming|failed|outgoing|reminders|decisions|settings|followup|inbox|daily|daily-done|collect|voice|voice-recording|voice-interrupted|voice-list|voice-memo`：
///   假后台，直接进某一页，先删掉演示的缓存（截图用）。`collect` 是设置里的“采集”页，数据源和 Mac 都是假的。
///   秘书替你定的、记下的、改的、学的（截图用）：`explain`（出差那个对话第 3 轮的“答的过程”：记下了、改了）、
///   `why-asked`、`why-heard`、`why-followup`（提醒页上打开一条明说的、听出来的、跟进的“为什么”）、`decisions-mine`
///   （只看它自己定的）、`pairing-down`（Mac：点了“配对”，后台没在跑）、`pairing-unreadable`（存着的钥匙读不出来）、`add-iphone`、`add-iphone-expired`、`add-iphone-no-url`
///   （Mac 设置里的“添加 iPhone”：二维码、过期了、隧道还没接）、`errand`、`names`（点进办的一件事、判断过的名字）、`memory`（记住的事）、`memory-edit`（正在改一条）、
///   `memory-dropped`（刚去掉一条）、`memory-empty`（什么都没记）、`why-memory`（一条的“为什么”）、`consent`（发不发云端）、`inbox-name`（答了一个名字不是隐私）、`cancel-reason`（提醒页上取消一条跟进，问原因）、`inbox-answered`（“以后都这样吗”答了“是”）、
///   `inbox-fixed`（后台的毛病好了）、`inbox-old`、`inbox-old-open`（配对以前攒下的 14 条、4 次毛病收成一行、展开）。
/// - `-LHCollect real`（和 `-LHDemo YES` 一起）：采集用这台设备真的数据源，送给 App 里的假 Mac（收到的记在
///   演示目录的 `fake-mac.jsonl`），直接进“采集”页。模拟器里验证采集用。`-LHSeedCalendar YES`：模拟器里先放三个编的日程。
///   `-LHCollectAsk health|location|motion|calendar`：启动后点一下这一类的“允许读取”（弹系统的权限框）。
/// - `-LHFresh YES`：先删掉本机缓存（演示用的那一份）。
/// - `-LHScrollBottom YES`：设置、采集、提醒这几页一打开就停在最底下（截图看最后一行有没有被标签栏挡住）；
///   “它替你定的”停在“只看它自己定的”那一行，办的一件事停在“停下来问过你的”、清单展开，一轮的留底停在答的过程的最后三段。
/// - `-LHOffline YES`：假后台连不上。`-LHNoCloud YES`：假后台没配云端，每一轮只在 Mac 上答（多一个编好的对话；
///   页名 `local`、`local-detail`、`new`：那个对话、它那一轮的留底、一个新对话）。
/// 真后台的联调参数（只用于测试：模拟器扫不了码，截图时也不点屏幕）：
/// - `-LHPairLine '<配对那一行>'`：还没配对就拿这一行配对。Mac 版 `-LHPair YES`：还没配对就跟后台要一份配上，和点“配对”一样，
///   只是不接着问通知的权限、不设成登录时打开。
/// - `-LHAsk '问题'`：同步完开一个新对话问这一句；带 `-LHAskIn 对话编号` 就问在那个对话里。
/// - `-LHReminder '文字:done|skip|cancel'`：同步完对这条提醒点“完成这一次 / 跳过下一次 / 以后都不提醒”。
/// - `-LHSeedCalendar YES`、`-LHCollectAsk 类`：模拟器里验证采集用（见下面的 `-LHCollect real`）。
/// - `-LHOpen 对话编号`：打开这个对话。`-LHShowTurn 对话编号/轮次`：打开这一轮的“发给云端的原文”。
/// - `-LHTab reminders|decisions|memory|consent|settings|collect|voice`：切到提醒、“它替你定的”、“记住的事”、“发不发云端”、设置、设置里的“采集”，或录音页。
///   Mac 版 `add-iphone`：设置里的“添加 iPhone”（设置窗口要开着，和 `-LHShotView settings` 一起用）。
/// - `-LHErrand 编号`：打开“它替你定的”里办的这一件事。
/// - `-LHVoiceFile 文件`（可以给几次）：模拟器里把现成的 `.aac`（ADTS）当成刚录完的；`-LHUploadPause 秒`：传录音时每传一块停一下；
///   `-LHVoiceDelete newest`：删掉最新一条还没传的录音；`-LHMemo newest`：取一次转出的文字，点开最新的一条。
@MainActor
public enum Launch {
    public static func make() -> Launched {
        let defaults = UserDefaults.standard
        let screen = defaults.string(forKey: "LHScreen")
        let device = DeviceInfo.thisDevice
        let router = Router()

        guard screen != nil || defaults.bool(forKey: "LHDemo") else {
            let store = FileStore.standard()
            #if os(macOS)
            let credentials = FileCredentialStore(url: store.directory.appending(path: "credentials.json"))
            #else
            let credentials = KeychainCredentialStore.forThisApp()
            #endif
            let client = LiveSecretaryClient(store: credentials)
            let model = AppModel(client: client, device: device, store: store, pairing: client.atLaunch.pairing,
                                 keysProblem: client.atLaunch.problem)
            model.onErased = { Task { await SystemHooks.withdrawErased(model) } }
            #if os(macOS)
            model.onArrival = { message, title in
                if model.notifications { SystemHooks.announce(message, conversationTitle: title, model) }
            }
            model.onErasedMemos = { _ in }      // 这台上没有录音，没有要删的
            let app = Launched(model: model, router: router, screen: nil, fake: nil, makeCollect: nil)
            #else
            model.shareErased = { try credentials.share(erased: $0) }
            let pause = defaults.object(forKey: "LHUploadPause").map { _ in Duration.milliseconds(Int(defaults.double(forKey: "LHUploadPause") * 1000)) }
            let app = Launched(model: model, router: router, screen: nil, fake: nil) {
                let hub = try CollectHub.real(root: store.directory, uploader: client, chunkPause: pause)
                hub.recorder.notify = { VoiceText.notify($0) }
                hub.recorder.askNotifications = { await SystemHooks.askNotificationsOnce(model) }
                return hub
            }
            #endif
            app.notifications.install()
            return app
        }

        let store = FileStore.standard(demo: true)
        if screen != nil || defaults.bool(forKey: "LHFresh") {
            try! store.reset()
            try! Collector.erase(root: store.directory)
        }
        let pairing = screen?.hasPrefix("pairing") == true ? nil
            : Pairing(deviceID: device.platform == .ios ? "dev_3fa109bc77de0a1b" : "dev_5b2e8d14c9a07f36",
                      url: "https://s.example.org/lh", local: "http://127.0.0.1:8091/lh", pairedMs: Clock.nowMs)
        var options = FakeSecretaryClient.Options()
        options.offline = defaults.bool(forKey: "LHOffline")
        options.cloud = !defaults.bool(forKey: "LHNoCloud")
        switch screen {
        case "stage": options.holdAfter = options.cloud ? 2 : 1      // 停在“换代号”（没配云端的停在“查资料”）
        case "streaming": options.holdAfter = 30   // 停在回答到一半
        case "pairing-down": options.offline = true
        case "pairing-unreadable": options.keys = .broken
        case "add-iphone-no-url": options.url = ""
        case "add-iphone-expired": options.inviteFor = .seconds(1)
        case "inbox-old", "inbox-old-open": options.oldOutages = true
        default: break
        }
        let fake = FakeSecretaryClient.demo(device: device, deviceID: pairing?.deviceID, options: options)
        let model = AppModel(client: fake, device: device, store: store, pairing: pairing, keysProblem: options.keys)
        #if os(iOS)
        let app = Launched(model: model, router: router, screen: screen ?? "", fake: fake) {
            defaults.string(forKey: "LHCollect") == "real"
                ? try CollectHub.real(root: store.directory, uploader: FakeMac(log: store.directory.appending(path: "fake-mac.jsonl")))
                : try CollectHub.demo(root: store.directory, memos: screen == "voice-list" || screen == "voice-memo" || screen == "collect",
                                      recordingFor: screen == "voice-recording" || screen == "voice-interrupted" ? 83 : 0)
        }
        #else
        let app = Launched(model: model, router: router, screen: screen ?? "", fake: fake, makeCollect: nil)
        #endif
        app.notifications.install()
        return app
    }

    /// 删除通知里的录音交给录音页那一层；启动时先把上次没清完的清掉，再找回没收尾的录音。
    static func connect(_ model: AppModel, _ collect: CollectHub) {
        model.onErasedMemos = { try await collect.eraseMemos($0) }
        collect.beforeRecovery = { [weak model] in await model?.clearErasedMemos() }
    }

    #if os(iOS)
    /// 录音页的启动参数（联调、截图用；配没配对都管用）。模拟器里不录真的声音：`-LHVoiceFile 文件` 把现成的 `.aac`（ADTS）
    /// 当成刚录完的（可以给几次）；`-LHVoiceDelete newest`；`-LHMemo newest`。
    private static func voiceArgs(_ collect: CollectHub, _ router: Router) async {
        let args = ProcessInfo.processInfo.arguments
        func arg(_ name: String) -> String? {
            args.firstIndex(of: name).flatMap { $0 + 1 < args.count ? args[$0 + 1] : nil }
        }
        // -LHVoiceDelete newest：删掉最新一条还没传到 Mac 的录音（不点屏幕上的确认框）。
        if arg("-LHVoiceDelete") == "newest" {
            await collect.refresh()
            if let memo = collect.status.memos.first(where: { $0.state == .pending }) {
                router.tab = .voice
                do {
                    try await collect.deleteMemo(memo)
                } catch {
                    print("删不了录音：\(SecretaryError.message(error))")
                }
            }
        }
        for (i, a) in args.enumerated() where a == "-LHVoiceFile" && i + 1 < args.count {
            router.tab = .voice
            do {
                try await collect.importRecording(URL(filePath: args[i + 1]))
            } catch {
                print("放不进录音：\(error.localizedDescription)")
            }
        }
        // -LHMemo newest：取一次文字，点开最新的一条备忘（截图看全文用）。
        if arg("-LHMemo") == "newest" {
            await collect.fetchTexts(opening: true)
            if let memo = collect.status.memos.first {
                router.tab = .voice
                router.voicePath = [memo.id]
            }
        }
    }
    #endif

    /// 启动后：按启动参数配对、提问，或者把界面摆到那一页。
    public static func play(_ app: Launched) async {
        let model = app.model, router = app.router
        guard let fake = app.fake else {
            await app.reopen()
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
            #if os(macOS)
            if !model.isPaired, UserDefaults.standard.bool(forKey: "LHPair") {
                do {
                    try await model.pairHere()
                } catch {
                    print("配对失败：\(SecretaryError.message(error))")
                    return
                }
            }
            #endif
            #if os(iOS)
            // 没配对：录音页照样能用（录好的留在手机上，配对以后才传）；对话、提醒两页是配对页。
            if !model.isPaired {
                if let collect = app.collect { await voiceArgs(collect, router) }
                switch arg("-LHTab") {
                case "voice": router.tab = .voice
                case "settings": router.tab = .settings
                default: break
                }
                return
            }
            #endif
            guard model.isPaired else { return }
            await synced(model)
            #if os(iOS)
            if let collect = app.collect { await prepareCollect(collect) }
            #endif
            // 提醒的动作：“文字:done|skip|cancel”，对还在提醒的、文字一样的那条（重复提醒的按钮在截图时不点）。
            if let spec = arg("-LHReminder")?.split(separator: ":"), spec.count == 2,
               let r = model.cache.reminders.values.first(where: { $0.text == spec[0] && $0.status == .active }) {
                do {
                    switch spec[1] {
                    case "done": try await model.complete(r)
                    case "skip": try await model.skipNext(r)
                    default: try await model.cancel(r)
                    }
                } catch {
                    print("改提醒出错：\(SecretaryError.message(error))")
                }
            }
            if let question = arg("-LHAsk") {
                if let id = arg("-LHAskIn") {
                    router.openConversation(id)
                } else {
                    router.newConversation()
                }
                model.send(question, in: router.path[0])
            }
            if let id = arg("-LHOpen") {
                router.openConversation(id)
            }
            #if os(iOS)
            if let collect = app.collect { await voiceArgs(collect, router) }
            #endif
            if let key = arg("-LHShowTurn")?.split(separator: "/"), key.count == 2, let turn = Int(key[1]) {
                router.openConversation(String(key[0]))
                router.detail = TurnKey(conversationID: String(key[0]), turn: turn)
            }
            if let id = arg("-LHErrand") {
                router.openDecisions()
                router.decisionsPath = [.errand(id)]
            }
            switch arg("-LHTab") {
            case "reminders": router.openReminders()
            case "decisions": router.openDecisions()
            case "memory": router.openMemory()
            case "consent": router.openConsent()
            case "settings": router.tab = .settings
            case "collect":
                router.tab = .settings
                router.settingsPath = [.collect]
            case "voice": router.tab = .voice
            case "add-iphone": router.addingPhone = true
            default: break
            }
            return
        }
        #if os(iOS)
        if UserDefaults.standard.string(forKey: "LHCollect") == "real", let collect = app.collect {
            router.tab = .settings
            router.settingsPath = [.collect]
            await prepareCollect(collect)
            return
        }
        #endif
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
        case "inbox", "inbox-old":
            router.openConversation(FakeDemo.inbox)
        case "inbox-old-open":
            router.showFixed = true
            router.openConversation(FakeDemo.inbox)
        case "inbox-fixed":
            await synced(model)
            await fake.outage(from: Clock.nowMs - 160 * 60_000, until: Clock.nowMs - 5 * 60_000)
            router.openConversation(FakeDemo.inbox)
        case "daily":
            router.openConversation(FakeDemo.daily)
        case "daily-done":
            // 吃药的这一次标完成以后，卡片上写“这次已完成”和下一次。
            await synced(model)
            try? await model.complete(model.cache.reminders["rem-pill"]!)
            router.openConversation(FakeDemo.daily)
        case "failed":
            router.openConversation(FakeDemo.vaccine)
        case "outgoing":
            router.openConversation(FakeDemo.review)
            await synced(model)
            router.detail = TurnKey(conversationID: FakeDemo.review, turn: 1)
        case "new":
            router.newConversation()
        case "local":
            router.openConversation(FakeDemo.parking)
        case "local-detail":
            router.openConversation(FakeDemo.parking)
            await synced(model)
            router.detail = TurnKey(conversationID: FakeDemo.parking, turn: 1)
        case "explain":
            router.openConversation(FakeDemo.trip)
            await synced(model)
            router.detail = TurnKey(conversationID: FakeDemo.trip, turn: 3)
        case "why-asked", "why-heard", "why-followup":
            let id = ["why-asked": "rem-vaccine", "why-heard": "rem-memo", "why-followup": "rem-call"][app.screen!]!
            router.openReminders()
            await synced(model)
            router.why = DecisionQuery(reminderID: id)
        case "cancel-reason":
            router.openReminders()
            await synced(model)
            router.cancelling = "rem-call"
        case "decisions-mine":
            router.decisionsMine = true
            router.openDecisions()
        case "errand":
            router.openDecisions()
            router.decisionsPath = [.errand(FakeDemo.errand)]
        case "names":
            router.openDecisions()
            router.decisionsPath = [.names(mine: false)]
        case "memory":
            router.openMemory()
        case "memory-edit":
            router.editingMemory = "f1"
            router.openMemory()
        case "memory-dropped":
            router.openMemory()
            while model.memory == nil { try? await Task.sleep(for: .milliseconds(100)) }
            try? await model.drop(model.memory![1])
        case "memory-empty":
            for e in (try? await fake.memory().memory) ?? [] { _ = try? await fake.rewrite(memory: e.id, nil, seen: e.line) }
            await synced(model)
            router.openMemory()
        case "consent":
            router.openConsent()
        case "why-memory":
            router.openMemory()
            await synced(model)
            router.why = DecisionQuery(memoryID: "f2")
        case "inbox-name":
            await synced(model)
            try? await model.answer(model.cache.learns["learn-name"]!, .no)
            router.openConversation(FakeDemo.review)
        case "inbox-answered":
            await synced(model)
            try? await model.answer(model.cache.learns["learn-demo"]!, .yes)
            router.openConversation(FakeDemo.inbox)
        case "stage", "streaming":
            router.openConversation(FakeDemo.review)
            await synced(model)
            model.send("林晓雨那边要的预算表，我改到哪了？", in: FakeDemo.review)
        case "reminders":
            router.openReminders()
        case "decisions":
            router.openDecisions()
        case "settings":
            router.tab = .settings
        case "pairing-down":
            router.pressPair = true
        case "add-iphone", "add-iphone-expired", "add-iphone-no-url":
            router.addingPhone = true
        case "collect":
            router.tab = .settings
            router.settingsPath = [.collect]
        case "voice", "voice-list":
            router.tab = .voice
        case "voice-memo":
            // 点开一条转好了的备忘：全文按段列出。
            router.tab = .voice
            #if os(iOS)
            if let collect = app.collect {
                while !collect.status.memos.contains(where: { $0.text?.status == .done }) {
                    try? await Task.sleep(for: .milliseconds(100))
                    await collect.refresh(auth: false)
                }
                router.voicePath = [collect.status.memos.first { $0.text?.status == .done }!.id]
            }
            #endif
        case "voice-recording":
            router.tab = .voice
            #if os(iOS)
            await app.collect?.recorder.start()
            #endif
        case "voice-interrupted":
            // 录了一段被打断：前面那段存成一条，等着接着录。
            router.tab = .voice
            #if os(iOS)
            if let collect = app.collect {
                await collect.recorder.start()
                (collect.recorder.engine as? FakeRecorderEngine)?.interrupt()
            }
            #endif
        default:
            break
        }
    }

    #if os(iOS)
    /// 模拟器里验证采集：`-LHSeedCalendar YES` 先放三个编的日程；`-LHCollectAsk 类` 点一下这一类的“允许读取”。
    private static func prepareCollect(_ collect: CollectHub) async {
        #if targetEnvironment(simulator)
        if UserDefaults.standard.bool(forKey: "LHSeedCalendar"), let calendar = collect.collector.sources.calendar as? EventKitSource {
            do {
                try calendar.seedForSimulator()
            } catch {
                print("放不进编的日程：\(error.localizedDescription)")
            }
        }
        #endif
        if let ask = UserDefaults.standard.string(forKey: "LHCollectAsk").flatMap(CollectCategory.init(rawValue:)) {
            do {
                try await collect.request(ask)
            } catch {
                print("请求权限出错：\(SecretaryError.message(error))")
            }
        }
    }
    #endif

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
