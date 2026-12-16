#!/usr/bin/env bash
# Build a separate image with Android's default hidden-API enforcement restored.
# No Android container is started: docker create/cp only edits an offline build context.
set -Eeuo pipefail

BASE=${1:-g98/redroid-panthor-rt:13-fuxi-v14}
TARGET=${2:-${BASE}-hiddenapi}
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
command -v docker python3 >/dev/null
[[ "$BASE" != "$TARGET" ]] || { echo "hiddenapi-build: TARGET must differ from BASE" >&2; exit 2; }

WORK=$(mktemp -d)
CID=""
cleanup() {
  [[ -z "$CID" ]] || docker rm -f "$CID" >/dev/null 2>&1 || true
  rm -rf -- "$WORK"
}
trap cleanup EXIT INT TERM HUP

CID=$(docker create --entrypoint /system/bin/true "$BASE")
for rel in system/build.prop vendor/build.prop odm/etc/build.prop product/etc/build.prop system_ext/etc/build.prop vendor_dlkm/etc/build.prop vendor/odm_dlkm/etc/build.prop; do
  mkdir -p -- "$WORK/$(dirname -- "$rel")"
  # Missing partition-specific files are normal; docker cp failure is not fatal here.
  docker cp "$CID:/$rel" "$WORK/$rel" >/dev/null 2>&1 || rm -f -- "$WORK/$rel"
done
python3 "$HERE/hiddenapi_enforce.py" --root "$WORK" --enable

{
  printf 'FROM %s\n' "$BASE"
  while IFS= read -r path; do
    rel=${path#"$WORK/"}
    printf 'COPY %s /%s\n' "$rel" "$rel"
  done < <(find "$WORK" -type f -name build.prop -print | sort)
} > "$WORK/Dockerfile"
docker build --pull=false -t "$TARGET" "$WORK"
echo "hiddenapi-build: built $TARGET from $BASE (production tag unchanged)"
