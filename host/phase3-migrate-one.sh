#!/bin/bash
set -euo pipefail
N=$1
case "$N" in 1|2|3|4|5) ;; *) echo 'expected instance 1..5' >&2; exit 2;; esac
HERE=$(cd -- "$(dirname -- "$0")" && pwd)
BUILD=${G98_BUILD_DIR:-$HERE/../build}
require_file() { [[ -f "$1" && -s "$1" && -r "$1" ]] || { echo "missing asset: $1" >&2; exit 1; }; }
C=wx$N
IMG=/srv/rootfs/$C/rootfs.ext4
M=/mnt/phase3-$C
B="/root/backup/phase3_"$C"_rollout_20261211"
BASE=/srv/vmdata/$C/local/apeximg
PIVOT=${G98_PIVOT_BIN:-/root/pivot-init.phase3}
RESET_LOOPS="$HERE/v4l2-hardening/reset_wx_loops.py"
[ -f "$RESET_LOOPS" ] || RESET_LOOPS=/root/reset_wx_loops.py
for f in mtk-vm-fs post-fs-data.vm.sh mtk-untie mtk-nodegen; do require_file "$BUILD/vendor-hw/$f"; done
for f in mtk-battery.rc vm.common.rc atmodem.rc rild.rc; do require_file "$BUILD/vendor-init/$f"; done
for f in "$PIVOT" "$RESET_LOOPS" "$IMG" /srv/redroid/wx-start.sh; do require_file "$f"; done
mountpoint -q "$M" && { echo 'mountpoint busy' >&2; exit 1; }
mkdir -p "$M" "$B" "$BASE"
echo "[$C] stop and backup"
existing=$(docker container ls -a --filter "name=^/$C$" --format '{{.Names}}')
if [ "$existing" = "$C" ]; then docker rm -f "$C" >/dev/null; fi
[ -e "$B/rootfs.ext4" ] || cp -a "$IMG" "$B/rootfs.ext4"
[ ! -e "/srv/vmdata/$C/pivot-init" ] || cp -an "/srv/vmdata/$C/pivot-init" "$B/pivot-init"
mount -o loop,rw "$IMG" "$M"
cleanup() { umount "$M" >/dev/null 2>&1 || true; }
trap cleanup EXIT
for f in mtk-vm-fs post-fs-data.vm.sh mtk-untie mtk-nodegen; do
  install -m 755 "$BUILD/vendor-hw/$f" "$M/vendor/bin/hw/$f"
done
install -m 755 "$BUILD/vendor-hw/post-fs-data.vm.sh" "$M/vendor/bin/post-fs-data.vm.sh"
for f in mtk-battery.rc vm.common.rc atmodem.rc rild.rc; do
  install -m 644 "$BUILD/vendor-init/$f" "$M/vendor/etc/init/$f"
done
if [ -f /root/artifacts/mtk-radio-engine ]; then
  install -m 755 /root/artifacts/mtk-radio-engine "$M/vendor/bin/mtk-radio-engine"
elif [ -f "$M/vendor/bin/mtk-radio-engine" ]; then
  :
else
  echo "missing hardened /root/artifacts/mtk-radio-engine" >&2
  exit 1
fi
cp -a "$M/vendor/bin/hw/rild" "$M/vendor/bin/hw/mtk-radio"
rm -f "$M/.dockerenv" "$M/vendor/etc/init/mtk-battery.rc.bak-phase1" \
  "$M/vendor/bin/hw/mtk-untie.bak-phase1" "$M/vendor/bin/hw/mtk-untie.v12.bak"
mkdir -p "$M/ipc"
REF="$B/build-reference"
touch -d '2024-05-27 21:28:00 UTC' "$REF"
for d in "$M/system/etc" "$M/vendor/etc" "$M/vendor/bin"; do
  [ ! -d "$d" ] || find "$d" -newer "$REF" -exec touch -r "$REF" {} +
done
[ ! -f "$M/vendor/build.prop" ] || touch -r "$REF" "$M/vendor/build.prop"
NAMES="com.android.tzdata com.android.adservices com.android.appsearch com.android.extservices com.android.ipsec com.android.media.swcodec com.android.mediaprovider com.android.neuralnetworks com.android.ondevicepersonalization com.android.os.statsd com.android.scheduling com.android.sdkext com.android.uwb"
: > "$BASE/images.list"
for A in $NAMES; do
  SRC="$M/system/apex/$A"
  [ -d "$SRC" ] || { echo "missing $SRC"; exit 1; }
  rm -f "$BASE/$A.img"
  KB=$(du -sk "$SRC" | awk '{print $1}')
  BLOCKS=$(( (KB + KB/4 + 4096) / 4 ))
  mke2fs -q -t ext4 -F -b 4096 -I 256 -O ^has_journal -d "$SRC" "$BASE/$A.img" "$BLOCKS"
  e2fsck -fn "$BASE/$A.img" >/dev/null
  printf '%s %s %s\n' "$A" "$BLOCKS" "$(sha256sum "$BASE/$A.img" | awk '{print $1}')" >> "$BASE/images.list"
done
sync
umount "$M"
trap - EXIT
python3 "$RESET_LOOPS" "$C"
cp -f "$PIVOT" "/srv/vmdata/$C/pivot-init"
chmod 755 "/srv/vmdata/$C/pivot-init"
touch "/srv/redroid/$C.image_locked"
echo "[$C] start locked image"
bash /srv/redroid/wx-start.sh "$N"
echo "[$C] MIGRATE_OK apex_images=$(wc -l < "$BASE/images.list")"
