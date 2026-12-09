// swift-tools-version: 6.0
// 秘书 App 的可测试部分：数据模型、客户端协议、假后台、本地缓存和同步（SecretaryCore），
// 以及 iPhone 和 Mac 共用的界面（SecretaryUI）。App 工程只剩两个很薄的入口。

import PackageDescription

let package = Package(
    name: "SecretaryKit",
    defaultLocalization: "zh-Hans",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [
        .library(name: "SecretaryCore", targets: ["SecretaryCore"]),
        .library(name: "SecretaryLive", targets: ["SecretaryLive"]),
        .library(name: "SecretaryUI", targets: ["SecretaryUI"]),
        .executable(name: "secretary-cli", targets: ["secretary-cli"]),
        .executable(name: "lh-vectors", targets: ["lh-vectors"]),
    ],
    dependencies: [
        // Markdown 显示。swift-markdown-ui 的作者的新库；0.x，钉死版本。
        .package(url: "https://github.com/gonzalezreal/textual", exact: "0.5.0"),
        // 分块 OHTTP 的加解密（只用 ObliviousX）。0.x，钉到小版本。
        .package(url: "https://github.com/apple/swift-nio-oblivious-http", .upToNextMinor(from: "0.9.2")),
    ],
    targets: [
        .target(name: "SecretaryCore"),
        // 真的客户端：加密层、签名、钥匙、推送解密（接口第 1、2、4 节）。主 App、通知扩展、命令行共用。
        .target(
            name: "SecretaryLive",
            dependencies: [
                "SecretaryCore",
                .product(name: "ObliviousX", package: "swift-nio-oblivious-http"),
            ]
        ),
        .target(
            name: "SecretaryUI",
            dependencies: [
                "SecretaryCore",
                "SecretaryLive",
                .product(name: "Textual", package: "textual"),
            ]
        ),
        // 命令行里配对、hello、同步、发消息：Python 参考客户端的 Swift 对应物。
        .executableTarget(name: "secretary-cli", dependencies: ["SecretaryCore", "SecretaryLive"]),
        // 生成 tests/vectors/lh1-swift.json。
        .executableTarget(name: "lh-vectors", dependencies: ["SecretaryLive"]),
        .testTarget(name: "SecretaryCoreTests", dependencies: ["SecretaryCore"]),
        .testTarget(name: "SecretaryLiveTests", dependencies: ["SecretaryCore", "SecretaryLive"]),
        .testTarget(name: "SecretaryUITests", dependencies: ["SecretaryCore", "SecretaryUI"]),
    ]
)
