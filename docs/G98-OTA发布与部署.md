# G98 OTA 发布与部署（g98-release.sh / g98-deploy.sh）

> 适用：G98 单板容器镜像（redroid-panthor-rt）与 wx 实例。规模 ≤3 台，**手动触发**，无自动更新器。
> 脚本位置：本仓库 `cloudphone/host/deploy/`（板子上在 `/root/`，已 chmod +x）。

## 1. 为什么是这套形态

- 真机 ROM（oneplus9）走 Android UpdateEngine + A/B 槽，G98 是「宿主 Linux + docker 容器」，A/B 槽不适用，改由 **镜像 tag** 承担版本粒度：
  `g98/redroid-panthor-rt:13-fuxi-vN` → 容器 `wxN` 用 `G98_IMAGE=<tag> /srv/redroid/wx-start.sh N` 启动。
- 所以「OTA 包」= `docker save | gzip` 出来的镜像 tar.gz；「应用层 OTA」= agent/probe APK 打在镜像层里（也可热更 docker cp，但重建容器会丢）。
- 发布端复用 prod 已有静态目录：`https://sales-ck1.kuaihuoyun.com/rom-ota/g98/{stable,rom}/`（server.py 已把 `/rom-ota/` 映射到 `/opt/workphone-ota`）。

## 2. 发布：g98-release.sh

```bash
# 板子上执行（镜像必须已 docker build 完成）
bash /root/g98-release.sh g98/redroid-panthor-rt:13-fuxi-v8 \
  --apps-dir /root/rt_v8src \
  --agent-version 1.15.11-rt-m3b --agent-code 2000039 \
  --probe-version 1.11.15-rt-m3-probe --probe-code 2000036 \
  --notes "v8: probe 1.11.15 受限归因"
```

流程：

1. 读 prod 现有 `g98/stable/manifest.json` 的 `sequence`，新 seq = 旧+1（必须递增，否则拒绝；`--sequence N` 可显式指定）。
2. `docker save <tag> | gzip -1` → `/srv/g98-ota/releases/<seq>/<safe-tag>.tar.gz`（1.88GB → 约 807MB，本机约 2 分钟）。
3. 写 `manifest.json`（schema `salespartner.g98/ota/v1`）：
   `sequence / version / device=g98 / channel=stable / rollback_tag（当前 wx1 镜像）/ image{tag,file,url,size,sha256,image_id} / notes / published_at`。
4. 可选 `apps.json`（`--apps-dir` + 版本参数；schema `salespartner.g98/apps/v1`，(signer_sha256) 固定 `d00e3da8…`，证书与 oneplus9 的 `d9cd88d5…` 严格分离）。
5. `scp` 到 prod：镜像与 APK → `/opt/workphone-ota/g98/rom/`，清单 → `/opt/workphone-ota/g98/stable/`。

常用开关：`--no-image`（只发 APK 清单）、`--no-upload`（只在本地生成，用于演练）、`--notes`。

## 3. 部署：g98-deploy.sh

```bash
bash /root/g98-deploy.sh --check        # 只跑健康检查，不动容器
bash /root/g98-deploy.sh --dry-run      # 打印将要做什么
bash /root/g98-deploy.sh --latest       # 读 prod manifest，切到线上版本
bash /root/g98-deploy.sh g98/redroid-panthor-rt:13-fuxi-v7   # 指定版本（回滚）
```

切换步骤（全自动，失败自动回滚）：

1. 目标 tag 本地不存在 → 经 prod LAN `ssh cat` 拉取（回退 https `curl -C -`），校验 `sha256` 后 `docker load`。
2. `docker stop/rm wx1` → 清 `/srv/redroid/wx1/dalvik-cache/arm64/system@product@app@WorkPhone*` → `G98_IMAGE=<tag> /srv/redroid/wx-start.sh 1`（保留 `/srv/redroid/wx1` 数据与 Agent 身份 XML）。
3. 健康门（默认 360s，`--health-timeout` 可调），全部满足才算过：
   `sys.boot_completed=1`、`system_server` 有 pid、`init.svc.vendor.camera-provider-2-4-legacy=running`、`com.tencent.mm` 有 pid、
   `/api/v1/instances/wx1/agent`（header `X-Cloudphone-Token`）里 `agent_version`/`probe_version` 非空、15s 后 `system_server` pid 未变。
4. 失败 → 用 `prev` tag 重启一次（同样过健康门）并记录 `result=rollback`。
5. 成功 → 写 `/etc/g98/ota-state.json`（`sequence/image_tag/deployed_at/previous_tag/history` 20 条），日志追加 `/var/log/g98-deploy.log`，并清理旧 tag 只留最近 3 个（`--keep`）。

## 4. 验收门（部署后建议手动跑一遍）

```bash
python3 /root/tests/verify_sensors.py
python3 /root/tests/verify_sensor_sync.py
python3 /root/tests/verify_api1_preview.py
python3 /root/tests/verify_camera_metadata.py
python3 /root/tests/verify_nv12_encoder.py
python3 /root/tests/verify_device_coherence.py --check-pm
python3 /root/tests/g98_health_check.py     # wx2–wx5 not running 属预期（当前只跑 wx1）
python3 /root/tests/verify_stream_timing.py /dev/video20 /root/facecap_wx1/fdv_266008364.mp4 40
```

流平滑门禁：`write_fps≥20`、`dup_ratio≤0.20`、`no_stall(gap_p95≤260ms)`、`publish_lag 5–800ms`；`gap_std` 仅 WARN（由手机端 40ms 分片节奏决定）。

## 5. 已验证的一次完整流水（2026-11-30）

| 步骤 | 结果 |
| --- | --- |
| 构建 v8 | `g98/redroid-panthor-rt:13-fuxi-v8` = `d9a4e46377a7`，1.88GB，19 步全过 |
| 发布 | sequence=1，tar.gz 807MB，sha256 `61c0315097c0…2210d` |
| 上传 prod | `/opt/workphone-ota/g98/{rom,stable}` 各文件就位 |
| 部署 | `g98-deploy.sh --latest` → health PASS → `DEPLOY_OK`，`/etc/g98/ota-state.json` result=ok |
| 版本核对 | probe `1.11.15-rt-m3-probe`(2000036)、agent `1.15.11-rt-m3b`(2000039)、`rt_mode=pure_rt_v2` |
| 验收 | 7 个 verify 全 PASS，流 `write_fps=25.73 / dup=0.039 / cap→write=89ms` |
| 业务 | `probe_hello_connected` → `wechat_logged_in=true`，微信 `LauncherUI` 在前台 |

## 6. 已知边界 / 待办

- **没有自动更新器**：G98 侧目前只有这两个脚本，开机不检查更新。要自动化就加 systemd timer 调 `g98-deploy.sh --latest`（同一套健康门与回滚逻辑复用）。
- `apps.json` 字段用 `min_sequence/max_sequence`；真机契约是 `min_rom_sequence/max_rom_sequence`。两边解析器不同，写 G98 更新器时按需改名或做双读。
- 镜像内目前没有内建构建标识（`/etc/g98-build.json`），版本核对靠 `docker inspect` 的 tag。要加就得改 Dockerfile 并重建。
- 回滚只回退镜像 tag 与容器重建，不处理「数据目录结构变更」。跨大版本升级前先 `rsync /srv/redroid/wx1` 备份。
- prod 磁盘需保留 3 个版本（约 2.4GB 压缩包）与 1 份线上 manifest。
