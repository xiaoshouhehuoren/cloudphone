#!/bin/bash
# g98-ril-vmodem.sh <container> [port] -- 在容器网络命名空间里拉起虚拟 Modem（AT 模拟器）
#
# reference-ril 的 "-p <port>" 分支是 **客户端**：它会 connect("localhost", port)。
# 所以模拟器必须监听在容器自己的 127.0.0.1 上，而不是宿主机。注意 simulator 是 python，
# 容器里没有 python，所以用 nsenter + 宿主机 python3 在容器的 netns 里运行。
set -u
C=${1:?usage: g98-ril-vmodem.sh <wx1..wx6> [port]}
PORT=${2:-9101}
PID=$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null || true)
[ -n "$PID" ] && [ "$PID" != "0" ] || { echo "g98-ril-vmodem: $C not running" >&2; exit 1; }
LOG=/run/g98-ril/$C.log
mkdir -p /run/g98-ril
pkill -f "g98-vmodem.py $PORT" 2>/dev/null || true
sleep 0.3
setsid nohup nsenter -t "$PID" -n python3 /root/g98-vmodem.py "$PORT" "$LOG" >/run/g98-ril/$C.out 2>&1 &
sleep 1.5
if nsenter -t "$PID" -n ss -ltn 2>/dev/null | grep -q "127.0.0.1:$PORT"; then
  echo "g98-ril-vmodem: $C listening on 127.0.0.1:$PORT (log $LOG)"
else
  echo "g98-ril-vmodem: $C FAILED to listen on $PORT" >&2
  tail -5 /run/g98-ril/$C.out 2>/dev/null >&2 || true
  exit 1
fi