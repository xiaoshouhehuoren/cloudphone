/*
 * MediaTek / Redmi K50 Series Thermal HAL 2.0 Service
 */

#define LOG_TAG "android.hardware.thermal@2.0-service.mtk"

#include <android-base/logging.h>
#include <hidl/HidlTransportSupport.h>
#include <signal.h>

#include "Thermal.h"

using ::android::OK;
using ::android::status_t;
using ::android::hardware::configureRpcThreadpool;
using ::android::hardware::joinRpcThreadpool;
using ::android::hardware::thermal::V2_0::IThermal;
using ::android::hardware::thermal::V2_0::implementation::Thermal;

static int shutdownService() {
    LOG(ERROR) << "Thermal Service is shutting down.";
    return 1;
}

int main(int /* argc */, char** /* argv */) {
    signal(SIGPIPE, SIG_IGN);

    android::sp<IThermal> service = new Thermal();
    if (service == nullptr) {
        LOG(ERROR) << "Error creating Thermal HAL instance.";
        return shutdownService();
    }

    configureRpcThreadpool(1, true /* callerWillJoin */);

    status_t status = service->registerAsService();
    if (status != OK) {
        LOG(ERROR) << "Could not register Thermal HAL service (" << status << ")";
        return shutdownService();
    }

    LOG(INFO) << "Thermal HAL 2.0 service registered.";
    joinRpcThreadpool();
    return shutdownService();
}
