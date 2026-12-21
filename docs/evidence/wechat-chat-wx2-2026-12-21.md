# wx2 微信聊天真机验证（2026-12-21）

## 环境

- 生产网关：`https://sales.qlingtech.com`，用户 `user-6699`（user_id=32）。
- 设备：`wpdev_92baa404c9bd1be8a2f9fef7e29d6eb7afc9f24d4839d19a`。
- 微信账号：`oneplus9-prod-698cbbbf83ac6009e1e33d4c`（moist 朱飞），设备在线、Agent 在线。
- 会话：Rosetta，`contact_hash=9d46060767bce17819ac0d7d3969ec2630ecb64e02c203cf761287f835de9e94`。
- 全部写操作只针对已获授权的 wx2/Rosetta 会话。

## 会话/历史读取

- `GET /api/channel/workphone/chat/v2/accounts/{account}/messages?limit=100&q=Rosetta` 返回 Rosetta 会话，`send_eligible=true`。
- `GET .../messages?contact_hash=...&limit=20` 返回历史消息、`direction`、`message_kind`、`local_msg_id`、`created_at`、`delivery_status`。
- 群列表 `GET .../contacts?limit=100&conversation_type=group` 可返回群会话（如“垚垚垚”），本轮仅做只读验证，未向群发送。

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

## 会话动作（部分）

- `POST /api/channel/workphone/chat/actions` 的 `mark_unread`、`mark_read` 均返回 `ok=true`；由于 Rosetta 仅有出站消息，列表 `unread_count` 仍为 0，因此不能据此宣称“未读角标”已真机验证。

## 尚未完成/未验证

- 未读角标、入站消息、群聊发送、语音/文件/视频、引用回复、撤回（后端与前端均未发现该能力入口）、好友申请与通过流程仍需逐项验证。
- 本轮未改动 App/Channel 代码；以上为生产 API + wx2 真机的实测证据。
