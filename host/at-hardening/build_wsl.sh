#!/bin/bash
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
AOSP=${AOSP:-/opt/aosp}
JOBS=${JOBS:-16}
MOD=$AOSP/system/core/g98_atmodemd
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$AOSP/prebuilts/clang/host/linux-x86/llvm-binutils:$PATH
mkdir -p "$MOD" "$HERE/bin"
cp "$HERE/../atmodemd.c" "$HERE/at_unix_client.c" "$HERE/Android.bp" "$MOD/"
cd "$AOSP"
source build/envsetup.sh
lunch aosp_arm64-userdebug
m -j"$JOBS" mtk-radio-engine g98_at_unix_client
ENGINE=$AOSP/out/target/product/generic_arm64/vendor/bin/mtk-radio-engine
CLIENT=$AOSP/out/target/product/generic_arm64/system/bin/g98_at_unix_client
test -s "$ENGINE"
test -s "$CLIENT"
file "$ENGINE" "$CLIENT"
llvm-readelf -d "$ENGINE" | awk '/NEEDED/'
cp "$ENGINE" "$HERE/bin/mtk-radio-engine"
cp "$CLIENT" "$HERE/bin/g98_at_unix_client"
sha256sum "$HERE/bin/mtk-radio-engine" "$HERE/bin/g98_at_unix_client"
