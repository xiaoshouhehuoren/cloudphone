# 微信朋友圈（SNS）能力可行性与微信 RT 只读实测（2026-12-20）

结论先行：

- **朋友圈“读取”有条件可行**：wx2 的 `/data/data/com.tencent.mm/MicroMsg/<hash>/SnsMicroMsg.db` 是可直接用只读 SQLite 打开的明文库，`SnsInfo` 有 11 条、7 个作者、时间跨 2022-09-18 至 2026-12-20；这证明朋友圈数据和读取入口真实存在。
- **现有 Agent/Probe/控制台没有朋友圈能力**：全仓没有 `SnsInfo` / `SnsObject` / `Moments` 实现，Binder v3 的 0–22 号事务也没有 SNS 对象。朋友圈不是现有聊天链路的简单扩展，需要新增 SNS 数据源。
- **“发朋友圈/评论/点赞/删”未验证、未实现，不属于本轮只读范围**：未对微信做任何发送或写入，也未调用朋友圈相关 UI。

本次只做只读检查，未发送消息、未加好友、未刷新朋友圈、未调用任何写接口。

## 1. 本轮实测基线

采样时间：2026-12-20 13:20–13:24 +08:00；`cloudphone` 在工作区 `586c334`（`fix(cloudphone): keep RTC streams alive in background`）之上。

| 实例 | 微信登录态 | 微信版本 | Agent enrollment | 容器/微信进程 | RT 探针 |
|---|---|---|---|---|---:|
| wx1 | `logged_in=true` | 8.0.79 / 3200 | `not_enrolled` | running / pid 2679 | `/data/local/g98/probe.apk` 不存在；只有 120 条 `SalesPartner-HookRuntime` 日志，0 条 `WorkPhoneReceiveProbe` |
| wx2 | `logged_in=true` | 8.0.79 / 3200 | `not_enrolled` | running / pid 7830 | probe.apk 168468B，md5 `79fe080c54cbf881a3b57af4a1a95ab9`；2047 条 HookRuntime 日志，探针为 degraded |
| wx3 | `logged_out` | 8.0.79 / 3200 | `not_enrolled` | running / pid 2396 | 未做探针详查 |
| wx4 | `logged_out` | 8.0.79 / 3200 | `not_enrolled` | running / pid 2438 | 未做探针详查 |
| wx5 | `logged_out` | 8.0.79 / 3200 | `not_enrolled` | running / pid 2433 | 未做探针详查 |

五台 Agent 均为 `agent_version 1.15.13-rt-m5`、`probe_version 1.11.17-rt-m5-probe`、`rt_mode pure_rt_v2`、`api_base=null`。wx1/wx2 的 `auth_info_key_prefs.xml` 有非空 `_auth_key`（长度 454/450）和 `server_id`；wx3–5 为 `logged_out`。

`/api/v1/health/check` 当前 `overall=FAIL`、`fail_count=2`、`warn_count=2`：`g98-cam-tunnel inactive`、`g98-facecap-wx1 inactive` 是既有告警；五台容器、boot_completed、微信 pid、相机与传感器检查为 PASS。

## 2. 朋友圈静态面与数据证据

### 2.1 APK 静态盘面

用 `apkanalyzer dex packages --defined-only` 分析微信 8.0.79 APK（结果 `wx8079_dex_packages.txt`）：

- `com.tencent.mm.plugin.sns`：**3589 classes / 13089 methods**。
- 主要子包：`plugin.sns.storage.AdLandingPagesStorage`(378)、`plugin.sns.ui.improve`(233)、`plugin.sns.ui.widget`(215)、`plugin.sns.ad.landingpage`(200)、`plugin.sns.ui.item`(129)、`plugin.sns.ad.widget`(125)、`plugin.sns.ui.listener`(64)、`plugin.sns.ui.wsfold`(62)。
- 已看到的关键类：`com.tencent.mm.plugin.sns.storage.SnsInfo`、`AdSnsInfo`；`ui.SnsCommentDetailUI`、`ui.SnsMsgUI`、`ui.SnsCommentFooter`、`ui.SnsMsgInteractionMgr`、`ui.improve.repository.SnsInfoImproveOnlineRepository`；`protocal.protobuf.TimeLineObject`。`SnsComment` 相关类 122 个、`SnsMsg` 6 个、`SnsObject` 2 个（关键词文件名统计）。这些是候选入口，不是已确认的可调用 API。

### 2.2 wx2 的 SNS 数据库确实可读（主要可行性证据）

从宿主机 `/srv/vmdata/wx2/data/com.tencent.mm/MicroMsg/d769ef035c739c86a5effb69efbd0195/SnsMicroMsg.db` 以 Python `sqlite3` 的 `mode=ro` 打开成功：368640 字节，mtime 2026-12-20 01:09:53，16 张表。

| 表 | wx2 行数 | 说明 |
|---|---:|---|
| `SnsInfo` | 11 | 7 个 distinct userName；createTime 1663490827→1797697419（2022-09-18 16:47:07→2026-12-20 00:23:39）；type (1×5, 3×4, 7×1, 28×1) |
| `SnsComment` | 0 | 表存在、当前无评论 |
| `SnsMedia` | 0 | 表存在、当前无媒体行 |
| `snsExtInfo3` | 5 | |
| `SnsWsFoldGroupDetail` | 4 | |
| `adsnsinfo` / `SnsCover` / `AdPullRecordsInfo` | 各 1 | |

wx1 同名库只有 159744 字节，`SnsInfo` 等主要表 0 行（与 wx1 无朋友圈缓存一致）。`SnsInfo` 的列可见 `snsId, userName, localFlag, createTime, type, content, attrBuf, postBuf ...`；`content` BLOB 内含可读文本/图片 URL（未做协议解码）。`SnsComment` 存在 `snsID,parentID,talker,createTime,type,isSend,curActionBuf,...` 等列。

重要边界：**`EnMicroMsg.db` 不可直接读**（wx1 用 `docker exec sqlite3` 退出 134 core dump；board host Python 打开返回 `DatabaseError('file is not a database')`），所以不能走“读聊天库顺便读 SNS”的捷径。SNS 库是单独可读的明文库。

### 2.3 RT 探针现状（这条路径要先修的坑）

- wx2：`SalesPartner-HookRuntime` 2047 条，其中 `WorkPhoneReceiveProbe roster_state=read_failed error=InvocationTargetException cause=SQLiteException message=no such table: rcontact (code 1, errno 0)` 1401 条；`probe_state=degraded_transient reason=full_roster_unavailable`、`binder_state=rebind_skipped reason=auth_required_roster`、`roster_state=submit_unavailable reason=binder_not_authenticated` 各 186 条。**探针已加载但通讯录库/授权链路失败。**
- wx1：`SalesPartner-HookRuntime` 120 条，但 `WorkPhoneReceiveProbe` 0 条；日志有 `package manager cannot see probe, trying staged copy`、`NameNotFoundException com.salespartner.workphone.wechatprobe`，且 `/data/local/g98/probe.apk` 不存在。**wx1 目前没有已加载探针的证据。**
- 因此“已经有别的可测微信能力可以马上端到端跑”要先排除这个前置故障；SNS 能力也不应被描述成“已可测”。

## 3. 建议的可行实现路径（分阶段）

**P0（低风险、建议先做）：只读朋友圈缓存数据源。**
1. Probe 新增 SNS 存储适配（目前只有 `plugin.sns.storage.SnsInfo` 等静态线索），在微信进程上下文用只读 SQLite 打开 `SnsMicroMsg.db`（或 host root 只读验证工具先行）。
2. 新增 raw SNS 对象（建议字段：`localId, snsId, userName, createTime, type, contentText, mediaRefs, commentCount`），不要放进现有聊天 `message` 对象；Binder v3 不能改 descriptor，只能用现有末尾兼容扩展或独立能力通道，具体协议需评审。
3. Agent 做归一化/过滤/去重，提供只读列表（按 createTime 降序、游标分页）和详情。验收：wx2 能稳定列出这 11 条，wx1 返回空；不从网络拉取、不执行任何写入。
4. 未解决：`content`/`attrBuf` 的 protobuf/XML 解码格式；`SnsInfo` 对应的完整业务字段需要进一步反编译确认；只覆盖本机已缓存时间线，不代表能拉远端最新。

**P1（中等）：受控刷新/互动只读。**
- 通过已授权 UI 自动化打开朋友圈页面触发缓存更新（需要人工操作授权），或从 `SnsComment` / `SnsMsgInteractionMgr` 等找到只读接口；先确认可读评论/点赞。当前 `SnsComment` 为 0 行，无法验证。

**P2（高风险，暂不实施）：发帖、评论、点赞、删除。**
- 需确认 `SnsCommentDetailUI`、`SnsMsgUI` 等入口对应后端请求/回调；涉及真实账号外发和不可逆副作用，必须取得明确逐项授权后另案评估。

## 4. 其他已有微信能力的只读基线（本轮未做写操作）

| 能力/检查 | 本轮结果 | 状态 |
|---|---|---|
| 微信进程、版本、登录态 | wx1/wx2 logged_in，wx3–5 logged_out；8.0.79/3200 | PASS（只读） |
| 账号凭据字段 | 有 `_auth_key`、`server_id`（不输出值） | PASS（字段存在） |
| RT Probe 加载 | wx2 degraded（见 2.3）；wx1 无 WorkPhoneReceiveProbe | BLOCKED / 有缺陷 |
| 联系人/通讯录读取 | wx2 报 `no such table: rcontact`；wx1 无探针 | BLOCKED（8.0.79 schema 不匹配） |
| 聊天历史/会话读取 | 无可用只读链路（EnMicroMsg.db 加密，且受限日志所示 Probe 已 degraded） | 未验证 |
| SNS 缓存读取 | wx2 SnsMicroMsg.db 可读，11 行 | PASS（只读） |
| 文本发送、媒体、加好友、备注、文件 | 会改变微信状态，本轮未执行 | 未测（需用户逐项授权） |

另：`g98-cam-tunnel inactive`、`g98-facecap-wx1 inactive` 是已有健康检查告警，与微信能力无关；五台容器均 running、boot_completed=1、微信 pid 存在。

## 5. 证据文件

- [`docs/evidence/wechat-rt-readonly-baseline-2026-12-20.txt`](evidence/wechat-rt-readonly-baseline-2026-12-20.txt)：本轮命令摘要、计数、SQLite 表结构和探针日志摘要（无 secret 原文）。
- 复现脚本（工作区临时、未入库）：`_wx_ro_metrics.sh`、`_wx_ro_health.sh`、`_wx_ro_hook_lines.sh`、`_wx_sns_analyze.py`（均在本地 `tmp/`）。
