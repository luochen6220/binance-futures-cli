#!/bin/bash
# 幂等武装：清掉所有残留的 pulse，再起一个受宿主追踪的 pulse
# 改这两行即可复用：PY=脚本名，ENVF=密钥文件
PY="${PY:-pulse.py}"                     # 要守护的脚本
ENVF="${ENVF:-.env}"                     # 密钥文件，没有也能跑
cd "${WORKDIR:-.}" || exit 1

[ -f "$ENVF" ] && . "$ENVF"

for p in /proc/[0-9]*; do
  pid=${p#/proc/}
  [ "$pid" = "$$" ] && continue
  cmd=$( { tr '\0' ' ' < "$p/cmdline"; } 2>/dev/null )
  case "$cmd" in
    *"python3"*"$PY"*) kill -9 "$pid" 2>/dev/null ;;
  esac
done
rm -f .pulse_auto.pid
exec python3 -u "$PY"
