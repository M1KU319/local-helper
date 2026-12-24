import Foundation

/// 存在本机的一个 JSON 文件：对话缓存那三个、采集的书签和清单、Mac 版的配对信息，都照这样读。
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
            try setAside(url)
            aside.append(broken(url).lastPathComponent)
            return nil
        }
    }

    /// 改名成 `….broken.json`，放在旁边。
    public static func setAside(_ url: URL) throws {
        try remove([broken(url)])
        try FileManager.default.moveItem(at: url, to: broken(url))
    }

    public static func broken(_ url: URL) -> URL {
        url.deletingPathExtension().appendingPathExtension("broken.json")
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
