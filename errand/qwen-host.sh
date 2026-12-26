#!/bin/sh
# 默认终端宿主，模型锁与 Qwen Code 配置只在这里生效。
export QWEN_CODE_LEGACY_MCP_BLOCKING=1
export QWEN_RUNTIME_DIR="$ERRAND_RUN/qwen"      # Qwen Code 自己另存的（按 ↑ 翻历史用的、贴进来的图）也落在这一次的文件夹里，跟着一起删
export QWEN_CODE_SYSTEM_SETTINGS_PATH="$ERRAND_RUN/qwen-code.json"      # 用哪个型号、它多长的上下文：local-helper model 说了算
main=$(sed -n 's|^gitdir: \(.*\)/\.git/worktrees/.*|\1|p' ../.git 2>/dev/null)      # 在 worktree 里：在用哪个、开着没有，都记在主目录
mkdir -p ../data && exec 9<>"${main:-..}/data/model-choice.open"      # 开着的时候换不了型号：这一个从头到尾用一个
ERRAND_MODEL=$(cd .. && .venv/bin/python -m local_helper.cli model settings --hold 9 "$QWEN_CODE_SYSTEM_SETTINGS_PATH") || exit
export ERRAND_MODEL
exec qwen --mcp-config mcp.json --allowed-mcp-server-names errand,local-helper --approval-mode default -m "$ERRAND_MODEL" \
  --system-prompt "$(sed "${LOCAL_HELPER_AGY:+s/^〔ask_expert〕//;}/^〔ask_expert〕/d" prompt.md)
今天是 $(date +%Y-%m-%d)。" ${1:+-i "$*"}
