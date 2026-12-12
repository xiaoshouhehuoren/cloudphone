#!/bin/bash
# ril-provision.sh <wx1..wx9> -- 给容器铺"虚拟 SIM + 虚拟 Modem"整套（重启后生效）
#
# 全部文件/属性都用中性命名，理由：微信与风控 SDK 都能读 getprop、看 init.svc.*，
# 任何带项目代号的字符串（例如 "xxx-vmodem"）都会被当成容器指纹。这里的名字刻意
# 与 AOSP 原生名词对齐：
#   /vendor/bin/mtk-radio-engine                  AT 模拟器（Unix socket + SO_PEERCRED）
#   /vendor/etc/init/atmodem.rc                   开机注入 rild libpath + 起 vendor.radio-engine
#   /data/vendor/radio/modem.prop                 每台容器自己的 USIM 身份
#   /data/vendor/radio/at.log                     AT 收发记录
#   persist.vendor.radio.iccid                    真机 vendor RIL 也会写的原生属性
#
# 做什么：
#   1. /vendor/bin/mtk-radio-engine             虚拟 Modem（Unix socket /data/vendor/radio/atmodem.sock）
#   2. /vendor/etc/init/atmodem.rc              开机注入 vendor.rild.libpath/libargs(-s) + 起 vendor.radio-engine
#   3. /vendor/etc/vintf/manifest/android.hardware.radio.xml  声明 radio HAL
#   4. /vendor/build.prop 注释掉 ro.radio.noril=yes，并补 TEE / keymaster 属性
#   5. /system/framework/telephony-common.jar 换成带 iccid + SlotPortMapping 兜底的版本
#      （本机 libril 只注册 HIDL radio@1.1，1.1 的 CardStatus 没有 iccid 字段，不打补丁
#        会导致 SubscriptionInfoUpdater "handleSimLoaded: IccID null"、defaultSubId=-1）
#   6. 每台容器自己的 SIM 身份文件 /data/vendor/radio/modem.prop（见 sim-identity.sh）
#      并把它里面的 ICCID setprop 到 persist.vendor.radio.iccid，供补丁后的 jar 读取
#   7. 关 adb / 关开发者选项（Settings.Global.adb_enabled=1 是风控 HIGH 项）
#   8. docker restart 后校验 gsm.sim.state / gsm.operator.numeric / isub / iccid / adb
#
# 幂等：全部文件比对后再写，已就绪的容器重复调用只会重启一次；身份文件只在缺失时生成，
# 所以同一台机器的 ICCID/IMSI/IMEI 在多次 provision、多次重启之间保持不变。
#
# 迁移：旧版本用的是 /vendor/bin/g98-vmodem + /vendor/etc/init/g98-radio.rc +
# /data/local/tmp/g98-sim.prop + /data/local/tmp/modem.prop + persist.vendor.g98.iccid，
# 本脚本会把它们换掉并清理，同时把旧身份文件内容搬到新路径，避免"换名字/换目录"导致
# SIM 身份漂移（同一台机器突然换卡本身就是可疑事件）。
set -u
C=${1:?usage: ril-provision.sh <wx1..wx9>}
N=${C#wx}
case "$N" in [1-9]) ;; *) echo "ril-provision: bad container $C" >&2; exit 1 ;; esac
A=${VM_ARTIFACTS:-/root/artifacts}
ATD_SRC="$A/mtk-radio-engine"
RC_SRC="$A/atmodem.rc"
VINTF_SRC="$A/android.hardware.radio.xml"
JAR_SRC="$A/telephony-common-iccid.jar"
BOOTSH_SRC="$A/atmodem-boot.sh"
BP=/vendor/build.prop
for f in "$ATD_SRC" "$RC_SRC" "$VINTF_SRC" "$JAR_SRC"; do
  [ -f "$f" ] || { echo "ril-provision: missing $f" >&2; exit 1; }
done
if ! grep -q -- '-s /data/vendor/radio/atmodem.sock' "$RC_SRC"; then
  echo "ril-provision: refusing legacy non-Unix-socket $RC_SRC" >&2
  exit 1
fi
docker inspect "$C" >/dev/null 2>&1 || { echo "ril-provision: no container $C" >&2; exit 1; }
if [ "$(docker inspect -f '{{.State.Running}}' "$C")" != "true" ]; then
  docker start "$C" >/dev/null
fi
NEED_RESTART=0

# -1) 清理旧命名（幂等；不清理的话旧 init 服务会和新服务抢 slot1，而且 init.svc.* 里
#     留着带项目代号的服务名，等于把容器身份直接广播给所有 App）。
docker exec "$C" sh -c '
  rm -f /vendor/bin/g98-vmodem /vendor/etc/init/g98-radio.rc 2>/dev/null
  mkdir -p /data/vendor/radio 2>/dev/null; chown radio radio /data/vendor/radio 2>/dev/null; chmod 770 /data/vendor/radio 2>/dev/null
  # 身份文件搬家：/data/local/tmp/modem.prop 与更早的 g98-sim.prop 都要并到新目录
  if [ ! -s /data/vendor/radio/modem.prop ]; then
    if [ -s /data/local/tmp/modem.prop ]; then cp -f /data/local/tmp/modem.prop /data/vendor/radio/modem.prop
    elif [ -s /data/local/tmp/g98-sim.prop ]; then cp -f /data/local/tmp/g98-sim.prop /data/vendor/radio/modem.prop
    fi
  fi
  rm -f /data/local/tmp/g98-sim.prop /data/local/tmp/modem.prop /data/local/tmp/g98-vmodem.log /data/local/tmp/vmodem.log 2>/dev/null
  true
' >/dev/null 2>&1 || true

# 0) 每台机器自己的 SIM 身份（ICCID/IMSI/IMEI/MSISDN）。必须在容器运行时可写：
#    /data 是每台容器独立的 bind mount，写入后随 /data 持久化。
if [ -x /root/sim-identity.sh ]; then
  /root/sim-identity.sh "$C" >/dev/null 2>&1 || echo "ril-provision: $C identity generation failed" >&2
fi
ICCID=$(docker exec "$C" sed -n 's/^iccid=//p' /data/vendor/radio/modem.prop 2>/dev/null | tr -d '\r' | head -n1)
if [ -n "${ICCID:-}" ]; then
  CUR=$(docker exec "$C" getprop persist.vendor.radio.iccid 2>/dev/null | tr -d '\r')
  if [ "$CUR" != "$ICCID" ]; then
    docker exec "$C" setprop persist.vendor.radio.iccid "$ICCID" >/dev/null 2>&1 || true
  fi
  # 旧属性必须连键一起删：persist.* 存在 /data/property 下，setprop 成空值仍然会在
  # getprop 输出里留下 "[persist.vendor.g98.iccid]: []" 这一整行，而风控的泄漏词表正是
  # 对 getprop 全量输出做子串匹配 —— 键名本身就是签名。删文件后重启即彻底消失。
  docker exec "$C" rm -f /data/property/persist.vendor.g98.iccid >/dev/null 2>&1 || true
fi

# 1) mtk-radio-engine 二进制（Unix socket + SO_PEERCRED 加固版）
if ! docker exec "$C" cmp -s /vendor/bin/mtk-radio-engine "$ATD_SRC" 2>/dev/null; then
  docker cp "$ATD_SRC" "$C:/vendor/bin/mtk-radio-engine.new" >/dev/null
  docker exec "$C" sh -c 'chmod 755 /vendor/bin/mtk-radio-engine.new && mv -f /vendor/bin/mtk-radio-engine.new /vendor/bin/mtk-radio-engine' >/dev/null
  NEED_RESTART=1
fi

# 2) init rc + 开机收尾脚本
if ! docker exec "$C" cmp -s /vendor/etc/init/atmodem.rc "$RC_SRC" 2>/dev/null; then
  docker exec "$C" mkdir -p /vendor/etc/init >/dev/null 2>&1 || true
  docker cp "$RC_SRC" "$C:/vendor/etc/init/atmodem.rc" >/dev/null
  docker exec "$C" chmod 644 /vendor/etc/init/atmodem.rc >/dev/null
  NEED_RESTART=1
fi
if [ -f "$BOOTSH_SRC" ] && ! docker exec "$C" cmp -s /vendor/bin/atmodem-boot.sh "$BOOTSH_SRC" 2>/dev/null; then
  docker cp "$BOOTSH_SRC" "$C:/vendor/bin/atmodem-boot.sh" >/dev/null
  docker exec "$C" chmod 755 /vendor/bin/atmodem-boot.sh >/dev/null
  NEED_RESTART=1
fi

# 3) VINTF 声明（缺了 hwservicemanager 会拒绝 HAL 注册）
if ! docker exec "$C" cmp -s /vendor/etc/vintf/manifest/android.hardware.radio.xml "$VINTF_SRC" 2>/dev/null; then
  docker exec "$C" mkdir -p /vendor/etc/vintf/manifest >/dev/null 2>&1 || true
  docker cp "$VINTF_SRC" "$C:/vendor/etc/vintf/manifest/android.hardware.radio.xml" >/dev/null
  docker exec "$C" chmod 644 /vendor/etc/vintf/manifest/android.hardware.radio.xml >/dev/null
  NEED_RESTART=1
fi

# 4) build.prop：去掉 ro.radio.noril；补 keymaster/keymint/TEE 读数
#    这些是 ro.* 属性，运行时 setprop 会静默失败，只能在 boot 前写进 build.prop。
if docker exec "$C" grep -q '^ro\.radio\.noril=' "$BP" 2>/dev/null; then
  docker exec "$C" sh -c 'cp -f '"$BP"' /data/local/tmp/build.prop.bak 2>/dev/null; sed -i "s|^ro\.radio\.noril=.*|# ro.radio.noril (disabled: virtual USIM) |" '"$BP" >/dev/null
  NEED_RESTART=1
fi
docker exec "$C" sh -c '
  B=/vendor/build.prop
  grep -q "^ro.hardware.keystore=" "$B" || printf "ro.hardware.keystore=keymaster-4.1\n" >> "$B"
  grep -q "^ro.boot.keymint="     "$B" || printf "ro.boot.keymint=keymint\n" >> "$B"
  grep -q "^ro.hardware.tee="     "$B" || printf "ro.hardware.tee=trustonic\n" >> "$B"
  true
' >/dev/null 2>&1 || true

# 5) telephony-common.jar（iccid + SlotPortMapping 补丁）
if ! docker exec "$C" cmp -s /system/framework/telephony-common.jar "$JAR_SRC" 2>/dev/null; then
  NEED_RESTART=1
fi

# 6) adb / 开发者选项收敛。放在 provision 里是因为部署走 docker restart，
#    并不经过 wx-start.sh，只靠那边收敛会漏。
harden_debug() {
  docker exec "$C" settings put global adb_enabled 0 >/dev/null 2>&1 || true
  docker exec "$C" settings put global development_settings_enabled 0 >/dev/null 2>&1 || true
  docker exec "$C" setprop service.adb.tcp.port "" >/dev/null 2>&1 || true
  docker exec "$C" setprop ctl.stop adbd >/dev/null 2>&1 || true
  docker exec "$C" setprop persist.sys.usb.config mtp >/dev/null 2>&1 || true
}
harden_debug

if [ "$NEED_RESTART" = "0" ]; then
  echo "ril-provision: $C already provisioned (iccid=$ICCID adb=$(docker exec "$C" getprop init.svc.adbd 2>/dev/null | tr -d '\r'))"
  exit 0
fi

# 部署顺序：容器必须在 Running 状态下覆盖文件（Stopped 时 docker cp 落盘的是只读层上的
# 副本，容器 start 后 init 的 bind mount 会把它盖掉，而且 mode 会变成 644 导致二进制无法执行）。
# jar 是运行中 mmap 的，覆盖后必须整容器 restart 才生效（setprop ctl.restart com.android.phone 无效）。
if [ "$(docker inspect -f '{{.State.Running}}' "$C")" != "true" ]; then
  docker start "$C" >/dev/null
  for _i in $(seq 1 60); do
    [ "$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ] && break
    sleep 3
  done
fi
docker cp "$ATD_SRC" "$C:/vendor/bin/mtk-radio-engine" >/dev/null
docker exec "$C" chmod 755 /vendor/bin/mtk-radio-engine >/dev/null
docker cp "$RC_SRC" "$C:/vendor/etc/init/atmodem.rc" >/dev/null
docker exec "$C" chmod 644 /vendor/etc/init/atmodem.rc >/dev/null
if [ -f "$BOOTSH_SRC" ]; then
  docker cp "$BOOTSH_SRC" "$C:/vendor/bin/atmodem-boot.sh" >/dev/null
  docker exec "$C" chmod 755 /vendor/bin/atmodem-boot.sh >/dev/null
fi
docker cp "$VINTF_SRC" "$C:/vendor/etc/vintf/manifest/android.hardware.radio.xml" >/dev/null
docker exec "$C" chmod 644 /vendor/etc/vintf/manifest/android.hardware.radio.xml >/dev/null
docker cp "$JAR_SRC" "$C:/system/framework/telephony-common.jar" >/dev/null
docker exec "$C" chmod 644 /system/framework/telephony-common.jar >/dev/null
# 重启前必须把 hwsim 射频搬回宿主 netns：容器 netns 一销毁，里面的 phy 也跟着没，
# 而 hwsim 的射频数是 modprobe 时定死的，没了就分不出来（只能整模块重载、踢掉所有容器）。
if [ -x /root/wifi-detach.sh ]; then
  /root/wifi-detach.sh "$C" >/dev/null 2>&1 || true
fi
docker restart "$C" >/dev/null
for _i in $(seq 1 60); do
  [ "$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ] && break
  sleep 3
done

# 6b) 容器重启会把 wlan0 一起带走（phy 已 pin 在旧 netns 里），必须重新 attach。
#     刚 boot_completed 时 Wi-Fi 框架还没就绪（attach 会打印 validated=NO 并返回非 0），
#     所以这里要重试几轮，直到 cmd wifi status 里出现 connected。
if [ -x /root/wifi-attach.sh ]; then
  WOK=0
  for _i in $(seq 1 5); do
    /root/wifi-attach.sh "$C" >/dev/null 2>&1 || true
    if docker exec "$C" sh -c 'cmd wifi status 2>/dev/null | grep -q "Wifi is connected"' 2>/dev/null; then
      WOK=1
      break
    fi
    sleep 10
  done
  [ "$WOK" = "1" ] || echo "ril-provision: $C wifi re-attach failed after 5 tries" >&2
fi

harden_debug

# 7) 校验（telephony 侧要等 SIMRecords 读完，约 20-60s）
for _i in $(seq 1 20); do
  ST=$(docker exec "$C" getprop gsm.sim.state 2>/dev/null | tr -d '\r')
  [ "$ST" = "LOADED" ] && break
  sleep 5
done
echo "$C sim.state=$ST operator=$(docker exec "$C" getprop gsm.operator.numeric 2>/dev/null | tr -d '\r') type=$(docker exec "$C" getprop gsm.network.type 2>/dev/null | tr -d '\r') iccid=$(docker exec "$C" getprop persist.vendor.radio.iccid 2>/dev/null | tr -d '\r') adb=$(docker exec "$C" getprop init.svc.adbd 2>/dev/null | tr -d '\r') adb_enabled=$(docker exec "$C" settings get global adb_enabled 2>/dev/null | tr -d '\r') sub=$(docker exec "$C" dumpsys isub 2>/dev/null | grep -m1 'defaultSubId=' | tr -d ' \r')"
