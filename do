#!/bin/sh
# 让它去办一件事：./do 帮我把 https://… 这张表填好
# 在本机的 Qwen Code 里办，用的是你自己的 Chrome，也在这台 Mac 上跑命令。能做的它都自己做，做完告诉你；付钱以前弹框问你，所以只能在终端里一来一回地用，不收 -p 这类参数。
# 第一次进来、钩子改过以后，会问要不要批准钩子：选 1。不批准，它什么都不会做。
for a; do case $a in -*) echo "./do 只收要办的事，不收参数：$a" >&2; exit 2;; esac; done
[ -t 0 ] && [ -t 1 ] || { echo "./do 要在终端里用：付钱以前要停下来问你。" >&2; exit 2; }
cd "$(dirname "$0")/errand" || exit
# 他叫跑的命令要用他平时的环境：下面改掉的代理、建文件的权限，原来的值另存一份，shell.mjs 起命令的时候放回去
for v in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do eval "[ -z \"\${$v+x}\" ] || export ERRAND_HIS_$v=\"\$$v\""; done
export ERRAND_HIS_UMASK="$(umask)"
umask 077
# 这里连的都是本机：开着代理时也不走代理，不然你的原话就交给代理程序了。NO_PROXY 是 * 时，系统设置里的代理也不看。问 Gemini 的 agy 用 expert.py 自己给的环境，不受影响
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY='*' no_proxy='*'
unset LOCAL_HELPER_VISION_MODEL      # 用哪个型号照选过的和 .env，和常驻服务一样；终端里留着的旧型号不算
all="${LOCAL_HELPER_ERRAND_DIR:-$PWD/../data/errand}"
mkdir -p "$all"
# 一次一个文件夹：时刻加这个进程的号，同一秒开两个也不会是同一个；mkdir 不带 -p，已经有了就不用它。名字只用数字和连字符：erase errand 只认这样的编号
export CLI_TITLE=local-helper-do      # Qwen Code 照它写终端窗口的标题：屏幕记录不搬有这几个字的窗口（collectors/screenpipe.py）
export ERRAND_RUN="$all/$(date +%Y-%m-%d-%H%M%S)-$$" QWEN_CODE_LEGACY_MCP_BLOCKING=1 QWEN_CODE_MCP_TOOL_IDLE_TIMEOUT_MS=0
mkdir "$ERRAND_RUN" || exit
printf %s "${ERRAND_RUN##*/}" > "$ERRAND_RUN/id.txt"      # 记号：办完了整个文件夹会删掉，gate.py 只删里面写着自己名字的
export QWEN_RUNTIME_DIR="$ERRAND_RUN/qwen"      # Qwen Code 自己另存的（按 ↑ 翻历史用的、贴进来的图）也落在这一次的文件夹里，跟着一起删
for d in "$all"/*/; do      # 以前办事留下的：没送进总账的再送，没正常退出的（一天没动过）收尾；都进了总账就删掉。还开着的（名字最后是它的进程号）不动
  d=${d%/}
  [ -d "$d" ] || continue
  case $(ps -o command= -p "${d##*-}" 2>/dev/null) in *qwen*) continue;; esac
  if [ -f "$d/over.json" ] || [ -z "$(find "$d" -mmin -1440 | head -1)" ]; then ERRAND_RUN=$d ../.venv/bin/python gate.py over; fi
done
export QWEN_CODE_SYSTEM_SETTINGS_PATH="$ERRAND_RUN/qwen-code.json"      # 用哪个型号、它多长的上下文：local-helper model 说了算
ERRAND_MODEL=$(cd .. && .venv/bin/python -m local_helper.cli model settings "$QWEN_CODE_SYSTEM_SETTINGS_PATH") || { rm -r "$ERRAND_RUN"; exit 1; }
export ERRAND_MODEL
export LOCAL_HELPER_AGY="$(../.venv/bin/python -c 'import gate; print(gate.settings().get("LOCAL_HELPER_AGY") or "")')"      # 难题问 Gemini 用的命令行；.env 里没配：没有那个工具，提示词里也没有那一条
printf %s "$*" > "$ERRAND_RUN/opening.txt"      # 命令后面那句也是你亲口说的；0.30.6 的钩子不给它标 submitted_prompt，关卡照这个认
exec qwen --mcp-config mcp.json --allowed-mcp-server-names errand,local-helper --approval-mode default -m "$ERRAND_MODEL" \
  --system-prompt "$(sed "${LOCAL_HELPER_AGY:+s/^〔ask_expert〕//;}/^〔ask_expert〕/d" prompt.md)
今天是 $(date +%Y-%m-%d)。" ${1:+-i "$*"}
