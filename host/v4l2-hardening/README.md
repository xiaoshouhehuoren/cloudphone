# V4L2 普通 App 权限加固

## 正式事实源

- 节点授权与自动相机接管：`../g98-camd-adopt.sh`、`../g98-camd-prep.sh`。
- API 相机回调：`../cloudphone_api.py`（名单锁采用有界等待，默认 30 秒，超时返回 `secure_list_lock_timeout`；自动化测试见 `test_api_lock.py`）。
- 本地无凭据一致性自检：`python3 verify_sources.py`（校验两模块 `SHA256SUMS`、`atmodem.rc`、`harden-vendor.sh`、`tmpfiles` 与锁路径）。
- 容器生产启动脚本：`../../build/wx-start.sh` 与 `wx-start.deployed.sh` 已收敛为字节级一致（SHA256 `0c214730…7891`），并同步至板端 `/srv/redroid/wx-start.sh`。
- tmpfiles：`../../deploy/tmpfiles-g98-video.conf`。该文件刻意不含主动 `z` 规则，禁止开机把节点重新写成 0666。
- 当前五实例的持久灰名单为板端 `/etc/g98/v4l2-secure-nodes`，每行一个 `wx1`…`wx5`；最终五节点全部列入。
- 正式源与锁版本哈希见 `SHA256SUMS`；在 `cloudphone/host/v4l2-hardening` 执行 `sha256sum -c SHA256SUMS`。

## 权限模型

列入名单的实例，其两个 `/dev/videoNN` 均为 `root:camera (0:1006) 0660`。相机 provider/cameraserver 已有 camera 补充组，宿主 camd 以 root 写帧；普通 `untrusted_app` 不在 GID 44/1006 中，因此无 CAMERA 权限不能直接 open V4L2 节点。

未列入名单的实例只在迁移/回滚时恢复原始兼容态 `root:44 0666`。生产最终态不应把灰名单为空或部分名单当作验收完成。

## 锁和生命周期

- `wx-start.sh` 与离线 loop 事务共用 `/run/g98-wx-lifecycle.lock`。
- prep、adopt、API 以及名单修改共用 `/run/g98-v4l2-secure-nodes.lock`，把“读取名单＋修改权限”放在同一临界区。
- 需要两把锁时顺序固定为生命周期锁→名单锁。回滚必须先在名单锁内把当前节点降级并原子移出名单，释放名单锁后再启动和 adopt，禁止反向等待。
- 不得绕过 `wx-start.sh` 直接以 `docker start` 作为生产冷启动；本项目的 pivot/APEX 使用 AUTOCLEAR loop，原始 unit 的 `docker rm -f` 本身不会清掉旧 loop。

## loop 清理器

`reset_wx_loops.py` 是无SSH凭据的板端辅助工具，只接受 `wx1`…`wx5`。先执行：

```bash
python3 reset_wx_loops.py wxN --dry-run
```

实际模式要求目标容器已经停止。它按 rootfs 的 `st_dev:ino`、连续 root＋13 APEX 代次以及全 `/proc` 的 mountinfo/fd 引用识别目标，逐次重扫并逐个 `losetup -d`；活动代次、其他实例、布局中间缺口或读取错误均闭锁。绝不按“loop 总数不是70”批量清理。

## 边界

本方案是DAC与daemon身份鉴权加固，不等于完整SELinux enforcing。现有 rootfs 的修改不自动改变基础Docker镜像；新建实例必须重新执行部署与验收。最终五节点证据见 `../../../docs/G98-AT与V4L2权限加固-20261212.md`。
