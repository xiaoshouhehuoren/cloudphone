#!/usr/bin/env bash
# Aliyun Control Plane Board Registration Script (runs on Aliyun host as root)
# Idempotently registers a G98 board tunnel public key with strict permitlisten isolation.
# Usage:
#   bash aliyun_register_board.sh --board-id g98-02 --tunnel-port 19002 --pubkey "ssh-ed25519 AAAA... g98-02"
set -euo pipefail

BOARD_ID=""
TUNNEL_PORT=""
PUBKEY=""
TUNNEL_USER="g98tunnel"
REMOTE_BIND="172.18.0.1"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --board-id) BOARD_ID="$2"; shift 2 ;;
    --tunnel-port) TUNNEL_PORT="$2"; shift 2 ;;
    --pubkey) PUBKEY="$2"; shift 2 ;;
    --tunnel-user) TUNNEL_USER="$2"; shift 2 ;;
    --remote-bind) REMOTE_BIND="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 --board-id g98-02 --tunnel-port 19002 --pubkey 'ssh-ed25519 ...'"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$BOARD_ID" || -z "$TUNNEL_PORT" || -z "$PUBKEY" ]]; then
  echo "ERROR: --board-id, --tunnel-port, and --pubkey are required." >&2
  exit 2
fi

if ! [[ "$TUNNEL_PORT" =~ ^19[0-9]{3}$ ]]; then
  echo "ERROR: --tunnel-port must be in 19000..19999 (got $TUNNEL_PORT)." >&2
  exit 2
fi

if ! [[ "$PUBKEY" =~ ^ssh-(ed25519|rsa)[[:space:]]+[A-Za-z0-9+/=]+ ]]; then
  echo "ERROR: --pubkey does not look like a valid OpenSSH public key." >&2
  exit 2
fi

if ! id "$TUNNEL_USER" >/dev/null 2>&1; then
  useradd -m -s /sbin/nologin "$TUNNEL_USER"
  echo "[OK] Created restricted user $TUNNEL_USER"
fi

AUTH_DIR="/home/${TUNNEL_USER}/.ssh"
AUTH_FILE="${AUTH_DIR}/authorized_keys"
mkdir -p "$AUTH_DIR"
touch "$AUTH_FILE"
chmod 700 "$AUTH_DIR"
chmod 600 "$AUTH_FILE"
chown -R "${TUNNEL_USER}:${TUNNEL_USER}" "$AUTH_DIR"

if grep -q "permitlisten=\"${REMOTE_BIND}:${TUNNEL_PORT}\"" "$AUTH_FILE"; then
  if ! grep -q "# board=${BOARD_ID}$" "$AUTH_FILE"; then
    echo "ERROR: Port ${REMOTE_BIND}:${TUNNEL_PORT} is already assigned to another board in $AUTH_FILE" >&2
    grep "permitlisten=\"${REMOTE_BIND}:${TUNNEL_PORT}\"" "$AUTH_FILE" >&2
    exit 1
  fi
fi

TMP_FILE="$(mktemp)"
grep -v "# board=${BOARD_ID}$" "$AUTH_FILE" > "$TMP_FILE" || true
printf 'restrict,port-forwarding,permitlisten="%s:%s" %s # board=%s\n' \
  "$REMOTE_BIND" "$TUNNEL_PORT" "$PUBKEY" "$BOARD_ID" >> "$TMP_FILE"
mv -f "$TMP_FILE" "$AUTH_FILE"
chmod 600 "$AUTH_FILE"
chown "${TUNNEL_USER}:${TUNNEL_USER}" "$AUTH_FILE"

echo "[OK] Registered ${BOARD_ID} -> ${REMOTE_BIND}:${TUNNEL_PORT} in ${AUTH_FILE}"
echo "[INFO] Active bindings:"
grep -n 'permitlisten=' "$AUTH_FILE" || true
