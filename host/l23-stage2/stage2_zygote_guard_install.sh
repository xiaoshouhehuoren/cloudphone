#!/bin/bash
set -eu
BASE=/root/backup/l23_wx5_20261211
STAGE="$BASE/wx5_zygote_guard_candidate"
BEFORE="$BASE/wx5_zygote_before"
GUARD_BEFORE="$BASE/wx5_zygote_guard_before"
IMG=/srv/rootfs/wx5/rootfs.ext4
M=/mnt/stage2-zygote-guard-wx5
exec 9>/run/g98-stage2-wx5-zygote-guard.lock
flock -w 120 9
[ "$(docker inspect -f '{{.State.Running}}' wx5)" = true ]
docker stop -t 30 wx5 >/dev/null
mkdir -p "$M" "$GUARD_BEFORE"
if mountpoint -q "$M"; then umount "$M"; fi
mount -o loop,rw "$IMG" "$M"
RC="$M/system/etc/init/hw/init.zygote64_32.rc"
CUR=$(sha256sum "$RC" | awk '{print $1}')
if [ "$CUR" = c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f ]; then
    echo INSTALL_FROM_ORIGINAL_RC
    [ ! -e "$M/system/lib64/libselinux_g98.so" ]
    [ ! -e "$M/system/lib/libselinux_g98.so" ]
elif [ "$CUR" = fb0045f003a246bf21894771bd8a9de08ffe1d6eca5532d4dbb443e23007971a ]; then
    echo INSTALL_FROM_V1_RC
    echo '96bd1b0c040322d60cb7d23a28c4b5222452f67c95e49a4c36cff999299be4a3  '"$M/system/lib64/libselinux_g98.so" | sha256sum -c -
    echo '763dac591f7f6e69953f53c4ac00d948eb53f35d2afba788ac6622b562dad234  '"$M/system/lib/libselinux_g98.so" | sha256sum -c -
else
    echo "unexpected current zygote rc: $CUR" >&2
    exit 1
fi
echo 'c93bf825b1c309317e11f512e644690383b825ff697dd8b40945d92bba1e292f  '"$BEFORE/init.zygote64_32.rc" | sha256sum -c -
echo '7fe2d02463073b2c836fa0c64390c9a1d6589dfcca4e62a626954636fdcfa60e  '"$M/system/bin/init" | sha256sum -c -
echo '91c4c689626fa00d28a0e7c0b7af208c9188e3003b0da905945e678d175cea34  '"$M/system/lib64/libselinux.so" | sha256sum -c -
echo '405a59db6a954ba0c39797c540623faf9dfa68d104659172dce512f496563bfe  '"$M/system/lib/libselinux.so" | sha256sum -c -
install -m 644 "$RC" "$GUARD_BEFORE/init.zygote64_32.rc"
[ "$(sha256sum "$GUARD_BEFORE/init.zygote64_32.rc" | awk '{print $1}')" = "$CUR" ]
install -m 644 "$STAGE/init.zygote64_32.rc" "$RC"
install -m 644 "$STAGE/libselinux64.so" "$M/system/lib64/libselinux_g98.so"
install -m 644 "$STAGE/libselinux32.so" "$M/system/lib/libselinux_g98.so"
install -m 644 "$STAGE/libg98_preload_env64.so" "$M/system/lib64/libg98_preload_env.so"
install -m 644 "$STAGE/libg98_preload_env32.so" "$M/system/lib/libg98_preload_env.so"
touch -r "$BEFORE/init.zygote64_32.rc" "$RC"
for pair in "init.zygote64_32.rc:$RC" "libselinux64.so:$M/system/lib64/libselinux_g98.so" "libselinux32.so:$M/system/lib/libselinux_g98.so" "libg98_preload_env64.so:$M/system/lib64/libg98_preload_env.so" "libg98_preload_env32.so:$M/system/lib/libg98_preload_env.so"; do
    cmp -s "$STAGE/${pair%%:*}" "${pair#*:}"
done
[ "$(grep -Fxc '    setenv LD_PRELOAD /system/lib64/libselinux_g98.so:/system/lib64/libg98_preload_env.so' "$RC")" = 1 ]
[ "$(grep -Fxc '    setenv LD_PRELOAD /system/lib/libselinux_g98.so:/system/lib/libg98_preload_env.so' "$RC")" = 1 ]
sync
umount "$M"
docker start wx5 >/dev/null
echo WX5_ZYGOTE_GUARD_INSTALL_OK
