#!/bin/bash
# g98-wifi-rotate.sh [epoch] -- 把按地理位置轮换的邻居 SSID 应用到 hostapd
#
# wifi_world.py rotation 给出每个现有邻居 BSS（主 BSS + 两路附加 BSS）在当前
# 6 小时错峰周期应有的 SSID。只有与接口实际广播名不一致时才改写 nb_*.conf，
# 停止并重新拉起该一路 hostapd（SIGHUP 实测不会更新 SSID），随后回读 iw 校验。
# 该脚本只处理邻居 BSS，不动 home_g98h*.conf 和 /run/g98-wifi 的家宽表。
# 稳态时每个槽位约每 6h 更名一次，165 路摊开后平均约 2 分钟只重启一路。
set -u
RUN_DIR=${RUN_DIR:-/run/g98-wifi}
SERVE_ROOT=${G98_SERVE_ROOT:-/srv/vmdata}
WORLD_HELPER=${G98_WIFI_WORLD:-/root/wifi_world.py}
PYTHON3=${G98_WIFI_PYTHON:-python3}
NOW=${1:-$(date +%s)}
LOG="$RUN_DIR/rotate.log"
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG" 2>/dev/null || true; }
live_ssid() {
  iw dev "$1" info 2>/dev/null | sed -n 's/^[[:space:]]*ssid //p' | head -1
}
# iw 会把非 ASCII 字节显示成 \xNN 转义（中文 SSID 常见），但实际已正常广播；
# 将目标名转成同样形式再比较，避免把成功启动误判为失败并回滚。
ssid_display() {
  "$PYTHON3" - "$1" <<'PY'
import sys

raw = sys.argv[1].encode("utf-8")
print("".join(chr(b) if 0x20 <= b <= 0x7e and b != 0x5c else "\\x%02x" % b
              for b in raw), end="")
PY
}
ssid_matches() {
  local iface=$1 want=$2 live
  live=$(live_ssid "$iface")
  [ "$live" = "$want" ] || [ "$live" = "$(ssid_display "$want")" ]
}
stop_ap() {
  local pid=${1:-} i
  [ -n "$pid" ] || return 0
  kill "$pid" 2>/dev/null || true
  for i in $(seq 1 30); do
    kill -0 "$pid" 2>/dev/null || return 0
    sleep 0.1
  done
  kill -9 "$pid" 2>/dev/null || true
  sleep 0.1
}
set_conf_ssid() {
  "$PYTHON3" - "$1" "$2" <<'PY'
import os
import sys
import tempfile

path, name = sys.argv[1], sys.argv[2]
with open(path, "r", encoding="utf-8") as fh:
    lines = fh.readlines()
out = []
replaced = False
for line in lines:
    if line.startswith("ssid="):
        out.append("ssid=" + name + "\n")
        replaced = True
    else:
        out.append(line)
if not replaced:
    raise SystemExit("no ssid= line in " + path)
fd, tmp = tempfile.mkstemp(prefix=".nb-ssid-", dir=os.path.dirname(path))
try:
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(out)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
PY
}

[ -r "$WORLD_HELPER" ] || { log "missing world helper $WORLD_HELPER"; exit 1; }
ROWS=$("$PYTHON3" "$WORLD_HELPER" rotation --serve-root "$SERVE_ROOT" \
       --run-dir "$RUN_DIR" --now "$NOW" 2>/dev/null) || {
  log "world helper rotation failed"; exit 1; }
[ -n "$ROWS" ] || exit 0

CHANGED=0
while IFS='|' read -r IF SITE BSS NAME; do
  [ -n "${IF:-}" ] || continue
  [ -n "${NAME:-}" ] || continue
  case "$IF" in
    *[!A-Za-z0-9_.-]*|'') log "skip unsafe interface name [$IF]"; continue ;;
  esac
  CONF="$RUN_DIR/nb_${IF}.conf"
  PIDFILE="$RUN_DIR/nb_${IF}.pid"
  APLOG="$RUN_DIR/nb_${IF}.log"
  [ -f "$CONF" ] || { log "skip $IF: missing $CONF"; continue; }
  grep -Fxq "interface=$IF" "$CONF" || { log "skip $IF: conf interface mismatch"; continue; }
  ssid_matches "$IF" "$NAME" && continue

  BAK=$(mktemp "$RUN_DIR/.rotate-${IF}-XXXXXX" 2>/dev/null) || {
    log "skip $IF: cannot create backup"; continue; }
  cp -a "$CONF" "$BAK" || { rm -f "$BAK"; log "skip $IF: backup failed"; continue; }
  OLD=$(live_ssid "$IF")
  PID=$(cat "$PIDFILE" 2>/dev/null || true)
  CMD=""
  if [ -n "$PID" ] && [ -r "/proc/$PID/cmdline" ]; then
    CMD=$(tr '\0' ' ' < "/proc/$PID/cmdline" 2>/dev/null || true)
  fi
  case "$CMD" in
    *hostapd*"nb_${IF}.conf"*) ;;
    *)
      log "skip $IF: hostapd pid [$PID] missing or mismatched"
      cp -a "$BAK" "$CONF" 2>/dev/null || true
      rm -f "$BAK"
      continue
      ;;
  esac

  if ! set_conf_ssid "$CONF" "$NAME"; then
    log "failed $IF: could not update config from [$OLD] to [$NAME]"
    cp -a "$BAK" "$CONF" 2>/dev/null || true
    rm -f "$BAK"
    continue
  fi

  stop_ap "$PID"
  if hostapd -B -P "$PIDFILE" -f "$APLOG" "$CONF" 2>/dev/null; then
    OK=0
    for i in $(seq 1 20); do
      ssid_matches "$IF" "$NAME" && { OK=1; break; }
      sleep 0.1
    done
  else
    OK=0
  fi
  if [ "$OK" = "1" ]; then
    CHANGED=$((CHANGED + 1))
    log "rotated $IF site=$SITE bss=$BSS [$OLD] -> [$NAME]"
    rm -f "$BAK"
  else
    log "failed $IF: hostapd did not come up as [$NAME]; restoring [$OLD]"
    NOWPID=$(cat "$PIDFILE" 2>/dev/null || true)
    stop_ap "$NOWPID"
    cp -a "$BAK" "$CONF" 2>/dev/null || true
    if hostapd -B -P "$PIDFILE" -f "$APLOG" "$CONF" 2>/dev/null; then
      for i in $(seq 1 20); do
        ssid_matches "$IF" "$OLD" && break
        sleep 0.1
      done
    fi
    log "rollback $IF live=[$(live_ssid "$IF")] wanted=[$OLD]"
    rm -f "$BAK"
  fi
done <<< "$ROWS"

if [ "$CHANGED" -gt 0 ]; then
  echo "g98-wifi-rotate: updated $CHANGED neighbor SSID(s)"
fi
exit 0
