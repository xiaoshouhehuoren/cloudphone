# 搜狗屏内输入 / 停用外部文本注入：部署与验证记录

时间：2026-12-21 00:40（Asia/Shanghai）
范围：板端 `192.168.5.111` 的 `wx1`–`wx5`，以及公网网关 `sales-ck1.kuaihuoyun.com`。
目标：停用外部输入 helper/文本注入，保留 uinput 触摸与导航键；输入改由云手机屏幕内搜狗输入法完成。

## 代码变更

- `deploy/portal.html`：移除桌面输入条、IME 浮条、物理键盘透传；保留触控、滑动和导航键。页面不再调用 `/api/text`。
- `host/console3.board.py`：移除桌面文字输入和快捷键注入、`/m` 的键盘栏；WebSocket 旧 `a="x"` 文本消息直接忽略；`/api/text` 返回 410。旧 `type_text` 函数保留但不再对外可达。
- `deploy/ota_server.py`：`PORTAL_API_EXACT` 移除 `/api/text`，公网请求该路径返回 404。
- `host/uinput-bridge/uinput_systemd.py`：新增 `--no-clipboard-helper`；生成的 touchd drop-in 省略 `--clipboard-helper`、`--clipboard-token-file`、`--helper-apk`、`--client-dex`，只保留 uinput 后端、触摸/键盘设备和 ready-file。
- `host/uinput-bridge/console3-uinput-only.manifest.json`：同步最终 `console3.board.py` 的 SHA-256、字节数和行数（`30b4b589…` / 453588 / 8905）。
- `tests/portal_ime_focus_test.js`、`tests/test_uinput_systemd.py`：更新/补充针对“不注入文本”“无 helper 参数”的断言。

生产文件已核对为本地最终版本：板端 `/root/console3.py` = `30b4b589…`，`/srv/redroid/uinput_systemd.py` = `c75c7d1d…`；网关 `server.py` = `85455957…`、`portal.html` = `a7d57f5c…`。

## 板端：按 wx1 → wx2 → wx3 → wx4 → wx5 滚动

- 先停单个 `g98-wx-touchd@N`、清理该容器上旧外部文本 helper 残留、重新生成无 helper 参数的 drop-in，再启动；没有重启容器/整板，其他实例保持服务。`g98-dashboard` 在更新板端代码后重启一次。
- 最终各实例 touchd 均为 `active/running`，`NRestarts=0`，启动时间：wx1 23:43:56、wx2 00:07:02、wx3 00:10:33、wx4 00:13:15、wx5 00:15:51。
- 所有 `wxN.json` 为重新生成的状态（583 字节），`helper.installed_by_us=false`、`helper.preexisting=false`、`created_dirs=[]`；container_id 与当前容器一致，两个 uinput 节点（touch、keyboard）在线，ready 文件存在，127.0.0.1:1810N 端口开放。
- `g98-dashboard` 的五个 drop-in 已无 `G98_TOUCH_CLIPBOARD_HELPER=1`；线上进程环境和已加载配置也确认不再含该变量；`G98_TOUCH_BACKEND_BY_INSTANCE` 仍为 wx1–wx5 的 uinput。
- **恢复记录**：wx1 首次重启时发现保存的 provisioning 状态对应旧容器 ID，down 判定 stale 后清掉状态却留下旧 helper 包和文件，导致 up 拒绝覆盖。已停止该单元，对旧容器残留做哈希校验、备份后再清理（仅清本次 helper 的产品配置/包/客户端 dex/token，不碰业务数据），然后重新 up；该实例恢复后连续约 52 分钟稳定。wx2–wx5 的旧状态同样不被信任，逐实例在 stop 后、reset 前做文件级校验/备份/清理，再重新 provision，未再出现 stale 残留。

### 全实例最终只读审计（00:36:20）

| 实例 | 容器运行 | 默认 IME | 已启用 IME | texthelper 包 | 文本残留 | touchd |
|---|---|---|---|---|---|---|
| wx1 | true / boot_completed=1 | 搜狗 | LatinIME + 搜狗 | 已卸载（pm path rc=1） | dex、token、数据目录均不存在 | active，0 重启，18101 开放 |
| wx2 | true / boot_completed=1 | 搜狗 | LatinIME + 搜狗 | 已卸载（pm path rc=1） | 同上 | active，0 重启，18102 开放 |
| wx3 | true / boot_completed=1 | 搜狗 | LatinIME + 搜狗 | 已卸载（pm path rc=1） | 同上 | active，0 重启，18103 开放 |
| wx4 | true / boot_completed=1 | 搜狗 | LatinIME + 搜狗 | 已卸载（pm path rc=1） | 同上 | active，0 重启，18104 开放 |
| wx5 | true / boot_completed=1 | 搜狗 | LatinIME + 搜狗 | 已卸载（pm path rc=1） | 同上 | active，0 重启，18105 开放 |

五个 `systemctl cat g98-wx-touchd@N` 均不含四个 helper 参数。日志均显示 `provisioned wxN: nodes=2 configs=2 helper=absent`。

### 真实交互验证（均经 uinput 触摸/按键）

- **wx1**：HOME/唤醒后回桌面；点击搜索框，`/api/touch` 返回 `daemon:true` 且顶部变为 SearchActivity、当前输入法为搜狗、键盘显示；完成搜狗首次使用选择（拒绝联网条款，进基础打字模式）；用屏幕键盘点候选“啊”并提交，搜索框出现“啊”。`/api/text` 直接返回 410，操作前后截图字节完全一致（无注入）。
- **wx2**：首次启动遇到容器正在重启，报 `container wx2 is not booted`，等待 boot_completed=1 后成功启动，服务/触摸/按键全部通过。
- **wx2–wx5**：逐台验证 HOME 唤醒/回桌面、打开设置或搜索界面、点击搜索框后由 uinput 触摸打开搜索；wx3/wx4/wx5 再按 HOME 均返回 launcher。无黑屏异常（休眠时截图为 15580 字节黑屏，按 HOME 后正常亮屏，属预期休眠）。

## 公网网关：部署与 wx1 端到端

- 首次发布时网关重启后 1 秒内 health 端口还没就绪，部署脚本自动回滚，旧版本 hash 恢复且健康。随后把健康检查改为最多 20 次/秒轮询再重试，00:22:58 发布成功；`g98-ota-server`、`g98-board-tunnel`、nginx 均 active，health 200，`server` MainPID 341174、NRestarts=0。
- 公网 `POST /api/remote/new` 签发 wx1 门户链接成功（200，300 秒有效）→ `GET /r/<token>` 302 到 `/p`，Cookie 属性 `HttpOnly; SameSite=Lax; Max-Age=1800`；无 Cookie `/p` 为 403。
- 公网门户实测 `portal.html` 41122 字节：无 `kbar/kinp/imePill/fsKb` 节点、无 `/api/text`，仍有 `sendNavKey` 和 `pointerdown`；占位符已全部替换。
- 公网 WebSocket `GET /ws/input?name=wx1` 返回 **101 Switching Protocols**。发送旧格式遮罩文本帧 `{"a":"x","text":"GATEWAY_WS_MUST_NOT_INJECT"}` 后，板端 wx1 截图仍是空的 Google 搜索框与搜狗键盘（00:27→00:32 仅状态栏时钟变化），未出现注入文字。
- 公网允许的 `POST /api/key`（HOME，code=3）返回 `{"ok":true,"daemon":true}`，后续板端截图/顶部 Activity 回到 launcher，证明公网 uinput 按键链路正常。
- 公网 `POST /api/text` 返回 **404**（447 字节错误页）。
- 测试用一次性链接：第一会话验证后，第二次使用 token 再签发一会话，第三次请求返回 410 且服务端 token 清除；两个会话均 `/api/remote/revoke` → `revoked:true`，旧 Cookie `/p` 返回 403。最终网关 remote_state 的 `tokens=0, sessions=0`。

## 验证命令覆盖

- `python3 -m py_compile`：`host/console3.board.py`、`deploy/ota_server.py`、`host/uinput-bridge/uinput_systemd.py`、`host/uinput-bridge/uinput_provision.py` 全部通过。
- Node `tests/portal_ime_focus_test.js`：3/3 通过。
- WSL unittest：`test_uinput_systemd` 13/13、`test_touch_backend` 14/14、`test_uinput_console3_patch` 3/3 通过。
- 生产端到端与截图审计见上。**未重跑全量测试套件**（此前全量发现的环境性失败是 WSL 无 node 及一个作为脚本运行的独立 jpeg 测试被 unittest discover 误收，与本次改动无关）。

## 回滚资产 / 清理

- 板端代码与配置备份：`/var/backups/g98-sogou-only-20261220/`（含各实例原 drop-in、dashboard drop-in、旧 provisioning 状态备份等）。wx1–wx5 清理前的容器残留分别备份在 `/var/backups/g98-sogou-only-20261220/wxN-container-residuals/`（wx1 已验证 193/2676/6764/65 字节四件；后续实例同目录结构）。
- 网关最新回滚点：`/root/backup-g98-20261221-sogou-only/server.before.py`（sha `2be4e524…`）和 `portal.before.html`（sha `be17515e…`）；首次自动回滚备份为 `/root/backup-g98-20261220-sogou-only/`。
- 已清理本次在板端 `/tmp` 产生的 29 个探针/截图文件，以及网关 `/opt/workphone-ota/` 本次的 4 个 staging 副本和 `/tmp` 探针。保留回滚备份。
