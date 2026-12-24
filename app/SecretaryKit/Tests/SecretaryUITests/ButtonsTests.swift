import Foundation
import SwiftUI
import Testing
@testable import SecretaryCore
@testable import SecretaryUI

/// 按钮点了以后：同一件不送两遍；配好以后替你打开的两件互不挡；跳过下一次没跳成要说；点的链接整条看得到。
@MainActor
struct ButtonsTests {
    struct Broken: LocalizedError { var errorDescription: String? { "编的错" } }

    /// 在路上时再点（同一个按钮、旁边那个按钮）都不送；回来以后可以再点。没成的原因留着。
    @Test func oneAtATime() async throws {
        let sending = Sending()
        var sent: [String] = []
        let (gate, open) = AsyncStream<Void>.makeStream()
        let first = sending.run("a") {
            sent.append("这次发")
            for await _ in gate { break }
            throw Broken()
        }
        #expect(sending.ids == ["a"])
        #expect(sending.run("a") { sent.append("这类不发") } == nil)
        await sending.run("b") { sent.append("别的") }?.value
        open.yield()
        await first?.value
        #expect(sent.sorted() == ["别的", "这次发"].sorted() && sending.ids.isEmpty && sending.failure == "编的错")
        await sending.run("a") { sent.append("再点一次") }?.value
        #expect(sent.last == "再点一次")
    }

    /// 登录项没设成，通知照样打开；哪一件没成、为什么，一件一句，主页面上写着。成了、点了“知道了”就没了。
    @Test func oneStepFailingDoesNotStopTheOther() async {
        let setup = Setup()
        var done: [Setup.Step] = []
        await setup.run([(.notifications, { throw Broken() }), (.loginItem, { done.append(.loginItem) })])
        #expect(done == [.loginItem])
        #expect(setup.lines.map(\.text) == ["没能打开“通知”：编的错。可以在设置里再开一次。"])
        await setup.run([(.notifications, { done.append(.notifications) }), (.loginItem, { throw Broken() })])
        #expect(done == [.loginItem, .notifications])
        #expect(setup.lines.map(\.text) == ["没能打开“登录时自动打开”：编的错。可以在设置里再开一次。"])
        setup.clear(.loginItem)
        #expect(setup.lines.isEmpty)
    }

    /// 屏幕上那一次已经响过了、挪过了：Mac 什么都没改，说没跳；真的跳了不说；同一下又点了一遍，跳过的还是那一次，也不说。
    @Test func skippingAnOccurrenceThatIsNotNextSaysSo() async throws {
        let device = DeviceInfo(name: "编的 Mac", platform: .macos, appVersion: "1", osVersion: "1")
        let fake = FakeSecretaryClient.demo(device: device, deviceID: "dev_test0000000000", options: .init(pace: .zero, deltaPace: .zero))
        let model = AppModel(client: fake, device: device, store: nil, pairing: nil)
        try await model.syncOnce(wait: 0)
        let shown = try #require(model.cache.reminders["rem-pill"])
        await fake.fire("rem-pill")
        #expect(try await RemindersView.skipNext(shown, model) == "这一次已经过了，没跳。")

        let next = try #require(model.cache.reminders["rem-pill"])
        #expect(next.dueMs > shown.dueMs)
        _ = try await fake.update(reminder: "rem-pill", .due(next.dueMs + 600_000))
        #expect(try await RemindersView.skipNext(next, model) == "这一次改过时间了，没跳。")

        let now = try #require(model.cache.reminders["rem-pill"])
        #expect(try await RemindersView.skipNext(now, model) == nil)
        #expect(try #require(model.cache.reminders["rem-pill"]).dueMs > now.dueMs)
        #expect(try await RemindersView.skipNext(now, model) == nil)
    }

    #if os(macOS)
    /// 主机名特别长：那一张跟着变高，尾巴上真正的域名不截掉。
    @Test func aLongHostIsShownWhole() throws {
        func height(_ url: String) throws -> CGFloat {
            NSHostingController(rootView: LinkSheet(link: AskedLink(url: try #require(URL(string: url))))).sizeThatFits(in: CGSize(width: 460, height: 2000)).height
        }
        let long = Array(repeating: "bank-example-com-account-signin", count: 7).joined(separator: ".") + ".evil.example"
        #expect(try height("https://\(long)/") > height("https://evil.example/") + 60)
    }
    #endif
}

extension FakeSecretaryClient {
    /// 重复的提醒到点响了：下一次往后挪一个周期。
    func fire(_ id: String) {
        var r = world.reminders[id]!
        r.firedMs = r.dueMs
        r.dueMs += world.periods[id]!
        world.put(r)
    }
}
