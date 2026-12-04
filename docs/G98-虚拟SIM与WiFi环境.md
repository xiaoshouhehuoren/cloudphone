# G98 虚拟 SIM/RIL 与 Wi-Fi 邻居环境（P0-1 / P0-2）

> 目标：把「无卡、单 AP、恒定 RSSI」的容器画像，改成与真机一致的「有卡有服务、多邻居 AP、RSSI 抖动」。
> 两条链路都是**宿主侧 + 容器侧双向配合**，任何一步缺失都会退回旧画像，排查时按下面顺序逐段验证。

## 1. P0-1 虚拟 SIM / RIL

### 1.1 链路总览

```
com.android.phone (RILJ)
   │  HIDL android.hardware.radio@1.1::IRadio/slot1
   ▼
/vendor/bin/hw/rild  ── vendor.rild.libpath=/vendor/lib64/libreference-ril.so
   │                     vendor.rild.libargs="-p 9106"
   ▼  TCP 127.0.0.1:9106
/vendor/bin/g98-vmodem  （虚拟 Modem，回 AT 指令）
```

### 1.2 四个必须同时存在的文件

| 文件 | 作用 | 缺失症状 |
| --- | --- | --- |
| `/vendor/bin/g98-vmodem` | 虚拟 Modem，监听 9106 | rild 无限重连，SIM 永远 UNAVAILABLE |
| `/vendor/etc/init/g98-radio.rc` | 开机 setprop rild libpath/libargs + 起 vmodem | rild 用不到 reference-ril，AT 链路不存在 |
| `/vendor/etc/vintf/manifest/android.hardware.radio.xml` | 声明 IRadio/ISap slot1 | hwservicemanager 拒绝注册，logcat 报 "Cannot find entry ... in either framework or device VINTF manifest" |
| `/system/framework/telephony-common.jar` | 打了两个 smali 补丁的 framework | com.android.phone 反复 NPE 崩溃 / 无 subscription |

### 1.3 两个 framework 补丁（为什么必须打）

本机 `libril.so` 只注册 HIDL **1.1**（`radioService[i]->registerAsService()`，源码见 `aosp/hardware_ril/libril/ril_service.cpp:8446`），
而 AOSP13 的 telephony 期望 1.2+ 的 CardStatus（含 iccid）与 1.4+ 的 SlotPortMapping：

1. **SlotPortMapping NPE**：`UiccController.onGetIccCardStatusDone` 直接读 `mSlotPortMapping.mPhysicalSlotIndex`，
   1.1 的 CardStatus 没这个字段 → NPE 循环。补丁在 `RadioResponse.smali` 的 V1_0 版 `responseIccCardStatus` 里
   构造一个空的 `IccSlotPortMapping` 塞进去。
2. **ICCID 为 null**：1.1 的 CardStatus 没有 iccid，`SubscriptionInfoUpdater.handleSimLoaded: IccID null`，
   `defaultSubId` 永远是 -1。补丁在同一方法里直接 `iput-object` 一个固定 ICCID 常量。

回编译命令（**`--api 33` 不能省**，否则报 Hidden API restrictions）：

```bash
cd /root/jt && java -jar apktool.jar b tcomp -o telephony-common-patched.jar --api 33
```

### 1.4 部署顺序（踩过的坑）

- **必须在容器 Running 时 `docker cp`**。容器 Stopped 时 cp 落到只读层，start 后被 init 的 bind mount 盖掉，
  症状是 `ls /vendor/...` 报 `Invalid argument` 或文件"消失"；且 mode 变 644，vmodem 无法执行 → 必须显式 `chmod 755`。
- `/vendor`、`/system` 在容器内可写但**不持久**，镜像未改；每次重建容器都要重铺。
- 改完 binary 必须整容器 `docker restart`。`setprop ctl.restart com.android.phone` 无效（服务不在 init 控制列表），
  `mount --bind` 换 jar 也无效（class 已加载、jar 已 mmap）。
- `ro.radio.noril` 是 ro 属性，只能改 `/vendor/build.prop` 后重启生效；容器重启即回滚，所以由 provision 脚本每次重做。

### 1.5 一键铺开

```bash
/root/g98-ril-provision.sh wx1 wx2 wx3 wx4 wx5
```

脚本会：比对 `/root/artifacts/` 下四个产物 → 有差异才 docker cp → detach Wi-Fi → docker restart →
等 boot_completed → 重新 attach Wi-Fi → 等 `gsm.sim.state=LOADED` → 打印 operator/type/defaultSubId。

### 1.6 验收标准

```bash
docker exec wx3 getprop gsm.sim.state                 # LOADED
docker exec wx3 getprop gsm.operator.numeric          # 46000
docker exec wx3 getprop gsm.network.type              # LTE
docker exec wx3 dumpsys isub | grep -m1 defaultSubId= # defaultSubId=1
docker exec wx3 dumpsys telephony.registry | grep mVoiceRegState
# mVoiceRegState=0(IN_SERVICE)  mDataRegState=0(IN_SERVICE)
# mOperatorAlphaLong=CHINA MOBILE  getRilVoiceRadioTechnology=14(LTE)
```

### 1.7 已知限制（不要当 bug 追）

- **CellIdentity 的 mMcc/mMnc 恒为 null**。`ril_service.cpp:3620 fillCellIdentityFromVoiceRegStateResponseString`
  用 `memset(..., -1, ...)`，LTE 分支只填 tac/ci；只有 data 路径在 `numStrings >= 13` 时取 mcc/mnc，
  而 reference-ril 的 `REG_DATA_STATE_LEN = 6`。要补只能改 framework 或换 AIDL radio HAL。
- **最高只能显示 LTE**。该 HIDL RIL 的枚举到 `RADIO_TECH_LTE_CA=19`，reference-ril 全文没有 NR 支持，
  声称 5G 需要 AIDL radio HAL。
- **vmodem 的 AT 应答细节**见 `cloudphone/docs/ril-at-spec.md`（738 行，含源码锚点）。几个最容易写错的：
  `AT+CTEC?` 必须回两个数（`+CTEC: 4,1f`），`AT+CSQ` 必须 14 个整数，CREG/CGREG 的 AcT 必须是 **hex**，
  `AT+CRSM` 的 fileid 是**十进制**（reference-ril.c:2068 用 %d 格式化）。

## 2. P0-2 Wi-Fi 邻居 AP 环境

### 2.1 拓扑

宿主 13 个 hwsim 射频（`modprobe mac80211_hwsim radios=13 channels=2`）：

| 射频 | 用途 | SSID / 频段 |
| --- | --- | --- |
| hwsim0 | 主 AP（容器都连这个） | TP-LINK_5G_A8F2 / ch149 VHT80 |
| hwsim1..hwsim6 | 容器 wx1..wx6 的 wlan0 | — |
| hwsim7..hwsim12 | 邻居 AP | CMCC-5G-A21 / ChinaNet-8F2c / Xiaomi_AX6000_5G / TP-LINK_2.4G_9C31 / HUAWEI-3A2F / MERCURY_5G_2C |

容器内扫描应稳定看到 **7 个 AP**（主 AP + 6 邻居），RSSI 由 `g98-wifi-drift.sh` 每 40~90s 抖 ±2dB。

### 2.2 射频归属：phy 是搬运单位，不是 netdev

- mac80211 的射频单位是 **phy**。单独把某个 `wlanN` 搬 netns，内核直接拒绝（`Invalid argument`）；
  `ip link set <无线口> netns` 还会报 `netns is immutable`。
- 搬 phy 会把名下所有 netdev 一起带走，所以**谁拥有哪颗 phy 必须唯一**，串号会让两个容器互相抢。
- 跨 netns 移动后 netdev 名字保留 → detach 先改名 `g98park<N>`，attach 按名字认领自己那份。
  这是唯一可靠的归属标记，**不要**改成"挑第一个空闲射频"。

### 2.3 为什么必须用 `/root/g98-netns`

`iw phy phyN set netns` 在容器里必然失败：
容器里的 `/sys` 是宿主 sysfs 的视图，已被 pin 进别的 netns 的 phy 在宿主侧根本看不到，iw 找不到名字就报 ENOENT。

`g98-netns` 直接用 nl80211 的 `SET_WIPHY_NETNS` + `NETNS_FD`，只认 **wiphy 序号**（从 `iw dev <if> info` 里拿）：

```bash
g98-netns phy  <wiphy_index> <pid>   # 整 phy 搬进目标 netns
g98-netns link <ifname>      <pid>   # 只搬单个 netdev（无线口会被内核拒绝，保留给普通网卡用）
```

**编译必须在宿主上做**：`gcc -O2 -Wall -o /root/g98-netns /root/g98-netns.c`。
不能用 NDK 产物 —— 那是 bionic 链接的 ELF，宿主 Debian 跑不起来，会报 `cannot execute: required file not found`。

### 2.4 三个脚本的分工

| 脚本 | 时机 | 作用 |
| --- | --- | --- |
| `g98-wifi-attach.sh <wxN>` | 容器 boot 后（wx-start / netup-all / provision 都会调） | 认领自己的 phy、改名 wlan0、设 MAC、连主 AP |
| `g98-wifi-detach.sh <wxN>` | **docker restart 之前**（wx-start 的 ensure_sensors 已挂钩） | 把容器自己的 phy 改名 g98park<N> 并搬回宿主 netns |
| `g98-wifi-rebuild.sh [radios]` | 仅当射频已经随旧 netns 销毁、宿主没得可分配时 | 重载 mac80211_hwsim + 重建主 AP/邻居 AP + 重新 attach 全部容器 |

**detach 不能省**：容器重启会销毁旧 netns，里面的 phy 跟着没；hwsim 射频总数是 modprobe 时定死的，
用光了补不回来，只能整模块重载（会踢掉所有容器的 wlan0，代价 2~4 分钟）。

### 2.5 排查清单

1. `ls /sys/class/ieee80211/` 与 `ip -o link show | grep -E 'wlan|hwsim|g98park'` —— 宿主还剩几颗 phy，有没有 parked 口。
2. `nsenter -t $(docker inspect -f '{{.State.Pid}}' wxN) -n iw dev` —— 容器里有几个无线口，各自 wiphy 序号。
3. 容器里有多个无线口 → 说明历史串号，把多余那颗 `g98-netns phy <idx> 1` 还回宿主。
4. `docker exec wxN cmd wifi list-scan-results | wc -l` —— 应为 7。
5. `docker exec wxN cmd wifi status | grep RSSI` —— 连接态应在 -35 ~ -45 附近并随时间小幅抖动。

### 2.6 踩坑记录

- `iw dev` 输出里 `Interface` 前面有制表符（`phy#N` 段缩进），awk 不能锚定 `/^Interface /`，否则永远匹配不到。
- `iw dev` 的 phy 段是 `phy#55`，而 `basename /sys/class/ieee80211/phy55` 是 `phy55`；拼 key 时要去掉 `phy` 前缀。
- `ip link set hwsim5 name wlan0` 曾把主 AP 占位口抢走导致主 AP 失联，改名之前必须确认 hwsim0 别名。
- `iw phy <phy> interface add` 偶发 `Too many open files in system (-23)`，重试即可。
- hwsim 只有 ch149 段能起 AP（ch36/ch44 报 `Unable to setup interface`）；2.4GHz 用 `hw_mode=g channel=1/6/11` 正常。
- hwsim 没有 RSSI 参数（`/sys/kernel/debug/ieee80211/phyXX/hwsim/rx_rssi` 写入报 Invalid argument），
  距离感只能靠 `iw dev <if> set txpower fixed N` 标定，下限 -50dBm。
