#!/bin/bash
# g98-wifi-drift.sh -- 邻居 AP / 主 AP 信号小幅漂移
#
# 背景：mac80211_hwsim 里，接收端报告的 RSSI ≈ 发送端 txpower(dBm) - 50（实测标定，
# 见 docs/G98-WiFi邻居AP与RSSI方案.md）。如果所有 AP 都是固定 txpower，容器里
# 扫描到的 RSSI 会恒定不变（原来是永远 -17 dBm），这是"假 AP"的强特征。
# 本脚本按 40~90s 的间隔给每个邻居 AP（以及主 AP）加 ±2 dB（主 AP ±1 dB）的抖动，
# 让 dumpsys wifi / cmd wifi list-scan-results 里的 RSSI 呈现真实手机的微抖。
set -u

RUN_DIR=${RUN_DIR:-/run/g98-wifi}
TABLE="$RUN_DIR/neighbors.table"
AP_TX_DBM=${G98_WIFI_AP_TX_DBM:-12}

# 相邻两次邻居扫描（Android 扫描间隔通常 30~120s）之间不应该"跳变"，抖动窗口取小值
jitter() { # $1=max_abs
  local m=$1
  echo $(( (RANDOM % (2*m+1)) - m ))
}

while :; do
  if [ -f "$TABLE" ]; then
    while IFS='|' read -r IF SSID BAND CH RSSI BSSID SEC; do
      [ -n "${IF:-}" ] || continue
      case "$IF" in \#*) continue ;; esac
      iw dev "$IF" info >/dev/null 2>&1 || continue
      TX=$(( RSSI + 50 + $(jitter 2) ))
      [ "$TX" -lt 0 ] && TX=0
      [ "$TX" -gt 20 ] && TX=20
      iw dev "$IF" set txpower fixed $((TX*100)) 2>/dev/null || true
    done < "$TABLE"
  fi
  if iw dev wlan0 info >/dev/null 2>&1; then
    TX=$(( AP_TX_DBM + $(jitter 1) ))
    [ "$TX" -lt 0 ] && TX=0
    iw dev wlan0 set txpower fixed $((TX*100)) 2>/dev/null || true
  fi
  sleep $(( 40 + RANDOM % 50 ))
done
