#!/bin/bash
# Install host-side units and helpers on the board (run as root on 192.168.5.111).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# --- units -------------------------------------------------------------
for u in g98-hub.service g98-camd.service g98-mediamtx.service \
         g98-netup.service g98-dashboard.service g98-wx@.service \
         g98-wx-touchd@.service g98-memlimit.service g98-memlimit.timer \
         g98-trim.service g98-trim.timer mmguard.service mmguard.timer; do
    [ -f "$HERE/systemd/$u" ] && install -m 644 "$HERE/systemd/$u" /etc/systemd/system/
done

# --- host helpers ------------------------------------------------------
install -m 755 "$HERE/../host/g98-camd.py"       /root/g98-camd.py
install -m 755 "$HERE/../host/g98-camd-prep.sh"  /root/g98-camd-prep.sh
install -m 755 "$HERE/../host/g98-camd-adopt.sh" /root/g98-camd-adopt.sh
install -m 755 "$HERE/../host/console3.board.py" /root/console3.py
install -m 755 "$HERE/../host/capd.py"          /root/capd.py
install -m 755 "$HERE/../host/frame_pump.py"    /root/frame_pump.py
install -m 755 "$HERE/../host/mmguard.sh"       /root/mmguard.sh
# WeChat 把自身 nice 提到 -10（容器有 CAP_SYS_NICE），会把 screenrecord 饿到 0fps；
# mmguard.timer 每 2s 把 com.tencent.mm 压回 /etc/g98/mmguard.nice（实测 10 最优）。
install -d -m 755 /etc/g98
[ -f /etc/g98/mmguard.nice ] || echo 10 > /etc/g98/mmguard.nice
# WebRTC 自适应帧率（单人 30 / 多路 20）的默认环境变量
install -d -m 755 /etc/systemd/system/g98-dashboard.service.d
[ -f /etc/systemd/system/g98-dashboard.service.d/override.conf ] || \
    install -m 644 "$HERE/systemd/g98-dashboard.service.d/override.conf" \
        /etc/systemd/system/g98-dashboard.service.d/override.conf
install -m 755 "$HERE/../host/g98-netup.sh"     /root/g98-netup.sh
install -m 755 "$HERE/../host/g98-netup-all.sh" /root/g98-netup-all.sh
install -m 755 "$HERE/../host/g98-memlimit.sh"  /usr/local/bin/g98-memlimit.sh
install -m 755 "$HERE/../host/g98-trim.sh"      /usr/local/bin/g98-trim.sh
install -m 644 "$HERE/tmpfiles-g98-video.conf" /etc/tmpfiles.d/g98-video.conf
# 旧版兼容资产。当前控制台中文走剪贴板，默认卸载 ADBKeyboard。
install -d -m 755 /srv/redroid/apk
[ -f "$HERE/apk/ADBKeyboard.apk" ] && install -m 644 "$HERE/apk/ADBKeyboard.apk" /srv/redroid/apk/ADBKeyboard.apk
# 所有 wxN 的标准组件：固定版本、固定哈希；缺失/不一致直接失败，不能悄悄少装。
bash "$HERE/stage_sogou_ime.sh"
# 平台总线补丁版 mac80211_hwsim：开机与重置都会重载模块，未打补丁第二次加载会 -EEXIST
# 丢父设备，mtk_wifiN 落到 /sys/devices/virtual，容器 wlan0/device 变 virtual，风控
# hx.phys.net.phy 判 HIGH。装进 /root/g98-hwsim 并幂等安装（不重载，重启后生效）。
install -d -m 755 /root/g98-hwsim
install -m 644 "$HERE/hwsim/manifest.json" /root/g98-hwsim/manifest.json
install -m 644 "$HERE/hwsim/mac80211_hwsim-6.18.48-ophub-g98.ko" /root/g98-hwsim/
install -m 755 "$HERE/hwsim/install-hwsim.sh" /root/g98-hwsim/install-hwsim.sh
bash /root/g98-hwsim/install-hwsim.sh --install
systemd-tmpfiles --create /etc/tmpfiles.d/g98-video.conf 2>/dev/null || true

systemctl daemon-reload

# --- enable ------------------------------------------------------------
# g98-hub groups dashboard + ops api + web console behind one switch.
systemctl enable --now g98-mediamtx.service g98-camd.service g98-hub.service \
                         g98-netup.service g98-memlimit.timer g98-trim.timer \
                         mmguard.timer
# 内存软上限先落到已经在跑的容器上（timer 每 5 分钟补一次）
/usr/local/bin/g98-memlimit.sh || true
# 已在跑的容器补装 ADBKeyboard（幂等）
bash "$HERE/../host/deploy/deploy_ime_all.sh" || true
# Per-instance units: enable the ones that exist as containers.
for n in 1 2 3 4 5 6; do
    [ -d "/srv/redroid/wx$n" ] && systemctl enable "g98-wx@$n.service" "g98-wx-touchd@$n.service" || true
done

systemctl --no-pager status g98-camd g98-mediamtx g98-hub g98-netup | head -30
