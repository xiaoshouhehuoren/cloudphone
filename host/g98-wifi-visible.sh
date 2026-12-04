#!/bin/bash
# g98-wifi-visible.sh -- 按机器裁剪"能扫到哪些 AP"（hwsim group 位掩码）
#
# 原理：mac80211_hwsim 在收包时检查 `if (!(data->group & data2->group)) continue;`
# （drivers/net/wireless/virtual/mac80211_hwsim.c:1832，data 是发送方 phy，data2 是接收方），
# 所以只要给每个 AP 的 phy 分配一个独立比特位、再给每台容器的 phy 一个"位集合"，
# 就能精确控制它扫到哪几个 AP。
#
# 位分配（与 g98-wifi-ap.sh 的表保持一致）：
#   bit1(2)   邻居1 CMCC-5G-A21        bit2(4)   邻居2 ChinaNet-8F2c
#   bit3(8)   邻居3 Xiaomi_AX6000_5G   bit4(16)  邻居4 TP-LINK_2.4G_9C31
#   bit5(32)  邻居5 HUAWEI-3A2F        bit6(64)  邻居6 MERCURY_5G_2C
#   bit7(128) wx1 家宽 AP              ... bit11(2048) wx5 家宽 AP
#
# 容器侧 group = 自己家宽那一位 | g98-wifi.prop 里 neighbors= 列的邻居位。
# 于是每台机器扫到的 SSID 集合都不一样，且各自都能连上自己的家宽 AP。
set -u
RUN_DIR=/run/g98-wifi
HOMES="$RUN_DIR/homes.table"
SERVE_ROOT=${G98_SERVE_ROOT:-/srv/vmdata}
[ -s "$HOMES" ] || { echo "g98-wifi-visible: no $HOMES" >&2; exit 1; }

ONLY=${1:-}
while IFS='|' read -r C IF PHYIDX GROUP SSID PSK BSSID BAND CH RSSI TXP RX; do
  [ -n "${C:-}" ] || continue
  [ -n "$ONLY" ] && [ "$ONLY" != "$C" ] && continue
  PROP="$SERVE_ROOT/$C/local/tmp/g98-wifi.prop"
  NB=""
  [ -s "$PROP" ] && NB=$(sed -n 's/^neighbors=//p' "$PROP" | head -n1)
  NB=${NB:-2}
  MASK=$(( GROUP ))
  IFS=',' read -ra BITS <<< "$NB"
  for b in "${BITS[@]}"; do
    [ -n "$b" ] && MASK=$(( MASK | b ))
  done
  # 注意 </dev/null：nsenter/docker 会继承 while 的 stdin 把 homes.table 剩下的行吃掉，
  # 症状是所有机器都打印成最后一行（C 不再变化）——踩过一次，别再省这个重定向。
  CPHY=$(nsenter -t "$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null)" -n \
         iw dev wlan0 info 2>/dev/null </dev/null | awk '/^[ \t]*wiphy/ {print $2; exit}')
  if [ -z "${CPHY:-}" ]; then
    echo "g98-wifi-visible: $C has no wlan0 yet (attach first), mask=$MASK pending" >&2
    continue
  fi
  echo "$MASK" > "/sys/kernel/debug/ieee80211/phy$CPHY/hwsim/group" 2>/dev/null || true
  echo "g98-wifi-visible: $C wiphy=$CPHY mask=$MASK (home=$GROUP neighbors=$NB)"
done < "$HOMES"