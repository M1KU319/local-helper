import Foundation

/// 客户端报给界面的错。`message` 直接显示给人看。
public enum SecretaryError: Error, Sendable, Hashable {
    /// 里面的接口回的错（第 3.5 节）：HTTP 状态 + 代号 + 中文说明。`turn_running` 带轮次。
    case api(status: Int, code: String, detail: String, turn: Int?)
    /// 外层 `400 #ohttp-key`：Mac 的旧钥匙作废了。外层错误可能是假的，只提示，不删钥匙。
    case needsRepair
    /// 外层 `401`：设备不认、已吊销、签名不对。同上，只提示。
    case rejected
    /// 外层 `502/503/504/52x/530`：Cloudflare 连不上家里的 Mac。
    case macUnreachable
    /// 手机自己没网。
    case offline
    /// 回答流没收到最后一块就断了。
    case incomplete
    /// 扫到或粘贴的不是能用的配对内容。
    case badInvite(String)
    /// 后台不说第 1 版协议。
    case outdated

    public var message: String {
        switch self {
        case .api(_, _, let detail, _): detail
        case .needsRepair: "Mac 换了钥匙，需要重新配对。"
        case .rejected: "被 Mac 拒了，这台设备可能已被吊销。"
        case .macUnreachable: "连不上家里的 Mac，稍后再试。"
        case .offline: "没有网络。"
        case .incomplete: "连接断了，回答还在 Mac 上继续，之后会同步过来。"
        case .badInvite(let why): why
        case .outdated: "Mac 上的后台和这个 App 版本对不上，先更新。"
        }
    }

    /// 任何错误的中文说法。
    public static func message(_ error: any Error) -> String {
        (error as? SecretaryError)?.message ?? error.localizedDescription
    }
}
