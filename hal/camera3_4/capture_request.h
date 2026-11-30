/*
 * Copyright (C) 2016 The Android Open Source Project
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

#ifndef DEFAULT_CAMERA_HAL_CAPTURE_REQUEST_H_
#define DEFAULT_CAMERA_HAL_CAPTURE_REQUEST_H_

#include <memory>
#include <vector>

#include <camera/CameraMetadata.h>
#include <hardware/camera3.h>

namespace default_camera_hal {

// A simple wrapper for camera3_capture_request_t,
// with a constructor that makes a deep copy from the original struct.
struct CaptureRequest {
  uint32_t frame_number;
  // 该帧的真实采集时刻（板子 CLOCK_BOOTTIME ns）。由 v4l2_wrapper 在 DQBUF
  // 出帧时写入：优先取 camd 在 /dev/shm 发布的「手机采集时刻」（与传感器事件
  // 同一时基），更接近物理采集瞬间；取不到时为 0，回退到 settings 里的
  // ANDROID_SENSOR_TIMESTAMP（即 request 下发时刻）。
  int64_t sensor_timestamp = 0;
  android::CameraMetadata settings;
  std::unique_ptr<camera3_stream_buffer_t> input_buffer;
  std::vector<camera3_stream_buffer_t> output_buffers;

  CaptureRequest();
  // Create a deep copy of |request|.
  CaptureRequest(const camera3_capture_request_t* request);
  ~CaptureRequest();

  // Restore the framework-owned handles before sending a capture result.
  // Async HAL work uses owned_output_handles_, but camera3 requires the
  // original buffer handles in process_capture_result.
  void RestoreFrameworkOutputHandles();

 private:
  std::vector<buffer_handle_t> framework_output_handles_;
  // Owned clones of output buffer handles. The native handles passed by the
  // camera service are only valid for the duration of processCaptureRequest;
  // the HAL uses them asynchronously in DequeueRequest.
  std::vector<buffer_handle_t> owned_output_handles_;
};

}  // namespace default_camera_hal

#endif  // DEFAULT_CAMERA_HAL_CAPTURE_REQUEST_H_
