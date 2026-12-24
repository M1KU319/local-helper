// swift-tools-version: 6.0
// 秘书 App 的可测试部分：数据模型、客户端协议、假后台、本地缓存和同步（SecretaryCore），
// iPhone 上的采集（SecretaryCollect），以及 iPhone 和 Mac 共用的界面（SecretaryUI）。App 工程只剩很薄的入口。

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
        .executable(name: "secretary-cli", targets: ["secretary-cli"]),
        .executable(name: "lh-vectors", targets: ["lh-vectors"]),
        .executable(name: "collect-vectors", targets: ["collect-vectors"]),
    ],
    dependencies: [
        // Markdown 显示。swift-markdown-ui 的作者的新库；0.x，钉死版本。
        .package(url: "https://github.com/gonzalezreal/textual", exact: "0.5.0"),
        // 分块 OHTTP 的加解密（只用 ObliviousX）。0.x，钉到小版本。
        .package(url: "https://github.com/apple/swift-nio-oblivious-http", .upToNextMinor(from: "0.9.2")),
        // 读 HealthKit：全部类型的表、每种的单位、样本转成 Codable（只在 iPhone 上用）。
        .package(url: "https://github.com/kvs-coder/HealthKitReporter", .upToNextMinor(from: "4.1.1")),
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
        // iPhone 上的采集：健康、位置、运动、日历 → 发件箱 → 经加密层送到 Mac。
        // 读系统数据的几个适配器只在 iPhone 上编译；其余的逻辑在 Mac 上用假的数据源测。
        .target(
            name: "SecretaryCollect",
            dependencies: [
                "SecretaryCore",
                .product(name: "HealthKitReporter", package: "HealthKitReporter", condition: .when(platforms: [.iOS])),
            ]
        ),
        .target(
            name: "SecretaryUI",
            dependencies: [
                "SecretaryCore",
                "SecretaryLive",
                "SecretaryCollect",
                .product(name: "Textual", package: "textual"),
            ]
        ),
        // 命令行里配对、hello、同步、发消息：Python 参考客户端的 Swift 对应物。
        .executableTarget(name: "secretary-cli", dependencies: ["SecretaryCore", "SecretaryLive"]),
        // 生成 tests/vectors/lh1-swift.json。
        .executableTarget(name: "lh-vectors", dependencies: ["SecretaryLive"]),
        // 生成 tests/vectors/collect-swift.json（采集记录的样例）。
        .executableTarget(name: "collect-vectors", dependencies: ["SecretaryCollect"]),
        .testTarget(name: "SecretaryCoreTests", dependencies: ["SecretaryCore"]),
        .testTarget(name: "SecretaryLiveTests", dependencies: ["SecretaryCore", "SecretaryLive"]),
        .testTarget(name: "SecretaryUITests", dependencies: ["SecretaryCore", "SecretaryCollect", "SecretaryUI"]),
        .testTarget(name: "SecretaryCollectTests", dependencies: ["SecretaryCore", "SecretaryLive", "SecretaryCollect"]),
    ]
)
