#!/bin/bash
set +e
[ "$#" -eq 1 ] || exit 1
N="$1"
case "$N" in 1|2|3|4) ;; *) exit 1;; esac
BASE="/root/backup/l23_wx"$N"_20261211"
BEFORE="$BASE/wx"$N"_zygote_guard_before"
IMG="/srv/rootfs/wx$N/rootfs.ext4"
M="/mnt/stage2-zygote-guard-wx$N"
PATCHED="$BASE/zygote-guard-patched"
DONE="$BASE/zygote-guard-rollout.done"
[ ! -f "$DONE" ] || exit 0
exec 9>"/run/g98-stage2-wx$N-zygote-guard.lock"
flock -w 120 9 || exit 1
ROOT_RC=0
if [ -f "$PATCHED" ]; then
 docker stop -t 30 "wx$N" >/dev/null 2>&1 || exit 1
 mkdir -p "$M"
 if mountpoint -q "$M"; then umount "$M" || exit 1; fi
 mount -o loop,rw "$IMG" "$M" || ROOT_RC=1
 if [ "$ROOT_RC" = 0 ]; then
  echo "c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f  $BEFORE/init.zygote64_32.rc" | sha256sum -c - || ROOT_RC=1
  if [ "$ROOT_RC" = 0 ]; then
   install -m 0644 -o 2000 -g 2000 "$BEFORE/init.zygote64_32.rc" "$M/system/etc/init/hw/init.zygote64_32.rc" || ROOT_RC=1
   rm -f "$M/system/lib64/libselinux_g98.so" "$M/system/lib/libselinux_g98.so" "$M/system/lib64/libg98_preload_env.so" "$M/system/lib/libg98_preload_env.so"
   echo "c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f  $M/system/etc/init/hw/init.zygote64_32.rc" | sha256sum -c - || ROOT_RC=1
   echo "7fe2d02463073b2c836fa0c64390c9a1d6589dfcca4e62a626954636fdcfa60e  $M/system/bin/init" | sha256sum -c - || ROOT_RC=1
   echo "91c4c689626fa00d28a0e7c0b7af208c9188e3003b0da905945e678d175cea34  $M/system/lib64/libselinux.so" | sha256sum -c - || ROOT_RC=1
   echo "405a59db6a954ba0c39797c540623faf9dfa68d104659172dce512f496563bfe  $M/system/lib/libselinux.so" | sha256sum -c - || ROOT_RC=1
  fi
  sync
  umount "$M" || ROOT_RC=1
 fi
 if [ "$ROOT_RC" = 0 ]; then
  docker start "wx$N" >/dev/null || exit 1
  rm -f "$PATCHED" "$BASE/zygote-guard-stopping" || exit 1
 fi
fi
if [ "$ROOT_RC" = 0 ] && [ ! -f "$PATCHED" ]; then
 if [ -f "$BASE/zygote-guard-stopping" ]; then
  docker start "wx$N" >/dev/null || exit 1
  rm -f "$BASE/zygote-guard-stopping"
 fi
 touch "$BASE/zygote-guard-rollback-complete"
 systemctl stop "g98-stage2-rollout-wx$N-rollback.timer" 2>/dev/null
 echo "WX"$N"_ROOTFS_ROLLBACK_OK"
 exit 0
fi
echo "WX"$N"_ROOTFS_ROLLBACK_FAILED ROOT_RC=$ROOT_RC"
exit 1
