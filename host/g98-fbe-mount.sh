#!/bin/bash
# G98 encrypted /data volumes: mount the pre-created dm-crypt images before Docker/instances start.
# The key files are host-root-only. This protects the backing disk image at rest (including
# copies/snapshots of the image), not a host root attacker while the volume is mounted.
# This is dm-crypt full-volume encryption, NOT Android file-based encryption (FBE).
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
umask 077
BASE=${G98_FBE_BASE:-/srv/g98-fbe}
RAW=${G98_FBE_RAW:-$BASE/raw}
KEYS=${G98_FBE_KEYS:-$BASE/keys}
DATA=${G98_FBE_DATA:-/srv/vmdata}
IDS=${G98_FBE_IDS:-"1 2 3 4 5"}

modprobe dm_mod
modprobe dm_crypt

for n in $IDS; do
  img=$RAW/wx$n.img
  keyfile=$KEYS/wx$n.key
  target=$DATA/wx$n
  mapper=wx${n}data
  dev=/dev/mapper/$mapper

  [ -e "$img" ] || continue
  [ -s "$keyfile" ] || { echo "wx$n: missing key file" >&2; exit 1; }

  if mountpoint -q "$target"; then
    src=$(findmnt -n -o SOURCE --target "$target" 2>/dev/null || true)
    if [ "$(readlink -f "$src")" != "$(readlink -f "$dev")" ]; then
      echo "wx$n: $target is mounted from unexpected source: $src" >&2
      exit 1
    fi
    echo "wx$n: already mounted from $dev"
    continue
  fi

  if ! dmsetup info "$mapper" >/dev/null 2>&1; then
    loop=$(losetup -j "$img" 2>/dev/null | awk -F: 'NR==1 {print $1}')
    if [ -z "$loop" ]; then
      loop=$(losetup --find --show "$img")
    fi
    [ -b "$loop" ] || { echo "wx$n: no backing loop device" >&2; exit 1; }
    sectors=$(blockdev --getsz "$loop")
    key=$(cat "$keyfile")
    if [[ ! "$key" =~ ^[0-9a-f]{128}$ ]]; then
      echo "wx$n: invalid key format" >&2
      exit 1
    fi
    # Feed the table on stdin so the key does not appear in a process argument list.
    printf '0 %s crypt aes-xts-plain64 %s 0 %s 0\n' "$sectors" "$key" "$loop" | dmsetup create "$mapper"
    unset key
  fi

  # Refuse to mount an unexpected mapping type.
  table=$(dmsetup table "$mapper" 2>/dev/null || true)
  case "$table" in
    *" crypt aes-xts-plain64 "*) ;;
    *) echo "wx$n: $mapper is not a dm-crypt volume" >&2; exit 1;;
  esac
  unset table

  mkdir -p "$target"
  mount -t ext4 -o rw,noatime,nodiratime,errors=remount-ro,seclabel,data=writeback,commit=600 "$dev" "$target"
  echo "wx$n: mounted encrypted volume $dev at $target"
done
