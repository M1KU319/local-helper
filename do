#!/bin/sh
# 独立的首个 URL 参数指定本任务的目标站点，例如 ./do https://site.example/ 帮我填表。其余原话里的网址不给权限。
# 默认通过本机 Qwen Code 操作 Chrome。改不回的先停下来问你，所以只能在终端里一来一回地用，不收 -p 这类参数。
# 可用 LOCAL_HELPER_ERRAND_HOST 指定受信宿主的绝对路径。任务文字和网页不得选择宿主。
if [ "${1:-}" = --tools ]; then
  shift
  cd "$(dirname "$0")" || exit
  exec .venv/bin/python -m local_helper.tool_client "$@"
fi
for a; do case $a in -*) echo "./do 只收要办的事，不收参数：$a" >&2; exit 2;; esac; done
[ -t 0 ] && [ -t 1 ] || { echo "./do 要在终端里用：提交以前要停下来问你。" >&2; exit 2; }
cd "$(dirname "$0")/errand" || exit
umask 077
# 这里连的都是本机：开着代理时也不走代理，不然你的原话就交给代理程序了。NO_PROXY 是 * 时，系统设置里的代理也不看。问 Gemini 的 agy 用 expert.py 自己给的环境，不受影响
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY='*' no_proxy='*'
case ${LOCAL_HELPER_ERRAND_HOST:-} in
  "") ;;
  /*) [ -f "$LOCAL_HELPER_ERRAND_HOST" ] && [ -x "$LOCAL_HELPER_ERRAND_HOST" ] || { echo "./do 需要可执行的宿主文件。" >&2; exit 2; } ;;
  *) echo "./do 需要宿主的绝对路径。" >&2; exit 2 ;;
esac
for d in ../data/errand/*/; do      # 以前办事留下的：没送进总账的再送，没正常退出的（一天没动过）收尾；都进了总账就删掉
  [ -d "$d" ] || continue
  if [ -f "$d/over.json" ] || [ -z "$(find "$d" -mmin -1440 | head -1)" ]; then ERRAND_RUN=${d%/} ../.venv/bin/python gate.py over; fi
done
mkdir -p ../data/errand/.submissions || exit
export ERRAND_RUN="$PWD/../data/errand/$(date +%Y-%m-%d-%H%M%S)-$$"
mkdir "$ERRAND_RUN" || exit
export ERRAND_BRIDGE="$PWD/gate.py" ERRAND_MCP_CONFIG="$PWD/mcp.json" ERRAND_PYTHON="$PWD/../.venv/bin/python"
[ "$#" -eq 0 ] || ../.venv/bin/python sites.py "$1" || exit
LOCAL_HELPER_AGY=$(../.venv/bin/python -c 'import gate; print(gate.conf().agy or "")') || exit
export LOCAL_HELPER_AGY
printf %s "$*" > "$ERRAND_RUN/opening.txt" || exit
if [ -n "${LOCAL_HELPER_ERRAND_HOST:-}" ]; then
  export ERRAND_MODEL="host:${LOCAL_HELPER_ERRAND_HOST##*/}"
  exec "$LOCAL_HELPER_ERRAND_HOST" "$@"
fi
exec /bin/sh qwen-host.sh "$@"
