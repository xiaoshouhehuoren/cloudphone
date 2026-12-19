#!/bin/bash
# g98-wifi-home.sh <wxN> -- 只重建某一台容器的"自家路由器"BSS（不碰邻居、不碰别的机器）
#
# 为什么需要单独一个脚本：g98-wifi-ap.sh 是"全量重建"（pkill 所有 hostapd + 重载 hwsim），
# 换一个人格就全量重建会把另外四台的 Wi-Fi 一起踢掉。persona apply 只改一台的
# SSID/PSK/BSSID/信道/RSSI，所以这里只重启那一台的 BSS。
#
# 用法：g98-wifi-home.sh wx3
# 退出码：0 = 已按 prop 重建；1 = 参数/环境错误；2 = hostapd 起不来
set -u
C=${1:?usage: g98-wifi-home.sh <wxN>}
N=${C#wx}
case "$N" in [1-9]) ;; *) echo "g98-wifi-home: bad container $C" >&2; exit 1 ;; esac

RUN_DIR=/run/g98-wifi
BR=br0
SERVE_ROOT=${PERSONA_SERVE_ROOT:-/srv/vmdata}
PROP="$SERVE_ROOT/$C/local/tmp/g98-wifi.prop"
TABLE="$RUN_DIR/homes.table"

[ -s "$PROP" ] || { echo "g98-wifi-home: $C has no wifi prop ($PROP)" >&2; exit 1; }

f() { sed -n "s/^$1=//p" "$PROP" | head -n1; }
S_SSID=$(f ssid); S_PSK=$(f psk); S_BSSID=$(f bssid)
S_BAND=$(f band); S_CH=$(f channel); S_WID=$(f width)
S_TXP=$(f txpower); S_RSSI=$(f rssi)
[ -n "${S_SSID:-}" ] || { echo "g98-wifi-home: prop has no ssid" >&2; exit 1; }
S_TXP=${S_TXP:-12}; S_RSSI=${S_RSSI:--42}; S_WID=${S_WID:-0}
S_BAND=${S_BAND:-a}; S_CH=${S_CH:-149}

# group 位：从 homes.table 取（第一列是容器名），取不到就按 hwsim 池顺序推断
H_GROUP=$(awk -F'|' -v c="$C" '$1==c {print $4; exit}' "$TABLE" 2>/dev/null)
if [ -z "${H_GROUP:-}" ]; then
  # wifi_world 的 60 位布局：位 55..59 是五台自己的家宽 phy。
  H_GROUP=$(( 1 << (54 + N) ))
fi

IF=g98h$N
[ -e "/sys/class/net/$IF" ] || { echo "g98-wifi-home: $IF missing (run g98-wifi-ap.sh first)" >&2; exit 1; }
PHYIDX=$(basename "$(readlink -f "/sys/class/net/$IF/phy80211")")

# 只按 pidfile 停这一台的 hostapd，绝不 pkill 全局
if [ -f "$RUN_DIR/home_$IF.pid" ]; then
  kill "$(cat "$RUN_DIR/home_$IF.pid")" 2>/dev/null || true
  sleep 0.4
fi

echo "$H_GROUP" > "/sys/kernel/debug/ieee80211/$PHYIDX/hwsim/group" 2>/dev/null || true
ip link set "$IF" down 2>/dev/null || true
iw dev "$IF" set type __ap 2>/dev/null || true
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
  # 5GHz VHT80 必须给 ht_capab，否则 hostapd 报 "no second channel offset" 起不来
  [ "$S_BAND" = "a" ] && echo "ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]"
  if [ "$S_BAND" = "a" ] && [ "$S_WID" = "1" ]; then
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
if ! hostapd -B -P "$RUN_DIR/home_$IF.pid" -f "$RUN_DIR/home_$IF.log" "$RUN_DIR/home_$IF.conf" 2>/dev/null; then
  echo "g98-wifi-home: hostapd failed for $C (see $RUN_DIR/home_$IF.log)" >&2
  exit 2
fi
iw dev "$IF" set txpower fixed $((S_TXP * 100)) 2>/dev/null || true

# RSSI 反解：容器看到的 dBm ≈ rx_rssi(AP phy) + txpower(vif)。
# 写入必须是 u64 补码十进制（printf '%u'），直接 echo 负数会被内核判非法。
WANT=$(( S_RSSI - S_TXP ))
[ "$WANT" -gt -1 ] && WANT=-1
[ "$WANT" -lt -100 ] && WANT=-100
printf '%u\n' "$WANT" > "/sys/kernel/debug/ieee80211/$PHYIDX/hwsim/rx_rssi" 2>/dev/null || true

# 更新 homes.table 对应行：drift 脚本靠第 12 列做自校准
if [ -s "$TABLE" ]; then
  TMP=$(mktemp)
  awk -F'|' -v OFS='|' -v c="$C" -v ssid="$S_SSID" -v psk="$S_PSK" \
      -v bssid="$S_BSSID" -v band="$S_BAND" -v ch="$S_CH" -v rssi="$S_RSSI" \
      -v txp="$S_TXP" -v rx="$WANT" '
    $1==c { $5=ssid; $6=psk; $7=bssid; $8=band; $9=ch; $10=rssi; $11=txp; $12=rx }
    { print }' "$TABLE" > "$TMP" && cat "$TMP" > "$TABLE"
  rm -f "$TMP"
fi

echo "g98-wifi-home: $C ssid=$S_SSID ch=$S_CH rssi=$S_RSSI txp=$S_TXP phy=$PHYIDX"
exit 0
