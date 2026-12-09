import Foundation

/// 本机的两个文件：`cache.json`（对话缓存）和 `device.json`（配对、通知开关）。
/// 目录标成不进 iCloud 备份（接口第 8 节）。
///
/// 真实现接上后，配对信息和钥匙改放钥匙串，`device.json` 只剩通知开关。
public struct FileStore: Sendable {
    public let directory: URL

    public init(directory: URL) throws {
        self.directory = directory
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var dir = directory
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try dir.setResourceValues(values)
    }

    /// App 自己的 Application Support 下的 `Secretary/`。
    public static func standard() throws -> FileStore {
        try FileStore(directory: URL.applicationSupportDirectory.appending(path: "Secretary", directoryHint: .isDirectory))
    }

    var cacheURL: URL { directory.appending(path: "cache.json") }
    var deviceURL: URL { directory.appending(path: "device.json") }

    /// 读缓存。没有、或者读不出（比如 App 改了缓存的格式），就从空的开始：缓存随时能从游标 0 重新同步。
    public func loadCache() -> Cache {
        guard let data = try? Data(contentsOf: cacheURL) else { return Cache() }
        return (try? JSONDecoder().decode(Cache.self, from: data)) ?? Cache()
    }

    public func save(_ cache: Cache) throws {
        try JSONEncoder().encode(cache).write(to: cacheURL, options: .atomic)
    }

    public func loadDevice() throws -> DeviceState {
        guard FileManager.default.fileExists(atPath: deviceURL.path) else { return DeviceState() }
        return try JSONDecoder().decode(DeviceState.self, from: Data(contentsOf: deviceURL))
    }

    public func save(_ state: DeviceState) throws {
        try JSONEncoder().encode(state).write(to: deviceURL, options: .atomic)
    }

    /// 删掉两个文件（截图、演示时从头开始）。
    public func reset() throws {
        for url in [cacheURL, deviceURL] where FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.removeItem(at: url)
        }
    }
}

/// 这台设备自己的状态。
public struct DeviceState: Codable, Sendable, Hashable {
    public var pairing: Pairing?
    public var notifications = true

    public init(pairing: Pairing? = nil, notifications: Bool = true) {
        self.pairing = pairing
        self.notifications = notifications
    }
}
