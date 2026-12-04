#!/bin/bash
# g98-wifi-detach.sh <container> -- 容器重启前把它的 hwsim 射频"归还"给宿主机
#
# 为什么需要：phy 是通过 netns 交给容器的。容器一重启旧 netns 销毁，里面的 phy 也跟着没，
# 再起来的容器就没 Wi-Fi。而 hwsim 射频总数是 modprobe 时定死的（当前 radios=13），
# 用光了只能整模块重载（会踢掉所有容器 wlan0，见 g98-wifi-rebuild.sh），代价极高。
# 所以在 docker restart 之前先把 phy 搬回 init netns，容器起来后由 g98-wifi-attach.sh 再搬进去。
#
# 手法：不能用 "iw phy phyN set netns"，因为 iw 按名字去 /sys/class/ieee80211 找 phy，
# 而容器里的 /sys 是宿主 sysfs 视图，宿主侧看不到已被 pin 进容器 netns 的 phy → ENOENT。
# 改用 /root/g98-netns（nl80211 SET_WIPHY_NETNS + NETNS_FD），它只认 wiphy 序号，
# 直接从 "iw dev <if> info" 拿到序号，无需 sysfs 名字。该二进制是宿主 Debian 上 gcc 编的
# 原生 ELF，不能换成 NDK 产物（NDK 是 bionic，宿主跑不了，会报 required file not found）。
set -u
C=${1:?usage: g98-wifi-detach.sh <wx1..wx6>}
N="${C#wx}"
case "$N" in [1-6]) ;; *) echo "g98-wifi-detach: bad container $C" >&2; exit 1 ;; esac

PID=$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null || true)
if [ -z "${PID:-}" ] || [ "$PID" = "0" ]; then
  echo "g98-wifi-detach: $C not running; nothing to park"
  exit 0
fi

IF=$(nsenter -t "$PID" -n ip -o link show 2>/dev/null | awk -F': ' '$2 ~ /^(wlan|g98park)[0-9]+$/ {print $2; exit}')
if [ -z "${IF:-}" ]; then
  echo "g98-wifi-detach: $C has no wlan interface; nothing to park"
  exit 0
fi

PHY=$(nsenter -t "$PID" -n iw dev "$IF" info 2>/dev/null | awk '/^[ \t]*wiphy/ {print $2; exit}')
if [ -z "${PHY:-}" ]; then
  echo "g98-wifi-detach: $C cannot resolve wiphy of $IF" >&2
  exit 1
fi

# 命名规则（三处必须一致，改一处要同步 g98-wifi-attach.sh / g98-wifi-rebuild.sh）：
#   容器 N 的射频在宿主侧叫 g98ct<N>，在容器里叫 wlan0。
# 之所以不用 wlan<N>：宿主自己还占着 wlan0..wlan17（hwsim 默认名），会撞名；
# 之所以不用 "随便挑空闲射频"，因为那会把家宽 AP 池（g98h*）抢走。
PARK="g98park$N"
OWN="g98ct$N"
nsenter -t "$PID" -n ip link set "$IF" down 2>/dev/null || true
[ "$IF" = "$PARK" ] || nsenter -t "$PID" -n ip link set "$IF" name "$PARK" 2>/dev/null || true

if [ ! -x /root/g98-netns ] && [ -f /root/g98-netns.c ]; then
  gcc -O2 -Wall -o /root/g98-netns /root/g98-netns.c || true   # 宿主原生 ELF，不能用 NDK 产物
fi
if ! nsenter -t "$PID" -n /root/g98-netns phy "$PHY" 1; then
  echo "g98-wifi-detach: $C moving wiphy $PHY back to host netns FAILED" >&2
  exit 1
fi
sleep 0.3

# 宿主侧：netdev 名跟着 phy 一起回来了（叫 g98park<N>），统一改成 g98ct<N>，
# 这样 attach 能确定性地认领自己那颗，不会误拿家宽 AP 池的射频。
if ip link show "$PARK" >/dev/null 2>&1; then
  ip link set "$PARK" down 2>/dev/null || true
  ip link set "$PARK" name "$OWN" 2>/dev/null || true
fi
echo "g98-wifi-detach: $C wiphy=$PHY parked in host netns"
