#!/usr/bin/env bash
# G98 New Board Standard Onboarding Script (runs on the new RK3588 board as root)
# Usage:
#   bash g98_onboard_board.sh --board-id g98-02 --tunnel-port 19002 --aliyun-host <ALIYUN_HOST>
set -euo pipefail

BOARD_ID=""
TUNNEL_PORT=""
ALIYUN_HOST=""
ALIYUN_PORT="22"
TUNNEL_USER="g98tunnel"
REMOTE_BIND="172.18.0.1"
LOCAL_API_PORT="8098"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --board-id) BOARD_ID="$2"; shift 2 ;;
    --tunnel-port) TUNNEL_PORT="$2"; shift 2 ;;
    --aliyun-host) ALIYUN_HOST="$2"; shift 2 ;;
    --aliyun-port) ALIYUN_PORT="$2"; shift 2 ;;
    --tunnel-user) TUNNEL_USER="$2"; shift 2 ;;
    --remote-bind) REMOTE_BIND="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 --board-id g98-02 --tunnel-port 19002 --aliyun-host <HOST>"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$BOARD_ID" || -z "$TUNNEL_PORT" || -z "$ALIYUN_HOST" ]]; then
  echo "ERROR: --board-id, --tunnel-port, and --aliyun-host are required." >&2
  exit 2
fi

if ! [[ "$TUNNEL_PORT" =~ ^19[0-9]{3}$ ]]; then
  echo "ERROR: --tunnel-port must be in 19000..19999 (got $TUNNEL_PORT)." >&2
  exit 2
fi

mkdir -p /etc/g98 /root/.ssh
chmod 700 /etc/g98 /root/.ssh

TOKEN_FILE="/etc/g98/cloudphone.token"
if [[ ! -s "$TOKEN_FILE" ]]; then
  python3 -c 'import secrets; print(secrets.token_hex(32))' > "$TOKEN_FILE"
  chmod 600 "$TOKEN_FILE"
  echo "[OK] Generated new API token at $TOKEN_FILE"
else
  echo "[OK] Reusing existing API token at $TOKEN_FILE"
fi
TOKEN="$(tr -d '\r\n' < "$TOKEN_FILE")"

KEY_FILE="/root/.ssh/g98_backend_tunnel_ed25519"
if [[ ! -f "$KEY_FILE" ]]; then
  ssh-keygen -t ed25519 -N "" -C "$BOARD_ID" -f "$KEY_FILE" >/dev/null
  chmod 600 "$KEY_FILE"
  echo "[OK] Generated tunnel SSH key: $KEY_FILE"
else
  echo "[OK] Reusing existing tunnel SSH key: $KEY_FILE"
fi
PUBKEY="$(cat "${KEY_FILE}.pub")"

ssh-keyscan -p "$ALIYUN_PORT" -t ed25519,rsa "$ALIYUN_HOST" 2>/dev/null >> /root/.ssh/known_hosts || true
sort -u /root/.ssh/known_hosts -o /root/.ssh/known_hosts 2>/dev/null || true

cat > /etc/g98/backend-tunnel.env <<EOF
G98_BOARD_ID=${BOARD_ID}
TUNNEL_HOST=${ALIYUN_HOST}
TUNNEL_PORT=${ALIYUN_PORT}
TUNNEL_USER=${TUNNEL_USER}
TUNNEL_KEY=${KEY_FILE}
REMOTE_BIND=${REMOTE_BIND}
REMOTE_PORT=${TUNNEL_PORT}
LOCAL_PORT=${LOCAL_API_PORT}
EOF
chmod 600 /etc/g98/backend-tunnel.env

cat > /etc/systemd/system/g98-backend-tunnel.service <<'EOF'
[Unit]
Description=G98 Restricted Reverse SSH Tunnel to Backend Control Plane
After=network-online.target g98-api.service
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=/etc/g98/backend-tunnel.env
ExecStart=/usr/bin/ssh -NT -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes -o StrictHostKeyChecking=accept-new -i ${TUNNEL_KEY} -p ${TUNNEL_PORT} -R ${REMOTE_BIND}:${REMOTE_PORT}:127.0.0.1:${LOCAL_PORT} ${TUNNEL_USER}@${TUNNEL_HOST}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/g98-api.service <<EOF
[Unit]
Description=G98 CloudPhone Management HTTP API (v2.0)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
Environment=G98_BOARD_ID=${BOARD_ID}
EnvironmentFile=-/etc/g98/backend-tunnel.env
ExecStart=/usr/bin/python3 /root/cloudphone_api.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

if [[ -f /root/g98-thermald.py ]]; then
  cat > /etc/systemd/system/g98-thermald.service <<'EOF'
[Unit]
Description=G98 RK3588 Dynamic Thermal Governor & Runaway Process Watchdog
After=multi-user.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 /root/g98-thermald.py
Restart=always
RestartSec=3
Nice=-5

[Install]
WantedBy=multi-user.target
EOF
fi

# Avoid aggressive USB swap thrashing on 16GB RK3588 boards under WeChat workloads
cat > /etc/sysctl.d/99-g98-memory.conf <<'EOF'
vm.swappiness = 20
vm.page-cluster = 0
vm.vfs_cache_pressure = 50
EOF
sysctl --system >/dev/null 2>&1 || true
if [[ -x /usr/local/bin/g98-zram-setup.sh && -f /etc/systemd/system/g98-zram.service ]]; then
  systemctl enable --now g98-zram.service >/dev/null 2>&1 || true
fi

systemctl daemon-reload
systemctl enable --now g98-api.service
systemctl enable --now g98-backend-tunnel.service
[[ -f /etc/systemd/system/g98-thermald.service ]] && systemctl enable --now g98-thermald.service

sleep 1
echo "[CHECK] Local /health:"
curl -s http://127.0.0.1:${LOCAL_API_PORT}/health || true
echo ""

echo "============================================================"
echo "BOARD ONBOARDING READY (board_id=${BOARD_ID})"
echo "------------------------------------------------------------"
echo "1) Run this on Aliyun (${ALIYUN_HOST}) to authorize tunnel:"
echo ""
echo "bash /opt/g98-ops/aliyun_register_board.sh \\"
echo "  --board-id ${BOARD_ID} \\"
echo "  --tunnel-port ${TUNNEL_PORT} \\"
echo "  --pubkey \"${PUBKEY}\""
echo ""
echo "2) Register in XSHHR control plane:"
echo "   board_id  = ${BOARD_ID}"
echo "   api_base  = http://${REMOTE_BIND}:${TUNNEL_PORT}"
echo "   api_token = ${TOKEN}"
echo "============================================================"
