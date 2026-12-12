#!/bin/bash
set -Eeuo pipefail
[ "$#" -eq 1 ] || { echo usage: rollout-install NODE_NUMBER; exit 2; }
N="$1"
case "$N" in 1|2|3|4) ;; *) echo invalid node; exit 2;; esac
BASE="/root/backup/l23_wx"$N"_20261211"
STAGE="$BASE/wx"$N"_zygote_guard_candidate"
BEFORE="$BASE/wx"$N"_zygote_guard_before"
IMG="/srv/rootfs/wx$N/rootfs.ext4"
M="/mnt/stage2-zygote-guard-wx$N"
PATCHED="$BASE/zygote-guard-patched"
DONE="$BASE/zygote-guard-rollout.done"
exec 9>"/run/g98-stage2-wx$N-zygote-guard.lock"
flock -w 120 9
[ ! -f "$DONE" ] || { echo ALREADY_DONE; exit 0; }
[ "$(wc -c < /sys/fs/selinux/policy)" = 617415 ]
[ "$(cat /sys/fs/selinux/enforce)" = 1 ]
for u in ssh docker g98-dashboard g98-battery-sim g98-camd g98-mediamtx; do systemctl is-active --quiet "$u"; done
[ "$(docker inspect -f '{{.State.Running}}' "wx$N")" = true ]
[ "$(docker exec "wx$N" getprop sys.boot_completed | tr -d '\r')" = 1 ]
mkdir -p "$M" "$BEFORE"
cleanup() { rc=$?; trap - ERR; if mountpoint -q "$M"; then sync; umount "$M" || true; fi; exit "$rc"; }
trap cleanup ERR
check_remote() { echo "$1  $2" | docker exec -i "wx$N" sha256sum -c -; }
check_remote 7fe2d02463073b2c836fa0c64390c9a1d6589dfcca4e62a626954636fdcfa60e /system/bin/init
check_remote 91c4c689626fa00d28a0e7c0b7af208c9188e3003b0da905945e678d175cea34 /system/lib64/libselinux.so
check_remote 405a59db6a954ba0c39797c540623faf9dfa68d104659172dce512f496563bfe /system/lib/libselinux.so
check_remote c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f /system/etc/init/hw/init.zygote64_32.rc
for f in /system/lib64/libselinux_g98.so /system/lib/libselinux_g98.so /system/lib64/libg98_preload_env.so /system/lib/libg98_preload_env.so; do docker exec "wx$N" test ! -e "$f"; done
for f in init.zygote64_32.rc libselinux64.so libselinux32.so libg98_preload_env64.so libg98_preload_env32.so; do test -s "$STAGE/$f"; done
# docker stop does not change the unit's enablement. Preserve the operator's setting.
touch "$BASE/zygote-guard-stopping"
docker stop -t 30 "wx$N" >/dev/null
if mountpoint -q "$M"; then umount "$M"; fi
mount -o loop,rw "$IMG" "$M"
RC="$M/system/etc/init/hw/init.zygote64_32.rc"
echo "c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f  $RC" | sha256sum -c -
echo "7fe2d02463073b2c836fa0c64390c9a1d6589dfcca4e62a626954636fdcfa60e  $M/system/bin/init" | sha256sum -c -
echo "91c4c689626fa00d28a0e7c0b7af208c9188e3003b0da905945e678d175cea34  $M/system/lib64/libselinux.so" | sha256sum -c -
echo "405a59db6a954ba0c39797c540623faf9dfa68d104659172dce512f496563bfe  $M/system/lib/libselinux.so" | sha256sum -c -
if [ ! -f "$BEFORE/init.zygote64_32.rc" ]; then
 cp -a "$RC" "$BEFORE/init.zygote64_32.rc.new"
 mv "$BEFORE/init.zygote64_32.rc.new" "$BEFORE/init.zygote64_32.rc"
fi
echo "c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f  $BEFORE/init.zygote64_32.rc" | sha256sum -c -
touch "$PATCHED"
install -m 0644 -o 2000 -g 2000 "$STAGE/init.zygote64_32.rc" "$RC"
install -m 0644 -o 0 -g 0 "$STAGE/libselinux64.so" "$M/system/lib64/libselinux_g98.so"
install -m 0644 -o 0 -g 0 "$STAGE/libselinux32.so" "$M/system/lib/libselinux_g98.so"
install -m 0644 -o 0 -g 0 "$STAGE/libg98_preload_env64.so" "$M/system/lib64/libg98_preload_env.so"
install -m 0644 -o 0 -g 0 "$STAGE/libg98_preload_env32.so" "$M/system/lib/libg98_preload_env.so"
echo "12c3acf3936b295338c7bf9db8da859837bae9de166ce5d73c6201d78b6710bb  $RC" | sha256sum -c -
echo "96bd1b0c040322d60cb7d23a28c4b5222452f67c95e49a4c36cff999299be4a3  $M/system/lib64/libselinux_g98.so" | sha256sum -c -
echo "763dac591f7f6e69953f53c4ac00d948eb53f35d2afba788ac6622b562dad234  $M/system/lib/libselinux_g98.so" | sha256sum -c -
echo "6a5c7b220bc12d1417d500de4d68d8efa7874a969331e1375c073f6bee1528f1  $M/system/lib64/libg98_preload_env.so" | sha256sum -c -
echo "cf3526311fb1dad2f783009fc96db6362e887d4042f1999466947abf1af237dd  $M/system/lib/libg98_preload_env.so" | sha256sum -c -
sync
umount "$M"
docker start "wx$N" >/dev/null
rm -f "$BASE/zygote-guard-stopping"
echo "WX"$N"_GUARD_ROOTFS_INSTALLED"
