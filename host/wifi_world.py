#!/usr/bin/env python3
"""wifi_world -- deterministic neighbourhood and distance model for G98 virtual Wi-Fi.

The old model leaked one topology to every container: five fixed home bits and six
fixed neighbour bits.  This module gives the five simulated phones a small,
shared neighbourhood instead.  Each neighbour radio sits near one phone's anchor;
the phones move slowly around their anchors, a deterministic path-loss model
decides which radios are currently in scanning range, and the helper emits both
the hostapd/neighbour plans and the per-phone hwsim visibility masks.

Only the Python standard library is needed on the host.  All decisions are
seeded from stable labels, persona files and wall-clock time, so restarting a
helper reproduces the same state without keeping mutable history.

Facts about the real hwsim layer that this model deliberately respects:
  * one radio (PHY) is one physical transmitter; the three BSSs on a radio have
    the same channel and group, and a container sees all of them together;
  * AP-side rx_rssi is a property of the AP PHY, so two containers that can see
    the same neighbour AP observe the same RSSI.  Visibility (group mask), not
    a fabricated per-receiver RSSI, is what varies with each phone's distance;
  * a phone's own home AP bit is always retained, even while its other visible
    neighbours change during a walk.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
import time
from functools import lru_cache

CONTAINERS = ("wx1", "wx2", "wx3", "wx4", "wx5")
SITES_PER_PHONE = 11
BSS_PER_SITE = 3
NEIGHBOR_SITE_COUNT = len(CONTAINERS) * SITES_PER_PHONE
NEIGHBOR_HWSIM_BASE = 7
HOME_HWSIM_BASE = NEIGHBOR_HWSIM_BASE + NEIGHBOR_SITE_COUNT
TOTAL_HWSIM_RADIOS = HOME_HWSIM_BASE + len(CONTAINERS)

HOME_GROUP = {name: 1 << (NEIGHBOR_SITE_COUNT + i)
              for i, name in enumerate(CONTAINERS)}

# About 110 m is the visibility boundary with these constants.  Radios beyond
# that radius are still configured and announce beacons on the host, but no
# phone's visibility mask includes them until its current position is close
# enough.  This is the same inverse relation as the old drift model:
# observed dBm ~= AP rx_rssi + BSS txpower.
RSSI_AT_ONE_METER = -32.0
PATH_LOSS_EXPONENT = 2.5
VISIBLE_MIN_RSSI = -83.0
PRIMARY_TX_DBM = 12
EXTRA_TX_DBM = (11, 10)

# Virtual fallback anchor area, used only for phones without a persona geo.
# Phones with persona geo are placed at that persona's real coordinates.
CENTER_LAT = 30.249732
CENTER_LON = 120.132461
METERS_PER_DEG_LAT = 110540.0
METERS_PER_DEG_LON = 111320.0 * math.cos(math.radians(CENTER_LAT))
FALLBACK_ANCHOR_RADIUS_M = 105.0

SITE_MIN_RADIUS_M = 14.0
SITE_MAX_RADIUS_M = 145.0

# Accepted 20 MHz combinations (none need DFS or an 80 MHz second segment).
NEIGHBOR_CHANNELS = (
    ("g", 1), ("g", 6), ("g", 11),
    ("a", 149), ("a", 153), ("a", 157), ("a", 161),
)

# Legacy neighbour names remain recognisable, while most of the 165 broadcast
# BSSs now come from deterministic pools below.  Keeping the first 18 names in
# the first six sites also gives operators something familiar in a scan.
LEGACY_NEIGHBOR_NAMES = (
    "CMCC-5G-A21", "ChinaNet-8F2c", "Xiaomi_AX6000_5G", "TP-LINK_2.4G_9C31",
    "HUAWEI-3A2F", "MERCURY_5G_2C", "一屋两人三餐四季", "CMCC-5G-7B2D",
    "小橘子的窝", "ChinaNet-3C7A", "Xiaomi_AX6000_0E7A", "404_NOT_FOUND",
    "TP-LINK_2.4G_5A7E", "不要连我WiFi", "HUAWEI-7C1A", "今晚吃火锅",
    "MERCURY_5G_6D90", "咖啡续命中",
)

_BRAND_TEMPLATES = (
    "ChinaNet-{h4}", "CMCC-{h4}", "CMCC-5G-{h4}", "ChinaMobile-{h4}",
    "Xiaomi_AX6000_{h4}", "TP-LINK_2.4G_{h4}", "TP-LINK_5G_{h4}",
    "HUAWEI-{h4}", "MERCURY_5G_{h4}", "Tenda_{h4}", "CU_{h4}", "CT-{h4}",
    "CBN-{h4}", "Redmi_{h4}", "ZTE_{h4}", "HONOR_{h4}", "H3C_{h4}",
)
_STYLE_PREFIXES = (
    "巷口", "楼下", "街角", "社区", "公园", "西湖", "运河", "江边", "山脚",
    "桥头", "市场", "小院", "屋顶", "阳台", "厨房", "客厅", "书房", "车库",
    "门卫", "便利店", "早餐铺", "奶茶店", "咖啡馆", "面包房", "小卖部",
    "自习室", "办公室", "宿舍楼", "渔具店", "理发店",
)
_STYLE_NOUNS = (
    "的猫", "的狗", "的WiFi", "的网", "的灯", "的咖啡", "的面包", "的晚风",
    "的雨声", "的烟火", "的月亮", "的星星", "的彩虹", "的云", "的小窝",
    "的食堂", "的便利店", "的吉他", "的绿植", "的花园", "的旧书", "的凉茶",
    "的橘子", "的柠檬", "的西瓜", "的奶茶", "的饺子", "的火锅", "的烤串",
    "的雪糕", "的周末", "的清晨", "的黄昏", "的夜",
)
_NEIGHBOR_OUIS = (
    "50:64:2b", "c0:5e:79", "78:11:11", "48:8e:ef", "1c:60:de", "c8:3a:35",
    "24:0a:64", "38:2c:4a", "ec:fa:bc", "34:ce:00", "d8:47:32", "f0:9c:e9",
    "ac:84:c6", "24:69:68", "28:6c:07",
)
_NEIGHBOR_CATALOG_TARGET = 420


def _digest(*parts):
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()


def _unit(*parts):
    return int.from_bytes(_digest(*parts)[:8], "big") / float(1 << 64)


def _two_pi():
    return 2.0 * math.pi


def valid_ssid(ssid):
    if not isinstance(ssid, str) or not ssid or ssid.strip() != ssid:
        return False
    if len(ssid.encode("utf-8")) > 32:
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 or ch == "|" for ch in ssid)


def _build_neighbor_catalog():
    names = list(LEGACY_NEIGHBOR_NAMES)
    seen = set(names)
    i = 0
    while len(names) < _NEIGHBOR_CATALOG_TARGET and i < 5000:
        template = _BRAND_TEMPLATES[i % len(_BRAND_TEMPLATES)]
        h4 = _digest("g98-wifi-world:brand-name:v1", i).hex()[:4].upper()
        name = template.replace("{h4}", h4)
        i += 1
        if valid_ssid(name) and name not in seen:
            seen.add(name)
            names.append(name)
    for prefix in _STYLE_PREFIXES:
        for noun in _STYLE_NOUNS:
            if len(names) >= _NEIGHBOR_CATALOG_TARGET:
                break
            name = prefix + noun
            if valid_ssid(name) and name not in seen:
                seen.add(name)
                names.append(name)
        if len(names) >= _NEIGHBOR_CATALOG_TARGET:
            break
    return tuple(names)


NEIGHBOR_SSID_CATALOG = _build_neighbor_catalog()
if len(NEIGHBOR_SSID_CATALOG) < 18 + (NEIGHBOR_SITE_COUNT * BSS_PER_SITE - len(LEGACY_NEIGHBOR_NAMES)):
    raise RuntimeError("neighbour SSID pool is too small")


def _assigned_names():
    rest = [n for n in NEIGHBOR_SSID_CATALOG if n not in set(LEGACY_NEIGHBOR_NAMES)]
    rest.sort(key=lambda n: _digest("g98-wifi-world:assign-name:v1", n))
    total = NEIGHBOR_SITE_COUNT * BSS_PER_SITE
    return tuple(LEGACY_NEIGHBOR_NAMES) + tuple(rest[:total - len(LEGACY_NEIGHBOR_NAMES)])


ASSIGNED_NEIGHBOR_NAMES = _assigned_names()
if len(set(ASSIGNED_NEIGHBOR_NAMES)) != len(ASSIGNED_NEIGHBOR_NAMES):
    raise RuntimeError("assigned neighbour SSID collision")

# 家宽 SSID 池：保留原来五组×10 个的生活化名字在前 50 项，再扩充到 5 组×70。
# 每台只从自己的那一组派生，候选不跨机；生成名避开邻居世界已用的名字，避免
# 一台手机自家路由器和附近热点重名。换名池不改变已有 persona.json 的 SSID。
PERSONAL_SSID_GROUP_SIZE = 70
_PERSONAL_SSID_POOL_TARGET = len(CONTAINERS) * PERSONAL_SSID_GROUP_SIZE
_BASE_PERSONAL_WIFI_SSIDS = (
    # wx1
    "一屋两人三餐四季", "小橘子的窝", "咖啡续命中", "清晨六点半", "榴莲披萨",
    "月亮不营业", "今天也要加油", "四季平安", "面包会有的", "奶油小方",
    # wx2
    "404_NOT_FOUND", "楼上别蹭网", "今晚吃火锅", "摸鱼办事处", "橘猫先生",
    "正在缓冲99%", "打工人基地", "周末不加班", "晚风和你", "懒人沙发",
    # wx3
    "不要连我WiFi", "咸鱼翻身中", "凌晨三点的猫", "来瓶冰可乐", "佛系青年",
    "一只小可爱", "奶茶续命", "早睡不可能", "追剧小分队", "干饭第一名",
    # wx4
    "清风徐来", "西瓜味夏天", "快乐老家", "山海藏深意", "人间烟火气",
    "多吃蔬菜", "猫狗双全", "楼下水果店", "慢热型选手", "向阳而生",
    # wx5
    "保持热爱", "发财暴富", "秋名山车神", "幸福一家人", "星星坠入梦乡",
    "生活明朗万物可爱", "明天也要开心呀", "小王的小窝", "有只猫叫年糕", "今天不想上班",
)
_PERSONAL_SSID_PREFIXES = (
    "401室", "302室", "501室", "601室", "202室", "二单元", "三单元", "五号楼",
    "六号楼", "老王家", "老李家", "老张家", "老陈家", "张阿姨家", "李阿姨家",
    "王阿姨家", "对门邻居", "楼下邻居", "自家", "窝在", "住在", "藏在", "有猫",
    "爱睡懒觉", "深夜", "追剧", "摸鱼", "加班", "干饭", "等风来", "周末", "清晨",
    "傍晚", "夏天", "冬天", "翻车", "摆烂", "充电中", "低调", "神秘", "认真搞钱",
    "回家", "路过", "喵星人", "猫主子", "铲屎官", "小王", "小李", "阿强", "阿珍",
)
_PERSONAL_SSID_NOUNS = (
    "WiFi", "无线网", "小窝", "信号", "信号格", "路由器", "猫窝", "小日子",
    "夜猫子", "打工人", "快乐老家", "小客厅", "大阳台", "充电站", "避风港",
    "秘密基地", "咖啡馆", "奶茶店", "便利店", "树洞", "星球", "星系", "雷达",
    "中转站", "信号塔", "小书房", "小屋", "小院子", "露台", "花园", "阳台",
    "饭桌", "沙发", "小猫咪", "橘猫", "柯基", "无线电", "流量包", "WiFi密码",
    "生活", "烟火气", "小确幸", "下午茶", "慢生活",
)


def _build_personal_ssid_pool():
    names = list(_BASE_PERSONAL_WIFI_SSIDS)
    seen = set(names)
    neighbor_names = set(NEIGHBOR_SSID_CATALOG) | set(ASSIGNED_NEIGHBOR_NAMES)
    generated = []
    for prefix in _PERSONAL_SSID_PREFIXES:
        for noun in _PERSONAL_SSID_NOUNS:
            name = prefix + "的" + noun
            if name in seen or name in neighbor_names or not valid_ssid(name):
                continue
            seen.add(name)
            generated.append(name)
    generated.sort(key=lambda n: _digest("g98-wifi-world:home-name:v1", n))
    need = _PERSONAL_SSID_POOL_TARGET - len(names)
    if len(generated) < need:
        raise RuntimeError("home SSID pool is too small")
    return tuple(names + generated[:need])


PERSONAL_WIFI_SSIDS = _build_personal_ssid_pool()

# 地理 SSID 池：同一片街区共享一套几千个候选，坐标网格格子即种子。
# 邻居 BSS 的当前名字从池中轮换取得；家宽池保持原 350 个不变。
GEO_SSID_POOL_SIZE = 4096
GEO_CELL_DEGREES = 0.01
NEIGHBOR_ROTATE_SECONDS = 6 * 60 * 60
_GEO_BRAND_COUNT = 1024
_GEO_BUSINESS_COUNT = 1536
_GEO_PERSONAL_COUNT = 1280
_GEO_GEEK_COUNT = 256

# 家庭路由/运营商模板池。权重刻意压低旧清单里最扎眼的三类，同时给
# 中小品牌和移动/联通/电信以外的宽带运营商留出明显份额。
# 每项: (种子标签, 权重, 模板 tuple)。模板里的 h4/d4 由哈希瞬时生成。
_GEO_BRAND_FAMILIES = (
    ("ChinaNet", 14, (
        "ChinaNet-{h4}", "ChinaNet_{h4}", "ChinaNet-5G-{h4}")),
    ("ChinaMobile", 22, (
        "CMCC-{h4}", "CMCC-5G-{h4}", "CMCC_{h4}", "ChinaMobile-{h4}",
        "ChinaMobile_5G_{h4}")),
    ("ChinaUnicom", 12, (
        "CU_{h4}", "CU-5G_{h4}", "ChinaUnicom_{h4}", "ChinaUnicom-{h4}")),
    ("ChinaTelecom", 12, (
        "CT_{h4}", "CT-{h4}", "CT-5G_{h4}", "ChinaTelecom_{h4}")),
    ("ChinaBroadnet", 5, (
        "CBN-{h4}", "CBN_{h4}")),
    ("TP-LINK", 16, (
        "TP-LINK_{h4}", "TP-LINK_5G_{h4}", "TP-LINK_2.4G_{h4}",
        "TP-LINK_XDR{d4}_{h4}", "TP-LINK_WR{d4}_{h4}",
        "TP-LINK_AX{d4}_{h4}")),
    ("HUAWEI", 15, (
        "HUAWEI-{h4}", "HUAWEI-5G_{h4}", "HUAWEI_{h4}",
        "HUAWEI-AX{d4}_{h4}")),
    ("Xiaomi", 13, (
        "Xiaomi_{h4}", "Xiaomi_AX3000_{h4}", "Xiaomi_AX6000_{h4}",
        "Xiaomi_R{d4}_{h4}", "Xiaomi_5G_{h4}")),
    ("Redmi", 7, (
        "Redmi_{h4}", "Redmi_5G_{h4}", "Redmi-AX{d4}_{h4}")),
    ("MERCURY", 8, (
        "MERCURY_5G_{h4}", "MERCURY_{h4}", "MERCURY_2.4G_{h4}")),
    ("Tenda", 8, (
        "Tenda_{h4}", "Tenda_5G_{h4}", "Tenda_AX{d4}_{h4}")),
    ("H3C", 6, (
        "H3C_{h4}", "H3C_5G_{h4}", "H3C-{h4}")),
    ("ZTE", 7, (
        "ZTE_{h4}", "ZTE-{h4}", "ZTE_5G_{h4}")),
    ("HONOR", 5, (
        "HONOR_{h4}", "HONOR-{h4}")),
    ("ASUS", 6, (
        "ASUS_{h4}", "ASUS_5G_{h4}", "ASUS_RT-{h4}")),
    ("Ruijie", 5, (
        "Ruijie_{h4}", "RG-{h4}", "Ruijie_5G_{h4}")),
    ("Netcore", 4, (
        "Netcore_{h4}", "NETCORE_{h4}")),
    ("NETGEAR", 3, (
        "NETGEAR_{h4}", "NETGEAR-5G_{h4}")),
    ("D-Link", 3, (
        "D-Link_{h4}", "DIR-{h4}")),
    ("GL.iNet", 2, (
        "GL.iNet_{h4}", "GL-{h4}")),
    ("OpenWrt", 5, (
        "OpenWrt_{h4}", "OpenWrt_5G_{h4}")),
    ("Ubiquiti", 2, (
        "Ubiquiti_{h4}", "UniFi_{h4}")),
    ("Nokia", 1, (
        "Nokia_{h4}",)),
    ("Motorola", 1, (
        "Motorola_{h4}",)),
)

_GEO_BUSINESS_NAMES = (
    "青禾", "云栖", "巷里", "初见", "和风", "安禾", "星野", "晨光", "暮色",
    "山海", "拾光", "知味", "寻味", "有间", "小满", "清欢", "南风", "北岸",
    "一诺", "万家", "家和", "邻里", "巷口", "街角", "桥头", "湖畔", "山间",
    "云上", "星河", "明月", "清风", "向阳", "木棉", "梧桐", "白桦", "松果",
    "青柠", "橙子", "柚子", "麦田", "稻香", "溪谷", "云溪", "竹影", "兰亭",
    "墨香", "书香", "听雨", "观澜", "望江", "云帆", "远航", "启明", "晨星",
    "旭日", "华灯", "暖光", "小城", "老巷", "东里", "西里", "南里", "北里",
    "新禾", "禾木", "简一", "素年", "素心", "原点", "方寸", "万象", "合众",
    "众诚", "诚达", "信达", "德顺", "恒通", "恒达", "兴盛", "盛达", "宏远",
    "宏图", "远达", "腾飞", "捷达", "顺达", "通达", "安达", "康宁", "康美",
    "美家", "佳家", "优家", "优品", "尚品", "臻品", "雅居", "雅舍", "美好",
    "金穗", "金桥", "银湖", "蓝湾", "翠庭", "芳华", "拾贝", "启航", "创想",
    "智汇", "智远", "云智", "数智", "领航", "卓越", "名匠", "匠心", "精工",
    "巧手", "天成", "天润", "润禾", "丰采", "丰年", "春华", "秋实", "春晖",
    "夏禾", "冬阳", "四季", "八方", "三江", "两湖", "一方", "乐享", "悦己",
    "悦家", "悦生活", "好日子",
)
_GEO_BUSINESS_TRADES = (
    "科技", "网络", "信息", "软件", "数码", "电脑", "通讯", "智能", "电子",
    "设计", "文化", "传媒", "广告", "策划", "会展", "餐饮", "咖啡", "茶饮",
    "烘焙", "甜品", "花艺", "家政", "教育", "培训", "托管", "口腔", "诊所",
    "中医", "药房", "健身", "瑜伽", "舞蹈", "琴行", "摄影", "影像", "美业",
    "美发", "美容", "装饰", "建材", "五金", "门窗", "家具", "家纺", "服饰",
    "服装", "纺织", "鞋业", "箱包", "包装", "印刷", "食品", "生鲜", "水果",
    "蔬菜", "宠物", "母婴", "玩具", "文具", "图书", "眼镜", "汽修", "汽车",
    "洗车", "物流", "货运", "快递", "仓储", "贸易", "商贸", "电商", "供应链",
    "机电", "安防", "照明", "水电", "工程", "安装", "维修", "租赁", "房产",
    "物业", "民宿", "酒店", "旅游", "财务", "会计", "税务", "法律", "律师",
    "人力", "咨询", "管理", "企划", "营销", "环保", "新能源", "生物", "农业",
    "园艺", "茶业", "酒业", "百货", "超市", "便利", "洗衣", "干洗", "钟表",
    "珠宝", "礼品", "办公", "快印", "人才", "研究院",
)
_GEO_BUSINESS_FORMS = (
    "工作室", "有限公司", "商行", "经营部", "事务所", "商贸部", "服务中心",
)
_GEO_LOCAL_AREAS = (
    "东门口", "南门口", "西门口", "北门口", "老街", "新街", "桥头", "桥南",
    "桥北", "湖滨", "河畔", "江边", "山脚", "巷口", "弄堂", "市场口",
    "社区旁", "公园旁", "学校旁", "医院旁", "车站旁", "地铁口", "广场边",
    "步行街", "美食街", "夜市", "小区门口", "菜场旁", "大院", "新村", "东区",
    "西区", "南区", "北区", "一楼", "二楼", "三楼", "临街", "转角", "对面",
    "楼下", "路口", "街尾", "巷尾", "牌坊口", "码头", "渡口", "塔下", "庙前",
    "祠堂边", "古树下", "花园里", "商业街", "中心街", "环城路", "人民路",
    "建设路", "解放路", "中山路", "文化路", "学院路", "科技路",
)
_GEO_LOCAL_SHOPS = (
    "便利店", "水果店", "早餐铺", "小面馆", "面馆", "小馆", "咖啡馆", "烘焙坊",
    "奶茶店", "花店", "药房", "诊所", "理发店", "洗衣店", "干洗店", "汽修店",
    "洗车行", "宠物店", "文具店", "打印店", "照相馆", "眼镜店", "茶行",
    "小超市", "麻辣烫", "烧烤店", "饺子馆", "馄饨铺", "火锅店", "川菜馆",
    "湘菜馆", "面点铺", "粮油店", "五金店", "水果捞", "甜品店", "手工坊",
    "裁缝铺", "修鞋铺", "钟表铺", "手机店", "数码店", "文具社", "书吧",
    "茶社", "瑜伽馆", "舞蹈室", "琴行", "画廊", "鲜花店",
)
_GEO_OFFICE_ENDPOINTS = (
    "办公", "办公网", "访客", "访客网", "前台", "会议室", "员工", "仓库",
    "门店", "售后", "接待处", "5G", "2.4G",
)
# 个人热点统一用“昵称 + 的 + 事物”组合：昵称与事物两个集合各自语法完整，
# 避免此前形容词/动作与任意名词随机拼接产生“喝茶的耳机”这类生硬句子。
_GEO_PERSONAL_OWNERS = (
    "小满", "小安", "小鹿", "小禾", "小橘", "小柚", "小柒", "小北",
    "小南", "小西", "小橙", "小葵", "小九", "阿橘", "阿木", "阿七",
    "阿宁", "阿澈", "阿远", "阿哲", "阿言", "团团", "糯米", "年糕",
    "汤圆", "可乐", "雪碧", "七七", "一一", "六六", "奶酪", "泡芙",
    "布丁", "栗子", "松果", "糖糖", "果果", "咖啡", "豆包", "小豆",
    "小七", "小五", "小四", "小十", "小鱼", "小猫", "小熊", "小兔",
    "小莓", "小丸子", "小樱桃", "小星星", "小月亮", "小太阳", "小云朵", "小叶子",
    "阿宝", "阿布", "阿丁", "阿飞", "阿海", "阿杰", "阿乐", "阿龙",
    "阿毛", "阿明", "阿米", "阿青", "阿然", "阿森", "阿文", "阿夏",
    "阿星", "阿阳", "阿宇", "阿泽", "阿川", "阿辰", "阿东", "阿峰",
)
_GEO_PERSONAL_NOUNS = (
    "的猫", "的狗", "的橘猫", "的柯基", "的WiFi", "的无线网", "的5G",
    "的小窝", "的家", "的厨房", "的书房", "的车库", "的阳台", "的小院",
    "的露台", "的周末", "的假期", "的咖啡", "的奶茶", "的面包", "的蛋糕",
    "的晚餐", "的火锅", "的烤串", "的西瓜", "的橘子", "的柠檬", "的绿植",
    "的花园", "的旧书", "的书桌", "的耳机", "的吉他", "的相机", "的电脑",
    "的路由", "的晚风", "的月亮", "的星星", "的日落", "的清晨", "的黄昏",
    "的小确幸", "的慢生活", "的梦", "的好运", "的发财梦", "的快乐",
)
_GEO_GEEK_TEMPLATES = (
    "HOME_{h4}", "HomeNet_{h4}", "Home-5G-{h4}", "Guest_{h4}",
    "Guest-5G-{h4}", "GuestWiFi_{h4}", "Office_{h4}", "Office-5G-{h4}",
    "Office_Guest_{h4}", "MeetingRoom_{h4}", "Staff_{h4}", "Visitor_{h4}",
    "IoT_{h4}", "SmartHome_{h4}", "SmartHome_5G_{h4}", "Printer_{h4}",
    "NAS_{h4}", "Lab_{h4}", "Studio_{h4}", "Studio_Guest_{h4}",
    "CoffeeShop_{h4}", "Cafe_{h4}", "FreeWiFi_{h4}", "NoSignal_{h4}",
    "LostInWifi_{h4}", "404_NOT_FOUND_{h4}", "WiFi_{h4}", "WiFi-5G_{h4}",
    "MyWiFi_{h4}", "Router_{h4}", "LAN_{h4}", "AP_{h4}", "GuestNetwork_{h4}",
    "HomeWiFi_{h4}",
)


def _allocate_counts(total, weights):
    """按权重把固定名额分给各命名家族，余数从余数最大者开始补齐。"""
    denom = float(sum(weights))
    raw = [total * float(w) / denom for w in weights]
    counts = [int(x) for x in raw]
    left = total - sum(counts)
    for i in sorted(range(len(raw)), key=lambda i: (-(raw[i] - counts[i]), i))[:left]:
        counts[i] += 1
    return counts


def _geo_index(d, slot, n):
    if slot == 3:
        return d[24] % n
    start = slot * 8
    return int.from_bytes(d[start:start + 8], "big") % n


def _geo_values(d):
    hx = d.hex().upper()
    return {"h4": hx[:4], "h6": hx[:6],
            "d4": "%04d" % (int(hx[4:8], 16) % 10000)}


def _geo_brand_names(cell, count, seen):
    weights = [item[1] for item in _GEO_BRAND_FAMILIES]
    counts = _allocate_counts(count, weights)
    out = []
    for (tag, _weight, templates), need in zip(_GEO_BRAND_FAMILIES, counts):
        have = 0
        attempt = 0
        while have < need and attempt < need * 40:
            d = _digest("g98-geo-ssid:v2", cell[0], cell[1], "brand", tag, attempt)
            name = templates[attempt % len(templates)].format(**_geo_values(d))
            attempt += 1
            if valid_ssid(name) and name not in seen:
                seen.add(name)
                out.append(name)
                have += 1
        if have != need:
            raise RuntimeError("geo SSID brand pool too small: %s" % tag)
    return out


def _draw_geo_names(cell, category, count, maker, seen):
    out = []
    attempt = 0
    limit = max(5000, count * 60)
    while len(out) < count and attempt < limit:
        d = _digest("g98-geo-ssid:v2", cell[0], cell[1], category, attempt)
        attempt += 1
        name = maker(d)
        if name and valid_ssid(name) and name not in seen:
            seen.add(name)
            out.append(name)
    if len(out) != count:
        raise RuntimeError("geo SSID %s pool too small" % category)
    return out


def _geo_short_business(d):
    brand = _GEO_BUSINESS_NAMES[_geo_index(d, 0, len(_GEO_BUSINESS_NAMES))]
    trade = _GEO_BUSINESS_TRADES[_geo_index(d, 1, len(_GEO_BUSINESS_TRADES))]
    return brand + trade


def _geo_formal_business(d):
    form = _GEO_BUSINESS_FORMS[_geo_index(d, 2, len(_GEO_BUSINESS_FORMS))]
    return _geo_short_business(d) + form


def _geo_premises_business(d):
    area = _GEO_LOCAL_AREAS[_geo_index(d, 0, len(_GEO_LOCAL_AREAS))]
    shop = _GEO_LOCAL_SHOPS[_geo_index(d, 1, len(_GEO_LOCAL_SHOPS))]
    brand = ""
    if d[24] % 2:
        brand = _GEO_BUSINESS_NAMES[_geo_index(d, 2, len(_GEO_BUSINESS_NAMES))]
    return area + brand + shop


def _geo_office_business(d):
    endpoint = _GEO_OFFICE_ENDPOINTS[_geo_index(d, 2, len(_GEO_OFFICE_ENDPOINTS))]
    sep = "_" if d[24] % 2 else "-"
    return _geo_short_business(d) + sep + endpoint


def _geo_personal_name(d):
    owner = _GEO_PERSONAL_OWNERS[_geo_index(d, 0, len(_GEO_PERSONAL_OWNERS))]
    noun = _GEO_PERSONAL_NOUNS[_geo_index(d, 1, len(_GEO_PERSONAL_NOUNS))]
    return owner + noun


def _geo_geek_name(d):
    template = _GEO_GEEK_TEMPLATES[d[24] % len(_GEO_GEEK_TEMPLATES)]
    return template.format(**_geo_values(d))


@lru_cache(maxsize=64)
def _geo_ssid_pool(cell):
    """同一 0.01° 网格内的 4096 个候选名；不同格子有不同抽样和排序。"""
    cell = (int(cell[0]), int(cell[1]))
    # 与家宽 350 个名字和旧邻居名单完全错开，避免把别人 IPTV 盒的名字
    # 误当成本机热点，也避免用户已经嫌弃的旧模板重新大量出现。
    seen = set(PERSONAL_WIFI_SSIDS) | set(NEIGHBOR_SSID_CATALOG)
    names = []
    names.extend(_geo_brand_names(cell, _GEO_BRAND_COUNT, seen))
    business = []
    business.extend(_draw_geo_names(
        cell, "business-short", 560, _geo_short_business, seen))
    business.extend(_draw_geo_names(
        cell, "business-formal", 400, _geo_formal_business, seen))
    business.extend(_draw_geo_names(
        cell, "business-premises", 400, _geo_premises_business, seen))
    business.extend(_draw_geo_names(
        cell, "business-office", 176, _geo_office_business, seen))
    names.extend(business)
    names.extend(_draw_geo_names(
        cell, "personal", _GEO_PERSONAL_COUNT, _geo_personal_name, seen))
    names.extend(_draw_geo_names(
        cell, "geek", _GEO_GEEK_COUNT, _geo_geek_name, seen))
    if len(names) != GEO_SSID_POOL_SIZE:
        raise RuntimeError("geo SSID pool has %d names, expected %d" %
                           (len(names), GEO_SSID_POOL_SIZE))
    # 用哈希排序而非字典序打乱；活跃扫描看到的顺序也就不会过于整齐。
    names.sort(key=lambda n: _digest(
        "g98-geo-ssid:rank:v2", cell[0], cell[1], n))
    return tuple(names)


def geo_ssid_pool(cell):
    """Public deterministic view of a geographic cell's SSID pool."""
    return _geo_ssid_pool((int(cell[0]), int(cell[1])))


def _build_bssids():
    bases = []
    used = set()
    for site in range(NEIGHBOR_SITE_COUNT):
        for attempt in range(4096):
            d = _digest("g98-wifi-world:bssid:v1", site, attempt)
            oui = _NEIGHBOR_OUIS[int.from_bytes(d[:2], "big") % len(_NEIGHBOR_OUIS)]
            last = d[2] % 250
            base = "%s:%02x:%02x:%02x" % (oui, d[3], d[4], last)
            if base in used:
                continue
            extras = []
            ok = True
            prefix = base.rsplit(":", 1)[0]
            for off in (1, 2):
                b = "%s:%02x" % (prefix, last + off)
                if b in used or b == base or b in extras:
                    ok = False
                    break
                extras.append(b)
            if not ok:
                continue
            used.update([base] + extras)
            bases.append((base, extras[0], extras[1]))
            break
        else:
            raise RuntimeError("could not allocate BSSIDs for neighbour site %d" % site)
    return tuple(bases)


_BSSIDS = _build_bssids()


class NeighborSite(object):
    __slots__ = ("index", "owner", "local_index", "band", "channel",
                 "bssid", "extras", "group", "hwsim")

    def __init__(self, index, owner, local_index, band, channel, bssid,
                 extras, group, hwsim):
        self.index = index
        self.owner = owner
        self.local_index = local_index
        self.band = band
        self.channel = channel
        self.bssid = bssid
        self.extras = extras
        self.group = group
        self.hwsim = hwsim

    @property
    def extra_interfaces(self):
        return ("g98h%02da" % self.hwsim, "g98h%02db" % self.hwsim)


def _build_sites():
    sites = []
    for i in range(NEIGHBOR_SITE_COUNT):
        band, channel = NEIGHBOR_CHANNELS[i % len(NEIGHBOR_CHANNELS)]
        sites.append(NeighborSite(i, CONTAINERS[i // SITES_PER_PHONE],
                                  i % SITES_PER_PHONE, band, channel,
                                  _BSSIDS[i][0], _BSSIDS[i][1:], 1 << i,
                                  NEIGHBOR_HWSIM_BASE + i))
    return tuple(sites)


SITES = _build_sites()


def _persona_geo(serve_root, c):
    try:
        with open(os.path.join(serve_root, c, "persona.json"), "r",
                  encoding="utf-8") as fh:
            doc = json.load(fh)
        geo = doc.get("geo") or {}
        lat = float(geo["lat"])
        lon = float(geo["lon"])
    except Exception:
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    return lat, lon


def anchor_position(c, serve_root=None):
    """Return the phone's anchor in metres relative to the fallback centre.

    A persona's real geo coordinates win.  Otherwise the anchor is a stable
    point in a small disk around CENTER_LAT/CENTER_LON.  The step from the
    persona coordinates (rather than a fresh random location) means resetting
    a persona changes its neighbourhood if the person's geo changes, while a
    missing persona still participates in the same local world.
    """
    geo = _persona_geo(serve_root, c) if serve_root else None
    if geo is not None:
        lat, lon = geo
        return ((lon - CENTER_LON) * METERS_PER_DEG_LON,
                (lat - CENTER_LAT) * METERS_PER_DEG_LAT)
    idx = CONTAINERS.index(c) if c in CONTAINERS else 0
    radius = FALLBACK_ANCHOR_RADIUS_M * math.sqrt(_unit("g98-wifi-anchor:r:v1", c))
    angle = _two_pi() * _unit("g98-wifi-anchor:a:v1", c)
    return radius * math.cos(angle), radius * math.sin(angle)


def anchor_cell(c, serve_root=None):
    """把一台手机的锚点落到 0.01° 经纬度网格，作为本地 SSID 池的种子。"""
    geo = _persona_geo(serve_root, c) if serve_root else None
    if geo is None:
        ax, ay = anchor_position(c, None)
        lat = CENTER_LAT + ay / METERS_PER_DEG_LAT
        lon = CENTER_LON + ax / METERS_PER_DEG_LON
    else:
        lat, lon = geo
    return (int(math.floor(lat / GEO_CELL_DEGREES)),
            int(math.floor(lon / GEO_CELL_DEGREES)))


def site_ssids(serve_root, now=None):
    """Return {site index: (primary, extra0, extra1)} for the current period.

    一个地理格子的 4096 个候选全部分给该格子内活跃的 BSS 槽位；任一时刻
    每个桶只取一个名字，因此同格 BSS 不会重名。每个槽位每 6 小时前进
    一个候选，相位和起点由哈希错开；跨格偶然撞名时沿本桶顺延。
    """
    if now is None:
        now = int(time.time())
    else:
        now = int(now)
    by_cell = {}
    for site in SITES:
        cell = anchor_cell(site.owner, serve_root)
        by_cell.setdefault(cell, []).append(site.index)
    chosen = {}
    used = set()
    for cell in sorted(by_cell):
        indexes = sorted(by_cell[cell])
        slots = [site_index * BSS_PER_SITE + bss_index
                 for site_index in indexes
                 for bss_index in range(BSS_PER_SITE)]
        pool = geo_ssid_pool(cell)
        base, remainder = divmod(len(pool), len(slots))
        cursor = 0
        for order, slot in enumerate(slots):
            size = base + (1 if order < remainder else 0)
            bucket = pool[cursor:cursor + size]
            cursor += size
            seed_parts = (cell[0], cell[1], slot)
            phase = int.from_bytes(
                _digest("g98-geo-ssid:phase:v2", *seed_parts)[:4],
                "big") % NEIGHBOR_ROTATE_SECONDS
            start = int.from_bytes(
                _digest("g98-geo-ssid:start:v2", *seed_parts)[:8],
                "big") % size
            ticks = (now + NEIGHBOR_ROTATE_SECONDS - 1 - phase) // NEIGHBOR_ROTATE_SECONDS
            pos = (start + ticks) % size
            name = bucket[pos]
            while name in used:
                pos = (pos + 1) % size
                name = bucket[pos]
            used.add(name)
            chosen[slot] = name
    result = {}
    for site in SITES:
        result[site.index] = tuple(
            chosen[site.index * BSS_PER_SITE + bss_index]
            for bss_index in range(BSS_PER_SITE))
    return result


def phone_position(c, now, serve_root=None):
    """Smooth, deterministic walk around the anchor: a sum of two ellipses."""
    ax, ay = anchor_position(c, serve_root)
    t = float(now)
    p1 = 190.0 + 130.0 * _unit("g98-wifi-walk:p1:v1", c)
    p2 = 260.0 + 190.0 * _unit("g98-wifi-walk:p2:v1", c)
    a1 = 10.0 + 14.0 * _unit("g98-wifi-walk:a1:v1", c)
    a2 = 4.0 + 8.0 * _unit("g98-wifi-walk:a2:v1", c)
    ph1 = _two_pi() * _unit("g98-wifi-walk:ph1:v1", c)
    ph2 = _two_pi() * _unit("g98-wifi-walk:ph2:v1", c)
    th1 = _two_pi() * (t % p1) / p1 + ph1
    th2 = _two_pi() * (t % p2) / p2 + ph2
    return (ax + a1 * math.cos(th1) + a2 * math.cos(th2),
            ay + a1 * math.sin(th1) + 0.7 * a2 * math.sin(th2))


def site_position(site, serve_root=None):
    ax, ay = anchor_position(site.owner, serve_root)
    u = _unit("g98-wifi-site:r:v1", site.index)
    radius = SITE_MIN_RADIUS_M + (SITE_MAX_RADIUS_M - SITE_MIN_RADIUS_M) * (u ** 0.8)
    angle = _two_pi() * _unit("g98-wifi-site:a:v1", site.index)
    return ax + radius * math.cos(angle), ay + radius * math.sin(angle)


def distance_m(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def path_loss_rssi(distance):
    if distance < 1.0:
        distance = 1.0
    return int(round(RSSI_AT_ONE_METER - 10.0 * PATH_LOSS_EXPONENT * math.log10(distance)))


def site_view(phone, site, now, serve_root=None):
    """Return (visible, predicted_rssi_at_phone).  This is the ground truth."""
    ph = phone_position(phone, now, serve_root)
    sp = site_position(site, serve_root)
    rssi = path_loss_rssi(distance_m(ph, sp))
    return rssi >= VISIBLE_MIN_RSSI, rssi


def visible_sites(phone, now, serve_root=None):
    return [s for s in SITES if site_view(phone, s, now, serve_root)[0]]


def visibility_mask(phone, now, serve_root=None):
    mask = HOME_GROUP[phone]
    for s in visible_sites(phone, now, serve_root):
        mask |= s.group
    return mask


def visible_home_ssid(phone, serve_root):
    """Return the home SSID from the persona-derived prop, or None if missing."""
    prop = os.path.join(serve_root, phone, "local", "tmp", "g98-wifi.prop")
    try:
        with open(prop, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("ssid="):
                    return line[len("ssid="):].rstrip("\r\n")
    except OSError:
        return None
    return None


def neighbor_primary_rssi(site, serve_root=None, now=None):
    """One physical AP value, set from its owner's home anchor distance.

    Shared viewers necessarily read the same AP-side value on hwsim.  The
    per-phone distance to this AP is still real: it controls whether that
    phone's hwsim group includes the transmitter at all.
    """
    if now is None:
        point = anchor_position(site.owner, serve_root)
    else:
        point = phone_position(site.owner, int(now), serve_root)
    d = distance_m(point, site_position(site, serve_root))
    return max(-99, path_loss_rssi(d))


def plan_rows(serve_root, now=None):
    names_by_site = site_ssids(serve_root, now)
    neighbor_rows = []
    extra_rows = []
    for site in SITES:
        names = names_by_site[site.index]
        rssi = neighbor_primary_rssi(site, serve_root, now)
        neighbor_rows.append((site.hwsim, names[0], site.band, site.channel,
                              site.bssid, site.group, rssi, PRIMARY_TX_DBM))
        for extra_index in range(2):
            extra_rows.append((
                site.extra_interfaces[extra_index], site.hwsim, names[extra_index + 1],
                site.band, site.channel, site.extras[extra_index],
                EXTRA_TX_DBM[extra_index],
            ))
    return neighbor_rows, extra_rows


def _atomic_lines(path, lines):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".wifi-world-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            for line in lines:
                fh.write(line + "\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_plans(serve_root, run_dir, now):
    neighbor_rows, extra_rows = plan_rows(serve_root, now)
    _atomic_lines(os.path.join(run_dir, "world.neighbors.plan"),
                  ["|".join(str(x) for x in row) for row in neighbor_rows])
    _atomic_lines(os.path.join(run_dir, "world.extras.plan"),
                  ["|".join(str(x) for x in row) for row in extra_rows])
    # The current numeric group assignment (not the legacy small integer mask)
    # is useful for diagnostics and for the owner-controlled read-back check.
    _atomic_lines(os.path.join(run_dir, "world.groups.tsv"),
                  ["%s\t%d" % (c, HOME_GROUP[c]) for c in CONTAINERS])


def mask_rows(serve_root, run_dir, now, only=None):
    rows = []
    homes_path = os.path.join(run_dir, "homes.table")
    home_rows = []
    try:
        with open(homes_path, "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.rstrip("\r\n").split("|")
                if len(parts) >= 5 and parts[0] in CONTAINERS:
                    home_rows.append(parts[0])
    except OSError:
        home_rows = []
    candidates = [c for c in CONTAINERS if c in home_rows] if home_rows else list(CONTAINERS)
    if only:
        candidates = [c for c in candidates if c == only]
    for c in candidates:
        rows.append((c, visibility_mask(c, now, serve_root), len(visible_sites(c, now, serve_root))))
    return rows


def target_rows(serve_root, run_dir, now):
    """Per-current-existing-interface targets for the drift daemon.

    A site's RSSI follows its owner phone's changing distance.  Since hwsim
    has one AP-side rx_rssi per radio, another phone that shares the same AP
    observes that same value; its own distance only decides visibility.
    """
    by_hw = {}
    try:
        with open(os.path.join(run_dir, "neighbors.table"), "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.rstrip("\r\n").split("|")
                if len(parts) >= 9:
                    # old 8-column rows are ignored; new rows carry hwsim number and txp.
                    by_hw[str(parts[8])] = (parts[0], parts[9] if len(parts) > 9 else str(PRIMARY_TX_DBM))
    except OSError:
        pass
    rows = []
    for site in SITES:
        if str(site.hwsim) not in by_hw:
            continue
        iface, txp = by_hw[str(site.hwsim)]
        rssi = neighbor_primary_rssi(site, serve_root, now)
        viewers = sum(1 for c in CONTAINERS if site_view(c, site, now, serve_root)[0])
        rows.append((iface, rssi, txp, viewers))
    return rows


def rotation_rows(serve_root, run_dir, now):
    """Return (iface, site, bss, desired_ssid) for live neighbour BSS only.

    主 BSS 的实际接口名来自启动时生成的 neighbors.table（可能被重命名），
    附加 BSS 使用 wifi_world.py 固定分配的 g98hNNx 名。只输出 run_dir 中
    确有 hostapd 配置的邻居接口，绝不包含五台家宽 AP。
    """
    names_by_site = site_ssids(serve_root, now)
    primary = {}
    try:
        with open(os.path.join(run_dir, "neighbors.table"), "r",
                  encoding="utf-8") as fh:
            for line in fh:
                parts = line.rstrip("\r\n").split("|")
                if len(parts) >= 9 and parts[0] and parts[8].isdigit():
                    primary[int(parts[8])] = parts[0]
    except OSError:
        pass

    def has_config(iface):
        return os.path.exists(os.path.join(run_dir, "nb_%s.conf" % iface))

    rows = []
    for site in SITES:
        names = names_by_site[site.index]
        iface = primary.get(site.hwsim)
        if iface and has_config(iface):
            rows.append((iface, site.index, 0, names[0]))
        for extra_index, iface in enumerate(site.extra_interfaces, 1):
            if has_config(iface):
                rows.append((iface, site.index, extra_index, names[extra_index]))
    return rows


def _cmd_plan(args):
    write_plans(args.serve_root, args.run_dir, args.now)
    neighbor_rows, extra_rows = plan_rows(args.serve_root, args.now)
    print("wifi_world: planned %d neighbour radios / %d BSS, %d extras" %
          (len(neighbor_rows), len(neighbor_rows) * 3, len(extra_rows)))
    return 0


def _cmd_masks(args):
    for c, mask, count in mask_rows(args.serve_root, args.run_dir, args.now, args.only):
        print("%s|%d|%d" % (c, mask, count))
    return 0


def _cmd_ssids(args):
    """Print the current per-BSS names for offline checks and diagnostics."""
    names_by_site = site_ssids(args.serve_root, args.now)
    for site_index in sorted(names_by_site):
        for bss_index, name in enumerate(names_by_site[site_index]):
            print("%d|%d|%s" % (site_index, bss_index, name))
    return 0


def _cmd_rotation(args):
    """Print the desired SSID for each currently configured neighbour BSS."""
    for iface, site, bss, name in rotation_rows(args.serve_root, args.run_dir,
                                                args.now):
        print("%s|%d|%d|%s" % (iface, site, bss, name))
    return 0


def _cmd_pool_stats(args):
    """Show current geographic cells, live slots and unused candidate counts."""
    names_by_site = site_ssids(args.serve_root, args.now)
    cells = {}
    for site in SITES:
        cell = anchor_cell(site.owner, args.serve_root)
        entry = cells.setdefault(cell, {"owners": set(), "sites": []})
        entry["owners"].add(site.owner)
        entry["sites"].append(site.index)
    print("cell|phones|pool|active_bss|currently_unseen|rotate_seconds")
    for cell in sorted(cells):
        entry = cells[cell]
        active = set()
        for site_index in entry["sites"]:
            active.update(names_by_site[site_index])
        pool = geo_ssid_pool(cell)
        print("%d,%d|%s|%d|%d|%d|%d" % (
            cell[0], cell[1], ",".join(sorted(entry["owners"])), len(pool),
            len(active), len(pool) - len(active), NEIGHBOR_ROTATE_SECONDS))
    return 0


def _cmd_home_ssids(args):
    if args.group < 0 or args.group >= len(CONTAINERS):
        raise SystemExit("home-ssids: --group must be 0..%d" % (len(CONTAINERS) - 1))
    if args.pick < 0 or args.pick >= PERSONAL_SSID_GROUP_SIZE:
        raise SystemExit("home-ssids: --pick must be 0..%d" % (PERSONAL_SSID_GROUP_SIZE - 1))
    print(PERSONAL_WIFI_SSIDS[args.group * PERSONAL_SSID_GROUP_SIZE + args.pick])
    return 0


def _cmd_targets(args):
    for iface, rssi, txp, viewers in target_rows(args.serve_root, args.run_dir, args.now):
        print("%s|%d|%s|%d" % (iface, rssi, txp, viewers))
    return 0


def _cmd_simulate(args):
    """Print compact statistics useful during offline tuning and preflight."""
    times = [args.start + i * args.step for i in range(args.samples)]
    print("phone\tscans(min/median/max)\tdistinct_sites\tchanges")
    for c in CONTAINERS:
        counts = []
        seen = set()
        previous = None
        changes = 0
        for t in times:
            vis = visible_sites(c, int(t), args.serve_root)
            ids = {s.index for s in vis}
            counts.append(len(ids))
            seen.update(ids)
            if previous is not None and ids != previous:
                changes += 1
            previous = ids
        counts.sort()
        med = counts[len(counts) // 2] if counts else 0
        print("%s\t%d/%d/%d\t%d\t%d" % (c, counts[0] if counts else 0, med,
                                        counts[-1] if counts else 0, len(seen), changes))
    print("pair_shared_sites_now:")
    for i, a in enumerate(CONTAINERS):
        va = {s.index for s in visible_sites(a, args.start, args.serve_root)}
        for b in CONTAINERS[i + 1:]:
            vb = {s.index for s in visible_sites(b, args.start, args.serve_root)}
            print("%s-%s=%d (only %s=%d, only %s=%d)" %
                  (a, b, len(va & vb), a, len(va - vb), b, len(vb - va)))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="G98 Wi-Fi world planner and visibility model")
    sub = parser.add_subparsers(dest="cmd")
    for name in ("plan", "masks", "targets", "simulate", "ssids", "pool-stats",
                 "rotation"):
        p = sub.add_parser(name)
        p.add_argument("--serve-root", default="/srv/vmdata")
        p.add_argument("--run-dir", default="/run/g98-wifi")
        p.add_argument("--now", type=int, default=int(__import__("time").time()))
        if name == "masks":
            p.add_argument("--only", default=None)
        if name == "simulate":
            p.add_argument("--samples", type=int, default=13)
            p.add_argument("--step", type=int, default=60)
            p.add_argument("--start", type=int, default=1797660000)
    hp = sub.add_parser("home-ssids")
    hp.add_argument("--group", type=int, default=0, help="0-based wx slot; wx1=0 ... wx5=4")
    hp.add_argument("--pick", type=int, default=0, help="index in the phone's pool slice")
    args = parser.parse_args(argv)
    if args.cmd == "plan":
        return _cmd_plan(args)
    if args.cmd == "masks":
        return _cmd_masks(args)
    if args.cmd == "home-ssids":
        return _cmd_home_ssids(args)
    if args.cmd == "targets":
        return _cmd_targets(args)
    if args.cmd == "simulate":
        return _cmd_simulate(args)
    if args.cmd == "ssids":
        return _cmd_ssids(args)
    if args.cmd == "rotation":
        return _cmd_rotation(args)
    if args.cmd == "pool-stats":
        return _cmd_pool_stats(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
