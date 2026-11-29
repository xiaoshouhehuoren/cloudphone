// G98: direct HIDL service registration (not passthrough)
#include <android/hardware/camera/provider/2.4/ICameraProvider.h>
#include <hidl/LegacySupport.h>
#include <hidl/HidlTransportSupport.h>
#include <binder/ProcessState.h>
#include <hidl/HidlTransportSupport.h>
// G98_HWB
#include <log/log.h>
#include <unistd.h>
#include <cstdio>
#include <csignal>
// G98_RAW
#include "CameraProvider_2_4.h"
#include "LegacyCameraProviderImpl_2_4.h"

using android::hardware::configureRpcThreadpool;
using android::hardware::joinRpcThreadpool;
using android::hardware::camera::provider::V2_4::ICameraProvider;
using android::hardware::camera::provider::V2_4::implementation::CameraProvider;
using android::hardware::camera::provider::V2_4::implementation::LegacyCameraProviderImpl_2_4;

int main() {
    // Ignore SIGPIPE so closing stdout early (e.g. dumpsys media.camera | grep -m1 / head)
    // during HIDL debug() never terminates the camera provider process.
    signal(SIGPIPE, SIG_IGN);
    android::ProcessState::initWithDriver("/dev/vndbinder");
    ALOGI("G98 camera provider starting (G98_SIGPIPE_IGN)");
    configureRpcThreadpool(6, true);
    android::sp<ICameraProvider> provider = new CameraProvider<LegacyCameraProviderImpl_2_4>();
    if (provider == nullptr) { ALOGE("G98 provider null"); return 1; }
    android::status_t st = provider->registerAsService("legacy/0");
    ALOGI("G98 registerAsService status=%d", (int)st);
    if (st != android::OK) { ALOGE("G98 register failed"); return 1; }
    joinRpcThreadpool();
    return 0;
}