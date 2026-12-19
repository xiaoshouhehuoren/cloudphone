# uinput-bridge PoC

原为**不接入生产**的 Linux Python 3 标准库 PoC；自 2026-12-17 04:24 +08:00 起 wx1 生产已灰度启用，04:51 +08:00 起 wx2，09:12–09:16 +08:00 起 wx3–wx5 也通过增量计划依次启用（现 wx1–wx5 全部 uinput，全局默认仍 inputd，见下文“生产灰度切换”）。每个 wx 实例创建一台虚拟单点触摸屏和一台虚拟键盘，用 `input_event` 替代 `app_process` / `InputManager.injectInputEvent` 反射通路。

真实后端只允许打开 `/dev/uinput`，不会打开、读取或写入已有的 `/dev/input/event*`，更不会操作宿主真实输入设备。读取 sysfs 来识别刚创建的虚拟设备不属于设备写入。

## 文件与边界

- `uinput_bridge.py`：协议解析、uinput 后端、事件状态机、Unix socket / stdio 服务。
- `test_uinput_bridge.py`：使用 fake device 的便携单元测试，不需要 Linux、root 或 `/dev/uinput`。
- `uinput_provision.py`：按实例把宿主已创建的 uinput 设备接入 wxN 容器的资源配置/回滚工具（已在隔离环境及 wx1–wx5 生产验证；生产 unit 已通过 `g98-wx-touchd@1`–`g98-wx-touchd@5` 的托管 drop-in 启用）。
- `uinput_systemd.py`：按实例渲染/安装/卸载 `g98-wx-touchd@N.service` 的托管 drop-in（把 `ExecStart` 切到 uinput 并接入 provision 生命周期，并写入容器单元的 `After`/`PartOf` 排序；已在隔离环境验证，并已安装到 wx1–wx5 生产 `g98-wx-touchd@1`–`g98-wx-touchd@5` 的 drop-in）。
- `uinput_rollout.py`：生产接入前的**只读**工具：预检（检查暂存文件、console3 适配、systemd/drop-in 状态、容器与 `/dev/uinput` 前置条件）、只读快照/备份（把审核过的生产基线文件复制到新目录并写 SHA-256 清单）以及只输出 JSON 的切换/回滚计划 `plan`；后续实例的增量计划会合并已有托管 dashboard 实例映射、复用哈希一致的共享支持文件，并只回滚本次新增的 per-instance 资源。它不执行计划、不安装、不重启、不修改任何配置。wx1–wx5 生产切换使用另行审核的本地执行脚本应用其 plan，见“生产灰度切换”。wx2 切换后已把包含多实例增量计划的新版只读工具部署到生产 `/srv/redroid/uinput_rollout.py`（SHA-256 `4db74966...`，0644），旧版 `dc30b09e...` 备份在 `/root/g98-uinput-rollout.py.pre-multi-2026-12-17.bak`（0600）；wx3–wx5 沿用该工具，本次只更新规划工具文件，不重启或修改运行中的 dashboard/touchd/容器。
- `console3-uinput-only.patch` 与 `console3-uinput-only.manifest.json`：从原始 wx1 生产 `/root/console3.py` 快照（`82012b34…`）到当前已部署候选的合并补丁（13 个 hunk = 原 uinput-only 8 个 + 13:13 的旋转坐标适配 5 个，明确排除仓库中 3 个 HWSIM/wifi hunk）；记录基线、补丁、候选及仓库参考的 SHA-256。旧 8-hunk uinput-only 版自 04:24 起应用 wx1、04:51 起 wx2、09:12–09:16 起 wx3–wx5；13:13 起 wx1–wx5 已更新为 SHA-256 `213be0ee…` 的旋转适配版（`applied_to_production=true`），见下文旋转适配与生产灰度记录。
- `wx-touchd-uinput-only.patch` 与 `wx-touchd-uinput-only.manifest.json`：针对 wx1 生产 `/srv/redroid/wx-touchd.py` 快照生成的 uinput-only 补丁（12 个 hunk）；保留生产默认 inputd 启动命令 `app_process /data/local/tmp inputd.InputDaemon`，不引入仓库中优先 `mtk-console` 的无关默认路径变更；记录基线、补丁与候选哈希，已于 2026-12-17 04:24 应用到 wx1 生产，04:51 的 wx2 及 09:12–09:16 的 wx3–wx5 增量切换沿用同一候选文件。
- `cloudphone/tests/test_uinput_provision.py`：使用 fake docker runner 与临时 sysfs 的便携测试，不操作真实容器。
- `cloudphone/tests/test_uinput_systemd.py`：使用临时目录验证 drop-in 渲染、所有权标记与拒绝覆盖的便携测试。
- `cloudphone/tests/test_uinput_rollout.py`：使用 fake systemctl/docker runner 与临时目录验证只读预检、快照备份及切换/回滚计划的便携测试。
- `cloudphone/tests/test_uinput_console3_patch.py`：校验合并补丁/manifest/仓库参考哈希，并确认补丁包含 uinput 与旋转适配 hunk（13 个），且记录已部署状态。
- `cloudphone/tests/test_uinput_wx_touchd_patch.py`：校验 wx-touchd 补丁/manifest/仓库参考哈希，并确认默认 inputd 启动命令未被改写。
- `__init__.py`：空包标记。

桥 PoC 本身不修改 `InputDaemon.java`、镜像、服务或线上板。`cloudphone/build/wx-touchd.py` 增加了默认关闭的 `--backend uinput` 前台隔离集成；`cloudphone/host/console3.board.py` 另有默认关闭的 uinput 适配（见下文）。未显式配置的实例和全局默认后端仍是 `inputd`；wx1–wx5 已通过 dashboard drop-in 按实例设为 uinput。PoC 默认 socket 名称也刻意与现有 `wx-touch-N.sock` 不同（生产由 drop-in 显式指定控制 socket）。

当前 PoC 只实现单点触摸，不是完整的多点触控协议。K 的支持范围是程序中的显式 Android→Linux 映射表；未映射键返回 `UNSUPPORTED_KEY`，绝不把 Android keycode 错当成 Linux keycode 直接发出。

## 保留的命令与坐标语义

### Raw（每行一条）

```text
T 540 1200       # down，35 ms，up
D 540 1200       # down
M 560 1300       # move
U 560 1300       # up
K 4              # Android KEYCODE_BACK，经映射后发送 Linux KEY_BACK
P aGVsbG8=       # 提交 hello；当前生产走 inputd 剪贴板+粘贴，见“逐字流畅输入”
C aGVsbG8=       # 同上；历史回退 helper 通路则走受控 IME commitText
```

P/C 的 payload 必须是严格 Base64，解码后必须是 UTF-8。默认没有文本适配器，所以这两条会明确返回 `CLIPBOARD_UNAVAILABLE`。当前生产启用 `--clipboard-helper` 时选择 `InputdClipboard`（P/C 同一快速通路）：root inputd 设置剪贴板并注入 `KEYCODE_PASTE`，不切输入法，见下文“逐字流畅输入”。历史回退的 `TextHelperClipboard`（helper v4）则通过受控 IME 的 `commitText` 提交文本，不设置系统剪贴板也不发送 `KEYCODE_PASTE`；协议中的 P/C 名称为了兼容保留。

### JSON（每行一个对象）

```json
{"a":"t","fx":0.5,"fy":0.5}
{"a":"d","x":540,"y":1200}
{"a":"m","x":560,"y":1300}
{"a":"u","x":560,"y":1300}
{"a":"k","code":4}
{"a":"raw","line":"T 540 1200"}
{"a":"p","data":"aGVsbG8="}
{"a":"c","data":"aGVsbG8="}
```

动作别名保留 `tap/down/move/up/key`；另外提供 `paste/clip/clipboard`。成功响应保持现有核心字段：

```json
{"ok":true,"line":"T 540 1200","w":1080,"h":2400}
```

错误响应为 `{"ok":false,"error":"...","code":"..."}`。协议错误不终止进程；设备创建、写入或清理错误是致命错误，服务会进入清理并退出。

坐标规则与 `wx-touchd.py` 一致：

1. 同时给出 `x/y` 时使用绝对像素；只给其中一个会报错。
2. 否则使用 `fx/fy`，缺省均为 `0.5`，分别乘以 `(width-1)` / `(height-1)`。
3. 钳制到 `[0,width-1]` / `[0,height-1]`，再按现有 Python 桥的 `round` 语义转为整数。
4. raw 浮点像素也按同样的钳制和取整规则落到整数 ABS 轴。

默认屏幕为 `1080x2400`，运行时必须以实际 `wm size` 核对，必要时传 `--width/--height`。**2026-12-17 13:13 +08:00 起旋转坐标适配已部署 wx1–wx5**：IDC 使用 `touch.orientationAware = 1`，由 InputReader 按显示方向旋转；`console3.board.py` / `touch_backend.py` 根据 `dumpsys window displays` 的 `mCurrentRotation=ROTATION_N` 把当前逻辑画面的归一化坐标逆旋转成物理面板 raw 坐标后交给 uinput（前端 WS 注入使用同一映射），shell `input` 兜底则使用逻辑坐标。隔离 wx6 已在 ROTATION_0/90/180/270 验证触摸命中；生产 wx5 在 ROTATION_90 下经 `/api/touch` 发逻辑 `(1199,625)` 对应的归一化坐标，返回 raw `(455,1200)` 并成功打开 Settings `SearchActivity`、显示 IME。当前仅在 Android 13/Redroid 1080×2400 验证；显示缩放/其它分辨率、跨 Android 版本未验证。旧限制证据 `docs/evidence/uinput-rotation-landscape-2026-12-17.txt` 已被修复取代；新证据见 `docs/evidence/uinput-rotation-prod-*.log`、`uinput-rotation-e2e-2026-12-17.txt` 与 `uinput-rotation-isolated-2026-12-17.txt`。

## 生命周期与故障恢复

- 每实例两个独立 fd、两个独立虚拟设备，默认名称为 `g98-wxN-touch-poc` 和 `g98-wxN-keyboard-poc`。`--device-suffix` 可改后缀（默认 `-poc`，空字符串得到 `g98-wxN-touch` / `g98-wxN-keyboard`）；`wx-touchd.py --uinput-device-suffix`（或 `G98_UINPUT_DEVICE_SUFFIX`）会转发给桥。因值以 `-` 开头，手工传参时须用等号形式 `--device-suffix=-poc` / `--uinput-device-suffix=-poc`；空值可用 `--device-suffix=`。
- 触摸使用 type-B MT tracking ID、`BTN_TOUCH`、`ABS_MT_POSITION_X/Y` 和兼容的 `ABS_X/Y`，每个动作以 `SYN_REPORT` 结束。
- 重复 D 会先释放上一个 contact；正常 U 或 T 完成后清除按下状态。
- 如果 key-up 或 touch-up 写入失败，按下状态会保留，关闭时先重试释放，再执行 `UI_DEV_DESTROY` 和 `close`。
- SIGINT/SIGTERM、stdio EOF、致命设备错误都会进入清理。即使 SIGKILL 无法运行 Python 清理，内核也会在本进程最后一个 uinput fd 关闭时销毁其虚拟设备。
- 停止信号只触发一次：首次 SIGINT/SIGTERM 进入清理，清理期间的后续信号被忽略；`_StopSignal` 继承 `BaseException`，不会被误记为设备清理错误，`main()` 对停止信号正常返回 0。
- Unix socket 只替换同路径的 stale socket；活跃 socket 或非 socket 文件会被拒绝。退出时只在 inode 仍匹配的情况下删除自己创建的 socket。

## 本机单元测试

在仓库根目录运行：

```sh
python3 -m unittest discover -s cloudphone/host/uinput-bridge -v
```

2026-12-17 在 WSL Python 3.12.3 运行结果为 `Ran 46 tests ... OK`（含 helper 客户端 stdin 令牌/文本、`OK:bytes=` 精确回执、每实例令牌必需/错误令牌拒绝、设备名/后缀校验与停止信号清理用例）。测试覆盖 fake device、JSON/raw 解析、down/move/up、35ms tap、key、非法输入、坐标边界、文本适配器失败、异常写入后的释放重试、设备关闭、停止信号只触发一次且清理不吞信号，以及真实后端拒绝 event 节点；旋转适配校验 IDC 为 `touch.orientationAware = 1`。无设备配置生成器也已做 CLI smoke test。

当前 `python3 -m unittest discover -s tests -v` 共运行 95 项（含 6 项 hiddenapi），全部通过；加上本文件 46 项 bridge 测试，uinput 相关合计 141 项。

资源配置工具 `uinput_provision.py` 的离线测试覆盖 ready marker、托管 helper v3→v4 升级、版本门禁、每实例令牌生成/写入、客户端 DEX 安装、IME 切换/保存/恢复与回滚；`tests/test_texthelper_manifest.py` 验证 manifest 的 versionCode、signature 权限以及受控 IME/窄 Binder 组件声明：

```sh
cd cloudphone
python3 -m unittest tests.test_uinput_provision -v
python3 -m unittest tests.test_texthelper_manifest -v
```

生产接入只读预检、快照与切换计划 `uinput_rollout.py` 另有 20 项离线测试通过（含后续实例合并托管 dashboard 映射、复用共享支持文件与拒绝未托管配置的用例）：

```sh
cd cloudphone
python3 -m unittest tests.test_uinput_rollout -v
```

console3 与 wx-touchd 的 uinput-only 补丁各有 3 项完整性测试通过：

```sh
cd cloudphone
python3 -m unittest tests.test_uinput_console3_patch -v
python3 -m unittest tests.test_uinput_wx_touchd_patch -v
```

这些测试**不验证**真实 ioctl 是否被目标内核接受，也不验证 Android 是否识别设备。

2026-12-16 在 G98 真板宿主（`bdy-g98`，内核 `6.18.48-ophub-g98`，`/dev/uinput` 10,223，`CONFIG_INPUT_UINPUT=y`）上执行了一次 `--stdio` 创建/销毁验证：`printf 'T 540 1200\nK 4\n' | python3 uinput_bridge.py 1 --stdio --width 1080 --height 2400` 返回 `READY` 与两条 `ok: true`，退出码 0，无 g98 设备/进程残留（仅内核自动出现通用 `/dev/input/mice`）。期间修正了一处 ABI 细节：`UI_SET_EVBIT/UI_SET_KEYBIT/UI_SET_ABSBIT/UI_SET_PROPBIT` 必须把 bit 作为立即数整数传给 ioctl，不能传 `struct.pack("@i", bit)` 缓冲区，否则 6.18 内核返回 `EINVAL`。后续 wx1 实测已确认容器内节点可触发 EventHub 热插拔，生成的 IDC/kl 可被 InputReader 加载；可选 `--clipboard-helper` 的剪贴板通路也已在 wx1 完成端到端验证（见“剪贴板兼容层”和“已实测”）。

## wx1 隔离验证建议

以下步骤应只在可回滚的 wx1 验证环境中执行。不要停止或替换现有 `g98-wx-touchd@1`，不要复用生产 socket，也不要直接覆盖生产 unit。需要验证 systemd 时使用独立的 `g98-uinput-poc@.service` 模板、独立目录和 PoC socket；所有节点名都使用 PoC 专用名称。

### 1. 暂存并做只读预检

在宿主机执行：

```sh
install -d -m 0700 /tmp/g98-uinput-poc
install -m 0600 cloudphone/host/uinput-bridge/uinput_bridge.py /tmp/g98-uinput-poc/
install -m 0600 cloudphone/host/uinput-bridge/test_uinput_bridge.py /tmp/g98-uinput-poc/

python3 --version
uname -a
ls -l /dev/uinput
test -c /dev/uinput || sudo modprobe uinput
docker inspect -f "{{.State.Running}}" wx1
docker exec wx1 getprop sys.boot_completed
docker exec wx1 wm size
docker exec wx1 sh -c "ls -ld /dev/input; command -v getevent; getenforce"
```

内核需要 `CONFIG_INPUT=y`、evdev（通常 `CONFIG_INPUT_EVDEV=y`）以及 `CONFIG_INPUT_UINPUT=y` 或 `=m`。可根据目标机情况检查 `/proc/config.gz` 或 `/boot/config-$(uname -r)`。宿主进程必须能读写 `/dev/uinput`；容器是否能看到它并不是宿主 PoC 的前提。

如果 uinput 是模块且目标策略允许，可在验证宿主上 `modprobe uinput`。不要为绕过错误而使用 `--privileged`、放宽整台容器或 `setenforce 0`。

### 2. 生成 Android INPUT 配置（此步骤不创建输入设备）

```sh
cd /tmp/g98-uinput-poc
python3 uinput_bridge.py --print-idc > Vendor_6770_Product_7574.idc
python3 uinput_bridge.py --print-key-layout > Vendor_6770_Product_756b.kl
```

- IDC 文件名必须匹配触摸设备的 vendor/product：`Vendor_6770_Product_7574.idc`。它声明 `touchScreen` 且 `touch.orientationAware = 1`，由 InputReader 随显示方向旋转（因此 uinput 模式下客户端发送的是物理面板 raw 坐标；`console3`/`touch_backend.py` 负责从当前逻辑画面的归一化坐标逆旋转）。
- key layout 文件名必须匹配键盘：`Vendor_6770_Product_756b.kl`。它把本 PoC 的 Linux keycode 映射回要求的 Android keycode，包括 HOME、BACK、DPAD_CENTER 和 PASTE；wx1 的默认 `/system/usr/keylayout/Generic.kl` 把 Linux `key 102` 映射为 `MOVE_HOME`，所以 `K 3`（HOME）依赖这份 per-device `.kl`。
- Android 通常从 `/vendor/usr/{idc,keylayout}`、`/system/usr/{idc,keylayout}` 等 INPUT 配置目录加载文件；放到 `/data/local/tmp` **不会**让 InputReader 自动加载。wx1（Android 13）实测可把生成文件临时放到 `/data/system/devices/idc/` 和 `/data/system/devices/keylayout/`，EventHub 会按设备 vendor/product 自动选中。
- wx1 验证时 `/data/system/devices` 原本不存在；创建 `idc`/`keylayout` 子目录并以 root:root、mode 0644 写入上述文件，再启动 bridge、创建节点，`dumpsys input` 即显示对应的 `ConfigurationFile` 和 `KeyLayoutFile`。这条路径无需重启 InputReader 或容器，也无需改只读分区。若目标环境无法写该目录，不要擅自 remount 线上镜像；改用可回滚镜像/overlay，或只做内核层验证。验证后只删除这两个 PoC 文件及本次新建且已空的目录。

### 3. 前台启动独立 PoC

根据实际 `wm size` 调整参数：

```sh
cd /tmp/g98-uinput-poc
python3 uinput_bridge.py 1 --width 1080 --height 2400 \
  --socket /tmp/g98-wx1-uinput-poc.sock
```

看到 `READY /tmp/g98-wx1-uinput-poc.sock` 后再继续。也可使用 `--stdio`，它打印 `READY` 后逐行读取命令，但 EOF 会立即销毁设备，不适合观察长期状态。

启动失败时记录完整 errno。常见原因包括节点不存在、模块未加载、宿主用户无权限、内核不支持 `UI_DEV_SETUP/UI_ABS_SETUP` 或安全策略拒绝。当前后端使用 Linux 通用 `_IOC` 编码和原生 `input_event` ABI，尚未在目标 ARM/内核版本上实测。

### 4. 按名称发现虚拟 event 节点

event 编号不稳定，禁止硬编码。另开宿主终端：

```sh
for n in /sys/class/input/event*/device/name; do
  name=$(cat "$n")
  case "$name" in
    g98-wx1-touch-poc|g98-wx1-keyboard-poc)
      e=${n%/device/name}
      printf "%s %s major:minor=%s\n" "$name" "$e" "$(cat "$e/dev")"
      ;;
  esac
done
```

先按名称确认，再用 `evtest`（若宿主已安装）或 Android `getevent` 只读观察对应虚拟节点。不要对任何匹配到真实鼠标、键盘或触摸屏的节点执行写入。

### 5. 检查 wx1 容器设备节点、设备 cgroup 与 SELinux

```sh
docker exec wx1 getevent -pl
docker exec wx1 ls -l /dev/input
```

如果虚拟设备没有出现，不能据此判断 uinput 写入失败。当前仓库的 `vendor-init/vm.common.rc` 会在 early-init 删除并重建 `/dev/input`，而且容器不必然收到宿主 uevent。需要分别验证：

1. **设备节点**：根据上一步 sysfs 中的 major:minor，在 wx1 为两台 PoC 设备分别建立专用字符节点，例如 `/dev/input/event-g98-touch-poc`。节点必须指向刚核对的虚拟设备，不能照抄示例编号。**必须用 `mknod -m 0666` 原子带权限创建（或先在别处建好权限再 hardlink/rename 进 `/dev/input`）**：EventHub 只在 `IN_CREATE` 时 open（`EventHub.cpp:753` 监听 `IN_DELETE | IN_CREATE`）；先 `mknod`（默认 0644 root:root）再 `chown/chmod` 会被 EventHub 立刻 open 得到 `EACCES`（日志 `could not open ... Permission denied`），随后 chown/chmod 不产生新事件，不会重试。实测 `mknod -m 0666` 后 EventHub 立刻成功打开、InputReader 报 `Device added ... TOUCHSCREEN`/`KEYBOARD | DPAD`。
2. **设备 cgroup**：即使 `mknod` 成功，Docker 设备 cgroup 仍可能拒绝 open。`getevent` 出现 `EACCES/EPERM` 时，需要为目标实例设计最小 `--device`/cgroup 授权；本 PoC 不重建 wx1，也不自动扩大权限。
3. **Android 用户与 SELinux**：节点 owner/group/mode 必须允许 inputflinger，SELinux type 必须匹配目标 Android 策略。实测 wx1 现有 `event0..5` 与新建节点 xattr 均为 `u:object_r:tmpfs:s0`，`system_server` 在 permissive 域且 uid 1000:1000 可直接 O_RDWR 打开；**此环境下 EventHub 的 Permission denied 来自 IN_CREATE 竞态，不是 SELinux**。仍要参考同容器正常节点的 `ls -lZ` 和 AVC denial；不要盲目 `chcon` 或关闭 SELinux。
4. **热插拔**：`getevent` 能读只证明 evdev 节点可用，不等于 InputReader 已接收。实测只要以最终权限原子创建节点，EventHub/InputReader 会通过 inotify 自动添加设备，无需重启容器；`dumpsys input` 可见 `Device ... g98-wx1-touch-poc`。

一次性诊断节点的形式如下，**MAJOR/MINOR 必须替换为本次 sysfs 实值**：

```sh
docker exec wx1 mknod -m 0666 /dev/input/event-g98-touch-poc c MAJOR MINOR
docker exec wx1 mknod -m 0666 /dev/input/event-g98-keyboard-poc c MAJOR MINOR
docker exec wx1 ls -l /dev/input/event-g98-*-poc
docker exec wx1 dumpsys input | grep -E 'g98-wx1'
docker exec wx1 getevent -pl /dev/input/event-g98-touch-poc
```

如果任何一步被 cgroup 或 SELinux 拒绝，记录错误并停止在该边界；不要改用特权容器绕过。

### 6. 发送命令并分层验收

先用 `getevent -lt` 观察**已确认属于 PoC** 的触摸节点，再用标准库客户端发送：

```sh
python3 - /tmp/g98-wx1-uinput-poc.sock <<'PY'
import socket
import sys

commands = [
    '{"a":"t","fx":0.5,"fy":0.5}',
    'D 100 200',
    'M 150 250',
    'U 150 250',
    '{"a":"k","code":4}',
    '{"a":"raw","line":"T 540 1200"}',
    'P aGVsbG8=',
]
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
    sock.connect(sys.argv[1])
    stream = sock.makefile("rwb")
    for command in commands:
        stream.write(command.encode("utf-8") + b"\n")
        stream.flush()
        print(stream.readline().decode("utf-8").strip())
PY
```

分层判断：

- **内核层**：down 有新 tracking ID 和 `BTN_TOUCH=1`，move 更新坐标，up 有 tracking ID `-1` 和 `BTN_TOUCH=0`；K4 在键盘节点产生 Linux `KEY_BACK` down/up。
- **Android 层**：应用实际点击/返回，且 EventHub/InputReader 无异常。2026-12-16 在 wx1（Android 13）做了两组对照：
  - 未安装自定义 IDC/kl：键盘回退到 `/system/usr/keylayout/Generic.kl`。`T 540 760` 使顶层 Activity 从 `com.android.settings/.homepage.SettingsHomepageActivity` 变为 `com.android.settings/.SubSettings`，`K 4` 返回 SettingsHomepageActivity，但 `K 3` 虽返回 `{"ok": true}`，顶层仍停在 SettingsHomepageActivity。默认 `.kl` 把 Linux `key 102` 映射为 `MOVE_HOME`，不是 Android HOME。
  - 临时安装生成的 IDC/kl 并重新创建虚拟设备：`dumpsys input` 确认触摸 `ConfigurationFile: /data/system/devices/idc/Vendor_6770_Product_7574.idc`、键盘 `KeyLayoutFile: /data/system/devices/keylayout/Vendor_6770_Product_756b.kl`。随后 `T 540 760` → `com.android.settings/.SubSettings`，`K 4` → `com.android.settings/.homepage.SettingsHomepageActivity`，`K 3` → `com.android.launcher3/.uioverrides.QuickstepLauncher`。顶层 Activity 变化证明触摸、BACK 和生成 `.kl` 下的 HOME 都被 Android 真正消费；`{"ok": true}` 只代表 bridge/uinput 写入成功，不能代替 UI 验收。
- **剪贴板层**：默认 P 返回 `CLIPBOARD_UNAVAILABLE` 是预期结果，不是触摸/键盘失败。带 `--clipboard-helper` 且 helper 已安装时，C 成功回执只代表公开 `ClipboardManager.setPrimaryClip` 返回且 helper 回报了字节数；P 还必须在同一响应后发送 keycode 279，并以目标输入框的真实可见文本验收。helper 未安装或未确认时 P 应返回 `CLIPBOARD_FAILED` 且不发送粘贴键。

### 7. 回滚

前台按 Ctrl-C 或向 PoC PID 发 SIGTERM。进程应释放按下状态、销毁两台虚拟设备并删除自己的 socket。然后只清理本次创建的资源：

```sh
docker exec wx1 rm -f /dev/input/event-g98-touch-poc /dev/input/event-g98-keyboard-poc
rm -f /tmp/g98-wx1-uinput-poc.sock
rm -rf /tmp/g98-uinput-poc
```

如果曾安装 IDC/key layout，只删除对应的两个 PoC 文件；若 `idc`、`keylayout` 和 `devices` 目录是本次新建且已空，再依次 `rmdir /data/system/devices/idc /data/system/devices/keylayout /data/system/devices`。若使用了镜像/overlay/临时挂载，则恢复原状。不要删除整个 `/dev/input`，不要回滚或重启现有 `wx-touchd.py`；本次实测清理无需重启 InputReader/容器。现有 InputDaemon 通路未被本 PoC 修改，可继续作为生产回退。

## 文本通路（当前生产 inputd 快速通路；历史回退为 v4 helper / g98-textclient）

uinput 只能产生输入事件，不能输入任意 Unicode。`InputBridge(..., clipboard=callback)` 使用独立适配器：callback 接收 Unicode 文本，必须明确返回 `True` 才视为成功。2026-12-18 23:11 起生产启用 `InputdClipboard`：root inputd 设置系统剪贴板并注入 `KEYCODE_PASTE`，不再切换输入法；见本节末尾“逐字流畅输入”。下面的 v4 helper 与常驻 `g98-textclient serve` 是历史/回退通路：v4 中 P/C 通过受控 IME 的 `InputConnection.commitText`，不设置系统剪贴板或注入 `KEYCODE_PASTE`。下面保留 v1–v3 的历史剪贴板兼容层记录；当前 v4 接口/权限/部署以及 2026-12-18 的每实例常驻 `serve` 见本节末尾对应小节。

历史 v1–v3（当前已由 v4 取代）：

- 源码在 `cloudphone/build/texthelper/`，构建入口是 `cloudphone/build/build_text_helper.ps1`；产物 `cloudphone/artifacts/g98-texthelper.apk` 和测试 keystore 均被 `.gitignore` 忽略，不提交。脚本复用本机 `rtwork` 下的 JDK/SDK 路径，当前只是 PoC 构建脚本，不是通用打包流水线。
- 构建：`pwsh -NoProfile -ExecutionPolicy Bypass -File cloudphone/build/build_text_helper.ps1`（在仓库父目录执行也可，脚本按自身位置解析路径）。
- 在验证实例安装：优先使用 `uinput_provision.py up --helper-apk ...`；它只安装缺失的 helper（要求 versionCode≥3），并为每个实例生成新的 256 位令牌：宿主 `<state-dir>/wxN.token` 与容器 `/data/user/0/com.g98.texthelper/files/uinput_auth.token` 均为 0600，容器文件属主为 helper uid，manifest 仅记录 SHA-256。启动桥时显式加 `--clipboard-helper --clipboard-token-file <state-dir>/wxN.token`；不加 `--clipboard-helper` 时默认行为不变，P/C 仍返回 `CLIPBOARD_UNAVAILABLE`。独立验证命令形如：

  ```sh
  python3 uinput_bridge.py 1 --stdio --width 1080 --height 2400 \
    --clipboard-helper --clipboard-token-file /path/to/wx1.token
  ```

- `TextHelperClipboard` 仅通过 `docker exec wxN am broadcast` 调用显式组件 `com.g98.texthelper/.ClipboardReceiver`；文本用严格 Base64 传输，解码后必须是 UTF-8 且不超过 32 KiB。超限文本在宿主侧直接返回失败，不启动 docker；helper 也做同样的长度与编码校验。host 超时为 20 秒，只有退出码 0 且标准输出含精确的 `Broadcast completed: result=-1, data="OK:<UTF-8 字节数>"` 才返回成功。失败、超时、缺少确认或返回码不符都会变成 `CLIPBOARD_FAILED`，P 不会继续发送 279。每次 `up` 都生成新令牌；缺少或格式错误的 `--clipboard-token-file` 会让桥拒绝启动，令牌文件读取失败/格式非法会在执行 `am` 前失败。helper 收到缺失或错误令牌时返回 `ERR:Unauthorized` 且不改剪贴板，桥侧表现为 `CLIPBOARD_FAILED`。helper v3 还会在系统投递阶段要求调用方具备 `com.g98.texthelper.permission.SET_CLIPBOARD`（protectionLevel=signature），并由 root/特权调用方或同签名应用满足该权限；令牌校验仍然保留。文本与令牌都不写入日志。
- helper APK 只使用公开 SDK（minSdk 26 / targetSdk 33），不是输入法、不改默认 IME。v3 的 `ClipboardReceiver` 仍 `exported=true`，但在 manifest 声明 signature 级权限 `com.g98.texthelper.permission.SET_CLIPBOARD` 并通过 `android:permission` 约束 receiver；调用方须为同签名应用或 Android 授权的特权/root UID，且仍须通过 app 私有文件中的每实例令牌常量时间比较后才写入剪贴板；无/错令牌返回 `ERR:Unauthorized`。v2 升级到 v3 同签名就地安装，不轮换每实例令牌。这增加了调用方签名身份门槛，但仍不是受控 IME 或受鉴权窄 Binder/服务：APK 使用测试 keystore 签名、receiver 仍 exported、令牌经 `am` 命令行参数传递，root/系统特权调用者按 Android 权限模型不受 signature 权限约束，同签名应用若同时取得令牌也可调用。正式方案仍须改为受控 IME 或受鉴权的窄 Binder/服务，并重新验证 Android 版本差异、目标包名、焦点切换和后台剪贴板限制；不得把这个 APK 当作生产级鉴权组件。
- 2026-12-16 wx1（Android 13）端到端证据（helper v1，尚无令牌；当前 v2 需令牌，不能复现无令牌命令）：安装 helper 后，以 `--stdio --clipboard-helper` 启动桥；重启 Settings 后 `T 540 635` 打开搜索框，`P` 发送 `G98 中文粘贴 ✅ 第一段`，截图显示输入框与剪贴板浮层均为该完整文本；再 `P` 发送 `｜第二段 🚀`，截图中搜索框为第一段后追加第二段（输入框因宽度滚动，浮层显示第二段）。随后 `pm uninstall com.g98.texthelper`，再发 `P 5LiN5bqU57KY6LS0`（“不应粘贴”）返回 `CLIPBOARD_FAILED`，截图仍是第二段后的文本，证明失败路径没有发送粘贴键。uinput 键盘被系统视为硬件键盘，这次没有绘制软键盘，但 `mInputShown=true`；可见文本和浮层由 Android 实际消费产生。
- 2026-12-16 wx-touchd 集成路径端到端证据（helper v1，尚无令牌）：前台启动 `python3 -B wx-touchd.py 1 --backend uinput --uinput-script .../uinput_bridge.py --clipboard-helper --socket /run/g98/wx-touch-1-poc.sock`；用 `wx-touch.py --socket ... 1 raw "T 540 635"` 打开设置搜索，再用 `wx-touch.py ... 1 paste "G98 服务集成 ✅ 第一段"`、`paste "｜第二段 🚀"`，两次均 rc=0、JSON `ok:true`，截图确认输入框先显示第一段，再滚动显示第一段后追加第二段，剪贴板浮层也同步更新。卸载 helper 后 `wx-touch.py ... 1 paste "不应粘贴"` 返回 rc=1 和 JSON `{"ok":false,"code":"CLIPBOARD_FAILED",...}`，截图文本未追加。`wx-touchd.py` 将 uinput 子进程的实际回执传回控制客户端（失败、超时或子进程退出均不再是异步写入成功）；`wx-touch.py` 的 `paste`/`clip` 走 JSON 协议，raw `P/C` 仍可用。`tests/test_wx_touchd_uinput.py` 12 项离线测试通过。
- 该历史 PoC 不验证软键盘候选/组合输入。默认 `inputd` 通路未被改变，也没有切换 `g98-wx-touchd@N.service` 或任何生产运行配置；以上是 helper v1/v2 时期的前台隔离验证记录。v3（signature 权限 + 每实例令牌）是历史状态；当前 v4 已改为受控 IME + 窄 Binder（见下）。跨 Android 版本与真实微信输入尚未验证。

### console3 按实例 uinput 适配（隔离 wx6 验证；2026-12-17 04:24–09:16 已部署 wx1–wx5 生产）

- `host/console3.board.py` 新增 opt-in 分支：默认 `G98_TOUCH_BACKEND=inputd` 完全走原逻辑；只有显式设为 `uinput` 时，`input_ready`/`touch_send` 才通过 `host/touch_backend.py` 的 `UinputTouchClient` 访问 `/run/g98/wx-touch-<N>.sock`。该分支不会拉起或结束容器内 `inputd`，`input_prewarm`/`drop_daemon` 对 uinput 模式为 no-op，服务生命周期仍由独立 systemd 单元负责。
- `G98_TOUCH_BACKEND_BY_INSTANCE` 可写 `wx1=uinput,wx2=inputd`（逗号分隔，`wxN=inputd|uinput`）。每实例覆盖优先于全局值；未列出的实例仍用 `G98_TOUCH_BACKEND`，默认 `inputd`。因此可以只把单个 wxN 切到 uinput，也可在全局 uinput 时把某个 wxN 单独切回 inputd。解析在 `touch_backend.parse_instance_backend_map()`，非法实例/后端/重复项会让 console3 启动失败；该环境变量只在 console3 启动时读取，修改后需重启 console3。
- 同时设置 `G98_TOUCH_CLIPBOARD_HELPER=1`（必须与 wx-touchd 的 `--clipboard-helper` 一致）时，`type_text` 的 ASCII 与 Unicode 文本都通过 helper v4 的受控 IME `commitText` 通路（协议仍叫 paste）；helper 失败会返回错误，不回退到 `input text`。未开启 helper 标志时，ASCII 仍走原有 `input text`，不能视为完整受控文本通路。
- 仍需把 `touch_backend.py` 放到 `/root/`，并由下面的 `uinput_systemd.py` 为单个实例安装 drop-in 后显式重启对应 touchd 单元；helper v4 的受控 IME + 窄 Binder 文本通路已于 2026-12-17 在隔离 wx6 与 wx1–wx5 生产验证，真实登录微信、跨 Android 版本/缩放尚未验证。`tests/test_touch_backend.py` 10 项离线测试通过；该适配已于 04:24 部署到 wx1、04:51 部署到 wx2、09:12–09:16 依次部署到 wx3–wx5 生产。2026-12-17 03:13–03:20 已在隔离 wx6 用生产快照打 uinput-only 补丁的候选 `console3.py` 与候选 `wx-touchd.py` 联动实跑（`G98_TOUCH_BACKEND=inputd`、`G98_TOUCH_BACKEND_BY_INSTANCE=wx6=uinput`、`G98_TOUCH_CLIPBOARD_HELPER=1`）：`touch_send` 的 T/K 经 uinput 完成 Settings 子页进入/返回，`type_text` 经 helper 把 `G98 console3 uinput ✅` 粘贴到 `SearchAutoComplete`，`mInputShown=true`，容器内无 `inputd` 进程；清理后生产未变。容器重启生命周期也已在隔离 wx6 验证（见下节）；以上为 04:24 前隔离状态；wx1 生产切换/回滚已于 04:24 完成，wx2 增量切换已于 04:51 完成、wx3–wx5 的增量切换已于 09:12–09:16 完成（见“生产灰度切换”）。

### 容器侧资源配置工具（已做真机隔离验证，已用于 wx1–wx5 生产）

`host/uinput-bridge/uinput_provision.py` 管理单个 wxN 容器中由本次 uinput 方案创建的节点、IDC/keylayout 与可选 helper。它只接线已经存在的宿主虚拟设备，**不启动、停止或重启 bridge、inputd、console3 或任何 systemd 单元**。

- 前置：宿主 bridge 已以匹配的 `--device-suffix` 创建两台虚拟设备；工具从 `/sys/class/input` 按设备名精确发现它们，并核对容器 `sys.boot_completed=1`。
- `up` 把容器 ID 与本次创建的资源写入 `state-dir/wxN.json`（默认 `/var/lib/g98/uinput-provision`）。首次运行若发现目标节点或配置已存在会拒绝覆盖；manifest 存在时才允许替换自己拥有的节点/配置。任何一步失败会回滚本次拥有的节点、配置、新装 helper 与 manifest。
- `up` 会把本次新建的父目录 `/data/system/devices` 也记入 manifest；回滚/`down` 只 `rmdir` 这些由本工具新建的空目录，不删除既有目录或其他文件。
- 传 `--helper-apk` 且 `com.g98.texthelper` 尚未安装时安装 helper；已有受管安装的旧 helper（versionCode≥3，非 preexisting）会同签名升级；每次托管 `up` 会重新生成每实例令牌并覆盖旧宿主/容器副本，不保留旧 token。不受管的已有 helper 记为 preexisting、不升级不卸载。v4 还需 `--client-dex <g98-textclient.dex>`（默认 agent 要求，由 provision 分发到 `/data/local/tmp/g98-textclient.dex` 并写 manifest），由 `_ensure_ime` 记录原默认 IME、启用并切到 `com.g98.texthelper/.G98InputMethodService`。`down` 在 manifest 存在且容器 ID 匹配时先恢复原默认 IME（不恢复其它禁用列表）、再删除 manifest 列出的资源；不删除原有 preexisting helper、不清应用数据、不删除整个 `/dev/input`。若原容器已不存在或同名容器的 ID 已变化，`down` 只删除陈旧 manifest（返回 `stale_manifest: true`），不会向新容器执行任何命令；这用于覆盖 systemd 停止顺序中容器先被移除的竞态。
- 示例（以下 `/tmp` state-dir 仅用于隔离验证；生产默认 state-dir 需 root 权限）：

  ```sh
  python3 uinput_provision.py up 1 --device-suffix=-poc \
    --helper-apk /path/to/g98-texthelper.apk --wait 20 \
    --state-dir /tmp/g98-prov-state
  python3 uinput_provision.py status 1 --device-suffix=-poc \
    --state-dir /tmp/g98-prov-state
  python3 uinput_provision.py down 1 --state-dir /tmp/g98-prov-state
  ```

- 生产设备名需 bridge/`wx-touchd.py` 与 provision 同时使用空后缀；手工传参用等号形式 `--device-suffix=`（以及 `wx-touchd.py --uinput-device-suffix=`）。更改 manifest 的 suffix 前先 `down`。`tests/test_uinput_provision.py` 用 fake docker runner 与临时 sysfs 验证离线逻辑（含 v4 令牌、受管升级、客户端 DEX 与 IME 生命周期）。
- 2026-12-16 在宿主真实 docker 上对 wx1–wx5 执行只读 `status` 均通过；在 wx1 无宿主虚拟设备时验证 `up --wait 0` 超时回滚无残留。随后启动真实宿主 bridge 与 wx-touchd（`--backend uinput --clipboard-helper`），执行完整 `up`：自动 `mknod` 两台设备、写入两份生成配置、安装 helper 并写 manifest，`status` 全部为真；`dumpsys input` 确认 `g98-wx1-touch-poc`/`g98-wx1-keyboard-poc` 已注册且分别加载 `/data/system/devices/idc/Vendor_6770_Product_7574.idc` 与 `/data/system/devices/keylayout/Vendor_6770_Product_756b.kl`。`down` 后 manifest、helper、节点、两份配置与新建的 `/data/system/devices` 均无残留，默认 IME 仍为 LatinIME；停止 bridge/touchd 后宿主无 `g98-*` 设备、无相关进程，wx1 容器仍运行。
- 本轮验证发现并修复了 `-poc` 这类以 `-` 开头的后缀传给 argparse 时的解析错误：`wx-touchd.py` 改为向 bridge 传 `--device-suffix=<value>`，手工命令也使用等号形式。实际 wx-touchd 冒烟确认默认后缀可启动并创建 `g98-wx1-touch-poc`/`g98-wx1-keyboard-poc`，SIGTERM 后设备清理干净。以上是 2026-12-16 隔离验证当时的状态，**当时生产配置未改**；独立模板的 systemd 生命周期验证见下节。2026-12-17 04:24–09:16 后该工具已用于 wx1–wx5 生产。

### 每实例 systemd drop-in 管理器（独立模板/容器重启已验证，已安装 wx1–wx5 生产）

`host/uinput-bridge/uinput_systemd.py` 只管理单个实例的托管 drop-in 文件和所有权标记，不修改模板 unit，不重启服务，也不自动切换任何 wx 实例。

```sh
# 只渲染，不写文件
python3 uinput_systemd.py render 1
# 在文件已暂存到 /srv/redroid 后安装；默认会 systemctl daemon-reload
python3 uinput_systemd.py install 1
# 查看/移除本工具拥有的 drop-in
python3 uinput_systemd.py status 1
python3 uinput_systemd.py uninstall 1

# 隔离模板示例（不触碰生产 unit）
python3 uinput_systemd.py install 1 \
  --unit-template 'g98-uinput-poc@%i.service' \
  --install-dir /srv/g98-uinput-poc \
  --state-dir /var/lib/g98/uinput-systemd-poc \
  --device-suffix=-poc \
  --socket /run/g98/wx-touch-1-poc.sock \
  --tcp-port 18191 --wait 30
```

- 渲染结果默认针对 `g98-wx-touchd@1.service`：用 `ExecStart=` 清空原启动行后改为显式 `--uinput-script <install-dir>/uinput_bridge.py --backend uinput --clipboard-helper --uinput-device-suffix=`，并加入 `ExecStartPost=... uinput_provision.py up %i --device-suffix= ... --wait 30 --client-dex <install-dir>/g98-textclient.dex` 与 `ExecStopPost=... uinput_provision.py down %i ...`；`TimeoutStartSec=180`、`TimeoutStopSec=120`。默认使用生产设备名（空后缀）；隔离验证需显式 `--device-suffix=-poc`（以 `=` 传递）。`--unit-template` 必须是合法的 `name@%i.service` 模板，`--socket` 可覆盖，`--tcp-port` 缺省为 `18100 + N`（避免实例号 ≥10 时拼出非法端口）。显式 `--uinput-script` 很重要：当 `--install-dir` 不是 `/srv/redroid` 时，否则 `wx-touchd.py` 仍会寻找默认路径而启动失败。drop-in 还会写入 `[Unit]` 的 `After=<容器单元>` 与 `PartOf=<容器单元>`，默认容器模板为 `g98-wx@%i.service`，隔离测试用 `--container-unit-template` 覆盖。必须保证容器先启动、touchd 先停止，否则容器重启时旧的 `/data/system/devices` 配置和 helper 会变成无 manifest 的残留，导致下一次 `up` 拒绝覆盖。
- 就绪握手：drop-in 为 `wx-touchd` 与 provision 的 `up`/`down` 传入同一个 `--ready-file`（默认 `/run/g98/wx-touch-N.ready`；指定 `--socket` 时默认 `<socket>.ready`）。`provision up` 只在节点、配置与 helper 全部完成后写带实例所有权的 marker；`wx-touchd` 在 marker 有效前不会绑定控制 socket，超时或 bridge 退出会停止服务；`down` 只删除自己拥有的 marker。未传 `--ready-file` 时保持原有前台行为。离线测试通过；2026-12-17 已在 wx1 独立 systemd 模板上验证真实就绪握手，见下节。
- `install` 会先确认 install-dir 下 `wx-touchd.py`、`uinput_bridge.py`、`uinput_provision.py`、helper APK 与 `g98-textclient.dex` 都已存在。drop-in 写入 `<unit>.d/10-g98-uinput.conf`，同目录 `.g98-managed` 记录内容 SHA-256；拒绝覆盖未托管文件或已被手工修改的托管文件，只有 `--replace` 且标记校验通过才更新。`uninstall` 只删除标记匹配的本工具文件，目录中其它 drop-in 保留。
- 本工具**不重启服务**。真正启用前需人工确认渲染内容并执行 `systemctl daemon-reload`（`install` 默认已执行）和 `systemctl restart g98-wx-touchd@1.service`。回滚时先在 drop-in 仍在位时 `systemctl stop g98-wx-touchd@1.service`，让 `ExecStopPost` 执行 `uinput_provision.py down` 并清理节点/配置/helper；确认清理完成（v4 的 `down` 会先恢复默认 IME，再卸载受管 helper 并清理客户端 DEX、节点、配置与 token）后再 `uinput_systemd.py uninstall 1`（默认会 reload），最后启动 touchd，让它回到模板的 inputd 路径。不要先卸载 drop-in 再重启，否则 systemd 已看不到 `ExecStopPost`，容器里可能遗留本次 uinput 资源。若旧版 drop-in 已存在，使用 `install --replace` 重新渲染以加入 `[Unit]` 排序；不要只改模板的 `After` 而漏掉 drop-in 的 `PartOf`。不要只安装 drop-in 就认为已经切换。`tests/test_uinput_systemd.py` 12 项离线测试通过（含 `--clipboard-token-file` 透传）；wx1 独立模板以及 wx1–wx5 生产的启动、文本输入和停止回滚证据见下节。

### 生产接入只读预检（切换前只读记录；wx1–wx5 已于 04:24–09:16 依次切换）

`host/uinput-bridge/uinput_rollout.py preflight 1` 只读取主机与容器状态并输出 JSON，**不安装、不重启、不写 drop-in、不修改容器**。退出码 0 表示没有阻塞项，1 表示仍有阻塞项；`ready` 只代表前置条件通过，不代表已经切换。检查内容包括：`/srv/redroid` 下的 `wx-touchd.py`、`uinput_bridge.py`、`uinput_provision.py`、`uinput_systemd.py` 与 helper APK；`/root/touch_backend.py` 和生产 console3 是否带 `G98_TOUCH_BACKEND`/`G98_TOUCH_CLIPBOARD_HELPER` 开关；systemd 目标 touchd、dashboard 状态与 dashboard 的 uinput 环境变量；托管/未托管/已修改 drop-in；`/dev/uinput`、已有 G98 设备、provision manifest；wxN 是否运行/启动完成，以及是否已有 helper 或目标容器路径。未托管/被修改的 drop-in、缺失文件和缺失 console3 适配都会阻塞。

2026-12-17 对 wx1 的真机只读结果为 `ready=false`：生产 `/srv/redroid` 目前只有 `wx-touchd.py`，缺少 `uinput_bridge.py`、`uinput_provision.py`、`uinput_systemd.py` 和 `g98-texthelper.apk`；`/root/touch_backend.py` 缺失；`/root/console3.py` 是旧版本（8532 行），两个 uinput 开关都没有。非阻塞事实：`g98-dashboard.service` active，生产 `g98-wx-touchd@1.service` 仍为 inactive，wx1 运行且已启动完成，容器无 helper、无目标配置路径，宿主 `/dev/uinput` 存在且无已有 G98 虚拟设备；仅 `dashboard_env_not_configured` 警告。另需注意：仓库 `host/console3.board.py` 与生产 `/root/console3.py` 的差异除 uinput 适配外还包含无关的 HWSIM/wifi 改动，切换前应制作/审核 uinput-only 补丁，不能直接整文件覆盖。本次证据保存为 `docs/evidence/uinput-production-preflight-2026-12-17.json`。以上为切换前只读结果；wx1–wx5 已分别于 04:24、04:51 及 09:12–09:16 完成生产切换。受控 IME/受鉴权窄 Binder 文本组件（helper v4）已于 2026-12-17 在隔离 wx6 与 wx1–wx5 生产验证（见下节）；容器重启生命周期已在隔离 wx6 验证，本工具不能替代这些验证。

### 生产基线只读快照（2026-12-17 已在 wx1–wx5 实跑）

`uinput_rollout.py snapshot` 只读取审核过的生产文件，把它们复制到一个**新的**输出目录，并在其中写入 `manifest.json`；不修改源文件、systemd、服务或容器。默认必选源是 `/root/console3.py`、`/srv/redroid/wx-touchd.py`、`/etc/systemd/system/g98-dashboard.service` 与 `/etc/systemd/system/g98-wx-touchd@.service`；可选 `/root/touch_backend.py` 若不存在会记入 `missing_optional`。`--expect LABEL=SHA256` 可对任意源强制校验基线哈希；缺失必选文件、符号链接、非普通文件、哈希不匹配或目标目录已存在时都会拒绝，且不会留下半成品目录。快照先在目标同级的临时目录中组装，成功后再原子改名。

```sh
python3 host/uinput-bridge/uinput_rollout.py snapshot \
  --output-dir /var/backups/g98-uinput-rollout-wx1-2026-12-17 \
  --expect console3=<production console3 sha256> \
  --expect wx_touchd=<production wx-touchd sha256>
```

2026-12-17 02:38 +08:00 已对 wx1 宿主实跑：四个必选源均以预期哈希通过，快照写入 `/var/backups/g98-uinput-rollout-wx1-2026-12-17`（目录 mode 0700），其中 `manifest.json` 记录四个文件的源路径、备份路径、SHA-256、字节数、权限位与属主；独立复核副本哈希与源一致、`source_files_modified=false`、`missing_optional=["touch_backend"]`。清单 SHA-256 为 `bb988638f27c0f104772bc7a4ae390fb905de1dcb9f524e436130c1cc769fdd0`，仓库证据见 `docs/evidence/uinput-production-snapshot-2026-12-17.txt` 与同名 `.json`。这份快照只覆盖上述四个基线文件，不包含现有 dashboard drop-in 或容器数据，也不是自动回滚工具；以上为当时状态，04:24 后 wx1 生产已切换，见“生产灰度切换”。

2026-12-17 04:46 +08:00 在 wx2 增量切换前又对宿主创建 `/var/backups/g98-uinput-rollout-wx2-2026-12-17`（目录 0700）：此时 `touch_backend.py` 已存在，因此五个源文件全部纳入快照，`missing_optional=[]`、`source_files_modified=false`；`console3`/`wx_touchd` 哈希分别为 `46660fcc...`/`a05feac1...`，与 wx1 切换后的生产一致。证据见 `docs/evidence/uinput-production-wx2-snapshot-2026-12-17.json`（SHA-256 `b7a22dc1f94c79a0e369bf57b7aa689f98bc430567f807db01ae89c4d6c22da9`）。

### 生产接入候选包与 uinput-only 补丁（2026-12-17 只读预检通过；04:24 应用于 wx1，04:51 沿用至 wx2）

- **历史（04:xx 旧 uinput-only 版）**：已从生产 `/root/console3.py` 的原始快照（8532 行，SHA-256 `82012b3408cec2524e1ef587640b1967379d2381da7f827582540c4ea9fa4858`）生成 `console3-uinput-only.patch`。补丁只包含 8 个触摸/文本相关 hunk，明确排除仓库相对生产多出的 3 个 HWSIM/wifi hunk（网络恢复验收调用、HWSIM 状态函数、重置门禁）。在隔离副本上 `git apply` 干净应用，得到 8598 行候选文件（SHA-256 `46660fcc192e3f74d35230fc3f02ca5141ee91ee057025dba6a34791d420af27`），`python3 -m py_compile` 通过。基线、补丁、结果与仓库参考哈希记录在 `console3-uinput-only.manifest.json`。

- **13:13 起（当前）**：`console3-uinput-only.patch` 已重新生成并替换为从原始生产基线 `82012b34…` 到旋转适配候选 `213be0ee1d2436bfe28e414c80f982924924d49e6acd44389e9d9dd03b3731cb` 的合并补丁（13 hunk、279 行、13489 字节、SHA-256 `2d2154b7…`）；在干净的非 git 临时目录对由旧候选逆补丁恢复的 `82012b34…` 基线执行 `git apply --check` 与 `git apply`，得到的哈希/字节数/行数与部署候选一致，`py_compile` 通过。`console3-uinput-only.manifest.json` 同步更新为 schema 2、`applied_to_production=true`、`applied_at=2026-12-17T13:13:48+08:00`、实例 wx1–wx5，并记录 rollout 证据；`tests/test_uinput_console3_patch.py` 同步校验 13 hunk、旋转适配符号与部署记录。
- 同日从生产 `/srv/redroid/wx-touchd.py` 当前快照（335 行，SHA-256 `8684f75d19fee820a8e5483ec8a03fa6375762f5d7e2e6f964c3df85bdb218aa`）生成 `wx-touchd-uinput-only.patch`：仅取 uinput 相关 12 个 hunk，并保留生产默认 inputd 启动命令 `app_process /data/local/tmp inputd.InputDaemon`；仓库版本在 `866332c` 中还把默认启动改为优先 `/system/bin/mtk-console`，wx1 两个可执行文件都存在，因此该无关变更被明确排除。隔离副本 `git apply` 干净应用得到 521 行候选（SHA-256 `a05feac1b527ef5db4d47ad8d5bbc2765b17ee4e483e317173b72b0d2f02c39e`），`py_compile` 通过；helper v2 改造后已重新生成该补丁并更新 `wx-touchd-uinput-only.manifest.json` 中的仓库参考哈希，`tests/test_uinput_wx_touchd_patch.py` 3 项完整性测试通过。
- 在宿主 **`/tmp/g98-uinput-candidate`**（不是生产路径）曾暂存 helper v1 初版候选包（当时 wx-touchd 哈希 `f44c38a335079263d30dae9b07dfa48b6753c3b8824bf8ba650817a4bee77ca9`）：打过 `wx-touchd-uinput-only` 补丁的 `wx-touchd.py`、`uinput_bridge.py`、`uinput_provision.py`、`uinput_systemd.py`、`uinput_rollout.py`、`g98-texthelper.apk`、`touch_backend.py` 与打过 `console3-uinput-only` 补丁的 `console3.py`。使用预检的 `--install-dir/--helper-apk/--console3/--touch-backend` 指向该临时目录后，对 wx1 真机实跑得到 **`ready=true`、0 个 blocker**，唯一警告仍为 `dashboard_env_not_configured`；确认候选包文件齐全、console3 两个开关存在、生产 touchd 仍 inactive、wx1 已启动完成、容器无 helper/目标路径、宿主 `/dev/uinput` 可用且无残留 G98 设备。证据见 `docs/evidence/uinput-candidate-preflight-2026-12-17.json`；加入 wx-touchd 候选补丁后复跑结果与已保存证据一致。
- 该 `ready=true` 只针对临时候选包，**没有把任何文件写入 `/srv/redroid`、`/root/console3.py`、`/root/touch_backend.py` 或 systemd**，也没有安装 helper、修改 dashboard 环境、重启 wx1 或切换生产 touchd。临时候选目录在采集证据后删除。实际生产切换前仍需：审核并备份当前生产文件（四个基线文件已在 2026-12-17 02:38 快照到 `/var/backups/g98-uinput-rollout-wx1-2026-12-17`）、原子替换 `wx-touchd.py` 与 console3（保留可回滚副本）、把其余文件与 helper 放入约定路径、更新 dashboard 环境、按 README 顺序执行 drop-in/systemd 切换与回滚演练；当时生产级鉴权文本组件待完善（helper v2 历史状态；现为 helper v3 签名权限+每实例令牌，见下），容器重启生命周期已在隔离 wx6 验证（见下节）。以上为 04:24 前的历史状态；wx1 生产已于 04:24 完成切换，wx2 于 04:51 完成增量切换，见下节。

### 生产切换只读计划（2026-12-17 04:05 对 wx1 实跑；04:24 执行，04:51 对 wx2 增量执行）

`uinput_rollout.py plan N --snapshot-dir <已审核快照> --candidate-dir <候选包>` 只读取并校验快照 manifest、备份哈希与当前生产源文件，确认候选文件齐全且预检通过，然后输出包含 **7 个切换步骤与 6 个回滚步骤** 的 JSON；它**不执行任何步骤、不写生产文件、不重启服务**。计划要求快照源仍与当前生产一致、快照备份哈希未变、候选文件齐全、候选文件与已存在的托管支持文件哈希一致时复用、dashboard 环境已由本工具托管时合并实例映射而不是覆盖；未托管/被修改的 dashboard drop-in、冲突的未备份支持文件或已有目标实例仍会阻塞。当前计划内的回滚顺序是先停止 touchd（此时 drop-in 仍在位，让 `ExecStopPost` 清理资源）、禁用并卸载托管 drop-in、从快照恢复 console3 与 wx-touchd、移除 dashboard 环境 drop-in 并重载/重启 dashboard，最后移除本次新增的支持文件。wx1 04:05 的历史计划曾把 `restore_dashboard` 放在 `restore_snapshot_runtime_files` 之前；wx2 的增量计划改为先恢复运行文件再重启 dashboard，避免 dashboard 重启后仍加载候选 console3。

2026-12-17 04:05 +08:00 在 wx1 宿主以 `/var/backups/g98-uinput-rollout-wx1-2026-12-17` 和 `/tmp/g98-uinput-plan` 候选包实跑 `plan 1`，退出码 0，得到 **`ready=true`、0 个 blocker**，唯一警告为 `dashboard_env_not_configured`，并明确记录 `production_changes_made=false`、`requires_manual_approval=true`。计划列出的 7 个切换步骤是：`install_support_files`、`replace_runtime_files`、`write_dashboard_environment`、`install_touchd_dropin`、`enable_and_start_touchd`、`restart_dashboard`、`verify`；6 个回滚步骤是：`stop_touchd_while_dropin_present`、`disable_touchd`、`uninstall_touchd_dropin`、`restore_dashboard`、`restore_snapshot_runtime_files`、`remove_added_support_files`。运行后只读复核确认生产哈希未变（console3 `82012b34...`、wx-touchd `8684f75d...`）、dashboard active、生产 touchd 仍 inactive/disabled、wx1–wx5 仍运行、生产支持路径与 helper 均不存在；临时候选目录已删除。证据：`docs/evidence/uinput-switch-plan-2026-12-17.json`（SHA-256 `b501bf22...`）与 `docs/evidence/uinput-switch-plan-verify-2026-12-17.txt`。`ready=true` 只表示快照、候选包与回滚排序自洽，不代表已经切换或演练完成；以上为 04:24 前的只读计划状态，04:24 已按审核计划完成 wx1 切换，并在首次失败时实际执行回滚，见下节。

2026-12-17 04:51 切换前，对 wx2 以 `/var/backups/g98-uinput-rollout-wx2-2026-12-17`、候选包 `/tmp/g98-uinput-wx2-candidate` 和工具副本 `/tmp/g98-uinput-wx2-tools/uinput_rollout.py` 实跑 `plan 2`：`ready=true`、0 个 blocker，唯一警告为 `dashboard_already_configured`；计划保留既有 `wx1=uinput` 并合并为 `wx1=uinput,wx2=uinput`，`reused_support` 列出六个哈希一致的共享文件（`uinput_bridge`、`uinput_provision`、`uinput_systemd`、`uinput_rollout`、`helper_apk`、`touch_backend`），因此 `install_support_files` 无命令、回滚的 `remove_added_support_files` 为空；只新增 `/etc/systemd/system/g98-dashboard.service.d/uinput-wx2.conf`、wx2 的 touchd drop-in 与 wx2 实例资源。新计划的 6 个回滚步骤为 `stop_touchd_while_dropin_present`、`disable_touchd`、`uninstall_touchd_dropin`、`restore_snapshot_runtime_files`、`restore_dashboard`、`remove_added_support_files`，不会移除 wx1 的配置/资源，也不会删除共享支持文件。证据：`docs/evidence/uinput-production-wx2-preflight-2026-12-17.json`、`uinput-production-wx2-plan-2026-12-17.json`（SHA-256 `d2d01786850e0440077e95d2b9adc6d593ea0f8b393a9de3b1c2943ae55ba9a3`）。

### 生产灰度切换（2026-12-17 04:24 wx1；04:51 wx2；09:12–09:16 wx3–wx5 依次增量切换，均已执行并验证）

- 使用已审核快照 `/var/backups/g98-uinput-rollout-wx1-2026-12-17` 与 `/tmp/g98-uinput-plan` 候选包（helper v2 APK SHA-256 `f41b1bad...`、console3 `46660fcc...`、wx-touchd `a05feac1...`、uinput 支持文件与 `touch_backend.py`），通过另行审核的本地执行脚本应用 `uinput_rollout.py plan 1`；该模块自身仍只读。**只切换 wx1**：dashboard 仅新增 `G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput` 与 `G98_TOUCH_CLIPBOARD_HELPER=1`，全局默认仍 `inputd`，wx2–wx5 未切换。
- 首次 04:21 尝试在 `systemctl enable/restart g98-wx-touchd@1` 阶段失败（rc=1），执行器自动回滚于 04:21:35 完成：dashboard active、touchd inactive/disabled、console3/wx-touchd 哈希恢复为生产原值（`82012b34...`/`8684f75d...`）、支持文件无残留、wx1–wx5 容器继续运行。结合日志，此前排查时使用 `dumpsys activity | grep -m1` 提前退出管道，触发了 framework watchdog 重启 system_server；生产排查已禁用此类无界/早退诊断管道。
- 04:24:23 重新执行同一审核流程，04:24:31 成功：`g98-wx-touchd@1` active/enabled，dashboard active，容器内 `inputd` 进程为 0，默认 IME 仍 LatinIME；`wx-touchd.py` 为 0755、console3/touch_backend/uinput_* 为 0644，helper APK 已安装；容器 token 0600/uid10080、宿主 token 0600 root，manifest 与快照在位。回滚脚本 `/tmp/g98-uinput-rollback.sh` 曾在首次失败时真实执行成功，并已持久化到 `/root/g98-uinput-rollback-wx1-2026-12-17.sh`（0700，SHA-256 `ed66ba225191b51b419eec45a3fa4d78196f2ac4174f7a2ef3ce6d8a88f34830`）与 `/root/g98-uinput-switch-plan-wx1-2026-12-17.json`（0600，证据 `docs/evidence/uinput-production-switch-persistence-2026-12-17.txt`）；回滚顺序为先停 touchd（drop-in 仍在）→ 禁用/卸载托管 drop-in → 恢复 console3/wx-touchd（保持 0755）→ 移除 dashboard drop-in 并重启 → 清理新增支持文件。
- 切换后经生产 console3/候选 wx-touchd 路径实测：uinput `T 540 860` 打开 Settings `SubSettings`、`K 4` 返回、`K 3` 回桌面；`type_text` 将 `G98 wx1 uinput ✅` 粘贴到 `SearchAutoComplete`（截图确认），容器内无 `inputd`，默认 IME 仍 LatinIME。证据归档：`docs/evidence/uinput-production-switch-state-2026-12-17.json`（令牌哈希已脱敏）、`uinput-production-switch-probe-2026-12-17.json`、`uinput-production-switch-wx1-2026-12-17.png`、`uinput-production-switch-apply-2026-12-17.log`、`uinput-production-switch-first-attempt-failed-2026-12-17.log`。
- （历史）wx1 切换当时的限制（wx2 增量切换见下；现为 helper v3 签名权限+每实例令牌，见下文）：仅 wx1 生产灰度；wx2–wx5、多实例并发、微信业务回归与 FBE 仍未验证；helper v2 是公开 SDK PoC（receiver `exported`、令牌经 `am` 命令行、测试签名），不是生产级鉴权组件；`uinput_rollout.py` 自身仍不执行切换，真实切换脚本与计划需按生产审批流程另行保留/执行。
- 2026-12-17 04:51:38–04:51:46 +08:00：执行审核过的 wx2 增量计划，`replace_runtime_files` 沿用相同候选哈希（console3 `46660fcc...`、wx-touchd `a05feac1...`），只新增 `uinput-wx2.conf` 与 wx2 的 `g98-wx-touchd@2` 托管 drop-in；dashboard 映射合并为 `wx1=uinput,wx2=uinput`，全局默认仍 `inputd`。随后 `g98-wx-touchd@2` active/enabled、`NRestarts=0`，dashboard 与 `g98-wx@1/2` active；wx1 与 wx2 均无 `inputd` 进程，默认 IME 仍 LatinIME，wx1/wx2 token 均 0600 且互不相同，manifest/快照/回滚脚本在位。wx1 在 wx2 切换后复测仍可粘贴 `G98 wx1 uinput ✅`，wx2 可粘贴 `G98 wx2 uinput ✅` 到 Settings `SearchAutoComplete`（`mInputShown=true`），两张截图均已归档；wx3–wx5 当时保持 inputd（后于 09:12–09:16 切换，见下）。证据：`docs/evidence/uinput-production-wx2-switch-apply-2026-12-17.log`、`uinput-production-wx2-probe-2026-12-17.json`、`uinput-production-wx2-2026-12-17.png`（SHA-256 `0a491879...`）、`uinput-production-wx1-recheck-2026-12-17.json`、`uinput-production-wx1-after-wx2-2026-12-17.png`（SHA-256 `b992631f...`）、`uinput-production-wx2-state-2026-12-17.json`（令牌哈希已脱敏）。宿主持久化文件：`/root/g98-uinput-switch-plan-wx2-2026-12-17.json`（0600）、`/root/g98-uinput-rollback-wx2-2026-12-17.sh`（0700）、`/root/g98-uinput-apply-wx2-2026-12-17.sh`（0700）、`/root/g98-uinput-wx2-switch.log`。
- 2026-12-17 09:12:35–09:12:57 +08:00：wx3 增量切换。先创建 `/var/backups/g98-uinput-rollout-wx3-2026-12-17`；preflight/plan `ready=true`、0 个 blocker、warning=`dashboard_already_configured`，`dashboard_instances=wx1,wx2,wx3`、`reused_support` 6 项。第一次 apply 在 STARTED 前因回滚脚本命名不对 rc=1（无改动），修正文件后 APPLY_OK：`g98-wx-touchd@3` active/enabled，`g98-wx@3` active，`dumpsys input` 有 `g98-wx3-touch`/`g98-wx3-keyboard`，容器内无 `inputd`，默认 IME 仍 LatinIME。生产 console3 type_text 粘贴 `G98 wx3 uinput ✅` 到 `SearchAutoComplete`（`mInputShown=true`，`type_text [true,""]`）。证据：`docs/evidence/uinput-production-wx3-preflight-2026-12-17.json`、`uinput-production-wx3-snapshot-2026-12-17.json`、`uinput-production-wx3-plan-2026-12-17.json`、`uinput-production-wx3-switch-apply-2026-12-17.log`、`uinput-production-wx3-probe-2026-12-17.json`、`uinput-production-wx3-2026-12-17.png`（SHA-256 `d3c236045c3b906125b697fda8bba571fde9091360081e97b951bdcf60733722`）。
- 2026-12-17 09:14:54–09:15:07 +08:00：wx4 增量切换。`/var/backups/g98-uinput-rollout-wx4-2026-12-17`，preflight/plan ready=true、0 blocker，`dashboard_instances` 扩为 wx1–wx4；APPLY_OK，`g98-wx-touchd@4` active/enabled，`g98-wx@4` active，`g98-wx4-touch/keyboard` 已注册、无 inputd、默认 IME LatinIME，粘贴 `G98 wx4 uinput ✅` 成功；证据文件与前例同前缀 `uinput-production-wx4-*`（PNG SHA-256 `044d7afa77b84c8ec70d8294765352b492426b9f951877e89c9c88f71f0c0fa2`）。
- 2026-12-17 09:16:15–09:16:26 +08:00：wx5 增量切换。`/var/backups/g98-uinput-rollout-wx5-2026-12-17`，preflight/plan ready=true、0 blocker，`dashboard_instances` 扩为 wx1–wx5；APPLY_OK，`g98-wx-touchd@5` active/enabled，`g98-wx@5` active，`g98-wx5-touch/keyboard` 已注册、无 inputd、默认 IME LatinIME，粘贴 `G98 wx5 uinput ✅` 成功；证据文件同前缀 `uinput-production-wx5-*`（PNG SHA-256 `4517b1bd60496b32b15922044a8308ea000375ed5d95b937979a2e246be5052f`）。
- 09:17 全量只读复核（`docs/evidence/uinput-production-all5-state-2026-12-17.json`）：g98-dashboard active/enabled，g98-wx-touchd@1–5 与 g98-wx@1–5 全部 active/enabled；dashboard 环境为 `G98_TOUCH_BACKEND=inputd`、`G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput,wx2=uinput,wx3=uinput,wx4=uinput,wx5=uinput`、`G98_TOUCH_CLIPBOARD_HELPER=1`。5 个 token 均存在且互不相同（0600）；5 容器 default IME 均 LatinIME、inputd 进程 0；所有 manifest、快照、dashboard drop-in 与 g98-wx-touchd@N drop-in 在位；支持文件哈希与 wx2 时一致（console3 `46660fcc...`、wx-touchd `a05feac1...`、uinput_rollout `4db74966...`）。汇总见 `docs/evidence/uinput-production-wx3-5-2026-12-17.txt`。

### 非自然旋转坐标适配与 13:13 生产发布（2026-12-17 已部署并验证）

- **根因与修复**：11:35 的隔离实验确认 `touch.orientationAware = 0` 时，ROTATION_90 下 InputReader 的 cooked 坐标与 InputDispatcher 保留的竖屏窗口区域错位。将 IDC 改为 `touch.orientationAware = 1` 后由 InputReader 按显示方向旋转；`console3.board.py` 的 `touch_display_rotation(name, ttl=0.25)` 读取 `dumpsys window displays` 的 `mCurrentRotation=ROTATION_N`（调用带 8 秒超时；仅短缓存，D/T 使用 `ttl=0.0`），`touch_backend.touch_point(width, height, rotation, fx, fy, backend="uinput")` 将当前逻辑画面归一化坐标逆旋转为物理面板 raw 坐标：rot0 `(fx*w, fy*h)`、rot90 `((1-fy)*w, fx*h)`、rot180 `((1-fx)*w, (1-fy)*h)`、rot270 `(fy*w, (1-fx)*h)`，再取整并钳制到 `[0,w-1]`/`[0,h-1]`；`touch_backend` 的 `inputd`/`shell`/`logical` 路径按逻辑坐标返回（rot90/270 时宽高互换），但 `console3` 仅对 `uinput` 路径读取并使用当前旋转，`inputd` 行为不变；`uinput` 回落 shell 时使用逻辑显示坐标。`console3` 的 `/api/touch`、`/api/tap`、`/api/swipe`、长按与前端 WS 输入统一走该映射；WS 回落 `input tap` 使用逻辑坐标，不会把 uinput raw 坐标直接交给 shell。
- **隔离验证**：wx6（Android 13/Redroid，1080×2400）在 ROTATION_0/90/180/270 四个方向经触摸均命中 Settings 搜索输入框并打开 IME；90° 下由 raw `(455,1200)` 对应逻辑屏搜索框命中，截图归档 `docs/evidence/uinput-rotation-e2e-wx6-90-2026-12-17.png`。E2E 日志 `docs/evidence/uinput-rotation-e2e-2026-12-17.txt`，完整隔离过程与清理前证据 `uinput-rotation-isolated-2026-12-17.txt`。随后隔离 wx6、临时 bridge（`--device-suffix=-rotprobe`）与 `/tmp/g98-rot*` 已全部清理。
- **生产部署**：2026-12-17 `13:13:48+08:00` 最终 APPLY_OK（此前直接热重载 IDC 的尝试经验证未生效并自动回滚；最终改为逐台 `docker restart` 让 InputReader 重新加载 IDC 与节点）。最终生产哈希：`/root/console3.py` `213be0ee1d2436bfe28e414c80f982924924d49e6acd44389e9d9dd03b3731cb`、`/root/touch_backend.py` `8e8f8108462c4474f623e189f711fbdf913aad5f29783e6a9a434ea7f7ca6203`、`/srv/redroid/uinput_bridge.py` `ace8b9597ae0274c53e0a0e38414dbc81ca2704dd4a3036b08d3da5c92427c8c`；5 台 IDC 均为 `touch.orientationAware = 1`（SHA-256 `3cf3ca67…`）。旧版备份在 `/var/backups/g98-rotation-2026-12-17`（含 before.json/result.json、旧 console3/touch_backend/bridge 与各实例旧 IDC）。wx-touchd、helper APK、令牌与全局默认 `inputd` 未变；dashboard 仍映射 wx1–wx5=uinput、`G98_TOUCH_CLIPBOARD_HELPER=1`。
- **容器重启节点注意**：`docker restart` 会把宿主所有编号 `/dev/input/eventN` 注入容器，若旧节点尚存或立即 `mknod` 会重复注册，甚至看到其他实例的输入设备。最终流程在重启后先按宿主 sysfs 的 `g98-*` 名称定位并删除容器内对应编号节点（boot 后再清理一次），等 `sys.boot_completed=1`，再按当前 sysfs 的 major:minor 用 `mknod -m 0666` 创建本实例 `event-g98-wxN-touch` 与 `event-g98-wxN-keyboard`，轮询 `dumpsys input` 直到只有本实例这两台命名设备且 touch 的 `OrientationAware=true` 才通过。不要硬编码 event 编号；不要触碰非 g98 设备。本次最终状态：五台均为单个 `Device 6: g98-wxN-touch`、`OrientationAware=true`，设备代次 wx1–wx5 为 106/106/102/106/104，EventHub 设备数 19；容器仅 wx1–wx5，宿主 g98 输入设备仅 `g98-wx1..5-{touch,keyboard}`。
- **生产功能验证**：`docs/evidence/uinput-rotation-prod-verify-2026-12-17.log`。五台自然竖屏经本地 dashboard `/api/touch`（`a=m`、fx=.25、fy=.75）返回 `{ok:true,x:270,y:1800,daemon:true}`；wx5 真实设置 `ROTATION_90` 后经 `/api/touch` 发送逻辑 `(1199,625)` 对应的归一化坐标，返回 `{ok:true,x:455,y:1200,daemon:true}`，顶层为 Settings `SearchActivity` 且 IME `mInputShown=true`，随后恢复原 accel/user_rotation 并 HOME 到 QuickstepLauncher。清理 wx6/临时 bridge 后复核：dashboard 和 `g98-wx-touchd@1–5` active、五台触摸节点与 IDC 仍在、无临时 rotprobe 进程或额外设备；未清任何 `/data`。最终应用日志 `docs/evidence/uinput-rotation-prod-apply-2026-12-17.log`。
- **当前保留限制**：以上仅在 Android 13/Redroid 1080×2400 上验证，覆盖自然竖屏与 ROTATION_90 生产实测、ROTATION_0/90/180/270 隔离实测。显示缩放/density 变化、其它分辨率/机型、跨 Android 版本、多指手势/长按组合、微信业务回归仍未验证；受控 IME 与生产级鉴权也未改变。11:35 的仅自然竖屏限制记录已由本节取代。

## 已实测（2026-12-16，wx1）

- 目标板 `/dev/uinput`（10,223）存在，内核 `CONFIG_INPUT_UINPUT=y`、`CONFIG_INPUT_EVDEV=y`；`UI_SET_*BIT` 必须传 immediate int；`--stdio` 创建/销毁无残留。
- `mknod -m 0666` 原子创建节点触发 EventHub `IN_CREATE`；InputReader 注册 `g98-wx1-touch-poc`（TOUCHSCREEN，1080x2400）与 `g98-wx1-keyboard-poc`（KEYBOARD | DPAD；未装自定义配置时回退 `/system/usr/keylayout/Generic.kl`）。节点 xattr 与现有节点同为 `u:object_r:tmpfs:s0`，无需 relabel。
- IDC/kl 临时安装（wx1，Android 13）：生成的 `Vendor_6770_Product_7574.idc`（124 B，`touchScreen`、`orientationAware=0`）和 `Vendor_6770_Product_756b.kl`（2676 B，含 `key 102 HOME`）写入 `/data/system/devices/{idc,keylayout}`，root:root、mode 0644，内容 SHA-256 与 `--print-idc`/`--print-key-layout` 输出一致。`dumpsys input` 的触摸 `ConfigurationFile` 和键盘 `KeyLayoutFile` 分别指向这两份文件，EventHub 的 `New device` 日志也引用相同路径；无需重启 InputReader 或容器。
- K 3 HOME 对照：默认 `Generic.kl` 下 `K 3` 的 bridge 回执为 `{"ok": true}`，但 `SettingsHomepageActivity` 不变；安装生成的 `.kl` 后，`SettingsHomepageActivity` → `T 540 760` → `SubSettings` → `K 4` → `SettingsHomepageActivity` → `K 3` → `QuickstepLauncher`。触摸、BACK、HOME 均由顶层 Activity 变化确认；IDC 加载下这次单点坐标点击也命中预期设置项。
- 剪贴板 helper PoC：真实 `P` 中文/emoji 首段和追加第二段成功；卸载 helper 后 `P` 明确失败且未追加文本（见上节）。验证完成后已卸载 helper、删除 `/data/system/devices/{idc,keylayout}` 下两份生成配置和空的 `devices` 目录、删除容器 PoC 节点/临时文件与宿主暂存目录；宿主无 uinput_bridge 进程残留，默认 IME 仍是 `com.android.inputmethod.latin/.LatinIME`。现有 wx1 `inputd`（由宿主 `console3.py` 启动）未被停止或替换。
- wx-touchd 前台隔离集成：`--backend uinput --clipboard-helper --socket /run/g98/wx-touch-1-poc.sock` 下 `wx-touch.py raw/paste` 成功路径与 helper 卸载后的 `CLIPBOARD_FAILED` 失败路径均已通过真实界面验收（见上节）；清理后无 `wx-touchd`/`uinput_bridge` PoC 进程、无 PoC socket、无 `event-g98-*-poc` 节点、无 helper 与生成配置残留，默认 IME 仍为 LatinIME，顶层回到 `QuickstepLauncher`。
- systemd 隔离生命周期（2026-12-17 凌晨）：在宿主临时创建独立 `g98-uinput-poc@.service` 模板与 `/srv/g98-uinput-poc` 暂存目录，用 `uinput_systemd.py` 为实例 1 安装托管 drop-in（`--unit-template 'g98-uinput-poc@%i.service' --socket /run/g98/wx-touch-1-poc.sock --tcp-port 18191 --device-suffix=-poc --state-dir /var/lib/g98/uinput-systemd-poc`）。`systemctl start g98-uinput-poc@1.service` 4 秒内成功：`ExecStartPost` 自动安装 2 个节点、2 份 IDC/keylayout 与 helper，并写 manifest；`dumpsys input` 确认设备注册和配置加载，socket 服务 `active`。经 socket 发 `T 300 635` 打开 Settings 搜索输入框（`SearchActivity`，`mInputShown=true`），再 `paste 'G98 systemd 生命周期 ✅'`，截图确认中文与 emoji 出现在 `SearchAutoComplete`；`K 4` 与其它触摸也能工作。`systemctl stop g98-uinput-poc@1.service` 返回成功，`ExecStopPost` 输出 `removed wx1`：宿主 `event-g98-*`、helper、`/data/system/devices`、manifest、PoC socket 与进程全部消失，默认 IME 仍为 LatinIME，wx1 顶层回到 `QuickstepLauncher`。随后用 `uinput_systemd.py uninstall 1` 删除托管 drop-in，移除临时模板/暂存目录并 daemon-reload；生产 `/srv/redroid/wx-touchd.py` 哈希未变，生产 `g98-wx-touchd@1.service` 未启动或修改。
- ready marker 握手复验（2026-12-17 00:36–00:47）：在独立 `g98-uinput-poc@1.service` 上重装同一托管 drop-in（含 `--ready-file /run/g98/wx-touch-1-poc.sock.ready`）并启动。日志顺序为 `waiting for provisioning marker ...` → `provisioned wx1: nodes=2 configs=2 helper=managed` → `ready file: ...` → `provisioning ready`；随后 socket 与 mode 0600 marker 存在，manifest 记录 2 节点/2 配置/helper。启动后经 bridge `T 540 860` 使 `SettingsHomepageActivity`→`SubSettings`，`K 4` 返回；用系统 `input tap 540 635` 让 `SearchActivity` 的 `SearchAutoComplete` 获得焦点（`mInputShown=true`）后，经控制 socket `paste 'G98 systemd ready ✅'` 返回 `{"ok":true}`，截图确认中文与 emoji 显示在输入框。`systemctl stop` 返回 0，`ExecStopPost` 输出 `removed wx1`；复验宿主无 PoC 节点/socket/marker/manifest/模板/暂存/进程，wx1 helper、`/data/system/devices` 与临时截图均无残留，默认 IME 仍 LatinIME、顶层回 `QuickstepLauncher`；生产 `g98-wx-touchd@1.service` 仍 inactive，`/srv/redroid/wx-touchd.py` SHA-256 未变。当轮 stop 日志中 bridge 关闭时曾打印一行无详情的 `cleanup errors:` 告警（资源均已清理）；根因是 systemd 停止阶段的第二次 SIGTERM 在清理中再次抛出 `_StopSignal`，而它当时继承 `Exception` 被误记为设备清理错误。已改为 `BaseException`、停止处理器只触发一次并由 `main()` 正常返回 0；2026-12-17 01:07 在同一独立模板复验，启动→文本粘贴→stop 返回 0，停止窗口日志无 ERROR/cleanup/Traceback，节点/helper/配置/marker/socket/模板/暂存/进程均无残留，默认 IME 与生产配置未变。
- 上一轮触摸/按键验证清理后也无 PoC 节点、bridge 进程、临时目录、sysfs 设备或 `/data/system/devices` 配置残留，wx1 顶层恢复为 `QuickstepLauncher`。
- hidden-API 镜像 uinput 兼容（2026-12-17 02:28–02:31，隔离实例 wx6）：在 wx1 宿主用 `g98/redroid-panthor-rt:13-fuxi-v14-hiddenapi` 启动临时 `wx6`（`--network none`、空 `/tmp` 数据），用候选 `wx-touchd.py`/`uinput_bridge.py`/`uinput_provision.py`/`uinput_systemd.py` 与临时模板 `g98-hiddenapi-uinput-poc@6.service` 验证。服务启动 4 秒成功，自动创建 2 个节点、2 份 IDC/keylayout、安装 helper 并写 ready marker；`dumpsys input` 显示 `g98-wx6-touch-poc`/`g98-wx6-keyboard-poc` 注册并加载生成配置。`T 540 860` 进入 `SubSettings`、`K 4` 返回 Settings；系统 `input tap 540 635` 聚焦搜索框后经 uinput `P` 粘贴 `G98 hiddenAPI 输入 ✅`，截图确认中文与 emoji 进入 `SearchAutoComplete`，默认 IME 仍为 LatinIME。`systemctl stop` 返回 0，`removed wx6`；临时模板/drop-in/暂存/容器/数据/设备/helper 全部清理，生产 `wx-touchd.py`/`console3.py` 哈希、生产 touchd inactive、wx1 运行状态与默认 IME 未变。证据见 `docs/evidence/hiddenapi-uinput-wx6-2026-12-17.txt` 与同名 `.png`；本次只验证输入替代兼容，Agent/Probe、微信业务、容器重启与生产灰度仍未验证。
- 容器重启生命周期（2026-12-17 02:49–03:03，隔离 wx6，默认 `g98/redroid-panthor-rt:13-fuxi-v14` 镜像）：在宿主用临时模板 `g98-restart-poc@.service`（模拟 `g98-wx@N`）与 `g98-restart-poc-touchd@.service`、临时数据目录和独立 drop-in 验证。旧 drop-in 没有 `[Unit]` 排序时，`systemctl restart` 容器单元先删容器，touchd 的 `ExecStopPost` 因容器不存在只清 manifest，新容器沿用 `/data` 中残留的配置/helper，下一次 `up` 以 `refusing to overwrite unmanaged container path` 失败（日志见 `docs/evidence/uinput-restart-lifecycle-failure-2026-12-17.txt`）。修复后 drop-in 写入 `After=<容器单元>` 与 `PartOf=<容器单元>`；重新安装 drop-in 并移除模板手工 `After` 后，连续两次重启容器均成功，约 10–12 秒完成 provision，容器 ID 更新、manifest 跟随新容器、2 个设备/2 份配置/helper 重建，默认 IME 仍为 LatinIME，uinput `P` 粘贴 `G98 restart twice ✅` 成功（截图 `docs/evidence/uinput-restart-lifecycle-after-2026-12-17.png`；完整日志 `docs/evidence/uinput-restart-lifecycle-success-2026-12-17.txt`）。清理后 wx6、临时模板/暂存/状态/数据/设备/helper 均无残留；以上为当时状态，04:24 后 wx1 生产已切换（见“生产灰度切换”）。
- console3 候选按实例路由联动（helper v1，2026-12-17 03:13–03:20，隔离 wx6，默认 `g98/redroid-panthor-rt:13-fuxi-v14` 镜像）：用生产快照分别打 `console3-uinput-only.patch` 与 `wx-touchd-uinput-only.patch` 的候选 `console3.py`（SHA-256 `46660fcc192e3f74d35230fc3f02ca5141ee91ee057025dba6a34791d420af27`）和 `wx-touchd.py`（SHA-256 `f44c38a335079263d30dae9b07dfa48b6753c3b8824bf8ba650817a4bee77ca9`），使用临时模板 `g98-console3-poc-touchd@.service` 和实例 6 的独立 drop-in；环境为 `G98_TOUCH_BACKEND=inputd`、`G98_TOUCH_BACKEND_BY_INSTANCE=wx6=uinput`、`G98_TOUCH_CLIPBOARD_HELPER=1`。systemd 启动成功并完成 provision（2 节点/2 配置/helper/ready marker），候选 console3 的 `touch_send` 经 wx-touchd/uinput 完成 `T 540 860` 进入 `SubSettings`、`K 4` 返回；`type_text` 经 helper 将 `G98 console3 uinput ✅` 粘贴到 Settings 的 `SearchAutoComplete`（`mInputShown=true`），截图确认中文与 emoji 出现，容器内无 `inputd` 进程，默认 IME 仍为 LatinIME。`systemctl stop` 返回 0 并输出 `removed wx6`；临时容器/模板/drop-in/暂存/状态/节点/helper/socket/marker 均已清理，生产 `/srv/redroid/wx-touchd.py` 与 `/root/console3.py` 哈希、dashboard active、生产 touchd inactive、wx1–wx5 运行状态与默认 IME 未变。证据：`docs/evidence/console3-uinput-wx6-2026-12-17.txt` 与同名 `.png`（截图 SHA-256 `f9e223b1d48322a249d71f0c60259e485524b74e1a3b0e4a848537c4e860d8be`）。以上为当时状态；04:24 后 wx1 已切换并验证（见“生产灰度切换”），生产级鉴权文本组件仍未完成。
- 2026-12-17 03:52 +08:00 用 helper v2 当前文件重新组装宿主临时候选包 `/tmp/g98-uinput-candidate-v2`（`console3.py` SHA-256 `46660fcc192e3f74d35230fc3f02ca5141ee91ee057025dba6a34791d420af27`、`wx-touchd.py` `a05feac1b527ef5db4d47ad8d5bbc2765b17ee4e483e317173b72b0d2f02c39e`、helper APK `f41b1badbfa98c9f5b0645fbfb82c350d5a6f8be7b122d9514cbeb79150fa741`，以及当前 `uinput_*.py`、`touch_backend.py`），以 `preflight` 显式参数对 wx1 实跑得到 `ready=true`、0 个 blocker、仅 `dashboard_env_not_configured` 警告；候选包含令牌鉴权文件与参数，生产路径未写入，临时目录与预检输出采集后已删除。证据见 `docs/evidence/uinput-candidate-preflight-token-auth-2026-12-17.json`。
- （历史）helper v2 每实例令牌鉴权与候选 console3 联动（2026-12-17 03:27–03:47，隔离 wx6，默认 `g98/redroid-panthor-rt:13-fuxi-v14`）：helper v2（versionCode=2，APK SHA-256 `f41b1badbfa98c9f5b0645fbfb82c350d5a6f8be7b122d9514cbeb79150fa741`）从 app 私有 `files/uinput_auth.token` 读取令牌，缺失/错误令牌返回 `ERR:Unauthorized` 且不改剪贴板。`uinput_provision.py up` 为每个实例生成 64 位十六进制随机令牌并同时写宿主 `<state-dir>/wxN.token` 与容器 `/data/user/0/com.g98.texthelper/files/uinput_auth.token`（均 0600，容器属主为 helper uid），manifest 仅记录 SHA-256；拒绝覆盖未托管宿主令牌或 versionCode<2 的已有 helper。桥要求 `--clipboard-token-file`，`wx-touchd.py` 与 `uinput_systemd.py` drop-in 透传同一令牌路径；缺令牌时桥拒绝启动。隔离 wx6 用重新生成的 `wx-touchd` 候选（`a05feac...`，补丁 `cf3c7c0...`）与 `console3` 候选（`46660...`）启动独立 systemd 单元：直接探测 missing/wrong token 均 `ERR:Unauthorized`、正确令牌 `OK:4`；经候选 console3 的 `type_text` 把 `G98 console3 uinput ✅` 粘贴进 Settings `SearchAutoComplete`（`mInputShown=true`），截图确认文本，容器内无 `inputd` 进程。`systemctl stop` 返回 0；清理后 wx6、临时模板/drop-in/暂存/状态/节点/helper/令牌/socket/marker/临时目录均无残留，wx1–wx5 仍运行，生产 touchd/console3 哈希、dashboard active 与 wx1 默认 LatinIME 未变。证据：`docs/evidence/uinput-clipboard-auth-2026-12-17.txt`、`.json`、`.png`。仍为公开 SDK PoC：receiver `exported`、令牌经 `am` 命令行传递、测试 keystore 签名、无调用方权限/身份白名单，不是生产级鉴权组件。
- 连续重复坐标触摸修复与五实例并发验证（2026-12-17 10:05–10:10）：发现连续 `D/U` 同一坐标时，Linux input core 按 `(type, code)` 过滤重复 ABS 值，后续 down 丢失 `ABS_MT_POSITION_X/Y`，Android 不再识别新触点；修复前并发探针 wx1 的 8 轮重复坐标触摸全部丢失、wx2–wx5 各只完成 1 轮。`InputBridge._touch_down` 现在在合法边界内先发一像素的 X/Y 脉冲，再发真实坐标，确保每帧仍以真实 x/y 结束；新增 `KernelDedupDevice` 与边界回归测试。bridge 单测 **43 项**、其余 uinput 相关单测 **79 项**通过。生产 `/srv/redroid/uinput_bridge.py` 更新为 SHA-256 `e0e152e06591d24dea50e1d1c9081a80a34a6b0e219d4f3b977fca3fdb6a9a13`（旧版备份 `/root/g98-uinput-bridge.pre-coord-2026-12-17.bak`），重启 `g98-wx-touchd@1`–`g98-wx-touchd@5` 后全部 active、`NRestarts=0`。修复后五实例并行粘贴 `G98 parallel wxN ✅` 全部成功；随后五实例并行 8 轮 `T 540 870` + `K 4` 全部完成（40/40），截图确认文本并回到 Launcher；只读状态复核显示 wx1–wx5 全部 uinput、无 `inputd` 进程、默认 IME 仍 LatinIME、5 个令牌互不相同、全部 unit active/enabled。证据：`docs/evidence/uinput-touch-repeat-fix-2026-12-17.txt`、`uinput-concurrency-probe-before-fix-2026-12-17.json`、`uinput-concurrency-probe-after-fix-2026-12-17.json`、`uinput-concurrency-after-wx1..wx5.png` 与 `uinput-production-state-after-touchfix-2026-12-17.json`。本次只验证并行文本与重复坐标触摸/返回，联合回滚、微信业务回归、跨 Android 版本/旋转缩放、受控 IME 与生产级鉴权仍未完成。

### helper v3 签名权限与每实例令牌（2026-12-17 13:33–13:42 历史状态；15:47 已由 helper v4 取代）

- 以下保留当时 v3 的灰度与验证记录；当前 v4 见本节末尾“helper v4”。
- **制品/接口**：helper `versionCode=3`、`versionName=0.3`，APK SHA-256 `a951776bdd3fa57a0a789ad472675a3564c15f3eea1b6fc52cb8e0628d09f76b`。`AndroidManifest.xml` 声明 `com.g98.texthelper.permission.SET_CLIPBOARD`（`android:protectionLevel="signature"`），`ClipboardReceiver` 以 `android:permission` 约束且仍为 `exported=true`；广播送达后继续校验 app 私有 `files/uinput_auth.token`。`uinput_provision.py` 安装/接管门禁为 versionCode≥3，升级 v2→v3 复用同一签名密钥且保留每实例令牌。`tests/test_texthelper_manifest.py` 2 项验证 versionCode≥3 与 signature 权限声明；`tests/test_uinput_provision.py` 20 项通过（`python3 -m unittest discover -s tests -v`：92 项全部通过，其中 86 项 uinput/helper 相关；另有 6 项 hiddenapi 测试；bridge 43 项通过）。
- **隔离 wx6（13:38，默认镜像）**：v3 安装包与 v2 同一签名证书（cert SHA-256 `98d0393a…`）；v2→v3 就地升级后私有 token SHA-256 `8a8416ae…` 保持不变；root 直接广播下 missing/wrong token 均 `ERR:Unauthorized`，正确 token `OK:4`。无 signature 权限的非特权探针（com.g98.helperprobe，UID 10080）即使带正确 token，也被系统在投递阶段拒绝：`Permission Denial: ... requires com.g98.texthelper.permission.SET_CLIPBOARD`，结果 `resultCode=0 data=null`；降级回 v2 的同探针对照可送达 `OK:4`，恢复 v3 后再次被拒绝，证明拒绝来自 v3 的 signature 权限而非缺少 token。证据 `docs/evidence/uinput-helper-auth-v3-isolated-2026-12-17.txt`。
- **生产首次尝试与回滚（13:39）**：第一次外部执行脚本在 wx1 `pm install` 成功之后、升级后状态校验时因 `token_path: unbound variable` 退出；自动回滚将 wx1–wx5 全部重新安装为 helper v2（`f41b1bad…`），五台 token 均保留，宿主规范 APK 仍为 v2。见 `docs/evidence/uinput-helper-auth-v3-prod-first-attempt-rollback-2026-12-17.txt`。
- **生产最终灰度（13:40–13:42）**：修正执行脚本后 wx1–wx5 就地升级成功，均为 `versionCode=3`、`versionName=0.3`，逐台确认声明 `com.g98.texthelper.permission.SET_CLIPBOARD: prot=signature, INSTALLED`，每台 token 哈希与本轮升级前相同（`token_preserved=yes`）；错 token 全返回 `ERR:Unauthorized`，正确 token 全返回 `OK:5`；宿主 `/srv/redroid/g98-texthelper.apk` 原子更新为 `a951776b…`。旧/新 APK 备份在 `/var/backups/g98-helper-auth-v3-2026-12-17/`（v2 `f41b1bad…`，v3 `a951776b…`）。见 `docs/evidence/uinput-helper-auth-v3-prod-2026-12-17.txt`。
- **生产 E2E（13:41）**：经生产 `wx-touchd → uinput bridge → helper v3` 的剪贴板-only 路径（root `am`），wx1–wx5 的 `C` 请求全部 `{ok:true,line:"C ...",w:1080,h:2400}`；5 个 helper 均 versionCode=3、token 600/uid10083，unit 全部 active/enabled，运行中的 `console3.py`（`213be0ee…`）、`touch_backend.py`（`8e8f8108…`）、`uinput_bridge.py`（`ace8b959…`）哈希未变，未清 `/data`。见 `docs/evidence/uinput-helper-auth-v3-prod-e2e-2026-12-17.txt`。
- **保留限制**：这是公开 SDK、测试签名、receiver `exported=true` 的 PoC；`am` 命令行中的 `auth_token` 参数在调用瞬间对本机特权观察者可见；Android 权限模型允许 root/特权 UID 以及同签名且已获该权限的 App 通过权限检查，令牌仍校验。它提高了非特权 App 的门槛，但不是受控 IME，也不是受鉴权的窄 Binder/服务；Android 版本差异、同签名应用被攻破/同进程读取 token、后台剪贴板限制仍未验证。不得称为生产级鉴权或“只有本 helper 可调用”。

### helper v4：受控 IME + signature 权限保护的窄 Binder（2026-12-17 14:00–15:48 已灰度生产）

- **制品/接口**：helper `versionCode=4`、`versionName=0.4`，APK SHA-256 `216c8247da7caa9711bf1a288d8bd846a8439f87b76acbf1a88f5ee36f194caf`。Manifest 不再声明 `ClipboardReceiver`；新增无界面输入法 `com.g98.texthelper/.G98InputMethodService`（`android.permission.BIND_INPUT_METHOD`）与导出 `G98TextGatewayProvider`（`android:permission="com.g98.texthelper.permission.BIND_TEXT_GATEWAY"`，`protectionLevel="signature"`）。provider 只实现 `status`、`commitText` 两个方法：先要求调用 UID 为 root 或自身，再按每实例 `files/uinput_auth.token` 校验 64 位十六进制令牌；文本须为严格 Base64 且解码后为 UTF-8，长度上限 32 KiB；成功通过 `G98InputMethodService` 的当前 `InputConnection.commitText` 提交，返回 `OK:bytes=<解码字节数>`，否则 `ERR:Unauthorized`/`ERR:ProviderDenied`/`ERR:InvalidPayload` 等。宿主 `uinput_bridge.py`（SHA-256 `f4c1c62b…`）的 `P/C` 都走该受控 IME 文本通路，不再设置系统剪贴板或发送 `KEYCODE_PASTE`；`TextHelperClipboard` 以 `docker exec -i` 启动容器内短暂 root `app_process`，运行宿主部署的 `build/textclient` 编译产物 `g98-textclient.dex`（SHA-256 `cc4dcc09…`，容器路径 `/data/local/tmp/g98-textclient.dex`）。token 与 Base64 文本只经 stdin，客户端用 `ActivityThread.systemMain()` 获取系统 Context，因普通 `bindService` 对非 app 进程被 AMS 拒绝，改经 `IActivityManager.getContentProviderExternal` 窄 Binder 调用 provider；回执必须精确匹配 `OK:bytes=<数字>`，并校验取值与 `< 32768`。
- **配置工具生命周期**：`uinput_provision.py` 版本门禁为 v4，已安装的受管 v3（非 preexisting）使用同签名 `pm install -r -d` 升级；每次托管 `up` 都会重新生成每实例 64 位十六进制令牌并覆盖旧宿主/容器副本，不保留旧 token（`_ensure_helper_token`）。未托管旧 helper 仍拒绝升级/接管。`up` 接收 `--client-dex`（默认安装目录 `g98-textclient.dex`），写入 `/data/local/tmp/g98-textclient.dex` 并在 manifest 记录；`_ensure_ime` 记录原默认 IME，启用 `com.g98.texthelper/.G98InputMethodService` 并切换默认；失败回滚或 `down` 先恢复原默认 IME，再卸载受管 helper、删除 DEX/节点/IDC/keylayout/令牌/暂存，不动 not-owned 资源或应用数据。`uinput_systemd.py` 的 drop-in `ExecStartPost` 透传 `--client-dex`；`uinput_rollout.py` 将 `g98-textclient.dex` 纳入候选文件/快照/预检/切换与回滚。`tests/test_texthelper_manifest.py` 4 项、`tests/test_uinput_provision.py` 20 项、`tests/test_uinput_systemd.py` 12 项、`tests/test_uinput_rollout.py` 20 项均通过；`python3 -m unittest discover -s tests` 运行 95 项、bridge `Ran 46 tests`，合计 141 项通过。
- **隔离 wx6 与生产验证**：隔离 wx6 验证了 v4 APK 无 ClipboardReceiver、manifest 的 signature 权限、未经授权 UID 2000 返回 `ERR:ProviderDenied`、错误 token 返回 `ERR:Unauthorized`、正确 token 向 Settings 搜索框写入 `G98 IME窄Binder v4 ✅`（截图确认），以及旧托管 v3→v4 升级后重新生成 managed token、systemd 启停自动恢复原默认 IME、清理无残留。生产在 15:33–15:47 +08:00 逐台升级 wx1–wx5 并各重启一次 `g98-wx-touchd@N`；15:47:52 最后只读/E2E 复核：五台 `versionCode=4`、`versionName=0.4`、默认 IME 为 `com.g98.texthelper/.G98InputMethodService`、运行中 IME 的 `mHaveConnection=true`、`mBoundToMethod=true`、`mInputShown=false`、无 `inputd` 进程、仅 wx1–wx5 五个容器运行、fresh token 0600 且五台互不相同、InputReader 仅本实例设备；经生产 socket 的 `clip` 五台均返回 `ok:true` 并显示 `G98-v4-wxN-OK`（五张生产截图）。证据：`docs/evidence/uinput-ime-narrow-binder-isolated-2026-12-17.txt`、`uinput-ime-narrow-binder-wx6-manual-2026-12-17.png`、`uinput-ime-narrow-binder-wx6-paste-2026-12-17.png`、`uinput-ime-narrow-binder-wx6-systemd-2026-12-17.png`、`uinput-ime-narrow-binder-prod-2026-12-17.txt` 及 `uinput-ime-narrow-binder-prod-wx{1..5}-2026-12-17.png`。
- **限制**：helper 仍由测试 keystore 签名；provider 仍 `exported=true`，依赖 Android signature 权限、root/self UID 判断与每实例令牌，不是平台签名系统组件；真实登录微信输入框、复杂跨 App 焦点、跨 Android 版本、显示缩放/其它分辨率、多用户与 FBE 尚未验证。`console3.py` 未因此改动，仍调用 socket `paste` 文本协议但获得受控 IME 回执；默认空 suffix 的 wx1–wx5 现有设备名/节点保持不变。

### g98-textclient 常驻 serve：逐字文本输入卡顿修复（2026-12-18 已部署 wx1–wx5）

- **现象与根因**：通过 Web 输入栏等受控文本通路逐字输入时，每个字约等 10 秒。旧 `g98-textclient.dex` 是 one-shot root `app_process`：每提交一块文本、甚至一个字符，都要冷启动一次 Android framework（实测 8–12 秒）；旧 bridge 在同一输入请求内还多次调用 `status`/`commitText`，每次都再启动进程。慢在客户端启动，不是 IME、输入法切换或网络。
- **改动**：`build/textclient/src/com/g98/textclient/G98TextClient.java` 新增 `serve` 长驻模式：stdin 以 US-ASCII 按行接收 `<token>\n<base64-utf8-text>\n`，每条请求仍调用同一个 `G98TextGatewayProvider` 的 `submit`，回执精确一行 `OK:bytes=<N>`（或 `ERR:...`），stdin EOF 退出。`TextHelperClipboard` 新增 `persistent` 模式（`uinput_bridge.py` 主程序开启），为每个实例保留一个 live worker：启动时在后台预热；提交前确认存活，读取当前每实例 token 后只经 stdin 发送，进程 argv/环境变量仍不含 token/文本，且不落盘、不写日志；token 轮换复用同一 worker，不重启；超时、异常回执或进程退出才停止 worker，下一次请求重新预热。`start()` 不读取 token（provisioning 的 `ExecStartPost` 晚于 bridge 启动创建 token；每请求仍由 bridge 和 helper 两层校验），`close()`/bridge 退出会结束本实例 worker，不影响其它实例。仍要求回执与解码后 UTF-8 字节数一致、文本不超过 32 KiB；原有 one-shot `status`/`submit` 保留给未开启 persistent 的调用与测试。
- **构建与制品**：`build/textclient/` 重新编译后更新被 `.gitignore` 忽略的 `artifacts/g98-textclient.dex`：6764 字节，SHA-256 `d942d7c36a66321153dc2ceaa6344818716058922b56d3f0f300a24469850e74`（旧版 `cc4dcc09…`）。helper APK 未重建、未重签，仍为 `versionCode=4 / versionName=0.4`，SHA-256 `216c8247…`。本轮 bridge 最终 SHA-256 `e0b460908ff838e65228d038e47a2335a740fc0710e4901774850eb1714ba42c`；不改 `wx-touchd.py`、`console3.py`、`uinput_provision.py`、systemd drop-in、协议或权限边界。手工替换方法：将新 dex 复制到 `/srv/redroid/g98-textclient.dex` 与各容器 `/data/local/tmp/g98-textclient.dex`，将 bridge 放到 `/srv/redroid/uinput_bridge.py`，逐台 `systemctl restart g98-wx-touchd@N`；也可下一次 `uinput_provision.py up` 随托管资源重建/写入。部署前应备份并核对旧/新哈希。
- **验证**：`python3 -m unittest discover -s tests`（cloudphone 仓库）95 项通过；`python3 -m unittest discover -s host/uinput-bridge -p 'test_uinput_bridge.py'` 48 项通过（新增 worker 复用、token 热轮换不重启、超时清理与下一次重启、不带 token 启动等测试），合计 143 项。生产 wx3 经 `/run/g98/wx-touch-3.sock` 逐字符提交 `wx3ok` 回执耗时 0.011/0.008/0.006/0.007/0.006 秒；真实 `POST /api/text` 提交 ` 持久输入OK✅` 返回 HTTP 200、`ok:true`、0.529 秒（含 wake_screen），截图确认 Settings 搜索框显示追加的中文与 emoji。该 HTTP 请求带 Cookie 鉴权，正文只走受控 IME，不是系统剪贴板/粘贴键。14:49:39 最终只读复核：`g98-wx-touchd@1..5` 全部 active；五容器 `/data/local/tmp/g98-textclient.dex` 均为新 SHA-256，且每台恰有一个常驻 `g98-textclient` worker；helper 仍为 v4，默认 IME 为 G98。首次试点曾因上述 token 过早读取导致 warm-up 警告，修复后重新部署并复核。
- **发布与回滚**：2026-12-18 14:40–14:45 +08:00 依次部署 wx3、wx1、wx4、wx5、wx2（各约 6 秒 bridge 重启窗口；未清 `/data`、未改登录态）。发布前备份在宿主 `/var/backups/g98-textclient-persist-2026-12-18/`（`uinput_bridge.pre.py`、`g98-textclient.pre.dex`）。回滚时将这两份备份分别复制回 `/srv/redroid/uinput_bridge.py` 与 `/srv/redroid/g98-textclient.dex`，逐台 `systemctl restart g98-wx-touchd@N`，并把各容器 `/data/local/tmp/g98-textclient.dex` 恢复为旧制品；源码回滚为上一提交，gitignored 的 `artifacts/g98-textclient.dex` 用备份重编译或按旧提交重建。证据：`docs/evidence/uinput-textclient-2026-12-18.txt` 与 `uinput-textclient-2026-12-18-wx3-socket.png`、`uinput-textclient-2026-12-18-wx3-api.png`。wx3 测试后已清理临时截图/候选 dex 并恢复原 riskcheck 前台；未向真实微信会话发送消息。此前“容器重启生命周期/微信业务回归/跨 Android 版本”限制不变。

### 搜狗输入法稳态默认与受控文本临时切换（2026-12-18 已部署 wx1–wx5）

> 历史说明：2026-12-18 23:11 起生产 `P/C` 已改走下方“逐字流畅输入”的常驻 `inputd` 快速通路；默认输入法仍保持搜狗，临时切 helper 的 `TextHelperClipboard` 实现与测试保留供回滚/参考。

- **规范**：所有现有/新建/重建/reset 的 `wxN` 稳态默认输入法都是 `com.sohu.inputmethod.sogou/.SogouIME`。`wx-start.sh` 的 `ensure_sogou_ime` 幂等安装、启用、`ime set` 并回读默认；`uinput_provision.py up` 启用 Sogou 与 G98 helper，但强制默认和读回是 Sogou；回滚/`down` 也优先恢复 Sogou（仅 Sogou 不可用时退回旧默认/ LatinIME）。
- **受控文本**：`uinput_bridge.py` 的 `TextHelperClipboard` 以 Sogou 为 `steady_ime`；`P/C` 的 `_submit_with_steady_ime` 在 `_worker_lock` 内临时 `ime set com.g98.texthelper/.G98InputMethodService`，用 `dumpsys input_method` 解析 `mCurMethodId/mCurId/mHaveConnection/mBoundToMethod`，仅在当前与绑定均是该 helper 时提交；等待超时 2 秒、轮询 50ms。`finally` 始终切回并回读 Sogou。提交仍由常驻 `g98-textclient serve` worker 经既有窄 Binder/每实例令牌完成；若已在 helper 也仍恢复 Sogou，helper 拒绝/超时/选择失败也不遗留 helper 默认。绑定轮询使用框架 `dumpsys input_method`，不再使用冷启动的一次性 helper `status`（实测单次约 7.9 秒）。
- **验证**：仓库 unittest 111 项 + bridge 58 项 = 169 项通过；`test_sogou_ime.py` 10 项覆盖安装/启用/选择并回读默认、缺 APK/安装/选择失败、注册延迟重试及启动链不覆盖默认；bridge 新增 Sogou 默认临时切 helper、绑定成功/失败/超时/拒绝后的恢复、短/全名比较和 `dumpsys` 状态解析测试。Node 19 项、`console_reset_test.py` Python 36 项 + Node 12 项、`locked_boot_test.py`、`verify_sources.py` 通过。
- **生产灰度**：`/srv/redroid/uinput_bridge.py` `fb90263bef9e4321235e838af6d37c4b5cd6749d45002e5a7880a8cf324123f9`、`/srv/redroid/uinput_provision.py` `8e1806eeed44e10d6178ad12186a28fae20d2454b2fa502e2f0ede584374b749`、`/srv/redroid/wx-start.sh` `ab643044c6a9f12d3ccaefcf635df0108750605e5d66993a3b8703670903fa43`。wx5 先灰度：重启 bridge 约 8.75 秒，粘贴 `G98-WX5-SOGOU-FAST-2125` 成功、回执 994ms；首版在提交窗口轮询一次性 helper `status`（实测单次约 7.9 秒），默认 Sogou 时每次 `P/C` 约 8.9–9.0 秒仍成功；改为解析 `dumpsys input_method` 后，wx5 真实粘贴 `G98-WX5-SOGOU-FAST-2125` 成功、回执 994ms。随后 wx1–wx4 逐台重启 bridge，各约 8.6–9.8 秒，未清 `/data`。21:29:42 只读复核：五台 default 与 `mCurMethodId` 均 Sogou、enabled 列表含 LatinIME/Sogou/helper，`g98-wx@` 与 `g98-wx-touchd@` active、NRestarts=0，`g98-dashboard` active。
- **边界与回滚**：首次手动用搜狗输入会显示欢迎/隐私授权弹窗，必须由用户自行选择同意或拒绝，自动化不代点。未对已登录实例做 reset、未清 `/data`、未在真实微信会话输入验证；只在 Android 13/Redroid 设置搜索框验证。备份在 `/var/backups/g98-sogou-default-20261218/`：`uinput_bridge.pre.py`、`uinput_bridge.canary1.py`、`uinput_provision.pre.py`、`wx-start.pre.sh`。回滚需同时恢复三者并逐台 `systemctl restart g98-wx-touchd@N`；旧版 bridge/provision 未包含“Sogou 稳态默认 + 提交窗口临时切 helper”适配，回滚时必须同时按旧规范把默认输入法设回 G98 helper（维护降级用 LatinIME），不能直接与 Sogou 默认混用。证据见 `docs/evidence/sogou-default-ime-2026-12-18.txt` 与 `sogou-default-ime-2026-12-18-wx5.png`。

### 逐字流畅输入：常驻 inputd 剪贴板快速通路（2026-12-18 23:11–23:23 已部署 wx1–wx5）

- **现象与根因**：搜狗改为稳态默认后，上一节 `TextHelperClipboard` 在每个 `P/C` 请求里都要临时 `ime set` G98 helper、等待绑定、提交，再在 `finally` 切回并回读搜狗。wx5 实测逐字 HTTP 输入约 650–960ms/字，用户体感是连续输入明显不流畅；耗时在每字的输入法往返，不是网关/渲染。默认搜狗方案不变。
- **改动**：`uinput_bridge.py` 新增 `InputdClipboard`，生产 `--clipboard-helper` 开关选择该通路（开关名保留给 `wx-touchd` 与旧部署兼容；仍会校验既有 `--clipboard-token-file`，但快速通路本身不读取 token、不调用 text-helper APK，也不执行任何 `ime` 命令）。`start()` 预热并校验一个常驻 root `inputd.InputDaemon` worker：`docker cp` 宿主 `/srv/redroid/inputd.jar` 到 `wxN:/data/local/tmp/inputd.jar`，再 `docker exec -i wxN sh -c <INPUTD_CLIENT_SCRIPT>` 启动 `app_process --nice-name=g98-inputd-clipboard inputd.InputDaemon`。请求只在同一把 `_worker_lock` 内串行写一行 `P <base64>` 并等待 `PASTE ok=true`；支持中文/emoji，不切输入法。文本最多仍为 32 KiB；安装失败、未 READY、ACK 异常、超时或 worker 退出都会报明确错误，下一次调用可重装/重启；`close()` 向 stdin 发 EOF。旧 `TextHelperClipboard` 实现与测试保留，但生产 `main` 不再实例化它。
- **制品与持久化**：`build/inputd.jar`（已追踪）从旧的 2692B 字节码更新为已含 `P/C`、可执行 `setPrimaryClip` + `KEYCODE_PASTE` 的 3819B 版本，SHA-256 `b5eb30ebe13cc680697e31d1fd512f1ce0501c0c79607fde78ccc7c4adbb216b`；宿主持久文件 `/srv/redroid/inputd.jar` 同哈希（源 `/root/inputd.jar` 一致）。该文件在容器外；新容器/重建/reset 后每次 `InputdClipboard.start()` 都会重新 `docker cp` 到该实例 `/data/local/tmp/inputd.jar` 并拉起常驻 worker，不依赖容器 `/data` 里预先有 jar。本轮未做破坏性 reset/新实例创建；`down` 不删宿主 jar，下一次启动照常安装。若要持久回退到旧 helper 文本方案，需要恢复旧 `/srv/redroid/uinput_bridge.py` 并逐台重启；旧桥不读取 `/srv/redroid/inputd.jar`，是否删除它不影响旧通路。
- **验证**：仓库 unittest `111` 项 + bridge unittest `64` 项 = `175` 项通过（bridge 由 58 增至 64；新增 6 个 `InputdClipboardTests`：复用一个 worker 且无 `ime`、坏参数/超长文本、安装/启动失败、退出/READY 超时、坏 ACK 清零后重启、请求超时停 worker 后下次恢复）。wx5 灰度重启 `g98-wx-touchd@5` 用时约 8.56s；真实 `/api/text` POST 逐字符：重启后首个 ASCII 为 540ms（一次性冷请求），随后 10 次 ASCII 为 31.7、31.5、33.2、37.5、35.7、32.1、31.6、35.4、35.0、34.9ms，中文“微信输入测速”为 33.2ms；对比此前同通路约 650–960ms/字。截图 `docs/evidence/uinput-inputd-fast-2026-12-18-wx5.png` 确认设置搜索框已追加 `ABC998abc微信输入测速`（其中还包含前面残留的旧输入）且键盘仍为搜狗。随后 wx1–wx4 逐台重启（各 8.47–8.94s）；23:23:42–45 只读复核：五台 `g98-wx-touchd@1..5` 与 `g98-wx@1..5` active、`NRestarts=0`，每台容器内恰有一个 `g98-inputd-clipboard` worker 且宿主机 `journal` 无异常，默认/当前 IME 均为 Sogou。最终 `/srv/redroid/uinput_bridge.py` SHA-256 `4ba3f06b717bde94d7f8e7ebbb1d11610cbc677094d56d112ed2a5b5b63dedb2`（644）；`wx-touchd.py`（`a05feac1…`）、`console3.py`、`uinput_provision.py`、helper APK 与启动脚本未改。证据：`docs/evidence/uinput-inputd-fast-2026-12-18.txt`（规范化 UTF-8）与 `docs/evidence/uinput-inputd-fast-2026-12-18-wx5.png`（SHA-256 `D86312AA04234686C65E3729908544BEFC0D7B64C2B2F07140C49D435E58A1E6`）。
- **回滚备份与边界**：发布前旧 bridge 备份在宿主 `/var/backups/g98-inputd-fast-20261218/uinput_bridge.pre.py`；恢复旧桥并逐台 `systemctl restart g98-wx-touchd@N` 即回旧 helper 输入方案，仓库 `build/inputd.jar` 回退到上一提交。本轮未在真实微信输入框验证；只在 wx5 的 Android 13/Redroid 设置搜索框验证，其他四台只读确认 worker/IME 状态，未分别注入文本。未清 `/data`，未创建新实例或执行破坏性 reset。`TextHelperClipboard` 的旧 token/窄 Binder 实现仍保留作历史与回退参考，不是当前活跃文本路径。

### 数据卷布局下的重置回归（2026-12-19 wx2 实测）

生产实例的数据目录已迁为独立 dm-crypt ext4 卷。`host/console3.board.py` 的 `reset_target()` 现在仅接受 `/proc/self/mountinfo` 中根为 `/`、fstype `ext4`、source `/dev/mapper/wxNdata` 的整卷挂载，并在卷内用 `.g98-reset-incoming`/`.g98-reset-outgoing` 换树与失败回滚，不再对挂载点做跨 FS exchange。重置后的 `restore_reset_touch_input()` 仍重启 `g98-wx-touchd@N` 重新 provision，但改校验稳态默认输入法是 `com.sohu.inputmethod.sogou/.SogouIME`（不再是 G98 helper）；本节的 inputd/helper 临时切换机制未改。2026-12-19 wx2 已真实深度重置完成：新容器 `a2691bb96230`，微信 `logged_out`、设备身份与 persona 更新、Sogou 默认与 MIUI 14 属性保留；bridge unittest 64 项、仓库 unittest 111 项与 console reset Python 40 项通过。完整前后对照与初始化边界见 `docs/evidence/wx2-deep-reset-2026-12-19.txt` 及 `docs/G98-架构与验证.md` 的“每实例数据卷布局下的深度重置”节。

## 尚未验证的内核/容器边界

- wx1–wx5 的生产 `g98-wx-touchd@1`–`g98-wx-touchd@5` 与 console3 已全部切到 uinput 并完成触摸、按键与文本验证（见上）；wx1 首次失败时已真实自动回滚一次，wx2–wx5 均为增量切换且未移除先前实例资源。wx1–wx5 同时高频并发输入已通过（并行文本粘贴 + 8 轮重复坐标触摸/返回 40/40），联合回滚与按快照重放已完成（见上）；微信业务回归仍未验证。
- ready marker 握手已覆盖离线单测、wx1 独立模板以及 wx1–wx5 生产启动；stop 阶段 `cleanup errors:` 告警已定位并修复（见上）。容器重启竞态已在隔离生产式单元链验证；wx1–wx5 生产均已启用该握手。
- IDC/key layout 在其它 Android 版本/机型上的加载目录、SELinux context 与键位映射兼容性（wx1/Android 13 已用 `/data/system/devices` 验证）。
- 显示缩放/density 变化、其它分辨率/机型、跨 Android 版本、真实面板坐标和单点长按/手势组合尚未验证。旋转坐标适配已于 2026-12-17 13:13 在 Android 13/Redroid 1080×2400 验证（生产 ROTATION_0/90，隔离 ROTATION_0/90/180/270），见上节；不能据此推断缩放/跨版本行为。
- helper v4 已实现受控 IME（`G98InputMethodService`）+ 受 signature 权限保护的窄 Binder ContentProvider（`G98TextGatewayProvider`），Android 13/Redroid 的设置搜索框、切回原前台与隔离 DEX/IME 生命周期已实测；真实登录微信、跨 App 焦点切换（微信登录/聊天输入框）、后台/输入法连接丢失恢复、跨 Android 版本与多用户仍未验证。helper 使用测试 keystore 签名、provider 仍 exported 依赖 signature 权限，因此不能称为操作系统信任的生产签名组件。
- 多台实例并发 uinput 设备隔离与节点权限已覆盖五实例并行文本、重复坐标触摸/返回与 10:33–10:51 联合回滚/重放；13:13 旋转发布逐台重启后也复核了容器内仅本实例的命名输入节点。

因此当前结果是：wx1–wx5 生产已全部完成 uinput 灰度切换（wx1 单实例切换及一次真实回滚，wx2–wx5 依次增量切换；触摸/按键、helper v2 文本通路、systemd drop-in、快照与回滚文件均验证通过），五实例并发文本与重复坐标触摸/返回已通过，联合回滚与按快照重放也已完成；13:13 起旋转坐标适配已部署，生产五台竖屏与 wx5 ROTATION_90 实测通过（Android 13/Redroid 1080×2400，隔离 0/90/180/270）。helper v4 受控 IME + 受签名权限保护的窄 Binder ContentProvider 已实现并在隔离 wx6 与 wx1–wx5 生产验证（非导出广播、令牌/文本经 stdin），关闭了“仅公开广播”缺口；整体方案仍需真实登录微信业务回归、跨 Android 版本、显示缩放/其它分辨率与 FBE 验证，helper 仍使用测试签名。
