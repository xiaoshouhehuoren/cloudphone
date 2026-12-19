#!/usr/bin/env python3
# persona -- 每台容器的身份（SIM / Wi-Fi / 地理 / 设备）由出口 IP 派生，一次接管后长期稳定。
#
# 设计要点（与 docs/G98-虚拟SIM与WiFi环境.md 第 5 节对应）：
#   * IP 是"装机输入"而不是"运行时输入"：出口不变则人格不变，apply 是幂等 no-op。
#   * 出口漂移只告警（audit），绝不自动重建人格 —— 一次网络抖动不该变成一次身份变更。
#   * 主身份放容器外 /srv/vmdata/<C>/persona.json，容器可见的只有渲染产物。
#   * 全局清单 persona-registry.json 保证五台之间 ICCID/IMSI/IMEI/号码/SSID/BSSID/GPS 不撞车。
#
# 本文件刻意不使用反斜杠转义（换行统一用 os.linesep），以便跨平台维护。
import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
import random
import shutil
import subprocess
import sys
import time
from datetime import datetime

SERVE_ROOT = os.environ.get("PERSONA_SERVE_ROOT", "/srv/vmdata")
REGISTRY = os.path.join(SERVE_ROOT, "persona-registry.json")
SECRET_FILE = os.path.join(SERVE_ROOT, ".persona-secret")
LOCK_FILE = os.environ.get("PERSONA_LOCK", "/run/g98-persona.lock")
HOME_AP_SCRIPT = "/root/g98-wifi-home.sh"
VISIBLE_SCRIPT = "/root/g98-wifi-visible.sh"
DETACH_SCRIPT = "/root/g98-wifi-detach.sh"
ATTACH_SCRIPT = "/root/g98-wifi-attach.sh"
NL = os.linesep

IPAPI_FIELDS = ("status,country,countryCode,region,regionName,city,isp,org,as,asname,"
                "query,hosting,proxy,mobile,timezone,lat,lon")
IPAPI_URL = "http://ip-api.com/json/?fields=" + IPAPI_FIELDS

EXIT_OK = 0
EXIT_PROBE = 2
EXIT_CONSISTENCY = 3
EXIT_PROXY = 4
EXIT_HOSTING = 5
EXIT_COOLDOWN = 6
EXIT_DRIFT = 7
EXIT_MISMATCH = 8

OPERATORS = {
    "CM": {
        "name": "China Mobile",
        "mccmnc": ["46000", "46002", "46007", "46008"],
        "issuers": ["00", "02", "07", "08"],
        "oplong": "CHINA MOBILE",
        "opshort": "CMCC",
        "spn": "CMCC",
        "prefixes": ["134", "135", "136", "137", "138", "139", "147", "150", "151",
                     "152", "157", "158", "159", "178", "182", "183", "184", "187",
                     "188", "198"],
        "brands": [("CMCC", "10:7b:ef", "CMCC-5G-{h4}"), ("CMCC", "24:0a:64", "CMCC-{h4}"),
                   ("ChinaMobile", "38:2c:4a", "ChinaMobile-{h4}")],
    },
    "CU": {
        "name": "China Unicom",
        "mccmnc": ["46001", "46006", "46009"],
        "issuers": ["01", "06", "09"],
        "oplong": "CHINA UNICOM",
        "opshort": "CU",
        "spn": "UNICOM",
        "prefixes": ["130", "131", "132", "145", "155", "156", "166", "167", "171",
                     "175", "176", "185", "186", "196"],
        "brands": [("ChinaUnicom", "5c:02:14", "ChinaUnicom-{h4}"),
                   ("CU", "9c:32:ce", "CU_{h4}")],
    },
    "CT": {
        "name": "China Telecom",
        "mccmnc": ["46003", "46005", "46011"],
        "issuers": ["03", "05", "11"],
        "oplong": "CHINA TELECOM",
        "opshort": "CT",
        "spn": "CT",
        "prefixes": ["133", "149", "153", "173", "177", "180", "181", "189", "190",
                     "191", "193", "199"],
        "brands": [("ChinaNet", "c0:5e:79", "ChinaNet-{h4}"),
                   ("CT", "30:0b:4c", "CT-{h4}")],
    },
    "CB": {
        "name": "China Broadnet",
        "mccmnc": ["46015"],
        "issuers": ["15"],
        "oplong": "CHINA BROADNET",
        "opshort": "CBN",
        "spn": "CBN",
        "prefixes": ["192"],
        "brands": [("CBN", "50:64:2b", "CBN-{h4}")],
    },
}

GENERIC_BRANDS = [
    ("TP-LINK", "50:64:2b", "TP-LINK_5G_{h4}"),
    ("Xiaomi", "78:11:dc", "Xiaomi_AX3000_{h4}"),
    ("HUAWEI", "48:8e:ef", "HUAWEI-{h4}"),
    ("MERCURY", "1c:60:de", "MERCURY_5G_{h4}"),
    ("Tenda", "c8:3a:35", "Tenda_{h4}"),
]

# 家宽 SSID 的生活化命名池：按 wx 序号分五组，1~5 号机各自只用其中一组，
# 从源头避免五台机器抽到同名热点。现实家庭常把路由器改成有辨识度的名字，
# 与上面的运营商/型号默认名形成混合。约束：UTF-8 不超过 32 字节，不含竖线或换行。
PERSONAL_WIFI_SSIDS = (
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
PERSONAL_SSID_PERMILLE = 550

CITIES = {
    "Hangzhou": (30.2741, 120.1551, "Zhejiang", "Asia/Shanghai"),
    "Ningbo": (29.8683, 121.5440, "Zhejiang", "Asia/Shanghai"),
    "Wenzhou": (27.9938, 120.6994, "Zhejiang", "Asia/Shanghai"),
    "Shanghai": (31.2304, 121.4737, "Shanghai", "Asia/Shanghai"),
    "Beijing": (39.9042, 116.4074, "Beijing", "Asia/Shanghai"),
    "Tianjin": (39.3434, 117.3616, "Tianjin", "Asia/Shanghai"),
    "Guangzhou": (23.1291, 113.2644, "Guangdong", "Asia/Shanghai"),
    "Shenzhen": (22.5431, 114.0579, "Guangdong", "Asia/Shanghai"),
    "Dongguan": (23.0207, 113.7518, "Guangdong", "Asia/Shanghai"),
    "Foshan": (23.0219, 113.1214, "Guangdong", "Asia/Shanghai"),
    "Chengdu": (30.5728, 104.0668, "Sichuan", "Asia/Shanghai"),
    "Chongqing": (29.5630, 106.5516, "Chongqing", "Asia/Shanghai"),
    "Wuhan": (30.5928, 114.3055, "Hubei", "Asia/Shanghai"),
    "Nanjing": (32.0603, 118.7969, "Jiangsu", "Asia/Shanghai"),
    "Suzhou": (31.2989, 120.5853, "Jiangsu", "Asia/Shanghai"),
    "Wuxi": (31.4912, 120.3119, "Jiangsu", "Asia/Shanghai"),
    "Xian": (34.3416, 108.9398, "Shaanxi", "Asia/Shanghai"),
    "Changsha": (28.2282, 112.9388, "Hunan", "Asia/Shanghai"),
    "Zhengzhou": (34.7466, 113.6254, "Henan", "Asia/Shanghai"),
    "Hefei": (31.8206, 117.2272, "Anhui", "Asia/Shanghai"),
    "Fuzhou": (26.0745, 119.2965, "Fujian", "Asia/Shanghai"),
    "Xiamen": (24.4798, 118.0894, "Fujian", "Asia/Shanghai"),
    "Qingdao": (36.0671, 120.3826, "Shandong", "Asia/Shanghai"),
    "Jinan": (36.6512, 117.1201, "Shandong", "Asia/Shanghai"),
    "Shenyang": (41.8057, 123.4315, "Liaoning", "Asia/Shanghai"),
    "Harbin": (45.8038, 126.5349, "Heilongjiang", "Asia/Shanghai"),
    "Kunming": (25.0389, 102.7183, "Yunnan", "Asia/Shanghai"),
    "Nanning": (22.8170, 108.3665, "Guangxi", "Asia/Shanghai"),
    "Haikou": (20.0444, 110.1999, "Hainan", "Asia/Shanghai"),
    "Guiyang": (26.6470, 106.6302, "Guizhou", "Asia/Shanghai"),
    "Lanzhou": (36.0611, 103.8343, "Gansu", "Asia/Shanghai"),
    "Urumqi": (43.8256, 87.6168, "Xinjiang", "Asia/Shanghai"),
    "Taipei": (25.0330, 121.5654, "Taiwan", "Asia/Taipei"),
    "Hong Kong": (22.3193, 114.1694, "Hong Kong", "Asia/Hong_Kong"),
    "Singapore": (1.3521, 103.8198, "Singapore", "Asia/Singapore"),
    "Tokyo": (35.6762, 139.6503, "Tokyo", "Asia/Tokyo"),
}

# 机型市场：每台机器一个真实存在的国内机型（TAC 8 位 + 6 位序列 + Luhn）
DEVICES_CN = [
    {"brand": "Xiaomi", "model": "22041211AC", "device": "rubens", "tac": "86812345"},
    {"brand": "Xiaomi", "model": "2211133C", "device": "mayfly", "tac": "86901234"},
    {"brand": "HUAWEI", "model": "ALN-AL00", "device": "ALN-AL00", "tac": "86314567"},
    {"brand": "HUAWEI", "model": "NOH-AN00", "device": "NOH-AN00", "tac": "86360912"},
    {"brand": "OPPO", "model": "PHK110", "device": "PHK110", "tac": "86457812"},
    {"brand": "vivo", "model": "V2244A", "device": "V2244A", "tac": "86543219"},
    {"brand": "Xiaomi", "model": "M2102K1AC", "device": "star", "tac": "86678945"},
    {"brand": "HONOR", "model": "ANY-AN00", "device": "ANY-AN00", "tac": "86789012"},
]

WIFI_BANDS = [("a", 149, 1), ("a", 157, 0), ("a", 161, 0),
              ("g", 6, 0), ("g", 11, 0), ("g", 1, 0)]
NEIGHBOR_BITS = [2, 4, 8, 16, 32, 64]
CHARD = "abcdefghjkmnpqrstuvwxyz23456789"

_log_lines = []
_QUIET = False


def log(msg, quiet=False):
    if quiet or _QUIET:
        _log_lines.append(msg)
        return
    print(msg)
    _log_lines.append(msg)


def die(code, msg):
    sys.stderr.write(msg + NL)
    sys.exit(code)


def now_iso():
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def run(args, timeout=20, input_text=None):
    try:
        p = subprocess.run(args, capture_output=True, text=True,
                           timeout=timeout, input=input_text)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except FileNotFoundError:
        return 127, "", "missing:" + str(args[0])


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def write_json(path, obj, mode=0o644):
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write(NL)
    os.replace(tmp, path)
    try:
        os.chmod(path, mode)
    except Exception:
        pass


def write_text_atomic(path, text, mode=0o644):
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, mode)
    except Exception:
        pass


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except Exception:
        return ""


def parse_prop(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def lock_acquire():
    try:
        os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
        fh = open(LOCK_FILE, "w")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return fh
    except Exception:
        return None


def board_secret():
    data = read_text(SECRET_FILE).strip()
    if len(data) >= 32:
        return data.encode()
    os.makedirs(os.path.dirname(SECRET_FILE), exist_ok=True)
    raw = os.urandom(32)
    write_text_atomic(SECRET_FILE, base64.b64encode(raw).decode(), 0o600)
    return base64.b64encode(raw)


def containers(sel, all_flag=False):
    if sel and not all_flag:
        return list(sel)
    rc, out, _ = run(["docker", "ps", "--format", "{{.Names}}"])
    names = sorted([n for n in out.splitlines() if n.startswith("wx")])
    return names or ["wx1", "wx2", "wx3", "wx4", "wx5"]


def container_pid(c):
    rc, out, _ = run(["docker", "inspect", "-f", "{{.State.Pid}}", c])
    if rc != 0 or not out.isdigit() or out == "0":
        return None
    return int(out)


def docker_getprop(c, key):
    rc, out, _ = run(["docker", "exec", c, "getprop", key], timeout=15)
    return out.strip() if rc == 0 else ""


def docker_exec(c, args, timeout=30):
    return run(["docker", "exec", c] + args, timeout=timeout)


def resolve4(host):
    rc, out, _ = run(["getent", "ahostsv4", host], timeout=10)
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0].count(".") == 3:
            return parts[0]
    return None


def parse_json(text):
    try:
        return json.loads(text)
    except Exception:
        return None


def normalize_proxy(url):
    url = (url or "").strip()
    if url.startswith("socks5://"):
        return "socks5h://" + url[len("socks5://"):]
    return url


def ipapi_norm(raw):
    if not raw or raw.get("status") != "success":
        return None
    return {
        "ip": raw.get("query", ""),
        "cc": (raw.get("countryCode") or "").upper(),
        "country": raw.get("country", ""),
        "region": raw.get("regionName", ""),
        "city": raw.get("city", ""),
        "isp": raw.get("isp", ""),
        "org": raw.get("org", ""),
        "asn": (raw.get("as") or "").split(" ")[0],
        "as_name": raw.get("asname", ""),
        "mobile": bool(raw.get("mobile", False)),
        "hosting": bool(raw.get("hosting", False)),
        "proxy": bool(raw.get("proxy", False)),
        "timezone": raw.get("timezone", ""),
        "lat": raw.get("lat"),
        "lon": raw.get("lon"),
        "source": "ip-api",
    }


def ipinfo_norm(raw, fallback_ip=""):
    if not raw or "ip" not in raw:
        return None
    loc = raw.get("loc", "")
    lat = lon = None
    if "," in str(loc):
        parts = str(loc).split(",")
        try:
            lat = float(parts[0])
            lon = float(parts[1])
        except Exception:
            lat = lon = None
    org = raw.get("org", "")
    return {
        "ip": raw.get("ip", fallback_ip),
        "cc": (raw.get("country") or "").upper(),
        "country": raw.get("country", ""),
        "region": raw.get("region", ""),
        "city": raw.get("city", ""),
        "isp": org,
        "org": org,
        "asn": org.split(" ")[0] if org.startswith("AS") else "",
        "as_name": org,
        "mobile": None,
        "hosting": None,
        "proxy": None,
        "timezone": raw.get("timezone", ""),
        "lat": lat,
        "lon": lon,
        "source": "ipinfo",
    }


def merge_geo(primary, secondary):
    if not primary and not secondary:
        return None
    merged = dict(primary or secondary)
    sources = []
    conflicts = []
    if primary:
        sources.append("ip-api")
    if secondary:
        sources.append("ipinfo")
    if primary and secondary:
        for field in ("cc", "city"):
            a, b = primary.get(field), secondary.get(field)
            if a and b and a.lower() != b.lower():
                conflicts.append(field)
    merged["sources"] = sources
    merged["conflicts"] = conflicts
    if merged.get("lat") is None or merged.get("lon") is None:
        for src in (primary, secondary):
            if src and src.get("lat") is not None:
                merged["lat"] = src.get("lat")
                merged["lon"] = src.get("lon")
                break
    return merged


def probe_direct(c, timeout=8):
    pid = container_pid(c)
    if not pid:
        return None, "container not running"
    ip_api = resolve4("ip-api.com")
    primary = None
    if ip_api:
        rc, out, err = run(["nsenter", "-t", str(pid), "-n", "/usr/bin/curl", "-s",
                            "--max-time", str(timeout),
                            "--resolve", "ip-api.com:80:" + ip_api, IPAPI_URL],
                           timeout=timeout + 8)
        primary = ipapi_norm(parse_json(out))
    ip_info = resolve4("ipinfo.io")
    secondary = None
    if ip_info:
        rc, out, err = run(["nsenter", "-t", str(pid), "-n", "/usr/bin/curl", "-s",
                            "--max-time", str(timeout),
                            "--resolve", "ipinfo.io:443:" + ip_info,
                            "https://ipinfo.io/json"], timeout=timeout + 8)
        secondary = ipinfo_norm(parse_json(out))
    return merge_geo(primary, secondary), ""


def probe_proxy(url, timeout=10):
    purl = normalize_proxy(url)
    rc, out, err = run(["/usr/bin/curl", "-s", "--max-time", str(timeout),
                        "--proxy", purl, IPAPI_URL], timeout=timeout + 8)
    primary = ipapi_norm(parse_json(out))
    if not primary and rc != 0:
        return None, err or ("curl rc=" + str(rc))
    rc2, out2, _ = run(["/usr/bin/curl", "-s", "--max-time", str(timeout),
                        "--proxy", purl, "https://ipinfo.io/json"], timeout=timeout + 8)
    secondary = ipinfo_norm(parse_json(out2))
    geo = merge_geo(primary, secondary)
    if not geo:
        return None, "proxy returned no usable geo"
    geo["proxy_url"] = purl
    return geo, ""


def egress_conf_for(c):
    text = read_text(os.path.join(SERVE_ROOT, "egress.conf"))
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if parts and parts[0] == c:
            return parts
    return None


def egress_mode(c):
    parts = egress_conf_for(c)
    if not parts:
        return "direct", None
    if len(parts) >= 3 and parts[1] == "proxy" and parts[2] not in ("-", ""):
        return "proxy", parts[2]
    return "direct", None


def proxy_process_alive(c):
    rc, out, _ = run(["pgrep", "-f", "g98-egress-proxy.py.*--container " + c], timeout=10)
    return rc == 0 and bool(out.strip())


def probe(c, explicit_proxy=None, explicit_mode=None, timeout=8):
    mode, url = egress_mode(c)
    if explicit_mode:
        mode = explicit_mode
    if explicit_proxy:
        mode = "proxy"
        url = explicit_proxy
    result = {
        "container": c,
        "mode": mode,
        "proxy_url": url,
        "checked_at": now_iso(),
        "proxy_process": proxy_process_alive(c) if mode == "proxy" else False,
    }
    if mode == "proxy":
        geo, err = probe_proxy(url, timeout=timeout)
        if not geo:
            result["ok"] = False
            result["error"] = err
            return result
        result["method"] = "proxy"
        result["effective"] = result["proxy_process"]
    else:
        geo, err = probe_direct(c, timeout=timeout)
        if not geo:
            result["ok"] = False
            result["error"] = err
            return result
        result["method"] = "direct"
        result["effective"] = True
    result["ok"] = True
    result["geo"] = geo
    result["egress_fp"] = egress_fp(geo)
    return result


def egress_fp(geo):
    key = "|".join([
        (geo.get("cc") or "").upper(),
        geo.get("region") or "",
        geo.get("city") or "",
        geo.get("asn") or "",
        "1" if geo.get("mobile") else "0",
    ])
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def operator_for(geo, pin_isp=None):
    text = ((pin_isp or "") + " " + (geo.get("isp") or "") + " " +
            (geo.get("org") or "") + " " + (geo.get("as_name") or "")).lower()
    if "broadnet" in text or "cbn" in text or "广电" in text:
        return "CB"
    if "unicom" in text or "联通" in text:
        return "CU"
    if "telecom" in text or "电信" in text:
        return "CT"
    if "mobile" in text or "cmcc" in text or "移动" in text:
        return "CM"
    cc = (geo.get("cc") or "").upper()
    if cc in ("CN", "HK", "MO", "TW"):
        return "CM"
    return "CM"


def city_info(name, geo):
    for key, val in CITIES.items():
        if key.lower() == (name or "").lower():
            return key, val
    lat, lon = geo.get("lat"), geo.get("lon")
    if lat is not None and lon is not None:
        return (name or geo.get("city") or "Unknown"), (float(lat), float(lon),
                                                        geo.get("region") or "",
                                                        geo.get("timezone") or "Asia/Shanghai")
    return None, None


def seeded_rng(secret, parts):
    msg = "|".join(str(p) for p in parts).encode()
    digest = hmac.new(secret, msg, hashlib.sha256).digest()
    return random.Random(int.from_bytes(digest, "big"))


def luhn_check(digits):
    total = 0
    n = len(digits)
    for i, ch in enumerate(digits):
        d = int(ch)
        if (n - i) % 2 == 1:
            d = d * 2
            if d > 9:
                d = d - 9
        total += d
    return str((10 - total % 10) % 10)


def rand_digits(rng, n):
    return "".join(str(rng.randrange(10)) for _ in range(n))


def rand_hex(rng, n):
    return "".join("0123456789abcdef"[rng.randrange(16)] for _ in range(n))


def rand_word(rng, n):
    return "".join(CHARD[rng.randrange(len(CHARD))] for _ in range(n))


def valid_wifi_ssid(ssid):
    if not isinstance(ssid, str) or not ssid or ssid.strip() != ssid:
        return False
    if len(ssid.encode("utf-8")) > 32:
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 or ch == "|" for ch in ssid)


def derive(container, geo, generation, secret, pin=None, index=1):
    rng = seeded_rng(secret, [container, egress_fp(geo), generation])
    op_key = operator_for(geo, (pin or {}).get("isp"))
    op = OPERATORS[op_key]
    city_name, cinfo = city_info((pin or {}).get("city") or geo.get("city"), geo)
    if not cinfo:
        city_name, cinfo = "Hangzhou", CITIES["Hangzhou"]
    base_lat, base_lon, region, tz = cinfo
    region = (pin or {}).get("region") or region
    mccmnc = op["mccmnc"][rng.randrange(len(op["mccmnc"]))]
    issuer = mccmnc[3:5]
    iccid = "8986" + issuer + rand_digits(rng, 14)
    mnc = mccmnc[3:5]
    imsi = "460" + mnc + rand_digits(rng, 10)
    device = DEVICES_CN[rng.randrange(len(DEVICES_CN))]
    imei_body = device["tac"] + rand_digits(rng, 6)
    imei = imei_body + luhn_check(imei_body)
    prefix = op["prefixes"][rng.randrange(len(op["prefixes"]))]
    msisdn = prefix + rand_digits(rng, 8)
    brands = op["brands"] if (geo.get("cc") or "CN").upper() in ("CN", "") else GENERIC_BRANDS
    if rng.randrange(4) == 0:
        brands = GENERIC_BRANDS
    brand = brands[rng.randrange(len(brands))]
    # 固定消耗原来的随机后缀，保证不换 SSID 风格时其余字段的派生序列和旧版一致。
    ssid_suffix = rand_hex(rng, 4)
    # 这个 RNG 的输入故意不含 generation：同一份 geo/secret 下是否使用生活化名、
    # 以及候选起点固定，换代只负责在组内前移一格 -> 连续两次不会撞到同一个名字。
    label_rng = seeded_rng(secret, ["wifi-label", container, egress_fp(geo)])
    if ((geo.get("cc") or "CN").upper() in ("CN", "HK", "TW", "MO")
            and label_rng.randrange(1000) < PERSONAL_SSID_PERMILLE):
        # 五台机器各取互不相交的 10 个候选；换代时在组内轮转，避免连续两次同名。
        group = ((index - 1) % 5) * 10
        slot = (label_rng.randrange(10) + generation - 1) % 10
        ssid = PERSONAL_WIFI_SSIDS[group + slot]
    else:
        ssid = brand[2].replace("{h4}", ssid_suffix)
    bssid = brand[1] + ":" + rand_hex(rng, 2) + ":" + rand_hex(rng, 2) + ":" + rand_hex(rng, 2)
    psk = rand_word(rng, 10)
    band = WIFI_BANDS[rng.randrange(len(WIFI_BANDS))]
    txpower = 10 + rng.randrange(7)
    rssi = -35 - rng.randrange(24)
    keep = 3 + rng.randrange(3)
    pool = list(NEIGHBOR_BITS)
    picked = []
    for _ in range(keep):
        picked.append(pool.pop(rng.randrange(len(pool))))
    picked.sort()
    lat = round(base_lat + (rng.random() - 0.5) * 0.05, 6)
    lon = round(base_lon + (rng.random() - 0.5) * 0.05, 6)
    lac = rand_hex(rng, 4).upper()
    ci = "1" + rand_hex(rng, 7).upper()
    return {
        "sim": {
            "iccid": iccid,
            "imsi": imsi,
            "imei": imei,
            "msisdn": msisdn,
            "mccmnc": mccmnc,
            "operator": op_key,
            "oplong": op["oplong"],
            "opshort": op["opshort"],
            "spn": op["spn"],
        },
        "wifi": {
            "brand": brand[0],
            "ssid": ssid,
            "psk": psk,
            "bssid": bssid,
            "band": band[0],
            "channel": band[1],
            "width": band[2],
            "txpower": txpower,
            "rssi": rssi,
            "neighbors": picked,
        },
        "geo": {
            "country": geo.get("cc") or "",
            "region": region,
            "city": city_name,
            "lat": lat,
            "lon": lon,
            "timezone": tz,
            "locale": ("zh-CN" if (geo.get("cc") or "CN").upper() in ("CN", "HK", "TW", "MO")
                       else "en-US"),
        },
        "device": {
            "brand": device["brand"],
            "model": device["model"],
            "device": device["device"],
            "tac": device["tac"],
        },
        "cellular": {
            "lac": lac,
            "ci": ci,
            "rat": "LTE",
        },
    }


def modem_prop_text(p):
    sim = p["sim"]
    lines = [
        "# USIM identity for slot1 (persona gen " + str(p["generation"]) + ", " + p["updated_at"] + ")",
        "iccid=" + sim["iccid"],
        "imsi=" + sim["imsi"],
        "imei=" + sim["imei"],
        "msisdn=" + sim["msisdn"],
        "mccmnc=" + sim["mccmnc"],
        "oplong=" + sim["oplong"],
        "opshort=" + sim["opshort"],
        "spn=" + sim["spn"],
    ]
    return NL.join(lines) + NL


def wifi_prop_text(p):
    w = p["wifi"]
    lines = [
        "# Wi-Fi persona (gen " + str(p["generation"]) + ")",
        "brand=" + w["brand"],
        "ssid=" + w["ssid"],
        "psk=" + w["psk"],
        "bssid=" + w["bssid"],
        "band=" + w["band"],
        "channel=" + str(w["channel"]),
        "width=" + str(w["width"]),
        "txpower=" + str(w["txpower"]),
        "rssi=" + str(w["rssi"]),
        "neighbors=" + ",".join(str(x) for x in w["neighbors"]),
    ]
    return NL.join(lines) + NL


def persona_paths(c):
    return (os.path.join(SERVE_ROOT, c, "persona.json"),
            os.path.join(SERVE_ROOT, c, "vendor", "radio", "modem.prop"),
            os.path.join(SERVE_ROOT, c, "local", "tmp", "g98-wifi.prop"))


def modem_targets(c):
    # 有的容器还是旧的 atmodem.rc（argv[3]=/data/local/tmp/modem.prop），新的用
    # /data/vendor/radio/modem.prop。两边都写，避免"人格换了但调制解调器没换"。
    pj, mp, wp = persona_paths(c)
    out = [mp]
    legacy = os.path.join(SERVE_ROOT, c, "local", "tmp", "modem.prop")
    if os.path.isdir(os.path.dirname(legacy)):
        out.append(legacy)
    return out


def write_modem(c, persona):
    text = modem_prop_text(persona)
    paths = modem_targets(c)
    for p in paths:
        write_text_atomic(p, text)
        try:
            os.chown(p, 1001, 1001)
        except Exception:
            pass
    try:
        os.chown(os.path.dirname(paths[0]), 1001, 1001)
    except Exception:
        pass
    return paths


def load_persona(c):
    pj, _, _ = persona_paths(c)
    return read_json(pj)


def save_persona(c, persona):
    pj, mp, wp = persona_paths(c)
    write_json(pj, persona)
    write_modem(c, persona)
    write_text_atomic(wp, wifi_prop_text(persona))
    return pj, mp, wp


def load_registry():
    reg = read_json(REGISTRY, None)
    if not reg or "personas" not in reg:
        reg = {"version": 1, "personas": {}}
    return reg


def save_registry(reg):
    write_json(REGISTRY, reg)


def registry_conflicts(reg, c, candidate):
    conflicts = []
    mine = reg["personas"].get(c) or {}
    for other, entry in reg["personas"].items():
        if other == c:
            continue
        for field in ("iccid", "imsi", "imei", "msisdn", "ssid", "bssid"):
            a = candidate["sim"].get(field) or candidate["wifi"].get(field)
            b = entry.get(field)
            if a and b and a == b:
                conflicts.append(field + " collides with " + other)
    patches = reg["personas"]
    for other, entry in patches.items():
        if other == c:
            continue
        if entry.get("lat") is None:
            continue
        dlat = abs(float(entry["lat"]) - float(candidate["geo"]["lat"]))
        dlon = abs(float(entry["lon"]) - float(candidate["geo"]["lon"]))
        if dlat < 0.002 and dlon < 0.002:
            conflicts.append("geo point too close to " + other)
    return conflicts


def registry_upsert(reg, c, persona):
    sim, wifi, geo = persona["sim"], persona["wifi"], persona["geo"]
    reg["personas"][c] = {
        "generation": persona["generation"],
        "egress_fp": persona.get("egress_fp"),
        "iccid": sim["iccid"],
        "imsi": sim["imsi"],
        "imei": sim["imei"],
        "msisdn": sim["msisdn"],
        "ssid": wifi["ssid"],
        "bssid": wifi["bssid"],
        "city": geo["city"],
        "lat": geo["lat"],
        "lon": geo["lon"],
        "adopted_at": persona.get("created_at"),
        "updated_at": persona.get("updated_at"),
    }
    return reg


def render_diff(c, persona):
    pj, mp, wp = persona_paths(c)
    changes = []
    cur_modem = read_text(mp)
    cur_wifi = read_text(wp)
    new_modem = modem_prop_text(persona)
    new_wifi = wifi_prop_text(persona)
    if cur_modem != new_modem:
        old = parse_prop(cur_modem)
        new = parse_prop(new_modem)
        for key in sorted(set(old) | set(new)):
            if old.get(key) != new.get(key):
                changes.append({"file": "modem.prop", "key": key,
                                "from": old.get(key), "to": new.get(key)})
    if cur_wifi != new_wifi:
        old = parse_prop(cur_wifi)
        new = parse_prop(new_wifi)
        for key in sorted(set(old) | set(new)):
            if old.get(key) != new.get(key):
                changes.append({"file": "wifi.prop", "key": key,
                                "from": old.get(key), "to": new.get(key)})
    return changes


def current_props(c):
    pj, mp, wp = persona_paths(c)
    return {"modem": parse_prop(read_text(mp)), "wifi": parse_prop(read_text(wp)),
            "persona": read_json(pj)}


def apply_persona(c, persona, scope, restart_container=False, quiet=False, no_restart=False):
    # 生效顺序（改了就照这个顺序，跳步会留下"人格已变、设备没变"的半截状态）：
    #   1) 写渲染产物（modem.prop / g98-wifi.prop）
    #   2) setprop persist.vendor.radio.iccid（persist 落 /data，重启后仍在，所以先写）
    #   3) Wi-Fi：只重建这一台的家宽 BSS（几秒断网），再刷 group 掩码
    #   4) SIM：必须整容器重启。atmodemd 在 boot 时读 modem.prop，而 libreference-ril
    #      只在 RIL_Init 时连一次 9106；单独 restart atmodemd 会让 rild 握着一条死连接，
    #      症状是 gsm.sim.state 卡在 NOT_READY 或掉成 CARD_NOT_PRESENT。
    steps = []
    sim = "sim" in scope
    wifi = "wifi" in scope
    if not (sim or wifi):
        sim = wifi = True
    _, mp, wp = persona_paths(c)
    if sim:
        written = write_modem(c, persona)
        steps.append("modem.prop written x" + str(len(written)))
        rc, out, err = docker_exec(c, ["setprop", "persist.vendor.radio.iccid",
                                       persona["sim"]["iccid"]])
        steps.append("setprop iccid " + ("ok" if rc == 0 else "failed"))
    if wifi:
        write_text_atomic(wp, wifi_prop_text(persona))
        steps.append("g98-wifi.prop written")
        if os.path.exists(HOME_AP_SCRIPT) and not no_restart:
            rc, out, err = run([HOME_AP_SCRIPT, c], timeout=90)
            steps.append("home AP rebuilt " + ("ok" if rc == 0 else "failed:" + err[:80]))
    need_restart = (sim and not no_restart) or restart_container
    if need_restart:
        if os.path.exists(DETACH_SCRIPT):
            run([DETACH_SCRIPT, c], timeout=60)
        rc, out, err = run(["docker", "restart", c], timeout=180)
        steps.append("docker restart " + ("ok" if rc == 0 else "failed"))
        booted = ""
        for _ in range(90):
            booted = docker_getprop(c, "sys.boot_completed")
            if booted == "1":
                break
            time.sleep(2)
        steps.append("boot_completed=" + (booted or "?"))
        if os.path.exists(ATTACH_SCRIPT):
            rc, out, err = run([ATTACH_SCRIPT, c], timeout=150)
            steps.append("attach " + ("ok" if rc == 0 else "failed:" + err[:80]))
    elif wifi and not no_restart and os.path.exists(ATTACH_SCRIPT):
        rc, out, err = run([ATTACH_SCRIPT, c], timeout=150)
        steps.append("reattach " + ("ok" if rc == 0 else "failed:" + err[:80]))
    if os.path.exists(VISIBLE_SCRIPT) and not no_restart:
        run([VISIBLE_SCRIPT, c], timeout=40)
        steps.append("visible mask refreshed")
    for s in steps:
        log("  " + c + ": " + s, quiet=quiet)
    return steps


def consistency_checks(persona, geo=None):
    problems = []
    warnings = []
    sim, wifi, g = persona["sim"], persona["wifi"], persona["geo"]
    op = OPERATORS.get(sim.get("operator"), OPERATORS["CM"])
    if sim["iccid"][4:6] != sim["mccmnc"][3:5]:
        problems.append("iccid issuer " + sim["iccid"][4:6] +
                        " != mccmnc " + sim["mccmnc"][3:5])
    if sim["imsi"][:5] != sim["mccmnc"]:
        problems.append("imsi prefix " + sim["imsi"][:5] + " != mccmnc " + sim["mccmnc"])
    if sim["msisdn"][:3] not in op["prefixes"]:
        problems.append("msisdn prefix " + sim["msisdn"][:3] + " not in operator " +
                        sim.get("operator", "?"))
    if g["timezone"] not in [v[3] for v in CITIES.values()]:
        warnings.append("timezone " + g["timezone"] + " not in city table")
    city_key, cinfo = city_info(g["city"], {})
    if cinfo:
        dlat = abs(cinfo[0] - g["lat"])
        dlon = abs(cinfo[1] - g["lon"])
        if dlat > 0.06 or dlon > 0.06:
            problems.append("geo point outside city box")
    if city_key:
        expect_tz = cinfo[3]
        if g["timezone"] != expect_tz:
            problems.append("timezone " + g["timezone"] + " != city tz " + expect_tz)
    brand_ok = any(b[0] == wifi["brand"] for b in (op["brands"] + GENERIC_BRANDS))
    if not brand_ok:
        warnings.append("wifi brand " + wifi["brand"] + " not in known table")
    if not valid_wifi_ssid(wifi.get("ssid")):
        problems.append("wifi ssid invalid or longer than 32 UTF-8 bytes")
    if wifi["band"] not in ("a", "g"):
        problems.append("bad band " + str(wifi["band"]))
    if wifi["band"] == "a" and wifi["channel"] not in (149, 157, 161):
        problems.append("5GHz channel unsupported by hwsim: " + str(wifi["channel"]))
    if not (-58 <= wifi["rssi"] <= -35):
        warnings.append("rssi " + str(wifi["rssi"]) + " outside -58..-35")
    if not (10 <= wifi["txpower"] <= 16):
        warnings.append("txpower " + str(wifi["txpower"]) + " outside 10..16")
    if geo:
        for field in ("cc", "city"):
            a = (geo.get(field) or "").lower()
            b = (g["country"] if field == "cc" else g["city"]).lower()
            if a and b and a != b:
                problems.append("egress " + field + " " + a + " != persona " + b)
    return problems, warnings


def cmd_probe(args):
    out = []
    for c in containers(args.containers, getattr(args, "all", False)):
        r = probe(c, explicit_proxy=args.proxy, explicit_mode=args.mode,
                  timeout=args.timeout)
        out.append(r)
        if args.json:
            continue
        if not r.get("ok"):
            log(c + ": probe FAILED (" + str(r.get("error")) + ") mode=" + r["mode"])
            continue
        g = r["geo"]
        log("%-4s %-6s %-6s %-12s %-10s %-9s %s" % (
            c, r["mode"], "ok", g.get("ip", ""), g.get("cc", ""),
            g.get("city", ""), g.get("isp", "")[:34]))
        if g.get("conflicts"):
            log("      note: sources disagree on " + ",".join(g["conflicts"]))
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    bad = [x for x in out if not x.get("ok")]
    return EXIT_PROBE if bad else EXIT_OK


def cmd_inspect_proxy(args):
    url = args.url
    purl = normalize_proxy(url)
    t0 = time.time()
    geo, err = probe_proxy(purl, timeout=args.timeout)
    elapsed = int((time.time() - t0) * 1000)
    verdict = "usable"
    reasons = []
    if not geo:
        verdict = "unreachable"
        reasons.append(err or "no response")
    else:
        if geo.get("hosting"):
            verdict = "reject-hosting"
            reasons.append("IP 被标注为机房/IDC 出口")
        if geo.get("proxy") and verdict == "usable":
            reasons.append("IP 被公开标注为代理（住宅代理常如此，仅记录）")
        if geo.get("conflicts"):
            verdict = "uncertain"
            reasons.append("两个 IP 库对 " + ",".join(geo["conflicts"]) + " 判定不一致")
    result = {"url": url, "normalized": purl, "latency_ms": elapsed,
              "verdict": verdict, "reasons": reasons, "geo": geo}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        log("proxy   : " + purl)
        log("latency : " + str(elapsed) + " ms")
        log("verdict : " + verdict)
        for r in reasons:
            log("  - " + r)
        if geo:
            log("egress  : " + str(geo.get("ip")) + " " + str(geo.get("cc")) + " " +
                str(geo.get("region")) + " " + str(geo.get("city")))
            log("carrier : " + str(geo.get("isp")) + " " + str(geo.get("asn")))
            log("flags   : mobile=%s hosting=%s proxy=%s" % (
                geo.get("mobile"), geo.get("hosting"), geo.get("proxy")))
    return {"usable": EXIT_OK, "unreachable": EXIT_PROXY}.get(verdict, EXIT_OK)


def cmd_adopt(args):
    c = args.container
    lock = lock_acquire()
    existing = load_persona(c)
    if existing and not args.force:
        log(c + ": already adopted (generation " + str(existing.get("generation")) +
            "); use apply / rotate")
        if not args.json:
            return EXIT_OK
    mode_proxy = args.proxy
    geo = None
    method = "direct"
    pin = parse_pin(args.pin)
    if args.offline:
        geo = {"cc": pin.get("cc", "CN"), "region": pin.get("region", ""),
               "city": pin.get("city", ""), "isp": pin.get("isp", ""),
               "asn": "", "mobile": True, "hosting": False, "proxy": False,
               "sources": ["pin"], "conflicts": []}
        method = "pin"
    else:
        explicit_mode = "proxy" if mode_proxy else None
        r = probe(c, explicit_proxy=mode_proxy, explicit_mode=explicit_mode,
                  timeout=args.timeout)
        if not r.get("ok"):
            if args.on_probe_fail == "sticky" and existing:
                log(c + ": probe failed, keeping existing persona (sticky)")
                return EXIT_OK
            die(EXIT_PROBE, c + ": probe failed: " + str(r.get("error")))
        geo = r["geo"]
        method = r["method"]
        if geo.get("hosting") and not args.allow_hosting:
            if args.pin:
                log(c + ": egress flagged hosting, but --pin given -> continue")
            else:
                die(EXIT_HOSTING, c + ": egress IP is a hosting/IDC address; "
                                   "pass --allow-hosting or --pin to override")
    if pin.get("city"):
        geo = dict(geo)
        geo["city"] = pin["city"]
        if pin.get("region"):
            geo["region"] = pin["region"]
        if pin.get("cc"):
            geo["cc"] = pin["cc"]
    generation = 1
    if existing:
        generation = int(existing.get("generation", 0)) + 1
    secret = board_secret()
    idx = 1
    if c.startswith("wx") and c[2:].isdigit():
        idx = int(c[2:])
    derived = derive(c, geo, generation, secret, pin=pin, index=idx)
    persona = {
        "version": 1,
        "container": c,
        "generation": generation,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "egress_fp": egress_fp(geo),
        "provenance": {
            "method": method,
            "proxy": normalize_proxy(mode_proxy) if mode_proxy else None,
            "pin": pin or None,
            "trust_geo": bool(args.trust_geo),
            "geo_source": ",".join(geo.get("sources") or []),
            "probed_at": now_iso(),
            "adopted_at": now_iso(),
        },
        "egress": {k: geo.get(k) for k in ("ip", "cc", "region", "city", "isp", "org",
                                            "asn", "mobile", "hosting", "proxy",
                                            "timezone", "lat", "lon")},
    }
    persona.update(derived)
    conflicts = registry_conflicts(load_registry(), c, persona)
    problems, warnings = consistency_checks(persona, geo)
    if args.json:
        pass
    else:
        log("adopt " + c + "  method=" + method + "  gen=" + str(generation) +
            "  egress_fp=" + persona["egress_fp"])
        log("  egress : " + str(geo.get("ip")) + " " + str(geo.get("cc")) + " " +
            str(geo.get("region")) + " " + str(geo.get("city")) + " / " +
            str(geo.get("isp"))[:40])
        log("  sim    : iccid=" + persona["sim"]["iccid"] + " mccmnc=" +
            persona["sim"]["mccmnc"] + " msisdn=" + persona["sim"]["msisdn"] +
            " imei=" + persona["sim"]["imei"])
        log("  wifi   : " + persona["wifi"]["ssid"] + " ch=" +
            str(persona["wifi"]["channel"]) + " rssi=" + str(persona["wifi"]["rssi"]) +
            " neighbors=" + ",".join(str(x) for x in persona["wifi"]["neighbors"]))
        log("  geo    : " + persona["geo"]["city"] + " " + str(persona["geo"]["lat"]) +
            "," + str(persona["geo"]["lon"]) + " " + persona["geo"]["timezone"])
        diff = render_diff(c, persona)
        for d in diff[:20]:
            log("  change : " + d["file"] + " " + d["key"] + ": " +
                str(d["from"]) + " -> " + str(d["to"]))
        for p in problems:
            log("  PROBLEM: " + p)
        for w in warnings:
            log("  warn   : " + w)
        for x in conflicts:
            log("  CONFLICT: " + x)
    if args.json:
        print(json.dumps({"persona": persona, "problems": problems,
                          "warnings": warnings, "conflicts": conflicts},
                         ensure_ascii=False, indent=2))
    if problems or conflicts:
        if args.strict:
            die(EXIT_CONSISTENCY, "consistency/uniqueness failed; not written")
        else:
            log("  (non-strict: writing anyway)")
    if args.dry_run:
        log("dry-run: nothing written")
        return EXIT_OK
    save_persona(c, persona)
    reg = load_registry()
    reg = registry_upsert(reg, c, persona)
    save_registry(reg)
    log("  written: " + persona_paths(c)[0])
    if mode_proxy and args.apply_egress:
        update_egress_conf(c, mode_proxy)
    if not args.no_apply:
        scope = args.scope
        apply_persona(c, persona, scope,
                      restart_container=args.restart_container,
                      no_restart=getattr(args, "no_restart", False))
    if lock:
        lock.close()
    return EXIT_OK


def parse_pin(text):
    if not text:
        return {}
    parts = [p.strip() for p in text.split("/")]
    out = {}
    if len(parts) >= 1 and parts[0]:
        out["cc"] = parts[0].upper()
    if len(parts) >= 2:
        out["region"] = parts[1]
    if len(parts) >= 3:
        out["city"] = parts[2]
    if len(parts) >= 4:
        out["isp"] = parts[3]
    return out


def update_egress_conf(c, url):
    path = os.path.join(SERVE_ROOT, "egress.conf")
    text = read_text(path)
    lines = text.splitlines()
    out = []
    found = False
    for line in lines:
        parts = line.split()
        if parts and parts[0] == c and not line.strip().startswith("#"):
            out.append(c + " proxy " + url + " - 223.5.5.5:53")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(c + " proxy " + url + " - 223.5.5.5:53")
    write_text_atomic(path, NL.join(out) + NL)
    log("  egress.conf updated: " + c + " -> proxy " + url)


def cmd_apply(args):
    names = containers(args.containers, getattr(args, "all", False))
    rc_all = EXIT_OK
    for c in names:
        persona = load_persona(c)
        if not persona:
            log(c + ": no persona (run adopt first)")
            rc_all = EXIT_CONSISTENCY
            continue
        diff = render_diff(c, persona)
        iccid_now = docker_getprop(c, "persist.vendor.radio.iccid")
        need = bool(diff) or (iccid_now != persona["sim"]["iccid"])
        if not need and not args.force:
            if not args.json:
                log(c + ": up-to-date (no changes)")
            continue
        if args.json:
            print(json.dumps({"container": c, "changes": diff}, ensure_ascii=False))
            continue
        log(c + ": applying " + str(len(diff)) + " change(s)")
        if args.dry_run:
            for d in diff[:20]:
                log("  " + d["file"] + " " + d["key"] + ": " + str(d["from"]) +
                    " -> " + str(d["to"]))
            continue
        apply_persona(c, persona, args.scope, restart_container=args.restart_container,
                      no_restart=getattr(args, "no_restart", False))
        problems, warnings = consistency_checks(persona)
        if problems:
            rc_all = EXIT_CONSISTENCY
            for p in problems:
                log("  PROBLEM: " + p)
    return rc_all


def next_personal_ssid(reg, c):
    """选一个当前未被占用的生活化 SSID；同序号机器优先从自己的 10 个候选里挑。"""
    # 自己当前的名字也算已占用：这是“改一个没被用过的名字”，不是“保持原名”。
    used = {e.get("ssid") for e in reg["personas"].values()}
    index = int(c[2:]) if c.startswith("wx") and c[2:].isdigit() else 1
    start = ((index - 1) % 5) * 10
    order = [(start + i) % len(PERSONAL_WIFI_SSIDS) for i in range(10)]
    order += [i for i in range(len(PERSONAL_WIFI_SSIDS)) if i not in order]
    for i in order:
        if PERSONAL_WIFI_SSIDS[i] not in used:
            return PERSONAL_WIFI_SSIDS[i]
    return None


def cmd_restyle_wifi(args):
    names = containers(args.containers, getattr(args, "all", False))
    lock = lock_acquire()
    reg = load_registry()
    rc_all = EXIT_OK
    planned = set()
    try:
        for c in names:
            persona = load_persona(c)
            if not persona:
                log(c + ": no persona (run adopt first)")
                rc_all = EXIT_CONSISTENCY
                continue
            old = persona["wifi"].get("ssid")
            new = args.ssid or next_personal_ssid(reg, c)
            if not new or not valid_wifi_ssid(new):
                log(c + ": invalid or exhausted SSID choice")
                rc_all = EXIT_CONSISTENCY
                continue
            if new == old and not args.force:
                log(c + ": SSID already " + old + " (no change)")
                continue
            if (new in {e.get("ssid") for other, e in reg["personas"].items() if other != c}
                    or new in planned):
                log(c + ": CONFLICT: SSID already used by another container: " + new)
                rc_all = EXIT_CONSISTENCY
                continue
            planned.add(new)
            log(c + ": wifi ssid: " + old + " -> " + new)
            if args.dry_run:
                if args.json:
                    print(json.dumps({"container": c, "from": old, "to": new},
                                     ensure_ascii=False))
                continue
            updated = json.loads(json.dumps(persona, ensure_ascii=False))
            updated["wifi"]["ssid"] = new
            updated["updated_at"] = now_iso()
            save_persona(c, updated)
            reg = registry_upsert(reg, c, updated)
            save_registry(reg)
            if not args.no_apply:
                steps = apply_persona(c, updated, "wifi", restart_container=False,
                                      no_restart=getattr(args, "no_restart", False))
                for step in steps:
                    log("  " + step)
            if args.json:
                print(json.dumps({"container": c, "from": old, "to": new},
                                 ensure_ascii=False))
    finally:
        if lock:
            lock.close()
    return rc_all


def cmd_rotate(args):
    names = containers(args.containers, getattr(args, "all", False))
    rc_all = EXIT_OK
    for c in names:
        persona = load_persona(c)
        if not persona and not args.force:
            log(c + ": no persona to rotate")
            continue
        if persona and not args.force and args.cooldown > 0:
            last = persona.get("updated_at", "")
            if last:
                try:
                    from datetime import datetime as _dt
                    stamp = _dt.fromisoformat(last).timestamp()
                    if time.time() - stamp < args.cooldown:
                        log(c + ": cooldown active (" + last + "); use --force")
                        rc_all = EXIT_COOLDOWN
                        continue
                except Exception:
                    pass
        ns = argparse.Namespace(**vars(args))
        ns.container = c
        ns.force = True
        ns.no_apply = args.no_apply
        ns.dry_run = args.dry_run
        ns.scope = args.scope
        ns.restart_container = args.restart_container
        ns.offline = False
        ns.no_restart = getattr(args, "no_restart", False)
        ns.trust_geo = getattr(args, "trust_geo", False)
        ns.apply_egress = getattr(args, "apply_egress", False)
        ns.json = args.json
        rc = cmd_adopt(ns)
        if rc != EXIT_OK:
            rc_all = rc
    return rc_all


def cmd_audit(args):
    names = containers(args.containers, getattr(args, "all", False))
    reports = []
    drift = False
    for c in names:
        persona = load_persona(c)
        if not persona:
            reports.append({"container": c, "status": "no-persona"})
            continue
        r = probe(c, timeout=args.timeout)
        if not r.get("ok"):
            reports.append({"container": c, "status": "probe-failed",
                            "error": r.get("error")})
            continue
        problems, warnings = consistency_checks(persona, r["geo"])
        fp_now = r["egress_fp"]
        fp_was = persona.get("egress_fp")
        status = "ok"
        if fp_now != fp_was:
            status = "drift"
            drift = True
        if problems:
            status = "mismatch"
        reports.append({"container": c, "status": status,
                        "egress_fp_now": fp_now, "egress_fp_persona": fp_was,
                        "ip": r["geo"].get("ip"), "city": r["geo"].get("city"),
                        "problems": problems, "warnings": warnings})
        if not args.json:
            log("%-4s %-10s %-16s %s" % (c, status, str(r["geo"].get("ip")),
                                          str(r["geo"].get("city"))))
            for p in problems:
                log("        PROBLEM: " + p)
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    if args.alert_cmd and drift:
        rc, out, err = run(["/bin/sh", "-c", args.alert_cmd], timeout=30)
        log("alert dispatched rc=" + str(rc))
    append_audit_log(reports)
    if any(x.get("status") == "mismatch" for x in reports):
        return EXIT_MISMATCH
    return EXIT_DRIFT if drift else EXIT_OK


def append_audit_log(reports):
    path = "/var/log/persona-audit.log"
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(now_iso() + " " + json.dumps(reports, ensure_ascii=False) + NL)
    except Exception:
        pass


def cmd_show(args):
    names = containers(args.containers, getattr(args, "all", False))
    out = {}
    for c in names:
        persona = load_persona(c)
        if not persona:
            out[c] = None
            if not args.json:
                log(c + ": (no persona)")
            continue
        out[c] = persona
        if args.json:
            continue
        sim, wifi, g = persona["sim"], persona["wifi"], persona["geo"]
        log("=== " + c + " gen " + str(persona.get("generation")) + " ===")
        log("  egress  : " + str(persona.get("egress", {}).get("ip")) + " " +
            str(g["country"]) + " " + str(g["region"]) + " " + str(g["city"]))
        log("  sim     : " + sim["iccid"] + " / " + sim["imsi"] + " / " +
            sim["imei"] + " / " + sim["msisdn"] + " (" + sim["mccmnc"] + " " +
            sim["oplong"] + ")")
        log("  wifi    : " + wifi["ssid"] + " " + wifi["bssid"] + " ch=" +
            str(wifi["channel"]) + " rssi=" + str(wifi["rssi"]) + " nb=" +
            ",".join(str(x) for x in wifi["neighbors"]))
        log("  geo     : " + str(g["lat"]) + "," + str(g["lon"]) + " " +
            g["timezone"] + " " + g["locale"])
        log("  device  : " + persona["device"]["brand"] + " " +
            persona["device"]["model"] + " (" + persona["device"]["device"] + ")")
        log("  prov    : " + str(persona.get("provenance", {}).get("method")) +
            " " + str(persona.get("provenance", {}).get("geo_source")) +
            " adopted " + str(persona.get("created_at")))
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_verify(args):
    names = containers(args.containers, getattr(args, "all", False))
    rc_all = EXIT_OK
    for c in names:
        persona = load_persona(c)
        if not persona:
            log(c + ": no persona")
            rc_all = EXIT_CONSISTENCY
            continue
        problems, warnings = consistency_checks(persona)
        diff = render_diff(c, persona)
        iccid_now = docker_getprop(c, "persist.vendor.radio.iccid")
        sim_state = docker_getprop(c, "gsm.sim.state")
        operator = docker_getprop(c, "gsm.operator.numeric")
        if iccid_now != persona["sim"]["iccid"]:
            problems.append("runtime iccid " + iccid_now + " != persona " +
                            persona["sim"]["iccid"])
        if sim_state != "LOADED":
            problems.append("sim state " + (sim_state or "?"))
        if operator and operator != persona["sim"]["mccmnc"]:
            problems.append("operator " + operator + " != mccmnc " +
                            persona["sim"]["mccmnc"])
        if diff:
            problems.append(str(len(diff)) + " rendered file(s) out of sync")
        if args.with_riskcheck:
            verdict = run_riskcheck(c)
            if verdict not in ("clean", None):
                problems.append("riskcheck: " + str(verdict))
        status = "OK" if not problems else "FAIL"
        log("%-4s %-5s riskcheck=%s" % (c, status, "on" if args.with_riskcheck else "off"))
        for p in problems:
            log("       - " + p)
            rc_all = EXIT_CONSISTENCY
        for w in warnings:
            log("       ~ " + w)
    return rc_all


def run_riskcheck(c):
    docker_exec(c, ["am", "force-stop", "com.g98.riskcheck"], timeout=20)
    docker_exec(c, ["am", "start", "-n", "com.g98.riskcheck/.MainActivity"], timeout=20)
    time.sleep(55)
    rc, out, err = docker_exec(
        c, ["cat", "/data/data/com.g98.riskcheck/files/g98_risk_report.json"], timeout=30)
    data = parse_json(out)
    if not data:
        return None
    score = data.get("score")
    risks = [x for x in data.get("checks", []) if x.get("status") == "RISK"]
    if score == 0 and not risks:
        return "clean"
    return "score=" + str(score) + " risks=" + ",".join(x.get("id", "?") for x in risks)


def cmd_export(args):
    names = containers(args.containers, getattr(args, "all", False))
    payload = {"version": 1, "exported_at": now_iso(), "personas": {}}
    for c in names:
        p = load_persona(c)
        if p:
            payload["personas"][c] = p
    if args.out:
        write_json(args.out, payload)
        log("exported " + str(len(payload["personas"])) + " persona(s) to " + args.out)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_import(args):
    payload = read_json(args.file)
    if not payload or "personas" not in payload:
        die(EXIT_CONSISTENCY, "not a persona export: " + args.file)
    reg = load_registry()
    count = 0
    for c, persona in payload["personas"].items():
        conflicts = registry_conflicts(reg, c, persona)
        if conflicts and args.strict:
            log(c + ": conflicts " + "; ".join(conflicts))
            continue
        if args.dry_run:
            log(c + ": would import gen " + str(persona.get("generation")))
            continue
        save_persona(c, persona)
        reg = registry_upsert(reg, c, persona)
        count += 1
    if not args.dry_run:
        save_registry(reg)
    log("imported " + str(count) + " persona(s)")
    return EXIT_OK


def cmd_registry(args):
    reg = load_registry()
    if args.json:
        print(json.dumps(reg, ensure_ascii=False, indent=2))
        return EXIT_OK
    for c in sorted(reg["personas"]):
        e = reg["personas"][c]
        log("%-4s gen=%-3s %-15s %-20s %s" % (
            c, e.get("generation"), e.get("iccid", "")[:15],
            (e.get("ssid") or "")[:20], e.get("city", "")))
    return EXIT_OK


def main(argv):
    ap = argparse.ArgumentParser(prog="persona", description="per-container identity manager")
    sub = ap.add_subparsers(dest="cmd")

    def add_common(p, single=False):
        p.add_argument("--json", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--timeout", type=int, default=8)
        p.add_argument("--scope", default="sim,wifi,geo,device")
        p.add_argument("--restart-container", action="store_true")
        p.add_argument("--no-apply", action="store_true")
        p.add_argument("--no-restart", action="store_true")
        if not single:
            p.add_argument("--all", action="store_true", help="every running wx* container")
            p.add_argument("containers", nargs="*")

    p = sub.add_parser("probe", help="show the effective egress of each container")
    add_common(p)
    p.add_argument("--proxy")
    p.add_argument("--mode", choices=["direct", "proxy"])
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("inspect-proxy", help="vet a proxy before buying/using it")
    add_common(p, single=True)
    p.add_argument("url")
    p.set_defaults(func=cmd_inspect_proxy)

    p = sub.add_parser("adopt", help="take over a container: derive + render + apply")
    add_common(p, single=True)
    p.add_argument("container")
    p.add_argument("--proxy")
    p.add_argument("--pin", help="CC/Region/City/ISP")
    p.add_argument("--trust-geo", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--allow-hosting", action="store_true")
    p.add_argument("--on-probe-fail", choices=["sticky", "abort"], default="sticky")
    p.add_argument("--force", action="store_true")
    p.add_argument("--strict", action="store_true")
    p.add_argument("--apply-egress", action="store_true")
    p.set_defaults(func=cmd_adopt)

    p = sub.add_parser("apply", help="reconcile rendered files with the persona (no-op when equal)")
    add_common(p)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("restyle-wifi",
                       help="rename only a home Wi-Fi SSID (neighbors and SIM stay untouched)")
    add_common(p)
    p.add_argument("--ssid", help="explicit SSID (must be unique and <= 32 UTF-8 bytes)")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_restyle_wifi)

    p = sub.add_parser("rotate", help="re-derive a brand-new identity (new proxy / new persona)")
    add_common(p)
    p.add_argument("--proxy")
    p.add_argument("--pin")
    p.add_argument("--reason", default="manual rotation")
    p.add_argument("--force", action="store_true")
    p.add_argument("--cooldown", type=int, default=86400)
    p.add_argument("--allow-hosting", action="store_true")
    p.add_argument("--on-probe-fail", choices=["sticky", "abort"], default="abort")
    p.set_defaults(func=cmd_rotate)

    p = sub.add_parser("audit", help="check egress vs persona; alert on drift, never rotate")
    add_common(p)
    p.add_argument("--alert-cmd")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("show", help="print the stored persona")
    add_common(p)
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("verify", help="assert persona/runtime consistency")
    add_common(p)
    p.add_argument("--with-riskcheck", action="store_true")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("export", help="dump personas to a file")
    add_common(p)
    p.add_argument("--out")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("import", help="restore personas from an export")
    add_common(p)
    p.add_argument("file")
    p.add_argument("--strict", action="store_true")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("registry", help="show the global persona registry")
    add_common(p)
    p.set_defaults(func=cmd_registry)

    args = ap.parse_args(argv)
    global _QUIET
    _QUIET = bool(getattr(args, "json", False))
    if not getattr(args, "func", None):
        ap.print_help()
        return EXIT_OK
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
