#!/bin/bash
# pivot-rootfs.sh — 把容器根文件系统从 docker overlay 换成 ext4 loop 镜像。
#
# 为什么：/proc/self/mountinfo 里出现 overlay/lowerdir/overlay2 是自检软件判定
# "这是容器不是真机" 的硬证据（hx.mount.container / hx.phys.apex）。docker 不支持
# 用 bind mount 替换 "/"，但容器是 privileged 的：可以在 init second_stage 之前
# 用 pivot_root 把根切到一块真的 ext4 块设备上（/dev/loopN）。
#
# 用法：
#   pivot-rootfs.sh wx1                 # 准备镜像 + 静态 pivot-init（幂等）
#   pivot-rootfs.sh --all               # 五台全部准备
#   pivot-rootfs.sh --rebuild wx1       # 强制重新导出镜像（容器改动后同步）
#
# 准备完之后必须删容器重建，新 argv 才会带 --entrypoint /data/pivot-init：
#   /root/g98-wifi-detach.sh wx1; docker rm -f wx1; bash /srv/vmdata/wx-start.sh 1
set -euo pipefail

HOST_SRC=${HOST_SRC:-/srv/rootfs}          # 镜像与挂载点（中性名，别用项目代号）
PIVOT_C=${PIVOT_C:-/root/pivot-init.c}
IMG_SIZE=${IMG_SIZE:-3G}
LABEL=${LABEL:-userdata}                    # ext4 卷标，别带项目代号
HERE=$(cd "$(dirname "$0")" && pwd)

# HAL 模块别名：gralloc/hwcomposer/camera 在 lib64/hw 与 lib/hw 下按 SoC 名查找
fix_hal_links() {
  local M=$1 d f src
  for d in vendor/lib64/hw vendor/lib/hw; do
    [ -d "$M/$d" ] || continue
    for f in gralloc hwcomposer camera; do
      for soc in mt6983 mt6895; do
        src=$M/$d/$f.$soc.so
        [ -f "$src" ] || continue
        for other in mt6983 mt6895; do
          [ "$other" = "$soc" ] && continue
          [ -e "$M/$d/$f.$other.so" ] && continue
          ln -sfn "$f.$soc.so" "$M/$d/$f.$other.so"
        done
      done
    done
  done
}

prepare_one() {
  local C=$1
  local rebuild=${2:-0}
  local D
  D=$HOST_SRC/$C
  local IMG
  IMG=$D/rootfs.ext4
  mkdir -p "$D"

  if [ "$rebuild" = 1 ] || [ ! -s "$IMG" ]; then
    echo "== $C: exporting rootfs from docker (this takes ~1 min)"
    docker export "$C" > "$D/rootfs.tar"
    rm -f "$IMG"
    truncate -s "$IMG_SIZE" "$IMG"
    mkfs.ext4 -q -F -L "$LABEL" "$IMG"
    mkdir -p "$D/mnt"
    mount -o loop "$IMG" "$D/mnt"
    # proc/sys/dev/data 由 pivot-init 在启动时重新 bind，这里不用带进去
    tar -xpf "$D/rootfs.tar" -C "$D/mnt" 2>/dev/null || true
    fix_hal_links "$D/mnt"
    cp -f "$HERE/pivot-init" "$D/mnt/pivot-init" 2>/dev/null || true
    sync
    umount "$D/mnt"
    rm -f "$D/rootfs.tar"
    echo "$C: image $(du -h --apparent-size "$IMG" | cut -f1) label=$LABEL"
  else
    echo "$C: image exists, skip export"
    # HAL 模块别名：argv 里的 ro.hardware*/gralloc 用的是 $PLATFORM(mt6895)，
    # 而底座镜像只有 mt6983 的实现，hw_get_module 找不到会起不来 surfaceflinger。
    # 两个方向都建符号链接，换哪个 profile 都能加载。
    mkdir -p "$D/mnt"
    mount -o loop,rw "$IMG" "$D/mnt"
    fix_hal_links "$D/mnt"
    sync
    umount "$D/mnt"
  fi

  # 容器内的 pivot-init 放在 /data（= /srv/vmdata/<C>），不占镜像也不必每次重导
  if [ -x /root/pivot-init ]; then
    cp -f /root/pivot-init "/srv/vmdata/$C/pivot-init"
    chmod 755 "/srv/vmdata/$C/pivot-init"
  fi
}

# 静态 pivot-init：容器里没有 libc 可依赖，必须静态链接
build_pivot() {
  if [ -x /root/pivot-init ] && [ /root/pivot-init -nt "$PIVOT_C" ]; then
    echo "pivot-init: up to date"
    return 0
  fi
  gcc -static -O2 -Wall -o /root/pivot-init "$PIVOT_C"
  echo "pivot-init: $(ls -l /root/pivot-init | awk '{print $5}') bytes"
}

case "${1:-}" in
  --all) build_pivot; for c in wx1 wx2 wx3 wx4 wx5; do prepare_one "$c" 0; done ;;
  --rebuild) build_pivot; shift; for c in "$@"; do prepare_one "$c" 1; done ;;
  ""|--help) sed -n '2,20p' "$0"; exit 0 ;;
  *) build_pivot; prepare_one "$1" "${2:-0}" ;;
esac

cat <<'EOS'

下一步（新 argv 才会加载 pivot-init）：
  /root/g98-wifi-detach.sh <C>
  docker rm -f <C>
  bash /srv/vmdata/wx-start.sh <N>        # N 是数字，不是 wxN
  /root/g98-wifi-attach.sh <C>
验证：
  docker exec <C> sh -c 'grep -cE "lowerdir=|/srv/dockerdata|overlay2" /proc/self/mountinfo'   # 期望 0
  docker exec <C> sh -c 'head -1 /proc/self/mountinfo'                                          # 期望 ext4 /dev/loopN
EOS