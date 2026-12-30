// swift-tools-version: 6.0
// 秘书 App 的可测试部分：配对和连接（SecretaryCore）、加密传输（SecretaryLive）、到访和录音和手写的存和送（SecretaryCollect），
// 以及 iPhone 和 Mac 共用的界面（SecretaryUI）。App 工程只剩很薄的入口。

import PackageDescription

let package = Package(
    name: "SecretaryKit",
    defaultLocalization: "zh-Hans",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [
        .library(name: "SecretaryCore", targets: ["SecretaryCore"]),
        .library(name: "SecretaryLive", targets: ["SecretaryLive"]),
        .library(name: "SecretaryCollect", targets: ["SecretaryCollect"]),
        .library(name: "SecretaryUI", targets: ["SecretaryUI"]),
        .executable(name: "lh-vectors", targets: ["lh-vectors"]),
        .executable(name: "collect-vectors", targets: ["collect-vectors"]),
    ],
    dependencies: [
        // 分块 OHTTP 的加解密（只用 ObliviousX）。0.x，钉到小版本。
        .package(url: "https://github.com/apple/swift-nio-oblivious-http", .upToNextMinor(from: "0.9.2")),
    ],
    targets: [
        .target(name: "SecretaryCore"),
        // 真的客户端：加密层、签名、钥匙。App 和生成向量的 lh-vectors 共用。
        .target(
            name: "SecretaryLive",
            dependencies: [
                "SecretaryCore",
                .product(name: "ObliviousX", package: "swift-nio-oblivious-http"),
            ]
        ),
        // 到访（iPhone）、口述备忘（iPhone）、手写的（iPhone、Mac）→ 发件箱 → 经加密层送到 Mac。
        // 读系统数据的几个适配器只在 iPhone 上编译；其余的逻辑在 Mac 上用假的数据源测。
        .target(name: "SecretaryCollect", dependencies: ["SecretaryCore"]),
        .target(name: "SecretaryUI", dependencies: ["SecretaryCore", "SecretaryLive", "SecretaryCollect"]),
        // 生成 tests/vectors/lh1-swift.json（加密层的样例，和 Python 那份互相对）。
        .executableTarget(name: "lh-vectors", dependencies: ["SecretaryLive"]),
        // 生成 tests/vectors/collect-swift.json（记录的样例）。
        .executableTarget(name: "collect-vectors", dependencies: ["SecretaryCollect"]),
        .testTarget(name: "SecretaryCoreTests", dependencies: ["SecretaryCore"]),
        .testTarget(name: "SecretaryLiveTests", dependencies: ["SecretaryCore", "SecretaryLive"]),
        .testTarget(name: "SecretaryUITests", dependencies: ["SecretaryCore", "SecretaryCollect", "SecretaryUI"]),
        .testTarget(name: "SecretaryCollectTests", dependencies: ["SecretaryCore", "SecretaryCollect"]),
    ]
)
