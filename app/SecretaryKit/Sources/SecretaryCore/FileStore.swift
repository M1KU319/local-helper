import Foundation

/// 本机的三个文件：`cache.json`（对话缓存）、`unsent.json`（Mac 还没收下的话）、`device.json`（这台设备的开关）。
/// 目录标成不进 iCloud 备份（接口第 8 节）。配对信息和钥匙由客户端自己存：iPhone 在钥匙串，Mac 版在同一个目录的 `credentials.json`。
///
/// 缓存随时能从 Mac 重新同步，没送达的话只有这一份：所以分开存，缓存坏了、游标重置都不碰它。没有配对就没有 `cache.json`；
/// 没有没送达的话就没有 `unsent.json`。
public struct FileStore: Sendable {
    public let directory: URL
    /// 写一个文件：要么整个换成新的，要么原来的不动。
    var write: @Sendable (Data, URL) throws -> Void = { try $0.write(to: $1, options: .atomic) }

    /// 目录这时建不出来（空间满了）也照样打开：每次写之前再建，写不进由写的人报。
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
    /// `demo`：演示数据的那一份，另放一处。
    public static func standard(demo: Bool = false) -> FileStore {
        #if os(macOS)
        let name = Bundle.main.bundleIdentifier!
        #else
        let name = "Secretary"
        #endif
        return FileStore(directory: URL.applicationSupportDirectory.appending(path: demo ? name + "-demo" : name,
                                                                              directoryHint: .isDirectory))
    }

    var cacheURL: URL { directory.appending(path: "cache.json") }
    var unsentURL: URL { directory.appending(path: "unsent.json") }
    var deviceURL: URL { directory.appending(path: "device.json") }

    /// 打开 App 时读出来的。
    public struct Stored: Sendable {
        /// 没送达的话已经并在里面。
        public var cache = Cache()
        public var device = DeviceState()
        /// `unsent.json` 里现在写着的（和 `cache.undelivered` 不一样就要重写）。
        var unsent: [Message] = []
        /// 坏了、改名放到一边的文件名。
        public var setAside: [String] = []
    }

    /// 读三个文件。没有的从空的开始。内容坏了（解不开）的改名成 `….broken.json` 放在一边，记进 `setAside`。
    /// 文件在、却读不了（手机重启后还没解锁过、没有权限）抛错：这时不能当成空的，更不能拿空的盖上去。
    public func load() throws -> Stored {
        let cache = try JSONFile.read(cacheURL), unsent = try JSONFile.read(unsentURL), device = try JSONFile.read(deviceURL)
        var out = Stored()
        out.cache = try JSONFile.decode(Cache.self, cache, from: cacheURL, aside: &out.setAside) ?? Cache()
        out.unsent = try JSONFile.decode([Message].self, unsent, from: unsentURL, aside: &out.setAside) ?? []
        out.device = try JSONFile.decode(DeviceState.self, device, from: deviceURL, aside: &out.setAside) ?? DeviceState()
        for m in out.unsent { out.cache.add(unsent: m) }
        for m in out.cache.undelivered { out.cache.mark(unsent: m.id, in: m.conversationID, .unknown("App 关掉以前没等到 Mac 收下。")) }
        return out
    }

    public func save(_ cache: Cache) throws { try put(cache, cacheURL) }

    func dropCache() throws { try JSONFile.remove([cacheURL]) }

    func save(unsent: [Message]) throws {
        if unsent.isEmpty { try JSONFile.remove([unsentURL]) } else { try put(unsent, unsentURL) }
    }

    public func save(_ state: DeviceState) throws { try put(state, deviceURL) }

    private func put(_ value: some Encodable, _ url: URL) throws {
        try prepare()
        try write(JSONEncoder().encode(value), url)
    }

    /// 放在一边的坏缓存里可能有刚彻底删了的东西：来了删除就扔掉它。
    func dropBrokenCache() throws { try JSONFile.remove([JSONFile.broken(cacheURL)]) }

    /// 忘掉配对：存的对话、没送达的话，连同放在一边的坏的，文件删掉。不是写成空的：空间满了写不进，删得掉。这台设备的开关留着。
    func wipe() throws { try JSONFile.remove([cacheURL, unsentURL] + [cacheURL, unsentURL, deviceURL].map(JSONFile.broken)) }

    /// 全部删掉（截图、演示时从头开始）。
    public func reset() throws {
        try JSONFile.remove([cacheURL, unsentURL, deviceURL].flatMap { [$0, JSONFile.broken($0)] })
    }
}

/// 这台设备自己的开关。
public struct DeviceState: Codable, Sendable, Hashable {
    /// 通知：打开时才申请权限、登记推送令牌（iPhone）或弹本机通知（Mac）。
    public var notifications = false

    public init(notifications: Bool = false) {
        self.notifications = notifications
    }
}
