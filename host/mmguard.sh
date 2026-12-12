#!/bin/sh
# WeChat (com.tencent.mm) raises its own niceness to -10 (container has CAP_SYS_NICE),
# which starves screenrecord: measured capture 0.0 fps at nice=-10 vs 6.1 fps after renice.
# Timer re-applies the cap every 2s so respawned processes are covered too.
TARGET=$(cat /etc/g98/mmguard.nice 2>/dev/null || echo 0)
for d in /proc/[0-9]*; do
  [ "$(cat "$d/comm" 2>/dev/null)" = "com.tencent.mm" ] || continue
  p=${d#/proc/}
  n=$(awk '{print $19}' "$d/stat" 2>/dev/null)
  [ -n "$n" ] || continue
  [ "$n" -lt "$TARGET" ] && renice "$TARGET" -p "$p" >/dev/null 2>&1
done
exit 0
