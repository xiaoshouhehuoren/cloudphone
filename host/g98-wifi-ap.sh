#!/bin/bash
# g98-wifi-ap.sh -- G98 宿主机虚拟 Wi-Fi AP + 邻居热点环境（mac80211_hwsim + hostapd + dnsmasq）
#
# 射频规划（13 个 hwsim 射频）：
#   hwsim0        -> 主 AP（宿主机 wlan0，5GHz ch149 VHT80，SSID=TP-LINK_5G_A8F2，10.88.0.1/24）
#   hwsim1..hwsim6-> 容器 wx1..wx6（由 g98-wifi-attach.sh 把 phy 移进各自 netns 并重命名 wlan0）
#   hwsim7..hwsim12 -> 邻居热点 wlan7..wlan12（只发 beacon、不跑 DHCP；容器扫描列表里可见）
#
# 为什么要有邻居热点：真实手机在家里/写字楼里一次扫描能扫到 5~20 个 AP（邻居的 CMCC/ChinaNet/
# 路由器 2.4G+5G 双频）。原来容器只能扫到 1 个 AP 且 RSSI 恒定 -17 dBm，是"假 Wi-Fi 环境"的
# 高权重画像特征（和 ethernet 同级）。邻居 AP 全部是 WPA2-PSK 加密（公网免费热点很少且显眼），
# 2.4G 与 5G 双频混合，信道覆盖 1/6/11 与 149/157/161。
#
# 重要约束（实测，见 docs/G98-WiFi邻居AP与RSSI方案.md）：
#   * 本机 mac80211_hwsim 只支持在 5GHz 的 149~161 段起 AP；ch36/44 会 "Unable to setup interface"。
#   * 5GHz 只有 ch149 能起 VHT80；ch157/161 用 20MHz（vht_oper_chwidth=0）。
#   * txpower 不能为负（iw 报 Operation not supported），所以 RSSI 下限是 -50 dBm。
#   * 容器侧 RSSI ≈ txpower(dBm) - 50，邻居一律落在 -38 ~ -50 dBm 的自然区间。
set -euo pipefail

RADIOS=${G98_WIFI_RADIOS:-13}
AP_IF="wlan0"
AP_MAC=${G98_WIFI_AP_MAC:-b0:95:8e:41:7c:20}
AP_SSID=${G98_WIFI_SSID:-TP-LINK_5G_A8F2}
AP_PSK=${G98_WIFI_PSK:-g98wifi2026}
AP_IP="10.88.0.1"
AP_CIDR="10.88.0.1/24"
AP_SUBNET="10.88.0.0/24"
AP_TX_DBM=${G98_WIFI_AP_TX_DBM:-12}          # txpower 12 dBm -> 容器侧 RSSI ≈ -38 dBm
NEIGHBOR_ENABLE=${G98_WIFI_NEIGHBORS:-1}
DRIFT_ENABLE=${G98_WIFI_DRIFT:-1}
RUN_DIR="/run/g98-wifi"
NEIGHBOR_TABLE="$RUN_DIR/neighbors.table"
mkdir -p "$RUN_DIR"

# 邻居热点表：iface|ssid|band|channel|目标RSSI|BSSID|加密
read -r -d '' NEIGHBORS <<'EOF' || true
wlan7|CMCC-5G-A21|a|157|-38|3c:cd:5d:21:a8:f2|wpa2
wlan8|ChinaNet-8F2c|g|6|-44|90:76:9f:8f:2c:11|wpa2
wlan9|Xiaomi_AX6000_5G|a|157|-43|8c:53:c3:60:12:9e|wpa2
wlan10|TP-LINK_2.4G_9C31|g|11|-46|b0:95:8e:9c:31:7a|wpa2
wlan11|HUAWEI-3A2F|g|1|-50|5c:02:14:a2:1f:6d|wpa2
wlan12|MERCURY_5G_2C|a|161|-41|c4:6e:1f:d2:2c:04|wpa2
EOF

# 1) 确保 NetworkManager 不接管虚拟 wlan* 接口
if [ -d /etc/NetworkManager/conf.d ] && [ ! -f /etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf ]; then
  cat > /etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf <<'EOF'
[keyfile]
unmanaged-devices=interface-name:wlan*;interface-name:hwsim*
EOF
  systemctl reload NetworkManager 2>/dev/null || true
fi

# 2) 加载 mac80211_hwsim（至少 radios=13），顺手卸掉无用的 virt_wifi
rmmod virt_wifi 2>/dev/null || true
CUR_RADIOS=0
if [ -d /sys/devices/virtual/mac80211_hwsim ]; then
  CUR_RADIOS=$(ls -d /sys/devices/virtual/mac80211_hwsim/hwsim* 2>/dev/null | wc -l || echo 0)
fi
if [ "$CUR_RADIOS" -lt "$RADIOS" ]; then
  # 先停旧 hostapd/dnsmasq 再重载模块
  pkill -x hostapd 2>/dev/null || true
  pkill -f "dnsmasq.*g98-wifi" 2>/dev/null || true
  pkill -f "g98-wifi-drift" 2>/dev/null || true
  sleep 0.5
  rmmod mac80211_hwsim 2>/dev/null || true
  modprobe mac80211_hwsim radios="$RADIOS" channels=2
  sleep 0.5
  # 重载模块会让已经搬进容器的 phy 全部消失：必须重跑 g98-wifi-attach.sh
  echo "g98-wifi-ap: WARNING reloaded mac80211_hwsim (radios=$RADIOS) -- run /root/g98-wifi-attach.sh wx1..wx5 to re-inject wlan0" >&2
fi

# 确认 hwsim0 的物理网口名（默认 wlan0）
HWSIM0_NET=$(ls /sys/devices/virtual/mac80211_hwsim/hwsim0/net 2>/dev/null | head -n1 || true)
[ -n "$HWSIM0_NET" ] || { echo "g98-wifi-ap: hwsim0 netdev missing" >&2; exit 1; }
if [ "$HWSIM0_NET" != "$AP_IF" ]; then
  ip link set "$HWSIM0_NET" down 2>/dev/null || true
  ip link set "$HWSIM0_NET" name "$AP_IF"
fi

# 3) 配置主 AP 接口 MAC 与静态 IP
pkill -x hostapd 2>/dev/null || true
pkill -f "hostapd.*nb_" 2>/dev/null || true
pkill -f "g98-wifi-drift" 2>/dev/null || true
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

# 4b) 邻居热点：写表 + 起 hostapd（只发 beacon，不跑 DHCP、不接管流量）
: > "$NEIGHBOR_TABLE"
if [ "$NEIGHBOR_ENABLE" = "1" ]; then
  while IFS='|' read -r N_IF N_SSID N_BAND N_CH N_RSSI N_BSSID N_SEC; do
    [ -n "${N_IF:-}" ] || continue
    if ! iw dev "$N_IF" info >/dev/null 2>&1; then
      echo "g98-wifi-ap: neighbor ${N_SSID} skipped (iface $N_IF missing, add radios)" >&2
      continue
    fi
    # 邻居一律 20MHz：ch149 的 VHT80 被主 AP 占用，其余信道起 VHT80 会
    # "Could not set channel for kernel driver"（hwsim 只允许一个 80MHz BSS）
    N_WIDTH=0
    ip link set "$N_IF" down 2>/dev/null || true
    iw dev "$N_IF" set type __ap 2>/dev/null || true
    ip link set "$N_IF" address "$N_BSSID" 2>/dev/null || true
    ip link set "$N_IF" up 2>/dev/null || true
    {
      echo "interface=$N_IF"
      echo "driver=nl80211"
      echo "ssid=$N_SSID"
      echo "country_code=CN"
      echo "ieee80211d=1"
      echo "hw_mode=$N_BAND"
      echo "channel=$N_CH"
      echo "ieee80211n=1"
      echo "auth_algs=1"
      echo "ignore_broadcast_ssid=0"
      if [ "$N_BAND" = "a" ]; then
        echo "ieee80211ac=1"
        echo "vht_oper_chwidth=$N_WIDTH"
        [ "$N_WIDTH" = "1" ] && echo "vht_oper_centr_freq_seg0_idx=155"
      fi
      if [ "$N_SEC" = "wpa2" ]; then
        echo "wpa=2"
        echo "wpa_key_mgmt=WPA-PSK"
        echo "rsn_pairwise=CCMP"
        echo "wpa_passphrase=g98-nb-$N_IF"
      fi
    } > "$RUN_DIR/nb_$N_IF.conf"
    if hostapd -B -P "$RUN_DIR/nb_$N_IF.pid" -f "$RUN_DIR/nb_$N_IF.log" "$RUN_DIR/nb_$N_IF.conf" 2>/dev/null; then
      # RSSI = txpower - 50（实测标定）
      N_TX=$(( N_RSSI + 50 ))
      [ "$N_TX" -lt 0 ] && N_TX=0
      iw dev "$N_IF" set txpower fixed $((N_TX*100)) 2>/dev/null || true
      echo "$N_IF|$N_SSID|$N_BAND|$N_CH|$N_RSSI|$N_BSSID|$N_SEC" >> "$NEIGHBOR_TABLE"
    else
      echo "g98-wifi-ap: neighbor ${N_SSID} on $N_IF failed to start (see $RUN_DIR/nb_$N_IF.log)" >&2
    fi
  done <<< "$NEIGHBORS"
  # 主 AP 的 txpower：决定 wx* 看到的已连接 RSSI
  iw dev "$AP_IF" set txpower fixed $((AP_TX_DBM*100)) 2>/dev/null || true
  # 信号微抖（否则扫描到的 RSSI 恒定，是假 AP 的强特征）
  if [ "$DRIFT_ENABLE" = "1" ] && [ -x /root/g98-wifi-drift.sh ]; then
    setsid nohup /root/g98-wifi-drift.sh >/dev/null 2>&1 &
  fi
fi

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
