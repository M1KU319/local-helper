# 秘书 App：生成工程、跑测试、编译、把 Mac 版装到这台 Mac 上、对拍向量。
# 构建产物都放在 ~/Library/Developer/Xcode/DerivedData 下，不放桌面。
# 模拟器不签名；Mac 版用本地临时签名（"-"）；真机只编译不签名（要 Team 才能签）。

DD    := $(HOME)/Library/Developer/Xcode/DerivedData/local-helper-Secretary
SPM   := $(HOME)/Library/Developer/Xcode/DerivedData/local-helper-SecretaryKit
APP   := $(HOME)/Applications/秘书.app

.PHONY: project test ios device mac mac-release install-mac vectors collect-vectors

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

# 装到这台 Mac 上（~/Applications/秘书.app），更新也是这一条：正开着的先退掉。配对信息和没送的记录在 ~/Library/Application Support 里，不动。
install-mac: mac-release
	mkdir -p "$(dir $(APP))"
	-pkill -f "$(APP)/Contents/MacOS/"
	rm -rf "$(APP)"
	mv "$(DD)/Build/Products/Release/Secretary.app" "$(APP)"

# 生成 ../tests/vectors/lh1-swift.json（网关公钥读同目录的 lh1-python.json）和 collect-swift.json（App 发出去的记录的样例）
vectors: collect-vectors
	cd SecretaryKit && swift run --scratch-path $(SPM) lh-vectors $(abspath ../tests/vectors/lh1-swift.json)

collect-vectors:
	cd SecretaryKit && swift run --scratch-path $(SPM) collect-vectors $(abspath ../tests/vectors/collect-swift.json)
