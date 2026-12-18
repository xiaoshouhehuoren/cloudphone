#!/bin/bash
# g98-miui14-props.sh — 给 locked Redmi 实例补上 MIUI 14 版本身份属性。
#
# 用法（宿主 root）：g98-miui14-props.sh <1..5>
# locked 实例的 / 是只读 ext4，不能靠 setprop ro.* 或在线改 build.prop。
# 脚本只停目标实例（systemctl stop 同时收掉该实例 touch bridge），按既有
# l23-apply-one.sh 的方法在宿主 loop,rw 挂 /srv/rootfs/wxN/rootfs.ext4，
# 将版本属性追加到 /vendor/build.prop，卸盘后再由 systemd 拉起并逐项回读。
set -Eeuo pipefail

MIUI14_PROPERTIES=(
  'ro.miui.ui.version.name=V140'
  'ro.miui.ui.version.code=14'
)

append_miui14_properties() {
  local target=${1:?target build.prop required}
  local kv key missing=0
  if [ ! -f "$target" ] || [ ! -r "$target" ] || [ ! -w "$target" ]; then
    echo "MIUI14_PROPS_ERROR target missing or not writable: $target" >&2
    return 1
  fi
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    key=${kv%%=*}
    if grep -qE "^${key}=" -- "$target" && ! grep -Fxq -- "$kv" "$target"; then
      echo "MIUI14_PROPS_ERROR $key already has a different value in $target" >&2
      return 1
    fi
  done
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    grep -Fxq -- "$kv" "$target" || missing=$((missing + 1))
  done
  if [ "$missing" -eq 0 ]; then
    echo "MIUI14_PROPS_ALREADY_PRESENT"
    return 0
  fi
  # 原文件末尾已有换行；这里分隔注释并保留原权限与属主（追写不换 inode）。
  printf '\n# G98 MIUI 14 version identity\n' >> "$target"
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    if ! grep -Fxq -- "$kv" "$target"; then
      printf '%s\n' "$kv" >> "$target"
    fi
  done
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    if ! grep -Fxq -- "$kv" "$target"; then
      echo "MIUI14_PROPS_ERROR verify failed for $kv" >&2
      return 1
    fi
  done
  echo "MIUI14_PROPS_APPENDED"
}

# 允许离线单测直接加载纯函数；正常运行绝不进入这里。
if [ "${G98_MIUI14_PROPS_LIB_ONLY:-0}" = 1 ]; then
  return 0 2>/dev/null || exit 0
fi

if [ "$#" -ne 1 ]; then
  echo "usage: g98-miui14-props.sh <1..5>" >&2
  exit 2
fi
N=$1
case "$N" in
  1|2|3|4|5) ;;
  *) echo "expected instance number 1..5" >&2; exit 2 ;;
esac

C="wx$N"
UNIT="g98-wx@${N}.service"
TOUCH_UNIT="g98-wx-touchd@${N}.service"
IMG="/srv/rootfs/$C/rootfs.ext4"
MOUNT="/mnt/g98-miui14-$C"
BACKUP="/root/backup/g98-miui14-props-20261218/$C"
LOCK="/run/g98-miui14-props-$N.lock"

exec 9>"$LOCK"
flock -w 120 9

for command in docker systemctl mountpoint losetup sha256sum; do
  command -v "$command" >/dev/null || { echo "missing command: $command" >&2; exit 1; }
done
[ -f "$IMG" ] && [ -s "$IMG" ] || { echo "missing rootfs image: $IMG" >&2; exit 1; }
if [ "$(id -u)" -ne 0 ]; then
  echo "must run as root" >&2
  exit 1
fi

running=$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null || true)
if [ "$running" = true ]; then
  booted=$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
  if [ "$booted" != 1 ]; then
    echo "MIUI14_PROPS_ERROR $C is running but not booted" >&2
    exit 1
  fi
  name=$(docker exec "$C" getprop ro.miui.ui.version.name 2>/dev/null | tr -d '\r' || true)
  code=$(docker exec "$C" getprop ro.miui.ui.version.code 2>/dev/null | tr -d '\r' || true)
  if [ "$name" = V140 ] && [ "$code" = 14 ]; then
    if ! systemctl is-active --quiet "$TOUCH_UNIT"; then
      echo "WX${N}_MIUI14_TOUCH_RESTART unit=$TOUCH_UNIT"
      systemctl start "$TOUCH_UNIT"
    fi
    vendor_sha=$(docker exec "$C" sha256sum /vendor/build.prop 2>/dev/null | awk '{print $1}' || true)
    echo "WX${N}_MIUI14_PROPS_ALREADY_ACTIVE name=$name code=$code vendor_sha256=$vendor_sha"
    exit 0
  fi
fi

state=$(systemctl show -p ActiveState --value "$UNIT" 2>/dev/null || true)
case "$state" in
  active|inactive|failed) ;;
  *) echo "MIUI14_PROPS_ERROR $UNIT is in state $state" >&2; exit 1 ;;
esac

echo "WX${N}_MIUI14_PROPS_STOP unit=$UNIT running=$running"
if [ "$running" = true ] || [ "$state" = active ]; then
  systemctl stop "$UNIT"
fi
for _ in $(seq 1 40); do
  running=$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null || true)
  [ "$running" != true ] && break
  sleep 0.5
done
if [ "$running" = true ]; then
  echo "MIUI14_PROPS_ERROR $C still running after stop" >&2
  exit 1
fi
for _ in $(seq 1 40); do
  [ -z "$(losetup -j "$IMG" 2>/dev/null || true)" ] && break
  sleep 0.5
done
if [ -n "$(losetup -j "$IMG" 2>/dev/null || true)" ]; then
  echo "MIUI14_PROPS_ERROR rootfs still has a loop device: $IMG" >&2
  exit 1
fi

mkdir -p "$MOUNT" "$BACKUP"
if mountpoint -q "$MOUNT"; then
  echo "MIUI14_PROPS_ERROR mountpoint already busy: $MOUNT" >&2
  exit 1
fi

cleanup() {
  local rc=$?
  trap - ERR
  if mountpoint -q "$MOUNT"; then
    sync || true
    umount "$MOUNT" || true
  fi
  exit "$rc"
}
trap cleanup ERR
mount -o loop,rw "$IMG" "$MOUNT"

PROP="$MOUNT/vendor/build.prop"
if [ ! -f "$PROP" ]; then
  echo "MIUI14_PROPS_ERROR missing $PROP on mounted rootfs" >&2
  false
fi
ORIG_SHA=$(sha256sum "$PROP" | awk '{print $1}')
echo "WX${N}_MIUI14_PROPS_BEFORE vendor_sha256=$ORIG_SHA size=$(stat -c %s "$PROP")"
if [ ! -f "$BACKUP/vendor.build.prop.orig" ]; then
  cp -a "$PROP" "$BACKUP/vendor.build.prop.orig"
  printf '%s  /vendor/build.prop\n' "$ORIG_SHA" > "$BACKUP/original.sha256"
fi

append_miui14_properties "$PROP"
PATCHED_SHA=$(sha256sum "$PROP" | awk '{print $1}')
printf '%s  /vendor/build.prop\n' "$PATCHED_SHA" > "$BACKUP/patched.sha256"
printf 'patched_at=%s\n' "$(date -Is)" > "$BACKUP/metadata.txt"
printf 'original_sha256=%s\npatched_sha256=%s\n' "$ORIG_SHA" "$PATCHED_SHA" >> "$BACKUP/metadata.txt"
echo "WX${N}_MIUI14_PROPS_PATCHED vendor_sha256=$PATCHED_SHA backup=$BACKUP/vendor.build.prop.orig"

sync
umount "$MOUNT"
trap - ERR

echo "WX${N}_MIUI14_PROPS_START unit=$UNIT"
systemctl start "$UNIT"
# PartOf= 只保证 stop 会带走 touch bridge，不会随 g98-wx@ 自动拉起；
# 因此容器回来后必须显式启动本实例的桥，否则界面可看但输入全不可用。
echo "WX${N}_MIUI14_TOUCH_START unit=$TOUCH_UNIT"
systemctl start "$TOUCH_UNIT"

name=''
code=''
booted=''
for _ in $(seq 1 60); do
  name=$(docker exec "$C" getprop ro.miui.ui.version.name 2>/dev/null | tr -d '\r' || true)
  code=$(docker exec "$C" getprop ro.miui.ui.version.code 2>/dev/null | tr -d '\r' || true)
  booted=$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
  if [ "$name" = V140 ] && [ "$code" = 14 ] && [ "$booted" = 1 ]; then
    break
  fi
  sleep 1
done
if [ "$name" != V140 ] || [ "$code" != 14 ] || [ "$booted" != 1 ]; then
  echo "MIUI14_PROPS_ERROR boot verification failed name=$name code=$code booted=$booted backup=$BACKUP" >&2
  exit 1
fi
vendor_sha=$(docker exec "$C" sha256sum /vendor/build.prop | awk '{print $1}')
if [ "$vendor_sha" != "$PATCHED_SHA" ]; then
  echo "MIUI14_PROPS_ERROR in-container vendor hash $vendor_sha != $PATCHED_SHA" >&2
  exit 1
fi
if ! systemctl is-active --quiet "$TOUCH_UNIT"; then
  echo "MIUI14_PROPS_ERROR touch bridge is not active: $TOUCH_UNIT" >&2
  exit 1
fi
echo "WX${N}_MIUI14_PROPS_OK name=$name code=$code boot_completed=$booted vendor_sha256=$vendor_sha"
