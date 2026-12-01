#!/bin/bash
# Deploy the Java sensor HAL (dex + init rc + launcher + real-device SENC trace)
# to every running redroid instance. Idempotent: safe to re-run.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
ART="$(cd "$HERE/../../deploy/artifacts" 2>/dev/null && pwd || true)"
if [ -z "${ART:-}" ] || [ ! -f "$ART/g98-sensors.dex" ]; then
  echo "artifacts dir missing g98-sensors.dex (run deploy/collect_artifacts.sh first)"; exit 1
fi
START="$HERE/../g98-sensors-start.sh"
DATA_ROOT="${G98_DATA_ROOT:-/srv/redroid}"
fail=0
for c in $(docker ps --format '{{.Names}}' | grep -E '^wx[0-9]+$'); do
  printf '== %s ' "$c"
  # rc 以 host/g98-sensors.rc 为准（artifacts/ 被 .gitignore 忽略，里面的旧版可能还是
  # "on boot start"，会让假 HAL 把 system_server 卡在启动阶段）。
  RC="$HERE/../g98-sensors.rc"
  [ -f "$RC" ] || RC="$ART/g98-sensors.rc"
  docker cp "$ART/g98-sensors.dex" "$c:/vendor/etc/g98-sensors.dex" >/dev/null 2>&1 || { echo "cp dex failed"; fail=1; continue; }
  docker cp "$RC" "$c:/vendor/etc/init/g98-sensors.rc" >/dev/null 2>&1 || { echo "cp rc failed"; fail=1; continue; }
  docker cp "$HERE/../g98-sensors.sh" "$c:/vendor/bin/g98-sensors.sh" >/dev/null 2>&1 || { echo "cp sh failed"; fail=1; continue; }
  if [ -f "$ART/g98_sensors_trace.bin.gz" ]; then
    docker cp "$ART/g98_sensors_trace.bin.gz" "$c:/vendor/etc/g98_sensors_trace.bin.gz" >/dev/null 2>&1 || echo -n "(trace cp failed) "
  fi
  docker cp "$START" "$c:/data/local/tmp/g98-sensors-start.sh" >/dev/null 2>&1 || { echo "cp start failed"; fail=1; continue; }
  if [ -f "$ART/futexwake" ]; then
    docker cp "$ART/futexwake" "$c:/data/local/tmp/futexwake" >/dev/null 2>&1 || echo -n "(futexwake cp failed) "
    docker exec "$c" chmod 755 /data/local/tmp/futexwake >/dev/null 2>&1 || true
  fi
  # 每台独立的传感器随机种子：HAL 用它决定时间伸缩、三轴旋转、四元数朝向、
  # 低频漂移、各轴偏置、光照与噪声幅度。不能用容器名（五台会共享同一条曲线），
  # 必须写 128bit 随机 hex；已有随机值就保留，保证重启后人格不变。
  mkdir -p "$DATA_ROOT/$c/local/tmp" 2>/dev/null || true
  seed_file="$DATA_ROOT/$c/local/tmp/g98-sensors-seed.txt"
  old_seed="$(cat "$seed_file" 2>/dev/null | tr -d '\r\n' || true)"
  case "$old_seed" in
    ""|"$c")
      old_seed="$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')"
      printf '%s' "$old_seed" > "$seed_file" 2>/dev/null || true
      ;;
  esac
  chmod 644 "$seed_file" 2>/dev/null || true
  # 换 dex 后必须停旧 HAL 再起，否则进程还跑旧 classes.dex。
  docker exec "$c" sh -c 'setprop ctl.stop sensors-hal-mtk 2>/dev/null; pkill -f com.g98.sensors.SensorHalJava 2>/dev/null; true' >/dev/null 2>&1 || true
  sleep 1
  docker cp "$HERE/../g98-vintf-patch.sh" "$c:/data/local/tmp/g98-vintf-patch.sh" >/dev/null 2>&1 || true
  docker exec "$c" /system/bin/sh /data/local/tmp/g98-vintf-patch.sh >/dev/null 2>&1 || true
  out=$(docker exec "$c" /system/bin/sh /data/local/tmp/g98-sensors-start.sh 2>&1 | tail -1)
  echo "$out"
  case "$out" in
    *runner=1*) ;;
    *) fail=1 ;;
  esac
done
[ $fail -eq 0 ] && echo "SENSORS DEPLOY OK" || echo "SENSORS DEPLOY FAILED"
exit $fail