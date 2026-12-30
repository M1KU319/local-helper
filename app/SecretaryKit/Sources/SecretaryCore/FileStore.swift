import Foundation

/// 这个 App 在本机存东西的目录。标成不进 iCloud 备份（接口第 8 节）。发件箱、录音、手写的记录在它下面（SecretaryCollect）；
/// 配对信息和钥匙由客户端自己存：iPhone 在钥匙串，Mac 版在同一个目录的 `credentials.json`。
public struct FileStore: Sendable {
    public let directory: URL

    /// 目录这时建不出来（空间满了）也照样打开：由往里写的人报。
    public init(directory: URL) {
        self.directory = directory
        try? prepare()
    }

    private func prepare() throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var dir = URL(filePath: directory.path, directoryHint: .isDirectory)
        if try dir.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup != true {
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try dir.setResourceValues(values)
        }
    }

    /// iPhone：App 自己的 Application Support 下的 `Secretary/`。Mac 版没有沙盒，Application Support 是所有程序共用的：目录用 bundle id 当名字。
    public static func standard() -> FileStore {
        #if os(macOS)
        let name = Bundle.main.bundleIdentifier!
        #else
        let name = "Secretary"
        #endif
        return FileStore(directory: URL.applicationSupportDirectory.appending(path: name, directoryHint: .isDirectory))
    }

    /// 旧版存过、这一版不用的文件：对话缓存、没送到的话、旧开关，没装成块的定位点（`collect/track.jsonl`）、
    /// 日历的清单（`collect/calendar.json`）。不送、不改、不删，只告诉你还在。
    /// 只从 `cache.json` 里读一样：在 Mac 上彻底删了、旧版没来得及从这台设备上删干净的录音是哪几条（SecretaryCollect 的 `Collector.eraseOld`）。
    static let retired = ["cache", "unsent", "device", "collect/calendar"].flatMap { ["\($0).json", "\($0).broken.json"] } + ["collect/track.jsonl"]

    /// 上面那些里现在还在的。
    public var leftovers: [String] {
        Self.retired.filter { FileManager.default.fileExists(atPath: directory.appending(path: $0).path) }
    }
}
