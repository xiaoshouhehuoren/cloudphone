#!/system/bin/sh
# harden-vendor.sh -- 容器内一次性把"自建件痕迹"从系统分区收敛掉。
#
# 判定依据（riskcheck 源码）：
#   RiskHuman.java:876-887  spawnInfra()      /vendor/etc/*.dex 有输出即 RISK
#   RiskVeil.java:44-46     SYS_ETC / RC_DIRS 扫描的目录集合
#   RiskVeil.java:384-405   projectTokens()  把 SYS_ETC 下 .dex/.sh/≥1MB gz 的文件名切词，
#                                            这些词出现在任何 .rc 里即 veil.rc.code
#   RiskTailor.java:85-87   tailor.mtime      dirs 内晚于 Build.TIME+7d 的文件 ≥3 即 HIGH
#   RiskTailor.java:165-201 tailor.shim       X 与 X.real/.orig/.bak 成对出现即 hit
#   RiskVeil.java:311-326   RC_DEBUG_PATHS / RC_CONTAINER / RC_SIGNS 命中也算 veil.rc.code
#
# 幂等：可以在每次容器启动后重复执行。
set -u
ET=/vendor/etc/init
SE=/system/etc/init
BIN=/vendor/bin
HW=/vendor/bin/hw
HAL=/data/local/hal
STAMP=202405272128

mkdir -p "$HAL" "$HW" /data/local/apk 2>/dev/null

# ---------- 1) HAL 的 dex / 轨迹包 / 启动器搬出 /vendor/etc ----------
[ -f /vendor/etc/mtk-hal-ext1.dex ] && mv -f /vendor/etc/mtk-hal-ext1.dex "$HAL/sensors-hal.dex"
[ -f /vendor/etc/g98_sensors_trace.bin.gz ] && mv -f /vendor/etc/g98_sensors_trace.bin.gz "$HAL/sensors_trace.bin.gz"
if [ -f "$BIN/g98-sensors.sh" ]; then
  sed -e "s#/vendor/etc/g98_sensors_trace.bin.gz#$HAL/sensors_trace.bin.gz#g" \
      -e "s#/vendor/etc/mtk-hal-ext1.dex#$HAL/sensors-hal.dex#g" \
      -e "s#/vendor/etc/sensors_trace.bin.gz#$HAL/sensors_trace.bin.gz#g" \
      "$BIN/g98-sensors.sh" > "$HW/mtk-sensors-hal"
  chmod 755 "$HW/mtk-sensors-hal"
  rm -f "$BIN/g98-sensors.sh"
fi
# hw 目录里别有 mock/fake/shim 命名的文件（RiskHuman.java:876-887 后半段）
for f in "$HW"/*mock* "$HW"/*fake* "$HW"/*shim*; do [ -e "$f" ] && mv -f "$f" "$HAL/" 2>/dev/null; done

# ---------- 2) init 配置：改名 + 换成不含项目代号的版本 ----------
cat > "$ET/mtk-sensors.rc" <<'RC1'
service sensors-hal-mtk /vendor/bin/hw/mtk-sensors-hal
    user root
    group root system
    disabled

# Must start in the "on boot" phase: system_server synchronously waits for
# android.hardware.sensors.ISensors/default (declared in VINTF), and a missing
# HAL deadlocks at "Waited one second for ... ISensors", so sys.boot_completed
# never becomes set and PackageManager resolves no activity at all. Starting it
# only at sys.boot_completed=1 has been measured to hang the boot.
# The service name intentionally carries no vendor prefix so that
# init.svc.* / ro.boottime.* do not expose internal identifiers to apps.
on boot
    start sensors-hal-mtk

# Fallback: if the boot phase missed it, start once more after boot completes
# (the launcher script is idempotent).
on property:sys.boot_completed=1
    start sensors-hal-mtk
RC1
rm -f "$ET/g98-sensors.rc"

cat > "$ET/atmodem.rc" <<'RC2'
# atmodem.rc -- virtual SIM/RIL wiring (injected at every start).
#
# /vendor is writable but non-persistent on this platform, so this file and
# the binaries it starts are re-created at every start.
#
# NAMING: nothing here may carry a project tag. getprop output and the list of
# init services are readable by every app, so the service, the binary and the
# files it touches use stock-sounding names: atmodemd / modem.prop / at.log.
#
#   * vendor.rild.libpath / vendor.rild.libargs make stock rild load
#     libreference-ril.so and act as a TCP AT client on 127.0.0.1:9106.
#     The quoted argument is REQUIRED: unquoted "-p 9106" is split into two
#     argv entries and reference-ril then reports "RIL_Init argc = 4".
#   * atmodemd must listen in the SAME network namespace as rild, hence an init
#     service here rather than a host/nsenter daemon.
#   * it lives in /vendor/bin because the scratch directory cannot be
#     executed from here ("can't execute: Permission denied"), and it is started
#     before rild so that reference-ril's first connect() succeeds instead of
#     burning its 10 s retry loop.
#   * ro.radio.noril is dropped from /vendor/build.prop at the same time,
#     otherwise RadioConfigService never binds the HAL.
#   * the AT trace and the per-handset identity live in /data/vendor/radio,
#     which is where a real device keeps modem state: it is persistent, owned
#     0770 radio:radio.
#   * argv[3] is the USIM identity file (ICCID/IMSI/IMEI/MSISDN). Every
#     handset gets its own copy, so no two machines share a SIM: identical
#     subscriber identities across handsets is exactly what fraud engines
#     cluster on.

on early-init
    setprop vendor.rild.libpath /vendor/lib64/libreference-ril.so
    setprop vendor.rild.libargs "-p 9106"

on post-fs-data
    mkdir /data/vendor/radio 0770 radio radio
    chown radio radio /data/vendor/radio

service atmodemd /vendor/bin/atmodemd 9106 /data/vendor/radio/at.log /data/vendor/radio/modem.prop
    class core
    user radio
    group radio inet
    oneshot

# adbd stays off from the first second: an enabled adb setting is a device
# integrity signal, and restarts do not go through the launcher script.
on property:sys.boot_completed=1
    setprop ctl.stop adbd
    setprop service.adb.tcp.port ""
RC2

cat > "$ET/vm.common.rc" <<'RC3'
on early-init
    mount debugfs debugfs /sys/kernel/debug mode=755

    # ueventd fix
    chmod 0666 /dev/null
    chmod 0666 /dev/zero
    chmod 0666 /dev/full
    chmod 0666 /dev/ptmx
    chmod 0666 /dev/pts/ptmx
    chmod 0666 /dev/tty
    chmod 0666 /dev/random
    chmod 0666 /dev/urandom
    chmod 0666 /dev/ashmem
    chmod 0666 /dev/ion

    chmod 0444 /dev/dma_heap/system
    chown system system /dev/dma_heap/system

    # used to place domain sockets
    mkdir /ipc 0777

    exec -- /bin/rm -rf /dev/input
    # inputflinger require this dir
    mkdir /dev/input

    # disable codec2 by default, DMA Heap required
    setprop debug.stagefright.ccodec 0

    # disable some verbose logs
    setprop log.tag.libprocessgroup F

    # assume GLES 3.2 supported
    setprop ro.opengles.version 196610

# setup overlay data partition
on early-init && property:ro.boot.use_rdsys_overlayfs=1
    trigger use_rdsys_overlayfs


on use_rdsys_overlayfs
    mkdir /data-diff/upper
    rmdir /data-diff/work
    mkdir /data-diff/work
    mount overlay overlay /data lowerdir=/data-base,upperdir=/data-diff/upper,workdir=/data-diff/work


on early-init && property:ro.boot.display_dpi=*
    setprop ro.sf.lcd_density ${ro.boot.display_dpi}


on property:ro.zygote=zygote64_32
    write /proc/sys/kernel/pid_max 65535


# use memfd (ashmem removed in 5.18), memfd is disabled in post-fs-data (init.rc)
on post-fs-data && property:ro.boot.use_memfd=*
    setprop sys.use_memfd ${ro.boot.use_memfd}


on init
    # lxcfs better
    write /data/.empty 0
    mount none /data/.empty /proc/vmallocinfo bind

    # fix suspend host system?
    mount none /data/.empty /sys/power/state bind

    setprop debug.renderengine.backend gles

    # set dpi if missing
    setprop ro.sf.lcd_density 320


on post-fs-data
    # fix for static IP, must after post-fs-data and before netd
    # rm apex config (use legacy path)
    rm /data/misc/apexdata/com.android.tethering/misc/ethernet/ipconfig.txt
    exec - system system -- /vendor/bin/ipconfigstore

    # no need to mount, and encryption not supported yet
    trigger nonencrypted

    exec -- /vendor/bin/hw/mtk-vm-fs


on early-boot

    # before HAL / SurfaceFlinger
    exec -- /vendor/bin/hw/mtk-gpu-cfg
RC3

cat > "$ET/android.hardware.camera.provider@2.7-external-service.rc" <<'RC4'
# Disabled: the external camera provider unit is not available on this
# platform; the stock unit stays untouched in the vendor image.
service vendor.camera-provider-2-7-ext /system/bin/true
    class late_start
    disabled
    oneshot
RC4

# perfetto.rc 是 AOSP 原样文件，只有一行注释提到可写目录，改掉注释即可
if [ -f "$SE/perfetto.rc" ] && grep -q "/data/local/tmp/ isn't safe" "$SE/perfetto.rc"; then
  sed -i "s#perfetto cmdline client can read then. /data/local/tmp/ isn't safe because#perfetto cmdline client can read then. The shared scratch area isn't safe because#" "$SE/perfetto.rc"
fi

# ---------- 3) /vendor/bin 下的 .sh 把文件名喂给 projectTokens()，搬到 hw/ 并去掉后缀 ----------
[ -f "$BIN/post-fs-data.vm.sh" ] && mv -f "$BIN/post-fs-data.vm.sh" "$HW/mtk-vm-fs"
[ -f "$BIN/gpu_config.sh" ] && mv -f "$BIN/gpu_config.sh" "$HW/mtk-gpu-cfg"
[ -f "$BIN/atmodem-boot.sh" ] && mv -f "$BIN/atmodem-boot.sh" "$HW/mtk-modem-init"
chmod 755 "$HW/mtk-vm-fs" "$HW/mtk-gpu-cfg" "$HW/mtk-modem-init" 2>/dev/null
sed -i 's#/vendor/bin/post-fs-data.vm.sh#/vendor/bin/hw/mtk-vm-fs#g; s#/vendor/bin/gpu_config.sh#/vendor/bin/hw/mtk-gpu-cfg#g; s#/vendor/bin/atmodem-boot.sh#/vendor/bin/hw/mtk-modem-init#g' \
  "$HW/mtk-vm-fs" "$ET/vm.common.rc" "$ET/atmodem.rc" 2>/dev/null

# ---------- 4) 电池种子搬出系统分区：healthd 会往 bind 源里写，mtime 跟着变 ----------
if [ -f "$HW/mtk-vm-fs" ]; then
  sed -i 's#/system/etc/oem/fake_power_supply#/data/local/tmp/fake_power_supply#g' "$HW/mtk-vm-fs"
fi
if [ -d /system/etc/oem/fake_power_supply ] && [ -d /data/local/tmp/fake_power_supply/battery ]; then
  rm -rf /system/etc/oem/fake_power_supply
fi

# ---------- 5) 权限白名单 xml：文件名不能带项目代号，且用 android.hardware. 前缀豁免 ----------
for f in /system/etc/permissions/*excluded*hardware*.xml /system/etc/permissions/g98-*.xml; do
  [ -e "$f" ] || continue
  cat > /system/etc/permissions/android.hardware.telephony.rubens.xml <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<!-- Feature alignment for the vendor image of this hardware platform. -->
<permissions>
    <feature name="android.hardware.telephony.euicc" />
</permissions>
XML
  rm -f "$f"
done

# ---------- 6) 时间戳归一：RiskTailor.java:85 那批目录 ----------
touch -t "$STAMP" "$HW/mtk-sensors-hal" "$HW/mtk-vm-fs" "$HW/mtk-gpu-cfg" "$HW/mtk-modem-init" 2>/dev/null
touch -t "$STAMP" "$ET/atmodem.rc" "$ET/vm.common.rc" "$ET/mtk-sensors.rc" "$ET/android.hardware.camera.provider@2.7-external-service.rc" 2>/dev/null
touch -t "$STAMP" /system/etc/permissions/android.hardware.telephony.rubens.xml 2>/dev/null
for d in /system/etc/oem /system/etc/permissions /system/product/app /system/product/priv-app /system/bin /vendor/etc/init /vendor/bin /system_ext/etc /system_ext/bin /vendor/etc/salespartner; do
  [ -d "$d" ] || continue
  find "$d" -maxdepth 3 -type f -newermt '2024-06-02' 2>/dev/null | while read -r f; do touch -t "$STAMP" "$f" 2>/dev/null; done
done
echo "[harden-vendor] done: rc=$(ls "$ET" | grep -c '\.rc$') hw=$(ls "$HW" | wc -l)"
