# wx2 channel heartbeat hotfix and friend-add verification (2026-12-21)

## Production bug

- Symptom: wx2 Agent heartbeat/system-control calls returned `request_rejected` with `020500`.
- Server log: `IntegrityError` / `UniqueViolation` on `workphone_channel_runtime_state_pkey`.
- Root cause: `command_polling.channel_generation()` read/wrote the global key
  `channel_generation`, but `ChannelRuntimeState` is tenant-scoped. Tenant 4 could not
  see the tenant 1 row, then tried to insert the same primary key.
- Fix: use the existing tenant-scoped key `channel_generation:{tenant_id()}` for both
  reads and inserts. Regression test covers tenants 1 and 4 independently.

## Rollout

- Commit: `e2fbda95c64307235bcb9152631bb14ed418203e` (PR #2 merged to main).
- Image: `sales-partner-workphone-channel:1.6.3`
  (`sha256:2be29bbe9c26c8a11a99fe7b32ee504c2571a475ca944708f5a3a27c60c1969a`).
- Production project: `sales-partner-1-0-12`; container
  `sales-partner-1-0-12-workphone-channel-1` is running and healthy.
- `WORKPHONE_CHANNEL_VERSION=1.6.3`, `WORKPHONE_GIT_COMMIT=e2fbda95...`,
  `WORKPHONE_BUILD_TIME=2026-12-21T09:22:27Z` persisted in `.env` and `release.env`.
- `channel-media-worker` was aligned to `1.6.3` using the existing 1.6.2 image because
  the two commits differ only in `server/command_polling.py` (worker does not use it);
  worker is healthy and no errors in logs.
- Channel `/health`: `{"ok":true,"service":"workphone-channel",...}`. No new
  `IntegrityError`/`UniqueViolation`/500 entries after rollout.

## Verification

- Restarted wx2 Agent at 17:32:33 CST. Requests then returned `status=200 outcome=ok`:
  heartbeat, `wechat-contacts/digest`, `system-control/commands`,
  `phone-add/commands`, `phone-add/receipts`, `group-invite/commands`, `commands`,
  `apps/desired`, etc. Later request_finish lines remain `status=200`.
- Friend-add task `wpfat_a013571defd19130f9eb6da3ec773fb0b6232dc4eb70bdba` for customer
  `47858` / contact `57470` reached:
  - `status=success`
  - `sent_at=2026-12-21T08:33:00Z`
  - `accepted_at=2026-12-21T09:32:36Z`
  - `remark_status=sent`, `remark_sent_at=2026-12-21T09:32:37Z`
- This confirms the queued friend-add task completed after the channel tenant fix;
  wx2 remains the only phone modified in this rollout.
