#!/bin/sh
# 让它去办一件事：./do 帮我把 https://… 这张表填好
# 在本机的 Qwen Code（原版档）里办，开着的是你自己的 Chrome。改不回的先停下来问你，所以只能在终端里一来一回地用，不收 -p 这类参数。
# 第一次进来会问要不要批准钩子：选 1。不批准，它什么都不会做。
for a; do case $a in -*) echo "./do 只收要办的事，不收参数：$a" >&2; exit 2;; esac; done
[ -t 0 ] && [ -t 1 ] || { echo "./do 要在终端里用：提交以前要停下来问你。" >&2; exit 2; }
cd "$(dirname "$0")/errand" || exit
umask 077
export ERRAND_RUN="$PWD/../data/errand/$(date +%Y-%m-%d-%H%M%S)" QWEN_CODE_LEGACY_MCP_BLOCKING=1
mkdir -p "$ERRAND_RUN"
find ../data/errand -mindepth 1 -maxdepth 1 -type d | while read -r d; do      # 以前办事留下的，一天没动过的删掉（里面有填过的值）
  [ -n "$(find "$d" -mmin -1440 | head -1)" ] || rm -r "$d"
done
printf %s "$*" > "$ERRAND_RUN/opening.txt"      # 命令后面那句也是你亲口说的；0.30.6 的钩子不给它标 submitted_prompt，关卡照这个认
exec qwen --mcp-config mcp.json --allowed-mcp-server-names errand,local-helper --approval-mode default -m qwen4-35b-a3b-ud-iq3_xxs \
  --system-prompt "$(cat prompt.md)
今天是 $(date +%Y-%m-%d)。" ${1:+-i "$*"}
