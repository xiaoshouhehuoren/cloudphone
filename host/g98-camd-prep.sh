#!/bin/bash
# g98-camd prep: make sure the per-instance v4l2loopback nodes exist as real
# character devices with a pinned YU12 ${W}x${H} format.  camd writes raw frames
# with plain write(); the format must already be YU12 or the Android side
# decodes raw YUV as JPEG (torn green/purple output).
set -u
NODES="${G98_CAMD_NODES:-/dev/video20,/dev/video21,/dev/video22,/dev/video23,/dev/video24,/dev/video25,/dev/video26,/dev/video27,/dev/video28,/dev/video29}"
W="${G98_CAMD_W:-1280}"
H="${G98_CAMD_H:-960}"

# 名单读取、模块准备和权限写入必须与灰度回滚共用同一互斥锁。
exec 8>/run/g98-v4l2-secure-nodes.lock
flock -x -w 300 8 || { echo "cannot lock /run/g98-v4l2-secure-nodes.lock" >&2; exit 1; }

# 1. Make sure the module owns the 20..31 range.  Reusing a module loaded with
#    the old 10..15 layout silently gives us no per-instance nodes, so check the
#    configured video_nr list instead of just "is the module loaded".
want=20,21,22,23,24,25,26,27,28,29,30,31
want_bufs="${G98_V4L2_MAX_BUFFERS:-2}"
want_labels="mtk-cam0,mtk-cam1,mtk-cam2,mtk-cam3,mtk-cam4,mtk-cam5,mtk-cam6,mtk-cam7,mtk-cam8,mtk-cam9,mtk-cam10,mtk-cam11"
LIST=/etc/g98/v4l2-secure-nodes
ENTRIES=""
if [ -e "$LIST" ]; then ENTRIES=$(cat "$LIST") || exit 1; fi
have=$(cat /sys/module/v4l2loopback/parameters/video_nr 2>/dev/null | head -c 120)
have_bufs=$(cat /sys/module/v4l2loopback/parameters/max_buffers 2>/dev/null | tr -d '[:space:]')
need_reload=0
case "$have" in
  $want*) ;;
  *) need_reload=1 ;;
esac
[ "$have_bufs" = "$want_bufs" ] || need_reload=1
if [ "$need_reload" = "1" ]; then
  secure_count=$(printf '%s\n' "$ENTRIES" | grep -Ec '^wx[1-5]$' || true)
  if [ "$secure_count" != 5 ]; then echo 'g98-camd-prep: refuse global v4l2loopback reload during staged rollout' >&2; exit 1; fi
  if lsmod | grep -q '^v4l2loopback'; then
    /sbin/rmmod v4l2loopback 2>/dev/null || true
    sleep 0.5
  fi
  /sbin/modprobe v4l2loopback devices=12 video_nr=$want exclusive_caps=1 max_buffers=$want_bufs card_label=$want_labels 2>/dev/null || true
  sleep 1
fi

# 2. Repair /dev nodes.  If a writer ever ran while the module was unloaded it
#    created regular files at these paths; devtmpfs then cannot replace them and
#    every later frame is appended to a huge file in /dev instead of a camera.
for n in 20 21 22 23 24 25 26 27 28 29 30 31; do
  sysfs=/sys/class/video4linux/video$n
  [ -e "$sysfs/dev" ] || continue
  if [ ! -c "/dev/video$n" ]; then
    rm -f "/dev/video$n"
    mj=$(cut -d: -f1 "$sysfs/dev")
    mn=$(cut -d: -f2 "$sysfs/dev")
    mknod "/dev/video$n" c "$mj" "$mn" 2>/dev/null || true
    echo "g98-camd-prep: repaired /dev/video$n ($mj:$mn)"
  fi
  c=wx$(( (n - 20) / 2 + 1 )); gid=44; mode=666; secure=0
  if printf '%s\n' "$ENTRIES" | grep -Fxq "$c"; then gid=1006; mode=660; secure=1; fi
  if [ "$secure" != 1 ] && [ -e "/dev/video$n" ]; then
    current=$(stat -c '%u:%g:%a' "/dev/video$n") || exit 1
    if [ "$current" = 0:1006:660 ]; then echo "$c hardened node but secure-list entry missing" >&2; exit 1; fi
  fi
  if [ "$secure" = 1 ]; then
    chown 0:$gid "/dev/video$n" && chmod $mode "/dev/video$n" || exit 1
    test "$(stat -c '%u:%g:%a' "/dev/video$n")" = 0:1006:660 || exit 1
  else
    chown 0:$gid "/dev/video$n" 2>/dev/null || true
    chmod $mode "/dev/video$n" 2>/dev/null || true
  fi
done

# V4L2权限改造不改变g98-camidle的enabled/active状态。

IFS=","
for node in $NODES; do
  [ -c "$node" ] || { echo "g98-camd-prep: skip $node (not a char device)"; continue; }
  fmt=$(cat /sys/devices/virtual/video4linux/$(basename "$node")/format 2>/dev/null || true)
  case "$fmt" in
    YU12:${W}x${H}*) ;;
    *)
      # v4l2loopback drops an S_FMT while keep_format is set and resets the
      # format when the last writer closes, so a plain "ffmpeg -f v4l2" can
      # never change the size.  Stream the new size, lock keep_format from a
      # second opener while the writer still holds it, then let it exit.
      /root/keepf "$node" 0 >/dev/null 2>&1 || true
      timeout 10 /root/ffmpeg -hide_banner -loglevel error -re -f lavfi \
        -i testsrc2=size=${W}x${H}:rate=10 -vf format=yuv420p -t 4 -f v4l2 "$node" >/dev/null 2>&1 &
      _ff=$!
      sleep 2
      /root/keepf "$node" 1 >/dev/null 2>&1 || true
      wait $_ff 2>/dev/null || true
      ;;
  esac
  /root/keepf "$node" 1 >/dev/null 2>&1 || true
  echo "g98-camd-prep: $node $(cat /sys/devices/virtual/video4linux/$(basename "$node")/format 2>/dev/null)"
done
exit 0
