#!/bin/bash
set -euo pipefail
N=$1
C=wx$N
M=/mnt/l23-$C
B="/root/backup/l23_"$C"_20261211"
mkdir -p "$M" "$B"
docker rm -f "$C" >/dev/null 2>&1 || true
[ ! -e "$M/system/etc/permissions/g98-excluded-hardware.xml" ] || cp -an "$M/system/etc/permissions/g98-excluded-hardware.xml" "$B/"
mount -o loop,rw "/srv/rootfs/$C/rootfs.ext4" "$M"
trap 'umount "$M" >/dev/null 2>&1 || true' EXIT
[ ! -e "$M/vendor/bin/hw/mtk-sensors-hal" ] || cp -an "$M/vendor/bin/hw/mtk-sensors-hal" "$B/"
install -m 644 /tmp/l23-handheld.xml "$M/system/etc/permissions/handheld_core_hardware.xml"
rm -f "$M/system/etc/permissions/g98-excluded-hardware.xml"
cp -aL "$M/system/bin/app_process" "$M/system/bin/mtk-console"
cp -aL "$M/system/bin/app_process" "$M/system/bin/mtk-sensors"
chmod 755 "$M/system/bin/mtk-console" "$M/system/bin/mtk-sensors"
install -m 755 /tmp/l23-mtk-sensors-hal "$M/vendor/bin/hw/mtk-sensors-hal"
REF=/root/backup/phase3_wx5_20261211/build-reference
touch -r "$REF" "$M/system/etc/permissions/handheld_core_hardware.xml" "$M/system/bin/mtk-console" "$M/system/bin/mtk-sensors" "$M/vendor/bin/hw/mtk-sensors-hal"
sync
umount "$M"
trap - EXIT
bash /srv/redroid/wx-start.sh "$N"
echo "$C L23_APPLY_OK"
