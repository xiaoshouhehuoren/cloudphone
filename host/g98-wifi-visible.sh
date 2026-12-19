#!/bin/bash
# g98-wifi-visible.sh [wxN] -- 按各手机当前位置写入邻居可见集合（hwsim group 掩码）
#
# 原理：mac80211_hwsim 收包时检查 group AND 非 0。每个邻居位置占一位（位0..54），
# 五个家宽 AP 占位55..59。wifi_world.py 用路径损耗（-32 - 25*log10(米)）判断当前
# 能看到哪些邻居位置；本脚本只负责传掩码，不自己造拓扑或 RSSI。
#
# 掩码 = 本机家宽位（始终保留） | 当前距离内邻居位置的位。
# 同一个邻居位置的三路 BSS 共用该位置的一位；广播前全部配置，手机距离决定可见性。
set -u
RUN_DIR=${RUN_DIR:-/run/g98-wifi}
HOMES="$RUN_DIR/homes.table"
SERVE_ROOT=${G98_SERVE_ROOT:-/srv/vmdata}
WORLD_HELPER=${G98_WIFI_WORLD:-/root/wifi_world.py}
PYTHON3=${G98_WIFI_PYTHON:-python3}
[ -s "$HOMES" ] || { echo "g98-wifi-visible: no $HOMES" >&2; exit 1; }
[ -r "$WORLD_HELPER" ] || { echo "g98-wifi-visible: no $WORLD_HELPER" >&2; exit 1; }

ONLY=${1:-}
NOW=$(date +%s)
if [ -n "$ONLY" ]; then
  OUT=$("$PYTHON3" "$WORLD_HELPER" masks --serve-root "$SERVE_ROOT" --run-dir "$RUN_DIR" --now "$NOW" --only "$ONLY" 2>/dev/null) || {
    echo "g98-wifi-visible: wifi_world masks failed" >&2; exit 1; }
else
  OUT=$("$PYTHON3" "$WORLD_HELPER" masks --serve-root "$SERVE_ROOT" --run-dir "$RUN_DIR" --now "$NOW" 2>/dev/null) || {
    echo "g98-wifi-visible: wifi_world masks failed" >&2; exit 1; }
fi

while IFS='|' read -r C MASK COUNT; do
  [ -n "${C:-}" ] || continue
  [ -n "${MASK:-}" ] || continue
  # 注意 </dev/null：nsenter/docker 会继承 while 的 stdin 把列表剩下的行吃掉。
  CPHY=$(nsenter -t "$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null)" -n \
         iw dev wlan0 info 2>/dev/null </dev/null | awk '/^[ \t]*wiphy/ {print $2; exit}')
  if [ -z "${CPHY:-}" ]; then
    echo "g98-wifi-visible: $C has no wlan0 yet (attach first), mask=$MASK pending" >&2
    continue
  fi
  echo "$MASK" > "/sys/kernel/debug/ieee80211/phy$CPHY/hwsim/group" 2>/dev/null || true
  echo "g98-wifi-visible: $C wiphy=$CPHY mask=$MASK visible_neighbor_sites=$COUNT"
done <<< "$OUT"
