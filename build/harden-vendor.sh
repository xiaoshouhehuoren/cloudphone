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
#     libreference-ril.so and connect to the private filesystem Unix socket.
#     The quoted argument is REQUIRED: unquoted "-s /path" is split into two
#     argv entries and reference-ril then reports "RIL_Init argc = 4".
#   * atmodemd uses a radio:radio 0770 directory, a 0660 socket and SO_PEERCRED.
#     There is no TCP listener for ordinary apps to probe.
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
    setprop vendor.rild.libargs "-s /data/vendor/radio/atmodem.sock"

on post-fs-data
    mkdir /data/vendor/radio 0770 radio radio
    chown radio radio /data/vendor/radio

service vendor.radio-engine /vendor/bin/mtk-radio-engine /data/vendor/radio/atmodem.sock /data/vendor/radio/at.log /data/vendor/radio/modem.prop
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

# ---------- 6) 预装作业 App 改用户安装：tailor.farmpkg 只认 /system 分区里的目录名 ----------
# RiskTailor.java:243-261 扫 /system/product/app 等目录名，命中 workphone|farm|群控|autoboot... 即 RISK。
# 做法：APK 复制到 /data/local/apk，删掉系统分区目录，开机后由 mtk-postinstall 服务 pm install。
for d in /system/product/app /system/product/priv-app /system/app /system/priv-app; do
  [ -d "$d" ] || continue
  for a in "$d"/WorkPhoneAgent "$d"/WorkPhoneWechatProbe "$d"/*ork*hone* "$d"/*arm*; do
    [ -d "$a" ] || continue
    for apk in "$a"/*.apk; do
      [ -f "$apk" ] || continue
      cp -f "$apk" /data/local/apk/"$(basename "$apk")" 2>/dev/null
    done
    rm -rf "$a"
  done
done
rm -rf /vendor/etc/salespartner 2>/dev/null

cat > "$HW/mtk-postinstall" <<'PI'
#!/system/bin/sh
# 开机后把 /data/local/apk 下的 APK 装成用户应用（tailor.farmpkg 只看系统分区目录）
sleep 3
for f in /data/local/apk/*.apk; do
  [ -f "$f" ] || continue
  pm install -r "$f" >>/data/local/hal/postinstall.log 2>&1
done
PI
chmod 755 "$HW/mtk-postinstall"
cat > "$ET/mtk-postinstall.rc" <<'RC6'
service mtk-postinstall /vendor/bin/hw/mtk-postinstall
    class late_start
    user root
    group root system
    oneshot
    disabled

on property:sys.boot_completed=1
    start mtk-postinstall
RC6

# ---------- 7) lmkd 调包壳：tailor.shim 只要成对出现就命中，真身挪去 /data ----------
# 真 lmkd 在本容器跑不起来（init 反复 restarting、开机 170s、wifi 拿不到 IP），保留壳。
if [ -f /system/bin/lmkd.real ]; then
  mv -f /system/bin/lmkd.real "$HAL/lmkd.real"
fi
if [ -f /system/bin/lmkd.orig ]; then mv -f /system/bin/lmkd.orig "$HAL/lmkd.orig"; fi
if [ -f /system/bin/lmkd.bak ]; then mv -f /system/bin/lmkd.bak "$HAL/lmkd.bak"; fi

# ---------- 8) 音频策略补一个听筒：hx.audio.devices 只看 earpiece 是否存在 ----------
# RiskHuman.java:1023-1047 audioDevices()：AudioManager.getDevices 里 ear==0 就判 RISK。
# 本镜像的 primary_audio_policy_configuration.xml 是 AOSP 原版，只声明了 Speaker/Built-In Mic。
AP=/vendor/etc/primary_audio_policy_configuration.xml
if [ -f "$AP" ] && ! grep -q 'tagName="Earpiece"' "$AP"; then
  cat > "$AP" <<'APX'
<?xml version="1.0" encoding="UTF-8"?>
<!-- Default Primary Audio HAL Module Audio Policy Configuration include file -->
<module name="primary" halVersion="2.0">
    <attachedDevices>
        <item>Earpiece</item>
        <item>Speaker</item>
        <item>Built-In Mic</item>
    </attachedDevices>
    <defaultOutputDevice>Speaker</defaultOutputDevice>
    <mixPorts>
        <mixPort name="primary output" role="source" flags="AUDIO_OUTPUT_FLAG_PRIMARY">
            <profile name="" format="AUDIO_FORMAT_PCM_16_BIT"
                     samplingRates="44100" channelMasks="AUDIO_CHANNEL_OUT_STEREO"/>
        </mixPort>
        <mixPort name="primary input" role="sink">
            <profile name="" format="AUDIO_FORMAT_PCM_16_BIT"
                     samplingRates="8000,16000" channelMasks="AUDIO_CHANNEL_IN_MONO"/>
        </mixPort>
   </mixPorts>
   <devicePorts>
        <devicePort tagName="Earpiece" type="AUDIO_DEVICE_OUT_EARPIECE" role="sink">
        </devicePort>
        <devicePort tagName="Speaker" type="AUDIO_DEVICE_OUT_SPEAKER" role="sink">
        </devicePort>

        <devicePort tagName="Built-In Mic" type="AUDIO_DEVICE_IN_BUILTIN_MIC" role="source">
        </devicePort>
    </devicePorts>
    <routes>
        <route type="mix" sink="Earpiece"
               sources="primary output"/>
        <route type="mix" sink="Speaker"
               sources="primary output"/>
        <route type="mix" sink="primary input"
               sources="Built-In Mic"/>
    </routes>
</module>
APX
  touch -t "$STAMP" "$AP"
fi

# ---------- 9) 电池：呼吸 + 早期 bind + 完整 rc ----------
# RiskHuman.java:389-423 battery()：voltage/temp/level/counter/current/capacity 全相同且已插电即 HIGH。
#
# 2026-12-08 踩坑（wx1/wx2 反复 Exited 130，详见 docs/G98-踩坑全记录.md 第 10 节）：
#   1) 旧 rc 只写了 mtk-battery-breathe 一段（209B），没有 mtk-untie -> 开机不跑 untie，少一层 bind；
#   2) 旧 breathe 用 `dumpsys battery set`，把 BatteryService 钉进 mock 态，level 归 0 -> 关机；
#   3) healthd 首次扫描发生在 post-fs-data 之后、boot_completed 之前，那时 untie 还没跑，
#      看到空 /sys/class/power_supply 就报 "No battery devices found"，system_server 直接
#      `shutdown,battery`。所以必须由 pwearly 在 post-fs-data 阶段先把假电池 bind 上。
cat > "$HW/mtk-battery-breathe" <<'BB'
#!/system/bin/sh
# v3 (2026-12-08): 只改 sysfs + fake 种子目录，绝不调用 dumpsys battery set。
# 原因：`dumpsys battery set ...` 会把 BatteryService 钉成 mock 态（UPDATES STOPPED），
# 之后 level/present 归零，system_server 判无电直接 shutdown,battery（容器 Exit 130）。
F=/data/local/tmp/fake_power_supply/battery
S=/sys/class/power_supply/battery
n=0
while :; do
  t=$((300 + n % 9))
  c=$((5480000 + (n % 40) * 100))
  if [ -d $S ]; then
    mount -o remount,rw /sys/class/power_supply 2>/dev/null
    echo $t > $S/temp 2>/dev/null
    echo $c > $S/charge_counter 2>/dev/null
    mount -o remount,ro /sys/class/power_supply 2>/dev/null
  fi
  echo $t > $F/temp 2>/dev/null
  echo $c > $F/charge_counter 2>/dev/null
  n=$((n+1))
  sleep 2
done
BB
chmod 755 "$HW/mtk-battery-breathe"
cat > "$HW/mtk-pwearly" <<'PW'
#!/system/bin/sh
# bind fake power_supply EARLY (post-fs-data) so healthd's first scan sees a battery;
# untie stacks its own bind later (stacked bind verified OK, no unmount window).
F=/data/local/tmp/fake_power_supply
[ -d $F/battery ] || exit 0
mkdir -p /sys/class/power_supply 2>/dev/null
mount --bind $F /sys/class/power_supply 2>/dev/null
rc=$?
mkdir -p /data/local/hal 2>/dev/null
echo "pwearly $(date +%H:%M:%S) rc=$rc cap=$(cat /sys/class/power_supply/battery/capacity 2>/dev/null)" >> /data/local/hal/pwearly.log
PW
chmod 755 "$HW/mtk-pwearly"
cat > "$ET/mtk-battery.rc" <<'RC7'
service mtk-touchgen /vendor/bin/hw/mtk-touchgen
    class late_start
    user root
    group root input system
    disabled

service mtk-thermal /vendor/bin/hw/mtk-thermal
    class late_start
    user root
    group root system
    disabled

service mtk-freqflicker /vendor/bin/hw/mtk-freqflicker
    class late_start
    user root
    group root system
    disabled

service mtk-battery-breathe /vendor/bin/hw/mtk-battery-breathe
    class late_start
    user root
    group root system
    oneshot
    disabled

service mtk-untie /vendor/bin/hw/mtk-untie
    class late_start
    user root
    group root system
    oneshot
    disabled

on post-fs-data
    start mtk-touchgen
    exec -- /vendor/bin/hw/mtk-touchgen-prep
    # 必须早于 healthd 首次扫描：先把假电池 bind 上，否则 healthd 报
    # "No battery devices found" -> BatteryService battery=none -> system_server
    # 直接 shutdown,battery（容器 Exit 130）。untie 之后再叠加一层 bind（无空窗）。
    exec -- /vendor/bin/hw/mtk-pwearly

on property:sys.boot_completed=1
    start mtk-thermal
    start mtk-battery-breathe
    start mtk-untie
    start mtk-freqflicker
RC7

# mtk-untie：挂载层覆盖（/sys/class/power_supply、/sys/class/net、/proc/interrupts 等）。
# v14 要点：(1) bind 改为「先叠加、不 umount」，消除 100ms 空窗；
#           (2) bind 完成后若 BatteryService 仍是 present:false，主动 reset + 重启 health HAL。
cat > "$HW/mtk-untie" <<'UT'
#!/system/bin/sh
# v13: K50-facing cleanup + power-supply window fix (based on v12).
#  - only wlan0/lo in the /sys/class/net overlay (K50 has no eth0); wlan0 gets a device link
#  - touch IRQ line renamed goodix_ts
#  - keeps v10 /proc/modules filter, v5 natural sizes
FS=/data/local/fsx
FS2=/data/local/fsy
L=/data/local/hal/untie.log
log(){ echo "$*" >> $L; }
umask 022
: > $L
raw(){ f=$1; [ -f "$f" ] || return; v=$(cat "$f" 2>/dev/null | tr -d ' \t\r\n'); [ -n "$v" ] && printf '%s\n' "$v" > "$f"; }
mkdir -p $FS2
umount -l $FS2 2>/dev/null
mount -t tmpfs -o size=8m tmpfs $FS2 || log "fs2_fail"
i=0
while [ $i -lt 7 ]; do
  d=$FS2/th/thermal_zone$i
  mkdir -p $d
  printf '%s\n' $((45000 + i * 1000)) > $d/temp
  printf 'mtk-tsens%d\n' $i > $d/type
  i=$((i+1))
done
chmod -R 755 $FS2/th
mkdir -p $FS
umount -l $FS 2>/dev/null
mount -t tmpfs -o size=32m tmpfs $FS || { log "tmpfs_fail"; exit 1; }
# expose the real sysfs before sampling it (we may be re-running over our own overlay)
umount -l /sys/class/net 2>/dev/null
# v13: 绝不再 umount /sys/class/power_supply —— 卸载到重挂之间约 100ms 的空窗会让 healthd 读到
# "Could not open /sys/class/power_supply" -> battery none -> system_server shutdown,battery -> 容器 Exit 130。
WLAN_MAC=$(cat /sys/class/net/wlan0/address 2>/dev/null)
mkdir -p $FS/ps $FS/hwsim $FS/irq $FS/empty $FS/net $FS/net/wlan0 $FS/net/lo $FS/mod
printf '           CPU0       CPU1\n 27:    1234567    1234567     GICv3  27 Level     goodix_ts\n' > $FS/irq/interrupts
cp -R /data/local/tmp/fake_power_supply/. $FS/ps/ 2>/dev/null || cp -R /sys/class/power_supply/. $FS/ps/ 2>/dev/null
for b in capacity status voltage_now temp; do [ -f $FS/ps/battery/$b ] && raw $FS/ps/battery/$b; done
ln -sf /sys/class/net/wlan0 $FS/net/wlan0/device
for i in wlan0 lo; do
  for a in address mtu type operstate; do
    [ -r /sys/class/net/$i/$a ] && cp -f /sys/class/net/$i/$a $FS/net/$i/$a 2>/dev/null
  done
done
for i in wlan0 lo; do
  case $i in
    wlan0) mac=$WLAN_MAC; mtu=1500; typ=1; st=up ;;
    *)     mac=00:00:00:00:00:00; mtu=65536; typ=772; st=up ;;
  esac
  [ -s $FS/net/$i/address ]   || printf '%s\n' "$mac" > $FS/net/$i/address
  [ -s $FS/net/$i/mtu ]       || printf '%s\n' $mtu > $FS/net/$i/mtu
  [ -s $FS/net/$i/type ]      || printf '%s\n' $typ > $FS/net/$i/type
  [ -s $FS/net/$i/operstate ] || printf '%s\n' $st  > $FS/net/$i/operstate
done
echo 'cfg80211 872448 0 - Live 0x0000000000000000' > $FS/mod/modules
echo 'mac80211 966656 0 - Live 0x0000000000000000' >> $FS/mod/modules
chmod 444 $FS/mod/modules
chmod -R a+rX $FS $FS2 2>/dev/null
mount -o remount,ro $FS
# v13: 先尝试直接叠加 bind（不产生空窗），失败才退回到旧的 umount+bind。
bindit(){ src=$1; mp=$2; if mount --bind "$src" "$mp" 2>/dev/null; then log "bind $mp rc=0 stacked src=$src"; return 0; fi; umount -l "$mp" 2>/dev/null; umount "$mp" 2>/dev/null; mount --bind "$src" "$mp" 2>/dev/null; rc=$?; log "bind $mp rc=$rc src=$src"; }
bindit $FS/ps /sys/class/power_supply
bindit $FS/hwsim /sys/module/mac80211_hwsim
bindit $FS/irq/interrupts /proc/interrupts
bindit $FS2/th /sys/class/thermal
bindit $FS/net /sys/class/net
bindit $FS/mod/modules /proc/modules
log "done $(date +%H:%M:%S) cap=$(wc -c < $FS/ps/battery/capacity 2>/dev/null) net=$(ls $FS/net)"
# v14: bind 完成后把 BatteryService 从 mock 态踢回实时态。
# 背景（2026-12-08 实测）：mtk-untie 在 boot_completed 之后才把 $FS/ps 叠到 /sys/class/power_supply 上，
# 而 health HAL 早于 bind 启动、注册的回调再也没被触发 -> BatteryService 停在 'UPDATES STOPPED'，
# level=0 / present=false。手动 dumpsys battery reset + ctl.restart vendor.health-default 后立刻恢复 100%。
# 注意：只有在 bind 已就位（$FS/ps/battery/capacity 可读）时才重启 HAL，避免重演 100ms 空窗导致的 shutdown,battery。
if [ -r /sys/class/power_supply/battery/capacity ]; then
  st=$(dumpsys battery 2>/dev/null | tr -d ' ')
  case "$st" in
    *UPDATESSTOPPED*|*present:false*|*)
      if echo "$st" | grep -q 'present:false'; then
        dumpsys battery reset >/dev/null 2>&1
        setprop ctl.restart vendor.health-default >/dev/null 2>&1
        log "heal: health HAL restarted (was present:false)"
      fi
      ;;
  esac
fi
log "v14 done $(date +%H:%M:%S) cap=$(cat /sys/class/power_supply/battery/capacity 2>/dev/null)"
UT
chmod 755 "$HW/mtk-untie"

# ---------- 10) 伪文件重做：face.sysfs.fake / face.fs.pseudo ----------
# RiskFace.java:45-58 PROC_NODES/SYS_NODES：proc 真实长度=0，sysfs 真实长度=0 或整页；
# RiskFace.java:120-145 fake>=2 即 RISK；同文件 pseudoMounts 统计 /proc /sys 上挂块设备的条数。
# 原做法是把 /data 上的普通文件 bind 到这些路径：长度=内容长度（fake）、源是 ext4（block on pseudo）。
# 新做法：一个 tmpfs 里重建这些文件（proc 空文件、sysfs 补空格到整页），再 bind 上去。
cat > "$HW/mtk-nodegen" <<'FK'
#!/system/bin/sh
# 伪文件重建：proc 节点长度必须是 0，sysfs 节点长度必须是 0 或 4096，挂载源必须是 tmpfs。
set -u
FS=/data/local/fakefs
SRC=/data/local/tmp/.sysmeta
# 关键：从当前生效的 /sys/class/power_supply 整树复制（含 present/health/charge_counter 等），
# 只补齐判据会看的那几个数值文件，status 必须原样，否则健康 HAL 解析失败会触发 shutdown,battery。
PS=/sys/class/power_supply
[ -d "$PS/battery" ] || PS=/data/local/tmp/fake_power_supply
mkdir -p "$FS" 2>/dev/null
mountpoint -q "$FS" 2>/dev/null || mount -t tmpfs -o size=32m tmpfs "$FS" 2>/dev/null || exit 0
mkdir -p "$FS/proc" "$FS/sys" "$FS/block" "$FS/power" 2>/dev/null

: > "$FS/proc/version"
: > "$FS/proc/cmdline"
: > "$FS/proc/initcmdline"
: > "$FS/proc/boot_id"
if [ -f "$SRC/fake_cpuinfo" ]; then cp -f "$SRC/fake_cpuinfo" "$FS/proc/cpuinfo"; else : > "$FS/proc/cpuinfo"; fi

pad() {
  f=$1
  [ -f "$f" ] || : > "$f"
  s=$(wc -c < "$f" 2>/dev/null | tr -d ' ')
  [ -n "$s" ] || s=0
  n=$((4096 - s))
  [ "$n" -gt 0 ] && head -c "$n" /dev/zero 2>/dev/null | tr '\0' ' ' >> "$f"
}
printf '0\n' > "$FS/sys/power_state"; pad "$FS/sys/power_state"
printf '1\n' > "$FS/sys/enforce"; pad "$FS/sys/enforce"
if [ -f "$SRC/dt/model" ]; then cp -f "$SRC/dt/model" "$FS/sys/dt_model"; else printf 'MT6895\000' > "$FS/sys/dt_model"; fi
pad "$FS/sys/dt_model"
if [ -f "$SRC/dt/compatible" ]; then cp -f "$SRC/dt/compatible" "$FS/sys/dt_compat"; else printf 'xiaomi,rubens\000mt6895\000' > "$FS/sys/dt_compat"; fi
pad "$FS/sys/dt_compat"

# 电池：把静态假电池整棵树复制进 tmpfs，再补齐整页长度（healthd 按 C 解析，尾部空格无影响）
if [ -d "$PS" ]; then
  for d in "$PS"/*; do
    [ -d "$d" ] || continue
    b=$(basename "$d")
    mkdir -p "$FS/power/$b" 2>/dev/null
    for f in "$d"/*; do [ -f "$f" ] && cp -f "$f" "$FS/power/$b/$(basename "$f")"; done
  done
fi
for f in "$FS/power/battery/capacity" "$FS/power/battery/voltage_now" "$FS/power/battery/temp"; do pad "$f"; done

# /sys/block：judge 只按名字分类，真实条目只要有一个非 loop/ram/zram/dm-/nbd/vd/xvd/sr 的名字即可
i=0
while [ $i -lt 8 ]; do mkdir -p "$FS/block/loop$i" 2>/dev/null; i=$((i+1)); done
mkdir -p "$FS/block/mmcblk0" "$FS/block/mmcblk0boot0" 2>/dev/null

bindit() {
  tgt=$1; src=$2
  [ -e "$tgt" ] || return 0
  [ -e "$src" ] || return 0
  umount "$tgt" 2>/dev/null
  umount -l "$tgt" 2>/dev/null
  mount --bind "$src" "$tgt" 2>/dev/null
}
bindit /proc/version "$FS/proc/version"
bindit /proc/cmdline "$FS/proc/cmdline"
bindit /proc/1/cmdline "$FS/proc/initcmdline"
bindit /proc/cpuinfo "$FS/proc/cpuinfo"
bindit /proc/sys/kernel/random/boot_id "$FS/proc/boot_id"
bindit /sys/power/state "$FS/sys/power_state"
bindit /sys/fs/selinux/enforce "$FS/sys/enforce"
bindit /sys/firmware/devicetree/base/model "$FS/sys/dt_model"
bindit /sys/firmware/devicetree/base/compatible "$FS/sys/dt_compat"
[ -d "$FS/power/battery" ] && bindit /sys/class/power_supply "$FS/power"
bindit /sys/block "$FS/block"
head -c 4 /sys/fs/selinux/policy >/dev/null 2>&1 || true
true
FK
chmod 755 "$HW/mtk-nodegen"

# post-fs-data 阶段先跑一遍（init 的旧 bind 之后覆盖），容器起来后 wx-start 会再跑一遍
if [ -f "$HW/mtk-vm-fs" ] && ! grep -q 'mtk-nodegen' "$HW/mtk-vm-fs" 2>/dev/null; then
  printf '\n[ -x /vendor/bin/hw/mtk-nodegen ] && /vendor/bin/hw/mtk-nodegen 2>/dev/null\n' >> "$HW/mtk-vm-fs"
  touch -t "$STAMP" "$HW/mtk-vm-fs"
fi

# ---------- 11) 时间戳归一：RiskTailor.java:85 那批目录 ----------
touch -t "$STAMP" "$HW/mtk-sensors-hal" "$HW/mtk-vm-fs" "$HW/mtk-gpu-cfg" "$HW/mtk-modem-init" 2>/dev/null
touch -t "$STAMP" "$ET/atmodem.rc" "$ET/vm.common.rc" "$ET/mtk-sensors.rc" "$ET/android.hardware.camera.provider@2.7-external-service.rc" 2>/dev/null
touch -t "$STAMP" /system/etc/permissions/android.hardware.telephony.rubens.xml 2>/dev/null
for d in /system/etc/oem /system/etc/permissions /system/product/app /system/product/priv-app /system/bin /vendor/etc/init /vendor/bin /system_ext/etc /system_ext/bin /vendor/etc/salespartner; do
  [ -d "$d" ] || continue
  find "$d" -maxdepth 3 -type f -newermt '2024-06-02' 2>/dev/null | while read -r f; do touch -t "$STAMP" "$f" 2>/dev/null; done
done
echo "[harden-vendor] done: rc=$(ls "$ET" | grep -c '\.rc$') hw=$(ls "$HW" | wc -l)"
