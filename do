#!/bin/sh
# 独立的首个 URL 参数指定本任务的目标站点，例如 ./do https://site.example/ 帮我填表。其余原话里的网址不给权限。
# 在本机的 Qwen Code 里办，开着的是你自己的 Chrome。改不回的先停下来问你，所以只能在终端里一来一回地用，不收 -p 这类参数。
# 第一次进来会问要不要批准钩子：选 1。不批准，它什么都不会做。
for a; do case $a in -*) echo "./do 只收要办的事，不收参数：$a" >&2; exit 2;; esac; done
[ -t 0 ] && [ -t 1 ] || { echo "./do 要在终端里用：提交以前要停下来问你。" >&2; exit 2; }
cd "$(dirname "$0")/errand" || exit
umask 077
# 这里连的都是本机：开着代理时也不走代理，不然你的原话就交给代理程序了。NO_PROXY 是 * 时，系统设置里的代理也不看。问 Gemini 的 agy 用 expert.py 自己给的环境，不受影响
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY='*' no_proxy='*'
export ERRAND_RUN="$PWD/../data/errand/$(date +%Y-%m-%d-%H%M%S)" QWEN_CODE_LEGACY_MCP_BLOCKING=1
export QWEN_RUNTIME_DIR="$ERRAND_RUN/qwen"      # Qwen Code 自己另存的（按 ↑ 翻历史用的、贴进来的图）也落在这一次的文件夹里，跟着一起删
for d in ../data/errand/*/; do      # 以前办事留下的：没送进总账的再送，没正常退出的（一天没动过）收尾；都进了总账就删掉
  [ -d "$d" ] || continue
  if [ -f "$d/over.json" ] || [ -z "$(find "$d" -mmin -1440 | head -1)" ]; then ERRAND_RUN=${d%/} ../.venv/bin/python gate.py over; fi
done
export QWEN_CODE_SYSTEM_SETTINGS_PATH="$ERRAND_RUN/qwen-code.json"      # 用哪个型号、它多长的上下文：local-helper model 说了算
main=$(sed -n 's|^gitdir: \(.*\)/\.git/worktrees/.*|\1|p' ../.git 2>/dev/null)      # 在 worktree 里：在用哪个、开着没有，都记在主目录
mkdir -p ../data && exec 9<>"${main:-..}/data/model-choice.open"      # 开着的时候换不了型号：这一个从头到尾用一个
ERRAND_MODEL=$(cd .. && .venv/bin/python -m local_helper.cli model settings --hold 9 "$QWEN_CODE_SYSTEM_SETTINGS_PATH") || exit
export ERRAND_MODEL
[ "$#" -eq 0 ] || ../.venv/bin/python sites.py "$1" || exit
export LOCAL_HELPER_AGY="$(../.venv/bin/python -c 'import gate; print(gate.conf().agy or "")')"      # 难题问 Gemini 用的命令行；.env 里没配：没有那个工具，提示词里也没有那一条
printf %s "$*" > "$ERRAND_RUN/opening.txt"      # 命令后面那句也是你亲口说的；0.30.6 的钩子不给它标 submitted_prompt，关卡照这个认
exec qwen --mcp-config mcp.json --allowed-mcp-server-names errand,local-helper --approval-mode default -m "$ERRAND_MODEL" \
  --system-prompt "$(sed "${LOCAL_HELPER_AGY:+s/^〔ask_expert〕//;}/^〔ask_expert〕/d" prompt.md)
今天是 $(date +%Y-%m-%d)。" ${1:+-i "$*"}
