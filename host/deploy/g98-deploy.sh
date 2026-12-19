#!/usr/bin/env bash
# g98-deploy.sh —— 在板子上把一个发布版本切到 wx1 容器，带健康门与自动回滚。
# 用法：
#   g98-deploy.sh <image-tag>             # 指定镜像 tag 部署
#   g98-deploy.sh --latest                # 按线上 manifest 的最新版本部署
#   g98-deploy.sh --check                 # 只对当前容器跑一遍健康门
#   g98-deploy.sh --latest --dry-run      # 只打印计划，不动容器
#   可选：--tar <local.tar.gz>  --manifest <url|file>  --health-timeout 360  --keep 3
set -euo pipefail

PUBLIC_MANIFEST="${G98_MANIFEST:-https://sales-ck1.kuaihuoyun.com/rom-ota/g98/stable/manifest.json}"
PROD_HOST=192.168.6.251
PROD_PORT=32409
PROD_KEY=/root/.ssh/g98_tunnel_ed25519
REMOTE_ROM=/opt/workphone-ota/g98/rom
TOKEN_FILE=/etc/g98/cloudphone.token
STATE=/etc/g98/ota-state.json
LOG=/var/log/g98-deploy.log
KEEP=3
HEALTH_TIMEOUT=360
TARGET=""; TAR_FILE=""; DRY=0; CHECK_ONLY=0; MANIFEST="$PUBLIC_MANIFEST"; LATEST=0; M_SEQ=""; M_SHA=""; M_URL=""; M_FILE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --latest) LATEST=1; shift;;
    --check) CHECK_ONLY=1; shift;;
    --dry-run) DRY=1; shift;;
    --tar) TAR_FILE="$2"; shift 2;;
    --manifest) MANIFEST="$2"; shift 2;;
    --health-timeout) HEALTH_TIMEOUT="$2"; shift 2;;
    --keep) KEEP="$2"; shift 2;;
    -h|--help) sed -n '2,10p' "$0"; exit 0;;
    -*) echo "unknown option: $1" >&2; exit 2;;
    *) TARGET="$1"; shift;;
  esac
done

exec > >(tee -a "$LOG") 2>&1
echo "===== $(date -Iseconds) g98-deploy ====="

TOKEN=$(cat "$TOKEN_FILE" 2>/dev/null || true)
prod_ssh() { ssh -p "$PROD_PORT" -i "$PROD_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@"$PROD_HOST" "$@"; }

health_once() {
  local boot ss cam wx js
  boot=$(docker exec wx1 getprop sys.boot_completed 2>/dev/null | tr -d '\r') || return 1
  [ "$boot" = "1" ] || return 1
  ss=$(docker exec wx1 pidof system_server 2>/dev/null | tr -d '\r') || return 1
  [ -n "$ss" ] || return 1
  cam=$(docker exec wx1 getprop init.svc.vendor.camera-provider-2-4-legacy 2>/dev/null | tr -d '\r') || return 1
  [ "$cam" = "running" ] || return 1
  wx=$(docker exec wx1 pidof com.tencent.mm 2>/dev/null | tr -d '\r') || return 1
  [ -n "$wx" ] || return 1
  js=$(curl -sf -m 5 -H "X-Cloudphone-Token: $TOKEN" http://127.0.0.1:8098/api/v1/instances/wx1/agent 2>/dev/null) || return 1
  printf '%s' "$js" | python3 -c '
import json,sys
def find(o,k):
    if isinstance(o,dict):
        for kk,v in o.items():
            if kk==k and v: return v
            r=find(v,k)
            if r: return r
    elif isinstance(o,list):
        for v in o:
            r=find(v,k)
            if r: return r
    return None
d=json.load(sys.stdin)
sys.exit(0 if find(d,"agent_version") and find(d,"probe_version") else 1)' || return 1
  sleep 15
  local ss2; ss2=$(docker exec wx1 pidof system_server 2>/dev/null | tr -d '\r') || return 1
  [ "$ss2" = "$ss" ] || return 1
  return 0
}

health_gate() {
  local timeout="$1" i=0
  while [ "$i" -lt "$timeout" ]; do
    if health_once; then echo "health: PASS (${i}s)"; return 0; fi
    sleep 10; i=$((i+10))
  done
  echo "health: FAIL after ${timeout}s"
  docker exec wx1 getprop sys.boot_completed 2>/dev/null | tr -d '\r' | sed 's/^/  boot_completed=/'
  docker exec wx1 logcat -d -t 200 2>/dev/null | grep -a -E "FATAL|DeadSystem|probe_hello|system_server" | tail -8 || true
  return 1
}

if [ "$CHECK_ONLY" = "1" ]; then
  if health_gate 60; then exit 0; else exit 3; fi
fi

if [ "$LATEST" = "1" ] || [ -z "$TARGET" ]; then
  [ "$LATEST" = "1" ] || { echo "需要 <image-tag> 或 --latest" >&2; exit 2; }
  MJ=$(curl -sf -m 10 "$MANIFEST" 2>/dev/null || cat "$MANIFEST" 2>/dev/null || true)
  [ -n "$MJ" ] || { echo "拉不到 manifest: $MANIFEST" >&2; exit 2; }
  eval "$(printf '%s' "$MJ" | python3 -c '
import json,sys,shlex
d=json.load(sys.stdin); im=d.get("image") or {}
print("M_SEQ=%s" % d.get("sequence",0))
print("TARGET=%s" % shlex.quote(im.get("tag","")))
print("M_URL=%s" % shlex.quote(im.get("url","")))
print("M_SHA=%s" % shlex.quote(im.get("sha256","")))
print("M_FILE=%s" % shlex.quote(im.get("file","")))')"
  [ -n "$TARGET" ] || { echo "manifest 里没有 image.tag" >&2; exit 2; }
fi

CUR_TAG=$(docker inspect wx1 --format '{{.Config.Image}}' 2>/dev/null || echo "")
echo "target=$TARGET current=${CUR_TAG:-none}"

image_present() { docker image inspect "$1" >/dev/null 2>&1; }

if image_present "$TARGET"; then
  echo "image already local, skip download"
else
  LOCAL="$TAR_FILE"
  if [ -z "$LOCAL" ]; then LOCAL="/srv/g98-ota/$(basename "${M_FILE:-$TARGET.tar.gz}")"; fi
  if [ ! -f "$LOCAL" ]; then
    if [ "$DRY" = "1" ]; then
      echo "[dry-run] 会下载 ${M_URL:-$REMOTE_ROM/$(basename "$LOCAL")} -> $LOCAL"
    else
      echo "== download =="
      if prod_ssh "test -f $REMOTE_ROM/$(basename "$LOCAL")" 2>/dev/null; then
        prod_ssh "cat $REMOTE_ROM/$(basename "$LOCAL")" > "$LOCAL.part"
      else
        curl -fL --retry 3 -C - -o "$LOCAL.part" "$M_URL"
      fi
      mv "$LOCAL.part" "$LOCAL"
    fi
  fi
  if [ -n "$M_SHA" ] && [ -f "$LOCAL" ]; then
    echo -n "sha256 verify: "
    echo "$M_SHA  $LOCAL" | sha256sum -c - || { echo "校验失败" >&2; exit 2; }
  fi
  if [ "$DRY" = "1" ]; then
    echo "[dry-run] 会 docker load $LOCAL"
  else
    echo "== docker load =="
    gunzip -c "$LOCAL" | docker load
  fi
fi

if [ "$DRY" = "1" ]; then
  echo "[dry-run] 计划：stop/rm wx1 -> G98_IMAGE=$TARGET /srv/redroid/wx-start.sh 1 -> 健康门 ${HEALTH_TIMEOUT}s -> 失败回滚 ${CUR_TAG:-<无>}"
  exit 0
fi

STATE_BEFORE=$(python3 -c 'import sys
try: print(open(sys.argv[1]).read())
except Exception: print("{\"history\":[]}")' "$STATE" 2>/dev/null || echo '{"history":[]}')

docker stop wx1 >/dev/null 2>&1 || true
docker rm -f wx1 >/dev/null 2>&1 || true
rm -rf /srv/redroid/wx1/dalvik-cache/arm64/system@product@app@WorkPhone* 2>/dev/null || true
echo "== start wx1 with $TARGET =="
G98_IMAGE="$TARGET" /srv/redroid/wx-start.sh 1 >/dev/null 2>&1 || echo "wx-start.sh 返回非零" >&2

RESULT=ok
if ! health_gate "$HEALTH_TIMEOUT"; then
  RESULT=rolled_back
  echo "!! 健康门未过，回滚到 ${CUR_TAG:-无}"
  if [ -n "$CUR_TAG" ] && image_present "$CUR_TAG"; then
    docker stop wx1 >/dev/null 2>&1 || true
    docker rm -f wx1 >/dev/null 2>&1 || true
    G98_IMAGE="$CUR_TAG" /srv/redroid/wx-start.sh 1 >/dev/null 2>&1 || true
    health_gate 180 || echo "!! 回滚后健康门仍未过，需要人工介入"
  else
    echo "!! 没有可回滚镜像"
  fi
fi

python3 - "$STATE" "$RESULT" "$TARGET" "$CUR_TAG" "${M_SEQ:-0}" "$STATE_BEFORE" <<'PY'
import json,sys,datetime
path,result,target,prev,seq,before=sys.argv[1:7]
try: st=json.loads(before)
except Exception: st={"history":[]}
st.setdefault("history",[])
st["sequence"]=int(seq or 0); st["image_tag"]=target
st["deployed_at"]=datetime.datetime.now().astimezone().isoformat(timespec="seconds")
st["result"]=result; st["previous_tag"]=prev or None
st["history"].append({"at":st["deployed_at"],"tag":target,"prev":prev or None,"result":result,"sequence":int(seq or 0)})
st["history"]=st["history"][-20:]
open(path,"w",encoding="utf-8").write(json.dumps(st,ensure_ascii=False,indent=2)+"\n")
print("state:",path,result)
PY

if [ "$RESULT" = "ok" ]; then
  echo "== 保留最近 $KEEP 个镜像 tag =="
  docker images 'g98/redroid-panthor-rt' --format '{{.Tag}} {{.CreatedAt}}' | sort -k2 -r | tail -n +$((KEEP+1)) | awk '{print $1}' | while read -r t; do
    if [ -n "$t" ] && [ "$t" != "<none>" ] && [ "g98/redroid-panthor-rt:$t" != "$TARGET" ]; then
      docker rmi "g98/redroid-panthor-rt:$t" >/dev/null 2>&1 || true
    fi
  done
  echo "DEPLOY_OK $TARGET"
  exit 0
else
  echo "DEPLOY_ROLLED_BACK $TARGET -> ${CUR_TAG:-}"
  exit 3
fi
