// Custom HandleImporter: bypasses the HIDL mapper HAL (which deadlocks in this
// container) but still gives every imported buffer a *provider-owned* native
// handle.  The original version returned the caller's pointer unchanged, so the
// handle cached in CameraDeviceSession::mCirculatingBuffers pointed into the
// HIDL parcel of a finished transaction.  After that transaction was recycled
// the cached pointer became dangling, which is exactly what produced
// "numFds=778332527 numInts=1685217640", `native_handle_clone` failures,
// gralloc lock -22 and the 100% CPU provider spin.
//
// Fix: deep-clone the handle (duplicates every dma-buf fd) and register it with
// the local legacy gralloc module.  Freeing does the mirror operation.
#include "HandleImporter.h"

#include <hardware/gralloc.h>
#include <hardware/hardware.h>
#include <log/log.h>
#include <unistd.h>

namespace android {
namespace hardware {
namespace camera {
namespace common {
namespace V1_0 {
namespace helper {

using android::hardware::graphics::mapper::V2_0::IMapper;
using android::hardware::graphics::mapper::V2_0::YCbCrLayout;

HandleImporter::HandleImporter() {}

static gralloc_module_t const* getGralloc() {
    static gralloc_module_t const* cached = nullptr;
    static bool tried = false;
    if (!tried) {
        tried = true;
        const hw_module_t* mod = nullptr;
        if (hw_get_module(GRALLOC_HARDWARE_MODULE_ID, &mod) != 0 || mod == nullptr) {
            ALOGE("G98HI cannot load gralloc module");
            return nullptr;
        }
        cached = reinterpret_cast<gralloc_module_t const*>(mod);
    }
    return cached;
}

bool HandleImporter::importBuffer(buffer_handle_t& handle) {
    if (handle == nullptr) return false;

    // Never trust an incoming header: a malformed handle must not be cloned.
    if (handle->version != static_cast<int>(sizeof(native_handle_t)) ||
        handle->numFds < 0 || handle->numFds > 16 ||
        handle->numInts < 0 || handle->numInts > 128) {
        ALOGE("G98HI rejecting bad handle v=%d fds=%d ints=%d",
              handle->version, handle->numFds, handle->numInts);
        return false;
    }

    // Own a private copy: this dups all fds, so the handle stays valid after
    // the HIDL transaction that carried it goes away.
    native_handle_t* owned = native_handle_clone(handle);
    if (owned == nullptr) {
        ALOGE("G98HI native_handle_clone failed");
        return false;
    }

    gralloc_module_t const* m = getGralloc();
    if (m != nullptr && m->registerBuffer != nullptr) {
        int rc = m->registerBuffer(m, owned);
        if (rc != 0) {
            // Not fatal: the HAL can still mmap the (dup'ed) dma-buf directly.
            ALOGW("G98HI registerBuffer rc=%d (will rely on direct mmap)", rc);
        }
    }

    handle = owned;
    return true;
}

void HandleImporter::freeBuffer(buffer_handle_t handle) {
    if (handle == nullptr) return;

    gralloc_module_t const* m = getGralloc();
    if (m != nullptr && m->unregisterBuffer != nullptr) {
        m->unregisterBuffer(m, handle);
    }
    native_handle_close(handle);
    native_handle_delete(const_cast<native_handle_t*>(handle));
}

bool HandleImporter::importFence(const native_handle_t* handle, int& fd) const {
    if (handle == nullptr || handle->numFds == 0) { fd = -1; return true; }
    fd = dup(handle->data[0]);
    return fd >= 0;
}

void HandleImporter::closeFence(int fd) const { if (fd >= 0) close(fd); }

void* HandleImporter::lock(buffer_handle_t& buf, uint64_t cpuUsage, size_t) {
    gralloc_module_t const* m = getGralloc();
    if (!m || !m->lock) return nullptr;
    void* base = nullptr;
    if (m->lock(m, buf, cpuUsage, 0, 0, 0, 0, &base) != 0) return nullptr;
    return base;
}

void* HandleImporter::lock(buffer_handle_t& buf, uint64_t cpuUsage, const IMapper::Rect& r) {
    gralloc_module_t const* m = getGralloc();
    if (!m || !m->lock) return nullptr;
    void* base = nullptr;
    if (m->lock(m, buf, cpuUsage, r.left, r.top, r.width, r.height, &base) != 0) return nullptr;
    return base;
}

YCbCrLayout HandleImporter::lockYCbCr(buffer_handle_t& buf, uint64_t cpuUsage,
                                     const IMapper::Rect& r) {
    YCbCrLayout out = {};
    gralloc_module_t const* m = getGralloc();
    if (!m || !m->lock_ycbcr) { ALOGE("G98HI no gralloc lock_ycbcr"); return out; }
    android_ycbcr y = {};
    int rc = m->lock_ycbcr(m, buf, cpuUsage, r.left, r.top, r.width, r.height, &y);
    if (rc != 0) { ALOGE("G98HI lock_ycbcr rc=%d", rc); return out; }
    out.y = y.y; out.cb = y.cb; out.cr = y.cr;
    out.yStride = y.ystride; out.cStride = y.cstride; out.chromaStep = y.chroma_step;
    ALOGV("G98HI lock_ycbcr ok y=%p", out.y);
    return out;
}

status_t HandleImporter::getMonoPlanarStrideBytes(buffer_handle_t&, uint32_t* stride) {
    if (stride) *stride = 0;
    return android::INVALID_OPERATION;
}

int HandleImporter::unlock(buffer_handle_t& buf) {
    gralloc_module_t const* m = getGralloc();
    if (m && m->unlock) {
        m->unlock(m, buf);
        return 0;
    }
    return -1;
}

}  // helper
}  // V1_0
}  // common
}  // camera
}  // hardware
}  // android
