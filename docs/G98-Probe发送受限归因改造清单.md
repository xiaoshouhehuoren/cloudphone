# G98 Probe 发送受限归因改造清单（A 方案）

范围：只改我们交付的 **g98 镜像里的 Probe（必要时 Agent）** 与 **redroid 镜像**。
channel 后端、前端页面不在本次范围——通道现有逻辑已经会把 failed 回执的 `error_code` 落成 `command.failure_code`，不需要改。

## 1. 要解决的问题

对方限制聊天时，微信本地落库但拿不到服务端回执。Probe 唯一成功判据是
`serverMsgId>0 && status==2 && isSend==1 && type==1`（Wechat8066ContactDirectory.java:345-347），
条件永不成立 → 15 秒后一律上报 `unknown` → 云端界面固定显示「结果待核查」，没有任何原因。

目标：把「确定失败」和「被拦截」变成 `failed` + 具体 error_code，让云端能归因、能结案。

## 2. 代码改动（已完成，XSHHR probe 模块）

| 文件 | 位置 | 改动 | 为什么 |
|---|---|---|---|
| ProbeCommandReporter.java | :21 / :33 | `noMessageCreated = "failed".equals(state) && localMsgId <= 0L` | 原来 failed 一律声称「没建消息」，通道对已有 local_msg_id 的命令会回 400（delivery_receipts.py:165），A 的回执会被全部拒收 |
| Wechat8066ContactDirectory.java | :156 | 新增 `readLatestSystemTip(database, talker, afterMsgId)`：查同会话 `type=10000` 且 `msgId>本次` 的最近一条系统提示 | 复用现有每秒轮询，不新增 hook |
| WechatRestrictionSignals.java（新） | 全文 31 行 | `classifyTip()`：账号级提示 → `wechat_account_restricted`；会话级提示 → `wechat_recipient_restricted` | 关键词集中一处，方便按现场样本增补 |
| ProbeCommandRuntime.java | :536-547 | 轮询里先查系统提示，命中即 `reportTextFailed(code)` + `outbound_text_stage=restricted` 日志 | 受限场景的主判定 |
| ProbeCommandRuntime.java | :549-556 / :584-596 | `classifyTextSendFailure()`：`status==5` → `wechat_send_failed`；`WECHAT_STATUS_SEND_FAILED` 常量可一键关闭 | 微信自己标了发送失败时立即失败，不等 15 秒 |
| ProbeCommandRuntime.java | :568-576 | 超时 unknown 细分：`status==2 && serverMsgId==0` → `wechat_server_ack_missing`，其余仍是 `wechat_persistence_timeout` | 云端能区分「写进去了但没回执」（疑似被限）和普通超时 |

判定顺序：已持久化 → 命中系统提示 → status==5 → 15 秒超时 unknown。

## 3. 回执语义（通道侧现有行为，不用改）

- 状态机允许 `local_created → failed`（state_machine.py:22），不需要改通道。
- failed 证据要求 `persisted=false` + `no_message_created`，且带 local_msg_id 时必须与命令一致（delivery_receipts.py:149-178）——这正是上表第 1 条要修的地方。
- failed/unknown 终态会把 `error_code`/`error_detail` 写进 `command.failure_code/failure_detail`（delivery_receipts.py:321-323），并记终态事件。

## 4. 代码之外还要做的（待办）

1. **版本号**：probe/AndroidManifest.xml:3-4 → `versionCode 2000036` / `versionName 1.11.15-rt-m3-probe`。
2. **构建脚本**：rtwork/build_v91_g98.py:153 的注释/产物名同步到 v92（脚本按 Manifest 取版本，改 Manifest 即可）。
3. **签名**：workphone.keystore，产物记录 sha256；与 v91（probe 1.11.14 / 2000035）并存以便回滚。
4. **板端热更**：`docker cp` 覆盖 `/system/product/app/WorkPhoneWechatProbe/WorkPhoneWechatProbe.apk` → `docker restart wx1` → 确认 `probe_hello_connected` 与版本号。
5. **固化镜像**：验证通过后重打 `13-fuxi-v8`（build_rt_v89_image.sh:73-74 的 COPY 路径）。

## 5. 验证计划

- 编译：`javac -encoding UTF-8 -source 8 -target 8 -cp rtwork/android-hidden.jar` + tests/rt-stub + 构建期 `ApkVersion` 桩；当前 exit 0。
- 现场（受限会话，如 bitfa）：发一条 → 期望日志
  `outbound_text_stage=restricted command_id=… error_code=wechat_recipient_restricted`；
  Agent 侧 `status=failed`；通道 `failure_code` 同名。
- 回归：正常会话仍 `server_acked`；不受限但慢的超时仍 `unknown`。
- 单测建议：`WechatRestrictionSignals.classifyTip` 关键词表；`classifyTextSendFailure` 的 null/2/5 边界。

## 6. 风险与回滚

- 系统提示关键词、`type=10000` 都是按微信惯例写的，**必须用一次受限现场样本核实**，否则等于没检测。
- `status==5` 是否为发送失败未核实；误报就把常量改成 `-1` 关闭该分支。
- 等待回执窗口内每秒多一次 DB 查询（仅十几秒，可接受）。
- 三个被改文件都留了 `*.bak_a1`；旧 Probe 包可随时回滚。

## 7. 现场取证（决定关键词表）

```sql
-- 容器内：会话最近 20 条，看受限时 message 行的 status/type/系统提示原文
select msgId,type,status,isSend,substr(content,1,120)
from message where talker='<wxid>' order by msgId desc limit 20;
```

再配合 `grep outbound_text_stage` 拿到超时那一刻的 `server_id_present/status/is_send/type`，
把真实文案补进 `WechatRestrictionSignals` 即可定稿。
