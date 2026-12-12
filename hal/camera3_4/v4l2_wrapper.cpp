/*
 * Copyright 2016 The Android Open Source Project
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

//#define LOG_NDEBUG 0
#define LOG_TAG "V4L2Wrapper"

#include "v4l2_wrapper.h"

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fcntl.h>
#include <limits>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/time.h>
#include <unistd.h>

#include <android-base/unique_fd.h>
#include <linux/videodev2.h>
#include <sys/stat.h>
#include <sys/types.h>
#include "arc/cached_frame.h"
#include "jpeg_encoder.h"

namespace v4l2_camera_hal {

using arc::AllocatedFrameBuffer;
using arc::SupportedFormat;
using arc::SupportedFormats;
using default_camera_hal::CaptureRequest;

const int32_t kStandardSizes[][2] = {
  // 4:3 still-image sizes only. A phone sensor's full array is 4:3; 16:9 is
  // a video crop and must never become the largest advertised JPEG size, or
  // the device looks like it only has a video capture path.
  {3280, 2464}, // 8MP 4:3
  {2592, 1944}, // 5MP 4:3
  {2048, 1536}, // 3MP 4:3
  {1640, 1232}, // 2MP 4:3
  {1280,  960}, // 1.2MP 4:3
  {1024,  768}, // XGA
  { 640,  480}, // VGA
  { 320,  240}, // QVGA
  { 176,  144}  // QCIF
};

V4L2Wrapper* V4L2Wrapper::NewV4L2Wrapper(const std::string device_path) {
  return new V4L2Wrapper(device_path);
}

V4L2Wrapper::V4L2Wrapper(const std::string device_path)
    : device_path_(std::move(device_path)), connection_count_(0) {}

V4L2Wrapper::~V4L2Wrapper() {}

int V4L2Wrapper::Connect() {
  HAL_LOG_ENTER();
  std::lock_guard<std::mutex> lock(connection_lock_);

  if (connected()) {
    HAL_LOGV("Camera device %s is already connected.", device_path_.c_str());
    ++connection_count_;
    return 0;
  }

  // Open in nonblocking mode (DQBUF may return EAGAIN).
  int fd = TEMP_FAILURE_RETRY(open(device_path_.c_str(), O_RDWR | O_NONBLOCK));
  if (fd < 0) {
    HAL_LOGE("failed to open %s (%s)", device_path_.c_str(), strerror(errno));
    return -ENODEV;
  }
  device_fd_.reset(fd);
  ++connection_count_;

  // Check if this connection has the extended control query capability.
  v4l2_query_ext_ctrl query;
  query.id = V4L2_CTRL_FLAG_NEXT_CTRL | V4L2_CTRL_FLAG_NEXT_COMPOUND;
  extended_query_supported_ = (IoctlLocked(VIDIOC_QUERY_EXT_CTRL, &query) == 0);

  // TODO(b/29185945): confirm this is a supported device.
  // This is checked by the HAL, but the device at device_path_ may
  // not be the same one that was there when the HAL was loaded.
  // (Alternatively, better hotplugging support may make this unecessary
  // by disabling cameras that get disconnected and checking newly connected
  // cameras, so Connect() is never called on an unsupported camera)

  supported_formats_ = GetSupportedFormats();
  qualified_formats_ = StreamFormat::GetQualifiedFormats(supported_formats_);

  return 0;
}

void V4L2Wrapper::Disconnect() {
  HAL_LOG_ENTER();
  std::lock_guard<std::mutex> lock(connection_lock_);

  if (connection_count_ == 0) {
    // Not connected.
    HAL_LOGE("Camera device %s is not connected, cannot disconnect.",
             device_path_.c_str());
    return;
  }

  --connection_count_;
  if (connection_count_ > 0) {
    HAL_LOGV("Disconnected from camera device %s. %d connections remain.",
             device_path_.c_str(), connection_count_);
    return;
  }

  device_fd_.reset(-1);  // Includes close().
  format_.reset();
  {
    std::lock_guard<std::mutex> buffer_lock(buffer_queue_lock_);
    buffers_.clear();
  }
}

// Helper function. Should be used instead of ioctl throughout this class.
template <typename T>
int V4L2Wrapper::IoctlLocked(unsigned long request, T data) {
  // Potentially called so many times logging entry is a bad idea.
  std::lock_guard<std::mutex> lock(device_lock_);

  if (!connected()) {
    HAL_LOGE("Device %s not connected.", device_path_.c_str());
    return -ENODEV;
  }
  return TEMP_FAILURE_RETRY(ioctl(device_fd_.get(), request, data));
}

int V4L2Wrapper::StreamOn() {
  if (!format_) {
    HAL_LOGE("Stream format must be set before turning on stream.");
    return -EINVAL;
  }

  int32_t type = format_->type();
  if (IoctlLocked(VIDIOC_STREAMON, &type) < 0) {
    HAL_LOGE("STREAMON fails (%d): %s", errno, strerror(errno));
    return -ENODEV;
  }

  HAL_LOGV("Stream turned on.");
  return 0;
}

int V4L2Wrapper::StreamOff() {
  if (!format_) {
    // Can't have turned on the stream without format being set,
    // so nothing to turn off here.
    return 0;
  }

  int32_t type = format_->type();
  int res = IoctlLocked(VIDIOC_STREAMOFF, &type);
  // Calling STREAMOFF releases all queued buffers back to the user.
  // No buffers in flight.
  if (res < 0) {
    HAL_LOGE("STREAMOFF fails: %s", strerror(errno));
    return -ENODEV;
  }
  std::lock_guard<std::mutex> lock(buffer_queue_lock_);
  for (auto& buffer : buffers_) {
    buffer.active = false;
    buffer.request.reset();
  }
  for (auto& mapped : mapped_buffers_) {
    mapped.queued = false;
  }
  HAL_LOGV("Stream turned off.");
  return 0;
}

int V4L2Wrapper::QueryControl(uint32_t control_id,
                              v4l2_query_ext_ctrl* result) {
  int res;

  memset(result, 0, sizeof(*result));

  if (extended_query_supported_) {
    result->id = control_id;
    res = IoctlLocked(VIDIOC_QUERY_EXT_CTRL, result);
    // Assuming the operation was supported (not ENOTTY), no more to do.
    if (errno != ENOTTY) {
      if (res) {
        HAL_LOGE("QUERY_EXT_CTRL fails: %s", strerror(errno));
        return -ENODEV;
      }
      return 0;
    }
  }

  // Extended control querying not supported, fall back to basic control query.
  v4l2_queryctrl query;
  query.id = control_id;
  if (IoctlLocked(VIDIOC_QUERYCTRL, &query)) {
    HAL_LOGE("QUERYCTRL fails: %s", strerror(errno));
    return -ENODEV;
  }

  // Convert the basic result to the extended result.
  result->id = query.id;
  result->type = query.type;
  memcpy(result->name, query.name, sizeof(query.name));
  result->minimum = query.minimum;
  if (query.type == V4L2_CTRL_TYPE_BITMASK) {
    // According to the V4L2 documentation, when type is BITMASK,
    // max and default should be interpreted as __u32. Practically,
    // this means the conversion from 32 bit to 64 will pad with 0s not 1s.
    result->maximum = static_cast<uint32_t>(query.maximum);
    result->default_value = static_cast<uint32_t>(query.default_value);
  } else {
    result->maximum = query.maximum;
    result->default_value = query.default_value;
  }
  result->step = static_cast<uint32_t>(query.step);
  result->flags = query.flags;
  result->elems = 1;
  switch (result->type) {
    case V4L2_CTRL_TYPE_INTEGER64:
      result->elem_size = sizeof(int64_t);
      break;
    case V4L2_CTRL_TYPE_STRING:
      result->elem_size = result->maximum + 1;
      break;
    default:
      result->elem_size = sizeof(int32_t);
      break;
  }

  return 0;
}

int V4L2Wrapper::GetControl(uint32_t control_id, int32_t* value) {
  // For extended controls (any control class other than "user"),
  // G_EXT_CTRL must be used instead of G_CTRL.
  if (V4L2_CTRL_ID2CLASS(control_id) != V4L2_CTRL_CLASS_USER) {
    v4l2_ext_control control;
    v4l2_ext_controls controls;
    memset(&control, 0, sizeof(control));
    memset(&controls, 0, sizeof(controls));

    control.id = control_id;
    controls.ctrl_class = V4L2_CTRL_ID2CLASS(control_id);
    controls.count = 1;
    controls.controls = &control;

    if (IoctlLocked(VIDIOC_G_EXT_CTRLS, &controls) < 0) {
      HAL_LOGE("G_EXT_CTRLS fails: %s", strerror(errno));
      return -ENODEV;
    }
    *value = control.value;
  } else {
    v4l2_control control{control_id, 0};
    if (IoctlLocked(VIDIOC_G_CTRL, &control) < 0) {
      HAL_LOGE("G_CTRL fails: %s", strerror(errno));
      return -ENODEV;
    }
    *value = control.value;
  }
  return 0;
}

int V4L2Wrapper::SetControl(uint32_t control_id,
                            int32_t desired,
                            int32_t* result) {
  int32_t result_value = 0;

  // TODO(b/29334616): When async, this may need to check if the stream
  // is on, and if so, lock it off while setting format. Need to look
  // into if V4L2 supports adjusting controls while the stream is on.

  // For extended controls (any control class other than "user"),
  // S_EXT_CTRL must be used instead of S_CTRL.
  if (V4L2_CTRL_ID2CLASS(control_id) != V4L2_CTRL_CLASS_USER) {
    v4l2_ext_control control;
    v4l2_ext_controls controls;
    memset(&control, 0, sizeof(control));
    memset(&controls, 0, sizeof(controls));

    control.id = control_id;
    control.value = desired;
    controls.ctrl_class = V4L2_CTRL_ID2CLASS(control_id);
    controls.count = 1;
    controls.controls = &control;

    if (IoctlLocked(VIDIOC_S_EXT_CTRLS, &controls) < 0) {
      HAL_LOGE("S_EXT_CTRLS fails: %s", strerror(errno));
      return -ENODEV;
    }
    result_value = control.value;
  } else {
    v4l2_control control{control_id, desired};
    if (IoctlLocked(VIDIOC_S_CTRL, &control) < 0) {
      HAL_LOGE("S_CTRL fails: %s", strerror(errno));
      return -ENODEV;
    }
    result_value = control.value;
  }

  // If the caller wants to know the result, pass it back.
  if (result != nullptr) {
    *result = result_value;
  }
  return 0;
}

const SupportedFormats V4L2Wrapper::GetSupportedFormats() {
  SupportedFormats formats;
  std::set<uint32_t> pixel_formats;
  int res = GetFormats(&pixel_formats);
  if (res) {
    HAL_LOGE("Failed to get device formats.");
    return formats;
  }

  arc::SupportedFormat supported_format;
  std::set<std::array<int32_t, 2>> frame_sizes;

  for (auto pixel_format : pixel_formats) {
    supported_format.fourcc = pixel_format;

    frame_sizes.clear();
    res = GetFormatFrameSizes(pixel_format, &frame_sizes);
    if (res) {
      HAL_LOGE("Failed to get frame sizes for format: 0x%x", pixel_format);
      continue;
    }
    for (auto frame_size : frame_sizes) {
      supported_format.width = frame_size[0];
      supported_format.height = frame_size[1];
      formats.push_back(supported_format);
    }
  }
  return formats;
}

int V4L2Wrapper::GetFormats(std::set<uint32_t>* v4l2_formats) {
  HAL_LOG_ENTER();

  v4l2_fmtdesc format_query;
  memset(&format_query, 0, sizeof(format_query));
  // TODO(b/30000211): multiplanar support.
  format_query.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
  while (IoctlLocked(VIDIOC_ENUM_FMT, &format_query) >= 0) {
    v4l2_formats->insert(format_query.pixelformat);
    ++format_query.index;
  }

  if (errno != EINVAL) {
    HAL_LOGE(
        "ENUM_FMT fails at index %d: %s", format_query.index, strerror(errno));
    return -ENODEV;
  }
  return 0;
}

int V4L2Wrapper::GetQualifiedFormats(std::vector<uint32_t>* v4l2_formats) {
  HAL_LOG_ENTER();
  if (!connected()) {
    HAL_LOGE(
        "Device is not connected, qualified formats may not have been set.");
    return -EINVAL;
  }
  v4l2_formats->clear();
  std::set<uint32_t> unique_fourccs;
  for (auto& format : qualified_formats_) {
    unique_fourccs.insert(format.fourcc);
  }
  v4l2_formats->assign(unique_fourccs.begin(), unique_fourccs.end());
  return 0;
}

int V4L2Wrapper::GetFormatFrameSizes(uint32_t v4l2_format,
                                     std::set<std::array<int32_t, 2>>* sizes) {
  v4l2_frmsizeenum size_query;
  memset(&size_query, 0, sizeof(size_query));
  size_query.pixel_format = v4l2_format;
  if (IoctlLocked(VIDIOC_ENUM_FRAMESIZES, &size_query) < 0) {
    HAL_LOGE("ENUM_FRAMESIZES failed: %s", strerror(errno));
    return -ENODEV;
  }
  if (size_query.type == V4L2_FRMSIZE_TYPE_DISCRETE) {
    // Discrete: enumerate all sizes using VIDIOC_ENUM_FRAMESIZES.
    // Assuming that a driver with discrete frame sizes has a reasonable number
    // of them.
    do {
      sizes->insert({{{static_cast<int32_t>(size_query.discrete.width),
                       static_cast<int32_t>(size_query.discrete.height)}}});
      ++size_query.index;
    } while (IoctlLocked(VIDIOC_ENUM_FRAMESIZES, &size_query) >= 0);
    if (errno != EINVAL) {
      HAL_LOGE("ENUM_FRAMESIZES fails at index %d: %s",
               size_query.index,
               strerror(errno));
      return -ENODEV;
    }
  } else {
    // Continuous/Step-wise: based on the stepwise struct returned by the query.
    // Fully listing all possible sizes, with large enough range/small enough
    // step size, may produce far too many potential sizes. Instead, find the
    // closest to a set of standard sizes.
    for (const auto size : kStandardSizes) {
      // Find the closest size, rounding up.
      uint32_t desired_width = size[0];
      uint32_t desired_height = size[1];
      if (desired_width < size_query.stepwise.min_width ||
          desired_height < size_query.stepwise.min_height) {
        HAL_LOGV("Standard size %u x %u is too small for format %d",
                 desired_width,
                 desired_height,
                 v4l2_format);
        continue;
      } else if (desired_width > size_query.stepwise.max_width ||
                 desired_height > size_query.stepwise.max_height) {
        HAL_LOGV("Standard size %u x %u is too big for format %d",
                 desired_width,
                 desired_height,
                 v4l2_format);
        continue;
      }

      // Round up.
      uint32_t width_steps = (desired_width - size_query.stepwise.min_width +
                              size_query.stepwise.step_width - 1) /
                             size_query.stepwise.step_width;
      uint32_t height_steps = (desired_height - size_query.stepwise.min_height +
                               size_query.stepwise.step_height - 1) /
                              size_query.stepwise.step_height;
      sizes->insert(
          {{{static_cast<int32_t>(size_query.stepwise.min_width +
                                  width_steps * size_query.stepwise.step_width),
             static_cast<int32_t>(size_query.stepwise.min_height +
                                  height_steps *
                                      size_query.stepwise.step_height)}}});
    }
  }
  return 0;
}

// Converts a v4l2_fract with units of seconds to an int64_t with units of ns.
inline int64_t FractToNs(const v4l2_fract& fract) {
  return (1000000000LL * fract.numerator) / fract.denominator;
}

int V4L2Wrapper::GetFormatFrameDurationRange(
    uint32_t v4l2_format,
    const std::array<int32_t, 2>& size,
    std::array<int64_t, 2>* duration_range) {
  // Potentially called so many times logging entry is a bad idea.

  v4l2_frmivalenum duration_query;
  memset(&duration_query, 0, sizeof(duration_query));
  duration_query.pixel_format = v4l2_format;
  duration_query.width = size[0];
  duration_query.height = size[1];
  if (IoctlLocked(VIDIOC_ENUM_FRAMEINTERVALS, &duration_query) < 0) {
    HAL_LOGE("ENUM_FRAMEINTERVALS failed: %s", strerror(errno));
    return -ENODEV;
  }

  int64_t min = std::numeric_limits<int64_t>::max();
  int64_t max = std::numeric_limits<int64_t>::min();
  if (duration_query.type == V4L2_FRMSIZE_TYPE_DISCRETE) {
    // Discrete: enumerate all durations using VIDIOC_ENUM_FRAMEINTERVALS.
    do {
      min = std::min(min, FractToNs(duration_query.discrete));
      max = std::max(max, FractToNs(duration_query.discrete));
      ++duration_query.index;
    } while (IoctlLocked(VIDIOC_ENUM_FRAMEINTERVALS, &duration_query) >= 0);
    if (errno != EINVAL) {
      HAL_LOGE("ENUM_FRAMEINTERVALS fails at index %d: %s",
               duration_query.index,
               strerror(errno));
      return -ENODEV;
    }
  } else {
    // Continuous/Step-wise: simply convert the given min and max.
    min = FractToNs(duration_query.stepwise.min);
    max = FractToNs(duration_query.stepwise.max);
  }
  // Clamp to a sane camera frame-duration range. Virtual/dummy V4L2 devices
  // report absurd intervals (e.g. 1000 fps .. multi-hour) which makes the HAL
  // advertise fps ranges such as [0, 1000]; Camera1/Camera2 clients reject
  // such static metadata ("Supported preview fps range is empty").
  const int64_t kMinDurationNs = 33333333LL;  // 30 fps
  const int64_t kMaxDurationNs = 66666666LL;  // 15 fps
  if (min < kMinDurationNs) min = kMinDurationNs;
  if (max > kMaxDurationNs) max = kMaxDurationNs;
  if (max < min) max = min;
  (*duration_range)[0] = min;
  (*duration_range)[1] = max;
  return 0;
}

int V4L2Wrapper::SetFormat(const StreamFormat& desired_format,
                           uint32_t* result_max_buffers) {
  HAL_LOG_ENTER();

  if (format_ && desired_format == *format_) {
    HAL_LOGV("Already in correct format, skipping format setting.");
    *result_max_buffers = buffers_.size();
    return 0;
  }

  if (format_) {
    // If we had an old format, first request 0 buffers to inform the device
    // we're no longer using any previously "allocated" buffers from the old
    // format. This seems like it shouldn't be necessary for USERPTR memory,
    // and/or should happen from turning the stream off, but the driver
    // complained. May be a driver issue, or may be intended behavior.
    int res = RequestBuffers(0);
    if (res) {
      return res;
    }
  }

  // Select the matching format, or if not available, select a qualified format
  // we can convert from.
  SupportedFormat format;
  if (!StreamFormat::FindBestFitFormat(supported_formats_, qualified_formats_,
                                       desired_format.v4l2_pixel_format(),
                                       desired_format.width(),
                                       desired_format.height(), &format)) {
    HAL_LOGE(
        "Unable to find supported resolution in list, "
        "width: %d, height: %d",
        desired_format.width(), desired_format.height());
    return -EINVAL;
  }

  // Set the camera to the new format.
  v4l2_format new_format;
  const StreamFormat resolved_format(format);
  resolved_format.FillFormatRequest(&new_format);

  // TODO(b/29334616): When async, this will need to check if the stream
  // is on, and if so, lock it off while setting format.
  if (IoctlLocked(VIDIOC_S_FMT, &new_format) < 0) {
    HAL_LOGE("S_FMT failed: %s", strerror(errno));
    return -ENODEV;
  }

  // Check that the driver actually set to the requested values.
  if (resolved_format != new_format) {
    HAL_LOGE("Device doesn't support desired stream configuration.");
    return -EINVAL;
  }

  // Keep track of our new format.
  format_.reset(new StreamFormat(new_format));

  // Format changed, request new buffers. With v4l2loopback max_buffers=2,
  // REQBUFS returns 2 slots (keeping kernel ring latency <=1 frame). Request 4
  // on standard V4L2 drivers; report at least 4 request tracking slots to
  // CameraService so dual-stream preview+callback clients (WeChat FaceFlashUI)
  // do not stall waiting on stream->max_buffers, while V4L2Wrapper matches
  // dequeued frames to pending requests in strict FIFO order.
  int res = RequestBuffers(4);
  if (res) {
    HAL_LOGE("Requesting buffers for new format failed.");
    return res;
  }
  *result_max_buffers = buffers_.size();
  return 0;
}

int V4L2Wrapper::RequestBuffers(uint32_t num_requested) {
  // Serialize against DequeueRequest: it copies out of the mapped buffers
  // while holding this lock, and we must not munmap them under its feet.
  std::lock_guard<std::mutex> guard(buffer_queue_lock_);
  v4l2_requestbuffers req_buffers;
  memset(&req_buffers, 0, sizeof(req_buffers));
  req_buffers.type = format_->type();
  // v4l2loopback only supports memory-mapped buffers, not USERPTR.
  req_buffers.memory = V4L2_MEMORY_MMAP;
  req_buffers.count = num_requested;

  int res = IoctlLocked(VIDIOC_REQBUFS, &req_buffers);
  // Calling REQBUFS releases all queued buffers back to the user.
  if (res < 0) {
    HAL_LOGE("REQBUFS failed: %s", strerror(errno));
    return -ENODEV;
  }

  // Tear down any previous mappings.
  for (auto& mapped : mapped_buffers_) {
    if (mapped.start != nullptr) {
      munmap(mapped.start, mapped.length);
    }
  }
  mapped_buffers_.clear();
  buffers_.clear();

  if (num_requested == 0) {
    return 0;
  }

  // V4L2 will set req_buffers.count to a number of buffers it can handle.
  if (req_buffers.count < 1) {
    HAL_LOGE("REQBUFS claims it can't handle any buffers.");
    return -ENODEV;
  }
  // Keep at least 4 request tracking slots so Camera3 dual-stream clients
  // (preview + YUV callback) never stall on max_buffers even when v4l2loopback
  // is loaded with low-latency max_buffers=2. Kernel MMAP buffers stay sized
  // strictly to req_buffers.count.
  buffers_.resize(std::max<uint32_t>(req_buffers.count, 4));
  mapped_buffers_.resize(req_buffers.count);
  for (uint32_t i = 0; i < req_buffers.count; ++i) {
    v4l2_buffer query;
    memset(&query, 0, sizeof(query));
    query.type = format_->type();
    query.memory = V4L2_MEMORY_MMAP;
    query.index = i;
    if (IoctlLocked(VIDIOC_QUERYBUF, &query) < 0) {
      HAL_LOGE("QUERYBUF for buffer %u fails: %s", i, strerror(errno));
      return -ENODEV;
    }
    void* start = mmap(nullptr, query.length, PROT_READ | PROT_WRITE,
                       MAP_SHARED, device_fd_.get(), query.m.offset);
    if (start == MAP_FAILED) {
      HAL_LOGE("mmap for buffer %u fails: %s", i, strerror(errno));
      return -ENODEV;
    }
    mapped_buffers_[i].start = start;
    mapped_buffers_[i].length = query.length;
    mapped_buffers_[i].queued = false;
  }
  return 0;
}

int V4L2Wrapper::EnqueueRequest(
    std::shared_ptr<default_camera_hal::CaptureRequest> request) {
  if (!format_) {
    HAL_LOGE("Stream format must be set before enqueuing buffers.");
    return -ENODEV;
  }

  // Find and reserve a free buffer index atomically under buffer_queue_lock_.
  // Previously active was only set AFTER VIDIOC_QBUF, so DequeueRequest could
  // finish and clear active=false before EnqueueRequest wrote active=true,
  // permanently leaking slots until "stream is already full" (-ENODEV).
  int index = -1;
  {
    std::lock_guard<std::mutex> guard(buffer_queue_lock_);
    for (size_t i = 0; i < buffers_.size(); ++i) {
      if (!buffers_[i].active) {
        buffers_[i].active = true;
        index = i;
        break;
      }
    }
  }
  if (index < 0) {
    HAL_LOGE("Cannot enqueue buffer: stream is already full.");
    return -ENODEV;
  }

  if (mapped_buffers_.empty()) {
    HAL_LOGE("Cannot enqueue buffer: no mapped kernel buffers.");
    std::lock_guard<std::mutex> guard(buffer_queue_lock_);
    buffers_[index].active = false;
    return -ENODEV;
  }

  // Populate request context while the slot is already marked active, BEFORE
  // priming any unqueued kernel ring buffers via VIDIOC_QBUF.
  std::vector<uint32_t> to_queue;
  {
    std::lock_guard<std::mutex> guard(buffer_queue_lock_);
    size_t buf_len = mapped_buffers_[0].length;
    RequestContext* request_context = &buffers_[index];
    request_context->camera_buffer->SetDataSize(buf_len);
    request_context->camera_buffer->Reset();
    request_context->camera_buffer->SetFourcc(format_->v4l2_pixel_format());
    request_context->camera_buffer->SetWidth(format_->width());
    request_context->camera_buffer->SetHeight(format_->height());
    request_context->request = request;
    for (uint32_t k = 0; k < mapped_buffers_.size(); ++k) {
      if (!mapped_buffers_[k].queued) {
        mapped_buffers_[k].queued = true;
        to_queue.push_back(k);
      }
    }
  }

  // Ensure every kernel MMAP buffer is queued in the driver ring. DequeueRequest
  // always re-queues each dequeued buffer immediately, so in steady state this
  // loop is empty and never double-queues a buffer.
  for (uint32_t k : to_queue) {
    v4l2_buffer device_buffer;
    memset(&device_buffer, 0, sizeof(device_buffer));
    device_buffer.type = format_->type();
    device_buffer.memory = V4L2_MEMORY_MMAP;
    device_buffer.index = k;
    if (IoctlLocked(VIDIOC_QUERYBUF, &device_buffer) < 0 ||
        IoctlLocked(VIDIOC_QBUF, &device_buffer) < 0) {
      HAL_LOGE("QBUF(%u) fails: %s", k, strerror(errno));
      std::lock_guard<std::mutex> guard(buffer_queue_lock_);
      mapped_buffers_[k].queued = false;
      buffers_[index].request.reset();
      buffers_[index].active = false;
      return -ENODEV;
    }
  }

  return 0;
}

// camd 把「最近一帧的手机采集时刻」以 36B 小端结构发布到 /dev/shm：
// magic 'G98C' | ver=2 | frame_id | cap_boot_ns | write_boot_ns | wall_ms。
// 该时刻已经按 RTT/2 与半个分片折算到板子的 CLOCK_BOOTTIME，与传感器事件
// 同一时基，所以直接拿来当 ANDROID_SENSOR_TIMESTAMP 比 request 下发时刻准。
int64_t V4L2Wrapper::FrameCaptureTimestamp(const timeval& buffer_ts) {
  const char* base = strrchr(device_path_.c_str(), '/');
  base = base ? base + 1 : device_path_.c_str();
  // Prefer the neutral container-visible path (/data/local/tmp/.cam_ts/<node>.bin)
  // before legacy /dev/shm so camera containers do not need --ipc=host or g98-named
  // files under /dev/shm.
  const char* kCandidates[] = {
      "/data/local/tmp/.cam_ts/%s.bin",
      "/dev/shm/g98-camd-%s.bin",
  };
  int fd = -1;
  char path[128];
  for (const char* fmt : kCandidates) {
    snprintf(path, sizeof(path), fmt, base);
    fd = TEMP_FAILURE_RETRY(open(path, O_RDONLY | O_CLOEXEC));
    if (fd >= 0) break;
  }
  if (fd >= 0) {
    struct __attribute__((packed)) PublishedFrame {
      char magic[4];
      uint32_t version;
      uint32_t frame_id;
      int64_t capture_ns;
      int64_t write_ns;
      int64_t wall_ms;
    } blob;
    ssize_t n = TEMP_FAILURE_RETRY(read(fd, &blob, sizeof(blob)));
    close(fd);
    if (n == static_cast<ssize_t>(sizeof(blob)) &&
        memcmp(blob.magic, "G98C", 4) == 0 && blob.version >= 2 &&
        blob.capture_ns > 0) {
      struct timespec now;
      clock_gettime(CLOCK_BOOTTIME, &now);
      int64_t age_ns = (static_cast<int64_t>(now.tv_sec) * 1000000000LL +
                        now.tv_nsec) - blob.capture_ns;
      // 允许 50ms 的时钟抖动，超过 2s 说明发布值不是本帧（手机停推时 camd
      // 会重发最后一帧并把采集时刻退化成写入时刻，那种情况仍然可用）。
      if (age_ns > -50000000LL && age_ns < 2000000000LL) {
        return blob.capture_ns;
      }
    }
  }
  if (buffer_ts.tv_sec > 0) {
    return static_cast<int64_t>(buffer_ts.tv_sec) * 1000000000LL +
           static_cast<int64_t>(buffer_ts.tv_usec) * 1000LL;
  }
  return 0;
}

int V4L2Wrapper::DequeueRequest(std::shared_ptr<CaptureRequest>* request) {
  if (!format_) {
    HAL_LOGV(
        "Format not set, so stream can't be on, "
        "so no buffers available for dequeueing");
    return -EAGAIN;
  }

  // Wait for a frame with poll() instead of spinning on DQBUF. Without this
  // the dequeue worker busy-loops at 100% of one core whenever a request is in
  // flight but the next frame has not arrived yet (v4l2loopback returns EAGAIN
  // immediately, it does not block).
  if (connected()) {
    struct pollfd pfd = {};
    pfd.fd = device_fd_.get();
    pfd.events = POLLIN;
    int pr = poll(&pfd, 1, 50);
    if (pr == 0) {
      return -EAGAIN;
    }
    if (pr < 0 && errno != EINTR) {
      HAL_LOGE("poll fails: %s", strerror(errno));
      return -ENODEV;
    }
  }

  v4l2_buffer buffer;
  memset(&buffer, 0, sizeof(buffer));
  buffer.type = format_->type();
  buffer.memory = V4L2_MEMORY_MMAP;
  int res = IoctlLocked(VIDIOC_DQBUF, &buffer);
  if (res) {
    if (errno == EAGAIN) {
      // Expected failure.
      return -EAGAIN;
    } else {
      // Unexpected failure.
      HAL_LOGE("DQBUF fails: %s", strerror(errno));
      return -ENODEV;
    }
  }

  std::lock_guard<std::mutex> guard(buffer_queue_lock_);
  if (buffer.index >= mapped_buffers_.size()) {
    HAL_LOGE("DQBUF returned invalid buffer index %u (have %zu).", buffer.index,
             mapped_buffers_.size());
    return -EAGAIN;
  }
  mapped_buffers_[buffer.index].queued = false;

  // Always pair the freshly dequeued kernel frame with the oldest pending
  // request (smallest frame_number) in strict FIFO order.
  // Previously indexing buffers_[buffer.index] first let v4l2loopback's
  // free-running ring assign newer frames to smaller frame_numbers and older
  // frames to larger frame_numbers; Camera::flushResultsLocked() then emitted
  // them in frame_number order, causing backward frame jumps (ping-pong) and
  // artificial wait-on-max_buffers stalls.
  RequestContext* request_context = nullptr;
  for (auto& ctx : buffers_) {
    if (ctx.active && ctx.request) {
      if (!request_context ||
          ctx.request->frame_number < request_context->request->frame_number) {
        request_context = &ctx;
      }
    }
  }
  if (!request_context) {
    HAL_LOGW("Dequeued buffer %u has no pending request.", buffer.index);
    v4l2_buffer requeue;
    memset(&requeue, 0, sizeof(requeue));
    requeue.type = buffer.type;
    requeue.memory = buffer.memory;
    requeue.index = buffer.index;
    if (IoctlLocked(VIDIOC_QBUF, &requeue) == 0) {
      mapped_buffers_[buffer.index].queued = true;
    }
    usleep(2000);
    return -EAGAIN;
  }

  // Copy the frame out of the kernel-mapped buffer into our staging buffer,
  // then immediately return the kernel buffer to the driver ring.
  if (mapped_buffers_[buffer.index].start != nullptr) {
    size_t copy_size =
        std::min<size_t>(buffer.length, mapped_buffers_[buffer.index].length);
    if (request_context->camera_buffer->GetDataSize() < copy_size) {
      request_context->camera_buffer->SetDataSize(copy_size);
    }
    memcpy(request_context->camera_buffer->GetData(),
           mapped_buffers_[buffer.index].start, copy_size);
  }
  {
    v4l2_buffer requeue;
    memset(&requeue, 0, sizeof(requeue));
    requeue.type = buffer.type;
    requeue.memory = buffer.memory;
    requeue.index = buffer.index;
    if (IoctlLocked(VIDIOC_QBUF, &requeue) == 0) {
      mapped_buffers_[buffer.index].queued = true;
    }
  }

  // 给这一帧打上真实采集时刻（与传感器同一 BOOTTIME 时基），camera.cpp 会
  // 用它作为 ANDROID_SENSOR_TIMESTAMP 上报给 framework。
  if (request_context->request) {
    request_context->request->sensor_timestamp =
        FrameCaptureTimestamp(buffer.timestamp);
  }

  if (request) {
    *request = request_context->request;
  }

  // Fill every output buffer we can. V4L2 itself only produces one buffer per
  // frame, but one capture can be converted into several client buffers (e.g.
  // a textured preview stream plus a YUV callback stream). Buffers whose
  // format needs an encoder we don't have (BLOB/JPEG) are left untouched but
  // still reported as completed.
  // Note that the device buffer length is passed to the output frame. If the
  // GrallocFrameBuffer does not have support for the transformation to
  // |fourcc|, it will assume that the amount of data to lock is based on
  // |buffer.length|, otherwise it will use the ImageProcessor::ConvertedSize.
  arc::CachedFrame cached_frame;
  bool cached_frame_ready = false;
  for (size_t i = 0; i < request_context->request->output_buffers.size(); ++i) {
    const camera3_stream_buffer_t* stream_buffer =
        &request_context->request->output_buffers[i];
    uint32_t fourcc =
        StreamFormat::HalToV4L2PixelFormat(stream_buffer->stream->format);
    if (fourcc == V4L2_PIX_FMT_JPEG) {
      // Encode the frame as a baseline JPEG into the client's BLOB buffer.
      // Camera3 sizes a BLOB buffer as width * height, which is what we map.
      const uint32_t blob_width = stream_buffer->stream->width;
      const uint32_t blob_height = stream_buffer->stream->height;
      arc::GrallocFrameBuffer jpeg_frame(
          *stream_buffer->buffer, blob_width, blob_height, fourcc,
          blob_width * blob_height, stream_buffer->stream->usage);
      if (jpeg_frame.Map()) {
        HAL_LOGE("Failed to map BLOB output frame %zu.", i);
        continue;
      }

      const arc::FrameBuffer* src_frame = request_context->camera_buffer.get();
      arc::AllocatedFrameBuffer yu12_frame(
          static_cast<int>(blob_width * blob_height * 3 / 2));
      if (src_frame->GetFourcc() != V4L2_PIX_FMT_YUV420) {
        yu12_frame.SetFourcc(V4L2_PIX_FMT_YUV420);
        yu12_frame.SetWidth(blob_width);
        yu12_frame.SetHeight(blob_height);
        if (arc::ImageProcessor::ConvertFormat(
                request_context->request->settings, *src_frame,
                &yu12_frame)) {
          HAL_LOGE("Failed to convert frame for BLOB buffer %zu.", i);
          continue;
        }
        src_frame = &yu12_frame;
      }

      // Capture runs at the node's native size; a smaller BLOB request needs
      // an explicit downscale because EncodeJpegI420 treats the encoded size
      // as the source stride (native strides + small size would shear it).
      arc::AllocatedFrameBuffer blob_scaled(
          static_cast<int>(blob_width * blob_height * 3 / 2));
      if (src_frame->GetWidth() != blob_width ||
          src_frame->GetHeight() != blob_height) {
        blob_scaled.SetWidth(blob_width);
        blob_scaled.SetHeight(blob_height);
        if (arc::ImageProcessor::Scale(*src_frame, &blob_scaled)) {
          HAL_LOGE("Failed to scale frame for BLOB buffer %zu.", i);
          continue;
        }
        src_frame = &blob_scaled;
      }

      const uint8_t* src = src_frame->GetData();
      const int src_width = static_cast<int>(src_frame->GetWidth());
      const int src_height = static_cast<int>(src_frame->GetHeight());
      int jpeg_size = EncodeJpegI420(
          src, src_width, src + static_cast<size_t>(src_width) * src_height,
          src_width / 2,
          src + static_cast<size_t>(src_width) * src_height * 5 / 4,
          src_width / 2, static_cast<int>(blob_width),
          static_cast<int>(blob_height), 90, jpeg_frame.GetData(),
          jpeg_frame.GetBufferSize());
      if (jpeg_size <= 0) {
        HAL_LOGE("Failed to encode JPEG for output buffer %zu.", i);
        continue;
      }
      if (jpeg_frame.SetDataSize(static_cast<size_t>(jpeg_size))) {
        HAL_LOGE("Failed to set JPEG size for output buffer %zu.", i);
        continue;
      }
      HAL_LOGI("Encoded JPEG for output buffer %zu: %d bytes.", i, jpeg_size);
      continue;
    }

    arc::GrallocFrameBuffer output_frame(
        *stream_buffer->buffer, stream_buffer->stream->width,
        stream_buffer->stream->height, fourcc, buffer.length,
        stream_buffer->stream->usage);
    res = output_frame.Map();
    if (res) {
      HAL_LOGE("Failed to map output frame %zu.", i);
      continue;
    }
    if (fourcc == V4L2_PIX_FMT_YUV420) {
      // Camera3 hands YUV_420_888 buffers over in a semi-planar NV12 layout:
      // every chroma row interleaves U and V and uses the luma row stride.
      // The V4L2 side is planar I420, so rewrite the chroma planes instead of
      // copying them verbatim (a verbatim copy shows up as swapped colours).
      const uint32_t width = stream_buffer->stream->width;
      const uint32_t height = stream_buffer->stream->height;
      const arc::FrameBuffer* yuv_src = request_context->camera_buffer.get();
      arc::AllocatedFrameBuffer planar_frame(
          static_cast<int>(width * height * 3 / 2));
      if (yuv_src->GetFourcc() != V4L2_PIX_FMT_YUV420) {
        planar_frame.SetFourcc(V4L2_PIX_FMT_YUV420);
        planar_frame.SetWidth(width);
        planar_frame.SetHeight(height);
        if (arc::ImageProcessor::ConvertFormat(
                request_context->request->settings, *yuv_src,
                &planar_frame)) {
          HAL_LOGE("Failed to convert frame for YUV buffer %zu.", i);
          continue;
        }
        yuv_src = &planar_frame;
      }
      // Capture runs at the node's native size; when the client asked for a
      // smaller size, scale I420 before the NV12 interleave below, otherwise
      // the plane offsets and strides computed from the stream size are wrong.
      arc::AllocatedFrameBuffer scaled_frame(
          static_cast<int>(width * height * 3 / 2));
      if (yuv_src->GetWidth() != width || yuv_src->GetHeight() != height) {
        scaled_frame.SetWidth(width);
        scaled_frame.SetHeight(height);
        if (arc::ImageProcessor::Scale(*yuv_src, &scaled_frame)) {
          HAL_LOGE("Failed to scale frame for YUV buffer %zu.", i);
          continue;
        }
        yuv_src = &scaled_frame;
      }
      const uint8_t* src_y = yuv_src->GetData();
      const uint8_t* src_u = src_y + static_cast<size_t>(width) * height;
      const uint8_t* src_v = src_u + static_cast<size_t>(width / 2) * (height / 2);
      uint8_t* dst = output_frame.GetData();
      memcpy(dst, src_y, static_cast<size_t>(width) * height);
      uint8_t* chroma = dst + static_cast<size_t>(width) * height;
      for (uint32_t row = 0; row < height / 2; ++row) {
        for (uint32_t col = 0; col < width / 2; ++col) {
          chroma[static_cast<size_t>(row) * width + col * 2] =
              src_u[static_cast<size_t>(row) * (width / 2) + col];
          chroma[static_cast<size_t>(row) * width + col * 2 + 1] =
              src_v[static_cast<size_t>(row) * (width / 2) + col];
        }
      }
      output_frame.SetDataSize(static_cast<size_t>(width) * height * 3 / 2);
      continue;
    }

    if (request_context->camera_buffer->GetFourcc() == fourcc &&
        request_context->camera_buffer->GetWidth() ==
            stream_buffer->stream->width &&
        request_context->camera_buffer->GetHeight() ==
            stream_buffer->stream->height) {
      // If no format conversion needs to be applied, copy the data over.
      // Clamp to the destination size: the V4L2 buffer length may be padded.
      size_t expected_size = arc::ImageProcessor::GetConvertedSize(
          fourcc, stream_buffer->stream->width,
          stream_buffer->stream->height);
      size_t copy_size =
          std::min(request_context->camera_buffer->GetDataSize(), expected_size);
      memcpy(output_frame.GetData(), request_context->camera_buffer->GetData(),
             copy_size);
    } else {
      // Perform the format conversion (the source is converted at most once).
      if (!cached_frame_ready) {
        cached_frame.SetSource(request_context->camera_buffer.get(), 0);
        cached_frame_ready = true;
      }
      if (cached_frame.Convert(request_context->request->settings,
                               &output_frame)) {
        HAL_LOGE("Failed to convert frame for output buffer %zu.", i);
      }
    }
  }

  request_context->request.reset();
  // Mark the buffer as not in flight.
  request_context->active = false;
  return 0;
}

int V4L2Wrapper::GetInFlightBufferCount() {
  int count = 0;
  std::lock_guard<std::mutex> guard(buffer_queue_lock_);
  for (auto& buffer : buffers_) {
    if (buffer.active) {
      count++;
    }
  }
  return count;
}

}  // namespace v4l2_camera_hal
