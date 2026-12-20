# 微信 8.0.79 朋友圈写能力静态分析（2026-12-20，WIP）

目标：在 Agent↔Probe 独立 SNS 通道上继续实现浏览、点赞、评论、发布。
本文件只记录只读反编译结论，不构成写能力已完成。

## 当前已完成

- Probe m16：`AgentCommandCallbackBinder` +29 只读查询，`WechatSnsSnapshotReader.snapshotJson()`。
- Agent m13：`CapabilityRuntime.readSnsSnapshot()`、`SnsCapabilitySnapshot`、`SnsCapabilityRuntime`、`ACTION_SNS_READ_SNAPSHOT`。
- wx2 真机验证 `state=ok posts=14 authors=7 text_posts=11 content_bytes=56264`。
- 提交：app `8a445c4`；cloudphone 文档 `4adad0b`（本地待推）。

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

### 评论

- `com.tencent.mm.plugin.sns.ui.SnsCommentFooter`（83 methods / 16,849 bytes）
  - 入口 `public static J(Context,Object,boolean,String,int,String,long)`；内部引用 `ja6.f0`、`fk4.a`、`tu5.i`、`SnsCmt...` 表情/图片评论组件。
  - 大量代码是表情键盘、IME 能力、图片评论选择，真正的提交逻辑继续下沉到 obfuscated 类。
- `SnsCommentDetailUI`、`SnsCommentUI`、`SnsCommentFooter`、`SnsCommentDetailUI$CommentListAdapter` 等负责列表/输入 UI。
- 网络层已定位：`com.tencent.mm.plugin.sns.model.o2` = `NetSceneSnsComment`，CGI `/cgi-bin/micromsg-bin/mmsnscomment`，构造为 `(nd5.qi6, String, int)`；管理/重试类为 `model.h6`、`model.m4`，它们会创建并提交 `o2`。还有 `mmsnsadcomment`（广告评论）。
- 结论：需继续跟踪 `SnsCommentFooter` 的 `vg`/`tu` 回调与 `SnsComment` 存储变更，区分普通文本评论与图片/表情评论。

### 点赞

- `SnsLikesTextView` 主要是渲染（`setLikedList`、`setCollapseibleLikeMap`、`setLikedTextTouchListener`、`setOpClickListener`）。
- `SnsLikesTextView` 自身不包含提交网络请求的明确方法；点赞动作在列表 item 的点击监听器（`SnsTimelineImgBottomBar`、`ImproveSnsTimelineUI` 等）里。
- 网络层已定位：`com.tencent.mm.plugin.sns.model.r2` = `NetSceneSnsObjectOp`，CGI `/cgi-bin/micromsg-bin/mmsnsobjectop`；构造重载包括 `(long snsId, int op)`、`(long, int, int, String)`、`(long, int, Object)`、`(long, int, nd5.jj6)`。`ui/listener/c` 的 `onSceneEnd` 明确处理 `r2`（如删除评论/点赞后的同步）。`r2` 的 op 码需继续从调用点映射（日志里可见 `op : 9`）。
- 已确认点赞/取消赞 op：`ui/listener/f.smali` 中若 `storage.w2.e(snsId)` 为真（当前已赞）则构造 `r2(snsId, 6, jj6)`，否则构造 `r2(snsId, 4, jj6)`，随后通过 `modelbase.s1.g(scene)` 提交；即 **op=4 点赞，op=6 取消赞**。`ui/listener/m0` 还出现 op=8（带 Object 的扩展操作），`l0` 出现 op=0x65，需继续区分广告/收藏等非普通点赞。
- 结论：下一步在 `ImproveSnsTimelineUI`/item 的 `OnClick` 链路找点赞 op 的 model 调用，或考虑更稳定的内部 SNS 逻辑类。

## 风险与下一步

- 写操作会改变真实微信账号数据（点赞/评论/发布不可静默回滚），在真机执行前必须得到用户明确授权并指定测试账号/朋友圈内容/文案。
- 发布还涉及图片/视频上传与隐私范围，建议先做只读浏览分页，再做点赞（单一动作），最后评论、发布。
- 浏览分页已实现（Agent m14 / Probe m17）：`+29` 事务仍先传 protocol=3，若 `dataAvail()>0` 再读 `offset`、`limit`（默认 0/20，limit 限制 1..20）；Probe 按 `ORDER BY createTime DESC, rowid DESC` 跳过 offset 后取 limit，返回 `offset/limit/has_more/returned_posts/total_posts`，保留总条数上限 5000、单页 20、单页正文 96KiB；旧调用不带额外字段仍走第 0 页。
- Agent 侧已新增 `readSnsSnapshot(offset, limit)` 重载和 `SnsCapabilitySnapshot.offset/limit/hasMore` 字段；`ACTION_SNS_READ_SNAPSHOT` 用 `sns_offset`/`sns_limit` extra 触发浏览页，默认仍记录原 `stage=read` 聚合日志，非默认分页记录 `stage=browse`；`WorkPhoneAgentService` 只允许单线程 SNS 读取。
- 已构建并真机验证：Agent `1.15.22-rt-m14` versionCode 2000050 unsigned sha256 `c1ac21...` signed `8ed68c...`；Probe `1.11.24-rt-m17-probe` versionCode 2000050 unsigned `2cf72e...` signed `50848d...`；签名证书 `07ead975...`；契约测试通过。
- wx2 真机验证（2026-12-20 20:41–20:42，wx1 保持 m13/m16 未动）：重装 Agent m14 + Probe m17 并重启，`probe_state=ready version=1.11.24-rt-m17-probe`，`sns_snapshot_selfcheck state=ok sources=1 posts=14 authors=7 text_posts=11 content_bytes=56264`。默认 `ACTION_SNS_READ_SNAPSHOT`：`stage=read returned_posts=14 total_posts=14 offset=0 limit=20 has_more=false truncated=false`；extras `offset=0 limit=5`：`stage=browse returned_posts=5 has_more=true truncated=true`；`offset=10 limit=5`：`returned_posts=4 has_more=false truncated=false`；`offset=50 limit=5`：`returned_posts=0 total_posts=14 has_more=false`。触发后 Agent `1.15.22-rt-m14`、Probe m17、微信进程仍在，无 FATAL；wx1 未改动。证据见 `docs/evidence/sns-capability-pagination-m14-m17-2026-12-20.txt`。
- 下一步：
  1. 在 `SnsUploadUI` / `SnsCommentFooter` / `ImproveSnsTimelineUI` 以及 `h6`/`m4`/`r2` 调用点中定位 op 码与具体参数；
  2. 先补 `SnsCapabilitySnapshot` 解析/截断单元测试与浏览分页协议；
  3. 设计写操作 Agent 命令通道（确认、幂等、结果回执、审计），再逐步实现。
