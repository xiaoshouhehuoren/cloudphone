#!/bin/bash
# g98-wifi-ap.sh -- G98 宿主机虚拟 5GHz Wi-Fi AP（mac80211_hwsim + hostapd + dnsmasq）
#
# 射频规划（7 个 hwsim 射频，对应 AP + wx1..wx6）：
#   hwsim0 -> AP (宿主机 wlan0, MAC b0:95:8e:41:7c:20, 5GHz ch149 80MHz, SSID=TP-LINK_5G_A8F2, 10.88.0.1/24)
#   hwsim1..hwsim6 -> 容器 wx1..wx6（由 g98-wifi-attach.sh 按 hwsimN 物理路径移动进各自 netns 并重命名为 wlan0）
set -euo pipefail

RADIOS=${G98_WIFI_RADIOS:-7}
AP_IF="wlan0"
AP_MAC=${G98_WIFI_AP_MAC:-b0:95:8e:41:7c:20}
AP_SSID=${G98_WIFI_SSID:-TP-LINK_5G_A8F2}
AP_PSK=${G98_WIFI_PSK:-g98wifi2026}
AP_IP="10.88.0.1"
AP_CIDR="10.88.0.1/24"
AP_SUBNET="10.88.0.0/24"
RUN_DIR="/run/g98-wifi"
mkdir -p "$RUN_DIR"

# 1) 确保 NetworkManager 不接管虚拟 wlan* 接口
if [ -d /etc/NetworkManager/conf.d ] && [ ! -f /etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf ]; then
  cat > /etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf <<'EOF'
[keyfile]
unmanaged-devices=interface-name:wlan*;interface-name:hwsim*
EOF
  systemctl reload NetworkManager 2>/dev/null || true
fi

# 2) 加载 mac80211_hwsim（至少 radios=7），顺手卸掉无用的 virt_wifi
rmmod virt_wifi 2>/dev/null || true
CUR_RADIOS=0
if [ -d /sys/devices/virtual/mac80211_hwsim ]; then
  CUR_RADIOS=$(ls -d /sys/devices/virtual/mac80211_hwsim/hwsim* 2>/dev/null | wc -l || echo 0)
fi
if [ "$CUR_RADIOS" -lt "$RADIOS" ]; then
  # 先停旧 hostapd/dnsmasq 再重载模块
  pkill -x hostapd 2>/dev/null || true
  pkill -f "dnsmasq.*g98-wifi" 2>/dev/null || true
  sleep 0.5
  rmmod mac80211_hwsim 2>/dev/null || true
  modprobe mac80211_hwsim radios="$RADIOS" channels=2
  sleep 0.5
fi

# 确认 hwsim0 的物理网口名（默认 wlan0）
HWSIM0_NET=$(ls /sys/devices/virtual/mac80211_hwsim/hwsim0/net 2>/dev/null | head -n1 || true)
[ -n "$HWSIM0_NET" ] || { echo "g98-wifi-ap: hwsim0 netdev missing" >&2; exit 1; }
if [ "$HWSIM0_NET" != "$AP_IF" ]; then
  ip link set "$HWSIM0_NET" down 2>/dev/null || true
  ip link set "$HWSIM0_NET" name "$AP_IF"
fi

# 3) 配置 AP 接口 MAC 与静态 IP
pkill -x hostapd 2>/dev/null || true
pkill -f "dnsmasq.*g98-wifi" 2>/dev/null || true
sleep 0.3

ip link set "$AP_IF" down 2>/dev/null || true
ip link set "$AP_IF" address "$AP_MAC"
ip addr flush dev "$AP_IF" 2>/dev/null || true
ip addr add "$AP_CIDR" dev "$AP_IF"
ip link set "$AP_IF" up

# 4) 生成 hostapd 配置（5GHz 802.11ac VHT80 ch149, WPA2-PSK CCMP）
cat > "$RUN_DIR/hostapd.conf" <<EOF
interface=$AP_IF
driver=nl80211
ssid=$AP_SSID
country_code=CN
ieee80211d=1
hw_mode=a
channel=149
wmm_enabled=1
ieee80211n=1
ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]
ieee80211ac=1
vht_oper_chwidth=1
vht_oper_centr_freq_seg0_idx=155
auth_algs=1
wpa=2
wpa_passphrase=$AP_PSK
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
ignore_broadcast_ssid=0
EOF

# 5) 生成 dnsmasq 配置（仅绑定 wlan0，下发国内公共 DNS 223.5.5.5, 119.29.29.29）
cat > "$RUN_DIR/dnsmasq.conf" <<EOF
interface=$AP_IF
bind-interfaces
port=0
dhcp-range=10.88.0.101,10.88.0.199,255.255.255.0,24h
dhcp-option=option:router,$AP_IP
dhcp-option=option:dns-server,223.5.5.5,119.29.29.29
dhcp-leasefile=$RUN_DIR/dnsmasq.leases
pid-file=$RUN_DIR/dnsmasq.pid
EOF

# 6) 开启内核转发与 NAT/FORWARD（幂等）
echo 1 > /proc/sys/net/ipv4/ip_forward
iptables -t nat -C POSTROUTING -s "$AP_SUBNET" ! -o "$AP_IF" -j MASQUERADE 2>/dev/null ||   iptables -t nat -A POSTROUTING -s "$AP_SUBNET" ! -o "$AP_IF" -j MASQUERADE
iptables -C FORWARD -i "$AP_IF" -j ACCEPT 2>/dev/null ||   iptables -I FORWARD 1 -i "$AP_IF" -j ACCEPT
iptables -C FORWARD -o "$AP_IF" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null ||   iptables -I FORWARD 1 -o "$AP_IF" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT

# 7) 启动 dnsmasq + hostapd（hostapd 驻前台由 systemd 守护）
/usr/sbin/dnsmasq --conf-file="$RUN_DIR/dnsmasq.conf"
exec /usr/sbin/hostapd -f "$RUN_DIR/hostapd.log" "$RUN_DIR/hostapd.conf"
