# 平台总线补丁版 mac80211_hwsim

风险项 `hx.phys.net.phy` 判定的是容器里 `/sys/class/net/wlan0/device` 的真实路径：
`/sys/devices/platform/...` 才是 OK，`/sys/devices/virtual/...` 判 HIGH。

`g98-wifi-ap.service` 每次开机都会 `rmmod mac80211_hwsim && modprobe ...`。未打补丁的模块
第二次加载时 `platform_device_register_simple()` 返回 `-EEXIST`，父设备丢失，所有
`mtk_wifiN` 落到 `/sys/devices/virtual`，检查必然 HIGH（详见
`docs/wifi-platform-parent.md`）。

所以这个模块不是「在板子上手工生效一次」就行：它必须是部署与重置流程的一部分。

## 文件

| 文件 | 说明 |
|---|---|
| `mac80211_hwsim-6.18.48-ophub-g98.ko` | 打补丁后构建的模块（2,599,416 字节） |
| `manifest.json` | 内核版本、vermagic、sha256/md5、安装相对路径 |
| `install-hwsim.sh` | 板端安装/校验器（`--check` / `--install` / `--reload`） |
| `../../build/patches/mac80211_hwsim-platform-parent.patch` | 源码补丁（唯一真相） |

## 接在哪

1. `deploy/install.sh`：部署板端时把本目录装到 `/root/g98-hwsim/`，并执行
   `install-hwsim.sh --install`（幂等安装 + depmod，不重载）。
2. `host/console3.board.py`：
   - `hwsim_state()` 在 `factory_reset()` 的预检里执行，模块文件/板端安装/运行时总线
     任一不合格就在清数据之前抛错，不会产出「网卡掉回 virtual」的手机。
   - `verify_wifi_phy()` 在重置初始化里 `restore_net_for()` 之后验收容器 wlan0 的总线路径。
3. `deploy/g98_make_recovery_bundle.sh`：恢复包带上 `/root/g98-hwsim`。

## 手工操作

```sh
/root/g98-hwsim/install-hwsim.sh --check          # 体检
/root/g98-hwsim/install-hwsim.sh --install        # 安装（备份旧文件）
/root/g98-hwsim/install-hwsim.sh --install --reload   # 热重载（五台短暂掉线）
```

构建（在有内核源码树的构建机上）：

```sh
cd /root/kbuild/linux-6.18.y
patch -p1 < cloudphone/build/patches/mac80211_hwsim-platform-parent.patch
make -j8 M=drivers/net/wireless/virtual modules
sha256sum drivers/net/wireless/virtual/mac80211_hwsim.ko   # 与 manifest.json 对齐
```
