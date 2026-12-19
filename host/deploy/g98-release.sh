#!/usr/bin/env bash
# g98-release.sh —— 把一个已构建好的 redroid 镜像打包成 OTA 发布物，上传到 prod。
# 用法（在板子上跑）：
#   g98-release.sh <image-tag> [--sequence N] [--apps-dir DIR --agent-version V --agent-code C --probe-version V --probe-code C]
#                                [--no-image] [--no-upload] [--notes "..."]
# 产物：
#   本地 /srv/g98-ota/releases/<seq>/{manifest.json,apps.json?,<tag>.tar.gz}
#   prod  /opt/workphone-ota/g98/stable/{manifest.json,apps.json?}
#         /opt/workphone-ota/g98/rom/<tag>.tar.gz
set -euo pipefail

PROD_HOST=192.168.6.251
PROD_PORT=32409
PROD_USER=root
PROD_KEY=/root/.ssh/g98_tunnel_ed25519
REMOTE_DIR=/opt/workphone-ota/g98
PUBLIC_BASE=https://sales-ck1.kuaihuoyun.com/rom-ota/g98
WORK=/srv/g98-ota
SIGNER_SHA256=07ead97511f90d9424fb0ab2caa96a0edea3dc670a82670513e01e426ef22c91

TAG=""; SEQUENCE=""; APPS_DIR=""; AGENT_VER=""; AGENT_CODE=""; PROBE_VER=""; PROBE_CODE=""
DO_IMAGE=1; DO_UPLOAD=1; NOTES=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --sequence) SEQUENCE="$2"; shift 2;;
    --apps-dir) APPS_DIR="$2"; shift 2;;
    --agent-version) AGENT_VER="$2"; shift 2;;
    --agent-code) AGENT_CODE="$2"; shift 2;;
    --probe-version) PROBE_VER="$2"; shift 2;;
    --probe-code) PROBE_CODE="$2"; shift 2;;
    --notes) NOTES="$2"; shift 2;;
    --no-image) DO_IMAGE=0; shift;;
    --no-upload) DO_UPLOAD=0; shift;;
    -h|--help) sed -n '2,12p' "$0"; exit 0;;
    -*) echo "unknown option: $1" >&2; exit 2;;
    *) TAG="$1"; shift;;
  esac
done
[[ -n "$TAG" ]] || { echo "usage: g98-release.sh <image-tag> [opts]" >&2; exit 2; }
mkdir -p "$WORK/releases"

prod_ssh() { ssh -p "$PROD_PORT" -i "$PROD_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "$PROD_USER@$PROD_HOST" "$@"; }
prod_scp() { scp -P "$PROD_PORT" -i "$PROD_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "$@" ; }

# ---------- 1. 解析当前线上 sequence，推导本次 ----------
CUR_SEQ=0
if prod_ssh "test -f $REMOTE_DIR/stable/manifest.json" 2>/dev/null; then
  CUR_SEQ=$(prod_ssh "cat $REMOTE_DIR/stable/manifest.json" | python3 -c 'import json,sys; print(int(json.load(sys.stdin).get("sequence",0)))' || echo 0)
fi
[[ -n "$SEQUENCE" ]] || SEQUENCE=$((CUR_SEQ+1))
[[ "$SEQUENCE" -gt "$CUR_SEQ" ]] || { echo "sequence $SEQUENCE <= 线上 $CUR_SEQ，拒绝覆盖" >&2; exit 2; }
REL_DIR="$WORK/releases/$SEQUENCE"
mkdir -p "$REL_DIR"

ROLLBACK_TAG=$(docker inspect wx1 --format '{{.Config.Image}}' 2>/dev/null || echo "")

# ---------- 2. 镜像打包 ----------
IMG_JSON="null"
if [[ "$DO_IMAGE" == "1" ]]; then
  docker image inspect "$TAG" >/dev/null 2>&1 || { echo "镜像不存在: $TAG" >&2; exit 2; }
  SAFE=$(echo "$TAG" | tr '/:' '__')
  TAR="$REL_DIR/$SAFE.tar.gz"
  if [[ ! -f "$TAR" ]]; then
    echo "== docker save $TAG | gzip =="
    docker save "$TAG" | gzip -1 > "$TAR.part"
    mv "$TAR.part" "$TAR"
  fi
  SIZE=$(stat -c %s "$TAR")
  SHA=$(sha256sum "$TAR" | awk '{print $1}')
  IMAGE_ID=$(docker image inspect "$TAG" --format '{{.Id}}')
  IMG_JSON=$(python3 - "$TAG" "$SAFE.tar.gz" "$PUBLIC_BASE/rom/$SAFE.tar.gz" "$SIZE" "$SHA" "$IMAGE_ID" <<'PY'
import json,sys
tag,fn,url,size,sha,iid=sys.argv[1:7]
print(json.dumps({"tag":tag,"file":fn,"url":url,"size":int(size),"sha256":sha,"image_id":iid},ensure_ascii=False))
PY
)
fi

# ---------- 3. manifest ----------
python3 - "$REL_DIR" "$SEQUENCE" "$DO_IMAGE" "$IMG_JSON" "$ROLLBACK_TAG" "$NOTES" "$TAG" <<'PY'
import json,sys,datetime
d,seq,do_image,img_json,rollback,notes,tag=sys.argv[1:8]
now=datetime.datetime.now().astimezone().isoformat(timespec='seconds')
m={"schema":"salespartner.g98/ota/v1","device":"g98","channel":"stable",
   "sequence":int(seq),"version":tag.split(':')[-1],"release_state":"stable",
   "published_at":now,"notes":notes,"rollback_tag":rollback or None,
   "image":json.loads(img_json)}
open(d+"/manifest.json","w",encoding="utf-8").write(json.dumps(m,ensure_ascii=False,indent=2)+"\n")
print("manifest:",d+"/manifest.json")
PY

# ---------- 4. apps.json（可选） ----------
APPS_JSON=""
if [[ -n "$APPS_DIR" ]]; then
  for f in agent-signed.apk probe-signed.apk; do
    [[ -f "$APPS_DIR/$f" ]] || { echo "缺少 $APPS_DIR/$f" >&2; exit 2; }
  done
  [[ -n "$AGENT_VER" && -n "$AGENT_CODE" && -n "$PROBE_VER" && -n "$PROBE_CODE" ]] || {
    echo "--apps-dir 需要同时给 --agent-version/--agent-code/--probe-version/--probe-code" >&2; exit 2; }
  python3 - "$REL_DIR/apps.json" "$SEQUENCE" "$APPS_DIR" "$PUBLIC_BASE/rom" "$SIGNER_SHA256" \
           "$AGENT_VER" "$AGENT_CODE" "$PROBE_VER" "$PROBE_CODE" <<'PY'
import json,sys,os,hashlib
out,seq,adir,base,signer,aver,acode,pver,pcode=sys.argv[1:10]
apps=[]
for pkg,fn,ver,code in (("com.salespartner.workphone.agent","agent-signed.apk",aver,acode),
                        ("com.salespartner.workphone.wechatprobe","probe-signed.apk",pver,pcode)):
    p=os.path.join(adir,fn); b=open(p,"rb").read()
    apps.append({"package":pkg,"version_code":int(code),"version_name":ver,
                 "url":base+"/"+fn,"size":len(b),"sha256":hashlib.sha256(b).hexdigest(),
                 "signer_sha256":signer,"min_sequence":int(seq),"max_sequence":999999})
doc={"schema":"salespartner.g98/apps/v1","device":"g98","channel":"stable","sequence":int(seq),"apps":apps}
open(out,"w",encoding="utf-8").write(json.dumps(doc,ensure_ascii=False,indent=2)+"\n")
print("apps:",out)
PY
  APPS_JSON="$REL_DIR/apps.json"
fi

# ---------- 5. 上传 ----------
if [[ "$DO_UPLOAD" == "1" ]]; then
  prod_ssh "mkdir -p $REMOTE_DIR/stable $REMOTE_DIR/rom"
  if [[ "$DO_IMAGE" == "1" ]]; then
    echo "== upload image tar ($(du -h "$TAR" | cut -f1)) =="
    prod_scp "$TAR" "$PROD_USER@$PROD_HOST:$REMOTE_DIR/rom/" >/dev/null
  fi
  [[ -n "$APPS_JSON" ]] && prod_scp "$APPS_DIR/agent-signed.apk" "$APPS_DIR/probe-signed.apk" "$PROD_USER@$PROD_HOST:$REMOTE_DIR/rom/" >/dev/null
  prod_scp "$REL_DIR/manifest.json" "$PROD_USER@$PROD_HOST:$REMOTE_DIR/stable/manifest.json" >/dev/null
  [[ -n "$APPS_JSON" ]] && prod_scp "$APPS_JSON" "$PROD_USER@$PROD_HOST:$REMOTE_DIR/stable/apps.json.new" >/dev/null \
      && prod_ssh "mv $REMOTE_DIR/stable/apps.json.new $REMOTE_DIR/stable/apps.json"
  echo "uploaded -> $REMOTE_DIR"
fi

echo "== released sequence=$SEQUENCE tag=$TAG rollback=$ROLLBACK_TAG =="
cat "$REL_DIR/manifest.json"
