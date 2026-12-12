# G98 L2/L3 第二阶段：Zygote 原生 SELinux/seccomp

> 当前全栈状态与文档入口见 [G98 全栈改造总账](../../../docs/G98-全栈改造总账与当前状态-20261212.md)；本 README 专注第二阶段交付资产。

本目录保存 2026-12-11 至 2026-12-12 已在 wx1–wx5 验证的最终最小改动版本。方案保留 redroid 原 `/system/bin/init` 和系统 `libselinux.so`，只在两个 Zygote 服务中预载新增的原生 libselinux 与环境清理 guard。

## 文件

- `stage2_zygote_guard.rc`：最终 `init.zygote64_32.rc`，仅两个 LD_PRELOAD 值相对原 RC 改变。
- `bin/libselinux64.so`、`bin/libselinux32.so`：WSL AOSP 13 构建的原生双 ABI libselinux。
- `g98_preload_env.c`、`g98_preload_env.Android.bp`：constructor 中 `unsetenv("LD_PRELOAD")` 的 guard 源码。
- `bin/libg98_preload_env64.so`、`bin/libg98_preload_env32.so`：guard 双 ABI 构建，只有 libc/libm/libdl 依赖。
- `_stage2_gen_domain_permissive.py`：从板端原 CIL 生成过渡策略，不增加 allow，只给实际声明的进程域添加 typepermissive；运行前须通过环境变量 `G98_SSH_PASSWORD` 提供 SSH 密码。
- `sepolicy.domain_permissive`：实际部署的 617415B 候选策略，SHA256=`b2622dd5d803f4ae282796c2af1a7d798054d1c8e83aeaa76658a8a92c174e62`。
- `g98-load-selinux-stage2.sh`：持久化策略加载器，验证候选文件哈希后加载并设置宿主 enforce=1。
- `stage2_zygote_guard_install.sh`、`stage2_zygote_guard_rollback.sh`：wx5 原试验安装/回滚。
- `stage2_rollout_install.sh`、`stage2_rollout_rollback.sh`：wx1–wx4 串行推广使用的安装/独立回滚。
- `stage2_coldboot_rollback.sh` 与 `g98-stage2-coldboot-rollback.service/.timer`：仅用于冷启动验收的30分钟独立恢复；验收完成后必须撤防并禁用，不作为长期开机回滚任务保留。

## 固定哈希

| 文件 | SHA256 |
|---|---|
| stage2_zygote_guard.rc | 12c3acf3936b295338c7bf9db8da859837bae9de166ce5d73c6201d78b6710bb |
| bin/libselinux64.so | 96bd1b0c040322d60cb7d23a28c4b5222452f67c95e49a4c36cff999299be4a3 |
| bin/libselinux32.so | 763dac591f7f6e69953f53c4ac00d948eb53f35d2afba788ac6622b562dad234 |
| bin/libg98_preload_env64.so | 6a5c7b220bc12d1417d500de4d68d8efa7874a969331e1375c073f6bee1528f1 |
| bin/libg98_preload_env32.so | cf3526311fb1dad2f783009fc96db6362e887d4042f1999466947abf1af237dd |
| 候选策略 sepolicy.domain_permissive | b2622dd5d803f4ae282796c2af1a7d798054d1c8e83aeaa76658a8a92c174e62 |
| g98-load-selinux-stage2.sh | 23359f4e0e9696014d86363e07cd6e01e21209f377efd7a401fa9aee88b74eec |

2026-12-13 仓库修订尚未部署。原板端加载器 SHA256 为 fdb468358b73f0add74a1e5ad2f08f6130dfa849a37f11286b4b947da8535be8。新版缺少策略时返回失败，加载失败时尝试恢复原 enforce 值。安装和回滚脚本应配套使用，保留实例原有的自启设置。

候选策略为 617415 字节。原 init 与系统 libselinux 不得被这些安装脚本替换；安装器会校验原哈希。

## 重建 guard

在既有 WSL `/opt/aosp` 中，将 C 源和 Android.bp 放到 `system/core/g98_preload_env/`，然后：

```bash
source build/envsetup.sh
lunch aosp_arm64-userdebug
m libselinux libg98_preload_env
```

构建后必须重新核对 ELF 架构、依赖和哈希；哈希变化时同步更新安装器及验收 manifest，不得绕过哈希闸。

## 验收边界

- 成功判据不是容器内固定 bind 的 `getenforce` 文本，而是宿主真实 enforce=1，加上 system_server/App 的原始 `/proc/PID/attr/current`、`Seccomp=2`、`Seccomp_filters=1` 和双库 maps。
- guard 已映射后清理环境，因此普通 App fork 仍继承库与 GOT；新 exec 的子 shell 回到 stock libselinux 属预期，不是宿主 enforcing 失效。
- 32位审计 App 必须实际出现 app_process32、untrusted_app*、Seccomp=2 和32位双库映射。原系统对照同样存在 EGL_NOT_INITIALIZED/SIGABRT，该存活问题单独记录，不能误判为本阶段回归，也不能省略其他32位安全判据。
- 当前候选是全域 typepermissive 的过渡方案，用于取得真实域转换和 seccomp，不等于完整 SELinux enforcing 加固；后续收紧 untrusted_app 必须另行做兼容性试验。
- 已验证操作记录、失败方案及回滚位置见 `docs/G98-Phase3-只读镜像与原生内核-20261211.md`。

## 最终冷启动验收（2026-12-12）

- 第二次干净冷启动394.41秒后，wx1–wx5 全部 active、boot_completed=1；宿主候选617415字节、enforce=1、六服务 active、70 loops。
- 五台并行审计均 L1=100，face.sandbox/face.selinux.dom=OK，App 为 untrusted_app*、Seccomp=2/filters=1、双库映射且无linker错误；wx2 L2=18，其余 L2=0，五台 L3=56。
- 验收后独立新SSH复核通过，30分钟冷启动回滚timer已 stop+disable，最终 disabled/inactive。
- 证据：tmp/stage2_parallel_acceptance.log、tmp/stage2_final_unified_verify.log、tmp/live_wx1.json 至 tmp/live_wx5.json、tmp/com4_stage2_coldboot.log。
- 该次冷启动时 wx2 另有 hx.usage.human/hx.verdict；2026-12-12 10:44 已通过真实普通 App 前台切换和真实 I/O 复审转为 OK，wx2 L2=0。五台最终仅剩 face.tee.attest、face.data.crypto 两项 RISK，详见全栈总账。
- `SHA256SUMS` 可校验本目录的RC、双ABI库、候选策略和加载器。
