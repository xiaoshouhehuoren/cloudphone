#!/bin/bash
# 按实例接管相机并执行V4L2 DAC授权。无参数时只处理secure-list中已验收实例；
# 显式wxN用于该实例的生产启动，未列入实例保持原root:44/0666。
set -euo pipefail
# 无参数自动回调和显式单机接管均在名单锁内读名单并完成所有权限写入。
exec 8>/run/g98-v4l2-secure-nodes.lock
flock -x -w 300 8 || { echo "cannot lock /run/g98-v4l2-secure-nodes.lock" >&2; exit 1; }
LIST=/etc/g98/v4l2-secure-nodes
ONLY="${1:-}"
if [ -n "$ONLY" ] && ! printf '%s' "$ONLY" | grep -Eq '^wx[1-5]$'; then
  echo "usage: $0 [wx1|wx2|wx3|wx4|wx5]" >&2
  exit 64
fi
ENTRIES=""
if [ -e "$LIST" ]; then ENTRIES=$(cat "$LIST") || { echo "cannot read $LIST" >&2; exit 1; }; fi
sleep 3
for c in $(/usr/bin/docker ps --format '{{.Names}}' 2>/dev/null | grep -E '^wx[0-9]+$' || true); do
  [ -z "$ONLY" ] || [ "$c" = "$ONLY" ] || continue
  secure=0
  if printf '%s\n' "$ENTRIES" | grep -Fxq "$c"; then secure=1; fi
  # camd自动回调不得重启灰度外的其他相机；生产显式启动单机仍保持兼容权限。
  if [ -z "$ONLY" ] && [ "$secure" != 1 ]; then continue; fi
  gid=44; mode=666
  if [ "$secure" = 1 ]; then gid=1006; mode=660; fi
  n=${c#wx}
  bp=$((20 + 2 * (n - 1)))
  fp=$((bp + 1))
  if [ "$secure" != 1 ]; then
    for d in "/dev/video$bp" "/dev/video$fp"; do
      if [ -e "$d" ] && [ "$(stat -c '%u:%g:%a' "$d")" = 0:1006:660 ]; then echo "$c hardened node but secure-list entry missing" >&2; exit 1; fi
    done
  fi
  /usr/bin/docker exec "$c" sh -c "for n in $bp $fp; do [ -c /dev/video\$n ] || mknod /dev/video\$n c 81 \$n; chown 0:$gid /dev/video\$n; chmod $mode /dev/video\$n; done" >/dev/null
  /usr/bin/docker exec "$c" setprop vendor.camera.mtk_cam.nodes "/dev/video$bp,/dev/video$fp" >/dev/null
  chown 0:$gid "/dev/video$bp" "/dev/video$fp" >/dev/null
  chmod $mode "/dev/video$bp" "/dev/video$fp" >/dev/null
  /usr/bin/docker exec "$c" sh -c "chown 0:$gid /dev/video$bp /dev/video$fp; chmod $mode /dev/video$bp /dev/video$fp" >/dev/null
  /usr/bin/docker exec "$c" am force-stop com.android.camera2 >/dev/null 2>&1 || true
  /usr/bin/docker exec "$c" setprop ctl.restart vendor.camera-provider-2-4-legacy >/dev/null
  sleep 2
  /usr/bin/docker exec "$c" setprop ctl.restart cameraserver >/dev/null
  ok=0
  for i in $(seq 1 90); do
    count=$(/usr/bin/docker exec "$c" dumpsys media.camera 2>/dev/null | awk '/^Number of camera devices:/{print $5;exit}' || true)
    prop=$(/usr/bin/docker exec "$c" getprop vendor.camera.mtk_cam.nodes 2>/dev/null || true)
    hostmode=$(stat -c '%u:%g:%a' "/dev/video$bp" "/dev/video$fp" 2>/dev/null | sort -u || true)
    containermode=$(/usr/bin/docker exec "$c" stat -c '%u:%g:%a' "/dev/video$bp" "/dev/video$fp" 2>/dev/null | sort -u || true)
    if [ "$count" = 2 ] && [ "$prop" = "/dev/video$bp,/dev/video$fp" ] && [ "$hostmode" = "0:$gid:$mode" ] && [ "$containermode" = "0:$gid:$mode" ]; then ok=1; break; fi
    sleep 1
  done
  [ "$ok" = 1 ] || { echo "$c camera adopt/mode verification failed" >&2; exit 1; }
  echo "$c CAMERA_ADOPT_OK mode=0:$gid:$mode devices=2"
done
