# 微信 8.0.79 朋友圈写能力静态分析（2026-12-21，WIP）

目标：在 Agent↔Probe 独立 SNS 通道上继续实现浏览、点赞、评论、发布、删除。
本文件记录静态反编译结论与真机验收状态；只有明确标注已验证的条目才表示已通过真实网络/落库确认。

> 当前 wx2 运行版本（2026-12-22）：Agent `1.15.36-rt-m28`（versionCode `2000065`）/ Probe `1.11.57-rt-m50-probe`（versionCode `2000084`）。相较 m24/m46 取消点赞验收，m25/m47 增加评论回复/删除通道；m26/m48 增加评论结果日志并完成评论删除真机验收；m27/m49 新增公开可见单图朋友圈发布通道并完成真机验收；m28/m50 新增公开可见视频朋友圈发布通道并完成真机验收。指定评论回复已于 21:36 对 Rosetta 的评论 `cid=1` 真机成功（`errType=0 errCode=0`，见文末）；此前回复 wx2 自己评论被服务端 `errType=4 errCode=-2` 拒绝。m23/m43 的 OpenIM 群成员兼容与昵称解析见聊天记录文档。

## 当前已完成

- Probe m20：`AgentCommandCallbackBinder` +29 只读查询，`WechatSnsSnapshotReader.snapshotJson(offset, limit)`，支持 0/20 默认页和 offset/limit 分页；新增 +31 文字评论 WIP。
- Agent m16：`CapabilityRuntime.readSnsSnapshot(offset, limit)`、`SnsCapabilitySnapshot`（含 offset/limit/hasMore）、`SnsCapabilityRuntime.browse()`、`ACTION_SNS_READ_SNAPSHOT` 的 `sns_offset`/`sns_limit` extras；新增 `ACTION_SNS_COMMENT` / `commentSnsPost` WIP。
- wx2 真机只读验证：早期 m14/m17 为 `state=ok posts=14 authors=7 text_posts=11 content_bytes=56264`，分页 offset=0/10/50 已验；m16/m20 重启后自检为 `state=ok sources=1 posts=26 authors=9 text_posts=15 content_bytes=72514`，后续评论测试须以实时 `SnsInfo` 目标为准。
- 只读提交：app `8a445c4`；cloudphone 文档 `4adad0b`。
- 点赞 WIP 提交：app `47f8509`；`wx2` 旧 m15/m19 在断网期间曾触发 `sns_like state=submitted queued=true`，`snsAsyncQueue.data` 有 3 条旧待发且 `likeFlag` 仍为 0。**仅凭 `queued=true` 不能证明服务端成功**。2026-12-21 用户恢复网络后，对同一目标重新执行点赞，微信 xlog 回执 `errType=0 errCode=0`，`likeFlag` 由 0 变为 1；详见下方“点赞真实网络回执”。
- 评论 WIP（2026-12-21）：Agent m16 `2000052 / 1.15.24-rt-m16`、Probe m20 `2000053 / 1.11.27-rt-m20-probe` 已构建并安装 wx2，wx1 未动；空文本无效请求自检返回 `sns_write_stage=rejected reason=invalid_sns_comment_request`；用不存在的 `sns_id=9223372036854775807` 走真实文本 Binder 探针返回 `sns_comment state=post_not_found`，证明 +31 事务与 `f2.l2` 查找可达且未调用 `h6.n`。两次自检后 `snsAsyncQueue.data` 未改变。随后用户 m32305 明确选择测试文案“测试一下”，已于 11:50:05 通过 wx2 真实提交一次评论并收到微信网络成功回执；详见下方“评论真实网络回执”。
- 2026-12-21 13:09 用户明确授权下，通过 wx2 微信 UI 手工完成一次纯文字私密发布真机验证（“测试发布”，仅自己可见）；该验证不经过 Agent/Probe 发布实现，证据见 `docs/evidence/sns-publish-ui-verification-2026-12-21.txt`。后续已实现并验收纯文字公开/私密、公开单图与公开单视频 Agent/Probe 发布（见文末）。
- 点赞回执只读字段（2026-12-21）：Probe m21 的 `WechatSnsSnapshotReader` 在只读查询中同时读取 `SnsInfo.likeFlag`，每条帖子 JSON 输出 `like_flag`、聚合输出 `liked_post_count`；Agent m17 的 `SnsCapabilitySnapshot` 解析并在日志摘要输出 `liked_posts`，仍不把正文/作者写入聚合日志。wx2 安装 Agent m17 / Probe m21 后自检 `liked_posts=0`，默认 read 和 offset 0/10/50 分页均 `state=ok` 且 `liked_posts=0`。该阶段只证明字段链路可用；后续真实点赞后同一快照读到 `liked_posts=1`，与数据库 `likeFlag=1` 和微信网络回执一致。证据见 `docs/evidence/sns-like-readback-m17-m21-2026-12-21.txt` 与 `docs/evidence/sns-like-network-success-m17-m21-2026-12-21.txt`。
- 取消点赞已完成真机验收（2026-12-22，Agent m24 / Probe m46）：新增 `ACTION_SNS_UNLIKE`、事务 `+35` 与 `WechatSnsWriter.unlikeJson`；wx2 对 Rosetta 帖子 `snsId=-3374282455202852185` 执行，xlog `NetSceneSnsObjectOp op:5`、scene 218 `errType:0 errCode:0`，随后 `likeFlag` 1→0、attrBuf 342→262 字节、`liked_posts` 1→0，详情页变为空心“♡ 赞”。详见文末“取消点赞实现与真机验收”与 `docs/evidence/sns-unlike-network-success-m24-m46-2026-12-22.txt`。
- 删除已完成真机验收（2026-12-21）：Agent m18 `1.15.26-rt-m18` (2000055) / Probe m22 `1.11.29-rt-m22-probe` (2000056) 新增 `ACTION_SNS_DELETE` 与独立事务 `+32`；`WechatSnsWriter.deleteJson` 先 `m4.c(snsId)` 登记待删队列，再构造 `r2(snsId, 1)` 提交 `mmsnsobjectop`。wx2 对一条临时私密帖（`deletetestd`，`snsId=-3365382389022125401`）执行一次，xlog `errType=0 errCode=0`、`SnsInfoStorage delete`，数据库该行删除、全文 `deletetest` 0 行；wx1 未动。证据见 `docs/evidence/sns-delete-network-success-m18-m22-2026-12-21.txt` 与 before/after 截图。

## 静态反编译产物

- 原始 dex：WSL `/tmp/wxdex/classes12.dex`（SNS 主实现）、`classes13.dex`、`classes5.dex`。
- 本次反编译：`/tmp/sns12smali/`（classes12.dex 全量）。
- 类清单：`.tmp/wx8079_dex_packages.txt`（apkanalyzer 全量，约 120MB）。

## 写能力候选入口

### 发布

- `com.tencent.mm.plugin.sns.ui.SnsUploadUI`（46 methods / 30,801 bytes）
  - 引用最多的 SNS model：`model.y7`（23 次）、`model.p4`（12 次）、`storage.c2`（6 次）、`model.i8`（4 次）。
  - 有 `Ksnsupload_appid`、`Ksnsupload_type`、`Ksnsupload_canvas_info`、`Ksnsupload_source`、`sns_upload_is_cancel_save_draft` 等 Intent/上报键；说明发布走 UI + 大量图片/草稿/上报逻辑。
  - 辅助类：`SnsUploadSayFooter`、`SnsUploadV2SayFooter`、`AbsSnsUploadSayFooter`、`SnsUploadV2EditText`、`SnsUploadConfigView`、`SnsUploadUI$14`（1290 bytes）、`SnsUploadUI$8` 等。
- 网络层已定位：
  - `com.tencent.mm.plugin.sns.model.s2` = `NetSceneSnsPost`，CGI `/cgi-bin/micromsg-bin/mmsnspost`；构造函数有 18 个参数（文字、可见范围、`TimeLineObject`、媒体列表、位置等）。
  - `com.tencent.mm.plugin.sns.model.p3` = 上传场景，CGI `/cgi-bin/micromsg-bin/mmsnsupload`，负责图片/媒体上传（`doScene`、`cancel`、`securityVerificationChecked`）。
  - 另外同包还有 `/cgi-bin/micromsg-bin/mmsnstimeline`、`/mmsnssync`、`/mmsnsbatchobjectdetail` 等时间线/同步接口。
- 结论：发布不是单个静态方法可安全调用；需要理解 `model.y7`/`model.p4` 的加密上传、CDN、草稿、隐私可见范围与风控。未找到可复用的稳定外部 API。
- 2026-12-21 对 classes12 全量反编译复核：`NetSceneSnsPost`（`model.s2`）在本 dex 中唯一的直接构造调用位于 `model/y7.smali:3272`；`y7` 以 `TimeLineObject`、`bs4` 上传状态、`SnsInfo.localid` 等 18 个实参组装请求，并交给 `pp0.x.b.s1.g(s2)` 入网。调用前需要已准备好的 `SnsInfo`、内容对象和本地发布状态，不能像文字评论那样从空上下文安全构造单次请求。该结论为 2026-12-21 初查；后续已通过 `SnsUploadUI` Flow 实现文字、公开单图和公开单视频发布并验收，见文末。
- 2026-12-21 继续追踪 `y7` 发布入口：`y7.a(y7,SnsInfo)`（`y7.smali:161`）是私有静态 `startPost`，唯一调用者是上传队列 `model/b8.run`（`b8.smali:680`）。它先从 `SnsInfo.getPostBuf()` 反序列化 `nd5.bs4`，把尝试次数 `n` 加一并经 `f2.C5(localid,SnsInfo)` 写回；随后做 `isTimeLimit` 检查，并进入 `canPost` 读取 `SnsInfo.getTimeLine().ContentObj.e`（内容样式）及各媒体/草稿状态，最后才构造 `s2`。因此发布必须由合法的本地 `SnsInfo`、`postBuf`、`TimeLineObject.ContentObj` 和上传队列驱动；直接反射调用 `s2` 或 `y7.a` 会绕过上传状态机，不能作为 Agent 的发布实现。当前仍无可安全复用的发布入口。

### 评论

- `com.tencent.mm.plugin.sns.ui.SnsCommentFooter`（83 methods / 16,849 bytes）
  - 入口 `public static J(Context,Object,boolean,String,int,String,long)`；内部引用 `ja6.f0`、`fk4.a`、`tu5.i`、`SnsCmt...` 表情/图片评论组件。
  - 大量代码是表情键盘、IME 能力、图片评论选择，真正的提交逻辑继续下沉到 obfuscated 类。
- `SnsCommentDetailUI`、`SnsCommentUI`、`SnsCommentFooter`、`SnsCommentDetailUI$CommentListAdapter` 等负责列表/输入 UI。
- 网络层已定位：`com.tencent.mm.plugin.sns.model.o2` = `NetSceneSnsComment`，CGI `/cgi-bin/micromsg-bin/mmsnscomment`，构造为 `(nd5.qi6, String, int)`；管理/重试类为 `model.h6`、`model.m4`，它们会创建并提交 `o2`。还有 `mmsnsadcomment`（广告评论）。
- smali 请求字段（`/tmp/sns12smali/com/tencent/mm/plugin/sns/model/o2.smali:32-326`）：构造器创建 `modelbase.l`，请求为 `nd5.kj6`、响应为 `nd5.lj6`，路径 `/cgi-bin/micromsg-bin/mmsnscomment`，`modelbase.l` 的 scene/type/version 字段为 `0xd5 / 0x64 / 0x3b9aca64`；`kj6.d` 写 `nd5.qi6` feed/comment 上下文，`kj6.e` 写第二个 String 参数（评论正文），`o2.e` 也保存该正文，`o2.g=qi6`、`o2.f=qi6.f.pi6.h`（评论目标关联字段）、`o2.n=第三个 int`。`kj6.i` 写 `buildClientCtxReportBuffer` 生成的客户端上下文字符串，`kj6.g` 写 `SnsCopyStateSave/data.a1.i()` 派生的粘贴状态串，`kj6.f` 初始化为 `nd5.y46`（响应 SnsObject 在 `doScene/onGYNetEnd` 填写），`o2.m` 保存响应 `SnsObject`，`o2.i` 为 `SnsInfo`。第三个 int 在构造上下文中只映射为 `comment_scene` 上报值（0→1、1→2、否则 0），实际业务语义仍需继续追踪调用点。
- 调用点：`model/h6.smali` 853-855、1636-1638、2116-2118 与 `model/m4.smali` 1106-1114、1732-1740 均 `new o2` 后构造 `(qi6, String, int)`；尚未把这四处映射到具体 UI 触发者和 reply-to 结构。
- 结论：需继续跟踪 `SnsCommentFooter` 的 `vg`/`tu` 回调与 `SnsComment` 存储变更，区分普通文本评论与图片/表情评论。

### 点赞

- `SnsLikesTextView` 主要是渲染（`setLikedList`、`setCollapseibleLikeMap`、`setLikedTextTouchListener`、`setOpClickListener`）。
- `SnsLikesTextView` 自身不包含提交网络请求的明确方法；点赞动作在列表 item 的点击监听器（`SnsTimelineImgBottomBar`、`ImproveSnsTimelineUI` 等）里。
- 旧结论已证伪：`ui/listener/f.smali` 的 `r2 op=4/op=6` 是普通评论/取消操作链路，保留既有 8.0.79 实现时不能当作普通点赞的 op 使用。`r2` 仍为 `NetSceneSnsObjectOp`（`/cgi-bin/micromsg-bin/mmsnsobjectop`）。
- 8.0.79 普通点赞实际入口：`ui` 点赞监听经 `model.h6.m(SnsInfo, 1, null, 0)` 到 `h6.n(info,1,fk4a,null,returnResult,0,0)`；`m4.b` 识别 `type=1` 后把请求加入本机 `cj4/j.d` 异步队列并写 `snsAsyncQueue.data`，`h6.n` 直接提交 `model.o2=NetSceneSnsComment`（`/cgi-bin/micromsg-bin/mmsnscomment`）或广告分支 `j2`。`h6.m` 的末位 false 会让 `h6.n` 无条件返回 null，不能据此判失败；当前 Probe 改调 `h6.n(..., returnResult=true, 0, 0)`，用非空 `jj6` 判“已入队”。
- 当前 Probe `WechatSnsWriter.likeJson` 反射调用 `p4.gk()`→`f2.l2(snsId)`→`h6.n(info,1,null,null,true,0,0)`；Agent 增 `ACTION_SNS_LIKE` / `CapabilityRuntime.likeSnsPost` / 回调事务 `+30`。wx2 实机只读对照目标 `wair56` / `sns_id=-3374282455202852185`，点赞前 `likeFlag=0`。
- 下一步：真实点赞已在用户恢复网络后验证成功（见下）；`snsAsyncQueue.data` 的 3 条断网期间旧失败记录已备份并清理。评论已按用户指定文案“测试一下”完成真实网络回执验证；删除已另行实现并验收（见下）；纯文字仅自己可见/公开可见发布已通过 Agent m22 / Probe m32/m33 实测；公开单图发布已通过 Agent m27 / Probe m49 实测（见下）；公开单视频发布已通过 Agent m28 / Probe m50 实测（见文末）。

## 风险与下一步

- 写操作会改变真实微信账号数据（点赞/评论/发布不可静默回滚），在真机执行前必须得到用户明确授权并指定测试账号/朋友圈内容/文案。
- 发布还涉及图片/视频上传与隐私范围，建议先做只读浏览分页，再做点赞（单一动作），最后评论、发布。
- 浏览分页已实现（Agent m14 / Probe m17）：`+29` 事务仍先传 protocol=3，若 `dataAvail()>0` 再读 `offset`、`limit`（默认 0/20，limit 限制 1..20）；Probe 按 `ORDER BY createTime DESC, rowid DESC` 跳过 offset 后取 limit，返回 `offset/limit/has_more/returned_posts/total_posts`，保留总条数上限 5000、单页 20、单页正文 96KiB；旧调用不带额外字段仍走第 0 页。
- Agent 侧已新增 `readSnsSnapshot(offset, limit)` 重载和 `SnsCapabilitySnapshot.offset/limit/hasMore` 字段；`ACTION_SNS_READ_SNAPSHOT` 用 `sns_offset`/`sns_limit` extra 触发浏览页，默认仍记录原 `stage=read` 聚合日志，非默认分页记录 `stage=browse`；`WorkPhoneAgentService` 只允许单线程 SNS 读取。
- 已构建并真机验证：Agent `1.15.22-rt-m14` versionCode 2000050 unsigned sha256 `c1ac21...` signed `8ed68c...`；Probe `1.11.24-rt-m17-probe` versionCode 2000050 unsigned `2cf72e...` signed `50848d...`；签名证书 `07ead975...`；契约测试通过。
- wx2 真机验证（2026-12-20 20:41–20:42，wx1 保持 m13/m16 未动）：重装 Agent m14 + Probe m17 并重启，`probe_state=ready version=1.11.24-rt-m17-probe`，`sns_snapshot_selfcheck state=ok sources=1 posts=14 authors=7 text_posts=11 content_bytes=56264`。默认 `ACTION_SNS_READ_SNAPSHOT`：`stage=read returned_posts=14 total_posts=14 offset=0 limit=20 has_more=false truncated=false`；extras `offset=0 limit=5`：`stage=browse returned_posts=5 has_more=true truncated=true`；`offset=10 limit=5`：`returned_posts=4 has_more=false truncated=false`；`offset=50 limit=5`：`returned_posts=0 total_posts=14 has_more=false`。触发后 Agent `1.15.22-rt-m14`、Probe m17、微信进程仍在，无 FATAL；wx1 未改动。证据见 `docs/evidence/sns-capability-pagination-m14-m17-2026-12-20.txt`。
- 下一步：
  1. 在 `SnsUploadUI` / `SnsCommentFooter` / `ImproveSnsTimelineUI` 调用点映射 `h6`/`m4`/`r2` 的具体触发参数（尤其是评论 reply-to 与发布媒体/可见范围）；
  2. 现状：只读分页已可用；浏览原始正文经认证 Binder 返回但 Agent 尚未输出给调用方，写操作仍无 Agent 命令/确认/幂等/审计通道；
  3. 设计写操作 Agent 命令通道（确认、幂等、结果回执、审计），获得用户指定账号/朋友圈/文案授权后先在 wx2 实施单一步骤验证。

## wx2 目标联系人确认（2026-12-20）

- 用户明确授权仅使用 wx2 的联系人 Rosetta（朋友圈界面显示名 `Rosetta`）测试其朋友圈操作；不得操作缓存里的其他七位作者。
- 通过临时本机诊断（仅在 wx2 安装后已还原）对齐 wx2 加密通讯录与微信号：显示名/昵称 `Rosetta` → `wechatUsername=wair56`，资料页同时显示微信号 `wair56`、昵称 `Rosetta`（浙江杭州）。
- 打开该联系人相册后，微信本地 `SnsMicroMsg.db` 快照更新为 25 条、8 个作者，其中 `wair56` 11 条；8 位作者含 `wair56`、`wxid_1lxq9djn37g922`、`lamwill`、`wxid_cwm1m5qkp1621`、`wxid_5kglzdh9hd9k22`、`wxid_6eg7mpu3hmja22`、`wxid_hytw4mbigkmy22`、`wxid_ltt63v8nwltx21`。写测试必须先按 `user_name = wair56` 定位目标，再按 `sns_id` 精确指定帖子。
- 授权时 wx2 的 `SnsInfo` 11 条 `wair56` 帖子 `likeFlag` 均为 0、评论数均为 0；最新一条 `sns_id=-3374282455202852185`（`create_time=1796777441`，12 月 9 日）。2026-12-21 10:53 已对这条目标执行一次真实点赞并收到微信网络成功回执；11:50 按用户指定文案“测试一下”执行一次真实评论并收到微信网络成功回执，评论已写入目标 `SnsInfo.attrBuf`；13:09 通过微信 UI 手工完成一次仅自己可见的“测试发布”纯文字发布，详见“发布 UI 手工验证”。
- 临时 Agent `1.15.23-rt-m15` 仅用于本机只读别名定位，现已从备份恢复 wx2 到 `1.15.22-rt-m14`（Probe 保持 `1.11.24-rt-m17-probe`），app 工作区已还原为干净的 `d234619`；wx1 未改动（`m13/m16`）。正式写能力实现前不得重新安装该诊断版本。

## 点赞真实网络回执（2026-12-21）

- 用户恢复 wx2 网络后（10:45 左右，wlan0 有默认路由且 `ping 223.5.5.5` 0% 丢包），于 10:53:42 通过 wx2 Agent m17 / Probe m21 对 `wair56` 的目标 `sns_id=-3374282455202852185` 重新触发点赞。
- 微信 xlog 记录：10:53:42.849 `NetSceneSnsComment` `type:1` 提交（`from wx2 account to wair56`），请求进入 `model.o2` / scene 213 / CGI `mmsnscomment`；10:53:43.516 `onGYNetEnd netId:0, type:213, errType:0, errCode:0, isCancel:false`；10:53:43.519 `NetSceneSnsComment ... errType:0 errCode:0 errMsg:null`；10:53:43.578 `SnsInfoStorageLogic ... ext flag -3374282455202852185 extflag 1`。这是微信网络层的成功回执，不是仅本地入队。
- 对照结果：10:52 触发前 `SnsInfo` 目标 `likeFlag=0`，只读快照 `liked_posts=0`；10:54 及之后目标 `likeFlag=1`，默认 read 与 offset 0/10/50 分页均 `state=ok`、`liked_posts=1`。目标 `SnsComment` 仍为 0 条，未发送评论。
- 遗留队列已清理：11:35 在停止微信后备份 `snsAsyncQueue.data`（63B，3 条旧失败记录，备份后缀 `.g98-before-clear-20261221-1133`），将队列文件清为 0B 并重启微信；11:38 只读验证 `liked_posts=1` 仍保留，11:39 打开朋友圈截图不再出现“点赞未发送”提示。10:59 的旧提示对应 `SnsPostActionFailedHandler errorComment ... opTime=1797781995/1797782140/1797782620`，早于本次 10:53 的成功请求；不得把旧队列提示误判为本次点赞失败。
- 证据文件：`docs/evidence/sns-like-network-success-m17-m21-2026-12-21.txt`。

## 评论 WIP（2026-12-21）

- Agent 新增独立动作 `com.salespartner.workphone.agent.action.SNS_COMMENT`，extras 为 `--el sns_id <long>`、`--es sns_text <text>`；`CapabilityRuntime.commentSnsPost(long, String)` 走 Probe 回调事务 `+31`：`interface token + protocol=3 + long snsId + String text`。`WorkPhoneAgentService` 用既有 `snsWriteThread` 串行化点赞与评论，日志只记录 `text_length`，不打印正文。
- Probe `WechatSnsWriter.commentJson` 在微信主线程调用 `p4.gk()->f2.l2(snsId)` 取 `SnsInfo`，反射 `fk4.a` 无参构造并设置 public `d=正文`、`e=0`（文本），再调 `h6.n(info, 2, fk4.a, null, true, 0, 0)`；`queued = 非空 jj6`。只证明微信接受入队，不证明服务端发布；图片/表情评论、广告类型 8/0x10 未实现；评论删除和回复指定评论已分别接入 `SNS_DELETE_COMMENT`/`SNS_REPLY_COMMENT`（见文末 m26/m48 验收：删除成功、回复已于 21:36 对 Rosetta 评论成功；早前回复自己评论被拒）；帖子删除已另行实现并验证（见下）。
- 构建/签名/安装证据见 `docs/evidence/sns-comment-wip-m16-m20-2026-12-21.txt`；签名证书 `07ead975...`。该版本为 WIP，不应被当作生产验收。
- 离线契约回归 `android/common/tests/agent_probe_contract_test.py` 已覆盖 +30/+31、`ACTION_SNS_LIKE`/`ACTION_SNS_COMMENT`、`likeSnsPost`/`commentSnsPost` 签名、Probe 分支、`fk4.a` 调用、`text_length` 审计字段及“不记录评论正文”约束（提交 `a82bed2`）。

## 评论真实网络回执（2026-12-21）

- 用户通过选项明确提供测试文案“测试一下”（m32305）；仅对 wx2 的目标 Rosetta（`wair56`）帖子 `sns_id=-3374282455202852185`（rowid 15）提交一次，未对其他帖子/账号执行。
- 触发前：目标 `SnsInfo.attrBuf` 248 字节、`likeFlag=1`、`SnsComment` 表 0 行。11:50:05 经 Agent m17 / Probe m21 的 `ACTION_SNS_COMMENT` 提交；Agent 日志 `sns_comment state=submitted ... text_length=4`，Probe 日志 `sns_write_comment stage=result ... state=submitted queued=true`，`snsAsyncQueue.data` 保持 0 字节。
- 微信 xlog：11:50:05.617 `NetSceneSnsComment from:wxid_6eg7mpu3hmja22 to:wair56 type:2`，请求进入 `model.o2` / scene 213 / CGI `mmsnscomment`；11:50:06.420 `RemoteOnGYNetEnd ... type:213, errType:0, errCode:0, isCancel:false`；11:50:06.421 `NetSceneSnsComment ... errCode: 0`；11:50:06.470 `snsComment:15072461618506699431 1 1`；11:50:06.479 `SnsInfoStorageLogic hasChange id:15072461618506699431 listSize 1`；11:50:06.572 `SnsCommentSceneEnd ... errType:0, errCode:0`。
- 落库对照：目标 `SnsInfo.attrBuf` 由 248 字节增至 342 字节，UTF-8 评论正文“测试一下”位于 attrBuf 偏移 174；`localFlag=2`、`likeFlag=1`。`SnsComment` 独立表仍为 0 行，说明 8.0.79 本次把新评论合并进 `SnsInfo.attrBuf` 的评论列表而不是写入该表。重启微信（pid 28168）后同样验证。
- 11:50 触发后只读快照曾仍读到旧缓存；12:09 重新打开 Rosetta 相册触发刷新后，12:13/12:20 数据库确认评论存在。重启后 12:20:25 只读快照 `state=ok total_posts=30 authors=10 text_posts=19 liked_posts=1 content_bytes=90872`，`snsAsyncQueue.data` 未新增记录。
- 证据文件：`docs/evidence/sns-comment-network-success-m17-m21-2026-12-21.txt`。

## 帖子删除实现与真机验收（2026-12-21）

- 用户要求测试删除（m33213–m33214、m33471）。Agent 新增 `ACTION_SNS_DELETE`，extra `sns_id`；`CapabilityRuntime.deleteSnsPost(long)` 经 Probe 回调事务 `+32`（interface token + protocol=3 + long snsId）调用 `WechatSnsWriter.deleteJson`。Agent 仍用 `snsWriteThread` 串行化 SNS 写操作，日志不输出帖子正文。
- Probe `WechatSnsWriter.deleteJson` 在微信主线程按 `p4.gk()->f2.l2(snsId)` 取 `SnsInfo`；对 `isWaitPost`/`isDieItem` 的帖子返回 `post_not_deletable`；否则按 8.0.79 删除 UI 路径调用 `m4.c(snsId)` 登记本地待删队列，并构造 `r2(snsId, 1)` 经 `pp0.i1.q().b` 队列提交 `mmsnsobjectop`（op1）。`queued=true` 只表示微信接受本地/网络队列，必须另查 xlog 和数据库确认服务端成功。
- wx2 验证：Agent `1.15.26-rt-m18` (2000055) / Probe `1.11.29-rt-m22-probe` (2000056)；先在 wx2 微信 UI 手工发表一条仅自己可见的临时文字帖 `deletetestd`（snsId=-3365382389022125401，rowid=32，createTime=1797838410），15:35:03 通过 `ACTION_SNS_DELETE` 删除一次。Agent/Probe 日志 `state=submitted queued=true submitted=true`；xlog `NetSceneSnsObjectOp snsId:... op:1`、`onGYNetEnd type:218 errType:0 errCode:0`、`SnsInfoStorage delete snsId:...`；`SnsInfo` 总数 33→32、目标行不存在、全文 `deletetest` 0 行；wx1 未改动。
- 离线契约回归已覆盖 `+32`、`ACTION_SNS_DELETE`、`deleteSnsPost`/`deleteJson` 及 `m4.c`/`r2(snsId,1)` 调用（`agent_probe_contract_test.py` PASS）。证据：`docs/evidence/sns-delete-network-success-m18-m22-2026-12-21.txt`、`docs/evidence/sns-delete-before-private-post-2026-12-21.png`、`docs/evidence/sns-delete-after-2026-12-21.png`。
- 当前版本回归（2026-12-22，Agent m24 / Probe m46）：通过 `ACTION_SNS_PUBLISH` 准备公开临时文字帖 `G98-DELREG-20261222-1625`（snsId=-3364629945822080345，rowid=56，SnsInfo 共 51 条），随后执行 `ACTION_SNS_DELETE`。Agent/Probe 日志 `state=submitted queued=true submitted=true`；xlog `NetSceneSnsObjectOp op:1 errType:0 errCode:0`、`SnsInfoStorage delete snsId:-3364629945822080345`；SnsInfo 51→50、目标行与 rowid 56 均不存在、待删队列 0 字节、快照 `total_posts=50`。本轮无代码改动；证据 `docs/evidence/sns-delete-regression-m24-m46-2026-12-22.txt`。
- 已完成：纯文字仅自己可见/公开可见发布已实现并真机验证（验收版本 Agent m22 / Probe m32/m33）；公开单图发布已由 Agent m27 / Probe m49 实现并真机验收；公开单视频发布已由 Agent m28 / Probe m50 实现并真机验收（均见文末）；点赞、评论、删除和只读浏览亦已完成真机验收。早期手工 UI 验证见文末。

## 发布 UI 手工验证（2026-12-21）

- 用户在发布授权选项中选择：在 wx2 发布纯文字朋友圈，文案“测试发布”，可见范围“仅自己可见”。
- 通过 wx2 微信 UI 完成：朋友圈相机入口 -> “发表文字” -> 搜狗候选“测试发布” -> “谁可以看”选“私密（仅自己可见）” -> “私密发表”。未操作其他账号/朋友圈；wx1 未改动。
- 发布后 `SnsMicroMsg.db.SnsInfo` 由 31 行增至 32 行；新行 rowid=32、snsId=-3365454728365993312、userName=wxid_6eg7mpu3hmja22、createTime=1797829786（13:09:46 +08）、localFlag=2、localPrivate=1、pravited=1、likeFlag=0、content BLOB 含 UTF-8 正文“测试发布”。
- 微信 xlog：13:09:47.931 `NetSceneSnsPost` 组装 `mmsnspost` 请求并记录 `visibilityType: SNS_VISIBILITY_PRIVATE`；13:09:48.882 `post ... errType:0 errCode: 0`；13:09:48.905 更新本地 snsInfo localId:32；13:09:48.946 `snsPostSceneEnd ... errType:0 errCode:0`。
- 只读快照 13:11:55：`state=ok total_posts=32 authors=10 text_posts=21 liked_posts=1 content_bytes=97732 newest_create_time=1797829786`。
- 结论：微信 UI 手工私密发布成功，数据库、xlog 和只读快照一致；当时 Agent/Probe 发布能力尚未实现，后续已实现文字、公开单图与公开单视频发布并验收，见文末。
- 证据文件：`docs/evidence/sns-publish-ui-verification-2026-12-21.txt`。

## 发布 WIP 与 Agent/Probe 真机验收（2026-12-22）

- Agent 新增 `ACTION_SNS_PUBLISH`（extra `sns_text`）、`CapabilityRuntime.publishSnsText(String)` 与独立 SNS 写队列 `workphone-sns-publish`，经 Probe 回调事务 `+34`（interface token + protocol=3 + String text）调用。初版仅支持纯文字且可见范围固定为“仅自己可见”（m32）；2026-12-22 08:34 经 Probe m33 改为公开可见（见下节），正文不写入日志。
- Probe 新增 `WechatSnsPublisher`：反射进入 `SnsUploadUI`，写入文字编辑器与私密可见范围，使用微信自己的提交按钮完成发布。关键修复：`Ksnsupload_type=10` 会进入非纯文字编辑器并被服务端拒绝（errType=4、errCode=-2）；改为 `Ksnsupload_type=9` 并补充 `KSnsPostManu=true`，以匹配微信“发表文字”手动入口。
- 构建：Agent `1.15.30-rt-m22`（versionCode 2000059）signed sha256 `f4e5c1df264802dd4fec35e58fd2204b97fd1c08cf16b77ed5e822b08c00275a`；Probe `1.11.39-rt-m32-probe`（versionCode 2000066）signed sha256 `b46fb3a619d5a149aa17213096e9af02bf7c4744f3136c953812501ebb7b0453`；签名证书 `07ead975...`；离线契约测试 PASS。仅安装 wx2，wx1 未改动。
- wx2 实测：05:57:09 触发 `ACTION_SNS_PUBLISH`，正文“今天天气不错”，仅自己可见。Probe 日志 `sns_publish state=ui_submitted visibility=private queued=true`；xlog 05:57:16.142 `NetSceneSnsPost ... SnsVisibilityData >> visibilityType: SNS_VISIBILITY_PRIVATE`，05:57:17.088 `post netId : 0 errType :0 errCode: 0`，随后 `onGYNetEnd snsObj Id=-3364947651421728099`、`update local snsInfo localId:46`、`snsPostSceneEnd errType:0 errCode:0`。这是微信网络层成功回执，不是仅 UI 入队。
- 落库与重启对照：WAL-inclusive 的 SNS 数据库副本显示 row46 为 `snsId=-3364947651421728099, createTime=1797890236, localFlag=2, localPrivate=1, pravited=1, type=2, sourceType=4`，content 含正文“今天天气不错”；另有 row47 为 `localFlag=2` 的真实私密文字帖。重启微信后 Agent 只读快照 `state=ok total_posts=46 authors=14 text_posts=33 liked_posts=1 content_bytes=129503 newest_create_time=1797890236`，SnsInfo 计数 46，确认发布落库并跨重启保留。此前通过 SQLite 只读连接读 main db 曾误报 count=44/45，实际新行还在 WAL 中，必须连同 WAL 或重启 checkpoint 后核对。
- 微信“我→朋友圈”时间线截图显示两条带锁的“今天天气不错”私密帖；`tmp/g98_wx2_moments_own_m32.png` 已归档为 `docs/evidence/wx2-sns-publish-agent-m22-m32-2026-12-22.png`。
- 证据文件：`docs/evidence/sns-publish-agent-m22-m32-2026-12-22.txt`。m32 验收的是文字私密发布；m33 已验收公开可见，其他可见范围、图片/视频/链接仍未实现。

## 公开可见文字发布（2026-12-22，验收版本 Agent m22 / Probe m33；当前 Agent m23 / Probe m43）

- 用户 m41078 要求把朋友圈文字发布改为公开可见。`WechatSnsPublisher` 将 `setPrivated(false)` 并校验 `getPrivated()==0`，可见范围改为 `SNS_VISIBILITY_PUBLIC`（详情 widget y=0，日志 `visibility=public`）；同步 `agent_probe_contract_test.py` 的公开可见契约断言。Probe 升至 `1.11.40-rt-m33-probe` / 2000067（Agent 仍 `1.15.30-rt-m22`），离线契约测试 PASS；仅安装 wx2。
- 08:34:09 触发 `ACTION_SNS_PUBLISH` 正文“今天天气不错”。Probe `sns_publish stage=prepared ... visibility=public visibility_scope=public`，`state=ui_submitted text_length=6 visibility=public queued=true`。解码 xlog：08:34:21.325 `SnsVisibilityData >> visibilityType: SNS_VISIBILITY_PUBLIC`；08:34:22.956 `NetSceneSnsPost post netId : 1 errType :0 errCode: 0 errMsg :null`；08:34:23.004 `onGYNetEnd snsObj Id=-3364868582322400604`；08:34:23.074 `SnsPostSceneEnd errType:0 errCode:0`。
- WAL-inclusive 数据库：`SnsInfo count=47`，新 `rowid=48` 为 `snsId=-3364868582322400604, createTime=1797899661, localFlag=2, likeFlag=0, type=2, sourceType=4, localPrivate=0, pravited=0`，content 含正文；旧成功私密帖 row46/47 仍 `localPrivate=1,pravited=1`。08:48:59 只读快照 `state=ok total_posts=47 authors=14 text_posts=34 liked_posts=1 content_bytes=129881 newest_create_time=1797899661`。wx2 朋友圈时间线截图最上方“今天天气不错”无锁，下方两条旧帖带锁。
- 证据：`docs/evidence/sns-publish-public-agent-m22-m33-2026-12-22.txt`、`docs/evidence/wx2-sns-publish-public-agent-m22-m33-2026-12-22.png`。

## 公开可见图片朋友圈手工 UI 验证（2026-12-22，wx2）

- 用户 m41388 要求用 wx2 发一条公开可见的图片。本轮是微信 UI 手工验证；当时 Agent/Probe 图片发布尚未实现（验收版本 m22/m33 与当时运行版本 m23/m43 均只支持纯文字；m27/m49 后来已实现，见文末）。
- 测试图 `tmp/wx2_sns_image_test_20261222.jpg`（1080x1440 JPEG，124961B，sha256 `5e544fb608963fb901f2ecf59e3f07b34ddbb585889f78c4120b882f59c0873d`）经 `/storage/emulated/0/Pictures/WeiXin/wp_sns_image_test_20261222.jpg` 注入 wx2 相册。UI 从手机相册选择图片，保留草稿文案“G98 private-only publish test 2026-12-22 03:24”（尝试清空但未聚焦成功），可见范围保持“公开”，09:20:09 点击发表。
- xlog（`wx2_after_image.decoded.log`，源 `MM_20261222.xlog` 25,354,918B，sha256 `bfe705f42cb67c7f32af0dc518486291777d6c7df9031c8da11231d78292460e`）确认：09:20:10.839 `NetSceneSnsUpload upload ok`（CDN retCode 0）；09:20:11.893 `SnsVisibilityData >> visibilityType: SNS_VISIBILITY_PUBLIC`；09:20:11.894 `post add mediaInfo ... MediaType: 2`、`post mediaCount: 1`；09:20:12.672 `post netId : 0 errType :0 errCode: 0 errMsg :null`；09:20:12.710 `onGYNetEnd snsObj Id=-3364845514559843688`；09:20:12.719 `update local snsInfo localId:49`；09:20:12.738 `snsPostSceneEnd errType:0 errCode:0`。
- WAL-inclusive `SnsMicroMsg.db`：`SnsInfo count=48`，新 rowid=49，`snsId=-3364845514559843688, createTime=1797902409 (09:20:09 +08), localFlag=2, likeFlag=0, type=1, sourceType=70, localPrivate=0, pravited=0, content_len=855, postBuf=152`。
- 09:38 重进朋友圈并下滑后的截图 `docs/evidence/wx2-sns-publish-image-public-2026-12-22.png`（sha256 `3ac29ae03d78c747697d5bdf16c4341c4653a1a3b1a4191fd676463dc1b1a1da`）显示：好友较新的帖子之后，wx2“moist 朱飞”的测试图片帖完整可见，18分钟前，只有删除按钮、无锁图标（公开）。先前残留的“内容未发表”toast 在重新进入并刷新后消失。
- 注意：同一 xlog 在 09:20:12.706 出现 `WvReportPublisherIdListener` 内的 NPE（`s2.onGYNetEnd` 调用栈），09:20:12.726 有 `VFSFileOp` 移动 sns 缓存临时文件失败警告；提交后 UI 一度仍显示旧的“内容未发表”toast。服务端回执、DB 新行和刷新后的公开时间线三处一致证明发布成功；这些非致命警告留待后续健壮性清理。
- 证据文件：`docs/evidence/sns-publish-image-public-ui-2026-12-22.txt`。

## 私密图片朋友圈手工 UI 验证（2026-12-22 19:33，wx2）

- 用 wx2 shell 直接启动微信图片分享入口 `com.tencent.mm/.ui.tools.ShareToTimeLineUI`（`ACTION_SEND`、`image/jpeg`、`EXTRA_STREAM=file:///sdcard/Pictures/WeiXin/wp_sns_image_test_20261222.jpg`、`Kdescription='G98 image share test 2026-12-22'`），`SnsUploadUI` 自动带入图片与文案；在 `NewSnsLabelUI` 选择“私密 仅自己可见”并完成，界面显示“私密发表”，19:33:32 点击发表。这是手工 UI 验证；当时 Agent/Probe 富媒体发布尚未实现。
- xlog（`tmp/wx2_after_image_share.xlog`，74,579,606B，sha256 `0014ce3275b5e3adf13a010d3f9c667508048525a6e3a97f5a08619b866d14f3`；解码文件 `tmp/wx2_after_image_share_2021fec967312ba855608f43b35f3d6f.decoded.log`）确认：19:33:32.700 `SnsVisibilityData >> visibilityType: SNS_VISIBILITY_PRIVATE`；19:33:32.704 `post add mediaInfo ... MediaType: 2`；19:33:32.705 `post mediaCount: 1`；19:33:34.315 `NetSceneSnsPost post netId : 0 errType :0 errCode: 0 errMsg :null`；19:33:34.402 `onGYNetEnd snsObj Id=-3364536801249062240`；19:33:34.701 `update local snsInfo localId:58`；19:33:34.938 `needUploadData:1`。
- WAL-inclusive `SnsMicroMsg.db`：`SnsInfo count=55`，rowid=58 为 `snsId=-3364536801249062240, createTime=1797939210, localFlag=2, likeFlag=0, type=1, sourceType=68, attrBuf_len=123, localPrivate=1, pravited=1, postBuf_len=152`。提交后截图仍有旧的“评论未发送/内容未发表”toast（`docs/evidence/wx2-sns-share-image-private-2026-12-22.png`），但 xlog 回执与 `localPrivate=1` 证明本次私密图片发布成功；不要用残留 toast 判定失败。
- 证据文件：`docs/evidence/sns-share-image-private-ui-2026-12-22.txt`。

## 公开图片朋友圈 Agent/Probe 实现与真机验收（2026-12-22 20:14，Agent m27 / Probe m49）

- 实现：Agent 新增 `com.salespartner.workphone.agent.action.SNS_PUBLISH_IMAGE`（extras `sns_image_path`、`sns_text`）与 `CapabilityRuntime.publishSnsImage(String,String)`；Probe 新增事务 `+38`（interface token + protocol=3 + imagePath + text）及 `WechatSnsPublisher.publishImageJson(Context,String,String)`，复用 `SnsUploadUI` Flow。图片模式设置 `Ksnsupload_type=0`、`sns_kemdia_path`、`Kdescription`、`KFilterId=-1`、`KSnsPostManu=true`，并继续用 `setPrivated(false)` 与 `SnsVisibilityData=SNS_VISIBILITY_PUBLIC` 校验公开可见；路径只允许 `/storage/emulated/0/Pictures/` 或 `/sdcard/Pictures/` 下的可读文件。此通道不伪造媒体对象，图片上传与发布由微信自身完成。
- 构建/安装：Agent `1.15.35-rt-m27`（versionCode `2000064`，signed sha256 `3b8e0ba8c4f8fea557a5b67add91cd2ba1230a864208d316fd4a2ee732ee7fdd`）、Probe `1.11.56-rt-m49-probe`（versionCode `2000083`，signed sha256 `dc80b120f6cd8fb16a216a391ad6a0cf8725ead6f193e8460181f78f6edd7e7b`），WorkPhone 签名证书 `07ead975...`；契约测试与 `bash -n` PASS；仅安装 wx2，重启后恢复 Wi-Fi，wx1 未动。
- 触发：`SNS_PUBLISH_IMAGE`，相册图片 `/storage/emulated/0/Pictures/WeiXin/wp_sns_image_test_20261222.jpg`（124961B，1080x1440），文案 `G98 image publish m27 2026-12-22 20:15`。Probe `sns_publish stage=prepared ... visibility=public visibility_scope=public media=image`、`sns_publish_image state=ui_submitted image_count=1 text_length=38 visibility=public`；Agent `sns_write_publish_image stage=result image_count=1 ... state=ui_submitted queued=true`。
- xlog（源 `tmp/wx2_after_agent_image_m27.xlog`，76,794,651B，sha256 `52b0ceb4b53592219077c3b3e0a33cc6f93d10b4d5d0786d97c04bfa24b4f6ad`；解码文件 `tmp/wx2_after_agent_image_m27_3d08dd2c0168f59ab3435170fb331b8c.decoded.log`，10,076,526B，sha256 `5aa7c8d4e10ea3fe99e058e3796a501f3385e45e9d953d18ee0d99c9fae63d1f`）确认：20:14:18.484 `SnsVisibilityData >> visibilityType: SNS_VISIBILITY_PUBLIC`；20:14:20.274 `NetSceneSnsUpload upload ok`；20:14:21.306 upload xml `<private>0</private>`、`contentDesc=G98 image publish m27 2026-12-22 20:15`；20:14:21.311 `post add mediaInfo ... MediaType: 2`、20:14:21.312 `post mediaCount: 1`；20:14:22.085 `post netId : 0 errType :0 errCode: 0 errMsg :null`；20:14:22.123 `onGYNetEnd snsObj Id=-3364516266631556442`；20:14:22.130 `update local snsInfo localId:61`；20:14:22.150 `SnsPostSceneEnd errType:0 errCode:0`。
- 落库：WAL-inclusive `SnsMicroMsg.db` 在触发前 `SnsInfo count=55`，触发后 `count=56`，新 rowid=61：`snsId=-3364516266631556442, createTime=1797941658, localFlag=2, likeFlag=0, type=1, sourceType=70, attrBuf_len=123, localPrivate=0, pravited=0, postBuf_len=152`。图片帖正文不在 `content` 列中（在 TimelineObject/contentDesc），因此 `content LIKE` 不命中属正常。
- 证据：`docs/evidence/sns-publish-image-agent-m27-m49-2026-12-22.txt`；代码提交 app `9d479ef feat-sns-image-publish-m27-m49`。限制：仅公开单图已验证，私密图片、多图、视频未实现/未验收。

## 取消点赞实现与真机验收（2026-12-22，Agent m24 / Probe m46）

- 用户 m43454 要求继续 SNS 浏览/点赞/评论的下一项功能；本轮选择取消点赞（unlike）。Agent 新增 `com.salespartner.workphone.agent.action.SNS_UNLIKE`（extra `sns_id`）、`CapabilityRuntime.unlikeSnsPost(long)` 与 `snsWriteThread` 串行执行，日志只记录 `sns_id` 和状态；Probe 新增事务 `+35`（interface token + protocol=3 + long snsId）及 `WechatSnsWriter.unlikeJson`。
- 静态根因：微信 8.0.79 的 `h6.a(String)` 需要 `SnsInfo.getSnsId()` 返回的 `sns_table_<id>` 键；直接传十进制会在 `isAd()` 触发 NPE。实现改为反射 `getSnsId()` 取键后调用 `h6.a(String)`，已由契约测试覆盖；`likeFlag==0` 返回 `not_liked`，帖子不存在返回 `post_not_found`。
- 构建/安装：Agent `1.15.32-rt-m24`（2000061）、Probe `1.11.53-rt-m46-probe`（2000080），签名证书 `07ead975...`；离线契约测试与 `bash -n` 通过，仅安装 wx2、wx1 未改动。
- wx2 真机：目标为 Rosetta（`wair56`）rowid=15、`snsId=-3374282455202852185`。触发前 `likeFlag=1`、attrBuf 342 字节、`liked_total=1`；15:16:26 触发后 xlog `NetSceneSnsObjectOp snsId:... op:5`、scene 218 `errType:0 errCode:0`。
- 落库与快照：服务端回执即时成功；本地数据库与 UI 刷新异步（15:32 仍读到旧值，15:39 重进 Rosetta 朋友圈后更新）。最终 DB 为 `likeFlag=0`、attrBuf 262 字节、`liked_total=0`、`snsAsyncQueue.data` 0 字节；15:44:29 只读快照 `state=ok ... total_posts=50 authors=16 text_posts=37 liked_posts=0`；详情页底部为空心“♡ 赞”。
- 证据：`docs/evidence/sns-unlike-network-success-m24-m46-2026-12-22.txt`、`docs/evidence/wx2-sns-unlike-result-2026-12-22.png`；xlog `tmp/wx2_after_unlike.decoded.log`（源 xlog sha256 `ec0862bfacbc4608c54c2507b5ce4640bd8e3db858d76c9d46c7b1380d7ef792`）保留在本地 tmp，不入 Git。

## 评论回复与评论删除（2026-12-22，Agent m26 / Probe m48）

- 实现：Agent 新增 `ACTION_SNS_REPLY_COMMENT`（extras `sns_id`/`comment_id`/`sns_text`）、`ACTION_SNS_DELETE_COMMENT`（extras `sns_id`/`comment_id`）、`CapabilityRuntime.replySnsComment(long,long,String)`/`deleteSnsComment(long,long)`；Probe 新增事务 `+36`（删除评论）与 `+37`（回复指定评论），`WechatSnsWriter.replyCommentJson` 走 `h6.n` 的 reply-to 字段，`deleteCommentJson` 对普通帖使用 `r2(snsId,4)`、广告帖使用 op6。`SnsInfo.attrBuf` 的 CommentList 是评论 ID 的权威来源，`h6.n` 返回的 jj6 不带真实评论 ID。
- 构建与提交：Agent `1.15.34-rt-m26`（2000063）、Probe `1.11.55-rt-m48-probe`（2000082），离线契约测试与 `bash -n` 通过，仅安装 wx2；Agent 代码提交 `7c89e0e feat-sns-comment-reply-delete`。
- 评论删除真机成功：对 wx2 目标帖子 rowid=15 的测试评论 cid=97 触发 `SNS_DELETE_COMMENT`。xlog 18:52:35.906 显示 `NetSceneSnsObjectOp op:4`，18:52:36.254 scene 218 返回 `errType:0 errCode:0`；随后 SnsInfo attrBuf 由 576 字节缩回 471 字节，CommentList 中 cid=97 消失（cid=1/33/65 保留）。
- 指定评论回复（历史失败）：18:36:30 和 18:40:06 两次以 `comment_id=33` 触发 `SNS_REPLY_COMMENT`，请求均由 `wxid_6eg7mpu3hmja22` 发往 `wair56`，但 xlog `NetSceneSnsComment` scene 213 均返回 `errType:4 errCode:-2 errMsg:null`，并记录 `failedComment`；`snsAsyncQueue.data` 21B→42B。当时 `cid=33` 是 wx2 自己的评论；2026-12-22 21:33 Rosetta 在 wx2 视频帖下评论“2233”，21:36 改用 Rosetta 的 `cid=1` 复测成功，见下一节。
- 误触发的普通评论验证了评论发送成功路径：18:37:33 scene 213 `errType:0 errCode:0`，attrBuf 新增 cid=97（576 字节）；该条随后按上面步骤删除。`SnsComment` 独立表为空，删除回执后微信对空表执行 `DELETE ... type in` 出现内部 `incomplete input` 警告，但 `SnsInfo.attrBuf` 已正确更新。
- 全库扫描显示 18:40 时 wx2 只有作者自己的评论，没有他人评论可供测试真实回复。2026-12-22 21:33 Rosetta 已在 wx2 的视频测试帖下评论“2233”；21:36 对这条他人评论的 reply-to 复测成功，见下一节。发布图片/视频已在后续实现并验收（见文末）。
- 证据：`docs/evidence/sns-comment-delete-reply-m26-m48-2026-12-22.txt`；xlog 与解码文件保留在本地 `tmp/`，不入 Git。

## 指定评论回复真机验收（2026-12-22 21:36，Agent m28 / Probe m50）

- 目标：wx2 的公开视频帖 rowid=62，`snsId=-3364492381785812318`，作者 `wxid_6eg7mpu3hmja22`。Rosetta 于 21:33 评论“2233”；`attrBuf` 解析到 `wair56 / cid=1 / reply=0 / time=1797946407`。
- 触发：`ACTION_SNS_REPLY_COMMENT`，`sns_id=-3364492381785812318`、`comment_id=1`、`sns_text=回复Rosetta测试1222E`（16 字）。Agent/Probe 日志：`sns_reply_comment state=submitted ... reply_to_comment_id=1 text_length=16`、`sns_write_reply_comment stage=result ... state=submitted queued=true`；`snsAsyncQueue.data` 0 字节。
- xlog：源 `tmp/wx2_after_rosetta_reply.xlog`（84,867,614 B，sha256 `2ad11e7888e8c19e57c390abd0aaceff3354ff3fb434c46dcbfdd000954f9229`）解码得到 `tmp/wx2_after_rosetta_reply.decoded.log`（23,638,627 B，sha256 `f1a9e70d6c2eb46d4fa3fd23b1c531b165d433eabf7e909f3ca2f9d4de935647`，key `ddec38a7d5fe031addd8f00dc36b52d4`；旧块 zstd 告警不影响 21:36 关键块）。21:36:14.403 `NetSceneSnsComment` scene 213、`o2.<init>`/`h6:n`；21:36:14.843 `errType:0 errCode:0`；`snsComment:15082251691923739298 0 2`；21:36:14.858 `SnsCommentSceneEnd errType:0 errCode:0`。
- 落库：目标 `SnsInfo` attrBuf 262→368 字节；CommentList n=2：Rosetta `cid=1 reply=0`；wx2 新评论 `cid=33 reply=1 time=1797946574 text=回复Rosetta测试1222E`。`SnsInfo` rowid=62 `localFlag=2`、`likeFlag=0`。网络回执、落库与截图一致。
- 截图：`docs/evidence/wx2-sns-reply-rosetta-success-2026-12-22.png`（273,289 B，sha256 `f28ab704d1ff83f26b507d29ec16a08d46788300cb675751a071acdc1c09cd89`），显示 Rosetta 21:33 “2233”及 wx2 21:36 “回复Rosetta: 回复Rosetta测试1222E”。
- 证据文件：`docs/evidence/sns-reply-rosetta-success-m26-m48-2026-12-22.txt`。结论：文字回复他人评论的链路已真机验收成功；此前回复自己评论被拒，回复图片/表情或广告评论未验证。

## 公开视频朋友圈 Agent/Probe 实现与真机验收（2026-12-22 21:01，Agent m28 / Probe m50）

- 实现：Agent 新增 `com.salespartner.workphone.agent.action.SNS_PUBLISH_VIDEO`（extras `sns_video_path`、`sns_video_thumb_path`、`sns_text`）与 `CapabilityRuntime.publishSnsVideo(String,String,String)`；Probe 新增事务 `+39`（interface token + protocol=3 + videoPath + thumbPath + text）及 `WechatSnsPublisher.publishVideoJson(Context,String,String,String)`，复用 `SnsUploadUI` Flow。视频模式设置 `Ksnsupload_type=14`、`KSightPath`、`KSightThumbPath`、`sight_md5`、`Kdescription`、`KFilterId=-1`、`KSnsPostManu=true`；视频路径只允许 `/storage/emulated/0/Movies/` 或 `/sdcard/Movies/` 下的可读文件，缩略图只允许 `/storage/emulated/0/Pictures/` 或 `/sdcard/Pictures/` 下的可读文件；MD5 由 Probe 计算。媒体上传与发布仍由微信自身完成。
- 构建/安装：Agent `1.15.36-rt-m28`（versionCode `2000065`，signed sha256 `8619115064a277c7a4ae7e7ec48ab22a6c3d45cbde09ea9bbe84b31aedc2fab6`）、Probe `1.11.57-rt-m50-probe`（versionCode `2000084`，signed sha256 `363bdb37465625924cac801a95814aea18b1d08c195c081ecccab55f6aca2fc4`），WorkPhone 签名证书 `07ead975...`；契约测试与 `bash -n` PASS；仅安装 wx2，重启后恢复 Wi-Fi，wx1 未动。
- 触发：`SNS_PUBLISH_VIDEO`，视频 `/storage/emulated/0/Movies/WeiXin/wp_sns_video_test_20261222.mp4`（214418B，MD5 `37c111866b353248fd3f1fd8b42b940a`），缩略图 `/storage/emulated/0/Pictures/WeiXin/wp_sns_image_test_20261222.jpg`，文案 `G98 video publish m28 2026-12-22 21:02`。Probe `sns_publish stage=prepared ... visibility=public visibility_scope=public media=video`、`sns_publish_video state=ui_submitted video_count=1 text_length=38 visibility=public`；Agent `sns_write_publish_video stage=result video_count=1 ... state=ui_submitted queued=true`。
- xlog（源 `tmp/wx2_after_agent_video_m28.xlog`，81,830,653B，sha256 `04a262994f92e4e382d21b6174bf9762183ec2aae60efe62e936158d24142171`；解码 key `ddec38a7d5fe031addd8f00dc36b52d4`；解码文件 9,428,192B，sha256 `cbab63a2cdf14d2f3dc714b47821be03e81f30c938e5abcb4e1ed7e1bdcf4bfd`）确认：21:01:48.611 `SnsVisibilityData >> visibilityType: SNS_VISIBILITY_PUBLIC`；21:01:48.626 `post add mediaInfo ... videoPlayLength: 3 ... MediaType: 1`、`post mediaCount: 1`；21:01:49.416 scene 209 `errType:0 errCode:0`；`post netId : 0 errType :0 errCode: 0 errMsg :null`；21:01:49.442 `onGYNetEnd snsObj Id=-3364492381785812318`；21:01:49.449 `update local snsInfo localId:62`；21:01:49.463 `post done copy file .../sight_15082251692618945181`、`needUploadData:1`；21:01:49.473 `SnsPostSceneEnd errType:0 errCode:0`。
- 落库：WAL-inclusive `SnsMicroMsg.db` 触发前 count=56，触发后 count=57；新 rowid=62：`snsId=-3364492381785812318, createTime=1797944505, localFlag=2, likeFlag=0, type=15, sourceType=70, attrBuf_len=123, localPrivate=0, pravited=0, postBuf_len=112`。视频帖正文/媒体元数据不在 `SnsInfo.content`，SQL `content LIKE` 未命中属正常。
- 截图：`docs/evidence/wx2-sns-publish-video-public-2026-12-22.png`（sha256 `6db6884928230b9a7c2f5178103e0930eb085e9f977a23c14efac28277d4abc5`）显示 wx2 的“moist 朱飞”发布 G98 视频测试帖（文案与色条视频缩略图）。截图上仍有此前两次指定评论回复失败残留的“评论未发送”toast 和旧“内容未发表”toast；本次发布成功以 xlog 回执、row62 与帖子可见为准，不依据残留 toast。
- 证据：`docs/evidence/sns-publish-video-agent-m28-m50-2026-12-22.txt`；代码提交 app `b24a4d0 feat-sns-video-publish-m28-m50`。限制：仅公开单视频已验证；私密视频、多视频、图片+视频混合未实现/未验收。指定评论回复已于 21:36 对 Rosetta 评论验收成功，见上节。
