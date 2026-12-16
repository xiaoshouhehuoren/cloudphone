#!/usr/bin/env bash
# Reproducible Dockerfile builder for g98/redroid-panthor-rt:13-fuxi-v6 (runs on RK3588 board).
# Prerequisites in /root/rt_v89/:
#   - framework_v89.jar     (Android 13 framework.jar with classes5.dex = pure RT v89 SalesPartnerHookRuntime)
#   - rt.dex                (com.salespartner.workphone.rt.SpBridge + callback bridge)
#   - libsalespartner_rt.so (arm64 native runtime from rom-rt-v84-src)
#   - agent-signed.apk      (WorkPhoneAgent 1.15.10-rt-m3 / 2000038, API 33, signed with workphone.keystore)
#   - probe-signed.apk      (WorkPhoneWechatProbe 1.11.12-rt-m2m3 / 2000033, API 33, signed with workphone.keystore)
# Plus host artifacts in /root/artifacts/, /root/camera_v7.so, and /root/g98-sensors.dex.
set -euo pipefail

WORK_DIR="${1:-/root/rt_v89}"
TAG="${2:-g98/redroid-panthor-rt:13-fuxi-v6}"
VINTF_SRC="${3:-}"
BASE_IMAGE="${G98_BASE_IMAGE:-g98/redroid-panthor-rt:13-fuxi-v3}"
ENFORCE_HIDDEN_API="${G98_ENFORCE_HIDDEN_API:-0}"

cd "$WORK_DIR"

for f in framework_v89.jar rt.dex libsalespartner_rt.so agent-signed.apk probe-signed.apk; do
  [[ -f "$f" ]] || { echo "ERROR: missing $WORK_DIR/$f" >&2; exit 1; }
done

cp /root/artifacts/android.hardware.camera.provider@2.4-service ./camera.provider-2.4-service
cp /root/camera_v7.so ./camera_v7.so
cp /root/g98-sensors.dex ./g98-sensors.dex
cp /root/artifacts/g98-sensors.rc ./g98-sensors.rc
cp /root/artifacts/g98-sensors.sh ./g98-sensors.sh
cp /root/artifacts/g98_sensors_trace.bin.gz ./g98_sensors_trace.bin.gz
cp /root/artifacts/media_profiles_V1_0.xml ./media_profiles_V1_0.xml
cp /root/artifacts/libstagefright_soft_avcenc.so ./libstagefright_soft_avcenc.so
cp /root/artifacts/g98-excluded-hardware.xml ./g98-excluded-hardware.xml
# K50 人格 / 去 redroid 化的 vendor 侧补丁（等长字符串替换过，见 docs/G98-微信可见面审计.md）
cp /root/artifacts/redroid.common.rc.patched ./redroid.common.rc
cp /root/artifacts/hwcomposer.mt6983.so ./hwcomposer.mt6983.so
cp /root/artifacts/hwcomposer.redroid.so ./hwcomposer.redroid.so
cp /root/artifacts/gpu_config.sh ./gpu_config.sh
cp /root/artifacts/mtk-radio-engine ./mtk-radio-engine
cp /root/artifacts/atmodem.rc ./atmodem.rc
grep -q -- '-s /data/vendor/radio/atmodem.sock' ./atmodem.rc

if [[ -n "$VINTF_SRC" && -f "$VINTF_SRC" ]]; then
  cp "$VINTF_SRC" ./vintf_manifest.xml
elif [[ ! -f ./vintf_manifest.xml ]]; then
  docker cp wx1:/vendor/etc/vintf/manifest.xml ./vintf_manifest.xml
fi
grep -q "android.hardware.sensors" ./vintf_manifest.xml

# 不再声明 force-queryable：Probe->Agent 回调改用 AgentCallerVerifier 的证书哈希回退
# （G98_SIGNER_SHA256），第三方 App 看不到工作手机组件（pkg.ours 检查项要求）。

# fuxi 自带的 camera.provider@2.7-external-service 在 redroid 上注册 external/0 必失败
# （Abort message: 'Error while registering provider service: -2147483648'），init 每 5s 重启一次，
# 并把 cameraserver 的 device 列表污染成 12 路。镜像里直接换成 disabled 桩，彻底不启动。
cat > camera-provider-2.7-ext.rc <<'EOF'
# G98: fuxi 2.7 external provider 在 redroid 不可用，显式禁用（原 unit 见 .g98bak）
service vendor.camera-provider-2-7-ext /system/bin/true
    class late_start
    disabled
    oneshot
EOF

chmod 0644 framework_v89.jar rt.dex libsalespartner_rt.so agent-signed.apk probe-signed.apk \
  camera_v7.so g98-sensors.dex g98-sensors.rc g98_sensors_trace.bin.gz \
  media_profiles_V1_0.xml libstagefright_soft_avcenc.so vintf_manifest.xml g98-excluded-hardware.xml \
  camera-provider-2.7-ext.rc \
  redroid.common.rc hwcomposer.mt6983.so hwcomposer.redroid.so atmodem.rc
chmod 0755 g98-sensors.sh camera.provider-2.4-service gpu_config.sh mtk-radio-engine

# Opt-in hidden-API enforcement: build a separate cleaned base image (never overwrite the
# source tag) and derive the RT image from it.  Disabled by default.
if [[ "$ENFORCE_HIDDEN_API" == "1" ]]; then
  CLEAN_BASE="${BASE_IMAGE}-hiddenapi"
  bash "$(dirname -- "$0")/build_hiddenapi_enforced.sh" "$BASE_IMAGE" "$CLEAN_BASE"
  BASE_IMAGE="$CLEAN_BASE"
fi

# NOTE: Redroid container image has no /bin/sh for Dockerfile RUN layers; use host chmod + pure COPY.
cat > Dockerfile <<EOF
FROM $BASE_IMAGE

COPY camera.provider-2.4-service /vendor/bin/hw/android.hardware.camera.provider@2.4-service
COPY framework_v89.jar /system/framework/framework.jar
COPY rt.dex /system_ext/etc/salespartner/rt.dex
COPY libsalespartner_rt.so /system_ext/lib64/libsalespartner_rt.so

COPY agent-signed.apk /system/product/app/WorkPhoneAgent/WorkPhoneAgent.apk
COPY probe-signed.apk /system/product/app/WorkPhoneWechatProbe/WorkPhoneWechatProbe.apk

COPY camera_v7.so /vendor/lib64/hw/camera.redroid.so
COPY camera_v7.so /vendor/lib64/hw/camera.mt6983.so
COPY media_profiles_V1_0.xml /vendor/etc/media_profiles_V1_0.xml
COPY libstagefright_soft_avcenc.so /vendor/lib/libstagefright_soft_avcenc.so

COPY g98-sensors.dex /vendor/etc/g98-sensors.dex
COPY g98-sensors.rc /vendor/etc/init/g98-sensors.rc
COPY g98-sensors.sh /vendor/bin/g98-sensors.sh
COPY g98_sensors_trace.bin.gz /vendor/etc/g98_sensors_trace.bin.gz

COPY redroid.common.rc /vendor/etc/init/redroid.common.rc
COPY hwcomposer.mt6983.so /vendor/lib64/hw/hwcomposer.mt6983.so
COPY hwcomposer.redroid.so /vendor/lib64/hw/hwcomposer.redroid.so
COPY gpu_config.sh /vendor/bin/gpu_config.sh
COPY vintf_manifest.xml /vendor/etc/vintf/manifest.xml
COPY g98-excluded-hardware.xml /system/etc/permissions/g98-excluded-hardware.xml
COPY camera-provider-2.7-ext.rc /vendor/etc/init/android.hardware.camera.provider@2.7-external-service.rc
COPY mtk-radio-engine /vendor/bin/mtk-radio-engine
COPY atmodem.rc /vendor/etc/init/atmodem.rc
EOF

docker build -t "$TAG" .
docker images "$TAG" --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.Size}}'
