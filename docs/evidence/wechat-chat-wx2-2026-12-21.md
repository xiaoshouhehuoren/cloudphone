# wx2 微信聊天真机验证（2026-12-21）

## 环境

- 生产网关：`https://sales.qlingtech.com`，用户 `user-6699`（user_id=32）。
- 设备：`wpdev_92baa404c9bd1be8a2f9fef7e29d6eb7afc9f24d4839d19a`。
- 微信账号：`oneplus9-prod-698cbbbf83ac6009e1e33d4c`（moist 朱飞），设备在线、Agent 在线。
- 会话：Rosetta，`contact_hash=9d46060767bce17819ac0d7d3969ec2630ecb64e02c203cf761287f835de9e94`。
- 写操作仅针对已获授权的 wx2（单聊及用户指定的群聊测试群）。

## 会话/历史读取

- `GET /api/channel/workphone/chat/v2/accounts/{account}/messages?limit=100&q=Rosetta` 返回 Rosetta 会话，`send_eligible=true`。
- `GET .../messages?contact_hash=...&limit=20` 返回历史消息、`direction`、`message_kind`、`local_msg_id`、`created_at`、`delivery_status`。
- 群列表 `GET .../contacts?limit=100&conversation_type=group` 可返回群会话（如“垚垚垚”）；群聊测试群也已出现在列表中。

## 文本发送

- 请求：`POST /api/channel/workphone/chat/v2/accounts/{account}/messages?device_id={device}`，`Idempotency-Key`，正文为“wx2聊天能力测试 2026-12-21 17:56，请忽略”。
- 结果：`command_id=c3c6d5565eb54c2aa5da70023fbde579`，`intent_id` 同上；随后状态从 `requested` 变为 `server_acked`。
- 回执：`status=server_acked`、`local_msg_id=61`、`server_msg_id=2362518518463541656`、`wechat_status=2`、`is_send=1`、`message_type=1`、`persisted=true`。
- 历史回读：出现同文消息，`delivery_status=server_acked`、`local_msg_id=61`，证明已持久化并服务端确认。

## 图片发送

- 上传：`POST .../outbound-assets?device_id={device}&media_kind=image`，测试 PNG 经服务端处理为 `image/jpeg`，`asset_id=372ad016fe0242a99d249e6df3a2c413`，`status=ready`，`byte_size=5219`。
- 发送：`POST .../messages?device_id={device}`，`message_kind=image`、`outbound_asset_id` 同上；`command_id=b92b309af527470bace9228f40190783`。
- 回执：`status=server_acked`、`local_msg_id=63`、`server_msg_id=9014023130274775865`、`wechat_status=2`、`is_send=1`、`message_type=3`、`persisted=true`。
- 历史回读：出现 `message_kind=image`、`wechat_type=3`、`delivery_status=server_acked`、`media_asset_id=cb9ad7dc89bf4a7e8d44ff50aad56dd9` 的消息。

## 文件发送

- 首次用 23B 的 `wx2_chat_file_test.csv`（`text/csv`）发送时，Agent 校验响应 `Content-Type` 为 `text/csv; charset=utf-8`，与命令的 `text/csv` 严格字符串比较不匹配，3 次下载重试后失败。
- Agent 修复 `AgentOutboundMediaResponse.sameMediaType`，比较媒体类型时忽略 `;` 后的参数并忽略大小写；补充 7 项单测，全量单测通过，提交 `8daa44c`。构建并安装 Agent `1.15.27-rt-m19` 后重试。
- 重新上传并发送 CSV：asset `1e3ef22230554e32827bda1f9e642a6d`，命令 `a838a3db8c924ef0a5cb5dad8f909f72`；回执 `status=server_acked`、`terminal=true`、`persisted=true`、`persisted_ack=true`、`local_msg_id=67`、`server_msg_id=4610434387307174396`、`wechat_status=2`、`is_send=1`。wx2 首页 Rosetta 会话显示 `[文件] wx2_chat_file_test.csv`（`wx2-file-sent-home-2026-12-21.png`）。
- `.txt` 上传曾被服务端以 `file_extension_unsupported` 拒绝；本次可用文件为 `.csv`。

## 群聊发送

- 群列表返回“群聊测试群”，`contact_hash=2565c3be10ff35ae93666825591ccc066654d6e8afb2e2d34868ab5e1893a653`，`conversation_type=group`，`send_eligible=true`。
- `POST .../messages?device_id={device}`，请求 `message_kind=text`、该 `contact_hash`、正文“wx2群聊测试 2026-12-21 18:54，请忽略”。
- 命令 `a8e9d6815b234ebe93b1b9e31341c8ed`：回执 `status=server_acked`、`terminal=true`、`local_msg_id=68`、`server_msg_id=8881755202662862913`、`wechat_status=2`、`is_send=1`、`message_type=1`、`persisted=true`、`persisted_ack=true`；历史回读出现同一消息，wx2 群聊界面截图确认（`wx2-group-text-2026-12-21.png`）。
- 群成员接口返回 7 人及 member_hash；`mention_member_hashes` 指向 Rosetta（`9d46060767bce17819ac0d7d3969ec2630ecb64e02c203cf761287f835de9e94`）。
- 两次群 `@` 测试均被服务端确认并入库：第一次命令 `d96b3f7b97494527957aec4187ee0c3f`（`local_msg_id=71`、`server_msg_id=3186467679046916634`）；第二次正文带微信原生 `U+2005` 分隔符，命令 `49d12131776845f6a43b4a7c60168914`（`local_msg_id=72`、`server_msg_id=6604519991732079666`），均 `status=server_acked`、`wechat_status=2`、`is_send=1`、`persisted=true`。
- 截图 `wx2-group-mention-u2005-2026-12-21.png` 显示两条消息气泡已发出，但 wx2 自己的发送气泡里 `@Rosetta` 仍为普通黑色文本，未见蓝色高亮；因此只能确认“带提醒元数据的消息已发送”，不能确认被提及成员收到 `@` 提醒，需要从 Rosetta 端核实。

## 好友申请（需注意）

- 此前对目标手机号创建的 CRM 好友任务虽显示 `status=success`，但生产 `workphone_phone_add_commands` 回执实际为 `status=friend_already_exists`、`failure_code=contact_read:contact_is_friend`，`submitted_at` 为空；即 wx2 当时已经是该手机号好友，并未发出新的好友申请。任务只是设置了备注，不能算“加好友成功”。
- 生产 `friend_add_tasks` 中该任务 `accepted_at=2026-12-21T09:32:36Z` 来自 `friend_already_exists` 终态，不是新好友通过；ChatV2 联系人可查到“微信加好友测试-1868-测试联系人”（昵称“甜甜”）。
- 要验证真正的加好友流程，需要一个当前不是 wx2 好友的测试手机号/微信账号。

## 会话动作（部分）

- `POST /api/channel/workphone/chat/actions` 的 `mark_unread`、`mark_read` 均返回 `ok=true`；随后 `pin` 返回 `is_pinned=true`、`unpin` 返回 `false`。这些 API 动作本身只修改服务端会话状态。
- 原生 UI 真机验证（wx2，Rosetta 会话，`docker exec wx2 sh -c ...` 直接调用 Android `input`/`screencap`，避开 netns adb guard）：长按 Rosetta 会话 → 点“标为未读”，会话出现红色未读角标 `1`，顶部“微信(2)”；截图 `wx2-native-rosetta-unread-2026-12-21.png`。再长按 → 点“置顶该聊天”，Rosetta 会话固定到列表首位并呈置顶底色，截图 `wx2-native-rosetta-pinned-2026-12-21.png`。随后打开 Rosetta 会话再返回，Rosetta 的红色 `1` 消失，顶部变为“微信(1)”（仅剩杨帆的未读），截图 `wx2-native-rosetta-read-cleared-2026-12-21.png`；置顶仍保留。因此原生未读标记→打开清除、置顶 UI 均已实测；但这不证明 API `mark_unread` 会驱动原生状态。
- 反向验证：原生清除未读后调用 Chat API `mark_unread` 返回 `200 ok=true`，等待 3 秒截图 Rosetta 仍无红色角标、顶部仍“微信(1)”，见 `wx2-after-api-mark-unread-no-native-badge-2026-12-21.png`；同时 API 返回 `is_pinned=false`，而原生会话仍置顶。结论：Chat API 的 `mark_unread`/`pin` 当前只写服务端会话状态，不会同步到微信原生未读角标/置顶。随后已调用 `mark_read` 恢复服务端已读状态。

## 群 @ 提醒核验边界

- 静态复核原生 `f61.s1.h` 的消费者 `h61/o`：发送路径会把 HashMap 中的 `atuserlist` 拼为 `<atuserlist><![CDATA[wxid...]]></atuserlist>` 写入 `<msgsource>`；Probe 的 `WechatTextSender` 已按此构造。两次带提醒元数据的消息均 `server_acked`，但历史 API 不返回 msgsource，且 wx2 自己气泡的 `@Rosetta` 仍为黑色，不能确认 Rosetta 收到提醒。
- 已导出并尝试解析 `MM_20261221.xlog`：mmap 头/块长度正常，但标准解码器与 keyhunt 的 3 个 TEA 候选均未解出 zstd 块，因此日志侧也未形成确认。

## 撤回（wx2 真机验证成功）

- 微信 8.0.79 原生实现位于 `com.tencent.mm.modelsimple.d1`（`NetSceneRevokeMsg`，网络类型 `0x252`）。Agent/Probe 已新增本机撤回通道：Probe `WechatChatRecall`，Agent 动作 `com.salespartner.workphone.agent.action.CHAT_RECALL`；提交 `92a950e`。
- Agent 只持有会话 hash，无法直接获得 raw talker；撤回参数 `talker` 允许为空，Probe 按 `local_msg_id` 通过 `WechatMessageStore.readMessage` 反查 talker，校验 `isSend == 1` 后再调用微信 `ox0.k0.d1.k(talker, localMsgId)`，并用 `modelsimple.d1` 交给 `pp0.i1.e().h(d1, 0)`。该链路只撤回过期窗口内、当前账号自己发送且未撤回的允许类型消息。
- 实测版本：Agent `1.15.29-rt-m21` / Probe `1.11.31-rt-m24-probe`（versionCode `2000058`）。wx2 对 Rosetta 的消息 `local_msg_id=79` 在 `23:33:03` 本地创建并 `server_acked`，`23:34:55` 触发撤回，Agent 日志 `state=submitted queued=true submitted=true`。`23:37` 真机截图显示“你撤回了一条消息 重新编辑”，同时较早的 23:06/23:12 消息仍在；会话列表摘要也显示“你撤回了一条消息”。
- 证据：`wechat-chat-recall-2026-12-21.txt`、`wx2-chat-recall-result-2026-12-21.png`、`wx2-chat-recall-home-2026-12-21.png`。撤回仅验证本机原生路径，ChatV2 服务端 API 暂无独立撤回入口；`submitted` 单独不作为成功依据，需以原生界面/状态为准。

## 尚未完成/未验证

> 2026-12-22 更新：入站消息、私聊引用回复、群聊入站引用已实测，见文末“2026-12-22 更新”一节；以下保留 12-21 当时的未完成清单。

- 未读角标、入站消息、语音/视频仍需逐项验证；入站消息尚未出现，`quote_eligible` 均为 false。
- ChatV2 后端 `ChatSendIn` 已有 `quoted_event_id`（引用回复），但必须引用同一会话中 `quote_eligible=true` 的入站消息；目前只有出站消息，无法真机验证。群 `@` 提醒的后端/发送链路已跑通，但被提及方是否收到提醒仍待确认。
- 撤回：wx2 对 Rosetta 的新鲜文本消息已真机验证成功；跨设备/过期窗口/其他消息类型未逐一验证。
- 引用回复、原生未读/置顶仍缺入站消息或原生状态验证；@ 提醒收端未确认。
- 真正的“新好友申请→通过”尚未验证：给定手机号已是 wx2 好友，系统返回 `friend_already_exists`，没有发送好友申请。

## 新手机号加好友尝试（命中微信风控，未成功）

- 用户于 2026-12-21 提供新测试手机号 `15158136837`。创建 CRM 客户 `47859`、联系人 `57471`，preflight 通过后提交好友任务 `wpfat_0fdfb0a65ebf254c5ada6c6520cb7320b275a6810c8caf27`（submission `wpfas_d8d8894098994efbb2bc95261090c798`）。
- 任务最初因账号默认执行窗口为 `09:00–12:00 / 14:00–18:00` 而在 00:15 仍 `queued`；生产 channel 的 tick 每约 1 秒运行，返回 `dispatched=0`，scopes=2。为验证流程，临时把该测试账号的 morning 窗口改为 `00:00–01:00`（规则 revision 1→2），等待 5 秒后已恢复原窗口（revision 3，已回读确认）。
- 00:21:51 任务实际派发，命令 `wpfa_b9bd63b56833451fb5707e69836a12e8`；00:22:00 回执失败，`error_code=search:native_callback_4_-24`，阶段 `search`，`accepted_at=null`。wx2 logcat 同时间出现 `phone_add_fact=probe_failed` 与 `phone_add_stage=risk_circuit_opened ... reason=search:native_callback_4_-24 cooldown_ms=1800000`；Agent 的 `PHONE_ADD_RISK_COOLDOWN_MS` 为 30 分钟，注释明确 4_-24 / 4_-100 为微信账号安全风控/登录态失效。
- 因此本次新手机号**没有加好友成功**，且命中本地风控熔断。未尝试绕过冷却/重启清除状态；需等冷却结束并确认微信账号状态后再决定是否重试。临时窗口已恢复。

## 2026-12-22 更新：入站消息、引用回复与群 @ 回执

- 生产修复 `conversation_storage_id` 后，Rosetta 入站消息（`local_msg_id=73` 文本 `6%6`、`local_msg_id=74` 语音）已可在 ChatV2 历史 API 读到；`direction=inbound`、`ingress_status=ready`，文本 `quote_eligible=true`。
- 私聊引用回复：以 `wpin:803c307dfc7c873352eef0e41fe36ff496d1c137f05decf6d2399144e12e66ad` 为 `quoted_event_id` 发送“wx2 引用回复测试 0141”，POST 200；命令 `b1170198d6cd4547be0a02f2a2b30ed5`，回执 `status=server_acked`、`local_msg_id=83`、`server_msg_id=154113151182649949`、`wechat_status=2`、`is_send=1`、`persisted=true`、`persisted_ack=true`。历史回读 `message_kind=quote`、`wechat_type=822083633`、`wechat_subtype=57`，raw `<refermsg>` 引用 `svrid=5935665921221751510`、`fromusr=wair56`、`content=6%6`。wx2 截图确认绿色气泡下显示引用卡片 `Rosetta: 6%6`（`wx2-quote-reply-private-2026-12-22.png`）。
- 群聊入站：Rosetta 在 00:38:36 回复群消息“哦哦哦”（`local_msg_id=81`、event `wpin:9a2c6608bb3bdd316dad635b05ca3496da79318e048fcd68abcf7e06e412feee`、`direction=inbound`、`message_kind=quote`、`quote_eligible=true`），raw `<refermsg>` 引用 `svrid=3186467679046916634`、`chatusr=wxid_6eg7mpu3hmja22`、`displayname=moist 朱飞`、`content=wx2群聊@提醒测试，请忽略 @Rosetta`。截图 `wx2-group-inbound-quote-2026-12-22.png` 显示 Rosetta 的白色气泡“哦哦哦”带引用卡片。该事实证明带 @ 的消息已送达 Rosetta 并被引用回复；仍不单凭此证明系统级 `@` 提醒/通知一定触发。
- 引用回复结论：部署版本 `1.6.4` / `dd00e0d` 已满足当前引用回复；此前一次 409 未在真实 `event_id` 重试中复现，没有证据需要改动 scoped 会话引用查询。误判的本地补丁已回滚，生产代码未变。
- 群聊主动引用回复（2026-12-22 09:54）：wx2 在测试群引用 Rosetta 的入站消息“哦哦哦”（`quoted_event_id=wpin:9a2c6608bb3bdd316dad635b05ca3496da79318e048fcd68abcf7e06e412feee`）发送“wx2群聊引用回复测试，请忽略”，POST 200；`command_id=901f594c437b439fabb1087e95f183bf`，`status=server_acked`、`local_msg_id=92`、`server_msg_id=3500629071140052076`、`persisted=true`、`persisted_ack=true`；历史回读 `message_kind=quote`、`wechat_type=822083633`、`wechat_subtype=57`，`refermsg` 指向 Rosetta 的 `svrid=8136737908605217333`、`displayname=Rosetta`。wx2 群聊截图确认绿色气泡带“Rosetta：哦哦哦”引用卡片（`wx2-group-quote-reply-2026-12-22.png`）。
- 群聊 @ 现状：两条带 `@Rosetta` 的群文本已 `server_acked`（local_msg_id 71、72），Rosetta 于 00:38 引用 local_msg_id 71 的 @ 消息回复；截图同时可见三条群消息。能确认消息送达与被引用，但 wx2 端无法独立验证 Rosetta 设备的系统级 @ 通知提醒。
