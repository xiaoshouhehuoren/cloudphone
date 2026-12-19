#!/bin/bash
# g98-wifi-drift.sh -- 刷新每台手机的邻居可见集合，并让 RSSI 随距离缓慢变化
#
# 为什么需要：hwsim 的 RSSI 不是「设定值」，而是算出来的：
#     容器看到的 RSSI ≈ rx_rssi(AP 的 phy) + txpower(该 BSS 的 vif)
# 而 txpower 由 mac80211 的速率自适应动态调整（实测会在 0/7/8/12 之间跳），
# 所以只写一次 rx_rssi 是追不上的。每 10s 重读实际 txpower、反解 rx_rssi 写回。
#
# 新版邻居 RSSI 的目标由 wifi_world.py 根据各 AP 到其所属手机的当前位置、按
# 路径损耗算出；同一个邻居 AP 是同一颗 phy，所以同一时刻它能被哪些手机扫到
# 由 group 位掩码决定。g98-wifi-visible.sh 每轮刷新掩码，让走过的手机看到
# 一批邻居进出；自己的家宽位始终保留。抖动仍打在 rx_rssi 上，因为
# iw set txpower fixed 会被 wpa_supplicant 几秒内覆盖。
#
# 同一个循环还调用 g98-wifi-rotate.sh，把 6 小时错峰轮换后的邻居 SSID
# 热应用到对应 hostapd；RSSI、可见性和 SSID 的 NOW 保持一致。
set -u
RUN_DIR=${RUN_DIR:-/run/g98-wifi}
HOMES="$RUN_DIR/homes.table"
TABLE="$RUN_DIR/neighbors.table"
SERVE_ROOT=${G98_SERVE_ROOT:-/srv/vmdata}
WORLD_HELPER=${G98_WIFI_WORLD:-/root/wifi_world.py}
PYTHON3=${G98_WIFI_PYTHON:-python3}
ROTATE_ENABLE=${G98_WIFI_ROTATE:-1}
ROTATE_SCRIPT=${G98_WIFI_ROTATE_SCRIPT:-/root/g98-wifi-rotate.sh}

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
    TARGETS=""
    if [ -r "$WORLD_HELPER" ]; then
      TARGETS=$("$PYTHON3" "$WORLD_HELPER" targets --serve-root "$SERVE_ROOT" --run-dir "$RUN_DIR" --now "$NOW" 2>/dev/null || true)
    fi
    if [ -n "${TARGETS:-}" ]; then
      while IFS='|' read -r IF TRSSI TXP VIEWERS; do
        [ -n "${IF:-}" ] || continue
        [ -n "${TRSSI:-}" ] || continue
        PHY=$(basename "$(readlink -f "/sys/class/net/$IF/phy80211" 2>/dev/null </dev/null)" 2>/dev/null)
        [ -n "${PHY:-}" ] || continue
        # 路径损耗目标已随距离变化；再叠 ±2dB 快抖和 ±1 慢漂，扫描列表才不会钉死。
        J=$(( TICK + $(jitter 2) ))
        set_rx "$PHY" $(( TRSSI + J - $(txpower_of "$IF") ))
      done <<< "$TARGETS"
    else
      # 兼容兜底：wifi_world.py 不可用时仍按表里的固定基线刷新（不会更新可见集合）。
      while IFS='|' read -r IF SSID BAND CH RSSI BSSID SEC GROUP _HW _TX; do
        [ -n "${IF:-}" ] || continue
        [ -n "${RSSI:-}" ] || continue
        PHY=$(basename "$(readlink -f "/sys/class/net/$IF/phy80211" 2>/dev/null </dev/null)" 2>/dev/null)
        [ -n "${PHY:-}" ] || continue
        J=$(( TICK + $(jitter 2) ))
        set_rx "$PHY" $(( RSSI + J - $(txpower_of "$IF") ))
      done < "$TABLE"
    fi
  fi

  if [ -x /root/g98-wifi-visible.sh ]; then
    /root/g98-wifi-visible.sh >/dev/null 2>&1 || true
  fi
  if [ "$ROTATE_ENABLE" = "1" ] && [ -x "$ROTATE_SCRIPT" ]; then
    "$ROTATE_SCRIPT" "$NOW" >/dev/null 2>&1 || true
  fi
  sleep 10
done
