# riskcheck v127 最终五台报告摘要（2026-12-17 19:21 +08:00）

验证对象：生产 wx1–wx5，riskcheck versionCode 127 / versionName v127。原始脱敏导出与下表同目录 `wxN.json`，均为各自设备上的 App 导出文件。

| 实例 | 导出时间（+08:00） | score / verdict | RISK | OK | UNKNOWN | PASS | INFO |
|---|---|---|---|---:|---:|---:|---:|
| wx1 | 19:21:20 | 28 / 全局风险需复核 | 1（仅 `face.tee.attest`） | 157 | 14 | 4 | 23 |
| wx2 | 19:21:27 | 28 / 全局风险需复核 | 1（仅 `face.tee.attest`） | 156 | 15 | 4 | 23 |
| wx3 | 19:21:34 | 28 / 全局风险需复核 | 1（仅 `face.tee.attest`） | 156 | 15 | 4 | 23 |
| wx4 | 19:21:41 | 28 / 全局风险需复核 | 1（仅 `face.tee.attest`） | 156 | 15 | 4 | 23 |
| wx5 | 19:21:47 | 28 / 全局风险需复核 | 1（仅 `face.tee.attest`） | 156 | 15 | 4 | 23 |

- 五台唯一 HIGH RISK 都是 `face.tee.attest`；没有其他 HIGH/MEDIUM/LOW RISK。未做 TEE 硬件虚构。
- 关键复核项：`face.hiddenapi` OK、`face.data.crypto` OK、`hx.phys.disk.io` OK（五台一致）；`hx.inject.surface` 等其余原有 OK 未出现新 RISK。
- UNKNOWN 为 LOW/INFO 级的证据不足项（SELinux 状态、人类使用/息屏节奏、隐私域等），不是 RISK，也不计入 28 分；不将证据不足伪写为已检测通过。
- 首次 v127 扫描曾因版本仍写 v126、以及 `hx.phys.disk.io` 单次短窗采样与 `/dev/mapper/*` 识别缺口出现误报；修正并重打签名后得到上表。APK SHA-256：`30e703ca8c5a35786071252cbd884d063b3d757288c1b1616c2a790265fd0ea4`。
- 与 12-16 基线相比，`face.data.crypto` 不再报静态块源，`hx.phys.disk.io` 不再以单窗口误报静态磁盘，`face.hiddenapi` 已按活动进程真实反射结果判 OK。真实加密边界见 [G98-数据卷加密改造.md](../../G98-数据卷加密改造.md)。
