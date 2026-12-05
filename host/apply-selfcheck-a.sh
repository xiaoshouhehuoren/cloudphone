#!/bin/bash
# apply-selfcheck-a.sh <wxN> [...]  -- 修 A 组 6 项（自检软件视角的零权限可见面）
#
#   A1 屏幕/锁屏：screen_off_timeout 普通值 + 开锁屏 + 自动锁屏超时 + 关 stay_on
#   A2 亮度：自动亮度 + 中段亮度
#   A3 输入法：卸 adbkeyboard，只留 LatinIME
#   A4 芯片自洽：ro.hardware / ro.boot.hardware / ro.hardware.gralloc → mt6895（与 K50+cpuinfo 一致）
#   A5 App 足迹：装第三方 APK（判据 third_party <= 5 为 RISK）
#   A6 厂商 HAL：/vendor/etc/*.dex 改中性名，rc/脚本里的引用一起改
#
# 只动容器数据面与 /vendor/build.prop，不改镜像；重启后需重跑。
set -u

APK_DIR=${APK_DIR:-/root/apks}

harden_debug() {
  C=$1
  docker exec $C sh -c 'settings put global adb_enabled 0; settings put global development_settings_enabled 0; settings put secure adb_enabled 0' || true
  docker exec $C setprop ctl.stop adbd >/dev/null 2>&1 || true
  docker exec $C setprop service.adb.tcp.port "" >/dev/null 2>&1 || true
}

fix_screen() {
  C=$1
  docker exec $C sh -c 'settings put system screen_off_timeout 60000; settings put global stay_on_while_plugged_in 0; settings put secure lockscreen.disabled 0; settings put secure lock_screen_lock_after_timeout 300000; settings put system screen_brightness_mode 1; settings put system screen_brightness 128'
}

fix_ime() {
  C=$1
  docker exec $C sh -c 'pm uninstall com.android.adbkeyboard >/dev/null 2>&1 || true; settings put secure enabled_input_methods com.android.inputmethod.latin/.LatinIME; settings put secure default_input_method com.android.inputmethod.latin/.LatinIME'
}

# ro.* 只能写 build.prop（运行时 setprop 静默失败）。22041211AC = Redmi K50 / Dimensity 8100 = mt6895。
fix_chip() {
  C=$1
  docker exec $C sh -c 'P=/vendor/build.prop; [ -f $P.bak-selfcheck ] || cp $P $P.bak-selfcheck 2>/dev/null || true; sed -i -e "s|^ro\\.hardware=.*|ro.hardware=mt6895|" -e "s|^ro\\.boot\\.hardware=.*|ro.boot.hardware=mt6895|" -e "s|^ro\\.hardware\\.gralloc=.*|ro.hardware.gralloc=mt6895|" $P; for kv in ro.hardware=mt6895 ro.boot.hardware=mt6895 ro.hardware.gralloc=mt6895; do k=${kv%%=*}; grep -q "^$k=" $P || echo $kv >> $P; done; grep -E "^ro(\.boot)?\.hardware=|^ro\.hardware\.gralloc=" $P'
}

install_apps() {
  C=$1
  docker exec $C sh -c 'pm list packages -3' | sed 's/package://' | tr -d '\r' > /tmp/.have.$C
  for apk in "$APK_DIR"/*.apk; do
    [ -f "$apk" ] || continue
    base=$(basename "$apk" .apk)
    case "$base" in *riskcheck*) continue ;; esac
    docker exec $C sh -c "pm list packages | grep -q 'package:$base\$'" && continue
    docker cp "$apk" "$C:/data/local/tmp/.install.apk" >/dev/null 2>&1 || continue
    docker exec $C sh -c 'pm install -r -d /data/local/tmp/.install.apk >/dev/null 2>&1; rm -f /data/local/tmp/.install.apk' || true
  done
  docker exec $C sh -c 'pm list packages -3 | wc -l'
}

# hx.vendor.hal 判据：ls /vendor/etc/*.dex 有输出即 RISK。改名中性即可，同步 rc/脚本引用。
rename_dex() {
  C=$1
  docker exec $C sh -c '
    i=0
    for f in /vendor/etc/*.dex; do
      [ -f "$f" ] || continue
      case "$f" in */mtk-hal-ext*.dex) continue ;; esac
      i=$((i+1))
      n=/vendor/etc/mtk-hal-ext$i.dex
      mv "$f" "$n" 2>/dev/null || true
      old=$(basename "$f")
      new=$(basename "$n")
      for s in /vendor/bin/*.sh /vendor/etc/init/*.rc; do
        [ -f "$s" ] || continue
        sed -i "s#$old#$new#g" "$s" 2>/dev/null || true
      done
    done
    ls -l /vendor/etc/*.dex 2>/dev/null'
}

for C in "$@"; do
  echo "== $C"
  fix_screen "$C"    && echo '  A1/A2 screen+brightness ok'
  fix_ime "$C"       && echo '  A3 ime ok'
  fix_chip "$C"      && echo '  A4 chip ok'
  rename_dex "$C"    && echo '  A6 vendor dex ok'
  install_apps "$C"  && echo '  A5 apps counted above'
  harden_debug "$C"  && echo '  debug hardened'
done
