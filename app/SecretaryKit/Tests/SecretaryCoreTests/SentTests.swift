import Foundation
import Testing
@testable import SecretaryCore

/// 发没发给云端：回答下面、留底页说的都看 `cloud_called`（接口 3.3 一轮的留底），不看谁答的。数据是编的。
struct SentTests {
    /// `GET /v1/conversations/{id}/turns/{turn}` 的回答：Mac 上答的一轮，你点了发以后的样子。
    func detail(called: Bool, resent: String?, by: String = "local", status: String = "done") throws -> TurnDetail {
        try JSONDecoder().decode(TurnDetail.self, from: Data("""
        {"turn":{"conversation_id":"c","turn":1,"question_message_id":"q","answer_message_id":"c/1","status":"\(status)","error":null,"error_code":null,
                 "cloud_called":\(called),"started_ms":1,"ended_ms":2,"model":"m","answered_by":"\(by)"},
         "seq":9,"explain":[],
         "record":{"status":"\(status)","question":"问","answer":"答","cloud_called":\(called),"answered_by":"\(by)",
                   "outgoing":\(called ? #"{"model":"编的","messages":[{"role":"user","content":"问"}]}"# : "null"),"resent":\(resent ?? "null")}}
        """.utf8))
    }

    /// 发出去过的：哪儿都不说没发，写明回答是 Mac 上的、重答走到了哪一步。
    @Test(arguments: [
        (#"{"state":"sending","by":"once"}"#, "正在发给云端重答"),
        (#"{"state":"failed","by":"once","error":"CloudUnavailable","error_code":"cloud"}"#, "发给云端重答，没答成"),
        (#"{"state":"interrupted","by":"once"}"#, "发给云端重答，没答完 Mac 上的入口就重启了"),
        (#"{"state":"gone","by":"once","why":"编的"}"#, "发给过云端；用到的东西后来彻底删了，没有云端的回答"),
        (#"{"state":"withdrawn","by":"once","why":"编的","back":["health"]}"#, "以前发给过云端，没答成；这次没有发"),
        (#"{"state":"failed","by":"once","error":"DictionaryError","error_code":"dictionary"}"#, "以前发给过云端，没答成；这次没有发"),
    ])
    func sentButAnsweredHere(_ resent: String, _ went: String) throws {
        let d = try detail(called: true, resent: resent)
        #expect(d.whoAnswered == "Mac 上的回答（\(went)）")
        #expect(d.turn.answerLabel == "发给过云端；这是 Mac 上的回答" && !d.turn.stayedOnMac)
        #expect(d.title == "发给云端的原文" && d.about.contains("发给云端的全部内容"))
        for text in [d.title, d.about, d.turn.answerLabel] { #expect(!text.contains("没发") && !text.contains("没有发")) }
    }

    /// 真的没发出去的才说没发。点过发、没发成的也写明。
    @Test func neverSent() throws {
        let plain = try detail(called: false, resent: nil)
        #expect(plain.whoAnswered == "只在 Mac 上答（没发给云端）" && plain.turn.answerLabel == "只在 Mac 上答的，没发给云端")
        #expect(plain.title == "这一轮的留底" && plain.about.contains("什么都没发给云端"))
        for state in [#"{"state":"withdrawn","why":"编的"}"#, #"{"state":"gone","why":"编的"}"#, #"{"state":"interrupted"}"#,
                      #"{"state":"failed","error_code":"dictionary"}"#] {
            let d = try detail(called: false, resent: state)
            #expect(d.whoAnswered == "只在 Mac 上答（你点过发，没有发出去）" && d.turn.stayedOnMac && d.about == plain.about)
        }
    }

    /// 云端答的，和没答出来的。
    @Test func answeredByTheCloud() throws {
        let d = try detail(called: true, resent: #"{"state":"done","by":"once"}"#, by: "cloud")
        #expect(d.whoAnswered == nil && d.turn.answerLabel == "发给云端的原文" && d.title == "发给云端的原文")
        let failed = try detail(called: false, resent: nil, by: "cloud", status: "failed")
        #expect(failed.title == "这一轮的留底" && failed.about.contains("什么都没发给云端"))
    }
}
