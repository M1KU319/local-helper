import Foundation

/// 存在本机的一个 JSON 文件：采集的开关、手写的记录和录音的清单、Mac 版的配对信息，都照这样读。
///
/// 两种读不出来要分开：文件在、系统这时不让读（手机重启后还没解锁过、没有权限），抛错，等能读了再来，不能当成空的；
/// 读得到、内容解不开，是坏了，改名放到一边，不删。
public enum JSONFile {
    /// 没有这个文件是 nil；在、却读不了抛错。
    public static func read(_ url: URL) throws -> Data? {
        do {
            return try Data(contentsOf: url)
        } catch CocoaError.fileReadNoSuchFile {
            return nil
        }
    }

    /// 解开读到的。坏了就放到一边，文件名记进 `aside`，返回 nil。
    /// 几个文件一起用的，先都读到了再一个个解：不然挪开了坏的，下一个读不了，坏的那个就没人说了。
    public static func decode<T: Decodable>(_ type: T.Type, _ data: Data?, from url: URL, aside: inout [String]) throws -> T? {
        guard let data else { return nil }
        do {
            return try JSONDecoder().decode(type, from: data)
        } catch {
            aside.append(try setAside(url).lastPathComponent)
            return nil
        }
    }

    /// 改名成 `….broken.json`，放在旁边；以前坏过、那份还在的，不盖掉它，另起 `….broken.2.json`。返回新的名字。
    @discardableResult
    public static func setAside(_ url: URL) throws -> URL {
        let base = url.deletingPathExtension()
        var to = base.appendingPathExtension("broken.json"), n = 2
        while FileManager.default.fileExists(atPath: to.path) {
            to = base.appendingPathExtension("broken.\(n).json")
            n += 1
        }
        try FileManager.default.moveItem(at: url, to: to)
        return to
    }

    /// 坏过、改名放在旁边的那几份，现在还在的。
    public static func brokenCopies(_ url: URL) throws -> [URL] {
        let prefix = url.deletingPathExtension().lastPathComponent + ".broken."
        do {
            return try FileManager.default.contentsOfDirectory(at: url.deletingLastPathComponent(), includingPropertiesForKeys: nil)
                .filter { $0.lastPathComponent.hasPrefix(prefix) && $0.pathExtension == "json" }
                .sorted { $0.lastPathComponent < $1.lastPathComponent }
        } catch CocoaError.fileReadNoSuchFile {
            return []
        }
    }

    /// 删掉这几个；没有的跳过。
    public static func remove(_ urls: [URL]) throws {
        for url in urls {
            do {
                try FileManager.default.removeItem(at: url)
            } catch CocoaError.fileNoSuchFile {}
        }
    }
}
