#!/bin/bash
# 按实例接管相机并执行V4L2 DAC授权。所有实例统一为 root:camera(0:1006) 0660，
# 不再保留未列入灰名单时的 root:44/0666 兼容态；无参数或显式 wxN 都走同一策略。
set -euo pipefail
# 无参数自动回调和显式单机接管均在锁内完成权限写入，避免 prep reload 竞争。
exec 8>/run/g98-v4l2-secure-nodes.lock
flock -x -w 300 8 || { echo "cannot lock /run/g98-v4l2-secure-nodes.lock" >&2; exit 1; }
ONLY="${1:-}"
if [ -n "$ONLY" ] && ! printf '%s' "$ONLY" | grep -Eq '^wx[1-5]$'; then
  echo "usage: $0 [wx1|wx2|wx3|wx4|wx5]" >&2
  exit 64
fi
sleep 3
for c in $(/usr/bin/docker ps --format '{{.Names}}' 2>/dev/null | grep -E '^wx[0-9]+$' || true); do
  [ -z "$ONLY" ] || [ "$c" = "$ONLY" ] || continue
  gid=1006; mode=660
  n=${c#wx}
  bp=$((20 + 2 * (n - 1)))
  fp=$((bp + 1))
  # 容器里的 /dev/video* 是启动时各自创建的节点，宿主 chmod 不会同步进来。
  # 除了本实例的一对节点，未分配的 30/31 也可能是旧 root:44/0666 残留；
  # 全量收口 20..31，普通 untrusted_app 就不存在可直接 open 的 video 节点。
  /usr/bin/docker exec "$c" sh -c "for n in $bp $fp 30 31; do [ -c /dev/video\$n ] || continue; chown 0:$gid /dev/video\$n; chmod $mode /dev/video\$n; done" >/dev/null
  /usr/bin/docker exec "$c" setprop vendor.camera.mtk_cam.nodes "/dev/video$bp,/dev/video$fp" >/dev/null
  # Plain docker restart clears the property; mirror the binding in /data for the
  # HAL fallback so it cannot regress to scanning all instance nodes.
  /usr/bin/docker exec "$c" sh -c 'umask 022; printf "%s\n" "$1" > /data/local/tmp/.g98_cam_nodes.tmp && chmod 644 /data/local/tmp/.g98_cam_nodes.tmp && mv -f /data/local/tmp/.g98_cam_nodes.tmp /data/local/tmp/.g98_cam_nodes' sh "/dev/video$bp,/dev/video$fp" >/dev/null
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
