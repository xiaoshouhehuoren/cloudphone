#!/usr/bin/env bash
# Cross-compile android.hardware.thermal@2.0-service.mtk (arm64 Android 13)
# Replaces AOSP /vendor/bin/hw/android.hardware.thermal@2.0-service.mock
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
cd "$ROOT"

A="aosp"
LC="$A/a13_external_libcxx"
C="$A/a13_platform_system_core"
B="$A/a13_platform_system_libbase"
G="$A/a13_platform_system_logging"
N="$A/a13_platform_frameworks_native"
HD="$A/a13_platform_system_libhidl"
SRC_DIR="cloudphone/hal/thermal2_0"
HIDL_GEN="${HIDL_GEN:-tmp_thermal_build/hidl_gen}"
OUT_DIR="${OUT_DIR:-tmp_thermal_build}"
NDK="android-ndk-r26d/toolchains/llvm/prebuilt/windows-x86_64/bin/aarch64-linux-android33-clang++.exe"

mkdir -p "$OUT_DIR"
export TMPDIR="$OUT_DIR" TMP="$OUT_DIR" TEMP="$OUT_DIR"

INCS=(
  "-I$HIDL_GEN"
  "-Ihidl-out"
  "-Ihidl-src-out"
  "-I$SRC_DIR"
  "-I$A/a13_platform_system_libhwbinder/include"
  "-I$A/a13_platform_system_libfmq/include"
  "-I$A/a13_platform_system_libfmq/base"
  "-I$HD/libhidlmemory/include"
  "-I$HD/transport/include"
  "-I$HD/base/include"
  "-I$B/include"
  "-I$C/libcutils/include"
  "-I$C/libsystem/include"
  "-I$C/libutils/include"
  "-I$G/liblog/include"
  "-I$N/libs/binder/include"
  "-I$N/libs/utils/include"
)

CXXFLAGS=(
  -std=c++17 -fPIC -O2 -fno-rtti
  -fvisibility=hidden -fvisibility-inlines-hidden
  -nostdinc++ "-I$LC/include"
)

SRCS=(
  "$HIDL_GEN/android/hardware/thermal/1.0/ThermalAll.cpp"
  "$HIDL_GEN/android/hardware/thermal/1.0/types.cpp"
  "$HIDL_GEN/android/hardware/thermal/2.0/ThermalAll.cpp"
  "$HIDL_GEN/android/hardware/thermal/2.0/ThermalChangedCallbackAll.cpp"
  "$HIDL_GEN/android/hardware/thermal/2.0/types.cpp"
  "$SRC_DIR/Thermal.cpp"
  "$SRC_DIR/service.cpp"
)

# Patch hidl-gen 10.0 output for Android 13 libhidl (same compat transform used in hidl-src-out)
for f in "$HIDL_GEN"/android/hardware/thermal/*/*All.cpp; do
  [ -f "$f" ] || continue
  sed -i     -e 's/auto prio = ::android::hardware::details::gServicePrioMap->get(_hidl_impl, {SCHED_NORMAL, 0});/struct { int sched_policy; int prio; } prio = {SCHED_NORMAL, 0};/g'     -e 's/setRequestingSid(::android::hardware::details::gServiceSidMap->get(_hidl_impl, false));/setRequestingSid(false);/g'     "$f"
done

OBJS=()
i=0
for s in "${SRCS[@]}"; do
  i=$((i + 1))
  o="$OUT_DIR/th_${i}.o"
  "$NDK" "${CXXFLAGS[@]}" -c -o "$o" "$s" "${INCS[@]}"
  OBJS+=("$o")
done

OUT_BIN="android.hardware.thermal@2.0-service.mtk"
"$NDK" -Wl,--allow-multiple-definition -o "$OUT_BIN" "${OBJS[@]}" -Llinklibs/ll -lhidlbase -lutils -lcutils -llog -lbase -lbinder -lc++ -ldl

ls -lh "$OUT_BIN"
