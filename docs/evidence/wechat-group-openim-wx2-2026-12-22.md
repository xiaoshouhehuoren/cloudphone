# wx2 群 1-9 企业微信外部成员排查（2026-12-22）

## 结论

- `1-9` 群有 4 名成员：Rosetta、moist 朱飞（自己）以及两名企业微信外部成员
  `25984981688157217@openim`、`25984985635367271@openim`。
- Agent 旧版群名册用户名正则只允许 `[A-Za-z0-9_-]`，会丢弃 `@openim` 成员；修复后群名册可同步 4 人。
- 微信 `rcontact` 中两名企业微信成员的 `nickname`、`conRemark`、`alias` 为空，`type=4`，
  `openImAppid=3552365301`；`quanPin` 分别为 `fanchenyao`、`chenkai`，`pyInitial` 为 `FCY`、`CK`。
  `lvbuff` 为 130 字节二进制，没有可读昵称；联系人运行时方法 `h2/g2/i2` 也只回退“微信用户”。
- `OpenIMWordingInfo` 仅提供企业简称 `@快货运`；`OpenIMArchive`、`OpenIMKefuContact` 无个人昵称。
- 2026-12-22 最终方案：Probe 从该群系统消息里的
  `"樊晨垚@快货运、陈凯@快货运"为企业微信用户`（以及 `$others$` 名单）提取姓名，
  将中文姓名转拼音后与 rcontact 的 `quanPin`（必要时 `pyInitial`）做唯一匹配，仅回填
  `@openim` 且原本昵称为空的成员；按群缓存 10 分钟，歧义时不猜测。
- 最终验证时 API 已返回真实姓名：**樊晨垚**、**陈凯**，不再回退“微信用户”。

## 实现

- `android/common/probe/.../GroupRosterReader.java`
  - rcontact 查询增加 `r.quanPin,r.pyInitial`；
  - `resolveOpenImNicknames()` 只在昵称为空的 `@openim` 成员上运行；
  - `readOpenImNames()` 读取该群最近 30 条含“企业微信用户”或 `@openim` 的系统消息；
  - `matchNames()` 用 `android.icu.text.Transliterator("Han-Latin")` 生成拼音，
    先唯一匹配全拼，再唯一匹配首字母；多个同名候选时不回填；
  - `OPENIM_NAME_CACHE` 每群缓存 10 分钟，成功后只在缓存刷新时打印一次
    `openim_nickname_resolved`；
  - 临时诊断（数据库表、lvbuff、联系人运行时、roomdata 十六进制、群消息）已全部删除。
- Agent 版本：`1.15.31-rt-m23`（versionCode `2000060`）；Probe 版本：`1.11.50-rt-m43-probe`（versionCode `2000077`）。

## 验证

- 清理诊断后重新构建并安装的 Probe：unsigned SHA-256
  `9335139bc3fbcf20559525a1fecd74d2102f1421b9b1e28aa74966cd4a2c68dc`；
  WorkPhone 签名包 SHA-256 `28b617ef6cdd578afcdcdbba5accad8a5779efadf54a0b2ddd18cdd8c3d3a46e`；
  签名证书 SHA-256 `07ead97511f90d9424fb0ab2caa96a0edea3dc670a82670513e01e426ef22c91`。
- 安装脚本先 `/root/g98-wifi-detach.sh wx2`，重启后再
  `/root/g98-wifi-attach.sh wx2`，避免直接重启导致 67 个 hwsim 射频全局重载、其他实例短时掉 Wi-Fi。
- 重启微信后 logcat：
  `openim_nickname_resolved user=25984985635367271@openim nickname=陈凯`；
  `openim_nickname_resolved user=25984981688157217@openim nickname=樊晨垚`；
  `probe_state=ready version=1.11.50-rt-m43-probe`。
- 生产接口（200）：
  `GET /api/channel/workphone/chat/v2/accounts/oneplus9-prod-698cbbbf83ac6009e1e33d4c/groups/4f34da4e978bdcf99b8c65e3bd1d529c2beb727261484c614baec8dc644e6908/members?user_id=32&full_roster=true`
  的 4 个 `display_name` / `nickname` 依次为 `Rosetta`、`樊晨垚`、`陈凯`、`moist 朱飞`。
- 注意：昵称只来自群系统消息里的姓名名单，并做唯一拼音匹配；如果微信没有给出名单或存在同名歧义，
  Probe 保留空昵称、不伪造。Agent 侧 `@openim` 用户名允许规则、群邀请/移除匹配此前已随 m23 提交。
