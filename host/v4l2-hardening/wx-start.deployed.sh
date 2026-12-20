#!/bin/bash
set -euo pipefail
# Serialize managed container starts with transactional AUTOCLEAR loop cleanup.
exec 200>/run/g98-wx-lifecycle.lock
flock -w 300 -x 200 || { echo 'timeout acquiring g98 wx lifecycle lock' >&2; exit 1; }
N=${1:?usage: wx-start.sh <1-6>}
C=wx$N
CONF=/srv/redroid/wx-identities.conf
IMG=${G98_IMAGE:-g98/redroid-panthor-rt:13-fuxi-v14}
# Application-facing product profile (unified Redmi K50 / rubens by default).
# Keep the base image's mt6983 HAL ABI selector unchanged (init offset 0x18FB2
# and hwcomposer/camera/gralloc.mt6983.so bind to mt6983) while aligning all
# product/build.prop/DT/proc/battery/camera/sensor metadata to the selected profile.
PROFILE=${G98_DEVICE_PROFILE:-rubens}
W=1080; H=2400; DPI=440; FPS=${G98_DISPLAY_FPS:-120}
# Mesa panvk (vulkan.panfrost.so) deadlocks WeChat Flutter Impeller in
# drmSyncobjTimelineWait; disable container Vulkan by default so Flutter falls
# back cleanly to Panfrost GLES. Set G98_ENABLE_VULKAN=1 to re-enable.
ENABLE_VULKAN=${G98_ENABLE_VULKAN:-0}
MANUFACTURER=Xiaomi
case "$PROFILE" in
  rubens|k50)
    # Redmi K50 (22041211AC / rubens, Dimensity 8100 / MT6895, 4xA78+4xA55+Mali-G610, 5500mAh)
    MODEL=22041211AC; DEVICE=rubens; NAME=rubens; FLAVOR=rubens-user
    BRAND=Redmi; DEVICE_LABEL="Redmi K50"
    PLATFORM=mt6895; DT_MODEL="Xiaomi Redmi K50"; DT_COMPAT_SOC="mediatek,mt6895"
    BUILD_ID=TP1A.220624.014; BUILD_INC=V14.0.8.0.TLNCNXM
    MIUI14_NAME=V140; MIUI14_CODE=14
    # Official MIUI 14 China stable (Android 13) fingerprint for Redmi K50 (rubens);
    # can still be overridden via G98_K50_FINGERPRINT if a newer stock dump is supplied.
    FP=${G98_K50_FINGERPRINT:-Redmi/rubens/rubens:13/TP1A.220624.014/V14.0.8.0.TLNCNXM:user/release-keys}
    if [[ ! "$FP" =~ ^[^/[:space:]]+/[^/[:space:]]+/[^[:space:]]+:13/[^/[:space:]]+/[^[:space:]]+:user/release-keys$ ]]; then
      echo "invalid G98_K50_FINGERPRINT: expected brand/device/product:13/build-id/incremental:user/release-keys" >&2
      exit 1
    fi
    ;;
  matisse)
    # Redmi K50 Pro (22011211C / matisse, Dimensity 9000 / MT6983, 5000mAh)
    MODEL=22011211C; DEVICE=matisse; NAME=matisse; FLAVOR=matisse-user
    BRAND=Redmi; DEVICE_LABEL="Redmi K50 Pro"
    PLATFORM=mt6983; DT_MODEL="Xiaomi Redmi K50 Pro"; DT_COMPAT_SOC="mediatek,mt6983"
    BUILD_ID=TKQ1.221114.001; BUILD_INC=V14.0.6.0.TMCCNXM
    MIUI14_NAME=V140; MIUI14_CODE=14
    FP=Xiaomi/matisse/matisse:13/TKQ1.221114.001/V14.0.6.0.TMCCNXM:user/release-keys
    ;;
  fuxi)
    MODEL=2211133C; DEVICE=fuxi; NAME=fuxi; FLAVOR=fuxi-user
    BRAND=Xiaomi; DEVICE_LABEL="Xiaomi 12"
    PLATFORM=kalama; DT_MODEL="Xiaomi 12"; DT_COMPAT_SOC="qcom,kalama"
    BUILD_ID=TKQ1.221114.001; BUILD_INC=V14.0.9.0.TMCCNXM
    MIUI14_NAME=V140; MIUI14_CODE=14
    FP=Xiaomi/fuxi/fuxi:13/TKQ1.221114.001/V14.0.9.0.TMCCNXM:user/release-keys
    ;;
  *)
    echo "unsupported G98_DEVICE_PROFILE=$PROFILE (expected rubens, k50, matisse, or fuxi)" >&2
    exit 1
    ;;
esac
DEVICE_LABEL=${DEVICE_LABEL:-$MODEL}
MIUI14_PROPERTIES=(
  "ro.miui.ui.version.name=$MIUI14_NAME"
  "ro.miui.ui.version.code=$MIUI14_CODE"
)
read -r S M P A < <(awk -v c="$C" '$1==c {print $2, $3, $4, $5}' "$CONF")
[ -n "${S:-}" ] && [ -n "${A:-}" ] || { echo "no identity for $C" >&2; exit 1; }
cp_file() {
  local src=${1:?} dst=${2:?}
  local sdir sbase ddir dbase
  sdir=$(dirname "$src"); sbase=$(basename "$src")
  ddir=$(dirname "$dst"); dbase=$(basename "$dst")
  docker exec "$C" mkdir -p "$ddir" >/dev/null 2>&1 || true
  tar -C "$sdir" -cf - "$sbase" 2>/dev/null | docker exec -i "$C" tar -C "$ddir" -xf - >/dev/null 2>&1 || true
  # tar 只会按原名落盘；目标名不同（如 xxx.new）时在容器内改名
  [ "$sbase" = "$dbase" ] || docker exec "$C" mv -f "$ddir/$sbase" "$ddir/$dbase" >/dev/null 2>&1 || true
}
create() {
  mkdir -p "/srv/redroid/$C"
  # 数据根实际在 /srv/vmdata（中性名），/srv/redroid 只是它的 bind 别名（见 /etc/fstab）。
  # 容器 /data 用 /srv/vmdata/<name> 作挂载源，App 在 /proc/self/mountinfo 里就不会
  # 看到带 redroid 字样的路径。
  mkdir -p "${G98_SERVE_ROOT:-/srv/vmdata}/$C" /run/cam_ts
  chmod 755 /run/cam_ts 2>/dev/null || true
  # 内存上限：由 /usr/local/bin/g98-memlimit.sh 按在线容器数动态写 memory.high/max/swap.max；
  # 这里给 docker 一个宽松硬上界（5632M + 2G swap），让动态软限在 2-5 容器间平滑伸缩。
  # 根文件系统用 ext4 loop 镜像（/srv/rootfs/$C/rootfs.ext4），由 /data/pivot-init 在
  # init second_stage 之前挂好并 pivot_root 过去，见 cloudphone/host/pivot-rootfs.sh。
  # 这样 /proc/self/mountinfo 里没有 overlay/lowerdir，根是真正的块设备。
  # 注意：下面 argv 里不能再传 androidboot.redroid_net_dns* —— 它们会以
  # ro.boot.redroid_net_dns1 出现在 getprop 里，等于把容器引擎名暴露给任何能读属性的
  # App（风控 leak.strings 直接命中）。AOSP 的 DNS 由 DHCP/网络代理下发。
  # argv 是反斜杠续行的，续行中间不能插入注释行，否则命令会在此处断开。
  local -a vk_args=()
  if [ "$ENABLE_VULKAN" = "1" ]; then
    vk_args=(ro.hardware.vulkan=mali)
  fi
  docker run -d -e "G98_REQUIRE_RO=$image_locked" --name "$C" --hostname "$C" --privileged --security-opt label=disable --cap-add SYS_NICE --entrypoint /data/pivot-init --mac-address "$M" -v "${G98_SERVE_ROOT:-/srv/vmdata}/$C:/data" -v "/srv/rootfs/$C/rootfs.ext4:/root.img" -v /run/cam_ts:/data/local/tmp/.cam_ts:ro --device /dev/dri --memory 5632m --memory-swap 7680m "$IMG" \
    androidboot.hardware="$PLATFORM" \
    androidboot.display_width="$W" androidboot.display_height="$H" androidboot.display_dpi="$DPI" androidboot.display_fps="$FPS" \
    androidboot.verifiedbootstate=green androidboot.flash.locked=1 androidboot.veritymode=enforcing androidboot.selinux=enforcing \
    ro.hardware.gralloc="$PLATFORM" ro.hardware.egl=mali ${vk_args[@]+"${vk_args[@]}"} ro.hw_timeout_multiplier=10 \
    ro.product.model="$MODEL" ro.product.brand="$BRAND" ro.product.manufacturer="$MANUFACTURER" ro.product.device="$DEVICE" ro.product.name="$NAME" \
    ro.product.board="$DEVICE" ro.board.platform="$PLATFORM" \
    ro.build.flavor="$FLAVOR" ro.build.product="$DEVICE" ro.build.type=user ro.build.tags=release-keys \
    ro.serialno="$S" ro.boot.serialno="$S" ro.build.fingerprint="$FP" >/dev/null
}
ensure_excluded_hardware() {
  local XML=/root/artifacts/g98-excluded-hardware.xml
  local DST=/system/etc/permissions/g98-excluded-hardware.xml
  [ -f "$XML" ] || { echo "$C: missing $XML" >&2; return 1; }
  # PackageManager reads feature XML during boot. On a fresh container, /init
  # needs ~1-3s to mount /system and expose /system/bin/sh; wait briefly before
  # docker exec so cold-start recovery never trips on "exec /bin/sh: no such file".
  local i ready=0
  for i in $(seq 1 30); do
    if docker exec "$C" /system/bin/sh -c 'test -d /system/etc/permissions' >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 1
  done
  [ "$ready" = "1" ] || { echo "$C: /system/bin/sh not ready for excluded-hardware XML" >&2; return 1; }
  cp_file "$XML" "$DST.new" >/dev/null
  docker exec "$C" /system/bin/sh -c '
    set -e
    dst=$1
    if [ -f "$dst" ] && cmp -s "$dst.new" "$dst"; then
      rm -f "$dst.new"
    else
      chmod 644 "$dst.new"
      mv -f "$dst.new" "$dst"
    fi
    chmod 644 "$dst"
  ' sh "$DST"
}

ensure_regional_settings() {
  local WANT_TZ=Asia/Shanghai WANT_LOCALE=zh-CN CURRENT
  CURRENT=$(docker exec "$C" getprop persist.sys.timezone 2>/dev/null | tr -d '\r' || true)
  if [ "$CURRENT" != "$WANT_TZ" ]; then
    docker exec "$C" setprop persist.sys.timezone "$WANT_TZ"
    docker exec "$C" settings put global auto_time_zone 0 >/dev/null 2>&1 || true
    docker exec "$C" service call alarm 3 s16 "$WANT_TZ" >/dev/null 2>&1 || true
  fi
  CURRENT=$(docker exec "$C" getprop persist.sys.locale 2>/dev/null | tr -d '\r' || true)
  [ "$CURRENT" = "$WANT_LOCALE" ] || docker exec "$C" setprop persist.sys.locale "$WANT_LOCALE"
  # LocaleManager 只认 system 命名空间的 system_locales；写到 global 一直是 null 不生效。
  CURRENT=$(docker exec "$C" settings get system system_locales 2>/dev/null | tr -d '\r' || true)
  [ "$CURRENT" = "$WANT_LOCALE" ] || docker exec "$C" settings put system system_locales "$WANT_LOCALE"
  # 国内 Captive Portal 204 探测地址（替换被墙的 connectivitycheck.gstatic.com，确保 NET_CAPABILITY_VALIDATED）
  local WANT_CP_HTTPS="https://connect.rom.miui.com/generate_204"
  local WANT_CP_HTTP="http://connect.rom.miui.com/generate_204"
  local WANT_CP_FB="http://connectivitycheck.platform.hicloud.com/generate_204"
  CURRENT=$(docker exec "$C" settings get global captive_portal_https_url 2>/dev/null | tr -d '\r' || true)
  if [ "$CURRENT" != "$WANT_CP_HTTPS" ]; then
    docker exec "$C" settings put global captive_portal_https_url "$WANT_CP_HTTPS" >/dev/null 2>&1 || true
    docker exec "$C" settings put global captive_portal_http_url "$WANT_CP_HTTP" >/dev/null 2>&1 || true
    docker exec "$C" settings put global captive_portal_fallback_url "$WANT_CP_FB" >/dev/null 2>&1 || true
    docker exec "$C" settings put global captive_portal_other_fallback_urls "$WANT_CP_FB,http://wifi.vivo.com.cn/generate_204" >/dev/null 2>&1 || true
    if ! docker exec "$C" ip link show wlan0 >/dev/null 2>&1; then
      docker exec "$C" sh -c 'ip link set eth0 down; sleep 1; ip link set eth0 up' >/dev/null 2>&1 || true
    fi
  fi
}

ensure_adbkeyboard() {
  return 0  # 已改用 inputd 剪贴板粘贴，不再安装 ADBKeyboard
  # 容器是 docker run 重建的，装过的 IME 会丢：从 /root/artifacts 或 /srv/redroid/apk 补装。
  # 只安装 + enable，不改默认输入法（改了 WeChat 侧容易看出被接管）。
  local APK="" cand
  docker exec "$C" ime list -s 2>/dev/null | grep -q adbkeyboard && return 0
  for cand in     "${G98_APK_DIR:-/srv/redroid/apk}/ADBKeyboard.apk"     "${G98_APK_DIR:-/srv/redroid/apk}/adbkeyboard.apk"     "/root/artifacts/ADBKeyboard.apk"; do
    if [ -f "$cand" ]; then APK="$cand"; break; fi
  done
  [ -n "$APK" ] || return 0
  cp_file "$APK" "/data/local/tmp/ADBKeyboard.apk" >/dev/null 2>&1 || return 0
  docker exec "$C" pm install -r /data/local/tmp/ADBKeyboard.apk >/dev/null 2>&1 || return 0
  docker exec "$C" ime enable com.android.adbkeyboard/.AdbIME >/dev/null 2>&1 || true
  echo "adbkeyboard installed for $C"
}
ensure_sogou_ime() {
  # 所有实例（当前容器、新建容器和重置后的容器）的稳态默认输入法都是搜狗。
  # 幂等补装、启用并写入 default_input_method，随后读回校验；受控文本由
  # uinput bridge 在提交窗口临时切到 G98 helper，提交后恢复这个默认值。
  local pkg=com.sohu.inputmethod.sogou
  local ime_id="$pkg/.SogouIME"
  local ime_full="$pkg/$pkg.SogouIME"
  local apk="" cand out default_before default_after enabled installed_path
  local tries="${G98_SOGOU_IME_ENABLE_TRIES:-30}" wait="${G98_SOGOU_IME_ENABLE_WAIT:-1}" attempt=1
  installed_path=$(docker exec "$C" pm path "$pkg" 2>/dev/null || true)
  if [[ "$installed_path" != package:* ]]; then
    for cand in "${G98_SOGOU_APK:-}" \
                "${G98_APK_DIR:-/srv/redroid/apk}/sogou.apk" \
                "/srv/redroid/apk/sogou.apk" \
                "/root/apk/sogou.apk" \
                "/root/artifacts/sogou.apk"; do
      if [ -n "$cand" ] && [ -f "$cand" ]; then apk="$cand"; break; fi
    done
    if [ -z "$apk" ]; then
      echo "$C: missing Sogou IME APK (expected /srv/redroid/apk/sogou.apk)" >&2
      return 1
    fi
    cp_file "$apk" /data/local/tmp/sogou.apk >/dev/null 2>&1
    if ! out=$(docker exec "$C" pm install -r /data/local/tmp/sogou.apk 2>&1); then
      printf '%s\n' "$out" >&2
      echo "$C: Sogou IME install failed" >&2
      return 1
    fi
    docker exec "$C" rm -f /data/local/tmp/sogou.apk >/dev/null 2>&1 || true
    case "$out" in
      *Success*) ;;
      *) printf '%s\n' "$out" >&2
         echo "$C: Sogou IME install did not report Success" >&2
         return 1 ;;
    esac
    installed_path=$(docker exec "$C" pm path "$pkg" 2>/dev/null || true)
    if [[ "$installed_path" != package:* ]]; then
      echo "$C: Sogou IME not visible after install" >&2
      return 1
    fi
  fi
  # pm install 报 Success 时 InputMethodManagerService 可能还没扫描到新 IME
  # （wx3 在 16:09:45 实测先报 unrecognized IME ID，1 秒后正常）。短暂重试，
  # 仍失败才中止；最多等 30 秒。启用完成后再选择默认输入法。
  while true; do
    if out=$(docker exec "$C" ime enable "$ime_id" 2>&1); then
      break
    fi
    if (( attempt >= tries )); then
      printf '%s\n' "$out" >&2
      echo "$C: Sogou IME enable failed after $attempt attempt(s)" >&2
      return 1
    fi
    sleep "$wait"
    attempt=$((attempt + 1))
  done
  enabled=$(docker exec "$C" ime list -s 2>/dev/null | tr -d '\r' || true)
  if ! grep -Fxq "$ime_id" <<< "$enabled" \
      && ! grep -Fxq "$ime_full" <<< "$enabled"; then
    echo "$C: Sogou IME missing from enabled list" >&2
    return 1
  fi
  if ! out=$(docker exec "$C" ime set "$ime_id" 2>&1); then
    printf '%s\n' "$out" >&2
    echo "$C: Sogou IME selection failed" >&2
    return 1
  fi
  default_after=$(docker exec "$C" settings get secure default_input_method 2>/dev/null | tr -d '\r' || true)
  if ! grep -Fxq "$ime_id" <<< "$default_after" \
      && ! grep -Fxq "$ime_full" <<< "$default_after"; then
    echo "$C: Sogou IME selection did not stick (default_input_method=$default_after)" >&2
    return 1
  fi
}
ensure_sensors() {
  # 基础镜像没有传感器栈时，从板子上的 artifacts 补齐再重启一次：
  # dex + init rc + 启动器 + 真机 SENC trace + VINTF 声明。
  # 缺 VINTF 声明时 SensorService 会忽略已注册的 AIDL HAL（devInitCheck -19）。
  local A=/root/artifacts
  local DR="${G98_DATA_ROOT:-/srv/redroid}/$C"
  [ -f "$A/g98-sensors.dex" ] || return 0
  # 每台一个 128bit 随机种子文件：HAL 读它决定时间伸缩、三轴旋转、四元数朝向、
  # 低频漂移、各轴偏置、光照与噪声幅度。旧值若是容器名则升级为随机 hex；
  # 已存在随机值就保留，保证重启后人格不变。
  mkdir -p "$DR/local/tmp" 2>/dev/null || true
  local seed_file="$DR/local/tmp/g98-sensors-seed.txt" old_seed=""
  old_seed="$(cat "$seed_file" 2>/dev/null | tr -d '\r\n' || true)"
  case "$old_seed" in
    ""|"$C")
      old_seed="$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')"
      printf '%s' "$old_seed" > "$seed_file" 2>/dev/null || true
      ;;
  esac
  chmod 644 "$seed_file" 2>/dev/null || true
  if docker exec "$C" test -f /vendor/etc/g98-sensors.dex 2>/dev/null; then
    # 已装过的实例也要刷新 dex：新版本改了人格算法，不覆盖磁盘还是旧 classes.dex。
    cp_file "$A/g98-sensors.dex" "/vendor/etc/g98-sensors.dex" >/dev/null 2>&1 || true
    [ -f "$A/g98_sensors_trace.bin.gz" ] && cp_file "$A/g98_sensors_trace.bin.gz" "/vendor/etc/g98_sensors_trace.bin.gz" >/dev/null 2>&1 || true
    cp_file "$A/g98-sensors.rc" "/vendor/etc/init/g98-sensors.rc" >/dev/null 2>&1 || true
    cp_file "$A/g98-sensors.sh" "/vendor/bin/g98-sensors.sh" >/dev/null 2>&1 || true
    docker exec "$C" chmod 755 /vendor/bin/g98-sensors.sh >/dev/null 2>&1 || true
    docker exec "$C" chmod 644 /vendor/etc/g98-sensors.dex /vendor/etc/init/g98-sensors.rc >/dev/null 2>&1 || true
    [ -f "$A/futexwake" ] && cp_file "$A/futexwake" "/data/local/tmp/futexwake" >/dev/null 2>&1 && docker exec "$C" chmod 755 /data/local/tmp/futexwake >/dev/null 2>&1 || true
    docker exec "$C" sh -c 'setprop ctl.stop sensors-hal-mtk 2>/dev/null; sleep 0.4; setprop ctl.start sensors-hal-mtk 2>/dev/null' >/dev/null 2>&1 || true
    return 0
  fi
  cp_file "$A/g98-sensors.dex" "/vendor/etc/g98-sensors.dex" >/dev/null 2>&1 || return 0
  cp_file "$A/g98-sensors.rc" "/vendor/etc/init/g98-sensors.rc" >/dev/null 2>&1 || true
  cp_file "$A/g98-sensors.sh" "/vendor/bin/g98-sensors.sh" >/dev/null 2>&1 || true
  docker exec "$C" chmod 755 /vendor/bin/g98-sensors.sh >/dev/null 2>&1 || true
  docker exec "$C" chmod 644 /vendor/etc/g98-sensors.dex /vendor/etc/init/g98-sensors.rc >/dev/null 2>&1 || true
  [ -f "$A/futexwake" ] && cp_file "$A/futexwake" "/data/local/tmp/futexwake" >/dev/null 2>&1 && docker exec "$C" chmod 755 /data/local/tmp/futexwake >/dev/null 2>&1 || true
  [ -f "$A/g98_sensors_trace.bin.gz" ] && cp_file "$A/g98_sensors_trace.bin.gz" "/vendor/etc/g98_sensors_trace.bin.gz" >/dev/null 2>&1 || true
  [ -f "$A/vintf-manifest.xml" ] && cp_file "$A/vintf-manifest.xml" "/vendor/etc/vintf/manifest.xml" >/dev/null 2>&1 || true
  # 只保留 sensors 的 AIDL 声明：声明了 gnss 却没人提供 IGnss 时 servicemanager 会
  # 每秒重试，system_server 卡在启动，boot_completed 永远为空。
  docker exec "$C" sh -c "if [ -f /vendor/etc/vintf/manifest.xml ] && grep -q android.hardware.gnss /vendor/etc/vintf/manifest.xml; then grep -v android.hardware.gnss /vendor/etc/vintf/manifest.xml > /data/local/tmp/m.xml && cat /data/local/tmp/m.xml > /vendor/etc/vintf/manifest.xml; fi" >/dev/null 2>&1 || true
  echo "$C: sensor stack installed, restarting to load it" >> /var/log/g98-wx-start.log
  # 重启会连带销毁容器 netns 里的 hwsim 射频（hwsim 射频数是 modprobe 时定死的，丢了补不回来），
  # 所以先把 phy 搬回宿主 netns，起来后由 ensure_wifi_stack 重新注入。
  [ -x /root/g98-wifi-detach.sh ] && /root/g98-wifi-detach.sh "$C" >/dev/null 2>&1 || true
  docker restart "$C" >/dev/null 2>&1 || true
  attach_tcp_keepalive
  local i
  for i in $(seq 1 90); do
    [ "$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ] && break
    sleep 2
  done
}

ensure_media_profiles() {
  # 旧版相机 API（API1：微信人脸验证、扫码）的预览/录像尺寸上限来自
  # media_profiles 的 <VideoEncoderCap maxFrameWidth/maxFrameHeight>；原厂是 1280x720，
  # 小于我们的 1280x960 节点 → getFilteredSizes 返回空 → "generated preview size list
  # is empty!!" (-22) → App 看到 Failed to initialize camera。补丁版放宽到 1920x1440。
  local A=/root/artifacts
  [ -f "$A/media_profiles_V1_0.xml" ] || return 0
  cp_file "$A/media_profiles_V1_0.xml" "/vendor/etc/media_profiles_V1_0.xml" >/dev/null 2>&1 || true
  docker exec "$C" chmod 644 /vendor/etc/media_profiles_V1_0.xml >/dev/null 2>&1 || true
}

ensure_soft_avcenc() {
  # 微信人脸用 NV12 喂 OMX.google.h264.encoder；原厂 SoftAVCEnc 在 NV12 下第一次
  # ive_api_function 就失败，fdv_*.mp4 只有 262B，微信在本地判 Network error（不上传）。
  # 补丁版仅在 bytebuffer NV12 时先转 I420；I420 与 surface/meta 输入路径不变。
  # ctl.restart media.codec 在 redroid 上会被拒绝，只能 kill 后由 init 拉起。
  local A=/root/artifacts
  [ -f "$A/libstagefright_soft_avcenc.so" ] || return 0
  cp_file "$A/libstagefright_soft_avcenc.so" "/vendor/lib/libstagefright_soft_avcenc.so" >/dev/null 2>&1 || true
  docker exec "$C" chmod 644 /vendor/lib/libstagefright_soft_avcenc.so >/dev/null 2>&1 || true
  docker exec "$C" sh -c 'kill $(pidof media.codec) 2>/dev/null' >/dev/null 2>&1 || true
}

ensure_camera_provider() {
  # 13-fuxi-v3 基础镜像里的 provider@2.4-service (md5 90938c54) 仍带旧空实现 HandleImporter，
  # 第 8 帧后 mCirculatingBuffers 悬空会触发 "rejecting invalid output[0] ... (-38)" 致摄像头卡死。
  # 停 provider 后再覆盖，避免运行中拷贝报 ETXTBSY；随后 configure_camera 会统一拉起。
  local SRC=/root/artifacts/android.hardware.camera.provider@2.4-service
  local DST=/vendor/bin/hw/android.hardware.camera.provider@2.4-service
  [ -f "$SRC" ] || return 0
  cp_file "$SRC" "$DST.new" >/dev/null 2>&1 || return 0
  if docker exec "$C" /system/bin/sh -c 'dst=$1; [ -f "$dst" ] && cmp -s "$dst.new" "$dst"' sh "$DST" >/dev/null 2>&1; then
    docker exec "$C" rm -f "$DST.new" >/dev/null 2>&1 || true
    return 0
  fi
  docker exec "$C" setprop ctl.stop vendor.camera-provider-2-4-legacy >/dev/null 2>&1 || true
  sleep 1
  docker exec "$C" /system/bin/sh -c 'dst=$1; chmod 755 "$dst.new" && mv -f "$dst.new" "$dst"' sh "$DST" >/dev/null 2>&1 || true
}

ensure_camera_hal() {
  # androidboot.hardware=mt6983 使 hw_get_module 优先加载 camera.mt6983.so，
  # 同步铺入 camera.mt6983.so 与 camera.redroid.so 避免新建实例回退到基础镜像里的旧 HAL。
  # 随后 configure_camera 会先重启 provider 再重启 cameraserver 加载新 HAL。
  local SRC=/root/artifacts/camera.mt6983.so
  [ -f "$SRC" ] || SRC=/root/artifacts/camera.redroid.so
  [ -f "$SRC" ] || SRC=/root/camera_v7.so
  [ -f "$SRC" ] || return 0
  local DST
  for DST in /vendor/lib64/hw/camera.mt6983.so /vendor/lib64/hw/camera.redroid.so; do
    cp_file "$SRC" "$DST.new" >/dev/null 2>&1 || continue
    docker exec "$C" /system/bin/sh -c '
      set -e
      dst=$1
      if [ -f "$dst" ] && cmp -s "$dst.new" "$dst"; then
        rm -f "$dst.new"
      else
        chmod 644 "$dst.new"
        mv -f "$dst.new" "$dst"
      fi
    ' sh "$DST" >/dev/null 2>&1 || true
  done
}

ensure_thermal_hal() {
  # 替换 AOSP 默认的 android.hardware.thermal@2.0-service.mock（硬编码 "test temperature sensor" 30.8C）。
  # 新二进制动态读取电池温度、热区、/proc/stat 与 cpufreq，上报 MediaTek/Redmi K50 温区名。
  # 热更新阶段同时覆盖 .mtk 与 .mock 路径（使当前容器无需冷重启即可 ctl.restart 生效），
  # 并改写 init .rc 让下次冷重启后进程名也不再出现 mock 字样。
  local SRC=/root/artifacts/android.hardware.thermal@2.0-service.mtk
  [ -f "$SRC" ] || SRC=/root/android.hardware.thermal@2.0-service.mtk
  [ -f "$SRC" ] || return 0
  local MTK=/vendor/bin/hw/android.hardware.thermal@2.0-service.mtk
  local MOCK=/vendor/bin/hw/android.hardware.thermal@2.0-service.mock
  local RC=/vendor/etc/init/android.hardware.thermal@2.0-service.rc
  cp_file "$SRC" "$MTK.new" >/dev/null 2>&1 || return 0
  if docker exec "$C" /system/bin/sh -c '
    mtk=$1; mock=$2
    [ -f "$mtk" ] && cmp -s "$mtk.new" "$mtk" && [ -f "$mock" ] && cmp -s "$mtk.new" "$mock"
  ' sh "$MTK" "$MOCK" >/dev/null 2>&1; then
    docker exec "$C" rm -f "$MTK.new" >/dev/null 2>&1 || true
    return 0
  fi
  docker exec "$C" setprop ctl.stop vendor.thermal-hal-2-0-mock >/dev/null 2>&1 || true
  docker exec "$C" setprop ctl.stop vendor.thermal-hal-2-0 >/dev/null 2>&1 || true
  sleep 1
  docker exec "$C" /system/bin/sh -c '
    set -e
    mtk=$1; mock=$2; rc=$3
    kill $(pidof android.hardware.thermal@2.0-service.mock) 2>/dev/null || true
    kill $(pidof android.hardware.thermal@2.0-service.mtk) 2>/dev/null || true
    chmod 755 "$mtk.new"
    cp -f "$mtk.new" "$mock"
    chmod 755 "$mock"
    mv -f "$mtk.new" "$mtk"
    if [ -f "$rc" ]; then
      sed -i         -e "s#vendor.thermal-hal-2-0-mock#vendor.thermal-hal-2-0#g"         -e "s#android.hardware.thermal@2.0-service.mock#android.hardware.thermal@2.0-service.mtk#g"         "$rc" 2>/dev/null || true
    fi
  ' sh "$MTK" "$MOCK" "$RC" >/dev/null 2>&1 || true
  docker exec "$C" setprop ctl.start vendor.thermal-hal-2-0 >/dev/null 2>&1 || true
  docker exec "$C" setprop ctl.start vendor.thermal-hal-2-0-mock >/dev/null 2>&1 || true
}

ensure_hw_aliases() {
  # ro.hardware.{egl,vulkan}=mali / ro.hardware.gralloc=mt6983 后，hw_get_module 会去找
  # libEGL_mali.so / libGLESv2_mali.so / vulkan.mali.so / gralloc.mt6983.so；
  # 用符号链接指向实际实现，既加载成功，App 读到的硬件名也是 MTK 真机名。
  # 正常镜像里已烤好，这里只是兜底（换底座镜像时不需要重新打包）。
  docker exec "$C" /system/bin/sh -c '
    cd /vendor/lib64 || exit 0
    [ -e egl/libEGL_mesa.so ] && ln -sfn libEGL_mesa.so egl/libEGL_mali.so
    [ -e egl/libGLESv2_mesa.so ] && ln -sfn libGLESv2_mesa.so egl/libGLESv2_mali.so
    [ -e egl/libGLESv1_CM_mesa.so ] && ln -sfn libGLESv1_CM_mesa.so egl/libGLESv1_CM_mali.so
    [ -e hw/vulkan.panfrost.so ] && ln -sfn vulkan.panfrost.so hw/vulkan.mali.so
    [ -e hw/gralloc.g98.so ] && [ ! -e hw/gralloc.mt6983.so ] && cp -f hw/gralloc.g98.so hw/gralloc.mt6983.so
    true
  ' >/dev/null 2>&1 || true
}

ensure_hook_alias() {
  # /system_ext/lib64/libsalespartner_rt.so 会出现在微信进程 maps 里，文件名直接
  # 暴露 "salespartner" 品牌。把真实文件改名为中性的 libmtk_cam_hal_ext.so，
  # 原路径留符号链接，framework 的 dlopen 路径不变，maps 只显示新名字。
  docker exec "$C" /system/bin/sh -c '
    cd /system_ext/lib64 || exit 0
    if [ -f libsalespartner_rt.so ] && [ ! -L libsalespartner_rt.so ]; then
      cp -f libsalespartner_rt.so libmtk_cam_hal_ext.so 2>/dev/null || exit 0
      chmod 644 libmtk_cam_hal_ext.so
      ln -sfn libmtk_cam_hal_ext.so libsalespartner_rt.so
    fi
    true
  ' >/dev/null 2>&1 || true
}

mask_power_supply() {
  # 容器 /sys/class/power_supply 是空的，BatteryManager 全部返回 -2147483648、
  # health HAL 没有电池节点，App 一眼看出是虚拟机。用 bind mount 把一套静态
  # 电池节点盖上去（和 v4l2 一样只影响本容器 mount namespace）。
  local A=/root/artifacts/fake_power_supply
  [ -d "$A/battery" ] || return 0
  docker exec "$C" mkdir -p /data/local/tmp 2>/dev/null || true
  if docker exec "$C" test -d /data/local/tmp/fake_power_supply/battery 2>/dev/null; then
    :
  else
    cp_tree "$A" "/data/local/tmp/fake_power_supply" >/dev/null 2>&1 || return 0
  fi
  docker exec "$C" /system/bin/sh -c '
    [ -d /sys/class/power_supply ] || exit 0
    mkdir -p /data/local/tmp/fake_power_supply/ac /data/local/tmp/fake_power_supply/usb
    [ -f /data/local/tmp/fake_power_supply/ac/type ] || printf "Mains
" > /data/local/tmp/fake_power_supply/ac/type
    [ -f /data/local/tmp/fake_power_supply/ac/online ] || printf "1
" > /data/local/tmp/fake_power_supply/ac/online
    [ -f /data/local/tmp/fake_power_supply/usb/type ] || printf "USB
" > /data/local/tmp/fake_power_supply/usb/type
    [ -f /data/local/tmp/fake_power_supply/usb/online ] || printf "0
" > /data/local/tmp/fake_power_supply/usb/online
    # 若 post-fs-data 已经挂载了 /sys/class/power_supply，不要再叠加第二层 bind mount。
    if ! grep -q " /sys/class/power_supply " /proc/self/mountinfo 2>/dev/null; then
      mount --bind /data/local/tmp/fake_power_supply /sys/class/power_supply 2>/dev/null
    else
      mkdir -p /sys/class/power_supply/ac /sys/class/power_supply/usb
      [ -f /sys/class/power_supply/ac/type ] || printf "Mains
" > /sys/class/power_supply/ac/type
      [ -f /sys/class/power_supply/ac/online ] || printf "1
" > /sys/class/power_supply/ac/online
      [ -f /sys/class/power_supply/usb/type ] || printf "USB
" > /sys/class/power_supply/usb/type
      [ -f /sys/class/power_supply/usb/online ] || printf "0
" > /sys/class/power_supply/usb/online
    fi
    true
  ' >/dev/null 2>&1 || true
}

ensure_fake_battery() {
  # 重启 health HAL 使其重扫带 ac/usb/battery 的 /sys/class/power_supply，再 reset
  # 解除任何旧 mock，让 BatteryService 直接同步真实 sysfs（含动态 voltage_now）。
  docker exec "$C" sh -c '
    setprop ctl.restart vendor.health-default 2>/dev/null || true
    sleep 1
    dumpsys battery reset >/dev/null 2>&1 || true
  ' >/dev/null 2>&1 || true
  docker exec "$C" settings put global battery_saver_constants "advertise_is_enabled=0" >/dev/null 2>&1 || true
}

mask_v4l2_nodes() {
  # /sys/class/video4linux 是全局 sysfs，容器里能看到板子的 RK 硬件解码节点
  # （rkvdec/rk3568-vpu/rk3588-vepu…）。把只含 v4l2loopback 虚拟节点的目录
  # bind 上去：App 枚举摄像头时只看得到 mtk-camN，看不到 Rockchip 节点。
  # /dev 节点保持不动，mediaserver 的硬件解码还能工作。
  docker exec "$C" /system/bin/sh -c '
    mount --bind /sys/devices/virtual/video4linux /sys/class/video4linux 2>/dev/null
    true
  ' >/dev/null 2>&1 || true
}

mask_proc_identity() {
  # /proc/cmdline、/proc/1/cmdline、/proc/version、/proc/cpuinfo 直接暴露板子身份
  # （Armbian UUID 根分区、6.18.x-ophub 内核、Rockchip RK3588）。用 bind mount 把
  # /root/artifacts 下准备好的 MT6983 假文件盖上去，App 读到的是真机信息。
  local A=/root/artifacts f
  for f in fake_version fake_cmdline fake_cpuinfo fake_initcmdline; do
    [ -f "$A/$f" ] || return 0
  done
  docker exec "$C" mkdir -p /data/local/tmp/.sysmeta >/dev/null 2>&1 || true
  for f in fake_version fake_cmdline fake_cpuinfo fake_initcmdline; do
    cp_file "$A/$f" "/data/local/tmp/.sysmeta/$f" >/dev/null 2>&1 || true
  done
  docker exec "$C" /system/bin/sh -c '
    D=/data/local/tmp/.sysmeta
    chmod 444 $D/* 2>/dev/null
    mount --bind $D/fake_version /proc/version 2>/dev/null
    mount --bind $D/fake_cmdline /proc/cmdline 2>/dev/null
    mount --bind $D/fake_cpuinfo /proc/cpuinfo 2>/dev/null
    mount --bind $D/fake_initcmdline /proc/1/cmdline 2>/dev/null
    true
  ' >/dev/null 2>&1 || true
}

configure_camera() {
  # 每台云手机独占一对 v4l2loopback 节点：wx1=video20/21，wx2=22/23 … wx6=30/31。
  # 以前 5 台容器共用 video10/11，任何一台开相机都会和别人抢同一条 v4l2 队列。
  local BP=$((20 + 2 * (N - 1)))
  local FP=$((BP + 1))
  local BN="/dev/video$BP"
  local FN="/dev/video$FP"
  # 所有 v4l2loopback 节点（含尚未启用的实例）都只允许 root:camera(0:1006)
  # 0660；不再有灰名单外的 root:44 0666 回退。普通 untrusted_app 不在
  # camera 补充组，直接 open 节点应按 DAC 拒绝，而不是沿旧的宽权限路径。
  local VGID=1006 VMODE=660
  if ! systemctl is-active --quiet g98-camd; then
    systemctl start g98-camidle.service >/dev/null 2>&1 || true
  fi
  echo 0 > /sys/module/v4l2loopback/parameters/debug 2>/dev/null || true
  for d in "$BN" "$FN"; do
    if [ -e "$d" ]; then chown 0:$VGID "$d"; chmod $VMODE "$d"; fi
  done
  # Wait for the producer to lock 640x480 YU12 before setting keep_format.
  for i in $(seq 1 20); do
    if grep -q 'YU12:' "/sys/devices/virtual/video4linux/video$BP/format" 2>/dev/null; then
      break
    fi
    sleep 0.5
  done
  /root/keepf "$BN" 1 >/dev/null 2>&1 || true
  /root/keepf "$FN" 1 >/dev/null 2>&1 || true
  # provider/cameraserver 已有补充组 1006；普通 App 不在该组。
  docker exec "$C" chown 0:$VGID "$BN" "$FN" >/dev/null 2>&1 || true
  docker exec "$C" chmod $VMODE "$BN" "$FN" >/dev/null 2>&1 || true
  # 容器 /dev 是独立 tmpfs，宿主机 devtmpfs 里的节点不会自动出现；缺节点时
  # Camera HAL 打不开 /dev/videoNN，provider 会枚举出 0 个摄像头（wx3/wx4/wx5 就这样）。
  # 未分配给本实例的 30/31 也可能以旧 root:44/0666 出现在容器 /dev；容器
  # 节点是启动时独立创建的，宿主改权限不会同步进来，因此这里一并收口。
  docker exec "$C" sh -c "for n in $BP $FP 30 31; do [ -c /dev/video\$n ] || continue; chown 0:$VGID /dev/video\$n; chmod $VMODE /dev/video\$n; done" >/dev/null 2>&1 || true
  # HAL 按该属性决定用哪一对节点（见 v4l2_camera_hal.cpp 的 vendor.camera.mtk_cam.nodes）
  docker exec "$C" setprop vendor.camera.mtk_cam.nodes "$BN,$FN" >/dev/null 2>&1 || true
  # Android system property 不跨 docker restart；把同一绑定写入 /data，供新 HAL
  # 在属性为空时读取。写入失败不影响本次启动，adopt 会重新设置属性。
  docker exec "$C" sh -c 'umask 022; printf "%s\n" "$1" > /data/local/tmp/.g98_cam_nodes.tmp && chmod 644 /data/local/tmp/.g98_cam_nodes.tmp && mv -f /data/local/tmp/.g98_cam_nodes.tmp /data/local/tmp/.g98_cam_nodes' sh "$BN,$FN" >/dev/null 2>&1 || true
  docker exec "$C" setprop ctl.stop vendor.camera-provider-2-7-ext >/dev/null 2>&1 || true
  # The legacy provider must be restarted once after keep_format.  A plain
  # ctl.start leaves a stale HAL and Camera2 fails preview stream setup.
  # 顺序同 g98-camd-adopt.sh：先重启 provider，间隔 2 秒再重启 cameraserver，
  # 避免 cameraserver 持有旧 HAL/旧元数据缓存。
  docker exec "$C" setprop ctl.restart vendor.camera-provider-2-4-legacy >/dev/null 2>&1 || true
  sleep 2
  docker exec "$C" setprop ctl.restart cameraserver >/dev/null 2>&1 || true
  sleep 1
}
geo_default() {
  # 默认定位：跟随板子当前所在位置（出口 IP 城市），人为改过就保留人为坐标。
  token=$(cat /etc/g98/cloudphone.token 2>/dev/null || echo "")
  [ -n "$token" ] || return 0
  for i in $(seq 1 60); do
    st=$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r')
    [ "$st" = "1" ] && break
    sleep 2
  done
  if docker exec "$C" test -f /data/local/tmp/g98_gnss_manual 2>/dev/null; then
    echo "$C geo: manual override kept" >> /var/log/g98-geo.log
    return 0
  fi
  out=$(curl -s -m 12 -X POST -H "Content-Type: application/json" -H "Cookie: g98k=$token" -d "{\"name\":\"$C\"}" http://127.0.0.1:8099/api/location/self 2>/dev/null)
  echo "$(date '+%F %T') $C geo-default $out" >> /var/log/g98-geo.log
}

start_touch() {
  if [ -f /etc/systemd/system/g98-wx-touchd@.service ]; then
    systemctl start --no-block "g98-wx-touchd@$N.service" >/dev/null 2>&1 || true
  fi
}

# Keep WeChat and the salespartner probe components alive across Doze/standby.
# Must never force-stop or restart the container here.
# Keep logd from being flooded by camera/v4l2 driver printk spam.
mute_noisy_logs() {
  for tag in V4L2Wrapper V4L2MetadataFactory V4L2Camera Metadata Camera; do
    docker exec "$C" setprop log.tag.$tag SUPPRESS >/dev/null 2>&1 || true
  done
  docker exec "$C" sh -c 'echo 1 > /proc/sys/kernel/printk' >/dev/null 2>&1 || true
}

harden_keepalive() {
  for p in com.tencent.mm com.salespartner.workphone.agent com.salespartner.workphone.wechatprobe; do
    docker exec "$C" cmd deviceidle whitelist +"$p" >/dev/null 2>&1 || true
    docker exec "$C" cmd appops set "$p" RUN_IN_BACKGROUND allow >/dev/null 2>&1 || true
    docker exec "$C" cmd appops set "$p" RUN_ANY_IN_BACKGROUND allow >/dev/null 2>&1 || true
    docker exec "$C" am set-standby-bucket "$p" active >/dev/null 2>&1 || true
  done
  docker exec "$C" settings put global settings_enable_monitor_phantom_procs false >/dev/null 2>&1 || true
  docker exec "$C" device_config put activity_manager max_phantom_processes 2147483647 >/dev/null 2>&1 || true
  docker exec "$C" device_config put activity_manager_native_boot max_phantom_processes 2147483647 >/dev/null 2>&1 || true
}
sanitize_container() {
  # 容器内清掉 redroid 品牌残留 + 统一 7 分区 build.prop 与设备标识 + 遮蔽容器特征（幂等）。
  # 目的：让微信/第三方 App 看到的设备指纹与当前目标机型（默认 Redmi K50 / rubens）完全一致，且不暴露 redroid 字样。
  docker exec "$C" sh -c '
    set -e
    for f in /vendor/etc/init/redroid.legacy.rc /vendor/etc/init/redroid.omx.rc \
             /vendor/etc/init/redroid.c2.rc /vendor/etc/init/init.redroid.rc \
             /vendor/etc/init/vncserver.rc /vendor/etc/init/uinputd.rc \
             /vendor/bin/vncserver /vendor/bin/uinputd /vendor/bin/redroid.c2.sh; do
      rm -f "$f" 2>/dev/null || true
    done
    for h in hwcomposer gralloc camera; do
      for d in /vendor/lib64/hw /vendor/lib/hw; do
        rm -f "$d/$h.redroid.so" 2>/dev/null || true
      done
    done
    if [ -f /vendor/etc/hwdata/amdgpu.ids.redroid ] && [ ! -f /vendor/etc/hwdata/amdgpu.ids ]; then
      mv /vendor/etc/hwdata/amdgpu.ids.redroid /vendor/etc/hwdata/amdgpu.ids 2>/dev/null || true
    fi
    if [ -f /vendor/bin/post-fs-data.redroid.sh ]; then mv /vendor/bin/post-fs-data.redroid.sh /vendor/bin/post-fs-data.vm.sh; fi
    chmod 755 /vendor/bin/post-fs-data.vm.sh 2>/dev/null || true
    if [ -f /vendor/etc/init/redroid.common.rc ]; then
      sed -i "s#post-fs-data.redroid.sh#post-fs-data.vm.sh#g" /vendor/etc/init/redroid.common.rc || true
      sed -i "s#redroid#rdsys#g" /vendor/etc/init/redroid.common.rc || true
      mv /vendor/etc/init/redroid.common.rc /vendor/etc/init/vm.common.rc 2>/dev/null || true
    fi
    if [ -f /vendor/etc/permissions/redroid-removed-permissions.xml ]; then
      mv /vendor/etc/permissions/redroid-removed-permissions.xml /vendor/etc/permissions/oem-removed-permissions.xml 2>/dev/null || true
    fi
    P_BRAND=$1; P_MFR=$2; P_DEV=$3; P_NAME=$4; P_MODEL=$5; P_FLAVOR=$6; P_FP=$7; P_PLAT=$8; P_BID=$9; shift 9; P_BINC=$1
    for B in /system/build.prop /vendor/build.prop /odm/etc/build.prop /product/etc/build.prop /system_ext/etc/build.prop /vendor_dlkm/etc/build.prop /vendor/odm_dlkm/etc/build.prop; do
      [ -f "$B" ] || continue
      # Use # delimiter (not pipe) because toybox sed treats pipe inside ERE alternation as delimiter termination.
      sed -i -E \
        -e "s#^(ro\.product\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.brand=).*#\1$P_BRAND#" \
        -e "s#^(ro\.product\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.manufacturer=).*#\1$P_MFR#" \
        -e "s#^(ro\.product\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.device=).*#\1$P_DEV#" \
        -e "s#^(ro\.product\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.name=).*#\1$P_NAME#" \
        -e "s#^(ro\.product\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.model=).*#\1$P_MODEL#" \
        -e "s#^(ro\.product\.brand=).*#\1$P_BRAND#" \
        -e "s#^(ro\.product\.manufacturer=).*#\1$P_MFR#" \
        -e "s#^(ro\.product\.(device|name|board)=).*#\1$P_DEV#" \
        -e "s#^(ro\.product\.model=).*#\1$P_MODEL#" \
        -e "s#^(ro\.board\.platform=).*#\1$P_PLAT#" \
        -e "s#^(ro\.build\.flavor=).*#\1$P_FLAVOR#" \
        -e "s#^(ro\.build\.product=).*#\1$P_DEV#" \
        -e "s#^(ro\.build\.description=).*#\1$P_FLAVOR 13 $P_BID $P_BINC release-keys#" \
        -e "s#^(ro\.build\.display\.id=).*#\1$P_FLAVOR 13 $P_BID $P_BINC release-keys#" \
        -e "s#^(ro\.build\.id=).*#\1$P_BID#" \
        -e "s#^(ro\.build\.version\.incremental=).*#\1$P_BINC#" \
        -e "s#^(ro\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.build\.id=).*#\1$P_BID#" \
        -e "s#^(ro\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.build\.version\.incremental=).*#\1$P_BINC#" \
        -e "s#^(ro\.(system|vendor|odm|product|system_ext|vendor_dlkm|odm_dlkm)\.build\.fingerprint=).*#\1$P_FP#" \
        -e "s#^(ro\.build\.fingerprint=).*#\1$P_FP#" \
        "$B" 2>/dev/null || true
    done
    true
  ' sh "$BRAND" "$MANUFACTURER" "$DEVICE" "$NAME" "$MODEL" "$FLAVOR" "$FP" "$PLATFORM" "$BUILD_ID" "$BUILD_INC" || true

  # 早期电池种子：post-fs-data 阶段（healthd 启动前）把静态电池节点 bind 到
  # /sys/class/power_supply。这样即使容器被直接 docker restart（不经过本脚本），
  # healthd 也不会报 No battery devices found，避免 boot_completed 后
  # system_server 触发 sys.powerctl=shutdown,battery。
  docker exec "$C" mkdir -p /system/etc/oem 2>/dev/null || true
  if [ -d /root/artifacts/fake_power_supply/battery ] && ! docker exec "$C" test -d /system/etc/oem/fake_power_supply/battery 2>/dev/null; then
    cp_tree /root/artifacts/fake_power_supply "/system/etc/oem/fake_power_supply" >/dev/null 2>&1 || true
  fi
  docker exec "$C" sh -c 'if [ -f /vendor/bin/post-fs-data.vm.sh ]; then sed -i "s#/system/etc/g98/fake_power_supply#/system/etc/oem/fake_power_supply#g; s#G98 early battery seed#early battery seed#g" /vendor/bin/post-fs-data.vm.sh 2>/dev/null || true; fi; if [ -f /vendor/bin/post-fs-data.vm.sh ] && ! grep -q "early battery seed" /vendor/bin/post-fs-data.vm.sh 2>/dev/null; then printf "\n# early battery seed: healthd starts during boot and would otherwise see No battery devices found, then system_server shuts down with shutdown,battery.\nif [ -d /system/etc/oem/fake_power_supply/battery ]; then\n  mount --bind /system/etc/oem/fake_power_supply /sys/class/power_supply 2>/dev/null\nfi\n" >> /vendor/bin/post-fs-data.vm.sh; fi' 2>/dev/null || true

  # 主机名不能用容器名（wx1/wx2 一眼露馅）。每台持久随机 android-<8hex>。
  HN="$(docker exec "$C" sh -c 'cat /data/local/tmp/.sysmeta/hostname 2>/dev/null' 2>/dev/null | tr -d '\r\n' || true)"
  case "$HN" in
    ""|"$C"|localhost)
      HN="android-$(docker exec "$C" sh -c 'od -An -N4 -tx1 /dev/urandom 2>/dev/null | tr -d " \n"' 2>/dev/null)"
      docker exec "$C" sh -c "mkdir -p /data/local/tmp/.sysmeta; printf '%s' '$HN' > /data/local/tmp/.sysmeta/hostname" >/dev/null 2>&1 || true
      ;;
  esac
  docker exec "$C" hostname "$HN" 2>/dev/null || true
  docker exec "$C" setprop net.hostname "$HN" 2>/dev/null || true
  docker exec "$C" sh -c '
    # ro.* 属性在运行时 setprop 会静默失败（init 只接受一次写入、且 ro 段在 boot 后
    # 是只读的），必须写进 build.prop 才有值。这三条是风控 id.integrity 的判定依据：
    # 缺 keystore/keymint/TEE 任一，国行机型也会被判成"密钥证明不可用"。
    # 注意：build.prop 只在下次 boot 生效，所以这里写完由 ensure_sensors 的 restart 兜住。
    B=/vendor/build.prop
    grep -q "^ro.hardware.keystore=" "$B" 2>/dev/null || printf "ro.hardware.keystore=keymaster-4.1\n" >> "$B"
    grep -q "^ro.boot.keymint="     "$B" 2>/dev/null || printf "ro.boot.keymint=keymint\n" >> "$B"
    grep -q "^ro.hardware.tee="     "$B" 2>/dev/null || printf "ro.hardware.tee=trustonic\n" >> "$B"
    rm -f /.dockerenv
    M=/data/local/tmp/.sysmeta
    mkdir -p "$M/block" "$M/selinux"
    [ -s "$M/boot_id" ] || cat /proc/sys/kernel/random/uuid > "$M/boot_id"
    mount --bind "$M/boot_id" /proc/sys/kernel/random/boot_id 2>/dev/null || true
    for n in $(ls /sys/block); do
      case "$n" in loop*|ram*|zram*) ln -sf /sys/devices/virtual/block/$n "$M/block/$n" 2>/dev/null || true;; esac
    done
    mount --bind "$M/block" /sys/block 2>/dev/null || true
    printf "1\n" > "$M/selinux/enforce"
    if ! grep -q " /sys/fs/selinux/enforce " /proc/self/mountinfo 2>/dev/null; then
      mount --bind "$M/selinux/enforce" /sys/fs/selinux/enforce 2>/dev/null || true
    fi
    # 若旧版曾把 8KB 全零假文件盖在 /sys/fs/selinux/policy 上，卸载它以露出宿主机加载的真实 SELinux 二进制策略（含 f97cff8c 魔数）。
    if grep -q " /sys/fs/selinux/policy " /proc/self/mountinfo 2>/dev/null; then
      umount /sys/fs/selinux/policy 2>/dev/null || true
    fi
    rm -f "$M/selinux/policy" 2>/dev/null || true
    # Trigger selinuxfs policy read once so kernel updates inode i_size (646633B) instead of reporting 0 to stat()/File.length()
    head -c 4 /sys/fs/selinux/policy >/dev/null 2>&1 || true

    # 遮蔽设备树 model / compatible，避免暴露 "BDY G98" / "rockchip,rk3588"
    P_DT_MODEL=$1; P_DEV=$2; P_DT_SOC=$3
    mkdir -p "$M/dt"
    printf "%s\0" "$P_DT_MODEL" > "$M/dt/model"
    printf "xiaomi,%s\0%s\0" "$P_DEV" "$P_DT_SOC" > "$M/dt/compatible"
    chmod 444 "$M/dt/model" "$M/dt/compatible"
    if [ -e /sys/firmware/devicetree/base/model ] && ! grep -q " /sys/firmware/devicetree/base/model " /proc/self/mountinfo 2>/dev/null; then
      mount --bind "$M/dt/model" /sys/firmware/devicetree/base/model 2>/dev/null || true
    fi
    if [ -e /sys/firmware/devicetree/base/compatible ] && ! grep -q " /sys/firmware/devicetree/base/compatible " /proc/self/mountinfo 2>/dev/null; then
      mount --bind "$M/dt/compatible" /sys/firmware/devicetree/base/compatible 2>/dev/null || true
    fi

    # 清理桌面/Mesa panfrost Vulkan ICD 描述（Android 走 /vendor/lib64/hw/vulkan.mali.so），
    # 同时清理旧版残留 /system/etc/g98 与意外 core dump。
    # 若 /sys/class/power_supply 仍 bind 在旧 /system/etc/g98/fake_power_supply 上，
    # 必须先切到 /system/etc/oem/fake_power_supply 再删 /system/etc/g98，否则 mount 变 //deleted 导致电池归 0 关机。
    rm -f /vendor/etc/vulkan/icd.d/panfrost_icd.armv8.json 2>/dev/null || true
    if grep -q "/system/etc/g98/fake_power_supply" /proc/self/mountinfo 2>/dev/null && [ -d /system/etc/oem/fake_power_supply/battery ]; then
      mount --bind /system/etc/oem/fake_power_supply /sys/class/power_supply 2>/dev/null || true
    fi
    mkdir -p "$M/empty_hwsim"
    if [ -d /sys/module/mac80211_hwsim ] && ! grep -q " /sys/module/mac80211_hwsim " /proc/self/mountinfo 2>/dev/null; then
      mount --bind "$M/empty_hwsim" /sys/module/mac80211_hwsim 2>/dev/null || true
    fi
    rm -rf /system/etc/g98 2>/dev/null || true
    rm -f /core.* 2>/dev/null || true
    # 伪文件重建（proc 长度=0 / sysfs 整页 / 挂载源 tmpfs / sys/block 有真名目录）
    [ -x /vendor/bin/hw/mtk-nodegen ] && /vendor/bin/hw/mtk-nodegen >/dev/null 2>&1 || true
    true
  ' sh "$DT_MODEL" "$DEVICE" "$DT_COMPAT_SOC" || true

  # 把全部系统级伪装（boot_id、DT、proc、selinux/enforce、/sys/block、/.dockerenv、hostname、video4linux）
  # 同步写入 /vendor/bin/post-fs-data.vm.sh，确保下次重启/docker restart 时在 Zygote 和微信启动之前就已生效，
  # 彻底消除 BOOT_COMPLETED 后微信裸奔 18 秒读到宿主机 boot_id / BDY G98 触发 AccountExpiredUI 的竞态。
  docker exec "$C" /system/bin/sh -c '
    P=/vendor/bin/post-fs-data.vm.sh
    [ -f "$P" ] || exit 0
    if grep -q "early identity seed" "$P" 2>/dev/null; then
      exit 0
    fi
    cat <<'"'"'EOF'"'"' >> "$P"

# early identity seed: bind-mount persistent device identity before Zygote/apps start
M=/data/local/tmp/.sysmeta
rm -f /.dockerenv 2>/dev/null
if [ -s "$M/hostname" ]; then
  HN=$(cat "$M/hostname" 2>/dev/null)
  [ -n "$HN" ] && hostname "$HN" 2>/dev/null
  [ -n "$HN" ] && setprop net.hostname "$HN" 2>/dev/null
fi
[ -s "$M/boot_id" ] && mount --bind "$M/boot_id" /proc/sys/kernel/random/boot_id 2>/dev/null
[ -f "$M/fake_version" ] && mount --bind "$M/fake_version" /proc/version 2>/dev/null
[ -f "$M/fake_cmdline" ] && mount --bind "$M/fake_cmdline" /proc/cmdline 2>/dev/null
[ -f "$M/fake_cpuinfo" ] && mount --bind "$M/fake_cpuinfo" /proc/cpuinfo 2>/dev/null
[ -f "$M/fake_initcmdline" ] && mount --bind "$M/fake_initcmdline" /proc/1/cmdline 2>/dev/null
[ -d "$M/block" ] && mount --bind "$M/block" /sys/block 2>/dev/null
[ -f "$M/selinux/enforce" ] && mount --bind "$M/selinux/enforce" /sys/fs/selinux/enforce 2>/dev/null
head -c 4 /sys/fs/selinux/policy >/dev/null 2>&1 || true
[ -f "$M/dt/model" ] && [ -e /sys/firmware/devicetree/base/model ] && mount --bind "$M/dt/model" /sys/firmware/devicetree/base/model 2>/dev/null
[ -f "$M/dt/compatible" ] && [ -e /sys/firmware/devicetree/base/compatible ] && mount --bind "$M/dt/compatible" /sys/firmware/devicetree/base/compatible 2>/dev/null
[ -d /sys/devices/virtual/video4linux ] && mount --bind /sys/devices/virtual/video4linux /sys/class/video4linux 2>/dev/null
[ -d "$M/empty_hwsim" ] && [ -d /sys/module/mac80211_hwsim ] && mount --bind "$M/empty_hwsim" /sys/module/mac80211_hwsim 2>/dev/null
EOF
  ' >/dev/null 2>&1 || true
  # 已写入旧版 early identity seed 的容器增量补一条 mac80211_hwsim 遮蔽
  docker exec "$C" /system/bin/sh -c '
    P=/vendor/bin/post-fs-data.vm.sh
    [ -f "$P" ] || exit 0
    if ! grep -q "empty_hwsim" "$P" 2>/dev/null; then
      printf "\n[ -d /data/local/tmp/.sysmeta/empty_hwsim ] && [ -d /sys/module/mac80211_hwsim ] && mount --bind /data/local/tmp/.sysmeta/empty_hwsim /sys/module/mac80211_hwsim 2>/dev/null\n" >> "$P"
    fi
  ' >/dev/null 2>&1 || true

  # 同步写入国内 DNS 种子（对已存在的老容器，ipconfigstore 默认写 8.8.8.8，在 post-fs-data 阶段改写为 223.5.5.5 + 119.29.29.29）
  docker exec "$C" /system/bin/sh -c '
    P=/vendor/bin/post-fs-data.vm.sh
    [ -f "$P" ] || exit 0
    if grep -q "domestic dns seed" "$P" 2>/dev/null; then
      exit 0
    fi
    cat <<'"'"'EOF'"'"' >> "$P"

# domestic dns seed: replace ipconfigstore default 8.8.8.8 with 223.5.5.5 + 119.29.29.29
F=/data/misc/ethernet/ipconfig.txt
if [ -f "$F" ] && grep -q "8.8.8.8" "$F" 2>/dev/null; then
  SZ=$(wc -c < "$F" 2>/dev/null | tr -d " \r\n")
  if [ -n "$SZ" ] && [ "$SZ" -gt 40 ]; then
    PRE=$((SZ - 29))
    {
      dd if="$F" bs=1 count="$PRE" 2>/dev/null
      printf "\000\003dns\000\011223.5.5.5\000\003dns\000\014119.29.29.29\000\002id\000\004eth0\000\003eos"
    } > "$F.new" && chown system:system "$F.new" && chmod 600 "$F.new" && mv -f "$F.new" "$F"
    rm -f /data/misc/apexdata/com.android.tethering/misc/ethernet/ipconfig.txt 2>/dev/null
  fi
fi
EOF
  ' >/dev/null 2>&1 || true

  # 透传宿主机 /run/cam_ts（只读）到容器 /data/local/tmp/.cam_ts，供 Camera HAL 读取 camd 发布的真实采集时间戳。
  # 新建容器已在 docker run 中挂载；已存在的旧容器通过 open_tree + setns + move_mount 热挂，无需重建容器。
  mkdir -p /run/cam_ts && chmod 755 /run/cam_ts 2>/dev/null || true
  if ! docker exec "$C" sh -c 'grep -q " /data/local/tmp/.cam_ts " /proc/self/mountinfo' 2>/dev/null; then
    local PID
    PID=$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null || true)
    if [ -n "$PID" ] && [ "$PID" != "0" ]; then
      docker exec "$C" sh -c 'mkdir -p /data/local/tmp/.cam_ts && chmod 755 /data/local/tmp/.cam_ts' 2>/dev/null || true
      python3 - "$PID" <<'PY' >/dev/null 2>&1 || true
import ctypes, os, sys
pid = sys.argv[1]
libc = ctypes.CDLL("libc.so.6", use_errno=True)
tree_fd = libc.syscall(428, -100, b"/run/cam_ts", 1 | 0o2000000)
if tree_fd < 0:
    sys.exit(1)
ns_fd = os.open(f"/proc/{pid}/ns/mnt", os.O_RDONLY)
try:
    if libc.setns(ns_fd, 0x00020000) != 0:
        sys.exit(1)
    libc.umount2(b"/data/local/tmp/.cam_ts", 2)
    if libc.syscall(429, tree_fd, b"", -100, b"/data/local/tmp/.cam_ts", 0x4) != 0:
        sys.exit(1)
    libc.mount(None, b"/data/local/tmp/.cam_ts", None, 4096 | 32 | 1, None)
finally:
    os.close(ns_fd)
    os.close(tree_fd)
PY
    fi
  fi
}

ensure_wifi_stack() {
  # 部署 AOSP 33 原生 AIDL wpa_supplicant + libwifi-hal.so + 传递依赖库（均归档在 /root/artifacts/wifi-aosp33/）
  # 幂等：文件存在且尺寸匹配时零拷贝，仅首次接入时写入 /vendor。
  local SRC=/root/artifacts/wifi-aosp33
  [ -d "$SRC" ] || return 0
  [ -f "$SRC/wpa_supplicant" ] || return 0
  local NEED=0
  if ! docker exec "$C" test -x /vendor/bin/hw/wpa_supplicant 2>/dev/null; then
    NEED=1
  elif ! docker exec "$C" test -f /vendor/etc/init/wpa_supplicant.rc 2>/dev/null; then
    NEED=1
  elif ! docker exec "$C" test -f /vendor/etc/vintf/manifest/android.hardware.wifi.supplicant.xml 2>/dev/null; then
    NEED=1
  fi
  if [ "$NEED" = "1" ]; then
    docker exec "$C" mkdir -p /vendor/bin/hw /vendor/etc/wifi /vendor/etc/vintf/manifest /vendor/etc/init /vendor/lib64 2>/dev/null || true
    cp_file "$SRC/wpa_supplicant" "/vendor/bin/hw/wpa_supplicant" >/dev/null
    cp_file "$SRC/libwifi-hal.so" "/vendor/lib64/libwifi-hal.so" >/dev/null
    cp_file "$SRC/wpa_supplicant.conf" "/vendor/etc/wifi/wpa_supplicant.conf" >/dev/null
    cp_file "$SRC/android.hardware.wifi.supplicant.xml" "/vendor/etc/vintf/manifest/android.hardware.wifi.supplicant.xml" >/dev/null
    for so in libkeystore-wifi-hidl.so libkeystore-engine-wifi-hidl.so android.system.wifi.keystore@1.0.so android.system.keystore2-V1-ndk.so android.hardware.security.keymint-V1-ndk.so; do
      [ -f "$SRC/$so" ] && cp_file "$SRC/$so" "/vendor/lib64/$so" >/dev/null
    done
    docker exec "$C" sh -c '
      chmod 755 /vendor/bin/hw/wpa_supplicant
      chmod 644 /vendor/lib64/libwifi-hal.so /vendor/etc/wifi/wpa_supplicant.conf /vendor/etc/vintf/manifest/android.hardware.wifi.supplicant.xml
      chmod 644 /vendor/lib64/libkeystore-wifi-hidl.so /vendor/lib64/libkeystore-engine-wifi-hidl.so /vendor/lib64/android.system.wifi.keystore@1.0.so /vendor/lib64/android.system.keystore2-V1-ndk.so /vendor/lib64/android.hardware.security.keymint-V1-ndk.so 2>/dev/null || true
      cat > /vendor/etc/init/wpa_supplicant.rc <<EOF
service wpa_supplicant /vendor/bin/hw/wpa_supplicant -Dnl80211 -iwlan0 -c/vendor/etc/wifi/wpa_supplicant.conf -g@android:wpa_wlan0
    interface aidl android.hardware.wifi.supplicant.ISupplicant/default
    socket wpa_wlan0 dgram 660 wifi wifi
    group system wifi inet
    oneshot
    disabled
EOF
      chmod 644 /vendor/etc/init/wpa_supplicant.rc
      mkdir -p /data/vendor/wifi/wpa/sockets
      chown -R wifi:wifi /data/vendor/wifi 2>/dev/null || true
      chmod 770 /data/vendor/wifi /data/vendor/wifi/wpa /data/vendor/wifi/wpa/sockets 2>/dev/null || true
    ' >/dev/null 2>&1 || true
    # 重启 wifi HAL 以便载入新的 libwifi-hal.so（非 stub）
    docker exec "$C" setprop ctl.restart vendor.wifi_hal_legacy >/dev/null 2>&1 || true
  fi
  if [ -x /root/g98-wifi-attach.sh ] && systemctl is-active --quiet g98-wifi-ap 2>/dev/null; then
    /root/g98-wifi-attach.sh "$C" || true
  fi
}

ensure_virtual_identity() {
  # 每台容器独有的 SIM 身份 + Wi-Fi 人格（见 docs/G98-虚拟SIM与WiFi环境.md 第 3 节）：
  #   /data/vendor/radio/modem.prop  -> atmodemd 读（ICCID/IMSI/IMEI/MSISDN；真机 modem 状态也在这）
  #   /data/local/tmp/g98-wifi.prop  -> 家宽 AP 与连接用（SSID/PSK/BSSID/信道/RSSI/邻居位）
  #   persist.vendor.radio.iccid     -> framework 的 smali 补丁读（否则 ICCID 回退到默认常量，
  #                                     五台又变成同一张卡）
  # 三个脚本都幂等：文件/属性已存在就复用，所以同机身份稳定、跨机不同。
  [ -x /root/sim-identity.sh ]  && /root/sim-identity.sh  "$C" >/dev/null 2>&1 || true
  [ -x /root/g98-wifi-identity.sh ] && /root/g98-wifi-identity.sh "$C" >/dev/null 2>&1 || true
  local IC
  # 注意路径必须是 /data/vendor/radio/modem.prop（sim-identity.sh 生成的位置）。旧版本这里
  # 写的是 /data/local/tmp/modem.prop，docker exec 直接返回非 0，在 set -e 下会让整个
  # wx-start.sh 在这一步静默退出 —— 后面的 ensure_wifi_stack 就再也不会跑，症状恰恰是
  # 容器里 /vendor/etc/wifi 与 wpa_supplicant 全缺、Wi-Fi 打不开。命令后必须兜住失败。
  IC=$(docker exec "$C" sed -n "s/^iccid=//p" /data/vendor/radio/modem.prop 2>/dev/null | tr -d "\r" | head -n1 || true)
  if [ -n "${IC:-}" ]; then
    if [ "$(docker exec "$C" getprop persist.vendor.radio.iccid 2>/dev/null | tr -d "\r")" != "$IC" ]; then
      docker exec "$C" setprop persist.vendor.radio.iccid "$IC" >/dev/null 2>&1 || true
    fi
  fi
}

attach_tcp_keepalive() {
  # 通过宿主机 cgroup/sock_ops BPF 对容器全部出站 TCP 自动开启 SO_KEEPALIVE (idle=30s, intvl=15s, cnt=4)，
  # 同时下调容器 netns tcp_keepalive_* sysctl，避免上游 NAT/CGNAT 在 <210s 回收映射导致微信 Mars 长连周期断线。
  local CID CG PID
  CID=$(docker inspect -f '{{.Id}}' "$C" 2>/dev/null || true)
  PID=$(docker inspect -f '{{.State.Pid}}' "$C" 2>/dev/null || true)
  if [ -n "$PID" ] && [ "$PID" != "0" ]; then
    nsenter -t "$PID" -n sh -c '
      echo 30 > /proc/sys/net/ipv4/tcp_keepalive_time 2>/dev/null || true
      echo 15 > /proc/sys/net/ipv4/tcp_keepalive_intvl 2>/dev/null || true
      echo 4  > /proc/sys/net/ipv4/tcp_keepalive_probes 2>/dev/null || true
    ' >/dev/null 2>&1 || true
  fi
  if [ -x /usr/local/bin/g98-tcp-keepalive ] && [ -n "$CID" ]; then
    for CG in "/sys/fs/cgroup/system.slice/docker-$CID.scope" "/sys/fs/cgroup/docker/$CID"; do
      if [ -d "$CG" ]; then
        /usr/local/bin/g98-tcp-keepalive "$CG" 30 15 4 >/dev/null 2>&1 || true
        break
      fi
    done
  fi
}

ensure_locked_hal() {
  # 锁定镜像把传感器 HAL 拆成两半：launcher 与 init rc 在只读系统分区里，
  # dex 与 SENC 轨迹在 /data/local/hal。数据盘被清空后（新建/简单清理），
  # 系统分区那半仍指向 /data/local/hal，init 启动 sensors-hal-mtk 时找不到类，
  # isensors 服务缺席，system_server 同步等待 ISensors 卡死，
  # sys.boot_completed 永远为空（实测 wx4）。必须在等开机之前把数据盘这半补回来。
  local D SRC cand alt f
  D=${G98_SERVE_ROOT:-/srv/vmdata}/$C
  SRC=${G98_HAL_SRC:-/srv/redroid/hal}
  if [ ! -s "$SRC/sensors-hal.dex" ] || [ ! -s "$SRC/sensors_trace.bin.gz" ]; then
    SRC=
    for cand in wx1 wx2 wx3 wx4 wx5; do
      [ "$cand" = "$C" ] && continue
      alt=${G98_SERVE_ROOT:-/srv/vmdata}/$cand/local/hal
      if [ -s "$alt/sensors-hal.dex" ] && [ -s "$alt/sensors_trace.bin.gz" ]; then
        SRC=$alt
        break
      fi
    done
  fi
  [ -n "$SRC" ] || { echo "$C sensor hal source missing" >&2; exit 1; }
  mkdir -p "$D/local/hal"
  for f in sensors-hal.dex sensors_trace.bin.gz; do
    cp -f "$SRC/$f" "$D/local/hal/$f"
    chmod 644 "$D/local/hal/$f"
  done
  chown root:root "$D/local/hal" "$D/local/hal/sensors-hal.dex" "$D/local/hal/sensors_trace.bin.gz" 2>/dev/null || true
  echo "$C sensor hal restored from $SRC" >> /var/log/g98-wx-start.log
}

ensure_boot_props() {
  # /data/property/persistent_properties 是 Android 13 的持久属性存储（protobuf，
  # 每条记录 0a <len> 包一层 0a <klen> KEY 12 <vlen> VALUE）。首次开机时 system_server
  # 从这里取 persist.sys.locale 决定系统语言；等到 boot_completed 之后再 setprop，
  # 只改了属性、改不动已经渲染的系统 UI——数据盘被清空后（新建 / 简单清理 / 深度重建）
  # 必须再重启一次才变中文，那时用户已经看到英文首屏了。所以在容器启动前先把这两条写进
  # 属性文件，让第一帧就是中文。已有 locale 的实例直接跳过，不覆盖运行期改过的设置。
  local D SRC_F
  D=${G98_SERVE_ROOT:-/srv/vmdata}/$C/property
  SRC_F=$D/persistent_properties
  if [ -s "$SRC_F" ] && grep -aq 'persist\.sys\.locale' "$SRC_F"; then
    return 0
  fi
  mkdir -p "$D"
  chmod 700 "$D" 2>/dev/null || true
  printf '\x0a\x1b\x0a\x12persist.sys.locale\x12\x05zh-CN\x0a\x25\x0a\x14persist.sys.timezone\x12\x0dAsia/Shanghai' > "$SRC_F"
  chmod 600 "$SRC_F" 2>/dev/null || true
  chown root:root "$SRC_F" 2>/dev/null || true
  echo "$C boot props seeded (locale=zh-CN tz=Asia/Shanghai)" >> /var/log/g98-wx-start.log
}

ensure_bt_disabled() {
  # 容器里没有蓝牙控制器，bluetooth 栈启动时 alarm 子系统拿不到 timerfd，
  # alarm.cc(170) Check failed 后 SIGABRT，system_server 立刻再拉起、再崩，
  # 桌面反复弹「蓝牙屡次停止运行」。关 bluetooth_on 开关没用（崩溃发生在开关读取之前），
  # 只能把蓝牙应用包整个禁用。办公机不用蓝牙，代价是有业务依赖 BLE 时要回退这里。
  docker exec "$C" settings put global bluetooth_on 0 >/dev/null 2>&1 || true
  docker exec "$C" pm disable-user --user 0 com.android.bluetooth >/dev/null 2>&1 || true
}

ensure_runtime_hygiene() {
  # ADB 不再是本平台的运维通道（控制面走 uinput/Unix socket）。启动时
  # 只关不启：设置持久化到 /data，显式停止一次 init 的 adbd 并回读验收，
  # 防止镜像或历史流程留下 5555。更早的 apply-selfcheck-a.sh 只手工做过。
  local state adb_enabled secure_adb timeout lock_disabled lock_after stay_on bright_mode
  docker exec "$C" settings put global adb_enabled 0 >/dev/null 2>&1 || true
  docker exec "$C" settings put global development_settings_enabled 0 >/dev/null 2>&1 || true
  docker exec "$C" settings put secure adb_enabled 0 >/dev/null 2>&1 || true
  docker exec "$C" setprop ctl.stop adbd >/dev/null 2>&1 || true
  for _ in 1 2 3 4 5; do
    state=$(docker exec "$C" getprop init.svc.adbd 2>/dev/null | tr -d '\r' || true)
    [ "$state" != "running" ] && break
    sleep 1
  done
  # 长亮不是必要能力：无操作熄屏与自动锁屏保持普通手机行为。
  # 远端操作由 Console 在注入输入前唤醒并按需解锁，不能靠关闭锁屏绕过。
  docker exec "$C" settings put system screen_off_timeout 1800000 >/dev/null 2>&1 || true
  docker exec "$C" settings put global stay_on_while_plugged_in 0 >/dev/null 2>&1 || true
  docker exec "$C" settings put secure lockscreen.disabled 0 >/dev/null 2>&1 || true
  docker exec "$C" settings put secure lock_screen_lock_after_timeout 300000 >/dev/null 2>&1 || true
  # 实际出厂的 v126 APK 用的是旧判据：手动亮度且当前未锁屏会被当成无人值守。
  # 亮度跟随环境光也是普通手机的正常策略，不关闭自动锁屏。
  docker exec "$C" settings put system screen_brightness_mode 1 >/dev/null 2>&1 || true
  adb_enabled=$(docker exec "$C" settings get global adb_enabled 2>/dev/null | tr -d '\r')
  secure_adb=$(docker exec "$C" settings get secure adb_enabled 2>/dev/null | tr -d '\r')
  state=$(docker exec "$C" getprop init.svc.adbd 2>/dev/null | tr -d '\r')
  timeout=$(docker exec "$C" settings get system screen_off_timeout 2>/dev/null | tr -d '\r')
  lock_disabled=$(docker exec "$C" settings get secure lockscreen.disabled 2>/dev/null | tr -d '\r')
  lock_after=$(docker exec "$C" settings get secure lock_screen_lock_after_timeout 2>/dev/null | tr -d '\r')
  stay_on=$(docker exec "$C" settings get global stay_on_while_plugged_in 2>/dev/null | tr -d '\r')
  bright_mode=$(docker exec "$C" settings get system screen_brightness_mode 2>/dev/null | tr -d '\r')
  if [ "$adb_enabled" != 0 ] || [ "$secure_adb" != 0 ] || [ "$state" = running ] \
      || [ "$timeout" != 1800000 ] || [ "$lock_disabled" != 0 ] \
      || [ "$lock_after" != 300000 ] || [ "$stay_on" != 0 ] || [ "$bright_mode" != 1 ]; then
    echo "$C runtime hygiene failed: adb=$adb_enabled/$secure_adb state=$state timeout=$timeout lock=$lock_disabled/$lock_after stay=$stay_on bright_mode=$bright_mode" >&2
    exit 1
  fi
}

miui14_properties_present() {
  local target=$1 kv
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    grep -Fxq -- "$kv" "$target" || return 1
  done
}

append_miui14_properties() {
  local target=${1:?target build.prop required}
  local kv key missing=0
  if [ ! -f "$target" ] || [ ! -r "$target" ] || [ ! -w "$target" ]; then
    echo "MIUI14_PROPS_ERROR target missing or not writable: $target" >&2
    return 1
  fi
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    key=${kv%%=*}
    if grep -qE "^${key}=" -- "$target" && ! grep -Fxq -- "$kv" "$target"; then
      echo "MIUI14_PROPS_ERROR $key already has a different value in $target" >&2
      return 1
    fi
  done
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    grep -Fxq -- "$kv" "$target" || missing=$((missing + 1))
  done
  if [ "$missing" -eq 0 ]; then
    echo "MIUI14_PROPS_ALREADY_PRESENT"
    return 0
  fi
  printf '\n# G98 MIUI 14 version identity\n' >> "$target"
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    if ! grep -Fxq -- "$kv" "$target"; then
      printf '%s\n' "$kv" >> "$target"
    fi
  done
  for kv in "${MIUI14_PROPERTIES[@]}"; do
    if ! grep -Fxq -- "$kv" "$target"; then
      echo "MIUI14_PROPS_ERROR verify failed for $kv" >&2
      return 1
    fi
  done
  echo "MIUI14_PROPS_APPENDED"
}

# locked 容器的 /vendor/build.prop 在只读 ext4 rootfs 里，setprop ro.* 或启动后
# 直接改文件都不能成为下一次 boot 的身份。所有新建/重建/重置启动都必须在
# 容器挂载该镜像之前离线补齐；已存在同键不同值则拒绝启动，避免静默改机型。
ensure_rootfs_miui14_props() {
  local c=$1
  local img="/srv/rootfs/$c/rootfs.ext4"
  local mnt="/mnt/g98-miui14-$c"
  local backup="/root/backup/g98-miui14-props-auto/$c"
  if [ "$image_locked" != 1 ]; then
    return 0
  fi
  [ -f "$img" ] && [ -s "$img" ] || { echo "$c: missing locked rootfs image $img" >&2; return 1; }
  for _ in $(seq 1 40); do
    [ -z "$(losetup -j "$img" 2>/dev/null || true)" ] && break
    sleep 0.5
  done
  if [ -n "$(losetup -j "$img" 2>/dev/null || true)" ]; then
    echo "$c: rootfs image is already attached: $img" >&2
    return 1
  fi
  if mountpoint -q "$mnt"; then
    echo "$c: mountpoint already busy: $mnt" >&2
    return 1
  fi
  mkdir -p "$mnt"
  # cleanup_mount runs on subshell EXIT, after the function-local scope is
  # unwound; keep the mount target in a subshell-visible variable so a failed
  # append still unmounts instead of leaving the loop device busy.
  MIUI14_MOUNT_DIR=$mnt
  (
    set -Eeuo pipefail
    MIUI14_MOUNTED=0
    cleanup_mount() {
      local rc=$?
      trap - EXIT
      if [ "$MIUI14_MOUNTED" = 1 ]; then
        sync >/dev/null 2>&1 || true
        umount "$MIUI14_MOUNT_DIR" >/dev/null 2>&1 || true
      fi
      exit "$rc"
    }
    trap cleanup_mount EXIT
    mount -o loop,rw "$img" "$MIUI14_MOUNT_DIR"
    MIUI14_MOUNTED=1
    target="$MIUI14_MOUNT_DIR/vendor/build.prop"
    [ -f "$target" ] || { echo "$c: missing $target on rootfs" >&2; exit 1; }
    if ! miui14_properties_present "$target"; then
      mkdir -p "$backup"
      if [ ! -f "$backup/vendor.build.prop.orig" ]; then
        original_sha=$(sha256sum "$target" | awk '{print $1}')
        cp -a "$target" "$backup/vendor.build.prop.orig"
        printf '%s  /vendor/build.prop\n' "$original_sha" > "$backup/original.sha256"
      fi
    fi
    append_miui14_properties "$target"
    sync
    umount "$MIUI14_MOUNT_DIR"
    MIUI14_MOUNTED=0
    trap - EXIT
  )
}

verify_running_miui14_props() {
  local name code
  name=$(docker exec "$C" getprop ro.miui.ui.version.name 2>/dev/null | tr -d '\r' || true)
  code=$(docker exec "$C" getprop ro.miui.ui.version.code 2>/dev/null | tr -d '\r' || true)
  if [ "$name" != "$MIUI14_NAME" ] || [ "$code" != "$MIUI14_CODE" ]; then
    echo "$C: MIUI 14 props missing or wrong (got name=$name code=$code; expected $MIUI14_NAME/$MIUI14_CODE); stop it and rerun wx-start so the rootfs can be prepared offline" >&2
    return 1
  fi
  echo "$C: MIUI14_PROPS_OK name=$name code=$code"
}

image_locked=${G98_IMAGE_LOCKED:-0}
[ -f "/srv/redroid/$C.image_locked" ] && image_locked=1
if [ "$image_locked" = 1 ]; then
  systemctl is-active --quiet g98-selinux-policy.service || { echo 'policy service unavailable' >&2; exit 1; }
  [ "$(cat /sys/fs/selinux/enforce)" = 1 ] || { echo 'SELinux not enforcing' >&2; exit 1; }
fi
# Start must not happen before the data-side HAL exists, or init races and wedges the boot.
[ "$image_locked" = 1 ] && ensure_locked_hal
# 首次开机的系统语言/时区取自 /data/property，必须在容器起来之前写好。
ensure_boot_props
if docker inspect "$C" >/dev/null 2>&1; then
  if [ "$(docker inspect -f '{{.State.Running}}' "$C")" != "true" ]; then
    ensure_rootfs_miui14_props "$C"
    docker start "$C" >/dev/null 2>&1 || { docker rm -f "$C" >/dev/null 2>&1 || true; create; }
  fi
else
  ensure_rootfs_miui14_props "$C"
  create
fi
attach_tcp_keepalive
# /dev/dri is tmpfs and its modes reset on every container start.
docker exec "$C" chmod 666 /dev/dri/card0 /dev/dri/card1 /dev/dri/renderD128 >/dev/null 2>&1 || true
if [ "$image_locked" != "1" ]; then
  ensure_excluded_hardware
  ensure_hook_alias
  mask_power_supply
fi
B=""
for i in $(seq 1 60); do
  B=$(docker exec "$C" getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
  [ "$B" = "1" ] && break
  sleep 3
done
[ "$B" = "1" ] || { echo "$C boot timeout" >&2; exit 1; }
if [ "$image_locked" = 1 ]; then
  verify_running_miui14_props
fi
if [ "$image_locked" = 1 ]; then
  if ! docker exec "$C" cat /proc/1/mountinfo | awk '
    $5 == "/" { root = ($6 ~ /^ro(,|$)/ && $3 ~ /^7:/) }
    $5 ~ /^\/system\/apex\/[^/]+$/ && $6 ~ /^ro(,|$)/ && $3 ~ /^7:/ { seen[$5]=1 }
    END { for (p in seen) n++; exit !(root && n == 13) }'; then
    echo "$C locked root/APEX check failed" >&2
    docker stop -t 30 "$C" >/dev/null
    exit 1
  fi
else
  ensure_fake_battery
fi
ensure_runtime_hygiene
ensure_regional_settings
# 蓝牙栈在容器里必然 abort，启动完成后立刻压住，避免桌面反复弹崩溃提示。
ensure_bt_disabled
if [ "$image_locked" != "1" ]; then
  # 可写维护模式才执行系统分区痕迹收敛；锁定镜像只做只读启动。
  cp_file /root/harden-vendor.sh /data/local/hal/harden-vendor.sh >/dev/null 2>&1 || true
  docker exec "$C" sh /data/local/hal/harden-vendor.sh >/dev/null 2>&1 || true
  docker exec "$C" sh -c 'for p in /system/xbin/su /system/bin/su /sbin/su /su/bin/su /system/sbin/su; do rm -f "$p"; done' || true
fi
# 默认卸载 ADBKeyboard，设 G98_DROP_ADB_IME=0 可保留。中文输入走 inputd 剪贴板。
if [ "${G98_DROP_ADB_IME:-1}" = "1" ]; then
  docker exec "$C" pm uninstall --user 0 com.android.adbkeyboard >/dev/null 2>&1 || true
fi
ensure_sogou_ime
# ensure_sogou_ime 已安装、启用、选择并读回校验 Sogou 默认；这里不能再把
# default_input_method 改回 G98 helper 或 LatinIME，否则会覆盖产品默认。
if [ "$image_locked" = "1" ] && [ -x /root/g98-camd-adopt.sh ]; then
  /root/g98-camd-adopt.sh "$C" >"/tmp/g98-camd-adopt-$C.log" 2>&1 || { cat "/tmp/g98-camd-adopt-$C.log" >&2; exit 1; }
fi
