import Foundation
import SecretaryLive

// 用法：lh-vectors <仓库>/tests/vectors/lh1-swift.json
// 网关公钥从同一个目录的 lh1-python.json 里读。
let out = URL(fileURLWithPath: CommandLine.arguments[1])
let python = out.deletingLastPathComponent().appending(path: "lh1-python.json")
let vectors = try JSONSerialization.jsonObject(with: Data(contentsOf: python)) as! [String: Any]
let gateway = vectors["gateway"] as! [String: Any]
try SwiftVectors.make(gatewayKeys: Data(hex: gateway["key_config"] as! String)!).write(to: out)
print("写好了 \(out.path)")
