#!/bin/bash
# 安装/校验「平台总线补丁版」mac80211_hwsim.ko。
#
# 为什么必须随部署走：g98-wifi-ap.service 每次开机都会 rmmod + modprobe。未打补丁的
# 模块第二轮加载会 -EEXIST，父设备被丢掉，mtk_wifiN 全部退化成 /sys/devices/virtual/…，
# 容器里 /sys/class/net/wlan0/device 也就落在 virtual 总线，风控 hx.phys.net.phy 判 HIGH。
# 补丁：build/patches/mac80211_hwsim-platform-parent.patch。
#
# 用法（板端 root）：
#   install-hwsim.sh --check      只读校验，通过退出 0
#   install-hwsim.sh --install    安装随包模块（幂等，自动备份旧文件 + depmod）
#   install-hwsim.sh --install --reload   安装后热重载（会短暂影响五台容器 Wi-Fi）
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MODE="--install"
RELOAD=0
for a in "$@"; do
  case "$a" in
    --check|--install) MODE="$a" ;;
    --reload) RELOAD=1 ;;
    *) echo "install-hwsim: unknown arg $a" >&2; exit 2 ;;
  esac
done

if [ ! -f "$HERE/manifest.json" ]; then
  echo "install-hwsim: 缺少 $HERE/manifest.json" >&2
  exit 1
fi
read -r KERNEL FILE RELPATH SHA SIZE < <(python3 - "$HERE/manifest.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
print(m["kernel"], m["file"], m["relpath"], m["sha256"], m["size"])
PY
)

say() { echo "install-hwsim: $*"; }
sha_of() { sha256sum "$1" | cut -d' ' -f1; }
ART="$HERE/$FILE"
ROOT="${HWSIM_ROOT:-}"
DEST="$ROOT/lib/modules/$KERNEL/kernel/$RELPATH"

if [ ! -f "$ART" ]; then
  echo "install-hwsim: 缺少模块文件 $FILE" >&2
  exit 1
fi
if [ "$(sha_of "$ART")" != "$SHA" ]; then
  echo "install-hwsim: 模块文件校验失败 $FILE" >&2
  exit 1
fi
if [ -z "$ROOT" ]; then
  RUN="$(uname -r)"
  if [ "$RUN" != "$KERNEL" ]; then
    echo "install-hwsim: 内核不匹配（板端 $RUN，模块 $KERNEL）" >&2
    exit 1
  fi
fi

INSTALLED=missing
if [ -f "$DEST" ]; then
  if [ "$(sha_of "$DEST")" = "$SHA" ]; then INSTALLED=ok; else INSTALLED=stale; fi
fi

RUNNING=absent
for dev in /sys/class/net/*; do
  link="$(readlink -f "$dev/device" 2>/dev/null || true)"
  case "$link" in
    *"/mtk_wifi/"*)
      case "$link" in
        /sys/devices/platform/*) RUNNING=platform ;;
        *) RUNNING=virtual ;;
      esac
      ;;
  esac
done

say "kernel=$KERNEL file=ok installed=$INSTALLED running=$RUNNING"
if [ "$MODE" = "--check" ]; then
  if [ "$INSTALLED" = "ok" ] && [ "$RUNNING" != "virtual" ]; then
    exit 0
  fi
  say "校验未通过：先跑 install-hwsim.sh --install（必要时 --reload 或重启）" >&2
  exit 1
fi

if [ "$INSTALLED" != "ok" ]; then
  install -d -m 755 "$(dirname "$DEST")"
  if [ -f "$DEST" ]; then
    cp -a "$DEST" "$DEST.bak-$(date +%Y%m%d%H%M%S)"
  fi
  install -m 644 "$ART" "$DEST"
  say "installed $DEST"
  if [ -z "$ROOT" ] && [ -d "/lib/modules/$KERNEL" ]; then
    depmod -a "$KERNEL" 2>/dev/null || depmod -a || true
  fi
else
  say "already installed"
fi

if [ "$RELOAD" = "1" ]; then
  if [ -n "$ROOT" ]; then
    echo "install-hwsim: --reload 只能用于真实根目录" >&2
    exit 2
  fi
  say "hot reload: detach / rebuild / attach 五台容器"
  for n in 1 2 3 4 5; do /root/g98-wifi-detach.sh "wx$n" >/dev/null 2>&1 || true; done
  /root/g98-wifi-rebuild.sh 18 || true
  for n in 1 2 3 4 5; do /root/g98-wifi-attach.sh "wx$n" >/dev/null 2>&1 || true; done
  say "reload done：容器 wlan0 需要重新扫描/关联一次（或等 g98-netup-all 兜底）"
fi
