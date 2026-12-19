# G98 新板子标准化接入 SOP（与 13-fuxi-v4 升级指南）

> 目标：以后每采购/上线一块新的 RK3588（G98）云手机主板，按本手册标准化入网，**15–20 分钟内**即可被 XSHHR 控制面纳管、具备公网低延迟远程控制+人脸核验能力以及最新纯 RT v89（Agent 1.15.10 + Probe 1.11.12）。

---

## 1. 新板子到货后，我们要做什么？（人工分配 vs 脚本自动）

每接入一块新板子，只需人工确定 **4 个唯一参数**，其余全部由脚本自动完成：

| 序号 | 人工分配参数 | 示例（第 2 块板） | 说明 |
|---|---|---|---|
| 1 | `BOARD_ID` | `g98-02` | 全局唯一板子编号（递增：`g98-01`, `g98-02`...） |
| 2 | `BACKEND_TUNNEL_PORT` | `19002` | 阿里云内网反向隧道端口（`172.18.0.1:19002` → 板子 `:8098`） |
| 3 | `PORTAL_TUNNEL_PORT` | `18890` | prod（`sales-ck1`）门户反代端口（多板门户路由时分配，当前单板为 `18889`） |
| 4 | `EGRESS_PROXIES` | 5 个独立住宅/机房代理 URL | 写入 `/etc/g98/egress.conf`，保证 5 台云手机 IP 隔离 |

> **关于公网门户多板扩展提醒**：当前 `prod`（`sales-ck1.kuaihuoyun.com`）的 `ota_server.py` 转发单条隧道 `127.0.0.1:18889`；第 2 块板上线前，只需在 `ota_server.py` 把单上游改成按 `board_id` 查表映射 `18889 / 18890 / ...`（签发 `/r/<token>` 时在 token 记录里附带 `board_id`），后端接口 `POST /api/v1/instances/{name}/portal-link` 契约完全不用变。

---

## 2. 新板子 6 步标准化上线流程

### 步骤 1：底包刷机与黄金镜像/灾备包导入
1. 刷入与基线一致的 Armbian 系统（`6.18.48-ophub`，见 [G98-生产基线版本表.md](G98-生产基线版本表.md)），确保已加载 `binder_linux`、`v4l2loopback`（12 路节点 `video20..31`）、`docker`（26.1.5+）。
2. 将灾备包与黄金镜像 `g98/redroid-panthor-rt:13-fuxi-v4` 导到新板子：
```bash
# 在已有基准板子打包一次黄金镜像（1.88GB，zstd 压缩后约 650MB）
docker save g98/redroid-panthor-rt:13-fuxi-v4 | zstd -T0 -o g98-redroid-13-fuxi-v4.tar.zst

# 在新板子导入镜像与宿主脚本
zstd -dc g98-redroid-13-fuxi-v4.tar.zst | docker load
tar -xzf g98_recovery_bundle_latest.tar.gz -C /
```

3. **搜狗输入法（所有云手机的强制默认输入法）**：每台新板和每个新容器（包括未来新增、重建或 reset 的 wxN）都必须安装、启用并作为系统默认输入法 `com.sohu.inputmethod.sogou/.SogouIME`，版本固定为 `20.21.1`（versionCode `2661`，APK SHA-256 `9340cff1a31c6a305d18b2c75e41e9f839def8735e11e116616b570742251d3b`）。
   - 资产由 `cloudphone/deploy/stage_sogou_ime.sh` 校验并暂存到 `/srv/redroid/apk/sogou.apk`；`deploy/install.sh` 会调用它，优先复用本板 `/root/apk/sogou.apk`（或 `deploy/apk/sogou.apk`），都不存在时从 GitHub Release `sogou-ime-20.21.1` 下载；**缺失或哈希不符会直接失败**，不能跳过。
   - `build/wx-start.sh` 的 `ensure_sogou_ime` 会在每次 `wxN` 启动/重建/reset 时幂等安装、`ime enable`、`ime set com.sohu.inputmethod.sogou/.SogouIME` 并回读 `default_input_method`；恢复包必须携带 `apks/sogou.apk`，恢复时复制到 `/srv/redroid/apk/sogou.apk`。`uinput_provision.py up` 也保持 helper enabled，但强制 Sogou 为默认（回滚/`down` 也优先恢复 Sogou）。
   - **默认必须是搜狗，受控文本仍走 G98 helper**：`default_input_method` 与 `dumpsys input_method` 的当前方法必须为 `com.sohu.inputmethod.sogou/.SogouIME`；`com.g98.texthelper/.G98InputMethodService` 只保持 enabled，由 `uinput_bridge.py` 在每次 `P/C` 提交窗口临时切换、等待绑定、在 `finally` 恢复并回读 Sogou。`wx-start.sh` 中设置 LatinIME 只是启动中间步骤，不是最终状态。首次在搜狗界面手动输入时，欢迎/隐私授权弹窗必须由用户自行选择，不能代用户点同意。

4. **MIUI 14 版本属性（所有 wxN 的强制基线）**：每台新板、新容器、重建或 simple/deep reset 后的 `wxN` 必须为 `ro.miui.ui.version.name=V140`、`ro.miui.ui.version.code=14`。新版 `build/wx-start.sh` 的 `ensure_rootfs_miui14_props` 会在容器 start/create 前幂等确保 locked rootfs 的 `/vendor/build.prop` 两键（首次缺失才离线挂盘追加并备份；冲突拒绝启动），boot 后用 `verify_running_miui14_props` 回读校验。**禁止绕过 `wx-start.sh` 直接 `docker start`** 来规避离线固化；也不能只依赖旧的 `host/g98-miui14-props.sh` 一次性修补。
   - 新板导入恢复包时必须使用含该逻辑的 `wx-start.sh`；console 的 reset 入口已统一调用它，并在初始化末尾对 uinput 实例重启 `g98-wx-touchd@N` 重新 provision，确保默认输入法是 Sogou、helper 仍 enabled。
   - 验收：`docker exec wxN getprop ro.miui.ui.version.name`=`V140`、`getprop ro.miui.ui.version.code`=`14`；`default_input_method` 为 `com.sohu.inputmethod.sogou/.SogouIME`。实现/证据见 `docs/G98-架构与验证.md`、`docs/evidence/miui14-props-auto-persist-2026-12-18.txt` 与 `docs/evidence/sogou-default-ime-2026-12-18.txt`。

### 步骤 2：为新板子生成全新独立设备身份与代理出口（红线）
> **严禁复用旧板子的 `/srv/redroid/wx-identities.conf`！** 每块新板子的 5 台云手机必须重新生成独立的 IMEI / Android ID / MAC / 序列号 / Wi-Fi BSSID，并在 `/etc/g98/egress.conf` 配置独立的 5 条代理出口。

### 步骤 3：板子侧一键初始化（`g98_onboard_board.sh`）
在新板子以 root 执行（以第 2 块板 `g98-02`、端口 `19002` 为例）：
```bash
bash /root/deploy/g98_onboard_board.sh \
  --board-id g98-02 \
  --tunnel-port 19002 \
  --aliyun-host sales.qlingtech.com
```
脚本自动完成：
- 生成本板独立 `/etc/g98/cloudphone.token`（64 位随机 hex，`0600`）
- 生成本板独立隧道密钥 `/root/.ssh/g98_backend_tunnel_ed25519`
- 写入 `/etc/g98/backend-tunnel.env`、`g98-backend-tunnel.service`、`g98-api.service`（注入 `G98_BOARD_ID=g98-02`）并启用
- 终端打印可直接复制的**阿里云登记命令**及本板 `api_base / api_token`。

### 步骤 4：阿里云侧登记新板子公钥（`aliyun_register_board.sh`）
在阿里云（`sales.qlingtech.com`）直接执行上一步打印的命令：
```bash
bash /opt/g98-ops/aliyun_register_board.sh \
  --board-id g98-02 \
  --tunnel-port 19002 \
  --pubkey "ssh-ed25519 AAAA... g98-02"
```
- 自动校验端口在 `19000..19999` 且未与其他板子冲突；
- 以 `restrict,port-forwarding,permitlisten="172.18.0.1:19002"` 幂等写入 `/home/g98tunnel/.ssh/authorized_keys`，**无需重启 sshd**，5 秒内自动建链。

### 步骤 5：拉起 5 台 `13-fuxi-v4` 云手机并一键验收
```bash
# 板子上按序创建 wx1..wx5
for i in 1 2 3 4 5; do
  G98_IMAGE=g98/redroid-panthor-rt:13-fuxi-v4 bash /srv/redroid/wx-start.sh "$i"
  bash /root/g98-netup.sh "wx$i"
done

# 板子本地健康检查（要求 fail=0）
python3 /root/tests/g98_health_check.py
python3 /root/tests/verify_api1_preview.py wx1
python3 /root/tests/verify_sensors.py wx1

# 所有实例都必须已装搜狗、已启用且为默认；G98 helper 必须仍在 enabled 列表中
for i in 1 2 3 4 5; do
  docker exec wx$i pm path com.sohu.inputmethod.sogou
  docker exec wx$i ime list -s | grep -Fx 'com.sohu.inputmethod.sogou/.SogouIME'
  docker exec wx$i ime list -s | grep -Fx 'com.g98.texthelper/.G98InputMethodService'
  test "$(docker exec wx$i settings get secure default_input_method | tr -d '\r')" = 'com.sohu.inputmethod.sogou/.SogouIME'
  docker exec wx$i dumpsys input_method | grep -m1 -E 'mCurMethodId=' | grep -Fq 'com.sohu.inputmethod.sogou/.SogouIME'
  test "$(docker exec wx$i getprop ro.miui.ui.version.name | tr -d '\r')" = 'V140'
  test "$(docker exec wx$i getprop ro.miui.ui.version.code | tr -d '\r')" = '14'
done

# 阿里云 XSHHR 容器内执行端到端冒烟（必须 SUMMARY: PASS）
docker exec sales-partner-1-0-12-gateway-1 python3 /tmp/smoke_backend_api.py \
  --base-url http://172.18.0.1:19002 \
  --token "<新板子 token>" \
  --instance wx1
```

### 步骤 6：录入 XSHHR 后台控制面
将 `(board_id=g98-02, api_base=http://172.18.0.1:19002, api_token=<token>)` 录入 XSHHR 后台板子池，由后台调用 `POST /api/v1/instances/{name}/agent/provision` 完成 5 台云手机的自动纳管。

---

## 3. 存量板子（`g98-01`）从 `13-fuxi-v3` 无损升级到 `13-fuxi-v4` 指南

`13-fuxi-v4` 已在 `wx5` 完成全量回归验证（Camera API1/Metadata、NV12 SoftAVCEnc、10 路传感器+实时同步、Device Coherence、纯 RT v89 `rt_status=boot_ok` + Probe `TS199-SR16K-B12` + Agent `1.15.10-rt-m3`，Camera provider 空闲 CPU `0.2%`），且使用与 `13-fuxi-v3` **完全一致的 `workphone.keystore` 签名**（SHA256 `07:EA:D9:75:...`）。

单台无损升级（保留 `/srv/redroid/wxN` 数据、微信登录态与 Agent 绑定凭据）：
```bash
N=2   # 逐台升级 wx2/wx3/wx4，最后在低峰期升级 wx1
rm -f /srv/redroid/wx${N}/dalvik-cache/arm64/system@product@app@WorkPhone*
docker rm -f wx${N}
G98_IMAGE=g98/redroid-panthor-rt:13-fuxi-v4 bash /srv/redroid/wx-start.sh ${N}
bash /root/g98-netup.sh wx${N}
python3 /root/tests/verify_api1_preview.py wx${N}
python3 /root/tests/verify_sensors.py wx${N}
```

> **秒级回滚**：只需将 `G98_IMAGE` 改回 `g98/redroid-panthor-rt:13-fuxi-v3` 并删掉上述 `WorkPhone*` dalvik-cache 重建容器即可。
