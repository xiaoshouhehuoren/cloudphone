#!/bin/bash
# Migrate one STOPPED wxN /srv/vmdata directory into a dm-crypt ext4 image.
# Keeps the original plaintext directory at /srv/g98-fbe/legacy/wxN until an operator
# verifies the instance and removes it. On any failure before completion, rolls back.
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
umask 077
N=${1:?usage: g98-fbe-migrate-one.sh <1-5>}
C=wx$N
BASE=${G98_FBE_BASE:-/srv/g98-fbe}
RAW=$BASE/raw
KEYS=$BASE/keys
LEGACY=$BASE/legacy/$C
TARGET=${G98_FBE_DATA:-/srv/vmdata}/$C
IMG=$RAW/$C.img
KEYF=$KEYS/$C.key
NAME=wx${N}data
DEV=/dev/mapper/$NAME
SIZE=${G98_FBE_SIZE:-8G}
LOOP=""

[ -d "$TARGET" ] || { echo "$C: target directory missing" >&2; exit 1; }
if mountpoint -q "$TARGET"; then echo "$C: target is already a mountpoint" >&2; exit 1; fi
[ ! -e "$LEGACY" ] || { echo "$C: legacy directory already exists" >&2; exit 1; }
[ ! -e "$IMG" ] || { echo "$C: image already exists" >&2; exit 1; }
[ ! -e "$KEYF" ] || { echo "$C: key already exists" >&2; exit 1; }
[ "$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null || true)" = "false" ] || {
  echo "$C: container must be stopped first" >&2; exit 1;
}
! dmsetup info "$NAME" >/dev/null 2>&1 || { echo "$C: mapper $NAME already exists" >&2; exit 1; }

modprobe dm_mod
modprobe dm_crypt
mkdir -p "$RAW" "$KEYS" "$BASE/legacy"
chmod 700 "$BASE" "$RAW" "$KEYS" "$BASE/legacy"

rollback() {
  local rc=$?
  trap - EXIT
  if [ "$rc" != 0 ]; then
    echo "$C: migration failed (rc=$rc), rolling back to original directory" >&2
    if mountpoint -q "$TARGET"; then umount "$TARGET" || true; fi
    dmsetup remove "$NAME" 2>/dev/null || true
    if [ -n "$LOOP" ]; then losetup -d "$LOOP" 2>/dev/null || true; fi
    if [ -d "$LEGACY" ] && ! mountpoint -q "$TARGET"; then
      rmdir "$TARGET" 2>/dev/null || true
      mv "$LEGACY" "$TARGET"
      echo "$C: original plaintext directory restored" >&2
    fi
    echo "$C: container remains stopped; start it with /srv/redroid/wx-start.sh $N after checking" >&2
    exit "$rc"
  fi
}
trap rollback EXIT

mv "$TARGET" "$LEGACY"
mkdir -p "$TARGET"
chmod 711 "$TARGET"

truncate -s "$SIZE" "$IMG"
chmod 600 "$IMG"
LOOP=$(losetup --find --show "$IMG")
SECTORS=$(blockdev --getsz "$LOOP")
head -c 64 /dev/urandom | od -An -tx1 -v | tr -d ' \n' > "$KEYF"
chmod 600 "$KEYF"
KEY=$(cat "$KEYF")
printf '0 %s crypt aes-xts-plain64 %s 0 %s 0\n' "$SECTORS" "$KEY" "$LOOP" | dmsetup create "$NAME"
unset KEY
mkfs.ext4 -q -F -L "${C}data" -m 0 "$DEV"
mount -t ext4 -o rw,noatime,nodiratime,errors=remount-ro,seclabel,data=writeback,commit=600 "$DEV" "$TARGET"
echo "$C: created $SIZE dm-crypt image and mounted $DEV"

rsync -aHAX --numeric-ids "$LEGACY/./" "$TARGET/"
sync
echo "$C: copied $(du -sh "$LEGACY" | awk '{print $1}') plaintext into encrypted volume; verifying checksums"

# Dry-run checksum comparison: no output means content, modes, owners, links and xattrs match.
changes=$(rsync -aHAXn --checksum --delete --itemize-changes --numeric-ids "$LEGACY/./" "$TARGET/")
if [ -n "$changes" ]; then
  echo "$C: encrypted copy differs from legacy:" >&2
  printf '%s\n' "$changes" | head -40 >&2
  exit 1
fi
echo "$C: READY encrypted volume mounted at $TARGET; legacy kept at $LEGACY"
trap - EXIT
