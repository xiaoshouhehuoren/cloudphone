#!/bin/bash
# g98-wifi-attach.sh <container>  -- 把 hwsimN 虚拟 Wi-Fi 射频注入容器 wxN 并拉起原生 AOSP Wi-Fi
# 幂等，可由 wx-start.sh 与 g98-netup-all.sh（处理 bare docker restart）反复调用。
set -u
C=${1:?usage: g98-wifi-attach.sh <wx1..wx6>}
N="${C#wx}"
case "$N" in
  [1-6]) ;;
  *) echo "g98-wifi-attach: unsupported container $C" >&2; exit 1 ;;
esac

# 每台容器连的是"自己家的路由器"：SSID/PSK 来自 g98-wifi-identity.sh 生成的
# /srv/vmdata/<C>/local/tmp/g98-wifi.prop（容器内 /data/local/tmp/g98-wifi.prop，随 /data
# 持久化）。旧版本五台共用同一个 SSID，等于自证"五个账号在同一间屋子连同一台路由器"。
PROP=${G98_SERVE_ROOT:-/srv/vmdata}/$C/local/tmp/g98-wifi.prop
SSID=${G98_WIFI_SSID:-}
PSK=${G98_WIFI_PSK:-}
if [ -s "$PROP" ]; then
  [ -n "$SSID" ] || SSID=$(sed -n "s/^ssid=//p" "$PROP" | head -n1)
  [ -n "$PSK" ] || PSK=$(sed -n "s/^psk=//p" "$PROP" | head -n1)
fi
SSID=${SSID:-TP-LINK_5G_A8F2}
PSK=${PSK:-g98wifi2026}

PID=$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null || true)
[ -n "$PID" ] && [ "$PID" != "0" ] || { echo "g98-wifi-attach: $C not running" >&2; exit 1; }

# 1) 从 /srv/redroid/wx-identities.conf 派生稳定的小米 OUI 风格 Wi-Fi MAC
CONF=/srv/redroid/wx-identities.conf
ETH_MAC=$(awk -v c="$C" '$1==c {print $3; exit}' "$CONF" 2>/dev/null || true)
W_MAC=$(printf "7c:01:91:35:a8:%02x" "$N")
if [ -n "$ETH_MAC" ]; then
  B4=$(echo "$ETH_MAC" | awk -F: '{print $4}')
  B5=$(echo "$ETH_MAC" | awk -F: '{print $5}')
  B6=$(echo "$ETH_MAC" | awk -F: '{print $6}')
  if [ -n "$B4" ] && [ -n "$B5" ] && [ -n "$B6" ]; then
    W_MAC="7c:01:91:${B4}:${B5}:${B6}"
  fi
fi

# 2) 让容器里恰好有一张无线网卡，且名为 wlan0
#
# 背景（踩过的坑，改动这段前务必读）：
#  · mac80211 的射频单位是 phy，不是 netdev —— 单独把某个 wlanN 搬 netns 会被内核拒绝
#    （"Invalid argument"），所以 detach/attach 必须整 phy 搬，而搬 phy 会把它名下所有
#    netdev 一起带走。因此"谁拥有哪颗 phy"必须唯一，一旦串号，两个容器就会互相抢。
#  · 跨 netns 移动后 netdev 名字保持不变，所以 detach 会先把它改名成 g98park<N>，
#    attach 再按这个名字认领自己那份；绝不能"随便挑一个空闲射频"，否则会领错。
#  · iw 在容器里解析不了已被 pin 走的 phy 名字（容器 /sys 是宿主 sysfs 视图），
#    但 "iw dev <if> info" 里的 wiphy 序号是可靠的，所以一律按序号操作。

PARK="g98park$N"
OWN="g98ct$N"

ct_ifaces() {  # 容器内的无线接口名列表
  # 注意：iw dev 的输出里 "Interface" 前面有制表符（phy#N 段缩进），不能锚定 /^Interface/，
  # 否则永远匹配不到，脚本会误判"容器里一个无线接口都没有"，反复去宿主领新射频。
  nsenter -t "$PID" -n iw dev 2>/dev/null | awk '/^[ \t]*Interface / {print $2}'
}
ct_wiphy() {   # $1=接口名 -> wiphy 序号
  nsenter -t "$PID" -n iw dev "$1" info 2>/dev/null | awk '/^[ \t]*wiphy/ {print $2; exit}'
}
host_phy_idx() {  # $1=宿主接口名 -> wiphy 序号
  readlink -f "/sys/class/net/$1/phy80211" 2>/dev/null | sed 's#.*/phy##'
}
host_phy_ifaces() {  # $1=wiphy 序号 -> 该 phy 名下的宿主接口名
  local f
  for f in /sys/class/net/*; do
    [ -n "$1" ] || return 0
    [ "$(host_phy_idx "$(basename "$f")")" = "$1" ] && basename "$f"
  done
}

# 2a) 先认自己那份：g98park$N / hwsim$N，其次才是已有的 wlan0
WANT=""
INJECTED=0
for i in $(ct_ifaces); do
  case "$i" in "$PARK"|"hwsim$N") WANT="$i" ;; esac
done
if [ -z "$WANT" ]; then
  ct_ifaces | grep -qx wlan0 && WANT=wlan0
fi

# 2b) 容器里其它射频（别的容器串进来的、历史遗留的）一律还回宿主，避免重复占用
for i in $(ct_ifaces); do
  [ "$i" = "$WANT" ] && continue
  p=$(ct_wiphy "$i")
  [ -n "$p" ] || continue
  nsenter -t "$PID" -n ip link set "$i" down 2>/dev/null || true
  nsenter -t "$PID" -n /root/g98-netns phy "$p" 1 >/dev/null 2>&1 || true
done

# 2c) 容器里一颗都没有：从宿主领"属于自己的"那颗
#      严格按 g98park<N> -> wlan<N> 认领，绝不再用"随便挑一个空闲 managed 射频"的兜底：
#      那样会把家宽 AP 池（g98h1..）或别的容器要用的射频抢走，症状是某个家宽 AP 起不来
#      （hostapd 报 "Could not read interface ... No such device"），而且各容器拿到的
#      射频序号会漂移，重启后 Wi-Fi 观感不稳定。
if [ -z "$WANT" ]; then
  PHYIDX=""
  # g98ct<N> / g98park<N> 是本脚本改过名的；wlan<N> 是模块刚加载时的原始名（hwsimN -> wlanN）。
  # 只认这三个名字，不再"随便挑空闲射频"（那会抢走家宽 AP 池的 phy）。
  for cand in "$OWN" "$PARK" "wlan$N"; do
    p=$(host_phy_idx "$cand")
    if [ -n "$p" ]; then PHYIDX="$p"; WANT="$cand"; break; fi
  done
  # docker rm 后 netdev 名可能丢失，但 device 名仍是 hwsimN 或 mtk_wifiN。
  # 只按这个稳定身份找回 wxN 自己的射频；绝不遍历并认领“任意空闲 orphan”，
  # 否则 wx5 一类重建会抢走 wlan13..17 家宽 AP 或其他节点的客户端射频。
  if [ -z "$PHYIDX" ]; then
    for f in /sys/class/net/*; do
      cand=$(basename "$f")
      [ -e "/sys/class/net/$cand/phy80211" ] || continue
      dev=$(basename "$(readlink -f "/sys/class/net/$cand/device")")
      [ "$dev" = "hwsim$N" ] || [ "$dev" = "mtk_wifi$N" ] || continue
      p=$(host_phy_idx "$cand")
      [ -n "$p" ] || continue
      PHYIDX="$p"; WANT="$cand"
      echo "g98-wifi-attach: $C recovering own $dev phy$p ($cand)" >&2
      break
    done
  fi
  if [ -z "$PHYIDX" ]; then
    echo "g98-wifi-attach: $C owns no host phy ($PARK / wlan$N / hwsim$N missing); run /root/g98-wifi-rebuild.sh" >&2
    exit 1
  fi
  if ! /root/g98-netns phy "$PHYIDX" "$PID" >/dev/null 2>&1; then
    iw phy "phy$PHYIDX" set netns "$PID" || {
      echo "g98-wifi-attach: $C cannot move phy$PHYIDX into container" >&2
      exit 1
    }
  fi
  sleep 0.3
  WANT=$(ct_ifaces | head -n1)
  # 本容器的无线口是本次才注入的。若 Android 已启动，wificond 在无线口出现前
  # 已经打开 netlink 并缓存了状态，后续 GET_WIPHY 会超时（Wi-Fi 卡在 disabled）。
  # 重启 wificond 让它重新枚举新注入的 phy；只在本次确实注入时做，避免打断已连上的 Wi-Fi。
  INJECTED=1
fi

if [ -n "$WANT" ] && [ "$WANT" != "wlan0" ]; then
  nsenter -t "$PID" -n ip link set "$WANT" down 2>/dev/null || true
  nsenter -t "$PID" -n ip link set "$WANT" name wlan0 2>/dev/null || true
fi
nsenter -t "$PID" -n ip link set wlan0 down 2>/dev/null || true
nsenter -t "$PID" -n ip link set wlan0 address "$W_MAC" 2>/dev/null || true


# 3) 遮蔽 /sys/module/mac80211_hwsim（不让 App 枚举到 hwsim 模块目录）
docker exec "$C" sh -c '
  M=/data/local/tmp/.sysmeta/empty_hwsim
  mkdir -p "$M"
  if [ -d /sys/module/mac80211_hwsim ] && ! grep -q " /sys/module/mac80211_hwsim " /proc/self/mountinfo 2>/dev/null; then
    mount --bind "$M" /sys/module/mac80211_hwsim 2>/dev/null || true
  fi
' >/dev/null 2>&1 || true

# 4) 等容器 boot_completed 再操作 Android Wi-Fi 框架
BOOT=$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
[ "$BOOT" = "1" ] || { echo "g98-wifi-attach: $C wlan0 injected (mac=$W_MAC), waiting boot_completed"; exit 0; }
if [ "$INJECTED" = "1" ]; then
  docker exec "$C" setprop ctl.restart wificond >/dev/null 2>&1 || true
  for _i in 1 2 3 4 5; do
    [ "$(docker exec "$C" getprop init.svc.wificond 2>/dev/null | tr -d '\r')" = "running" ] && break
    sleep 1
  done
fi

# 5) 若尚未连上目标 SSID，则关掉 eth0、确保 wpa_supplicant 就绪、拉起 Wi-Fi 并关联
CONN=$(docker exec "$C" sh -c 'dumpsys connectivity 2>/dev/null | grep -q "Transports: WIFI.*VALIDATED" && echo OK || echo NO' 2>/dev/null || echo NO)
if [ "$CONN" != "OK" ]; then
  nsenter -t "$PID" -n ip link set eth0 down 2>/dev/null || true
  # 确保目录权限正确（init 启动的 wpa_supplicant 属于 wifi 组）
  docker exec "$C" sh -c 'mkdir -p /data/vendor/wifi/wpa/sockets && chown -R wifi:wifi /data/vendor/wifi && chmod 770 /data/vendor/wifi /data/vendor/wifi/wpa /data/vendor/wifi/wpa/sockets' >/dev/null 2>&1 || true
  if ! docker exec "$C" sh -c 'cmd wifi status 2>/dev/null | grep -q "Wifi is enabled"' 2>/dev/null; then
    docker exec "$C" setprop ctl.restart vendor.wifi_hal_legacy 2>/dev/null || true
    sleep 1
    docker exec "$C" svc wifi enable >/dev/null 2>&1 || true
    sleep 2
  fi
  if ! docker exec "$C" sh -c "cmd wifi list-networks 2>/dev/null | grep -Fq '$SSID'" 2>/dev/null; then
    docker exec "$C" cmd wifi connect-network "$SSID" wpa2 "$PSK" >/dev/null 2>&1 || true
  else
    docker exec "$C" cmd wifi start-scan >/dev/null 2>&1 || true
    docker exec "$C" cmd wifi connect-network "$SSID" wpa2 "$PSK" >/dev/null 2>&1 || true
  fi
  for i in $(seq 1 15); do
    if docker exec "$C" sh -c 'dumpsys connectivity 2>/dev/null | grep -q "Transports: WIFI.*VALIDATED"' 2>/dev/null; then
      CONN="OK"
      break
    fi
    sleep 1
  done
fi

# 6) 按这台机器的身份裁剪"能扫到哪些 AP"（hwsim group 位掩码）。
#    group 存在 phy 上，跟 phy 一起进 netns，所以容器重启后必须重新写一次。
if [ -x /root/g98-wifi-visible.sh ]; then
  /root/g98-wifi-visible.sh >/dev/null 2>&1 || true
fi

WIP=$(nsenter -t "$PID" -n ip -4 -o addr show dev wlan0 2>/dev/null | awk '{print $4}' | head -n1 || true)
echo "g98-wifi-attach: $C mac=$W_MAC ip=${WIP:-none} validated=$CONN"
[ "$CONN" = "OK" ]
