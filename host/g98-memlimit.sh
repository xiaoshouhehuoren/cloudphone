#!/bin/bash
# Dynamically assign per-container cgroup v2 memory limits (memory.high / memory.max / memory.swap.max)
# based on host MemTotal and the number of currently running wxN containers.
#
# Why dynamic:
#   - An active WeChat instance (main + appbrand0/1 + xweb + system_server + shmem)
#     routinely uses 3.0-3.8 GB during mini-program and face verification flows.
#   - Hardcoding 2688M on a 16GB RK3588 board when only 2-3 containers are running
#     causes continuous memory.high throttling, millions of file refaults, and USB
#     swap bus lockups even while 7GB+ host RAM sits idle.
#   - Override manually with G98_MEM_HIGH_MB / G98_MEM_MAX_MB / G98_MEM_SWAP_MB.
set -u
DOCKER=/usr/bin/docker
[ -x "$DOCKER" ] || DOCKER=docker

MEM_TOTAL_MB=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)
[ -n "${MEM_TOTAL_MB:-}" ] && [ "$MEM_TOTAL_MB" -gt 0 ] || MEM_TOTAL_MB=16000

CONTAINERS=()
while IFS= read -r c; do
    [ -n "$c" ] && CONTAINERS+=("$c")
done < <("$DOCKER" ps --format '{{.Names}}' 2>/dev/null | grep -E '^wx[0-9]+$' | sort)

N=${#CONTAINERS[@]}
if [ "$N" -eq 0 ]; then
    echo "g98-memlimit: no running wx containers"
    exit 0
fi

# Reserve 2048MB for host services (kernel, g98-camd, mediamtx, console3, thermald).
RESERVE_MB=${G98_HOST_RESERVE_MB:-2048}
BUDGET_MB=$((MEM_TOTAL_MB - RESERVE_MB))
[ "$BUDGET_MB" -lt 2560 ] && BUDGET_MB=2560

AUTO_HIGH=$((BUDGET_MB / N))
# Clamp soft ceiling: [2688M, 4608M]
[ "$AUTO_HIGH" -lt 2688 ] && AUTO_HIGH=2688
[ "$AUTO_HIGH" -gt 4608 ] && AUTO_HIGH=4608

AUTO_MAX=$((AUTO_HIGH + 1024))
[ "$AUTO_MAX" -gt 5632 ] && AUTO_MAX=5632

HIGH="${G98_MEM_HIGH_MB:-$AUTO_HIGH}"
MAX="${G98_MEM_MAX_MB:-$AUTO_MAX}"
SWAP="${G98_MEM_SWAP_MB:-2048}"

cgroup_of() {
    id=$1
    for p in /sys/fs/cgroup/system.slice/docker-$id.scope \
             /sys/fs/cgroup/docker/$id \
             /sys/fs/cgroup/system.slice/docker-$id*.scope; do
        [ -d "$p" ] && { echo "$p"; return 0; }
    done
    return 1
}

applied=0
for c in "${CONTAINERS[@]}"; do
    id=$("$DOCKER" inspect -f '{{.Id}}' "$c" 2>/dev/null) || continue
    p=$(cgroup_of "$id") || { echo "g98-memlimit: no cgroup for $c"; continue; }
    ok=0
    if [ -w "$p/memory.max" ]; then
        echo "${MAX}M" > "$p/memory.max" 2>/dev/null || true
    fi
    if [ -w "$p/memory.high" ]; then
        echo "${HIGH}M" > "$p/memory.high" 2>/dev/null && ok=1
    fi
    if [ -w "$p/memory.swap.max" ]; then
        echo "${SWAP}M" > "$p/memory.swap.max" 2>/dev/null || true
    fi
    cur=$(cat "$p/memory.current" 2>/dev/null || echo 0)
    swcur=$(cat "$p/memory.swap.current" 2>/dev/null || echo 0)
    echo "g98-memlimit: $c (N=$N) soft=${HIGH}M hard=${MAX}M swap=${SWAP}M now=$((cur/1024/1024))M sw=$((swcur/1024/1024))M ok=$ok"
    if [ -x /usr/local/bin/g98-tcp-keepalive ]; then
        /usr/local/bin/g98-tcp-keepalive "$p" 30 15 4 >/dev/null 2>&1 || true
    fi
    applied=$((applied+ok))
done
echo "g98-memlimit: applied=$applied total_ram=${MEM_TOTAL_MB}M running=$N"
# G98_HOST_VM_GUARD: Android init's extra_free_kbytes.sh overwrites host /proc/sys/vm.
sysctl -qw vm.watermark_scale_factor=50 vm.swappiness=20 net.core.netdev_budget=600 net.core.netdev_budget_usecs=8000 2>/dev/null || true
command -v ethtool >/dev/null 2>&1 && ethtool -K eth3 gro off 2>/dev/null || true
exit 0
