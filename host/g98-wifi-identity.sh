#!/bin/bash
# g98-wifi-identity.sh <wx1..wx6> -- 生成/复用每台容器独有的 Wi-Fi 人格
#
# 背景：真实世界里每台手机连的是"自己家/公司那台路由器"——SSID 不同、BSSID 不同、
# 信道不同、信号强度不同。之前五台容器全部连同一个 TP-LINK_5G_A8F2、RSSI 全部 -39，
# 在云端风控眼里就是"五台手机在同一时刻、同一个位置"，属于强聚类特征。
#
# 本脚本为每台容器生成：
#   * 自家的 SSID / PSK / BSSID（品牌、频段、信道按机器轮转，不重样）
#   * 目标 RSSI（-35 ~ -58 dBm，模拟各家距离远近不同）
# 结果写在 /srv/vmdata/<wx>/local/tmp/g98-wifi.prop（= 容器 /data/local/tmp/）。
# /data 是每台容器独占的 bind mount，所以：同机重启不变、跨机必然不同。
#
# 注意：本脚本要兼容宿主老 bash 3.2（Debian），不要在"同一行 local"里引用彼此
# 刚赋值的变量，也不要在 ${var:$(...) } 里嵌算术展开 —— 老 bash 会解析失败取到空串。
set -u
C=${1:?usage: g98-wifi-identity.sh <wx1..wx6>}
N=${C#wx}
case "$N" in [1-9]) ;; *) echo "g98-wifi-identity: bad container $C" >&2; exit 1 ;; esac

DATA_ROOT=${G98_SERVE_ROOT:-/srv/vmdata}
PROP="$DATA_ROOT/$C/local/tmp/g98-wifi.prop"
WORLD_HELPER=${G98_WIFI_WORLD:-/root/wifi_world.py}
PYTHON3=${G98_WIFI_PYTHON:-python3}

# 同一秒内连续给五台生成时，bash 的 RANDOM 种子相近，容易撞出相似结果 —— 用 pid+纳秒重播一次
RANDOM=$(( ($$ * 1103515245 + $(date +%N 2>/dev/null || echo 12345) / 1000) & 32767 ))

HEXD=(0 1 2 3 4 5 6 7 8 9 a b c d e f)
CHARD=(a b c d e f g h j k m n p q r s t u v w x y z 2 3 4 5 6 7 8 9)
# 旧版内嵌的 50 个备选，只在 /root/wifi_world.py 不可用时作兜底。
# 正常路径从 wifi_world.py 的五组×70 大池按容器组随机取，池定义与 persona.py 共用。
PERSONAL_SSIDS=(
  "一屋两人三餐四季" "小橘子的窝" "咖啡续命中" "清晨六点半" "榴莲披萨"
  "月亮不营业" "今天也要加油" "四季平安" "面包会有的" "奶油小方"
  "404_NOT_FOUND" "楼上别蹭网" "今晚吃火锅" "摸鱼办事处" "橘猫先生"
  "正在缓冲99%" "打工人基地" "周末不加班" "晚风和你" "懒人沙发"
  "不要连我WiFi" "咸鱼翻身中" "凌晨三点的猫" "来瓶冰可乐" "佛系青年"
  "一只小可爱" "奶茶续命" "早睡不可能" "追剧小分队" "干饭第一名"
  "清风徐来" "西瓜味夏天" "快乐老家" "山海藏深意" "人间烟火气"
  "多吃蔬菜" "猫狗双全" "楼下水果店" "慢热型选手" "向阳而生"
  "保持热爱" "发财暴富" "秋名山车神" "幸福一家人" "星星坠入梦乡"
  "生活明朗万物可爱" "明天也要开心呀" "小王的小窝" "有只猫叫年糕" "今天不想上班"
)

rand_hex() { # $1 = 位数
  local i
  local out=""
  local n=$1
  for ((i = 0; i < n; i++)); do out+=${HEXD[$((RANDOM % 16))]}; done
  printf '%s' "$out"
}
rand_lower() { # $1 = 位数
  local i
  local out=""
  local n=$1
  local m=${#CHARD[@]}
  for ((i = 0; i < n; i++)); do out+=${CHARD[$((RANDOM % m))]}; done
  printf '%s' "$out"
}

if [ ! -s "$PROP" ]; then
  mkdir -p "$(dirname "$PROP")"
  # 五台各用一种常见家用路由器型号/命名风格，避免"五台同一个品牌同一型号"。
  case $(( (N - 1) % 5 )) in
    0) BRAND="TP-LINK"; OUI="50:64:2b"; SSID="TP-LINK_5G_$(rand_hex 4)"; BAND="a"; CH=149; WIDTH=1 ;;
    1) BRAND="ChinaNet"; OUI="c0:5e:79"; SSID="ChinaNet-$(rand_hex 4)"; BAND="g"; CH=6; WIDTH=0 ;;
    2) BRAND="Xiaomi"; OUI="78:11:dc"; SSID="Xiaomi_AX3000_$(rand_hex 4)"; BAND="a"; CH=157; WIDTH=0 ;;
    3) BRAND="HUAWEI"; OUI="48:8e:ef"; SSID="HUAWEI-$(rand_hex 4)"; BAND="g"; CH=11; WIDTH=0 ;;
    4) BRAND="MERCURY"; OUI="1c:60:de"; SSID="MERCURY_5G_$(rand_hex 4)"; BAND="a"; CH=161; WIDTH=0 ;;
  esac
  # 默认名之外，超过一半的家庭会自己改 Wi-Fi 名；只覆盖 SSID，品牌/OUI/其他字段保持原逻辑。
  if [ $((RANDOM % 100)) -lt 55 ]; then
    NEW_SSID=""
    if [ -r "$WORLD_HELPER" ]; then
      NEW_SSID=$("$PYTHON3" "$WORLD_HELPER" home-ssids \
        --group "$(( (N - 1) % 5 ))" --pick "$(( RANDOM % 70 ))" 2>/dev/null || true)
    fi
    if [ -n "$NEW_SSID" ]; then
      SSID="$NEW_SSID"
    else
      SSID="${PERSONAL_SSIDS[$(( ((N - 1) % 5) * 10 + (RANDOM % 10) ))]}"
    fi
  fi
  BSSID="$OUI:$(rand_hex 2):$(rand_hex 2):$(rand_hex 2)"
  PSK="$(rand_lower 10)"
  # 目标 RSSI：-35 ~ -58 dBm（真实家居环境里自家路由器的常见区间）
  RSSI=$(( -35 - (RANDOM % 24) ))
  # 该 BSS 的 txpower（hwsim 里容器看到的 RSSI ≈ rx_rssi(phy) + txpower(vif)）
  TXP=$(( 10 + (RANDOM % 7) ))
  # 新版可见邻居由 wifi_world.py 按手机位置和距离实时算，不再把随机位掩码写进
  # prop。保留空的 neighbors= 行兼容读取该字段的旧工具和既有部署。
  NB_SEL=""

  {
    printf '# g98 virtual home AP for %s (generated %s)\n' "$C" "$(date -Iseconds)"
    printf 'brand=%s\n' "$BRAND"
    printf 'ssid=%s\n' "$SSID"
    printf 'psk=%s\n' "$PSK"
    printf 'bssid=%s\n' "$BSSID"
    printf 'band=%s\n' "$BAND"
    printf 'channel=%s\n' "$CH"
    printf 'width=%s\n' "$WIDTH"
    printf 'txpower=%s\n' "$TXP"
    printf 'rssi=%s\n' "$RSSI"
    printf 'neighbors=%s\n' "$NB_SEL"
  } > "$PROP"
  chmod 644 "$PROP"
fi

SSID=$(sed -n 's/^ssid=//p' "$PROP" | head -n1)
RSSI=$(sed -n 's/^rssi=//p' "$PROP" | head -n1)
echo "$C ssid=$SSID rssi=$RSSI prop=$PROP"
