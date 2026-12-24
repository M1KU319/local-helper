#!/bin/bash
# 在模拟器里不开窗口地跑 iPhone 版，用启动参数 -LHScreen 进每一页截图。
# 用法：scripts/shots.sh <模拟器名> <Secretary.app> <输出目录>
# 模拟器本来是关着的，截完再关掉。
set -euo pipefail
name=$1 app=$2 out=$3

udid=$(xcrun simctl list devices available | grep -m1 -F "    $name (" | grep -oE '[0-9A-F-]{36}')
bundle=$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$app/Info.plist")
was=$(xcrun simctl list devices | grep -F "$udid" | grep -oE '\((Booted|Shutdown)\)')
mkdir -p "$out"

xcrun simctl bootstatus "$udid" -b >/dev/null
xcrun simctl status_bar "$udid" override --time 9:41 --batteryState charged --batteryLevel 100 \
    --cellularMode active --cellularBars 4 --wifiBars 3
xcrun simctl install "$udid" "$app"
# 刚开机的模拟器第一次启动 App 很慢：先空跑一次。
xcrun simctl launch "$udid" "$bundle" -LHScreen conversations >/dev/null
sleep 8

shoot() {  # 文件名 页面 等几秒 [更多启动参数…]
    xcrun simctl terminate "$udid" "$bundle" 2>/dev/null || true
    xcrun simctl launch "$udid" "$bundle" -LHScreen "$2" "${@:4}" >/dev/null
    sleep "$3"
    xcrun simctl io "$udid" screenshot "$out/$1.png" >/dev/null 2>&1
    echo "$out/$1.png"
}

shoot 01-pairing        pairing       4
shoot 02-conversations  conversations 4
shoot 03-chat           chat          4
shoot 04-chat-stage     stage         6
shoot 05-chat-streaming streaming     8
shoot 06-chat-failed    failed        4
shoot 07-outgoing       outgoing      5
shoot 08-reminders      reminders     4
shoot 09-settings       settings      4
shoot 10-collect        collect       6
shoot 11-daily          daily         5
shoot 12-daily-done     daily-done    6
shoot 13-chat-corrected chat          5 -LHScrollBottom YES
shoot 14-explain        explain       7 -LHScrollBottom YES
shoot 15-why-asked      why-asked     5
shoot 16-why-heard      why-heard     5
shoot 17-why-followup   why-followup  5
shoot 18-decisions      decisions     5
shoot 19-decisions-mine decisions-mine 5 -LHScrollBottom YES
shoot 20-learn          inbox         5 -LHScrollBottom YES
shoot 21-learn-answered inbox-answered 7 -LHScrollBottom YES
shoot 22-cancel-reason  cancel-reason 6
shoot 23-errand         errand        5
shoot 24-errand-asked   errand        6 -LHScrollBottom YES
shoot 25-names          names         5
shoot 26-name-answered  inbox-name    6 -LHScrollBottom YES
shoot 27-memory         memory        5
shoot 28-memory-bottom  memory        6 -LHScrollBottom YES
shoot 29-memory-edit    memory-edit   5
shoot 30-memory-dropped memory-dropped 5
shoot 31-memory-empty   memory-empty  5
shoot 32-memory-offline memory        5 -LHOffline YES
shoot 33-why-memory     why-memory    5
shoot 34-consent        consent       5
shoot 35-consent-offline consent      5 -LHOffline YES
shoot 36-pairing-unreadable pairing-unreadable 4

xcrun simctl terminate "$udid" "$bundle" 2>/dev/null || true
xcrun simctl status_bar "$udid" clear
if [ "$was" = "(Shutdown)" ]; then xcrun simctl shutdown "$udid"; fi
