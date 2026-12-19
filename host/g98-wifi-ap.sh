#!/bin/bash
# g98-wifi-ap.sh -- G98 宿主机虚拟 Wi-Fi 环境（每台容器一台"自家路由器" + 邻居热点）
#
# 射频规划（radios=18）：
#   hwsim0          -> 备用网口 wlan0（不承载 BSS）
#   hwsim1..hwsim6  -> 容器 wx1..wx6（g98-wifi-attach.sh 把 phy 搬进各自 netns）
#   hwsim7..hwsim12 -> 邻居热点 wlan7..wlan12（只发 beacon，无 DHCP）
#   hwsim13..hwsim17-> 家宽 AP 池：每台容器独占一颗 phy 作为"自己家的路由器"
#
# 为什么每台容器要独占一个 AP：
#   原来五台容器连同一个 TP-LINK_5G_A8F2、RSSI 全是 -39，等于告诉对端"五个账号
#   在同一间屋子、连同一台路由器"。真实多机场景里每台手机连的是各自家里的路由器，
#   SSID / BSSID / 频段 / 信道 / 信号强度 / 邻居集合都不同。
#   每台的 Wi-Fi 人格由 /srv/vmdata/<wx>/local/tmp/g98-wifi.prop 决定（见
#   g98-wifi-identity.sh），本脚本只负责按它建 BSS 并按位掩码做可见性隔离。
#
# 关键技术事实（都实测过，改之前先读）：
#   * hwsim 的 RSSI 由 **AP 侧** phy 计算：容器看到的 dBm ≈ rx_rssi(AP phy)
#     + txpower(该 BSS 的 vif)。rx_rssi 默认 -50，可写 debugfs，但必须是 u64
#     补码十进制（写 "-42" 会 EINVAL）：echo 18446744073709551574 > .../hwsim/rx_rssi
#   * 一颗 phy 最多 4 个 AP vif（第 5 个 "nl80211 driver initialization failed"），
#     且同 phy 上的 BSS 必须同信道 —— 所以家宽 AP 一容器一颗 phy，最省事也最可控。
#   * 可见性用 hwsim 的 group 位掩码：两颗 phy 必须 group AND 非 0 才能互相收到。
#     AP 侧 group 各占一位，容器侧 group 由 g98-wifi-visible.sh 写成
#     "自己的家宽位 | 随机挑的邻居位"，于是每台机器扫到的 AP 集合都不同。
#   * 5GHz 只有 ch149 能起 VHT80；ch157/161 用 20MHz；2.4G 用 hw_mode=g。
set -euo pipefail

RADIOS=${G98_WIFI_RADIOS:-18}
RUN_DIR=/run/g98-wifi
BR=br0
BR_IP=10.88.0.1
BR_CIDR=10.88.0.1/24
BR_SUBNET=10.88.0.0/24
NEIGHBOR_ENABLE=${G98_WIFI_NEIGHBORS:-1}
DRIFT_ENABLE=${G98_WIFI_DRIFT:-1}
HOME_ENABLE=${G98_WIFI_HOME_AP:-1}
SERVE_ROOT=${G98_SERVE_ROOT:-/srv/vmdata}
NEIGHBOR_TABLE="$RUN_DIR/neighbors.table"
HOME_TABLE="$RUN_DIR/homes.table"
NEIGHBOR_EXTRAS_TABLE="$RUN_DIR/neighbor-extras.table"
NEIGHBOR_EXTRAS_PENDING="$RUN_DIR/neighbor-extras.pending"
mkdir -p "$RUN_DIR"

# 邻居热点：iface|ssid|band|channel|目标RSSI|BSSID|加密|group位
read -r -d '' NEIGHBORS <<'EOF' || true
wlan7|CMCC-5G-A21|a|157|-38|3c:cd:5d:21:a8:f2|wpa2|2
wlan8|ChinaNet-8F2c|g|6|-44|90:76:9f:8f:2c:11|wpa2|4
wlan9|Xiaomi_AX6000_5G|a|157|-43|8c:53:c3:60:12:9e|wpa2|8
wlan10|TP-LINK_2.4G_9C31|g|11|-46|b0:95:8e:9c:31:7a|wpa2|16
wlan11|HUAWEI-3A2F|g|1|-50|5c:02:14:a2:1f:6d|wpa2|32
wlan12|MERCURY_5G_2C|a|161|-41|c4:6e:1f:d2:2c:04|wpa2|64
EOF

# 邻居附加热点：父射频|附加接口|SSID|band|channel|加密|txpower(dBm)|BSSID尾字节偏移
# 一颗邻居 phy 上除主锚点外再挂两路（共 3 路，低于 hwsim 的 4 vif 上限）。
# 同 phy 的 BSS 必须同信道，附加项的 band/channel 必须与父锚点一致。
# 主锚点继续由 NEIGHBORS / neighbors.table 管理；附加项不写入该表，避免 drift 误改其功率。
# BSSID 由父锚点的最后一个字节加偏移派生，不新增硬编码地址。
read -r -d '' NEIGHBOR_EXTRAS <<'EOF' || true
wlan7|g98h7a|一屋两人三餐四季|a|157|wpa2|8|1
wlan7|g98h7b|CMCC-5G-7B2D|a|157|wpa2|10|2
wlan8|g98h8a|小橘子的窝|g|6|wpa2|4|1
wlan8|g98h8b|ChinaNet-3C7A|g|6|wpa2|8|2
wlan9|g98h9a|Xiaomi_AX6000_0E7A|a|157|wpa2|5|1
wlan9|g98h9b|404_NOT_FOUND|a|157|wpa2|9|2
wlan10|g98h10a|TP-LINK_2.4G_5A7E|g|11|wpa2|2|1
wlan10|g98h10b|不要连我WiFi|g|11|wpa2|6|2
wlan11|g98h11a|HUAWEI-7C1A|g|1|wpa2|4|1
wlan11|g98h11b|今晚吃火锅|g|1|wpa2|2|2
wlan12|g98h12a|MERCURY_5G_6D90|a|161|wpa2|6|1
wlan12|g98h12b|咖啡续命中|a|161|wpa2|12|2
EOF

# 家宽 AP 池：hwsim序号|容器编号|group位（每台独占一颗 phy，信道/SSID/PSK/RSSI 全来自 prop）
read -r -d '' HOMES <<'EOF' || true
hwsim13|1|128
hwsim14|2|256
hwsim15|3|512
hwsim16|4|1024
hwsim17|5|2048
EOF

# 1) NetworkManager 不要接管虚拟无线口
if [ -d /etc/NetworkManager/conf.d ] && [ ! -f /etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf ]; then
  cat > /etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf <<'EOF'
[keyfile]
unmanaged-devices=interface-name:wlan*;interface-name:hwsim*;interface-name:g98h*
EOF
  systemctl reload NetworkManager 2>/dev/null || true
fi

# 2) 清场 + 补齐射频
pkill -x hostapd 2>/dev/null || true
pkill -f "g98-wifi-drift" 2>/dev/null || true
pkill -f "dnsmasq.*g98-wifi" 2>/dev/null || true
rmmod virt_wifi 2>/dev/null || true
sleep 0.5
  # hostapd 退出不会删除附加 BSS 的 vif；上轮残留会让本轮 interface add 报 File exists。
  while IFS='|' read -r X_PARENT X_IF X_SSID X_BAND X_CH X_SEC X_TX X_OFF; do
    [ -n "${X_IF:-}" ] || continue
    iw dev "$X_IF" del 2>/dev/null || true
  done <<< "$NEIGHBOR_EXTRAS"
# hwsim devices no longer live at a fixed /sys/devices/virtual path on this kernel.
# debugfs exposes every hwsim phy even when its netdev is in another network namespace.
# 开机冷启动时 mac80211_hwsim 可能尚未加载，glob 无匹配会让 ls 返回 2；
# 在 set -o pipefail 下这曾让整个脚本直接退出（status=2），根本走不到下面的 modprobe。
# 没有 wlan phys 时按 0 处理，让下面的分支负责加载 hwsim。
CUR_RADIOS=$(ls -d /sys/kernel/debug/ieee80211/*/hwsim 2>/dev/null | wc -l || true)
if [ "$CUR_RADIOS" -ne "$RADIOS" ]; then
  rmmod mac80211_hwsim 2>/dev/null || true
  modprobe mac80211_hwsim radios="$RADIOS" channels=2
  sleep 0.8
  echo "g98-wifi-ap: mac80211_hwsim reloaded (radios=$RADIOS); containers need /root/g98-wifi-rebuild.sh" >&2
fi

# 3) 桥 br0
ip link show "$BR" >/dev/null 2>&1 || ip link add name "$BR" type bridge
ip addr flush dev "$BR" 2>/dev/null || true
ip addr add "$BR_CIDR" dev "$BR"
ip link set "$BR" up

# 辅助：把"目标 RSSI"换成要写进 AP phy 的 rx_rssi
#
# 关系式：容器看到的 RSSI ≈ rx_rssi(AP 的 phy) + txpower(该 BSS 的 vif)
# 所以我们固定 txpower、反解 rx_rssi，就能让这台容器连上时看到指定的 RSSI。
#
# 写入格式：debugfs 属性按 %lld 解析，内核 `hwsim_fops_rx_rssi_write` 用 (int)val 取值并拒收
# >=0 或 <-100 的输入，所以直接 echo -67 反而可能被判非法；用 printf '%u\n' 让 bash 把
# 负数转成 u64 十进制补码最稳（实测 printf '%u\n' -67 写入后读回 -67）。
# 注意不要写 $(( want + 18446744073709551616 )) —— bash 的算术是 intmax_t，2^64 会溢出回绕，
# 结果写进去的是 0 或负数，rx_rssi 保持旧值（这是之前"设了 RSSI 但五台还是 -50"的真正原因）。
set_rssi() { # $1=phy名 $2=目标dBm $3=BSS txpower
  local want=$(( $2 - $3 ))
  [ "$want" -gt -1 ] && want=-1
  [ "$want" -lt -100 ] && want=-100
  printf '%u\n' "$want" > "/sys/kernel/debug/ieee80211/$1/hwsim/rx_rssi" 2>/dev/null || true
}

bump_mac() { # $1=父 BSSID $2=尾字节偏移（同 phy 的多路 BSS 用相邻地址）
  local prefix=${1%:*} last=${1##*:}
  printf '%s:%02x\n' "$prefix" $(( (16#$last + $2) & 255 ))
}

# 4) 家宽 AP：一台容器一颗 phy 一路 BSS
: > "$HOME_TABLE"
if [ "$HOME_ENABLE" = "1" ]; then
  while IFS='|' read -r H_PHY H_N H_GROUP; do
    [ -n "${H_PHY:-}" ] || continue
    C="wx$H_N"
    PROP="$SERVE_ROOT/$C/local/tmp/g98-wifi.prop"
    if [ ! -s "$PROP" ] && [ -x /root/g98-wifi-identity.sh ]; then
      /root/g98-wifi-identity.sh "$C" >/dev/null 2>&1 || true
    fi
    [ -s "$PROP" ] || { echo "g98-wifi-ap: $C has no wifi identity, skip" >&2; continue; }
    f() { sed -n "s/^$1=//p" "$PROP" | head -n1; }
    S_SSID=$(f ssid); S_PSK=$(f psk); S_BSSID=$(f bssid)
    S_BAND=$(f band); S_CH=$(f channel); S_WID=$(f width)
    S_TXP=$(f txpower); S_RSSI=$(f rssi)
    S_TXP=${S_TXP:-12}; S_RSSI=${S_RSSI:--42}
    H_NUM=$(printf '%s
' "$H_PHY" | sed 's/^hwsim//')
    HP=$(
      for f in /sys/class/net/*; do
        [ -e "$f/phy80211" ] || continue
        # Kernel phy IDs keep increasing across module reloads: hwsim13 may be phy31.
        # Match the stable hwsim device name, independent of its sysfs parent path.
        dev=$(basename "$(readlink -f "$f/device")")
        [ "$dev" = "hwsim$H_NUM" ] || [ "$dev" = "mtk_wifi$H_NUM" ] || continue
        basename "$f"
        break
      done
    )
    [ -n "$HP" ] || { echo "g98-wifi-ap: $H_PHY missing, need radios>=$RADIOS" >&2; continue; }
    PHYIDX=$(basename "$(readlink -f "/sys/class/net/$HP/phy80211")")
    echo "$H_GROUP" > "/sys/kernel/debug/ieee80211/$PHYIDX/hwsim/group" 2>/dev/null || true
    IF="g98h$H_N"
    ip link set "$HP" down 2>/dev/null || true
    iw dev "$HP" set type __ap 2>/dev/null || true
    [ "$HP" = "$IF" ] || ip link set "$HP" name "$IF" 2>/dev/null || true
    ip link set "$IF" address "$S_BSSID" 2>/dev/null || true
    {
      echo "interface=$IF"
      echo "driver=nl80211"
      echo "bridge=$BR"
      echo "ssid=$S_SSID"
      echo "country_code=CN"
      echo "ieee80211d=1"
      echo "hw_mode=$S_BAND"
      echo "channel=$S_CH"
      echo "wmm_enabled=1"
      echo "ieee80211n=1"
      # 5GHz 要给 ht_capab，否则 hostapd 起 VHT80 时会报
      # "80/80+80 MHz: no second channel offset / Could not set channel for kernel driver"
      [ "$S_BAND" = "a" ] && echo "ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]"
      if [ "$S_BAND" = "a" ] && [ "${S_WID:-0}" = "1" ]; then
        echo "ieee80211ac=1"
        echo "vht_oper_chwidth=1"
        echo "vht_oper_centr_freq_seg0_idx=$((S_CH + 6))"
      fi
      echo "auth_algs=1"
      echo "ignore_broadcast_ssid=0"
      echo "wpa=2"
      echo "wpa_key_mgmt=WPA-PSK"
      echo "rsn_pairwise=CCMP"
      echo "wpa_passphrase=$S_PSK"
    } > "$RUN_DIR/home_$IF.conf"
    ip link set "$IF" up 2>/dev/null || true
    if hostapd -B -P "$RUN_DIR/home_$IF.pid" -f "$RUN_DIR/home_$IF.log" "$RUN_DIR/home_$IF.conf" 2>/dev/null; then
      iw dev "$IF" set txpower fixed $((S_TXP * 100)) 2>/dev/null || true
      set_rssi "$PHYIDX" "$S_RSSI" "$S_TXP"
      # 第 12 列 rx 是写进 AP 侧 phy 的 rx_rssi，drift 脚本要用它反算 txpower，别删
      echo "$C|$IF|$PHYIDX|$H_GROUP|$S_SSID|$S_PSK|$S_BSSID|$S_BAND|$S_CH|$S_RSSI|$S_TXP|$((S_RSSI - S_TXP))" >> "$HOME_TABLE"
      echo "g98-wifi-ap: home AP $C ssid=$S_SSID ch=$S_CH rssi=$S_RSSI"
    else
      echo "g98-wifi-ap: home AP for $C failed (see $RUN_DIR/home_$IF.log)" >&2
    fi
  done <<< "$HOMES"
fi

# 5) 邻居热点
: > "$NEIGHBOR_TABLE"
if [ "$NEIGHBOR_ENABLE" = "1" ]; then
  while IFS='|' read -r N_IF N_SSID N_BAND N_CH N_RSSI N_BSSID N_SEC N_GROUP; do
    [ -n "${N_IF:-}" ] || continue
    iw dev "$N_IF" info >/dev/null 2>&1 || { echo "g98-wifi-ap: neighbor $N_SSID skipped (no $N_IF)" >&2; continue; }
    N_PHY=$(basename "$(readlink -f "/sys/class/net/$N_IF/phy80211")")
    [ -n "$N_GROUP" ] && echo "$N_GROUP" > "/sys/kernel/debug/ieee80211/$N_PHY/hwsim/group" 2>/dev/null || true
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
      echo "wmm_enabled=1"
      echo "ieee80211n=1"
      echo "auth_algs=1"
      echo "ignore_broadcast_ssid=0"
      if [ "$N_BAND" = "a" ]; then echo "ieee80211ac=1"; echo "vht_oper_chwidth=0"; fi
      if [ "$N_SEC" = "wpa2" ]; then
        echo "wpa=2"; echo "wpa_key_mgmt=WPA-PSK"; echo "rsn_pairwise=CCMP"; echo "wpa_passphrase=g98-nb-$N_IF"
      fi
    } > "$RUN_DIR/nb_$N_IF.conf"
    if hostapd -B -P "$RUN_DIR/nb_$N_IF.pid" -f "$RUN_DIR/nb_$N_IF.log" "$RUN_DIR/nb_$N_IF.conf" 2>/dev/null; then
      N_TX=$(( N_RSSI + 50 )); [ "$N_TX" -lt 0 ] && N_TX=0
      iw dev "$N_IF" set txpower fixed $((N_TX*100)) 2>/dev/null || true
      echo "$N_IF|$N_SSID|$N_BAND|$N_CH|$N_RSSI|$N_BSSID|$N_SEC|$N_GROUP" >> "$NEIGHBOR_TABLE"
    else
      echo "g98-wifi-ap: neighbor $N_SSID on $N_IF failed" >&2
    fi
  done <<< "$NEIGHBORS"
fi

# 5b) 邻居附加 BSS：只扩充扫描观感，主锚点/可见性掩码/漂移逻辑保持不变
: > "$NEIGHBOR_EXTRAS_TABLE"
: > "$NEIGHBOR_EXTRAS_PENDING"
if [ "$NEIGHBOR_ENABLE" = "1" ]; then
  # 先把一颗 phy 上的附加 vif 全部建好并保持 down，再逐个拉起 hostapd。
  # 若边建边启，前一个 hostapd 已占用该 phy；再创建下一路 vif 会把前一路
  # 打回 managed，表现为日志“接口仍在但没广播”，扫描列表里就看不到它。
  while IFS='|' read -r X_PARENT X_IF X_SSID X_BAND X_CH X_SEC X_TX X_OFF; do
    [ -n "${X_IF:-}" ] || continue
    iw dev "$X_PARENT" info >/dev/null 2>&1 || { echo "g98-wifi-ap: extra neighbor $X_SSID skipped (no $X_PARENT)" >&2; continue; }
    X_PADR=$(iw dev "$X_PARENT" info 2>/dev/null | awk '/^[ \t]*addr / {print $2; exit}')
    [ -n "$X_PADR" ] || { echo "g98-wifi-ap: extra neighbor $X_SSID skipped (no parent addr)" >&2; continue; }
    X_BSSID=$(bump_mac "$X_PADR" "$X_OFF")
    iw dev "$X_IF" del 2>/dev/null || true
    if ! iw dev "$X_PARENT" interface add "$X_IF" type managed; then
      echo "g98-wifi-ap: failed to add extra vif $X_IF on $X_PARENT" >&2
      continue
    fi
    ip link set "$X_IF" down 2>/dev/null || true
    iw dev "$X_IF" set type __ap 2>/dev/null || true
    ip link set "$X_IF" address "$X_BSSID" 2>/dev/null || true
    {
      echo "interface=$X_IF"
      echo "driver=nl80211"
      echo "ssid=$X_SSID"
      echo "country_code=CN"
      echo "ieee80211d=1"
      echo "hw_mode=$X_BAND"
      echo "channel=$X_CH"
      echo "wmm_enabled=1"
      echo "ieee80211n=1"
      echo "auth_algs=1"
      echo "ignore_broadcast_ssid=0"
      if [ "$X_BAND" = "a" ]; then echo "ieee80211ac=1"; echo "vht_oper_chwidth=0"; fi
      if [ "$X_SEC" = "wpa2" ]; then
        echo "wpa=2"; echo "wpa_key_mgmt=WPA-PSK"; echo "rsn_pairwise=CCMP"; echo "wpa_passphrase=g98-nb-$X_IF"
      fi
    } > "$RUN_DIR/nb_$X_IF.conf"
    echo "$X_IF|$X_PARENT|$X_SSID|$X_BAND|$X_CH|$X_SEC|$X_TX|$X_BSSID" >> "$NEIGHBOR_EXTRAS_PENDING"
  done <<< "$NEIGHBOR_EXTRAS"

  while IFS='|' read -r X_IF X_PARENT X_SSID X_BAND X_CH X_SEC X_TX X_BSSID; do
    [ -n "${X_IF:-}" ] || continue
    ip link set "$X_IF" up 2>/dev/null || true
    if hostapd -B -P "$RUN_DIR/nb_$X_IF.pid" -f "$RUN_DIR/nb_$X_IF.log" "$RUN_DIR/nb_$X_IF.conf" 2>/dev/null; then
      iw dev "$X_IF" set txpower fixed $((X_TX * 100)) 2>/dev/null || true
      echo "$X_IF|$X_PARENT|$X_SSID|$X_BAND|$X_CH|$X_SEC|$X_TX|$X_BSSID" >> "$NEIGHBOR_EXTRAS_TABLE"
    else
      echo "g98-wifi-ap: extra neighbor $X_SSID on $X_IF failed (see $RUN_DIR/nb_$X_IF.log)" >&2
    fi
    sleep 0.5
  done < "$NEIGHBOR_EXTRAS_PENDING"
fi

# 6) 按机器裁剪可见集合
if [ -x /root/g98-wifi-visible.sh ]; then /root/g98-wifi-visible.sh || true; fi

# 7) dnsmasq（br0）
cat > "$RUN_DIR/dnsmasq.conf" <<EOF
interface=$BR
bind-interfaces
port=0
dhcp-range=10.88.0.101,10.88.0.199,255.255.255.0,24h
dhcp-option=option:router,$BR_IP
dhcp-option=option:dns-server,223.5.5.5,119.29.29.29
dhcp-leasefile=$RUN_DIR/dnsmasq.leases
pid-file=$RUN_DIR/dnsmasq.pid
log-facility=$RUN_DIR/dnsmasq.log
EOF
/usr/sbin/dnsmasq --conf-file="$RUN_DIR/dnsmasq.conf"

# 8) 转发 + NAT
echo 1 > /proc/sys/net/ipv4/ip_forward
iptables -t nat -C POSTROUTING -s "$BR_SUBNET" ! -d "$BR_SUBNET" -j MASQUERADE 2>/dev/null || \
  iptables -t nat -A POSTROUTING -s "$BR_SUBNET" ! -d "$BR_SUBNET" -j MASQUERADE
iptables -C FORWARD -i "$BR" -j ACCEPT 2>/dev/null || iptables -I FORWARD 1 -i "$BR" -j ACCEPT
iptables -C FORWARD -o "$BR" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null || \
  iptables -I FORWARD 1 -o "$BR" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
while iptables -t nat -D POSTROUTING -s "$BR_SUBNET" ! -o wlan0 -j MASQUERADE 2>/dev/null; do :; done

# 9) 信号微抖
if [ "$DRIFT_ENABLE" = "1" ] && [ -x /root/g98-wifi-drift.sh ]; then
  setsid nohup /root/g98-wifi-drift.sh >/dev/null 2>&1 &
fi

# 10) systemd 需要前台进程
touch "$RUN_DIR/dnsmasq.log"
exec tail -F "$RUN_DIR/dnsmasq.log"
