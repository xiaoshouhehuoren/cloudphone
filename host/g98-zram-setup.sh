#!/bin/bash
# Configure a 4GB LZ4 zram swap device at higher priority (100) than disk /swapfile (10).
# On RK3588 boards booting from USB storage (/dev/sda), swapping to /swapfile stalls
# the entire USB block queue (D-state blk_mq_get_tag). ZRAM absorbs swap in RAM at
# microsecond latency while keeping /swapfile only as an emergency overflow.
set -euo pipefail

ZRAM_SIZE="${G98_ZRAM_SIZE:-4G}"
ZRAM_ALGO="${G98_ZRAM_ALGO:-lz4}"
ZRAM_PRIO="${G98_ZRAM_PRIO:-100}"

if swapon --show=NAME --noheadings 2>/dev/null | grep -qx '/dev/zram0'; then
    echo "g98-zram: /dev/zram0 already active"
    swapon --show
    exit 0
fi

modprobe zram num_devices=1

# Wait briefly for udev/sysfs
for _ in 1 2 3 4 5; do
    [ -e /sys/block/zram0/disksize ] && break
    sleep 0.2
done

if [ ! -e /sys/block/zram0/disksize ]; then
    echo "g98-zram: /sys/block/zram0 not present" >&2
    exit 1
fi

echo 1 > /sys/block/zram0/reset 2>/dev/null || true
if grep -qw "$ZRAM_ALGO" /sys/block/zram0/comp_algorithm 2>/dev/null; then
    echo "$ZRAM_ALGO" > /sys/block/zram0/comp_algorithm
fi
echo "$ZRAM_SIZE" > /sys/block/zram0/disksize
mkswap -L g98-zram /dev/zram0 >/dev/null
swapon -p "$ZRAM_PRIO" /dev/zram0

echo "g98-zram: enabled /dev/zram0 size=$ZRAM_SIZE algo=$ZRAM_ALGO prio=$ZRAM_PRIO"
swapon --show
