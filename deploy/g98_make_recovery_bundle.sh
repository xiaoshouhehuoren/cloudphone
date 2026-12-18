#!/bin/bash
# G98 P0-2 完整恢复包构建脚本（板子侧运行，只读采集，不干扰运行中的 wx1..wx5）
# 用法:
#   bash g98_make_recovery_bundle.sh [OUT_DIR] [--with-data] [--reuse-existing]
set -euo pipefail

TS=$(date +%Y%m%d-%H%M%S)
OUT_DIR="${1:-/srv/g98-recovery/bundle-$TS}"
WITH_DATA=0
REUSE=0
for arg in "$@"; do
  [ "$arg" = "--with-data" ] && WITH_DATA=1
  [ "$arg" = "--reuse-existing" ] && REUSE=1
done

PROD_IMG="g98/redroid-panthor-rt:13-fuxi-v3"
mkdir -p "$OUT_DIR"/{boot,docker-image,host-runtime,host-runtime/artifacts,host-runtime/tests,host-runtime/usr-local,host-runtime/mediamtx,systemd,configs,apks,metadata}

echo "[1/7] Backing up /boot (kernel, initrd, uInitrd, dtb, armbianEnv, boot.scr)..."
if [ "$REUSE" = "1" ] && [ -s "$OUT_DIR/boot/boot-partition.tar.gz" ] && gzip -t "$OUT_DIR/boot/boot-partition.tar.gz" 2>/dev/null; then
  echo "  reusing verified boot-partition.tar.gz"
else
  tar -czf "$OUT_DIR/boot/boot-partition.tar.gz" -C /boot .
fi

echo "[2/7] Exporting production Docker image ($PROD_IMG)..."
IMG_TAR="$OUT_DIR/docker-image/redroid-panthor-rt-13-fuxi-v3.tar.gz"
if [ "$REUSE" = "1" ] && [ -s "$IMG_TAR" ] && gzip -t "$IMG_TAR" 2>/dev/null; then
  echo "  reusing verified redroid-panthor-rt-13-fuxi-v3.tar.gz"
else
  docker save "$PROD_IMG" | gzip -1 > "$IMG_TAR"
fi

echo "[3/7] Copying host runtime scripts, HAL, DEX, binaries, and /root/artifacts..."
for f in   /root/camera_v7.so   /root/g98-camd.py   /root/g98-camd-prep.sh   /root/g98-camd-adopt.sh   /root/console3.py   /root/frame_pump.py   /root/g98-sensors.dex   /root/g98-netup.sh   /root/g98-netup-all.sh   /root/netns_dns.py   /root/inputd.jar   /root/keepf   /root/recam.sh   /root/ffmpeg   /root/g98-tls.crt; do
  if [ -e "$f" ]; then cp -a "$f" "$OUT_DIR/host-runtime/"; fi
done
cp -a /root/mediamtx_dir/mediamtx /root/mediamtx_dir/mediamtx.yml "$OUT_DIR/host-runtime/mediamtx/" 2>/dev/null || true
cp -a /root/artifacts/. "$OUT_DIR/host-runtime/artifacts/" 2>/dev/null || true
mkdir -p "$OUT_DIR/host-runtime/g98-hwsim"
cp -a /root/g98-hwsim/. "$OUT_DIR/host-runtime/g98-hwsim/" 2>/dev/null || true
cp -a /root/tests/. "$OUT_DIR/host-runtime/tests/" 2>/dev/null || true
for f in /usr/local/bin/g98-memlimit.sh /usr/local/bin/g98-trim.sh /usr/local/sbin/g98-load-selinux /usr/local/sbin/selinux_load /usr/local/sbin/g98-nic-mac-fix.sh; do
  if [ -e "$f" ]; then cp -a "$f" "$OUT_DIR/host-runtime/usr-local/"; fi
done

echo "[4/7] Backing up systemd units and kernel module config..."
cp -a /etc/systemd/system/g98-*.service /etc/systemd/system/g98-*.timer "$OUT_DIR/systemd/" 2>/dev/null || true
tar -czf "$OUT_DIR/systemd/etc-modules.tar.gz" /etc/modules /etc/modules-load.d /etc/modprobe.d 2>/dev/null || true

echo "[5/7] Backing up configs, identities, policy, and APKs..."
cp -a /srv/redroid/wx-identities.conf /srv/redroid/wx-start.sh "$OUT_DIR/configs/"
if [ -f /etc/g98/policy-full3.bin ]; then cp -a /etc/g98/policy-full3.bin "$OUT_DIR/configs/"; fi
if [ -f /root/.ssh/g98_tunnel_ed25519.pub ]; then cp -a /root/.ssh/g98_tunnel_ed25519.pub "$OUT_DIR/configs/"; fi
if [ -f /srv/redroid/apk/wechat879.apk ]; then cp -a /srv/redroid/apk/wechat879.apk "$OUT_DIR/apks/"; fi
if [ -f /root/artifacts/ADBKeyboard.apk ]; then cp -a /root/artifacts/ADBKeyboard.apk "$OUT_DIR/apks/"; fi
# 搜狗输入法是所有实例的强制标准组件，恢复包必须带上固定哈希 APK。
if [ -f /srv/redroid/apk/sogou.apk ]; then
  cp -a /srv/redroid/apk/sogou.apk "$OUT_DIR/apks/"
else
  echo "ERROR: missing /srv/redroid/apk/sogou.apk; run deploy/stage_sogou_ime.sh first" >&2
  exit 1
fi

echo "[6/7] Recording system & container metadata..."
{
  echo "BUNDLE_TIME=$(date -Is)"
  echo "HOSTNAME=$(hostname)"
  echo "UNAME=$(uname -a)"
  echo "DOCKER=$(docker --version)"
  echo "IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$PROD_IMG")"
} > "$OUT_DIR/metadata/system.txt"
cat /etc/os-release > "$OUT_DIR/metadata/os-release.txt" 2>/dev/null || true
ip -br link > "$OUT_DIR/metadata/ip-link.txt" 2>/dev/null || true
lsblk -f > "$OUT_DIR/metadata/lsblk.txt" 2>/dev/null || true
systemctl list-unit-files 'g98-*' --no-pager > "$OUT_DIR/metadata/systemd-units.txt" 2>/dev/null || true
docker inspect wx1 wx2 wx3 wx4 wx5 > "$OUT_DIR/metadata/docker-inspect-wx1-5.json" 2>/dev/null || true
python3 /root/tests/g98_health_check.py --json > "$OUT_DIR/metadata/health-snapshot.json" 2>/dev/null || true

if [ "$WITH_DATA" = "1" ]; then
  echo "[6b] Archiving wx1..wx5 /srv/redroid/wx* data directories (live consistent snapshot best-effort)..."
  mkdir -p "$OUT_DIR/wx-data"
  for c in wx1 wx2 wx3 wx4 wx5; do
    tar --warning=no-file-changed --warning=no-file-removed -czf "$OUT_DIR/wx-data/$c-data.tar.gz" -C /srv/redroid "$c" || true
  done
fi

echo "[7/7] Generating SHA256SUMS..."
(
  cd "$OUT_DIR"
  find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS
)

du -sh "$OUT_DIR"
wc -l "$OUT_DIR/SHA256SUMS"
echo "BUNDLE_READY=$OUT_DIR"
