#!/bin/bash
# 守护所有 wx* 容器的出网配置与原生 Wi-Fi 绑定（容器重启/PID 变化后自动重做）
LOG=/var/log/g98-netup.log
while true; do
  for c in $(docker ps --format '{{.Names}}' 2>/dev/null | grep -E '^wx[0-9]+$'); do
    PID=$(docker inspect "$c" --format '{{.State.Pid}}' 2>/dev/null)
    [ -z "$PID" ] && continue
    PF=/run/g98-netup-$c.pid
    if [ -f "$PF" ] && [ "$(cat "$PF" 2>/dev/null)" = "$PID" ]; then continue; fi
    echo "$(date -Is) reconfig $c pid=$PID" >> $LOG
    /root/g98-netup.sh "$c" >> $LOG 2>&1
    if [ -x /root/g98-wifi-attach.sh ] && systemctl is-active --quiet g98-wifi-ap 2>/dev/null; then
      # 等待 boot_completed（最多 45s），然后注入并连接原生 Wi-Fi
      for _i in $(seq 1 15); do
        [ "$(docker exec "$c" getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ] && break
        sleep 3
      done
      /root/g98-wifi-attach.sh "$c" >> $LOG 2>&1 || true
    fi
    echo "$PID" > "$PF"
  done
  sleep 20
done
