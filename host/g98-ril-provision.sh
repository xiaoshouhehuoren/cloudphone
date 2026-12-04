#!/bin/bash
# g98-ril-provision.sh <wx1..wx6> -- 给容器铺"虚拟 SIM + 虚拟 Modem"整套（重启后生效）
#
# 做什么：
#   1. /vendor/bin/g98-vmodem        虚拟 Modem（AT 模拟器，中国移动 USIM）
#   2. /vendor/etc/init/g98-radio.rc 开机注入 vendor.rild.libpath/libargs + 起 vmodem
#   3. /vendor/etc/vintf/manifest/android.hardware.radio.xml  声明 radio HAL
#   4. /vendor/build.prop 注释掉 ro.radio.noril=yes
#   5. /system/framework/telephony-common.jar 换成带 iccid + SlotPortMapping 兜底的版本
#      （本机 libril 只注册 HIDL radio@1.1，1.1 的 CardStatus 没有 iccid 字段，不打补丁
#        会导致 SubscriptionInfoUpdater "handleSimLoaded: IccID null"、defaultSubId=-1）
#   6. docker restart 后校验 gsm.sim.state / gsm.operator.numeric / isub
#
# 幂等：全部文件比对后再写，已就绪的容器重复调用只会重启一次。
set -u
C=${1:?usage: g98-ril-provision.sh <wx1..wx6>}
N=${C#wx}
case "$N" in [1-9]) ;; *) echo "g98-ril-provision: bad container $C" >&2; exit 1 ;; esac
A=${G98_ARTIFACTS:-/root/artifacts}
VMODEM_SRC="$A/g98-vmodem"
RC_SRC="$A/g98-radio.rc"
VINTF_SRC="$A/android.hardware.radio.xml"
JAR_SRC="$A/telephony-common-iccid.jar"
BP=/vendor/build.prop
for f in "$VMODEM_SRC" "$RC_SRC" "$VINTF_SRC" "$JAR_SRC"; do
  [ -f "$f" ] || { echo "g98-ril-provision: missing $f" >&2; exit 1; }
done
docker inspect "$C" >/dev/null 2>&1 || { echo "g98-ril-provision: no container $C" >&2; exit 1; }
if [ "$(docker inspect -f '{{.State.Running}}' "$C")" != "true" ]; then
  docker start "$C" >/dev/null
fi
NEED_RESTART=0

# 1) vmodem 二进制
if ! docker exec "$C" cmp -s /vendor/bin/g98-vmodem "$VMODEM_SRC" 2>/dev/null; then
  docker cp "$VMODEM_SRC" "$C:/vendor/bin/g98-vmodem.new" >/dev/null
  docker exec "$C" sh -c 'chmod 755 /vendor/bin/g98-vmodem.new && mv -f /vendor/bin/g98-vmodem.new /vendor/bin/g98-vmodem' >/dev/null
  NEED_RESTART=1
fi

# 2) init rc
if ! docker exec "$C" cmp -s /vendor/etc/init/g98-radio.rc "$RC_SRC" 2>/dev/null; then
  docker exec "$C" mkdir -p /vendor/etc/init >/dev/null 2>&1 || true
  docker cp "$RC_SRC" "$C:/vendor/etc/init/g98-radio.rc" >/dev/null
  docker exec "$C" chmod 644 /vendor/etc/init/g98-radio.rc >/dev/null
  NEED_RESTART=1
fi

# 3) VINTF 声明（缺了 hwservicemanager 会拒绝 HAL 注册）
if ! docker exec "$C" cmp -s /vendor/etc/vintf/manifest/android.hardware.radio.xml "$VINTF_SRC" 2>/dev/null; then
  docker exec "$C" mkdir -p /vendor/etc/vintf/manifest >/dev/null 2>&1 || true
  docker cp "$VINTF_SRC" "$C:/vendor/etc/vintf/manifest/android.hardware.radio.xml" >/dev/null
  docker exec "$C" chmod 644 /vendor/etc/vintf/manifest/android.hardware.radio.xml >/dev/null
  NEED_RESTART=1
fi

# 4) 去掉 ro.radio.noril（ro.* 只读，只能改 build.prop 后重启）
if docker exec "$C" grep -q '^ro\.radio\.noril=' "$BP" 2>/dev/null; then
  docker exec "$C" sh -c 'cp -f '"$BP"' /data/local/tmp/build.prop.bak 2>/dev/null; sed -i "s|^ro\.radio\.noril=.*|# ro.radio.noril (disabled by g98-ril-provision: virtual USIM)|" '"$BP" >/dev/null
  NEED_RESTART=1
fi

# 5) telephony-common.jar（iccid + SlotPortMapping 补丁）
if ! docker exec "$C" cmp -s /system/framework/telephony-common.jar "$JAR_SRC" 2>/dev/null; then
  NEED_RESTART=1
fi

if [ "$NEED_RESTART" = "0" ]; then
  echo "g98-ril-provision: $C already provisioned"
  exit 0
fi

# 部署顺序：容器必须在 Running 状态下覆盖文件（Stopped 时 docker cp 落盘的是只读层上的
# 副本，容器 start 后 init 的 bind mount 会把它盖掉，而且 mode 会变成 644 导致 vmodem 无法执行）。
# jar 是运行中 mmap 的，覆盖后必须整容器 restart 才生效（setprop ctl.restart com.android.phone 无效）。
if [ "$(docker inspect -f '{{.State.Running}}' "$C")" != "true" ]; then
  docker start "$C" >/dev/null
  for _i in $(seq 1 60); do
    [ "$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ] && break
    sleep 3
  done
fi
docker cp "$VMODEM_SRC" "$C:/vendor/bin/g98-vmodem" >/dev/null
docker exec "$C" chmod 755 /vendor/bin/g98-vmodem >/dev/null
docker cp "$RC_SRC" "$C:/vendor/etc/init/g98-radio.rc" >/dev/null
docker exec "$C" chmod 644 /vendor/etc/init/g98-radio.rc >/dev/null
docker cp "$VINTF_SRC" "$C:/vendor/etc/vintf/manifest/android.hardware.radio.xml" >/dev/null
docker exec "$C" chmod 644 /vendor/etc/vintf/manifest/android.hardware.radio.xml >/dev/null
docker cp "$JAR_SRC" "$C:/system/framework/telephony-common.jar" >/dev/null
docker exec "$C" chmod 644 /system/framework/telephony-common.jar >/dev/null
# 重启前必须把 hwsim 射频搬回宿主 netns：容器 netns 一销毁，里面的 phy 也跟着没了，
# 而 hwsim 的射频数是 modprobe 时定死的，没了就分不出来（只能整模块重载、踢掉所有容器）。
if [ -x /root/g98-wifi-detach.sh ]; then
  /root/g98-wifi-detach.sh "$C" >/dev/null 2>&1 || true
fi
docker restart "$C" >/dev/null
for _i in $(seq 1 60); do
  [ "$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ] && break
  sleep 3
done

# 5b) 容器重启会把 wlan0 一起带走（phy 已 pin 在旧 netns 里），必须重新 attach
if [ -x /root/g98-wifi-attach.sh ]; then
  /root/g98-wifi-attach.sh "$C" >/dev/null 2>&1 || echo "g98-ril-provision: $C wifi re-attach failed" >&2
fi

# 6) 校验（telephony 侧要等 SIMRecords 读完，约 20-60s）
for _i in $(seq 1 20); do
  ST=$(docker exec "$C" getprop gsm.sim.state 2>/dev/null | tr -d '\r')
  [ "$ST" = "LOADED" ] && break
  sleep 5
done
echo "$C sim.state=$ST operator=$(docker exec "$C" getprop gsm.operator.numeric 2>/dev/null | tr -d '\r') type=$(docker exec "$C" getprop gsm.network.type 2>/dev/null | tr -d '\r') sub=$(docker exec "$C" dumpsys isub 2>/dev/null | grep -m1 'defaultSubId=' | tr -d ' \r')"
