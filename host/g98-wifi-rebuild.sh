#!/bin/bash
# g98-wifi-rebuild.sh [radios] -- 重建整个虚拟 Wi-Fi 环境
#
# 什么时候需要：某个容器的 phy 已经随旧 netns 一起销毁、宿主机又没有空闲射频可分了
# （比如 provision 之前没先调 g98-wifi-detach.sh）。这时只能重载 mac80211_hwsim
# 重新分配 13 个射频，然后把主 AP、6 个邻居 AP、5 台容器的 wlan0 全部重建。
# 代价：所有容器会短暂断 Wi-Fi（约 2~4 分钟），跑完 /root/g98-wifi-attach.sh 才恢复。
#
# 正常路径应该永远用不到它：容器重启前调 g98-wifi-detach.sh 就够了。
set -u
[ -x /root/g98-netns ] || gcc -O2 -Wall -o /root/g98-netns /root/g98-netns.c 2>/dev/null || true
RADIOS=${1:-${G98_WIFI_RADIOS:-13}}
echo "g98-wifi-rebuild: reloading mac80211_hwsim radios=$RADIOS"
pkill -x hostapd 2>/dev/null || true
pkill -f "g98-wifi-drift" 2>/dev/null || true
pkill -f "dnsmasq.*g98-wifi" 2>/dev/null || true
sleep 0.5
rmmod mac80211_hwsim 2>/dev/null || true
modprobe mac80211_hwsim radios="$RADIOS" channels=2
sleep 0.5
systemctl restart g98-wifi-ap.service
sleep 3
for n in 1 2 3 4 5 6; do
  C="wx$n"
  docker inspect "$C" >/dev/null 2>&1 || continue
  [ "$(docker inspect -f '{{.State.Running}}' "$C")" = "true" ] || continue
  /root/g98-wifi-attach.sh "$C" >/dev/null 2>&1 || echo "g98-wifi-rebuild: $C attach failed" >&2
done
echo "g98-wifi-rebuild: done"
