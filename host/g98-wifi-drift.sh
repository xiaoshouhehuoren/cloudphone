#!/bin/bash
# g98-wifi-drift.sh -- 让每台机器看到的 RSSI 稳定落在自己的基线附近，并随时间小幅漂移
#
# 为什么需要：hwsim 的 RSSI 不是「设定值」，而是算出来的：
#     容器看到的 RSSI ≈ rx_rssi(AP 的 phy) + txpower(该 BSS 的 vif)
# 而 txpower 由 mac80211 的速率自适应动态调整（实测会在 0/7/8/12 之间跳），
# 所以只写一次 rx_rssi 是**追不上**的 —— 这正是「设了 -57 结果容器看到 -50」的原因。
#
# 本脚本每 10s 重新读一次实际 txpower，反解出 rx_rssi 再写回去，让观测值收敛到目标 ±1dB；
# 慢档（40~90s）再给目标叠一个 ±1~2dB 的抖动，模拟人走动/门开关导致的自然波动。
#
# 抖动必须打在 rx_rssi 上而不是 txpower 上：iw set txpower fixed 会被 wpa_supplicant 几秒内覆盖。
set -u
RUN_DIR=${RUN_DIR:-/run/g98-wifi}
HOMES="$RUN_DIR/homes.table"
TABLE="$RUN_DIR/neighbors.table"

jitter() { echo $(( (RANDOM % (2*$1+1)) - $1 )); }

# 写 AP 侧 rx_rssi：debugfs 按 %lld 解析，内核用 (int)val 并拒收 >=0 或 <-100，
# 所以负数必须让 bash 转成 u64 补码十进制（printf %u 即可）。用 $(( x + 2^64 )) 会溢出回绕。
set_rx() { # $1=phy名 $2=dBm
  local v=$2
  [ "$v" -gt -1 ] && v=-1
  [ "$v" -lt -100 ] && v=-100
  printf '%u\n' "$v" > "/sys/kernel/debug/ieee80211/$1/hwsim/rx_rssi" 2>/dev/null || true
}

txpower_of() { # $1=ifname -> 整数 dBm
  local t
  # </dev/null 必须加：调用方在 while read 循环里，iw 会把剩余行从 stdin 读走
  t=$(iw dev "$1" info 2>/dev/null </dev/null | awk '/txpower/{print $2}')
  [ -n "${t:-}" ] || { echo 0; return; }
  printf '%.0f' "$t"
}

TICK=0
JIT_EVERY=$(( 40 + RANDOM % 50 ))
LAST_JIT=0

while :; do
  NOW=$(date +%s)
  if [ $((NOW - LAST_JIT)) -ge "$JIT_EVERY" ]; then
    LAST_JIT=$NOW
    JIT_EVERY=$(( 40 + RANDOM % 50 ))
    TICK=$(( RANDOM % 3 - 1 ))
  fi

  if [ -s "$HOMES" ]; then
    while IFS='|' read -r C IF PHYIDX GROUP SSID PSK BSSID BAND CH RSSI TXP RX; do
      [ -n "${IF:-}" ] || continue
      [ -n "${RSSI:-}" ] || continue
      # 家宽 AP 只用慢档 tick（±1），够真实又不至于让连接态 RSSI 偏离 prop 声明值
      set_rx "$PHYIDX" $(( RSSI + TICK - $(txpower_of "$IF") ))
    done < "$HOMES"
  fi

  if [ -s "$TABLE" ]; then
    while IFS='|' read -r IF SSID BAND CH RSSI BSSID SEC GROUP; do
      [ -n "${IF:-}" ] || continue
      [ -n "${RSSI:-}" ] || continue
      PHY=$(basename "$(readlink -f "/sys/class/net/$IF/phy80211" 2>/dev/null </dev/null)" 2>/dev/null)
      [ -n "${PHY:-}" ] || continue
      # 邻居 AP 抖得大一点（±2），扫出来的列表才不会像被钉死
      J=$(( TICK + $(jitter 2) ))
      set_rx "$PHY" $(( RSSI + J - $(txpower_of "$IF") ))
    done < "$TABLE"
  fi
  sleep 10
done
