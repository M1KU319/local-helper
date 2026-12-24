#!/bin/bash
# Mac 版每一页画成 PNG，不露窗口、菜单栏上也没有图标（SecretaryUI/MacShots.swift）。数据全是编的。
# 用法：scripts/mac-shots.sh <local-helper-test.app> <输出目录> [只画这几张的文件名…]
# 每张两份：文件名-light.png、文件名-dark.png。
set -euo pipefail
app=$1 out=$(mkdir -p "$2" && cd "$2" && pwd); shift 2
only=" $* "

shoot() {  # 文件名 页面 [更多启动参数…]
    if [ "$only" != "  " ] && [[ "$only" != *" $1 "* ]]; then return; fi
    open -g -j -n -W "$app" --args -LHShot "$out/$1" -LHScreen "$2" "${@:3}"
    echo "$out/$1"
}

shoot 01-pairing         pairing
shoot 02-new             new            -LHNoCloud YES
shoot 03-chat            chat
shoot 04-chat-local      local          -LHNoCloud YES
shoot 05-local-detail    local-detail   -LHNoCloud YES -LHScrollBottom YES
shoot 06-stage-local     stage          -LHNoCloud YES
shoot 07-stage           stage
shoot 08-streaming       streaming
shoot 09-failed          failed
shoot 10-outgoing        outgoing
shoot 11-explain         explain        -LHScrollBottom YES
shoot 12-proactive       inbox
shoot 13-daily           daily
shoot 14-reminders       reminders
shoot 15-why             why-heard
shoot 16-cancel-reason   cancel-reason
shoot 17-decisions       decisions
shoot 18-decisions-mine  decisions-mine
shoot 19-errand          errand
shoot 20-errand-asked    errand         -LHScrollBottom YES
shoot 21-names           names
shoot 22-settings        settings       -LHShotView settings
shoot 23-settings-bottom settings       -LHShotView settings -LHScrollBottom YES
shoot 24-menubar         conversations  -LHShotView menubar
shoot 25-menubar-empty   pairing        -LHShotView menubar
shoot 26-wide            chat           -LHShotSize 1900x1000
shoot 27-pairing-down    pairing-down
shoot 28-add-iphone      add-iphone          -LHShotView settings
shoot 29-add-expired     add-iphone-expired  -LHShotView settings
shoot 30-add-no-url      add-iphone-no-url   -LHShotView settings
shoot 31-memory          memory
shoot 32-memory-edit     memory-edit
shoot 33-memory-dropped  memory-dropped
shoot 34-memory-empty    memory-empty
shoot 35-memory-offline  memory         -LHOffline YES
shoot 36-why-memory      why-memory
shoot 37-inbox-fixed     inbox-fixed
shoot 38-inbox-old       inbox-old
shoot 39-inbox-old-open  inbox-old-open
shoot 41-consent         consent
shoot 42-consent-offline consent        -LHOffline YES
shoot 43-pairing-unreadable pairing-unreadable
# 窗口拉到最窄
for page in pairing pairing-down pairing-unreadable chat reminders decisions memory consent errand; do
    shoot "40-narrow-$page" "$page" -LHShotSize 640x480
done
