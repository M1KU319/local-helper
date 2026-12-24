import Foundation

/// 客户端报给界面的错。`message` 直接显示给人看。
public enum SecretaryError: Error, Sendable, Hashable {
    /// 里面的接口回的错（第 3.5 节）：HTTP 状态 + 代号 + 中文说明。`turn_running` 带轮次。
    case api(status: Int, code: String, detail: String, turn: Int?)
    /// 还没配对，或者本机的配对信息没了。
    case notPaired
    /// 存着的配对钥匙现在读不出来。不是没配对：不生成新钥匙，不盖掉旧的。
    case keysUnreadable(KeysProblem)
    /// 配对请求被外层 401 拒了：Mac 上没有可用的配对码（过期、用过）。
    case noPairCode
    // 外层错误（1.7）谁都能伪造：只提示，不删钥匙、不重新配对、不自动重发。
    /// 外层 `400 #date`：这台设备的时间和 Mac 差太多。
    case clockSkew
    /// 外层 `400 #ohttp-key`：Mac 的这把钥匙已删。
    case needsRepair
    /// 外层 `400`，没有正文：格式不对或解不开。
    case undecryptable
    /// 外层 `401`：设备不认、已吊销、签名不对、重放。
    case rejected
    /// 外层 `404`、`413`、`415`：App 的 bug。
    case appBug(status: Int)
    /// 外层 `502/503/504/52x/530` 和其他：Cloudflare 连不上家里的 Mac（或者拦了）。
    case macUnreachable
    /// 回答里有一块解不开：整条作废。
    case badResponse
    /// 手机自己没网。
    case offline
    /// 回答流没收到最后一块就断了。
    case incomplete
    /// 拿到的不是能用的配对内容。
    case badInvite(String)
    /// Mac 版跟同一台 Mac 上的后台要配对内容，后台没在跑。
    case backendDown
    /// 后台不说第 1 版协议。
    case outdated
    /// 在 Mac 上彻底删了（410 erased）：本机那一份也删了。`what`：这个对话、这一轮、这条提醒。
    case erased(String)
    /// 传文件的这一块不是接着 Mac 收到的地方（409 offset_mismatch）：从 `received` 接着传（接口 3.7）。
    case offsetMismatch(received: Int)
    /// 这一批引用的文件 Mac 还没有（409 missing_blobs）：传了这些再送（接口 3.6）。
    case missingBlobs([String])
    /// 你改、去掉、撤销的那一条，Mac 上已经不是你看到的那一句（409 changed）：什么都没写，带回现在的那一条（接口 3.10）。
    case memoryChanged(MemoryEntry)
    /// 你点的那张问发不发云端的卡片，Mac 上现在问的已经不是你看到的那几类（409 changed）：什么都没写、没发，带回现在的
    /// 那一问和那条消息（接口 3.12）。
    case cardChanged(Learn, Message)
    /// 忘掉配对时，这台设备上存的对话删不掉：配对没有动。
    case notWiped(String)

    public var message: String {
        switch self {
        case .api(_, "busy", _, _): "同时在跑的回答太多，等一轮结束再发。"
        case .api(_, _, let detail, _): detail
        case .notPaired: "还没和 Mac 配对。"
        case .keysUnreadable(let why): "配对的钥匙现在读不出来：\(why.text)。"
        case .noPairCode: "Mac 上没有可用的配对码（过期或用过了）。在 Mac 上重新生成二维码再扫。"
        case .clockSkew: "这台设备的时间不对，请在系统设置里打开“自动设置”。"
        case .needsRepair: "Mac 换了钥匙，需要重新配对。"
        case .undecryptable: "Mac 解不开这个请求。"
        case .rejected: "被 Mac 拒了，这台设备可能已被吊销。"
        case .appBug(let status): "App 出错了（外层 \(status)）。"
        case .macUnreachable: "连不上家里的 Mac，稍后再试。"
        case .badResponse: "Mac 的回答解不开，这条作废了。"
        case .offline: "没有网络。"
        case .incomplete: "连接断了，回答还在 Mac 上继续，之后会同步过来。"
        case .badInvite(let why): why
        case .backendDown: "秘书后台没在跑。"
        case .outdated: "Mac 上的后台和这个 App 版本对不上，先更新。"
        case .erased(let what): "\(what)已经在 Mac 上彻底删了，这台设备上的也删了。"
        case .offsetMismatch(let received): "Mac 收到第 \(received) 字节，从那里接着传。"
        case .missingBlobs(let missing): "Mac 还没有这一批引用的 \(missing.count) 个文件。"
        case .memoryChanged(let now): "这一条在别处改过了，现在是「\(now.line)」\(now.statusText.map { "（\($0)）" } ?? "")。刚才的没有写，看一眼再点一次。"
        case .cardChanged(let now, _): "这张卡片刚换过：现在问的是\(now.line)。看一眼再点。"
        case .notWiped(let why): "这台设备上存的对话删不掉（\(why)）。没有忘掉配对，还照常用；再点一次试试。"
        }
    }

    /// 请求发出去了，回答没收到（连不上、断了、解不开）：不知道 Mac 收没收到。
    public var lostAnswer: Bool {
        switch self {
        case .macUnreachable, .offline, .incomplete, .badResponse: true
        default: false
        }
    }

    /// 发一句话时出了这个错：确实没送到，还是说不准。只有根本没送出去的、Mac 自己在加密层里说不收的，才算确实没送到。
    /// 别的都说不准：外层的回答谁都能伪造；断了、连不上，可能是 Mac 收下以后才断的；Mac 出了错（500），可能已经记下了。
    public static func undelivered(_ error: any Error) -> Undelivered {
        switch error {
        case SecretaryError.api(status: 500, code: _, detail: _, turn: _): .unknown("Mac 那边出错了。")
        case SecretaryError.api, SecretaryError.notPaired, SecretaryError.keysUnreadable, SecretaryError.badInvite,
             SecretaryError.offline: .failed(message(error))
        case SecretaryError.incomplete: .unknown("连接断了。")
        case SecretaryError.badResponse: .unknown("Mac 的回答解不开。")
        default: .unknown(message(error))
        }
    }

    /// 任何错误的中文说法。
    public static func message(_ error: any Error) -> String {
        (error as? SecretaryError)?.message ?? error.localizedDescription
    }
}

/// 你说的一句，没等到 Mac 说“收下了”。重发用同一个编号，Mac 认得出是同一句，不会记两遍。
public enum Undelivered: Sendable, Hashable {
    /// 确实没送到：原因。
    case failed(String)
    /// 不知道送到没有：怎么断的。
    case unknown(String)

    public var text: String {
        switch self {
        case .failed(let why): "没发出去：\(why)"
        case .unknown(let how): "\(how)不知道送到没有，点重发不会发两遍。"
        }
    }
}

/// 配对的钥匙为什么读不出来。
public enum KeysProblem: Sendable, Hashable {
    /// 手机重启以后还没解锁过，系统不让读。
    case locked
    /// 读到了，内容解不开。
    case broken
    /// 系统不让读，或者读的时候出了错：系统的说法。
    case refused(String)

    public var text: String {
        switch self {
        case .locked: "手机重启以后还没解锁过，解锁一次就能读"
        case .broken: "存的内容坏了，解不开"
        case .refused(let why): "系统没让读（\(why)）"
        }
    }
}
