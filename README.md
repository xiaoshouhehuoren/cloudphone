# cloudphone — G98 (RK3588) 云手机平台

### 2026-12-13 启动修订（仓库候选版）

- 锁定实例启动前检查策略服务与 enforce，启动后验证只读 loop 根和 13 个独立只读 APEX 挂载。检查失败会停止该实例。新 pivot 默认要求只读，维护模式由启动脚本在创建容器时传入 G98_REQUIRE_RO=0。现有容器不会自动更新环境变量。只读检查不验证镜像内容哈希。
- 离线迁移默认使用仓库 build 目录，可用 G98_BUILD_DIR 指向完整资源目录。Phase 3 另需提供适用于目标板的静态 pivot 程序（G98_PIVOT_BIN）。迁移会停止并重建目标实例，不用于在线巡检。
- Linux 离线回归运行 `python3 tests/locked_boot_test.py`。上线前需在测试实例验证实际切根、重启和回滚。

> **2026-12-12 当前入口：** 五实例 Phase 3、内核 #7、K50/rubens、Zygote 原生 SELinux/seccomp 与最新风险状态，统一见 [G98 全栈改造总账](../docs/G98-全栈改造总账与当前状态-20261212.md) 和 [文档索引](../docs/README.md)。下文 11 月的“当前/快速回顾”保留为历史。

把一块 BDY G98 开发板（RK3588 / 15GB / Armbian 6.18 / Docker）做成 **wx1–wx5 五台 Android 13 云手机**，
并给它接上**可用的虚拟摄像头**（Camera2 预览 + 拍照）、微信、以及把宿主机任意画面灌进相机的通路。

> **2026-11-23 更新：** m7 已停用（容器删除、服务 disable），当前生产负载是 **wx1–wx5 五台纯微信容器**（五台统一 Xiaomi 13/fuxi + 1080x2400/440dpi/30fps 折中 profile），微信已切到 **8.0.79 / versionCode 3200**（RT Probe 支持版本）。m7 方案保留为记录，可随时重新 enable。
>
> **2026-11-22 交付快照：** **m7 单容器**（GPU 硬渲、双路相机、真机属性、riskcheck 0/100）+ **wx1–wx5 五台纯微信容器**（各自独立 `/data`、serial/MAC/Android ID、代理端口）。VM 线已停用。详见 [`docs/m7-container.md`](docs/m7-container.md)、[`docs/wx-containers.md`](docs/wx-containers.md)、[`docs/container-proxy.md`](docs/container-proxy.md)。

## 内容

| 目录 | 说明 |
|---|---|
| `docs/HANDOFF.md` | 交接文档：硬件、容器、相机 HAL 的全部状态与复现步骤 |
| `docs/G98-知识总汇.md` | **知识总汇**：硬件、架构演进（6 容器→VM→m7）、相机/GPU/riskcheck、VM 复盘、全部踩坑索引 |
| `docs/G98-踩坑全记录.md` | 100+ 轮踩坑记录（含本轮相机/推流新增章节） |
| `docs/G98-运维手册.md` | 日常运维：容器、ADB、串流、面板 |
| `docs/rt-wechat-coverage.md` | RT（Hook Runtime）控制微信的能力对照与移植评估 |
| `docs/rt-implementation.md` | RT 在 Android 13 云手机的落地记录：镜像、构建、部署、验证、限制 |
| `rt/` | fake lmkd、Agent enrollment、mock Channel、librt/runtime 构建脚本 |
| `hal/arc/` | 自写 libyuv shim、JPEG 编码器（jo_jpeg）、arc/ 源 |
| `hal/camera3_4/` | 改过的 AOSP camera HAL 3.4 源码（V4L2 wrapper、元数据、多流） |
| `docs/m7-container.md` | **当前方案**：m7 单容器（属性/相机/GPU/riskcheck）说明与验证命令 |
| `docs/container-proxy.md` | **每容器独立代理**：反向 SSH + socat + 每容器端口 |
| `docs/wx-containers.md` | **五台纯微信容器**：wx1–wx5 的身份、代理、服务与验证 |
| `build/wx-start.sh` | 启动单台微信容器、等待 boot、装微信、配代理 |
| `deploy/stage_sogou_ime.sh` | 校验并暂存固定版本搜狗输入法 APK，供所有 wxN 及未来实例统一安装启用 |
| `build/g98-wx@.service` | systemd 模板：`g98-wx@1..5` |
| `build/wx-touchd.py` | 每容器触摸桥：默认 inputd + Unix socket + loopback TCP；可选 `--backend uinput`（2026-12-17 09:12–09:16 +08:00 起 wx1–wx5 生产已全部启用 uinput，helper v4 已是受控 IME 与 signature 权限保护的窄 Binder/ContentProvider 文本网关，不再使用可导出广播；全局默认仍 inputd；详见 `docs/G98-输入与系统完整性远期方案.md` 与 `host/uinput-bridge/README.md`） |
| `build/wx-touch.py` | 触摸桥 CLI（`tap/down/move/up/key/raw/paste/clip`，可指定 `--socket`） |
| `build/g98-wx-touchd@.service` | 每容器触摸桥 systemd 模板 |
| `build/camidle.sh` | 宿主空闲相机源：640x480 YU12 → `/dev/video10/11` |
| `build/g98-camidle.service` | 空闲相机源 systemd 服务 |
| `build/wx-identities.conf` | wx1–wx5 的 serial / MAC / Android ID / 代理端口表 |
| `build/g98-proxy-relay@.service` | 按端口模板把 docker0 暴露到板子 127.0.0.1 |
| `build/container-proxy.sh` | 给容器设默认路由 + Android 全局代理 |
| `build/g98-proxy-relay.service` | 板子 docker0:18081 → 127.0.0.1:18081 relay |
| `tools/g98-proxy.py` | Windows 侧每容器 HTTP/HTTPS 代理 |
| `build/_rehal7.sh` | 用 NDK 交叉编译 `camera.redroid.so`（Linux/Windows MSYS 均可） |
| `build/m7-start.sh` | 启动 m7 容器、相机源、属性与风控伪装 |
| `build/m7-watch.sh` | m7 容器看门狗脚本 |
| `build/cam-rollout.sh` | 把相机栈热插拔到任意容器（m1–m6） |
| `tools/raw2v4l2.py` | 宿主机侧：TCP 原始帧 → `/dev/video10` |
| `tools/_stream.ps1` | Windows 侧：GDI 实时抓屏 → TCP（15 fps） |
| `tools/_cap.ps1` | Windows 侧：截一张桌面图 |

## 快速回顾

- 当前 **wx1–wx5** 五台纯微信容器（8.0.79/3200）；m7 已于 2026-11-23 停用，`m1`–`m6` 和 VM 线均已停用。
- 每容器代理：wx1–wx5 18082–18086 端口保留，当前直连（`http_proxy=:0`）；m7 的 18081 配置保留但当前不启动；详见 `docs/container-proxy.md`。
- 相机：wx1–wx5 共享宿主空闲源 `/dev/video10/11`；`g98-camidle` 保活，启动时等 YU12 + `keepf` 后重启一次 2.4 provider，Camera2 可见 1 路。
- 外部画面：宿主写 `/dev/video10`（容器内同一节点）即可；触摸用 `/srv/redroid/wx-touch.py N tap 0.5 0.5`。
- RT：历史 m6 验证记录保留在 `docs/rt-implementation.md`。
- 已知限制：v4l2 节点由五台共享、代理依赖 Windows 在线、native 直连可能绕过全局代理、5 台微信仍共用同一条公网出口；相机 640x480 会拉伸；微信登录需人工；uinput 触摸/键盘/文本替代已灰度并完成五实例联合回滚/重放验证，微信业务回归、跨 Android 版本、显示缩放/其它分辨率与 FBE 仍未完成（uinput 触摸的 0/90/180/270 旋转映射已于 2026-12-17 验证并部署 wx1–wx5；受控 IME + 窄 Binder 文本网关 v4 已实现并于当日部署 wx1–wx5，验证范围为 Android 13/Redroid 1080×2400；helper 仍使用测试签名）；hidden-API 镜像目前只验证到 Agent/Probe 加载、Binder 握手与 mock Channel 心跳，真实微信登录/业务未验证。
- 2026-12-17 04:24 +08:00：wx1 已单实例灰度到 uinput（触摸/按键/helper v2 文本通路实测通过，systemd drop-in 与回滚脚本已落地），当时 wx2–wx5 保持 inputd。首次切换因 `dumpsys` 诊断管道触发 system_server watchdog 重启而失败并自动回滚，随后重试成功；证据与注意事项见 `host/uinput-bridge/README.md` 与 `docs/evidence/uinput-production-switch-*`。
- 2026-12-17 04:51 +08:00：wx2 以增量计划完成 uinput 灰度；共享支持文件未重复改写，只新增 wx2 的 touchd drop-in、dashboard 实例映射与实例资源。证据见 `docs/evidence/uinput-production-wx2-*` 与 `uinput-production-wx1-after-wx2-2026-12-17.png`。
- 2026-12-17 09:12–09:16 +08:00：wx3–wx5 继续按增量计划完成 uinput 灰度，保留 wx1、wx2 的映射与资源；09:17 全量复核显示 wx1–wx5 全部无 `inputd` 进程、默认 IME 仍为 LatinIME，5 个实例令牌互不相同，全部服务 active/enabled；证据见 `docs/evidence/uinput-production-wx3-5-2026-12-17.txt` 与 `uinput-production-all5-state-2026-12-17.json`。
- 2026-12-17 10:05–10:10 +08:00：修复连续触摸同一坐标时 Linux input core 丢弃重复 ABS 导致后续点击无位置事件的问题（`_touch_down` 在边界内发一像素脉冲后再发真实坐标）；bridge 单测 43 项、uinput 相关单测共 79 项通过。生产部署后五实例并发验证：并行粘贴全部成功，8 轮重复坐标触摸+返回 40/40 完成；证据见 `docs/evidence/uinput-touch-repeat-fix-2026-12-17.txt`、`uinput-concurrency-probe-*` 与 `uinput-concurrency-after-wx*.png`。联合回滚与重放随后完成，见下条；微信业务回归等仍未完成。
- 2026-12-17 10:33–10:51 +08:00：wx1–wx5 联合回滚到 inputd 基线并完成回退冒烟（五台 warm 正常，console3 touch 打开 Settings SearchActivity、HOME 回 Launcher）；随后按各自既有快照顺序重放 uinput（不清数据），并修复重放候选旧 bridge 覆盖坐标修复版的问题。最终只读复核显示五台全部 uinput、全部 unit active/enabled、token 互不相同、默认 IME 仍 LatinIME；五实例并行粘贴全部成功，8 轮重复坐标触摸+返回 40/40 并回到 Launcher。证据见 `docs/evidence/uinput-joint-rollback-reapply-2026-12-17.txt`、`uinput-joint-rollback-wx*.log`、`uinput-production-reapply-wx*.log`、`uinput-production-state-reapplied-2026-12-17.json` 与 `uinput-concurrency-reapplied-wx*.png`。
- 2026-12-17 11:35 +08:00（历史状态，当日 13:13 已修复）：隔离 wx6 实测显示旋转限制。Android 13/Redroid 在 `user_rotation=1`（横屏逻辑屏 2400×1080，`wm size` 仍为物理 1080×2400）下，shell `input tap 1200 625` 正常打开 Settings SearchActivity，但生产式 uinput 发 raw `D 625 1200` 时 InputReader 得到 cooked `(1199,625)`，超过 InputDispatcher 侧窗口可命中区 `[0,0][1080,2400]` 而丢弃；raw `D 810 1999`→cooked `(400,810)` 能打开 SearchActivity。另建的 2400×1080 uinput 设备仍出现缩放/旋转错位。**当时 uinput 仅支持自然竖屏（1080×2400），非自然旋转的坐标系不匹配；生产 wx1–wx5 当时未改动（均已由下方 13:13 记录取代）。** 隔离 wx6、临时 bridge、额外设备与临时文件已清理。证据见 `docs/evidence/uinput-rotation-landscape-2026-12-17.txt`。
- 2026-12-17 12:04 +08:00：隔离 hx1 的 `g98/redroid-panthor-rt:13-fuxi-v14-hiddenapi` 完成 Agent/Probe 基础兼容实测：WeChat 8.0.79 进程加载 Probe 并 `probe_state=ready`，Agent 使用隔离 mock Channel enrollment 后 Probe `binder_state=authenticated`、Agent `probe_hello_connected`→`probe_link_running`；保留同一数据重启后 Agent 仍 `created enrolled=true`、Probe 再次 ready/authenticated，重加 hx1 临时路由规则后 mock heartbeat HTTP 200（`wechat_login_state=logged_out reason=auth_key_empty`）。该 mock 不是生产 Channel，未验证真实微信登录/业务、生产灰度或回滚；P3 仍需完整 riskcheck 与灰度回滚。清理后只读复核 wx1–wx5 仍全部 uinput、unit active/enabled、默认 LatinIME、无 inputd、生产哈希未变。证据见 `docs/evidence/hx1-hiddenapi-agent-probe-2026-12-17.txt` 与 `docs/evidence/uinput-production-state-after-hx1-2026-12-17.json`。
- 2026-12-17 13:13 +08:00：非自然旋转的 uinput 坐标适配已部署 wx1–wx5 并验证。生成的 IDC 改为 `touch.orientationAware = 1`；`console3` 按实例短缓存 `mCurrentRotation=ROTATION_N`，由 `touch_backend.touch_point()` 对 `uinput` 将当前逻辑画面的归一化坐标逆旋转为物理面板 raw 坐标，shell `input` 回落仍用逻辑坐标；`console3` 的 touch API、前端 WS 注入与回落路径统一走该映射。隔离 wx6 在 ROTATION_0/90/180/270 四个方向均经触摸命中验证；生产 wx5 在 ROTATION_90 下由 `/api/touch` 发送逻辑 `(1199,625)` 对应的归一化坐标，返回 `{ok:true,x:455,y:1200,daemon:true}`，成功打开 Settings `SearchActivity` 且 `mInputShown=true`，随后恢复原竖屏设置并回 QuickstepLauncher。五台生产 IDC 均为 `orientationAware=1`，各实例 InputReader 仅加载自己的 `g98-wxN-touch` 与键盘设备，无 `inputd`。发布后只读复核五台触摸设备均 `Device 6`、`OrientationAware=true`、设备代次 106/106/102/106/104；dashboard 与 `g98-wx-touchd@1–5` 全部 active。证据见 `docs/evidence/uinput-rotation-prod-apply-2026-12-17.log`、`uinput-rotation-prod-verify-2026-12-17.log`、`uinput-rotation-e2e-2026-12-17.txt`、`uinput-rotation-e2e-wx6-90-2026-12-17.png` 与 `uinput-rotation-isolated-2026-12-17.txt`；操作与限制见 `host/uinput-bridge/README.md`。本次仅在 Android 13/Redroid 1080×2400 验证旋转；显示缩放、其它分辨率、跨 Android 版本与微信业务回归仍未验证；未清 `/data`。
- 2026-12-17 13:40–13:42 +08:00：helper v3（versionCode=3，APK SHA-256 `a951776bdd3fa57a0a789ad472675a3564c15f3eea1b6fc52cb8e0628d09f76b`）在 wx1–wx5 就地升级并验证：新增 `signature` 级权限 `com.g98.texthelper.permission.SET_CLIPBOARD`，只有同签名应用或受特权/root 调用方可送达 receiver，再经每实例令牌校验写入剪贴板；升级后五台令牌哈希保持不变。隔离 wx6 中无该权限的非特权探针即使带正确令牌也被系统 `Permission Denial` 拒绝（回到 v2 对照时同一探针可送达）；生产端 root `am` 经 wx-touchd→uinput→helper 的剪贴板路径五台均成功。首次升级因外部执行脚本变量错误在 wx1 安装后失败，已自动将五台重装回 helper v2、令牌均保留，修正后五台升级成功；旧/新 APK 备份在 `/var/backups/g98-helper-auth-v3-2026-12-17`。证据见 `docs/evidence/uinput-helper-auth-v3-*.txt`；13:49 最终只读复核确认仅 wx1–wx5 容器、wx6 已移除，五台剪贴板 E2E 与运行时哈希保持。helper 仍是公开 SDK PoC（测试签名、receiver exported、令牌经 `am` 命令行传递、root/特权调用者不受 signature 权限约束），不是受控 IME 或受鉴权窄 Binder/服务；跨版本、微信业务回归与 FBE 仍未完成。
- 2026-12-17 14:00–15:48 +08:00：helper v4 改为受控 IME + 窄 Binder（signature 权限保护的导出 ContentProvider，名称 `G98TextGatewayProvider`，不再声明 ClipboardReceiver）。默认 IME 在托管安装时切到 `com.g98.texthelper/.G98InputMethodService`，`P/C` 都通过 `IInputConnection.commitText` 提交文本，不再写系统剪贴板或发送 `KEYCODE_PASTE`。helper 版本 `versionCode=4 / versionName=0.4`，APK SHA-256 `216c8247da7caa9711bf1a288d8bd846a8439f87b76acbf1a88f5ee36f194caf`，并部署 `/srv/redroid/g98-textclient.dex`（`cc4dcc09…`）到容器 `/data/local/tmp/g98-textclient.dex`；`uinput_provision.py` 已支持托管 v3→v4 升级、保存并恢复旧默认 IME、清理客户端 DEX。新 `uinput_bridge.py`（`f4c1c62b…`）以 `docker exec -i` 运行短暂 root `app_process` 客户端，令牌与 Base64 文本只经 stdin 传递。15:47:52 最终检查确认 wx1–wx5 全部为 v4、默认 IME 为 G98、InputMethodService 已连接、无 inputd、token 0600、仅五个容器运行；经生产 socket 的五台 `clip` 请求全部 `ok:true`，截图上五台均显示 `G98-v4-wxN-OK`。测试 95 项 + bridge 46 项 = 141 项通过。证据见 `docs/evidence/uinput-ime-narrow-binder-isolated-2026-12-17.txt`、`uinput-ime-narrow-binder-prod-2026-12-17.txt` 与三张隔离、五张生产截图。仍使用测试签名 keystore、provider 仍 exported（依赖 signature 权限 + root/self UID 检查 + 64 hex 每实例令牌），未验证真实登录微信输入框、跨 Android 版本/缩放或 FBE。

- 2026-12-18 14:40–14:45 +08:00：g98-textclient 改为每实例常驻 `serve`，修复 Web 受控文本逐字输入每字等待约 10 秒。原 one-shot `app_process` 每次提交冷启动 Android framework 8–12 秒；新 `G98TextClient serve` 在已启动进程中复用受控 IME `G98TextGatewayProvider.submit`/`commitText`，`uinput_bridge.py` 为每实例保留一个 worker，token 仍只经 stdin 并在每请求读取（可热轮换），超时/退出才重启。helper APK 未改（仍 v4，216c8247…）；新 `g98-textclient.dex` SHA-256 `d942d7c36a66321153dc2ceaa6344818716058922b56d3f0f300a24469850e74`、bridge `e0b460908ff838e65228d038e47a2335a740fc0710e4901774850eb1714ba42c`。测试：仓库 unittest 95 项 + bridge 48 项 = 143 项通过。部署后 wx1–wx5 unit 全部 active、五容器均是新 DEX 且各 1 个常驻 worker；wx3 逐字符回执 6–11ms，真实 `/api/text` 发送中文+emoji 返回 `ok:true`、0.529 秒（含唤醒），截图确认。发布备份在 `/var/backups/g98-textclient-persist-2026-12-18/`；回滚/限制见 `host/uinput-bridge/README.md` 与 `docs/evidence/uinput-textclient-2026-12-18.txt`；未向真实微信会话发消息、没有改动其它容器前台 App。

- 2026-12-18 16:08–16:14 +08:00（历史状态；默认输入法已由 21:10 起的搜狗默认条目取代）：搜狗输入法 `20.21.1`（versionCode `2661`，APK SHA-256 `9340cff1a31c6a305d18b2c75e41e9f839def8735e11e116616b570742251d3b`）成为所有 wxN（含未来新建实例）的标准组件。`wx-start.sh` 的 `ensure_sogou_ime` 幂等确保已安装并进入 `ime list -s`，但**不替换默认输入法**；默认及当前连接仍是 G98 helper，受控文本通路不变。新板 `deploy/install.sh` 调用 `deploy/stage_sogou_ime.sh`：复用本板验证过哈希的 APK，否则从 GitHub Release `sogou-ime-20.21.1` 下载；恢复包强制带上 `apks/sogou.apk`。实际部署 wx1–wx5 时 wx3 首次遇到 `pm install` 报 Success 后 IME 服务尚未扫描完（`unrecognized IME ID`），于是增加最多 30 次、每次间隔 1 秒的重试并补回归测试。最终五台均为 `versionName=20.21.1`、`com.sohu.inputmethod.sogou/.SogouIME` 已启用、默认和当前绑定均为 `com.g98.texthelper/.G98InputMethodService`。测试：仓库 unittest 104 项 + bridge 48 项 = 152 项通过，Node 7+12 项通过，`locked_boot_test.py` 与 `verify_sources.py` 通过。证据见 `docs/evidence/sogou-ime-rollout-2026-12-18.txt`；板子脚本备份在 `/var/backups/g98-sogou-ime-20261218/wx-start.pre.sh`。

- 2026-12-18 17:52–17:54 +08:00：修复 uinput 拖动/滑动周期性卡顿。根因是 `console3` 的 WS 输入线程在每次移动时同步用 `docker exec ... dumpsys window displays` 读旋转，每 0.5 秒及每次 D/T 阻塞约 120ms，后面的指针事件排队形成约 140ms 级锯齿延迟。`touch_rotation_for_input()` 现在改为旋转缓存 stale-while-revalidate：热路径立即返回最近角度，过期后只起一个后台刷新线程；`/api/display` 仍同步强制刷新。修复前 warm 60Hz M 流 p90=89.0ms、max=137.7ms、mean=21.3ms；修复并重启后同流 p90=4.7ms、max=36.3ms、mean=3.1ms（120/120 事件落日志，响应间隔约 16ms）。生产 `/root/console3.py` 已更新为 `741f6ade…`（旧版备份 `/root/console3.py.before-touchrot-20261218-175255`，`g98-dashboard` active）。离线回归：仓库 unittest 110 项 + bridge 48 项 + Node 19 项全部通过。说明与残余冷启动限制见 `docs/evidence/uinput-touch-hotpath-2026-12-18.txt` 与 `docs/G98-架构与验证.md`。

- 2026-12-18 18:41–18:50 +08:00：wx1–wx5 全部补上 MIUI 14 版本属性 `ro.miui.ui.version.name=V140`、`ro.miui.ui.version.code=14`。locked rootfs 是只读 ext4，新宿主工具 `host/g98-miui14-props.sh` 逐台 `systemctl stop` 后离线 loop 挂 `/srv/rootfs/wxN/rootfs.ext4` 追加 `/vendor/build.prop`，备份原文件再重启；五台 `getprop` 实测 `V140`/`14`、容器 boot/running、型号/fingerprint/安全补丁/密钥后端均保持原值。过程中发现 `PartOf` 只随 stop 停 `g98-wx-touchd@N` 不会随 start 自动拉起，已立即恢复全部 touch bridge 并改工具显式 start+检查；最终五台 `g98-wx@`、`g98-wx-touchd@` 全 active。离线新增 `tests/test_miui14_props.py` 通过；全套 unittest 110 项 + bridge 48 项 + Node 19 项通过。说明/回滚/实测证据见 `docs/G98-架构与验证.md`、`docs/evidence/miui14-props-rollout-2026-12-18.txt`。只证明了属性回读，不代表微信风控环境异常已消失。

- 2026-12-18 19:28–19:41 +08:00（历史状态；其中“默认/当前输入法均为 G98 helper”已被下一条的 Sogou 稳态默认取代）：MIUI 14 两个版本属性改为**默认自动固化**。`wx-start.sh` 在已有容器 start、新 container create、simple/deep reset 共用的启动链中，先幂等检查 locked rootfs 的 `/vendor/build.prop`，缺失才停容器后离线挂载追加并备份，冲突值拒绝启动；容器 boot 后再回读 `V140/14` 才继续，不能靠容器内只读 `setprop` 或运行时写 `ro.*`。console reset 统一经 `initialize_reset_phone` 调生产 `wx-start.sh`，不再 raw `docker start` 绕过；并在初始化末尾对 uinput 实例重跑 `g98-wx-touchd@N`（`uinput_provision up`），否则重置会停回 LatinIME 且无文本网关令牌。wx5 实际 stop/start 灰度验证自动生效；发现并修复上述 reset 的默认 IME 回归后，生产已部署最终 console `c720e4f4…`、wx-start `3d0eb611…`，五台 `V140/14`、默认/当前输入法均为 G98 helper、`g98-wx-touchd@1..5` 全 active。测试：unittest 110 + bridge 48 + `console_reset_test.py` Python 36 & Node 12 全过。未对已登录实例清数据做破坏性 reset，也未验证对微信风控的影响；证据 `docs/evidence/miui14-props-auto-persist-2026-12-18.txt`，说明/回滚见 `docs/G98-架构与验证.md`。

- 2026-12-18 21:10–21:27 +08:00：搜狗输入法 `com.sohu.inputmethod.sogou/.SogouIME` 改为所有 `wxN` 的**稳态默认输入法**，并固化进启动、新建、重建、simple/deep reset 与托管 provision 路径。`wx-start.sh` 的 `ensure_sogou_ime` 现在幂等安装、启用、`ime set` 选搜狗并回读 `default_input_method`；启动链随后不再用 LatinIME/helper 覆盖它。`uinput_provision.py up` 保持 helper 已启用，但强制默认与读回均为 Sogou（rollback/`down` 也优先恢复 Sogou）。受控文本通路仍走 helper：`uinput_bridge.py` 的 `TextHelperClipboard` 仅在每次 `P/C` 提交窗口临时切到 `com.g98.texthelper/.G98InputMethodService`，用 `dumpsys input_method` 快速确认 `mCurMethodId/mCurId/mHaveConnection/mBoundToMethod` 已绑定（2 秒超时、50ms 轮询），`finally` 恢复并回读 Sogou。首版在提交窗口轮询一次性 helper `status`（实测单次约 7.9 秒），每次粘贴约 8.9–9.0 秒；改为解析框架 `dumpsys input_method` 后回执 994ms。生产最终 `/srv/redroid/uinput_bridge.py` `fb90263b…`、`/srv/redroid/uinput_provision.py` `8e1806ee…`、`/srv/redroid/wx-start.sh` `ab643044…`（`host/v4l2-hardening/SHA256SUMS` 同步）；wx5 先灰度，重启 bridge 约 8.75 秒，真实粘贴 `G98-WX5-SOGOU-FAST-2125` 成功、回执 994ms，截图确认文本与搜狗键盘；随后 wx1–wx4 逐台切换，各约 8.6–9.8 秒，未清 `/data`。21:29:42 最终只读复核：五台 `default_input_method` 与 `mCurMethodId` 均为 `com.sohu.inputmethod.sogou/.SogouIME`，enabled 含 LatinIME/Sogou/G98 helper，`g98-wx@`/`g98-wx-touchd@` active、NRestarts=0，`g98-dashboard` active。首次手动用搜狗输入仍会显示搜狗欢迎/隐私授权弹窗，须用户自行选择同意或拒绝，系统不代点；未对已登录实例做 reset、未在真实微信输入框验证。测试：unittest 111 + bridge 58 = 169 项、Node 7+12 项、`console_reset_test.py` 36+12 项、`locked_boot_test.py`、`verify_sources.py`、`bash -n build/wx-start.sh` 与 `git diff --check` 全通过。证据见 `docs/evidence/sogou-default-ime-2026-12-18.txt` 与 `sogou-default-ime-2026-12-18-wx5.png`；回滚备份在 `/var/backups/g98-sogou-default-20261218/`，实现/限制见 `docs/G98-架构与验证.md` 与 `host/uinput-bridge/README.md`。

- 2026-12-18 23:11–23:23 +08:00：修复搜狗稳态默认下逐字交互输入仍不流畅。根因是每个 `P/C` 仍需临时切 G98 helper 再切回 Sogou；`uinput_bridge.py` 改用每实例预热的一个 root `inputd` worker（`--nice-name=g98-inputd-clipboard`），以 stdin 一行 `P <base64>` 设剪贴板并注入 `KEYCODE_PASTE`，全程不切输入法；含中文/emoji，旧 helper 通路实现保留供回滚。`build/inputd.jar` 更新为已验证的 3819B/P/C-capable 制品，SHA-256 `b5eb30ebe13cc680697e31d1fd512f1ce0501c0c79607fde78ccc7c4adbb216b`，宿主持久文件 `/srv/redroid/inputd.jar`；每次 `InputdClipboard.start()` 都先 `docker cp` 到容器再拉起 worker，新容器/重建/reset 不依赖容器 `/data` 中预置 jar；本轮未做破坏性 reset，重置场景按代码路径与单测验证。wx5 灰度重启约 8.56s，真实 `POST /api/text` 逐字符：首字 540.2ms（重启后冷请求），后续 ASCII 31.5–37.5ms、中文 33.2ms（原约 650–960ms/字），截图确认 `ABC998abc微信输入测速` 与搜狗键盘；wx1–wx4 逐台切换各 8.47–8.94s，23:23:42–45 复核五台 `g98-wx-touchd@`/`g98-wx@` active、各1个常驻 worker、默认/当前 IME 均 Sogou、journal 无异常。生产 bridge SHA-256 `4ba3f06b…`（旧备份 `/var/backups/g98-inputd-fast-20261218/uinput_bridge.pre.py`），`wx-touchd.py` 等其它组件未改。测试：仓库 unittest 111 + bridge 64 = 175 项通过（bridge 新增 6 个 `InputdClipboardTests`）。证据 `docs/evidence/uinput-inputd-fast-2026-12-18.txt` 与 `docs/evidence/uinput-inputd-fast-2026-12-18-wx5.png`；实现/回滚/边界见 `host/uinput-bridge/README.md`。

- 2026-12-19 11:51–11:55 +08:00：修复生产实例独立数据卷布局下的 wx2 深度重置并完成首台实测。`console3.board.py` 的 `reset_target()` 新增 `mounted_data_volume()`，只允许 `/proc/self/mountinfo` 中 fstype `ext4`、source `/dev/mapper/wxNdata` 的整卷根挂载，继续拒绝未知来源或更深层嵌套挂载；普通目录布局仍走原路径。`reset_transaction()` 在挂载卷上改用卷内 `.g98-reset-incoming` / `.g98-reset-outgoing` 暂存与 `swap_mounted_data()`（跨文件系统 rename 会 EXDEV，且不能 rename 挂载点本身），在提交删除旧树之前可回滚，失败回滚不完整时抛 `VolumeRollbackError` 保留现场。`restore_reset_touch_input()` 改校验重置后默认输入法回到搜狗而非 G98 helper。板端此前没有 `.persona-secret`、`persona-registry.json` 和五台 persona；按现有 `persona.board_secret()` 公开引导入口首次生成 0600 root:root 共享密钥，随后 wx2 获 generation=1 的新 persona。重置 wx2（新容器 `a2691bb96230`）后：微信回到全新急救桌面 `logged_out`，原登录/安全授权文件与 Agent `workphone_device_identity.xml` 均消失，Agent `not_enrolled` 且 `device_id=null`，serial/Android ID/IMEI/IMSI/ICCID/Wi-Fi 身份全部轮换，系统设置（搜狗默认、分辨率、MIUI 14 属性等）保留；只重置 wx2，wx1/wx3/wx4/wx5 容器保持原 ID，五台服务均 active。生产 `/root/console3.py` 更新为 `75a2aa32…`，旧版备份保留于宿主机。回归：`tests/console_reset_test.py` 40 项 + 内嵌 Node 12 项、仓库 unittest 111 项、bridge unittest 64 项、`tests/test_miui14_props.py` 与 `locked_boot_test.py` 均通过。完整前后对照见 `docs/evidence/wx2-deep-reset-2026-12-19.txt`，实现与边界见 `docs/G98-架构与验证.md`。

- 2026-12-19 13:43–15:16 +08:00：虚拟 Wi-Fi 世界第二版落地并完成 wx1–wx5 生产验收。新增 `host/wifi_world.py` 统一生成 55 个邻居位置 × 3 路同信道 BSS 与家宽生活化 SSID 池；`persona.py`、`g98-wifi-ap.sh`、可见性/漂移/重建/身份脚本和 `deploy/hwsim/install-hwsim.sh` 已切到 67 射频、170 路 hostapd；生产重建后五台各自连接不同家宽（RSSI -43/-48/-53/-55/-50 dBm），单机扫描去重 SSID 为 85/82/88/73/85 条，实际 hwsim group 与 `wifi_world.visibility_mask` 五台全部一致，连续 6 轮每 12 秒观测掩码均发生走动变化且五台保持在线。离线 unittest 136 项通过（新增/扩充 `tests/test_wifi_personalization.py`）；本轮未清 `/data`、未重登微信、未改输入/相机链路。实现、验收数据与限制见 `docs/G98-虚拟SIM与WiFi环境.md` 的 3.3.1/3.5 节。

## 许可

内部工程记录，按现状提供。
