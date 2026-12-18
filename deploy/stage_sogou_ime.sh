#!/bin/bash
# 将固定版本的搜狗输入法 APK 放到本板 /srv/redroid/apk/sogou.apk。
# 它是所有 wxN（含未来新建实例）的标准组件；优先使用板上已有文件，
# 否则从 GitHub Release 下载。任何来源都必须通过固定 SHA-256 校验。
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="${G98_SOGOU_APK_DEST:-/srv/redroid/apk/sogou.apk}"
EXPECTED_SHA256="9340cff1a31c6a305d18b2c75e41e9f839def8735e11e116616b570742251d3b"
URL="${G98_SOGOU_APK_URL:-https://github.com/xiaoshouhehuoren/cloudphone/releases/download/sogou-ime-20.21.1/sogou.apk}"

verify() {
  [ -f "$1" ] || return 1
  printf '%s  %s\n' "$EXPECTED_SHA256" "$1" | sha256sum -c - >/dev/null 2>&1
}

if verify "$DEST"; then
  echo "Sogou IME already staged and verified: $DEST"
  exit 0
fi

install -d -m 755 "$(dirname "$DEST")"
tmp="$(mktemp "${DEST}.tmp.XXXXXX")"
cleanup() { rm -f "$tmp"; }
trap cleanup EXIT

source_kind=""
for cand in "${G98_SOGOU_APK_SOURCE:-}" "$HERE/apk/sogou.apk" \
            /root/apk/sogou.apk /root/artifacts/sogou.apk; do
  if [ -n "$cand" ] && verify "$cand"; then
    install -m 644 "$cand" "$tmp"
    source_kind="copied from $cand"
    break
  fi
done

if [ -z "$source_kind" ]; then
  if ! command -v curl >/dev/null 2>&1; then
    echo "Sogou IME APK not found locally and curl is unavailable; cannot fetch $URL" >&2
    exit 1
  fi
  echo "Sogou IME APK not found locally; downloading pinned release asset..."
  if ! curl -fL --retry 3 --retry-delay 2 --connect-timeout 15 --max-time 600 \
       -o "$tmp" "$URL"; then
    echo "Sogou IME APK download failed: $URL" >&2
    exit 1
  fi
  source_kind="downloaded from $URL"
fi

if ! verify "$tmp"; then
  echo "Sogou IME APK SHA-256 mismatch; refusing to stage" >&2
  exit 1
fi
chmod 644 "$tmp"
mv -f "$tmp" "$DEST"
echo "Staged Sogou IME APK ($source_kind) -> $DEST"
