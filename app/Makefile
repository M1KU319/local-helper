# 秘书 App：生成工程、跑测试、编译、在模拟器里截图。
# 构建产物都放在 ~/Library/Developer/Xcode/DerivedData 下，不放桌面。
# 模拟器不签名；Mac 版用本地临时签名（"-"），不碰钥匙串。

DD    := $(HOME)/Library/Developer/Xcode/DerivedData/local-helper-Secretary
SPM   := $(HOME)/Library/Developer/Xcode/DerivedData/local-helper-SecretaryKit
SIM   ?= iPhone 18 Pro
SHOTS ?= $(DD)/shots

.PHONY: project test ios mac shots

project:
	xcodegen generate --spec project.yml

test:
	cd SecretaryKit && swift test --scratch-path $(SPM)

ios: project
	xcodebuild -project Secretary.xcodeproj -scheme Secretary-iOS -destination 'generic/platform=iOS Simulator' \
		-derivedDataPath $(DD) build

mac: project
	xcodebuild -project Secretary.xcodeproj -scheme Secretary-macOS -destination 'platform=macOS' \
		-derivedDataPath $(DD) build

# 不开“模拟器”窗口：simctl 启动、安装、按启动参数进每一页、截图。
shots: ios
	scripts/shots.sh "$(SIM)" "$(DD)/Build/Products/Debug-iphonesimulator/Secretary.app" "$(SHOTS)"
