#!/bin/bash
# Hourly housekeeping: trim Android app caches inside running containers.
# NOTE: Do NOT write 1 to /proc/sys/vm/drop_caches here — on USB root disks,
# evicting clean page cache forces WeChat/ART/system_server to re-read hundreds
# of MB from USB storage and triggers multi-second I/O stalls.
set -u
DOCKER=/usr/bin/docker
[ -x "$DOCKER" ] || DOCKER=docker

for c in $("$DOCKER" ps --format '{{.Names}}' 2>/dev/null | grep -E '^wx[0-9]+$'); do
    "$DOCKER" exec "$c" pm trim-caches 256M >/dev/null 2>&1 && echo "trim $c ok"
done
free -m | sed -n 2p
