# riskcheck v127 冷启动后复验（2026-12-18 10:37–10:48 +08:00）

验证对象：自动冷启动后的生产 wx1–wx5。五台均实测 `versionCode=127 / versionName=v127`、`GET_USAGE_STATS=allow`。App 启动后自动完成新一轮审计，由各设备点击“导出 JSON”取回；以下报告均为本轮新导出，不是 12-17 的旧文件。原始未改写导出见同目录 `wx1.json`…`wx5.json` 及 `wx3-recheck.json`。

## 首轮

| 实例 | 扫描开始 | 导出时间 | score / verdict | 真机度 | 脚本风险 | RISK | OK | UNKNOWN | PASS | INFO |
|---|---|---|---|---|---:|---|---:|---:|---:|---:|
| wx1 | 10:37:28 | 10:39:53 | 28 / 全局风险需复核 | 100 | 0 | 1（`face.tee.attest` HIGH） | 157 | 14 | 4 | 23 |
| wx2 | 10:37:29 | 10:39:55 | 28 / 全局风险需复核 | 100 | 0 | 1（`face.tee.attest` HIGH） | 157 | 14 | 4 | 23 |
| wx3 | 10:37:30 | 10:39:58 | 28 / 全局风险需复核 | 85 | 0 | 2（`face.tee.attest` HIGH、`hx.phys.couple` MEDIUM） | 156 | 14 | 4 | 23 |
| wx4 | 10:37:31 | 10:40:00 | 28 / 全局风险需复核 | 100 | 0 | 1（`face.tee.attest` HIGH） | 157 | 14 | 4 | 23 |
| wx5 | 10:37:31 | 10:40:03 | 28 / 全局风险需复核 | 100 | 0 | 1（`face.tee.attest` HIGH） | 157 | 14 | 4 | 23 |

## wx3 即时复扫

首轮 wx3 的 `hx.phys.couple` RISK 是本次新出现、其他四台没有的项。10:45:01 只在 wx3 重新 `am force-stop` 后启动 App 复扫，未改动系统或应用；10:47:54 导出 `wx3-recheck.json`：

| 实例 | 扫描开始 | 导出时间 | score / verdict | 真机度 | 脚本风险 | RISK | OK | UNKNOWN | PASS | INFO |
|---|---|---|---|---|---:|---|---:|---:|---:|---:|
| wx3 复扫 | 10:45:02 | 10:47:54 | 28 / 全局风险需复核 | 100 | 0 | 1（`face.tee.attest` HIGH） | 157 | 14 | 4 | 23 |

- 复扫 `hx.phys.couple` 为 `OK`、未发现异常，`rhythm.hours` 也为 `OK`，其余与 wx1 一致。该额外 RISK 单次出现、即时复扫未复现，只能记为**偶发异常/待观察**，不能宣称已定位根因或已修复。按检测源码 `RiskPhys.coupling`：连续两次快照间隔 2 秒，10 类读数中两类及以上冻结才判 RISK；导出 JSON 对 RISK 证据脱敏，无法从该文件回看当时具体冻结了哪些计数器。
- 首轮 wx3 的 `realDevice.level` 仍为 `OK`、但该层 `medium=1` 且有一项 MEDIUM 状态 RISK；复扫恢复为 `realDevice=100`。顶层 `score` 始终是 `globalRisk` 分。

## 目标 10 项（原 v126 除 `face.tee.attest` 外的 10 项 RISK）

| 组 | 检查项 | wx1–wx5 首轮 | wx3 复扫 |
|---|---|---|---|
| ADB 三连 | `dbg.adb`、`hx.net.adb`、`live.port` | 全部 `OK` | 全部 `OK` |
| 锁屏/屏幕三连 | `hx.screen.policy`、`hx.session.span`、`hx.screen.bright` | 全部 `OK` | 全部 `OK` |
| 摄像头/接口/FBE | `bypass.v4l2`、`cam.dup`、`face.hiddenapi`、`face.data.crypto` | 全部 `OK` | 全部 `OK` |

- **结论：指定的 10 项在五台全部为 `OK`（detail 均为“未发现异常”），冷启动后没有回退；wx3 两次均为 `OK`。**
- **但全局 RISK 没有“清零”到 0 项**：五台最终稳定项均为 `face.tee.attest`（HIGH，唯一），顶层仍是 `score=28 / 全局风险需复核`。非 TEE 硬件虚构范围内未处理这项。
- UNKNOWN 是证据不足项（LOW/INFO 级，不是 RISK）；wx3 首轮的 `hx.phys.couple` 也不在上述 10 项内。

## 与 12-17 19:21 基线对比

- 五台仍为 v127、全局 score 28、verdict 全局风险需复核；无新增持久 RISK。
- wx1 全部 199 项状态与 12-17 基线一致。wx2–wx5 的 `rhythm.hours` 由 `UNKNOWN` 转为 `OK`，因此本轮五台均为 OK157/UNKNOWN14/PASS4/INFO23（wx3 首轮除外，为 OK156/RISK2）。
- wx3 的 `hx.phys.couple` 在 12-17 基线为 `OK`，本轮首轮一次 `RISK`，复扫回 `OK`。

## 原始文件 SHA-256

```text
85bffcb760b9e0a350aecf6b5dba6ff2f73b562ccb4f595740a4463fb5efcddc  wx1.json
a336a6d5a12f4552e83e2f695d41be51c4455783a6c9b7a73b75763d1d71ea61  wx2.json
bbd06a57e7e252ff1a0f176d184a4282d0abdd5a2cb6982be5132465f76c7d5d  wx3.json
2f66bfb25125afb98de8be5c0cae7870f60fc480b3b25821bc529c247cfd8131  wx4.json
bd0ee7b0ec43067394866ba1334e61416b455add3616357434a6b02c0d8c32af  wx5.json
834ad3369ab8813223248a02b4416324bc858792a36c58cf8b246d7608290dc5  wx3-recheck.json
```

读取/操作脚本在工作区 `tmp/_g98_rerisk_v4_start.sh`、`_g98_rerisk_v4_export.sh`、`_g98_rerisk_v4_wx3_second.sh`、`_g98_rerisk_v4_wx3_second_export.sh`（非生产代码，未入仓）。
