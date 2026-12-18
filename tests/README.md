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

## uinput / 文本通路离线测试（2026-12-18）

在 `cloudphone/` 仓库根目录运行（均为离线测试，不连接板子）：

    python3 -m unittest discover -s tests
    python3 -m unittest discover -s host/uinput-bridge -p 'test_uinput_bridge.py'

- 仓库 `tests/`：95 项通过，覆盖 provision、systemd、rollout、manifest、touch backend 等。
- `host/uinput-bridge/test_uinput_bridge.py`：48 项通过，含 g98-textclient 常驻 `serve` worker 的复用、token 热轮换不重启、未创建 token 时可预热、超时/异常清理与下一次重启、bridge 关闭清理等回归；2026-12-18 合计 143 项。
- 端到端生产证据见 `docs/evidence/uinput-textclient-2026-12-18.txt`；说明与回滚见 `host/uinput-bridge/README.md` 的“g98-textclient 常驻 serve”小节。
