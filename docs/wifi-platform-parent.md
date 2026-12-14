# 让 emulated Wi-Fi 网卡挂在 platform 总线上（hx.phys.net.phy 检查）

风险检查项 `hx.phys.net.phy` 的判定依据是容器里 `/sys/class/net/wlan0/device` 的真实路径：
落在 `/sys/devices/virtual/...` 下就判为 HIGH，落在 `/sys/devices/platform/...` 下才是 OK。

## 根因

`mac80211_hwsim` 的 mtk 定制版在 init 里用 `platform_device_register_simple("mtk_wmt_wifi")`
注册一个父设备，所有 `mtk_wifiN` 都挂到它下面。但 `exit_mac80211_hwsim()` 从来没有
`platform_device_unregister()`（只有 init 的错误路径里有），于是：

```
第一轮加载   父设备注册成功          -> /sys/devices/platform/mtk_wmt_wifi/mtk_wifi/mtk_wifiN
第二轮加载   kobject_add -EEXIST      -> g98_wifi_pdev = NULL
                                    -> /sys/devices/virtual/mtk_wifi/mtk_wifiN   <-- 检查判 HIGH
```

dmesg 里的证据：`sysfs: cannot create duplicate filename /devices/platform/mtk_wmt_wifi`，
调用栈为 `platform_device_register_resndata.constprop.0 [mac80211_hwsim]`。

## 改动

`build/patches/mac80211_hwsim-platform-parent.patch`：

1. init 遇到 `-EEXIST` 时用 `bus_find_device_by_name(&platform_bus_type, NULL, "mtk_wmt_wifi")`
   接管残留设备（配 `put_device()`），不再退化成 `/sys/devices/virtual`；同时删掉了原来
   `mtk_wmt_wifi_p` 这个备用名（它同样不释放，最多只能顶两次加载）。
2. exit 里补上 `platform_device_unregister(g98_wifi_pdev)`，之后卸载不再残留。

## 构建与安装（板端 192.168.5.111）

```sh
cd /root/kbuild/linux-6.18.y
patch -p1 < build/patches/mac80211_hwsim-platform-parent.patch   # 或手工按 diff 改
make -j8 M=drivers/net/wireless/virtual modules
cp drivers/net/wireless/virtual/mac80211_hwsim.ko \
   /lib/modules/6.18.48-ophub-g98/kernel/drivers/net/wireless/virtual/mac80211_hwsim.ko
depmod -a
```

已验证产物：2599416 字节，build id `ce3ef397fb13c3948fb0585aa87a1f57779247d7`，
`vermagic 6.18.48-ophub-g98 SMP preempt mod_unload aarch64`。

## 热替换（不重启整机）

```sh
/tmp/reload_hwsim.sh        # 先 g98-wifi-detach.sh wx1..wx5，再 g98-wifi-rebuild.sh 18
```

`g98-wifi-rebuild.sh` 会 rmmod/modprobe 并拉起 `g98-wifi-ap`，然后对每个运行中的容器跑
`g98-wifi-attach.sh`。热替换后容器里的 wlan0 会短暂掉线，需要重新扫描/关联一次。

## 验收

```sh
for n in 1 2 3 4 5; do
  docker exec wx$n readlink -f /sys/class/net/wlan0/device
done
```

五台都应输出 `/sys/devices/platform/mtk_wmt_wifi/mtk_wifi/mtk_wifiN`。

## 并入部署与重置流程（必读）

打补丁不是「在板子上手工生效一次」就完事：`g98-wifi-ap.service` 每次开机都会
`rmmod + modprobe`，重置（简单/深度）同样会停容器、重建网络，所以这个模块必须作为
部署产物的一部分，随交付流程一起落地，否则新板子/重置后的手机又会掉回 virtual 总线。

仓库里的固定位置：

```
cloudphone/deploy/hwsim/
├── mac80211_hwsim-6.18.48-ophub-g98.ko   # 补丁版模块（sha256 见 manifest.json）
├── manifest.json                        # 内核/vermagic/sha256/安装相对路径
├── install-hwsim.sh                     # --check / --install / --reload
└── README.md
```

接线：

1. `deploy/install.sh`：部署板端时把目录装到 `/root/g98-hwsim/` 并执行
   `install-hwsim.sh --install`（幂等安装 + depmod，不重载）。
2. `host/console3.board.py`：
   - `hwsim_state()` 在 `factory_reset()` 的预检阶段执行，模块文件缺失、板端安装不一致、
     或运行时出现 virtual 总线，都会在**清数据之前**抛错，不会产出带病手机。
   - `verify_wifi_phy()` 在 `initialize_reset_phone()` 的 `restore_net_for()` 之后验收
     容器 `wlan0` 的总线归属，非 platform 直接判失败。
3. `deploy/g98_make_recovery_bundle.sh`：恢复包带上 `/root/g98-hwsim`。

板端自检：

```sh
/root/g98-hwsim/install-hwsim.sh --check   # installed=ok running=platform 才算通过
```

