#!/bin/bash
# g98-ril-sim.sh <container>  -- 给 wx* 容器接上"虚拟 SIM 卡 + 虚拟 Modem"
#
# 背景：容器没有蜂窝硬件，原来 ro.radio.noril=yes 让 RILJ 直接报
#   "getRadioServiceProxy: MODEM for slot1 is disabled"
# 于是 TelephonyManager 全是 simState=ABSENT / OUT_OF_SERVICE / operator=null，
# 就是一张"无卡机房手机"的画像——和之前的 ethernet 同级的高权重特征。
#
# 现在的做法（全部在容器内完成，不强依赖真 modem 硬件）：
#   1. /vendor/build.prop 里放 vendor.rild.libpath / vendor.rild.libargs，
#      让 vendor.ril-daemon 用 AOSP reference-ril 当实现；
#   2. /vendor/etc/vintf/manifest/android.hardware.radio.xml 声明 radio HAL
#      （hwservicemanager 只允许注册 VINTF 里出现过的服务，缺了就会拒绝注册）；
#   3. 容器 netns 内起 g98-vmodem.py（AT 模拟器，中国移动 USIM）；
#      reference-ril 的 "-p <port>" 分支是客户端，会 connect 127.0.0.1:<port>，
#      所以模拟器必须用 nsenter 在容器自己的 netns 里监听；
#   4. setprop + ctl.restart vendor.ril-daemon 把 HAL 拉起来。
#
# 幂等：wx-start.sh 与 g98-netup-all.sh 会反复调用。
set -u
C=${1:?usage: g98-ril-sim.sh <wx1..wx6>}
N=${C#wx}
case "$N" in
  [1-9]) ;;
  *) echo "g98-ril-sim: unsupported container $C" >&2; exit 1 ;;
esac
PORT=${G98_RIL_PORT:-$((9100 + N))}
RILD_LIB=/vendor/lib64/libreference-ril.so
VMODEM=/root/g98-vmodem.py
FRAG_SRC=/root/android.hardware.radio.xml
FRAG_DST=/vendor/etc/vintf/manifest/android.hardware.radio.xml

PID=$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null || true)
[ -n "$PID" ] && [ "$PID" != "0" ] || { echo "g98-ril-sim: $C not running" >&2; exit 1; }

# 1) build.prop: rild 实现与参数（ro.radio.noril 必须在镜像里就不存在，见 wx-start.sh）
docker exec "$C" sh -c '
  BP=/vendor/build.prop
  grep -q "^vendor\.rild\.libpath=" "$BP" 2>/dev/null || echo "vendor.rild.libpath='"$RILD_LIB"'" >> "$BP"
  grep -q "^vendor\.rild\.libargs=" "$BP" 2>/dev/null || echo "vendor.rild.libargs=-p '"$PORT"'" >> "$BP"
' >/dev/null 2>&1 || true
docker exec "$C" setprop vendor.rild.libpath "$RILD_LIB" >/dev/null 2>&1 || true
docker exec "$C" setprop vendor.rild.libargs "-p $PORT" >/dev/null 2>&1 || true

# 2) VINTF 片段
if [ -f "$FRAG_SRC" ]; then
  if ! docker exec "$C" cmp -s "$FRAG_DST" "$FRAG_SRC" 2>/dev/null; then
    docker cp "$FRAG_SRC" "$C:$FRAG_DST" >/dev/null 2>&1 || true
    docker exec "$C" chmod 644 "$FRAG_DST" >/dev/null 2>&1 || true
  fi
fi

# 3) 虚拟 Modem：已经在监听就跳过，避免重复进程抢同一个端口
if ! nsenter -t "$PID" -n ss -ltn 2>/dev/null | grep -q "127\.0\.0\.1:$PORT"; then
  mkdir -p /run/g98-ril
  pkill -f "g98-vmodem.py $PORT" 2>/dev/null || true
  sleep 0.3
  setsid nohup nsenter -t "$PID" -n python3 "$VMODEM" "$PORT" "/run/g98-ril/$C.log" \
    >/run/g98-ril/$C.out 2>&1 &
  for _i in 1 2 3 4 5 6 7 8 9 10; do
    nsenter -t "$PID" -n ss -ltn 2>/dev/null | grep -q "127\.0\.0\.1:$PORT" && break
    sleep 0.3
  done
  nsenter -t "$PID" -n ss -ltn 2>/dev/null | grep -q "127\.0\.0\.1:$PORT" || {
    echo "g98-ril-sim: $C vmodem failed to listen on $PORT" >&2
    tail -5 "/run/g98-ril/$C.out" 2>/dev/null >&2 || true
    exit 1
  }
fi

# 4) 拉起 rild（重复进程会抢同一个 slot1，先清干净）
docker exec "$C" sh -c 'for p in $(pidof rild 2>/dev/null); do kill -9 $p 2>/dev/null; done' >/dev/null 2>&1 || true
sleep 0.5
docker exec "$C" setprop vendor.rild.libpath "$RILD_LIB" >/dev/null 2>&1 || true
docker exec "$C" setprop vendor.rild.libargs "-p $PORT" >/dev/null 2>&1 || true
docker exec "$C" setprop ctl.start vendor.ril-daemon >/dev/null 2>&1 || true

# 5) 校验
sleep 3
OK=0
for _i in 1 2 3 4 5 6 7 8; do
  if docker exec "$C" sh -c 'lshal 2>/dev/null | grep -q "android.hardware.radio"' 2>/dev/null; then
    OK=1
    break
  fi
  sleep 1
done
if [ "$OK" = "1" ]; then
  echo "g98-ril-sim: $C radio HAL registered (vmodem 127.0.0.1:$PORT)"
else
  echo "g98-ril-sim: $C radio HAL NOT registered yet (vmodem 127.0.0.1:$PORT)" >&2
fi
