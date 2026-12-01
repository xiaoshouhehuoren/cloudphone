#!/bin/bash
# Deploy realistic MediaTek/K50 Thermal HAL 2.0 binary to board & all running wx* containers.
set -euo pipefail
H="${G98_HOST:-192.168.5.111}"
BIN="${1:-android.hardware.thermal@2.0-service.mtk}"
[ -f "$BIN" ] || { echo "missing binary: $BIN (build via cloudphone/hal/thermal2_0/build_thermal.sh)" >&2; exit 1; }

if [ -z "${SSH_ASKPASS:-}" ] && [ -f "C:/Users/rosetta/Desktop/g98/_askpass.cmd" ]; then
  export SSH_ASKPASS="C:/Users/rosetta/Desktop/g98/_askpass.cmd" SSH_ASKPASS_REQUIRE=force DISPLAY=:0
fi
SSHOPT="-o StrictHostKeyChecking=no -o PreferredAuthentications=password -o PubkeyAuthentication=no"

scp $SSHOPT "$BIN" "root@$H:/tmp/thermal_hal_new" >/dev/null
ssh $SSHOPT "root@$H" 'bash -s' <<'EOS'
set -euo pipefail
mkdir -p /root/artifacts
cp -f /tmp/thermal_hal_new /root/android.hardware.thermal@2.0-service.mtk
cp -f /tmp/thermal_hal_new /root/artifacts/android.hardware.thermal@2.0-service.mtk
chmod 755 /root/android.hardware.thermal@2.0-service.mtk /root/artifacts/android.hardware.thermal@2.0-service.mtk
rm -f /tmp/thermal_hal_new

for C in $(/usr/bin/docker ps --format '{{.Names}}' | grep -E '^wx[0-9]+$'); do
  MTK=/vendor/bin/hw/android.hardware.thermal@2.0-service.mtk
  MOCK=/vendor/bin/hw/android.hardware.thermal@2.0-service.mock
  RC=/vendor/etc/init/android.hardware.thermal@2.0-service.rc
  /usr/bin/docker cp /root/artifacts/android.hardware.thermal@2.0-service.mtk "$C:$MTK.new"
  /usr/bin/docker exec "$C" setprop ctl.stop vendor.thermal-hal-2-0-mock >/dev/null 2>&1 || true
  /usr/bin/docker exec "$C" setprop ctl.stop vendor.thermal-hal-2-0 >/dev/null 2>&1 || true
  sleep 1
  /usr/bin/docker exec "$C" /system/bin/sh -c '
    set -e
    mtk=$1; mock=$2; rc=$3
    kill $(pidof android.hardware.thermal@2.0-service.mock) 2>/dev/null || true
    kill $(pidof android.hardware.thermal@2.0-service.mtk) 2>/dev/null || true
    chmod 755 "$mtk.new"
    cp -f "$mtk.new" "$mock"
    chmod 755 "$mock"
    mv -f "$mtk.new" "$mtk"
    if [ -f "$rc" ]; then
      sed -i         -e "s#vendor.thermal-hal-2-0-mock#vendor.thermal-hal-2-0#g"         -e "s#android.hardware.thermal@2.0-service.mock#android.hardware.thermal@2.0-service.mtk#g"         "$rc" 2>/dev/null || true
    fi
  ' sh "$MTK" "$MOCK" "$RC"
  /usr/bin/docker exec "$C" setprop ctl.start vendor.thermal-hal-2-0 >/dev/null 2>&1 || true
  /usr/bin/docker exec "$C" setprop ctl.start vendor.thermal-hal-2-0-mock >/dev/null 2>&1 || true
  sleep 2
  echo "=== $C dumpsys thermalservice ==="
  /usr/bin/docker exec "$C" dumpsys thermalservice 2>/dev/null | grep -E "Temperature{|CoolingDevice{|HAL Ready" | head -n 20
done
EOS
