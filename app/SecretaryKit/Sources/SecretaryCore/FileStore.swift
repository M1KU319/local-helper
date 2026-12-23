import Foundation

/// 本机的三个文件：`cache.json`（对话缓存）、`unsent.json`（Mac 还没收下的话）、`device.json`（这台设备的开关）。
/// 目录标成不进 iCloud 备份（接口第 8 节）。配对信息和钥匙由客户端自己存：iPhone 在钥匙串，Mac 版在同一个目录的 `credentials.json`。
///
/// 缓存随时能从 Mac 重新同步，没送达的话只有这一份：所以分开存，缓存坏了、游标重置都不碰它。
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
        // 三个都读得了再动手：不然挪开了一个坏的、下一个读不了，坏的那个就没人说了。
        let cache = try read(cacheURL), unsent = try read(unsentURL), device = try read(deviceURL)
        var out = Stored()
        out.cache = try decode(Cache.self, cache, cacheURL, &out.setAside) ?? Cache()
        out.unsent = try decode([Message].self, unsent, unsentURL, &out.setAside) ?? []
        out.device = try decode(DeviceState.self, device, deviceURL, &out.setAside) ?? DeviceState()
        for m in out.unsent { out.cache.add(unsent: m) }
        for m in out.cache.undelivered { out.cache.mark(unsent: m.id, in: m.conversationID, "App 关掉以前没送到。") }
        return out
    }

    private func read(_ url: URL) throws -> Data? {
        do {
            return try Data(contentsOf: url)
        } catch CocoaError.fileReadNoSuchFile {
            return nil
        }
    }

    private func decode<T: Decodable>(_ type: T.Type, _ data: Data?, _ url: URL, _ setAside: inout [String]) throws -> T? {
        guard let data else { return nil }
        do {
            return try JSONDecoder().decode(type, from: data)
        } catch {
            let broken = Self.broken(url)
            if FileManager.default.fileExists(atPath: broken.path) { try FileManager.default.removeItem(at: broken) }
            try FileManager.default.moveItem(at: url, to: broken)
            setAside.append(broken.lastPathComponent)
            return nil
        }
    }

    private static func broken(_ url: URL) -> URL {
        url.deletingPathExtension().appendingPathExtension("broken.json")
    }

    public func save(_ cache: Cache) throws { try put(cache, cacheURL) }

    func save(unsent: [Message]) throws { try put(unsent, unsentURL) }

    public func save(_ state: DeviceState) throws { try put(state, deviceURL) }

    private func put(_ value: some Encodable, _ url: URL) throws {
        try prepare()
        try write(JSONEncoder().encode(value), url)
    }

    /// 放在一边的坏缓存里可能有刚彻底删了的东西：来了删除就扔掉它。
    func dropBrokenCache() throws { try remove([Self.broken(cacheURL)]) }

    /// 放在一边的都扔掉（忘掉配对）。
    func dropBroken() throws { try remove([cacheURL, unsentURL, deviceURL].map(Self.broken)) }

    /// 全部删掉（截图、演示时从头开始）。
    public func reset() throws {
        try remove([cacheURL, unsentURL, deviceURL].flatMap { [$0, Self.broken($0)] })
    }

    private func remove(_ urls: [URL]) throws {
        for url in urls where FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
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
