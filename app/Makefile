# 秘书 App：生成工程、跑测试、编译、把 Mac 版装到这台 Mac 上、命令行客户端、对拍向量、截图。
# 构建产物都放在 ~/Library/Developer/Xcode/DerivedData 下，不放桌面。
# 模拟器不签名；Mac 版用本地临时签名（"-"）；真机只编译不签名（要 Team 才能签）。

DD    := $(HOME)/Library/Developer/Xcode/DerivedData/local-helper-Secretary
SPM   := $(HOME)/Library/Developer/Xcode/DerivedData/local-helper-SecretaryKit
SIM   ?= iPhone 18 Pro
SHOTS ?= $(DD)/shots
APP   := $(HOME)/Applications/秘书.app

.PHONY: project test ios device mac mac-release install-mac mac-shots cli vectors collect-vectors shots

project:
	xcodegen generate --spec project.yml

test:
	cd SecretaryKit && swift test --scratch-path $(SPM)

ios: project
	xcodebuild -project Secretary.xcodeproj -scheme Secretary-iOS -destination 'generic/platform=iOS Simulator' \
		-derivedDataPath $(DD) build

device: project
	xcodebuild -project Secretary.xcodeproj -scheme Secretary-iOS -destination 'generic/platform=iOS' \
		-derivedDataPath $(DD) CODE_SIGNING_ALLOWED=NO build

# 测试构建：叫 local-helper-test，不叫「秘书」（Config/App.xcconfig）。
mac: project
	xcodebuild -project Secretary.xcodeproj -scheme Secretary-macOS -destination 'platform=macOS' \
		-derivedDataPath $(DD) build

mac-release: project
	xcodebuild -project Secretary.xcodeproj -scheme Secretary-macOS -destination 'platform=macOS' -configuration Release \
		-derivedDataPath $(DD) build

# 装到这台 Mac 上（~/Applications/秘书.app），更新也是这一条：正开着的先退掉。配对信息和对话在 ~/Library/Application Support 里，不动。
install-mac: mac-release
	mkdir -p "$(dir $(APP))"
	-pkill -f "$(APP)/Contents/MacOS/"
	rm -rf "$(APP)"
	mv "$(DD)/Build/Products/Release/Secretary.app" "$(APP)"

# 命令行客户端：$(SPM)/debug/secretary-cli
cli:
	cd SecretaryKit && swift build --scratch-path $(SPM) --product secretary-cli

# 生成 ../tests/vectors/lh1-swift.json（网关公钥读同目录的 lh1-python.json）和 collect-swift.json（采集记录的样例）
vectors: collect-vectors
	cd SecretaryKit && swift run --scratch-path $(SPM) lh-vectors $(abspath ../tests/vectors/lh1-swift.json)

collect-vectors:
	cd SecretaryKit && swift run --scratch-path $(SPM) collect-vectors $(abspath ../tests/vectors/collect-swift.json)

# 不开“模拟器”窗口：simctl 启动、安装、按启动参数进每一页、截图。
shots: ios
	scripts/shots.sh "$(SIM)" "$(DD)/Build/Products/Debug-iphonesimulator/Secretary.app" "$(SHOTS)"

# Mac 版每一页画成 PNG（浅色、深色），不露窗口；数据是编的。用另一个 bundle id、另一个名字，不碰装好的那个。
mac-shots: project
	xcodebuild -project Secretary.xcodeproj -scheme Secretary-macOS -destination 'platform=macOS' \
		-derivedDataPath $(DD) LH_BUNDLE_ID=bid.smarttally.secretary.shots build
	scripts/mac-shots.sh "$(DD)/Build/Products/Debug/local-helper-test.app" "$(SHOTS)-mac"
