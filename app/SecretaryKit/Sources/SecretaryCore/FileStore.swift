import Foundation

/// 本机的两个文件：`cache.json`（对话缓存）和 `device.json`（这台设备的开关）。
/// 目录标成不进 iCloud 备份（接口第 8 节）。配对信息和钥匙由客户端自己存：iPhone 在钥匙串，Mac 版在同一个目录的 `credentials.json`。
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

    /// iPhone：App 自己的 Application Support 下的 `Secretary/`。Mac 版没有沙盒，Application Support 是所有程序共用的：目录用 bundle id 当名字。
    /// `demo`：演示数据的那一份，另放一处。
    public static func standard(demo: Bool = false) throws -> FileStore {
        #if os(macOS)
        let name = Bundle.main.bundleIdentifier!
        #else
        let name = "Secretary"
        #endif
        return try FileStore(directory: URL.applicationSupportDirectory.appending(path: demo ? name + "-demo" : name,
                                                                                  directoryHint: .isDirectory))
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

/// 这台设备自己的开关。
public struct DeviceState: Codable, Sendable, Hashable {
    /// 通知：打开时才申请权限、登记推送令牌（iPhone）或弹本机通知（Mac）。
    public var notifications = false

    public init(notifications: Bool = false) {
        self.notifications = notifications
    }
}
