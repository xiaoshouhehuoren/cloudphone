#!/system/bin/sh
# Runs inside a redroid container: install perms, start sensors-hal-mtk, report state.
set -e
chmod 755 /vendor/bin/g98-sensors.sh
chmod 644 /vendor/etc/g98-sensors.dex /vendor/etc/init/g98-sensors.rc 2>/dev/null || true
chmod 644 /vendor/etc/g98_sensors_trace.bin.gz 2>/dev/null || true

/system/bin/setprop ctl.start sensors-hal-mtk 2>/dev/null || true
sleep 1
if ! /system/bin/ps -A -o ARGS 2>/dev/null | /system/bin/grep -q '[c]om.g98.sensors.SensorHalJava'; then
  /system/bin/setsid /system/bin/sh /vendor/bin/g98-sensors.sh >/data/local/tmp/g98-sensors.log 2>&1 &
  sleep 2
fi

RUN=$(/system/bin/ps -A -o ARGS 2>/dev/null | /system/bin/grep -c '[c]om.g98.sensors.SensorHalJava' || true)
FAKE=0
# SensorService can take several seconds after boot; do not report a transient 0.
for _i in 1 2 3 4 5 6 7 8 9 10; do
  FAKE=$(/system/bin/dumpsys sensorservice 2>/dev/null | /system/bin/grep 'Total ' | /system/bin/head -1 | /system/bin/awk '{print $2}' || true)
  [ -n "$FAKE" ] && [ "$FAKE" != "0" ] && break
  sleep 1
done
[ -n "$FAKE" ] || FAKE=0
TRACE=$(/system/bin/ls -l /data/local/tmp/g98_sensors_trace.bin 2>/dev/null | /system/bin/awk '{print $5}' || true)
echo "runner=$RUN fake_sensors=$FAKE trace_bytes=${TRACE:-0}"
