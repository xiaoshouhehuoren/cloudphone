#!/bin/bash
# g98-wifi-attach.sh <container>  -- 把 hwsimN 虚拟 Wi-Fi 射频注入容器 wxN 并拉起原生 AOSP Wi-Fi
# 幂等，可由 wx-start.sh 与 g98-netup-all.sh（处理 bare docker restart）反复调用。
set -u
C=${1:?usage: g98-wifi-attach.sh <wx1..wx6>}
N="${C#wx}"
case "$N" in
  [1-6]) ;;
  *) echo "g98-wifi-attach: unsupported container $C" >&2; exit 1 ;;
esac

SSID=${G98_WIFI_SSID:-TP-LINK_5G_A8F2}
PSK=${G98_WIFI_PSK:-g98wifi2026}

PID=$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null || true)
[ -n "$PID" ] && [ "$PID" != "0" ] || { echo "g98-wifi-attach: $C not running" >&2; exit 1; }

# 1) 从 /srv/redroid/wx-identities.conf 派生稳定的小米 OUI 风格 Wi-Fi MAC
CONF=/srv/redroid/wx-identities.conf
ETH_MAC=$(awk -v c="$C" '$1==c {print $3; exit}' "$CONF" 2>/dev/null || true)
W_MAC=$(printf "7c:01:91:35:a8:%02x" "$N")
if [ -n "$ETH_MAC" ]; then
  B4=$(echo "$ETH_MAC" | awk -F: '{print $4}')
  B5=$(echo "$ETH_MAC" | awk -F: '{print $5}')
  B6=$(echo "$ETH_MAC" | awk -F: '{print $6}')
  if [ -n "$B4" ] && [ -n "$B5" ] && [ -n "$B6" ]; then
    W_MAC="7c:01:91:${B4}:${B5}:${B6}"
  fi
fi

# 2) 若容器内尚无 wlan0：若还没有任何 wlan* 则移入 hwsim$N，再把容器内 wlan* 重命名为 wlan0 并设置 MAC
if ! nsenter -t "$PID" -n ip link show wlan0 >/dev/null 2>&1; then
  CUR_IF=$(nsenter -t "$PID" -n ip -o link show 2>/dev/null | awk -F': ' '$2 ~ /^wlan[0-9]+$/ {print $2; exit}')
  if [ -z "$CUR_IF" ]; then
    PHY=$(ls "/sys/devices/virtual/mac80211_hwsim/hwsim${N}/ieee80211" 2>/dev/null | head -n1 || true)
    if [ -z "$PHY" ]; then
      echo "g98-wifi-attach: $C hwsim${N} phy not in host netns" >&2
      exit 1
    fi
    iw phy "$PHY" set netns "$PID"
    sleep 0.2
    CUR_IF=$(nsenter -t "$PID" -n ip -o link show 2>/dev/null | awk -F': ' '$2 ~ /^wlan[0-9]+$/ {print $2; exit}')
  fi
  if [ -n "$CUR_IF" ] && [ "$CUR_IF" != "wlan0" ]; then
    nsenter -t "$PID" -n ip link set "$CUR_IF" down 2>/dev/null || true
    nsenter -t "$PID" -n ip link set "$CUR_IF" name wlan0
  fi
  nsenter -t "$PID" -n ip link set wlan0 down 2>/dev/null || true
  nsenter -t "$PID" -n ip link set wlan0 address "$W_MAC" 2>/dev/null || true
fi

# 3) 遮蔽 /sys/module/mac80211_hwsim（不让 App 枚举到 hwsim 模块目录）
docker exec "$C" sh -c '
  M=/data/local/tmp/.sysmeta/empty_hwsim
  mkdir -p "$M"
  if [ -d /sys/module/mac80211_hwsim ] && ! grep -q " /sys/module/mac80211_hwsim " /proc/self/mountinfo 2>/dev/null; then
    mount --bind "$M" /sys/module/mac80211_hwsim 2>/dev/null || true
  fi
' >/dev/null 2>&1 || true

# 4) 等容器 boot_completed 再操作 Android Wi-Fi 框架
BOOT=$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
[ "$BOOT" = "1" ] || { echo "g98-wifi-attach: $C wlan0 injected (mac=$W_MAC), waiting boot_completed"; exit 0; }

# 5) 若尚未连上目标 SSID，则关掉 eth0、确保 wpa_supplicant 就绪、拉起 Wi-Fi 并关联
CONN=$(docker exec "$C" sh -c 'dumpsys connectivity 2>/dev/null | grep -q "Transports: WIFI.*VALIDATED" && echo OK || echo NO' 2>/dev/null || echo NO)
if [ "$CONN" != "OK" ]; then
  nsenter -t "$PID" -n ip link set eth0 down 2>/dev/null || true
  # 确保目录权限正确（init 启动的 wpa_supplicant 属于 wifi 组）
  docker exec "$C" sh -c 'mkdir -p /data/vendor/wifi/wpa/sockets && chown -R wifi:wifi /data/vendor/wifi && chmod 770 /data/vendor/wifi /data/vendor/wifi/wpa /data/vendor/wifi/wpa/sockets' >/dev/null 2>&1 || true
  if ! docker exec "$C" sh -c 'cmd wifi status 2>/dev/null | grep -q "Wifi is enabled"' 2>/dev/null; then
    docker exec "$C" setprop ctl.restart vendor.wifi_hal_legacy 2>/dev/null || true
    sleep 1
    docker exec "$C" svc wifi enable >/dev/null 2>&1 || true
    sleep 2
  fi
  if ! docker exec "$C" sh -c "cmd wifi list-networks 2>/dev/null | grep -Fq '$SSID'" 2>/dev/null; then
    docker exec "$C" cmd wifi connect-network "$SSID" wpa2 "$PSK" >/dev/null 2>&1 || true
  else
    docker exec "$C" cmd wifi start-scan >/dev/null 2>&1 || true
    docker exec "$C" cmd wifi connect-network "$SSID" wpa2 "$PSK" >/dev/null 2>&1 || true
  fi
  for i in $(seq 1 15); do
    if docker exec "$C" sh -c 'dumpsys connectivity 2>/dev/null | grep -q "Transports: WIFI.*VALIDATED"' 2>/dev/null; then
      CONN="OK"
      break
    fi
    sleep 1
  done
fi

WIP=$(nsenter -t "$PID" -n ip -4 -o addr show dev wlan0 2>/dev/null | awk '{print $4}' | head -n1 || true)
echo "g98-wifi-attach: $C mac=$W_MAC ip=${WIP:-none} validated=$CONN"
[ "$CONN" = "OK" ]
