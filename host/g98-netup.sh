#!/bin/bash
# g98-netup.sh <container>  -- G98 容器网络与独立出口配置（P1-1 / P1-3）
# 读取 /srv/redroid/egress.conf（可选）：
#   <container> <mode:direct|proxy> <primary_url|-> <backup_url|-> <dns_upstream|223.5.5.5:53>
#
# - mode=direct（未配置或显式 direct）：走宿主机直连 + 本地 netns_dns.py（8.8.8.8/lo -> 223.5.5.5:53）
# - mode=proxy：启动容器 netns 内的 /root/g98-egress-proxy.py（SO_MARK=0x200000），
#   iptables nat 将全部外网 TCP 重定向至 127.0.0.1:19000，DNS 走代理 TCP 隧道，
#   iptables filter OUTPUT（含 ip6tables）对未带 0x200000 标记的外网 TCP/UDP/IPv6 全部 REJECT，
#   确保代理不可用或绕过尝试时严格阻断直连（fail-closed），不影响宿主机管理面与公网隧道。
set -u
C=${1:-wx1}
CONF="${G98_EGRESS_CONF:-/srv/redroid/egress.conf}"
MARK="0x200000"
TCP_PORT=19000

PID=$(docker inspect "$C" --format '{{.State.Pid}}' 2>/dev/null) || exit 1
[ -z "$PID" ] || [ "$PID" = "0" ] && { echo "no pid for $C"; exit 1; }
NS=$(readlink "/proc/$PID/ns/net")

MODE="direct"
PRIMARY="-"
BACKUP="-"
DNS_UP="223.5.5.5:53"
if [ -f "$CONF" ]; then
  read -r _c _m _p _b _d < <(awk -v c="$C" '$1==c && $1 !~ /^#/ {print $1, $2, $3, $4, $5; exit}' "$CONF")
  if [ -n "${_m:-}" ]; then
    MODE="$_m"
    PRIMARY="${_p:--}"
    BACKUP="${_b:--}"
    [ -n "${_d:-}" ] && [ "$_d" != "-" ] && DNS_UP="$_d"
  fi
fi

ipt4() { nsenter -t "$PID" -n iptables "$@"; }
ipt6() { nsenter -t "$PID" -n ip6tables "$@"; }

# 1) 清理同一 netns 内旧的 DNS / 代理守护进程
for p in $(pgrep -f 'netns_dns.py|tproxy.py|g98-egress-proxy.py|g98-native-proxy.py' || true); do
  if [ "$(readlink "/proc/$p/ns/net" 2>/dev/null)" = "$NS" ]; then
    kill -TERM "$p" 2>/dev/null || true
    sleep 0.2
    kill -9 "$p" 2>/dev/null || true
  fi
done

# 2) 清理旧 nat 与 filter 链
while ipt4 -t nat -D OUTPUT -j G98_EGRESS_NAT 2>/dev/null; do :; done
ipt4 -t nat -F G98_EGRESS_NAT 2>/dev/null || true
ipt4 -t nat -X G98_EGRESS_NAT 2>/dev/null || true
while ipt4 -D OUTPUT -j G98_EGRESS_OUT 2>/dev/null; do :; done
ipt4 -F G98_EGRESS_OUT 2>/dev/null || true
ipt4 -X G98_EGRESS_OUT 2>/dev/null || true
while ipt6 -D OUTPUT -j G98_EGRESS6_OUT 2>/dev/null; do :; done
ipt6 -F G98_EGRESS6_OUT 2>/dev/null || true
ipt6 -X G98_EGRESS6_OUT 2>/dev/null || true
for port in 80 443 8080; do
  while ipt4 -t nat -D OUTPUT -p tcp --dport $port -j REDIRECT --to-ports 13080 2>/dev/null; do :; done
done

# 确保 8.8.8.8 在容器 lo 上拦截 netd 默认 DNS
nsenter -t "$PID" -n ip addr add 8.8.8.8/32 dev lo 2>/dev/null || true

STATE_DIR=/run/g98-egress
mkdir -p "$STATE_DIR"

if [ "$MODE" = "proxy" ] && [ "$PRIMARY" != "-" ]; then
  # 3.0) 确保 nf_tables + xt_compat 模块已加载（6.18.48-ophub 中这些均为可加载模块）
  for _m in xt_mark xt_REDIRECT xt_tcpudp ipt_REJECT ip6t_REJECT; do
    modprobe "$_m" 2>/dev/null || true
  done
  # 3a) 启动 fail-closed 透明代理（TCP + DNS-over-TCP，SO_MARK=0x200000）
  PROXY_ARGS=(--container "$C" --listen "127.0.0.1:$TCP_PORT" --dns-listen "0.0.0.0:53"
              --upstream "$PRIMARY" --dns-upstream "$DNS_UP" --mark "$MARK"
              --state-file "$STATE_DIR/$C.json")
  if [ "$BACKUP" != "-" ] && [ -n "$BACKUP" ]; then
    PROXY_ARGS+=(--backup "$BACKUP")
  fi
  nohup nsenter -t "$PID" -n python3 /root/g98-egress-proxy.py "${PROXY_ARGS[@]}" >> "/var/log/egress-$C.log" 2>&1 &
  sleep 1

  # 3b) NAT：放行已标记的代理自身出站与本地/bridge，其余全部外网 TCP 重定向到本地代理端口
  ipt4 -t nat -N G98_EGRESS_NAT
  ipt4 -t nat -A G98_EGRESS_NAT -m mark --mark "$MARK" -j RETURN
  ipt4 -t nat -A G98_EGRESS_NAT -d 127.0.0.0/8 -j RETURN
  ipt4 -t nat -A G98_EGRESS_NAT -d 172.17.0.0/16 -j RETURN
  ipt4 -t nat -A G98_EGRESS_NAT -d 10.88.0.0/24 -j RETURN
  ipt4 -t nat -A G98_EGRESS_NAT -d 169.254.0.0/16 -j RETURN
  ipt4 -t nat -A G98_EGRESS_NAT -d 224.0.0.0/4 -j RETURN
  ipt4 -t nat -A G98_EGRESS_NAT -p tcp -j REDIRECT --to-ports "$TCP_PORT"
  ipt4 -t nat -I OUTPUT 1 -j G98_EGRESS_NAT

  # 3c) FILTER（fail-closed 阻断直连）：只放行带 MARK 的代理进程、lo、docker0/虚拟Wi-Fi局域网、DHCP 与本地代理端口
  #     所有未标记的外网 UDP(含 QUIC/STUN/外泄 DNS)、ICMP、TCP 直连与 IPv6 全部 REJECT
  ipt4 -N G98_EGRESS_OUT
  ipt4 -A G98_EGRESS_OUT -o lo -j RETURN
  ipt4 -A G98_EGRESS_OUT -m mark --mark "$MARK" -j RETURN
  ipt4 -A G98_EGRESS_OUT -d 127.0.0.0/8 -j RETURN
  ipt4 -A G98_EGRESS_OUT -d 172.17.0.0/16 -j RETURN
  ipt4 -A G98_EGRESS_OUT -d 10.88.0.0/24 -j RETURN
  ipt4 -A G98_EGRESS_OUT -p udp --sport 68 --dport 67 -j RETURN
  ipt4 -A G98_EGRESS_OUT -p udp --dport 53 -d 8.8.8.8 -j RETURN
  ipt4 -A G98_EGRESS_OUT -p udp --dport 53 -d 223.5.5.5 -j REJECT --reject-with icmp-admin-prohibited
  ipt4 -A G98_EGRESS_OUT -j REJECT --reject-with icmp-admin-prohibited
  ipt4 -I OUTPUT 1 -j G98_EGRESS_OUT

  # IPv6 防泄漏：阻断除 lo/fe80::/10 之外的全部出站
  ipt6 -N G98_EGRESS6_OUT
  ipt6 -A G98_EGRESS6_OUT -o lo -j RETURN
  ipt6 -A G98_EGRESS6_OUT -d fe80::/10 -j RETURN
  ipt6 -A G98_EGRESS6_OUT -j REJECT --reject-with icmp6-adm-prohibited
  ipt6 -I OUTPUT 1 -j G98_EGRESS6_OUT

  echo "$C proxy pid=$PID primary=$PRIMARY backup=$BACKUP dns=$DNS_UP"
else
  # 3d) direct 模式：保持宿主机直连 + 本地 netns_dns.py
  rm -f "$STATE_DIR/$C.json"
  DNS_HOST="${DNS_UP%:*}"
  DNS_PORT="${DNS_UP##*:}"
  [ "$DNS_HOST" = "$DNS_PORT" ] && DNS_PORT=53
  if ! nsenter -t "$PID" -n ss -lun 2>/dev/null | grep -q ':53 '; then
    nohup nsenter -t "$PID" -n python3 /root/netns_dns.py "$DNS_HOST" "$DNS_PORT" 53 >> "/var/log/dns-$C.log" 2>&1 &
  fi
  sleep 1
  echo "$C direct pid=$PID"
  ipt4 -t nat -S OUTPUT | grep -c REDIRECT || true
  nsenter -t "$PID" -n ss -lun 2>/dev/null | grep ':53 ' || echo "dns relay not listening"
fi

# 4) prune orphan netns_dns / g98-egress-proxy processes left behind by recreated containers
python3 - <<'PY' 2>/dev/null || true
import os, signal, subprocess
live = set()
for cid in subprocess.check_output(["docker", "ps", "-q"]).decode().split():
    pid = subprocess.check_output(["docker", "inspect", "-f", "{{.State.Pid}}", cid]).decode().strip()
    if pid and pid != "0":
        try:
            live.add(os.readlink(f"/proc/{pid}/ns/net"))
        except Exception:
            pass
for d in os.listdir("/proc"):
    if not d.isdigit():
        continue
    try:
        cmd = open(f"/proc/{d}/cmdline", "rb").read().decode("utf-8", "replace")
        if ("netns_dns.py" in cmd or "g98-egress-proxy.py" in cmd) and os.readlink(f"/proc/{d}/ns/net") not in live:
            os.kill(int(d), signal.SIGTERM)
    except Exception:
        pass
PY
