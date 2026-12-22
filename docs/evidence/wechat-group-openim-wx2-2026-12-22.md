# wx2 群 1-9 企业微信外部成员排查（2026-12-22）

## 结论

- `1-9` 群存在 4 名成员：Rosetta、moist 朱飞（自己）以及两名企业微信外部成员（`@openim` 结尾的原始 ID）。
- Agent 旧版群名册用户名正则只允许 `[A-Za-z0-9_-]`，会把 `@openim` 成员丢弃；修复后群名册可同步 4 人，群邀请/移除目标也能匹配企业微信成员。
- 微信 `rcontact` 中两名企业微信成员的 `nickname`、`conRemark`、`alias` 均为空，`type=4`，`openImAppid=3552365301`，`descWordingId=4A6E9BE2AC4679D52B1081DADE5C113CRI01@im.wxwork`；`lvbuff` 为 130 字节二进制，不含可读昵称。
- `OpenIMWordingInfo` 有对应企业简称记录（`pinyin=KHY`、`quanpin=kuaihuoyun`，界面显示 `@快货运`）；`OpenIMArchive`、`OpenIMKefuContact` 对该用户名无记录。个人微信本地库未发现两名成员的个人显示名，群名册当前回退显示为“微信用户”。若要显示“姓名@快货运”，需继续定位微信客户端/服务端的 OpenIM 联系人名称解析能力，不能在 Probe 猜测或伪造姓名。

## 验证

- wx2 Agent m23（`1.15.31-rt-m23`）+ 稳定 Probe m33（`1.11.40-rt-m33-probe`）。
- `GET /api/channel/workphone/chat/v2/accounts/oneplus9-prod-698cbbbf83ac6009e1e33d4c/groups/4f34da4e978bdcf99b8c65e3bd1d529c2beb727261484c614baec8dc644e6908/members?user_id=32&full_roster=true` 返回 4 人；两名企业微信成员 `nickname` 为空，UI `display_name` 为“微信用户”。
- 临时诊断 Probe m34–m36 已回退，最终仅保留 Agent 侧 `@openim` 合法成员修复；契约测试 `PASS`。
