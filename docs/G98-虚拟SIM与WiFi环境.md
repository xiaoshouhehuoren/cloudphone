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
/vendor/bin/atmodemd     （虚拟 Modem，回 AT 指令）
```

### 1.2 四个必须同时存在的文件

| 文件 | 作用 | 缺失症状 |
| --- | --- | --- |
| `/vendor/bin/atmodemd` | 虚拟 Modem，监听 9106 | rild 无限重连，SIM 永远 UNAVAILABLE |
| `/vendor/etc/init/atmodem.rc` | 开机 setprop rild libpath/libargs + 起 atmodemd | rild 用不到 reference-ril，AT 链路不存在 |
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
/root/ril-provision.sh wx1 wx2 wx3 wx4 wx5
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

### 2.1 拓扑（2026-12-19 第二版：共享邻域 + 距离模型）

宿主 67 个 hwsim 射频（`modprobe mac80211_hwsim radios=67 channels=2`）。旧版 18 射频拓扑是历史状态：

| 射频 | 用途 | 说明 |
| --- | --- | --- |
| hwsim0 | 备用网口 wlan0 | 不再承载 BSS |
| hwsim1..hwsim6 | 容器 wx1..wx6 的 wlan0 | 整 phy 搬进容器 netns |
| hwsim7..hwsim61 | 55 个邻居位置（每台手机附近 11 个） | 每个位置一颗 phy、同信道 3 路 BSS，共 **165 路邻居 BSS**；group 位 0..54 |
| hwsim62..hwsim66 | 每台容器**自己的家宽 AP** | g98h1..g98h5，group 位 55..59，全部桥到 br0 |

每台手机有各自家宽 SSID/PSK/BSSID/频段/信道/RSSI（`g98-wifi.prop`），家宽名来自
`wifi_world.py` 的五组各 70 个生活化名称池，组间不相交、换代按 generation 轮转。
邻居 SSID 不再是固定 420 池轮发。`wifi_world.py` 按手机锚点所在 `0.01°` 地理格派生
4096 条互不重名的候选池；同一格的邻居槽位共享该池，初始按哈希取样保证 165 路活跃 BSS
不撞名，此后每槽位每 6 小时错峰前进到桶内下一个候选，后续扫描会逐步刷出池中尚未广播的
名字。命名构成：品牌 1024（25%，24 个品牌族/模板，单一家族占比均低于 3%）、
中文企业 1536（37.5%）、中文个人热点 1280（31.25%）、极客 256（6.25%）；
中文合计 2816（68.75%）。位置围绕其所属手机锚点分布。
手机以三组椭圆运动缓慢走动，距离经 `-32 - 25*log10(米)` 得到目标 RSSI，
阈值 `-83 dBm`（约 110m）；`g98-wifi-visible.sh` 每轮把当前能看到的邻居位并入该机 group。
因此五台既有共享邻域，也有各机独有的可见集合，且自己的家宽位始终保留。
无 persona geo 的机器使用稳定的 105m 半径回退锚点，中心 `30.249732,120.132461`；
有 persona geo 的机器以真实坐标作为锚点。

> 设计细节与命令：`wifi_world.py plan|masks|targets|simulate|home-ssids|ssids|pool-stats|rotation`。默认心跳 10s，
> 场景模型下五台约看到 22–33 个邻居位置、每小时有十余次进出变化；所有参数改动先用
> `simulate` 与 `tests/test_wifi_personalization.py` 做离线验证。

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
| `g98-wifi-rebuild.sh [radios]` | 仅当射频已经随旧 netns 销毁、宿主没得可分配时 | 重载 `mac80211_hwsim radios=67` + 重建 5 颗家宽与 55 颗邻居 phy + 重新 attach 全部容器 |
| `g98-wifi-visible.sh` | 定期 / 手工验收 | 由 `wifi_world.visibility_mask` 写各机 hwsim group，保留自己的家宽位 |
| `g98-wifi-drift.sh` | 常驻宿主进程 | 每 10s 用同一 `NOW` 更新邻居 AP 的 RSSI/可见性，并调用轮换脚本 |
| `g98-wifi-rotate.sh [NOW]` | 由 `g98-wifi-drift.sh` 调用，也可手工执行 | 读取 `wifi_world.py rotation`，只重启 SSID 需要换名的邻居 BSS；备份、回读 live SSID，失败恢复旧配置与旧 hostapd |

**detach 不能省**：容器重启会销毁旧 netns，里面的 phy 跟着没；hwsim 射频总数是 modprobe 时定死的，
用光了补不回来，只能整模块重载（会踢掉所有容器的 wlan0，代价 2~4 分钟）。

### 2.5 排查清单

1. `ls /sys/class/ieee80211/` 与 `ip -o link show | grep -E 'wlan|hwsim|g98park'` —— 宿主还剩几颗 phy，有没有 parked 口。
2. `nsenter -t $(docker inspect -f '{{.State.Pid}}' wxN) -n iw dev` —— 容器里有几个无线口，各自 wiphy 序号。
3. 容器里有多个无线口 → 说明历史串号，把多余那颗 `g98-netns phy <idx> 1` 还回宿主。
4. `docker exec wxN iw dev wlan0 scan | sed -n 's/^[[:space:]]*SSID: //p' | sort -u`
   —— 第二版部署后用实际扫描结果验收；旧版 2026-12-19 上午的 10/16/16/14 条是 18 射频第一版基线。
   `sort` 只用于去重计数，会改变原始顺序；`iw scan` 的原始输出不是 SSID 字典序，不要拿排序后的列表判断扫描顺序。
5. `docker exec wxN cmd wifi status | grep RSSI` —— 连接态应在 -35 ~ -45 附近并随时间小幅抖动。

### 2.6 踩坑记录

- `iw dev` 输出里 `Interface` 前面有制表符（`phy#N` 段缩进），awk 不能锚定 `/^Interface /`，否则永远匹配不到。
- `iw dev` 的 phy 段是 `phy#55`，而 `basename /sys/class/ieee80211/phy55` 是 `phy55`；拼 key 时要去掉 `phy` 前缀。
- `ip link set hwsim5 name wlan0` 曾把主 AP 占位口抢走导致主 AP 失联，改名之前必须确认 hwsim0 别名。
- `iw phy <phy> interface add` 偶发 `Too many open files in system (-23)`，重试即可。
- hwsim 只有 ch149 段能起 AP（ch36/ch44 报 `Unable to setup interface`）；2.4GHz 用 `hw_mode=g channel=1/6/11` 正常。
- **hwsim 的 `rx_rssi` 其实可写**，只是格式特殊：debugfs 属性是 `%lld`，内核 `hwsim_fops_rx_rssi_write`
  用 `(int)val` 解读并拒收 >=0 或 <-100 的值，所以**必须写 u64 补码十进制**：
  `echo 18446744073709551574 > /sys/kernel/debug/ieee80211/phyNN/hwsim/rx_rssi` = -42；写 `-42` 会 EINVAL。
  这条早期"不可写"的结论是错的，别再照抄。
- RSSI 是**发送方 phy** 算的：`rx_status.signal = data->rx_rssi + vif->bss_conf.txpower`。
  所以改接收方（容器自己的 phy）无效，必须调 AP 侧的 `rx_rssi` / 该 BSS 的 txpower。
- `mac80211_hwsim` 只有 ch149 段能起 5GHz AP；5GHz 要 VHT80 必须给 `ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]`
  与 `wmm_enabled=1`，否则 hostapd 报 `80/80+80 MHz: no second channel offset` + `Could not set channel`。
## 3. 每台机器的随机性（身份 + 射频观感）

> 动机：五台容器的 SIM 身份逐字节相同、Wi-Fi 观感完全相同（同一 SSID、同一组邻居、同一 RSSI），
> 对云端风控来说就是"五台手机是同一个人的批量设备"。真实世界里每台手机的 SIM、IMEI、
> 家里的路由器、能扫到的邻居都不一样。

### 3.1 两个"人格文件"（每台容器各一份，随 /data 持久）

| 文件（容器内） | 宿主侧真实路径 | 生成脚本 |
| --- | --- | --- |
| `/data/local/tmp/modem.prop` | `/srv/vmdata/<wx>/local/tmp/modem.prop` | `sim-identity.sh` |
| `/data/local/tmp/g98-wifi.prop` | `/srv/vmdata/<wx>/local/tmp/g98-wifi.prop` | `g98-wifi-identity.sh` |

modem.prop 字段：`iccid / imsi / imei / msisdn / mccmnc / oplong / opshort / spn`；
wifi.prop 字段：`brand / ssid / psk / bssid / band / channel / width / txpower / rssi / neighbors`。

`/data` 是**每台容器独占的 bind mount**，所以：同机重启不变（人格稳定，不会被判成"换卡/搬家"），
跨机必然不同（不会被聚类）。脚本都是"文件存在就复用"，重复 provision 不会洗掉身份。

### 3.2 SIM 身份怎么变成"真卡"

`atmodemd` 启动时从 `argv[3]` 读 `modem.prop`，并**现算**卡里的 EF 文件（不是硬编码）：

| 项目 | 处理 |
| --- | --- |
| EF_ICCID (2FE2) | ICCID 做 BCD-swap（`8986...` → `9868...`） |
| EF_IMSI (6F07) | 1 字节长度前缀 + BCD |
| EF_SPN (6F46) | ASCII + `0x01` 补位 |
| EF_MSISDN (6F40) | `%02X91` + BCD |
| `AT+CGSN` / `AT+CIMI` | 回各自的 IMEI / IMSI 裸数字 |

ICCID 还要能被 framework 看到：本机 libril 只注册 HIDL 1.1，1.1 的 CardStatus 没有 iccid 字段，
所以 smali 补丁 v3 把硬编码常量换成了 `SystemProperties.get("persist.vendor.radio.iccid", ...)`，
由 `ril-provision.sh` 运行时 `setprop` 成该机器自己的 ICCID（`persist.*` 落 /data，重启保留）。
属性名刻意选 AOSP 原生的 `persist.vendor.radio.iccid`（真机由 vendor RIL 写入），不用自定义命名 ——
`getprop` 的**键名**同样是风控可读面，带项目代号的键会被直接命中泄漏词表。

### 3.3 射频观感怎么做到"每台不同"

1. **家宽身份独立**：每台独占一颗 phy（hwsim62..hwsim66 → g98h1..g98h5），
   SSID/PSK/BSSID/频段/信道/RSSI 全来自各自 `g98-wifi.prop`；生活化名称池与 generation 规则见 3.3.1。
2. **邻居是共享物理世界**：hwsim7..hwsim61 的 55 个位置，每颗 phy 同信道 3 路 BSS（主路+两路附加），
   共 165 个邻居广播。位置围绕所属手机锚点，手机缓慢走动后距离变化。
3. **可见性由距离决定**：`wifi_world.py` 以 `RSSI=-32-25*log10(d)` 与阈值 `-83` 算各机可见邻居位，
   `g98-wifi-visible.sh` 只负责把 `家宽位 | 邻居位` 的 60 位掩码写进容器 phy group；
   同一邻居 AP 的 RSSI 是 AP 侧物理值，手机距离只决定它在不在该机的可见集合内。

### 3.3.1 生活化家宽名、地理 SSID 池与共享邻居世界（2026-12-19 第二版+地理池）

- `wifi_world.py` 是**唯一**的虚拟 Wi-Fi 世界模型与计划入口（宿主 `/root/wifi_world.py`，
  仅标准库）。`g98-wifi-ap.sh` 调 `plan` 生成 `world.neighbors.plan`（每行一颗邻居主 phy）
  与 `world.extras.plan`（每颗 phy 的两路附加 BSS）；`g98-wifi-visible.sh` 调 `masks`；
  `g98-wifi-drift.sh` 调 `targets` 更新 AP 侧 RSSI，并调用 `g98-wifi-rotate.sh` 按
  `rotation` 错峰换邻居 SSID。只要 `/root/wifi_world.py` 缺失，
  脚本会降级到旧固定行为并告警，不能把降级当成正常部署。
- 家宽 SSID：`wifi_world.PERSONAL_WIFI_SSIDS` 五组各 70 个（350 个，组间不相交；
  扩充生成名避开邻居池已用名）。`persona.py` 在 CN/HK/TW/MO 以 55% 概率选本机组，
  原有 RNG 的 6 个邻居位抽取改为等次数的空消耗，保证其它身份字段随机序列不变；
  `g98-wifi-identity.sh` 经 `wifi_world.py home-ssids --group <0..4> --pick <0..69>` 取候选，
  旧 50 项仅作 helper 缺失时的兜底。已有 persona/prop 的 SSID 不因升级改变，只在换代或
  `persona.py restyle-wifi` 显式改名时变动。
- 邻居世界：55 个位置（每台 11 个）围绕各机锚点（persona.geo 优先；无 persona 用
  稳定 105m 回退锚点）；每颗 phy 三路同信道 BSS，共 165 路活跃邻居 BSS。
  2.4G 用 ch1/6/11、5G 用 ch149/153/157/161，均 20MHz；BSSID 三地址由稳定哈希派生且
  避开冲突。165 路邻居 BSS 全程可见性受 group 位 0..54 控制，家宽位为 55..59。
- 地理 SSID 池：`geo_ssid_pool(cell)` 由 0.01° 网格坐标（`anchor_cell` 取 persona.geo，
  回退锚点用固定中心）稳定生成 4096 条唯一候选，单测验证不同格不相同、相邻/远处格交集
  低于 800，不撞家宽 350 名和旧 420 名录。池内按哈希打乱排序，候选构成为 24 个品牌族/
  模板共 1024 条、中文企业 1536 条（“商贸/工作室/有限公司/餐饮店/事务所”等后缀及
  “前台/会议室/访客网”等办公场景）、中文个人热点 1280 条（80 个昵称的各色
  “昵称的猫/咖啡/周末”等）、极客 256 条；常见单品牌前缀（含 TP-LINK、HUAWEI、
  ChinaNet、CMCC、ChinaMobile、Xiaomi 等）均低于池的 3%，35% 非中文名也分散在
  24 个品牌族/模板中，避免整片同款前缀。`site_ssids(serve_root, now)` 把同格所有活跃
  槽位（同格 132 个或单机 33 个等）分片到 4096 池上，每槽位初始相位按哈希错开、
  每 6 小时前进一个候选；同格共享池并跨格做命名冲突顺延，因此后续会逐步刷出此前
  尚未广播的名字，而不是把 4096 条同时广播。`iw dev` 对中文 SSID 回读为 `\xNN`
  转义，轮换脚本用 `ssid_display`/`ssid_matches` 同时匹配原名和该展示形式。
  实际扫描结果的原生顺序由内核/信道扫描决定；文档与终端展示里的 `sort -u`
  仅做去重统计，不代表真实顺序。
- 走动与 RSSI：每台位置是锚点上的三组周期椭圆（10–24m 主圈 + 4–12m 副圈），
  `site_view` 以路径损耗 `-32-25*log10(d)` 和阈值 `-83` 判可见；`visible_sites` /
  `visibility_mask` 只输出物理上可被该机收到的邻居位。邻居 AP 的 RSSI 由所属手机当前
  距离计算（同一 AP 对共享它的接收者不伪造不同 RSSI），全体的 `targets` 每 10s 重算，
  再叠加抖动；自己的家宽位始终保留。可见性与轮换由同一 `now` 计算，换名只重启发生
  变化的邻居 hostapd 单路，不动家宽、容器或已连接会话。默认参数离线模拟五台约 22–33 个邻居位置、
  每小时十余次进出变化，且共享集合不完全相同。
- 家宽改名仍用 `python3 persona.py restyle-wifi wx1 --dry-run`（支持 `--all`、`--json`、
  `--ssid`、`--no-apply`、`--force`）。新 `neighbor-extras.table` 仍记录附加项；
  **同一 phy 的附加 vif 必须先全部创建并保持 down，再逐个启动 hostapd**（否则后建 vif
  把前一个打回 managed，日志仍显示旧 AP-ENABLED），已有单测锁定这个两阶段顺序。

### 3.4 网络：br0 取代"共享 AP 网口"

所有家宽 BSS 都 `bridge=br0`（10.88.0.1/24），dnsmasq 绑 br0 发 10.88.0.101-199。
容器 IP 与之前一致（wx1 .182 / wx2 .166 / wx3 .151 / wx4 .150 / wx5 .165），
`g98-netup.sh` 里 `10.88.0.0/24` 的白名单规则可继续复用。

### 3.5 部署与验收

```bash
# 改了射频规划（旧 18 -> 当前 67）时：重载模块并全量重建（165 路邻居 BSS 构建时间较长，会短暂影响全部容器 Wi-Fi）
/root/g98-wifi-rebuild.sh

# 只重算当前掩码 / 查看世界（不重建 AP）
python3 /root/wifi_world.py simulate --serve-root /srv/vmdata
python3 /root/wifi_world.py masks --serve-root /srv/vmdata --run-dir /run/g98-wifi
python3 /root/wifi_world.py pool-stats --serve-root /srv/vmdata --run-dir /run/g98-wifi --now "$(date +%s)"
python3 /root/wifi_world.py rotation --serve-root /srv/vmdata --run-dir /run/g98-wifi --now "$(date +%s)" | head
/root/g98-wifi-visible.sh
/root/g98-wifi-rotate.sh "$(date +%s)"   # 手工触发一轮错峰换名（通常由 drift 每 10s 调用）

# 日常：生成/复用身份并铺到容器（都幂等）
/root/sim-identity.sh  wx1
/root/g98-wifi-identity.sh wx1
/root/ril-provision.sh wx1     # 顺带 setprop persist.vendor.radio.iccid
```

验收（每台都要互不相同）：

```bash
for c in wx1 wx2 wx3 wx4 wx5; do
  docker exec $c getprop persist.vendor.radio.iccid         # 五台五个值
  docker exec $c getprop gsm.sim.operator.numeric           # 46000/46002/46007/46008
  docker exec $c cmd wifi status | grep -m1 "WifiInfo: SSID" # 五个不同 SSID + 不同 RSSI
  docker exec $c iw dev wlan0 scan | sed -n 's/^[[:space:]]*SSID: //p' | sort -u
  # 第二版每个邻居位置同信道 3 路 BSS，扫描到的邻居 SSID 数约为此前每位置的 3 倍；
  # 以实际每机扫描集合及随时间进出变化为准（wx2 曾在旧版 Wi-Fi 关闭，验收时应确保启用）
done

# 宿主侧核对世界（2026-12-19 第二版）
cat /sys/module/mac80211_hwsim/parameters/radios     # 67
wc -l /run/g98-wifi/neighbors.table /run/g98-wifi/neighbor-extras.table  # 55 / 110
head -n 3 /run/g98-wifi/neighbors.table              # 列1接口/列9 hwsim 序号/列10 txpower
grep -c '^interface=' /run/g98-wifi/nb_*.conf
cat /run/g98-wifi/world.groups.tsv
```

**第二版生产验收（2026-12-19 15:03–15:16 +08:00，wx1–wx5）**：

- 重建后宿主 `radios=67`、170 路 `hostapd`（5 家宽 + 165 邻居 BSS）全部拉起，
  `g98-wifi-ap` active，`/root/g98-wifi-drift.sh` 进程在运行（该脚本没有独立 systemd
  单元，不能以 `systemctl is-active` 判断）；计划/世界表均已写入 `/run/g98-wifi/`。
- 五台 `cmd wifi status` 均处于 `Wifi connected`，各自关联不同家宽并取得 10.88.0.x 地址：
  wx1 `TP-LINK_5G_4b1b` -43dBm/10.88.0.178、wx2 `ChinaMobile-3228` -48dBm/10.88.0.197、
  wx3 `Xiaomi_AX3000_b113` -53dBm/10.88.0.162、wx4 `HUAWEI-01b6` -55dBm/10.88.0.116、
  wx5 `MERCURY_5G_b1c8` -50dBm/10.88.0.117；wx4 对网关 10.88.0.1 ping 通过。
- `iw dev wlan0 scan` 去重 SSID 数：wx1=85、wx2=82、wx3=88、wx4=73、wx5=85；
  wx4 首次扫描为瞬态空结果，15:12 重跑成功。五台邻居集合不完全相同，且数量远高于旧版基线的
  10/16/16/14。
- 15:15:35 在每台执行 `/root/g98-wifi-visible.sh` 后，用 `wifi_world.visibility_mask` 对照
  实际 `/sys/kernel/debug/ieee80211/phyN/hwsim/group`：五台全部 match=True（允许 ±2s），
  popcount = visible_sites + 1（保留各自家宽位），当时可见邻居位置约 25–30 个。
  注意 `/run/g98-wifi/world.groups.tsv` 只是基础家宽位记录，**不是**实际运行时可见性掩码。
- 15:12:54–15:13:56 每 12s 采样一次实际 group 共 6 轮：五台掩码均出现变化，
  此间 170 路 hostapd 与 `/root/g98-wifi-drift.sh` 进程保持正常，结束后五台仍关联各自 SSID/IP，
  家宽连接未被走动可见性更新中断。验证仅为只读查询/扫描，未清 `/data`、未重登微信。

**地理 SSID 池生产验收（2026-12-19 17:08–17:24 +08:00，wx1–wx5）**：

- 首次轮换有 22 次中文目标被判定失败并回滚，但 hostapd 日志为 `AP-ENABLED`；按
  `iw dev` 的 `\xNN` 展示形式补 `ssid_display`/`ssid_matches` 后重装。17:18 全量到期槽位
  完成，累计换名 166 次；日志的 failed=22 是修复前历史计数，回滚均恢复旧名。复核
  hostapd=170、`nb_conf=171`、`g98-wifi-drift.sh` pid 493262 运行；17:19:32 的两次换名
  属错峰周期正常到期。
- 17:23 `pool-stats`：`3024,12013`（wx1/wx2/wx3/wx5）4096 候选、活跃 132、未见 3964；
  `3025,12013`（wx4）4096、活跃 33、未见 4063。两格候选并集 7730（交集 462），相对
  当前 165 个活跃邻居 BSS 还有 7565 条未见候选。当前 165 个活跃邻居名里中文 104 条
  （63.0%）；单品牌前缀计数 TP-LINK=8、HUAWEI=7、CMCC=5、ChinaNet=5、Xiaomi=5。
- 实测 `iw dev wlan0 scan` 去重 SSID：wx1=94、wx2=91、wx3=79、wx4=82、wx5=76（各含
  1 个自家家宽名）；除自家家宽名外的扫描名全部来自 165 个活跃邻居名，中文邻居实际
  可见。原始 `iw scan` 顺序非字典序，整齐列表是 `sort -u` 的展示效果；此轮只换邻居
  SSID，五台仍连接原家宽，未清 `/data`、未重登微信、未改输入/相机链路。原始观测摘要
  见 `docs/evidence/wifi-geo-ssid-pool-2026-12-19.txt`。

### 3.6 归属命名（改一处要同步三处）

| 场景 | 名字 |
| --- | --- |
| 容器 N 的射频在宿主侧 | `g98ct<N>`（detach 后）/ `g98park<N>`（过渡态） |
| 容器 N 的射频在容器内 | `wlan0` |
| 家宽 AP 池 | `g98h1..g98h5`（**绝不能**被容器认领） |

`g98-wifi-attach.sh` 只认 `g98ct<N>` / `g98park<N>` / `wlan<N>` 三个名字，**已删除**
"随便挑一颗空闲 managed 射频"的兜底逻辑 —— 那段逻辑会把 `g98h*` 抢走，症状是某个家宽 AP
起不来（hostapd 报 `Could not read interface g98h1 flags: No such device`），而且容器拿到的
射频序号会漂移，重启后 Wi-Fi 观感不稳定。

### 3.7 已知限制

- 容器 phy 的 group 必须包含自己家宽那一位，否则扫不到、连不上。
- 一颗 phy 最多 4 个 AP vif，同 phy 多 BSS 必须同信道 —— 家宽 AP 一台一颗 phy，不要合并。
- **IMEI 没有对外暴露路径**：`persist.radio.imei` 取不到，`service call iphonesubinfo 1` 返回
  `Parcel(fffffffc ...)`（不支持）。vmodem 的 `AT+CGSN` 已回各自 IMEI，但 framework 侧没有消费方，
  要补需再打 framework 补丁；当前 IMEI 差异只落在 vmodem 日志与 EF 文件里。
- `persist.*` 只落 /data：`docker rm` 重建才丢，普通 restart 不受影响。

## 4. 风控复核（riskcheck v3）与去代号化

容器画像里最容易被风控命中的不是「虚拟化本身」，而是**我们自己留下的命名面和部署遗漏**。
风险检测 APK（`com.g98.riskcheck`）的三个判定点：`dbg.adb`、`id.integrity`、`leak.strings`。

### 4.1 三条硬风险的根因与修法

| 判定项 | 命中条件 | 当时的根因 | 修法 |
| --- | --- | --- | --- |
| `dbg.adb` | `Settings.Global.adb_enabled = 1` | `ril-provision.sh` 走 `docker restart`，不经过 `wx-start.sh`，adb 回到镜像默认 1 | provision 末尾补 `settings put global adb_enabled 0` + `ctl.stop adbd`；`atmodem.rc` 再加 `on property:sys.boot_completed=1` 兜底 |
| `id.integrity` | `ro.hardware.keystore` / `ro.boot.keymint` / `ro.hardware.tee` 三者全空且无 GMS | 这三条曾是运行时 `setprop ro.*`，**ro 段 boot 后只读，setprop 静默失败** | 改成往 `/vendor/build.prop` 追加三行（只追加、幂等），下次 boot 生效 |
| `leak.strings` | `getprop` 或 7 个文件（`/vendor/build.prop`、`/system/build.prop`、`/proc/cpuinfo`、`/proc/version`、`/proc/cmdline`、`/proc/1/cmdline`、`/proc/self/mountinfo`）命中词表 | ① P0-1 组件全名带项目代号（`init.svc.g98-vmodem`、`persist.vendor.g98.iccid`）② `androidboot.redroid_net_dns*` 变成 `ro.boot.redroid_net_dns1` ③ 某台 serial 带代号 | ① 全改中性名（`atmodemd` / `persist.vendor.radio.iccid`）② 删掉这三个 boot 参数（DNS 由 DHCP 下发）③ serial 换中性值 |

`persist.*` 改名后旧值仍留在 `/data/property/persistent_properties`（protobuf），必须**停容器**再清（运行中 property service 退出时会写回）：

```bash
docker stop wx1
/root/prop-strip.py /srv/vmdata/wx1/property/persistent_properties g98   # 自动备份 .bak
rm -f /srv/vmdata/wx1/property/persist.vendor.g98.iccid
docker start wx1 && /root/g98-wifi-attach.sh wx1
```

### 4.2 踩坑：`set -e` + `docker exec` 静默截断整条部署链

`ensure_virtual_identity()` 早期读 `/data/local/tmp/modem.prop`，而 `sim-identity.sh` 写的是
`/data/vendor/radio/modem.prop`。`docker exec sed` 对不存在的文件返回非 0，脚本开了 `set -e`，
**整条 wx-start.sh 在这一步退出**，后面的 `ensure_wifi_stack()` 再也不会执行。

症状不是报错，而是：容器起来了、RIL 正常，但 `/vendor/etc/wifi` 整个目录不存在，
`cmd wifi status` 恒为 `Wifi is disabled`，logcat 报
`android.hardware.wifi@1.0-service: failed to open /vendor/etc/wifi/vendor_hals`、
`Cannot start IWifi: 9`、`SupplicantStaIfaceHal: No HIDL or AIDL service available`。

排查口诀：**Wi-Fi 打不开先 `docker exec <C> ls /vendor/etc/wifi`，缺了就是 wifi stack 没铺，不是射频问题。**
补 stack 用 `bash /srv/redroid/wx-start.sh 5`（参数是数字，不是 `wx5`），铺完必须整容器 restart。

### 4.3 部署顺序（改任意一项都按这个顺序）

1. `/root/g98-wifi-detach.sh <C>`（不 detach 直接 restart，那颗 phy 会随旧 netns 一起消失）
2. `docker restart <C>`，等 `sys.boot_completed=1`
3. `/root/g98-wifi-attach.sh <C>`（attach 自带 orphan phy 兜底：容器重建后能领回宿主空闲射频）
4. `/root/g98-wifi-visible.sh` 刷新 group 掩码
5. 复核：`gsm.sim.state=LOADED` / `defaultSubId>=1` / `cmd wifi status` 有 IP / `getprop | grep -ci g98` = 0

### 4.4 验收基线（2026-12-04 实测，五台全部 score=0）

| 容器 | IP | SIM | 运营商 | SSID | RSSI | 可见 AP | ICCID | 泄漏命中 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| wx1 | 10.88.0.182 | LOADED | 46002 | TP-LINK_5G_cf4e | -56 | 4 | 89860011785878646347 | 0 |
| wx2 | 10.88.0.166 | LOADED | 46007 | ChinaNet-e82a | -35 | 5 | 89860077721361172461 | 0 |
| wx3 | 10.88.0.151 | LOADED | 46008 | Xiaomi_AX3000_23e2 | -39 | 4 | 89860080745881888578 | 0 |
| wx4 | 10.88.0.150 | LOADED | 46000 | HUAWEI-34fe | -40 | 6 | 89860049028482045248 | 0 |
| wx5 | 10.88.0.165 | LOADED | 46002 | MERCURY_5G_dc16 | -42 | 6 | 89860097839929567433 | 0 |

五台 `verdict=未发现明显风险`、`score=0`，87 项 = OK 62 / INFO 22 / PASS 3，RISK 0。

## 5. 一键生成/轮换身份：persona

`/root/persona.py` 把「身份」从脚本里的随机数改成**由出口派生的持久人格**。设计前提：

- **IP 是装机输入，不是运行时输入。** 出口不变 → 人格不变，`apply` 是幂等 no-op（<1s，不动容器）。
- **出口漂移只告警，绝不自动换人格。** 一次网络抖动不该变成一次身份变更（`audit` 只读，systemd timer 每 6h 跑）。
- **持久代理下 `--pin` 是主流做法**：装机时人工核对一次地理与运营商并写死，之后不再依赖免费 IP 库。
- 主身份放容器外 `/srv/vmdata/<C>/persona.json`；容器可见的只有渲染产物 `modem.prop` 与 `g98-wifi.prop`。
- 全局清单 `/srv/vmdata/persona-registry.json` 保证五台 ICCID/IMSI/IMEI/号码/SSID/BSSID/GPS 不撞车。

### 5.1 命令

```bash
# 体检一台代理（买之前筛 IP：hosting/代理标注/两库冲突）
persona.py inspect-proxy socks5://user:pass@host:1080

# 看每台容器当前的真实出口（direct 走 netns 内按 IP 直连；proxy 走宿主 --proxy）
persona.py probe --all [--json]

# 首次接管：派生 + 渲染 + 落盘 + 生效（--dry-run 只看不写）
persona.py adopt wx1 --proxy socks5://...:1080 --pin CN/Zhejiang/Hangzhou/ChinaMobile
persona.py adopt wx1 --dry-run          # 离线预览会变成什么

# 日常：与人格对齐（出口没变就是 no-op；重启后必须跑这一条）
persona.py apply --all

# 换代理 = 换人格（唯一会重建身份的操作，24h 冷却）
persona.py rotate wx1 --proxy socks5://new:1080 --reason 'switched to Ningbo Telecom'

# 长期监控：出口是否还和人格对得上（只告警）
persona.py audit --all --alert-cmd '/usr/bin/logger -t persona-drift ...'
persona.py show wx1 / export --out f.json / import f.json
persona.py registry / verify --all [--with-riskcheck]
```

退出码：`0` 正常 / `2` 探测失败 / `3` 一致性或唯一性失败 / `4` 代理不可达 / `5` 机房 IP 被拒 / `6` rotate 冷却 / `7` 出口漂移（人格仍生效） / `8` 人格与出口城市不符。

### 5.2 派生规则（IP 只提供约束，具体值在约束内随机后写死）

| 出口属性 | 约束住什么 |
| --- | --- |
| country | MCC、运营商体系、locale、时区、机型市场 |
| isp/asn | 运营商 → MNC（移动 46000/02/07/08、联通 46001/06/09、电信 46003/05/11、广电 46015），**以代理线路运营商为准，不看免费库 ASN** |
| region+city | MSISDN 号段、LAC/CI、GPS（城市内 ±0.05°）、时区 |
| mobile / hosting / proxy | hosting 是准入闸门（默认拒绝）；mobile 只影响蜂窝画像 |
| 家宽 ISP | SSID 品牌风格（移动 CMCC-5G-xxxx、电信 ChinaNet-xxxx、联通 ChinaUnicom-xxxx）与邻居品牌分布 |

种子：`seed = HMAC(/srv/vmdata/.persona-secret, container | egress_fp | generation)`，
`egress_fp = sha256(cc|region|city|asn|is_mobile)[:16]`。**不含 IP 本身** —— 出口 IP 是供应商内部实现，可能维护而变；城市/运营商才是不变量。

一致性硬校验（`verify` 会断言）：ICCID 的 issuer 段 == mccmnc、IMSI 前 5 位 == mccmnc、MSISDN 前缀属于该运营商、时区 == 城市时区、GPS 落在城市框内、5GHz 信道必须是 hwsim 支持的 149/157/161。

### 5.3 生效顺序（跳步会留下半截状态）

1. 写渲染产物 `modem.prop` / `g98-wifi.prop`（宿主侧，容器 bind mount 直接可见）
2. `setprop persist.vendor.radio.iccid`（persist 落 /data，重启后仍在）
3. Wi-Fi：`g98-wifi-home.sh <C>` 只重建这一台的家宽 BSS（几秒断网），不碰邻居和别的机器
4. SIM：**必须整容器重启**。`atmodemd` 在 boot 时读 `modem.prop`，而 `libreference-ril` 只在
   `RIL_Init` 时连一次 9106 —— 单独 `ctl.restart atmodemd` 会让 rild 握着死连接，
   症状是 `gsm.sim.state` 卡在 `NOT_READY` 或掉成 `CARD_NOT_PRESENT`。

### 5.4 巡检

`g98-persona-audit.service` + `.timer`（`OnBootSec=15min`，`OnUnitActiveSec=6h`，`Persistent=true`）每 6 小时跑一次
`persona.py audit --all --alert-cmd ...`，结果追加到 `/var/log/persona-audit.log`。**只告警，不重建。**

### 5.5 已知限制

- direct 模式下五台共享同一个出口 IP（板子 CGNAT），persona 只能让设备/号码/小区/SSID 互不相同，
  降低「同一人批量设备」的判定强度；要彻底分开必须每台一条独立代理出口。
- 免费 IP 库对住宅代理识别不准（`hosting=true` 准确，`proxy` 字段对住宅代理常为 false）；
  两库冲突时 `probe` 标 `conflicts`，`--strict` 下拒绝落地。
- `--pin` 与免费库归因可能矛盾，此时以 `--pin` 为准（这是持久代理下的正确做法）。

### 5.6 运维注记（实际部署踩到的三点）

1. **modem.prop 有两份路径**：旧版 `atmodem.rc` 的 argv[3] 是 `/data/local/tmp/modem.prop`，新版是 `/data/vendor/radio/modem.prop`。
   `persona.py` 两个路径都写（`modem_targets()`），否则会出现「persona 说 46007、`gsm.operator.numeric` 还是 46008」这种假不一致。
   根治办法是用 `cloudphone/host/atmodem.rc` 统一覆盖 `/vendor/etc/init/atmodem.rc`（docker cp + chmod 644 + 重启容器），然后删掉旧路径文件。
2. **`gsm.sim.operator.numeric` / `gsm.operator.numeric` 来自调制解调器读的 IMSI，不是 `persist.vendor.radio.iccid`。**
   所以改人格后必须让 `atmodemd` 真正重启（整容器 restart），并确认 `ps -A -o ARGS | grep atmodemd` 的 argv 指向新的 prop 路径。
3. **容器重启后如果 Android 已在无线口注入前启动，`wificond` 会缓存“没有 wiphy”，随后 Wi-Fi 卡在 disabled。** 现在 `g98-wifi-attach.sh` 只在“本次确实新注入 phy”时 `setprop ctl.restart wificond` 并等 `init.svc.wificond=running`，然后再 `svc wifi enable` 和连接；已有 wlan0 的后续 attach 不重启 wificond。boot 未完成时仍可能只搬射频就返回（`ip=none`），需稍后重试。批量脚本不能把 attach 早期的 `validated=NO` 当作最终结论：2026-12-18 冷启动实测约 1–2 分钟后关联/DHCP 自行完成，之后应以 `cmd wifi status`、`ip -4 addr show wlan0` 和 ping 复验。
4. `g98-wifi-attach.sh` 的孤儿射频兜底已允许认领 `wlan1`（`wlan0` 仍保留给主口），因为 `docker rm -f` 重建容器后旧 `g98ct<N>` 会随 netns 消失，只剩 wlan1 这类空余口。
5. **冷启动时 `mac80211_hwsim` 未必已加载。** `g98-wifi-ap.sh` 在 `set -o pipefail` 下对空 glob 执行 `ls | wc -l` 会以 status 2 退出，根本走不到 modprobe；脚本现在把无匹配按 0 射频处理。2026-12-18 已实测修复后的 AP 服务随重启自动起来。
