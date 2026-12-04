#!/system/bin/sh
# atmodem-boot.sh -- 开机后把调试面收掉（由 atmodem.rc 的 boot_completed 触发器执行）
#
# 为什么不在 rc 里直接写 settings put：init 的 exec 需要经过 sh，且 Settings.Global
# 只有在 system_server 起来之后才可写。放在这里既保证时序，也能被 provision 脚本
# 在容器重启后直接重放一次（幂等）。
settings put global adb_enabled 0 2>/dev/null
settings put global development_settings_enabled 0 2>/dev/null
settings put secure adb_enabled 0 2>/dev/null
setprop service.adb.tcp.port ""
setprop ctl.stop adbd 2>/dev/null
setprop persist.sys.usb.config mtp 2>/dev/null
exit 0
