# AT Unix socket 加固模块

- 正式服务源：`../atmodemd.c`；本目录 `Android.bp` 构建 `mtk-radio-engine` 与固定只发 `AT\r` 的静态测试客户端 `g98_at_unix_client`。
- 在 WSL 且已有 `/opt/aosp` 时运行 `bash build_wsl.sh`。可用 `AOSP`、`JOBS` 环境变量覆盖路径和并发；脚本不使用工作区绝对路径或SSH凭据。
- `bin/` 保存本次五实例实际部署的对应构建产物。进入本目录执行 `sha256sum -c SHA256SUMS`；重建后必须重新验哈希，不能仅凭源文件推断二进制一致。
- 服务端仅监听 `/data/vendor/radio/atmodem.sock`，目录 `radio:radio 0770`、socket `0660`，`SO_PEERCRED` 只接受 UID 0/1001。GID 1001 是文件DAC条件，不替代daemon的UID鉴权。
- `../atmodem.rc` 与 `../../build/vendor-init/atmodem.rc` 使用 `-s /data/vendor/radio/atmodem.sock`。现有 `libreference-ril.so` 已支持 `-s`，不应替换该库。
- 最终验收结果和五节点证据以 `../../../docs/G98-AT与V4L2权限加固-20261212.md` 为准。
