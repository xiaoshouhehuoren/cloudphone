# tests/ — 端到端验证

板子侧脚本（python3，只用标准库；在板子上以 root 运行）：

| 文件 | 作用 |
| --- | --- |
| verify_camera_e2e.py | 单实例/多实例摄像头全链路验收：节点字符设备、节点属性、devices=2、注入纯红图后中心像素、watchdog 计数、Device 0 是否打开 |
| seed_camera_prefs.py | 把已完成引导的 Camera2 偏好复制到新实例（首次开相机否则会崩在 Remember photo locations 引导） |

## 用法

```bash
python3 /root/verify_camera_e2e.py            # 默认 wx1..wx5
python3 /root/verify_camera_e2e.py wx3        # 只验一台
python3 /root/seed_camera_prefs.py wx4        # 新实例首次开相机前先跑
```

Windows 侧的封装：`run_verify_all.sh`（全量）、`run_verify.sh`（单台）。

## 判定标准

- 每台 `Number of camera devices: 2`、`vendor.camera.mtk_cam.nodes` 与拓扑表一致
- 注入纯红 PNG 后 1–3 秒内 state=streaming，中心像素 (253,0,0)±14
- `CameraServiceWatchdog triggering abort` 计数为 0
- `Device 0 is open`
- 每台最多两轮：首轮只拉起 App，像素不符时 hard_reset（force-stop → 重启 provider → 重启 cameraserver）后重试

## 已知坑

- 相机会话跨 provider 重启后会冻结在最后 dequeue 的帧（常见是 IDLE testsrc2 的蓝条 (52,52,203)），不是注入失败；用 consumer 直接读节点可区分。
- dashboard 的相机操作是串行的，`/api/cam/start` 可能返回 `busy:true`，验证脚本需重试。


## 电池模拟验收

| 文件 | 作用 |
| --- | --- |
| verify_battery_sim.py | 校验 g98-battery-sim.service 为 active、所有运行中 wx* 容器各自有独立 seed/参数、Android BatteryService 与 sysfs 电池节点一致；默认 plugged 模式校验 100% Full/AC，cycle 模式才检查 level 移动 |
| verify_battery_flow.py | 不写容器，离线校验 BatteryService 状态机与动画触发字段：Full/Charging/Discharging 的 status、AC、current 和温度 |

用法（板子宿主）：

    python3 /root/tests/verify_battery_sim.py                 # 自动检查全部 wx*、等待 35s
    python3 /root/tests/verify_battery_sim.py wx1 wx2 --wait 40

## 多实例随机化审计

| 文件 | 作用 |
| --- | --- |
| audit_multi_instance.py | 校验所有运行中 wx* 的序列号、android_id、boot_id、MAC、hostname、传感器 seed、电池 seed、GNSS 坐标、device_name 不重复，且相机节点/相机数量符合拓扑 |

用法（板子宿主）：

    python3 /root/tests/audit_multi_instance.py

## 离线单元测试（不连板子）

| 文件 | 作用 |
| --- | --- |
| touch_normalization_test.js | 从 `host/console3.board.py` 抽取桌面端与 `/m` 的触控归一化真实函数，校验 contain 内容框、黑边、横竖屏、拖动 clamp、取消手势与过期 `/api/display` 响应；只测坐标计算与手势守卫，不替代真实浏览器回归 |
| phone_setup_test.js | 手机初始化模板表单 |
| portal_ime_focus_test.js | 从 `deploy/portal.html` 抽取 `handleCloudIme`/`focusRealKeyboard` 等函数，断言云手机 IME 通知不会自动聚焦、失焦或唤起宿主键盘；只有显式点击门户键盘按钮才 focus，且仅 `#kinp:focus` 显示绿色输入态 |

用法（Node，无需网络或浏览器）：

    node tests/touch_normalization_test.js
    node tests/phone_setup_test.js
    node tests/portal_ime_focus_test.js

## uinput / 文本通路离线测试（2026-12-18）

在 `cloudphone/` 仓库根目录运行（均为离线测试，不连接板子）：

    python3 -m unittest discover -s tests
    python3 -m unittest discover -s host/uinput-bridge -p 'test_uinput_bridge.py'

- 仓库 `tests/`：149 项通过（2026-12-20 新增 RTC 后台保流回归后更新；此前 142 项），覆盖 provision、systemd、rollout、manifest、touch backend 等；新增 `test_rtc_background_stream.py` 7 项：`rtc_reap_idle()` 只回收死管道或未观看的预热会话，已观看存活会话不再因心跳超时被回收；桌面与 `/m` 的心跳在页面隐藏时继续发送，`visibilitychange` 不再停流/重连/释放，只有 `pagehide`、设备切换或移动端 WebRTC 最终降级才显式 POST `/api/rtc/stop`。其中 `test_sogou_ime.py` 10 项覆盖所有 wxN 的搜狗输入法幂等安装/启用/选择默认并回读、缺 APK 或安装/选择失败时中止、enabled 列表校验、`pm install` 后 IME 识别延迟时重试，以及 `ensure_sogou_ime` 后启动链不再覆盖 Sogou 默认；`test_uinput_provision.py` 断言托管 `up` 后默认是 Sogou、回滚/`down` 优先恢复 Sogou 且保留 helper enabled。`test_touch_rotation_hot_path.py` 6 项覆盖旋转缓存新鲜命中不调用 dumpsys、过期缓存立即返回且仅一个后台刷新、显式 `/api/display` 同步刷新、短暂读取失败保留最后正确角度，以及触摸处理器不再走同步旋转读取。`test_wifi_personalization.py` 覆盖 `wifi_world.py` 的 67 射频/55 邻居位置 × 3 BSS 规划、五组×70 家宽名池与 persona RNG 兼容、共享邻域的路径损耗/阈值可见性掩码（家宽位保留、邻居位按距离变化）、走动位置与 RSSI 目标/抖动、脚本切换到世界模型及无模型降级边界；地理池新增用例覆盖 4096 唯一候选、中文企业/个人热点名称与品牌前缀占比、按 0.01° 地理格隔离、6 小时错峰轮换（165 槽全轮换/半周期部分变化）、`pool-stats`/`ssids`/`rotation` 输出，以及 `g98-wifi-rotate.sh` 只重启换名接口、回读和失败恢复的脚本契约；新增用例验证 `ssid_display`/`ssid_matches` 能匹配 `iw dev` 对中文 SSID 的 `\xNN` 十六进制转义回读。独立的 `python3 tests/test_miui14_props.py`（通过时输出 `MIUI14_PROPS_REGRESSION_OK`，不计入 unittest 的 149 项）覆盖 MIUI14 属性补丁幂等/冲突拒绝/权限保留、“停实例→离线挂载→追加→卸载→起实例→起 touch bridge”的顺序，以及自动固化真实文件系统检查与 reset 重登记顺序断言。`console_reset_test.py` 40 项（含 reset 后必须重启 g98-wx-touchd@N、校验默认 Sogou IME、生产独立数据卷只接受预期 dm-crypt ext4 源、卷内换入与失败回滚的回归）通过；内嵌 Node 12 项通过。以上仓库 149 项是 2026-12-20 的最新计数；此前记录为 142 项（更早 111 项 + console 36 项，已由本次覆盖）。
- `host/uinput-bridge/test_uinput_bridge.py`：64 项通过（2026-12-19 更新；新增 6 个 InputdClipboardTests，此前 58 项），除 g98-textclient 常驻 `serve` worker 复用、token 热轮换不重启、超时/异常清理等回归外，新增 Sogou 稳态默认下提交窗口临时切 helper、等待框架绑定、异常/超时后 `finally` 恢复并回读 Sogou、短/全名 IME 比较、用 `dumpsys input_method` 快速确认绑定等覆盖；2026-12-19 另有 Node 测试 7+12+4 项（新增 `portal_ime_focus_test.js` 4 项，验证 IME 通知不抢焦点、显式按钮才聚焦）。
- 端到端生产证据见 `docs/evidence/uinput-textclient-2026-12-18.txt`、`docs/evidence/sogou-ime-rollout-2026-12-18.txt`、`docs/evidence/uinput-touch-hotpath-2026-12-18.txt`、`docs/evidence/miui14-props-auto-persist-2026-12-18.txt` 与 `docs/evidence/sogou-default-ime-2026-12-18.txt`；2026-12-19 wx2 卷布局深度重置前后对照见 `docs/evidence/wx2-deep-reset-2026-12-19.txt`，说明与回滚见 `host/uinput-bridge/README.md` 的“搜狗输入法稳态默认与受控文本临时切换”小节与 `docs/G98-架构与验证.md`。
