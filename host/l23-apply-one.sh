#!/bin/bash
set -euo pipefail
N=$1
case "$N" in 1|2|3|4|5) ;; *) echo 'expected instance 1..5' >&2; exit 2;; esac
HERE=$(cd -- "$(dirname -- "$0")" && pwd)
BUILD=${G98_BUILD_DIR:-$HERE/../build}
require_file() { [[ -f "$1" && -s "$1" && -r "$1" ]] || { echo "missing asset: $1" >&2; exit 1; }; }
C=wx$N
M=/mnt/l23-$C
B="/root/backup/l23_"$C"_20261211"
for f in "$BUILD/handheld_core_hardware.xml" "$BUILD/vendor-hw/mtk-sensors-hal" "/srv/rootfs/$C/rootfs.ext4" /srv/redroid/wx-start.sh; do require_file "$f"; done
mountpoint -q "$M" && { echo 'mountpoint busy' >&2; exit 1; }
mkdir -p "$M" "$B"
existing=$(docker container ls -a --filter "name=^/$C$" --format '{{.Names}}')
if [ "$existing" = "$C" ]; then docker rm -f "$C" >/dev/null; fi
mount -o loop,rw "/srv/rootfs/$C/rootfs.ext4" "$M"
trap 'umount "$M" >/dev/null 2>&1 || true' EXIT
[ ! -e "$M/system/etc/permissions/g98-excluded-hardware.xml" ] || cp -an "$M/system/etc/permissions/g98-excluded-hardware.xml" "$B/"
[ ! -e "$M/system/etc/permissions/handheld_core_hardware.xml" ] || cp -an "$M/system/etc/permissions/handheld_core_hardware.xml" "$B/"
[ ! -e "$M/vendor/bin/hw/mtk-sensors-hal" ] || cp -an "$M/vendor/bin/hw/mtk-sensors-hal" "$B/"
install -m 644 "$BUILD/handheld_core_hardware.xml" "$M/system/etc/permissions/handheld_core_hardware.xml"
rm -f "$M/system/etc/permissions/g98-excluded-hardware.xml"
cp -aL "$M/system/bin/app_process" "$M/system/bin/mtk-console"
cp -aL "$M/system/bin/app_process" "$M/system/bin/mtk-sensors"
chmod 755 "$M/system/bin/mtk-console" "$M/system/bin/mtk-sensors"
install -m 755 "$BUILD/vendor-hw/mtk-sensors-hal" "$M/vendor/bin/hw/mtk-sensors-hal"
sync
umount "$M"
trap - EXIT
bash /srv/redroid/wx-start.sh "$N"
echo "$C L23_APPLY_OK"
