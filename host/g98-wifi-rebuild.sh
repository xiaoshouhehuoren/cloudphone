#!/bin/bash
# g98-wifi-rebuild.sh [radios] -- 重建整个虚拟 Wi-Fi 环境
#
# 什么时候需要：某个容器的 phy 已经随旧 netns 一起销毁、宿主机又没有空闲射频可分了
# （比如 provision 之前没先调 g98-wifi-detach.sh）。这时只能重载 mac80211_hwsim
# 重新分配射频，然后重建 5 颗家宽 phy、55 颗邻居世界 phy 和 5 台容器的 wlan0。
# 代价：所有容器会短暂断 Wi-Fi（重建 165 路邻居 BSS 时间更长），逐个跑
# /root/g98-wifi-attach.sh 才恢复。
#
# 正常路径应该永远用不到它：容器重启前调 g98-wifi-detach.sh 就够了。
set -u
[ -x /root/g98-netns ] || gcc -O2 -Wall -o /root/g98-netns /root/g98-netns.c 2>/dev/null || true
RADIOS=${1:-${G98_WIFI_RADIOS:-67}}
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
  # attach 在"还没连上/还没 validated"时会返回非 0，这是正常的（Wi-Fi 关联需要时间），
  # 所以这里只记录不中断；真正的判定放在 g98-wifi-attach.sh 自己打印的 validated= 上。
  /root/g98-wifi-attach.sh "$C" 2>&1 | sed "s/^/  /" || true
done
echo "g98-wifi-rebuild: done"
