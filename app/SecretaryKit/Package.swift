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
        .library(name: "SecretaryUI", targets: ["SecretaryUI"]),
    ],
    dependencies: [
        // Markdown 显示。swift-markdown-ui 的作者的新库；0.x，钉死版本。
        .package(url: "https://github.com/gonzalezreal/textual", exact: "0.5.0"),
    ],
    targets: [
        .target(name: "SecretaryCore"),
        .target(
            name: "SecretaryUI",
            dependencies: [
                "SecretaryCore",
                .product(name: "Textual", package: "textual"),
            ]
        ),
        .testTarget(name: "SecretaryCoreTests", dependencies: ["SecretaryCore"]),
        .testTarget(name: "SecretaryUITests", dependencies: ["SecretaryUI"]),
    ]
)
