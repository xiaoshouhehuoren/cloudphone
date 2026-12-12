#!/bin/bash
set +e
BASE=/root/backup/l23_wx5_20261211
DONE="$BASE/zygote-guard-test.done"
PATCHED="$BASE/zygote-guard-patched"
BEFORE="$BASE/wx5_zygote_before"
IMG=/srv/rootfs/wx5/rootfs.ext4
M=/mnt/stage2-zygote-guard-wx5
[ -f "$DONE" ] && exit 0
exec 9>/run/g98-stage2-wx5-zygote-guard.lock
flock -w 120 9 || exit 1
{
 echo "=== $(date -Is) independent Zygote guard rollback ==="
 ROOT_RC=0
 if [ -f "$PATCHED" ]; then
  docker stop -t 30 wx5 || ROOT_RC=1
  mkdir -p "$M" || ROOT_RC=1
  if mountpoint -q "$M"; then umount "$M" || ROOT_RC=1; fi
  if [ "$ROOT_RC" = 0 ]; then mount -o loop,rw "$IMG" "$M" || ROOT_RC=1; fi
  if [ "$ROOT_RC" = 0 ]; then
   RC="$M/system/etc/init/hw/init.zygote64_32.rc"
   echo 'c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f  '"$BEFORE/init.zygote64_32.rc" | sha256sum -c - || ROOT_RC=1
   install -m 644 "$BEFORE/init.zygote64_32.rc" "$RC" || ROOT_RC=1
   touch -r "$BEFORE/init.zygote64_32.rc" "$RC"
   rm -f "$M/system/lib64/libselinux_g98.so" "$M/system/lib/libselinux_g98.so" "$M/system/lib64/libg98_preload_env.so" "$M/system/lib/libg98_preload_env.so"
   echo 'c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f  '"$RC" | sha256sum -c - || ROOT_RC=1
   for f in "$M/system/lib64/libselinux_g98.so" "$M/system/lib/libselinux_g98.so" "$M/system/lib64/libg98_preload_env.so" "$M/system/lib/libg98_preload_env.so"; do [ ! -e "$f" ] || ROOT_RC=1; done
   echo '7fe2d02463073b2c836fa0c64390c9a1d6589dfcca4e62a626954636fdcfa60e  '"$M/system/bin/init" | sha256sum -c - || ROOT_RC=1
   echo '91c4c689626fa00d28a0e7c0b7af208c9188e3003b0da905945e678d175cea34  '"$M/system/lib64/libselinux.so" | sha256sum -c - || ROOT_RC=1
   echo '405a59db6a954ba0c39797c540623faf9dfa68d104659172dce512f496563bfe  '"$M/system/lib/libselinux.so" | sha256sum -c - || ROOT_RC=1
   sync
   umount "$M" || ROOT_RC=1
  fi
  if [ "$ROOT_RC" = 0 ]; then docker start wx5 || ROOT_RC=1; fi
  if [ "$ROOT_RC" = 0 ]; then rm -f "$PATCHED"; fi
 fi
 echo "ROOT_RC=$ROOT_RC"
 /usr/local/sbin/selinux_load "$BASE/sepolicy.before-stage2"
 POLICY_RC=$?
 echo "POLICY_RC=$POLICY_RC"
 printf '0\n' > /sys/fs/selinux/enforce
 ENFORCE_RC=$?
 echo "ENFORCE_RC=$ENFORCE_RC"
} >> "$BASE/zygote-guard-rollback.log" 2>&1
P=$(tail -n 35 "$BASE/zygote-guard-rollback.log" | grep 'POLICY_RC=' | tail -1 | cut -d= -f2)
E=$(tail -n 35 "$BASE/zygote-guard-rollback.log" | grep 'ENFORCE_RC=' | tail -1 | cut -d= -f2)
R=$(tail -n 35 "$BASE/zygote-guard-rollback.log" | grep 'ROOT_RC=' | tail -1 | cut -d= -f2)
if [ "$P" = 0 ] && [ "$E" = 0 ] && [ "$R" = 0 ] && [ ! -f "$PATCHED" ]; then
 systemctl enable g98-wx@5.service
 touch "$DONE"
 systemctl stop g98-stage2-zygote-guard-rollback.timer 2>/dev/null
 exit 0
fi
exit 1
