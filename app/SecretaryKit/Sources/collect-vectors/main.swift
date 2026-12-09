import Foundation
import SecretaryCollect

// 生成 tests/vectors/collect-swift.json：采集记录的样例（见 CollectVectors）。用法：collect-vectors <输出文件>
let out = URL(filePath: CommandLine.arguments[1])
try await CollectVectors.make().write(to: out, options: .atomic)
print(out.path)
