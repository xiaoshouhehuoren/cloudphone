#!/bin/bash
# sim-identity.sh <wx1..wx9> -- 生成/确保每台容器独有的 SIM 身份
#
# 为什么需要：五台容器如果共用同一个 ICCID/IMSI/IMEI，等于"同一张 SIM 卡被克隆到
# 五台手机里"，这本身就是强指纹。真实世界里每台手机的 SIM、IMEI 都不一样。
#
# 身份存放在 /srv/vmdata/<wx>/vendor/radio/modem.prop（= 容器内
# /data/vendor/radio/modem.prop，真机就是在这个目录放 modem 状态）。
# /data 是每台容器独立的 bind mount，所以：
#   * 同一台机器重启后身份不变（人格稳定，不会被判成"手机换卡"）
#   * 不同机器身份必然不同（不会被聚类成同一张卡）
#
# 注意 1：文件名与字段名都不要带项目标记。riskcheck 之类工具虽然只扫 getprop，
#         但 /data/local/tmp 里的文件名同样是取证面，中性命名成本为零。
# 注意 2：本脚本要在宿主 bash 3.2（Debian/macOS 老 bash）与 bash 5 下都能跑，
#         所以不要依赖 `local a=1 b=${#a}` 这种同一行内互相引用的写法 —— 老 bash
#         会先展开全部右侧再赋值，${#a} 在 a 还没赋值时取到空串（配 set -u 直接 unbound）。
set -u
C=${1:?usage: sim-identity.sh <wx1..wx9>}
N=${C#wx}
case "$N" in [1-9]) ;; *) echo "sim-identity: bad container $C" >&2; exit 1 ;; esac

DATA_ROOT=${VM_SERVE_ROOT:-/srv/vmdata}
PROP="$DATA_ROOT/$C/vendor/radio/modem.prop"

rand_digits() { # $1 = 位数
  local i
  local out=""
  for ((i = 0; i < $1; i++)); do out+=$((RANDOM % 10)); done
  printf '%s' "$out"
}

# IMEI 校验位（Luhn）：从右往左，第 2、4、6… 位（1 基）乘 2，>9 减 9，求和补足到 10 的倍数。
# 传进来的是 14 位号码本体，返回 1 位校验位；真机 IMEI 必过这个校验。
luhn_check() {
  local d="$1"
  local i digit
  local sum=0
  local n=${#d}
  for ((i = 0; i < n; i++)); do
    digit=${d:$i:1}
    if (( (n - i) % 2 == 1 )); then
      digit=$((digit * 2))
      if ((digit > 9)); then digit=$((digit - 9)); fi
    fi
    sum=$((sum + digit))
  done
  echo $(( (10 - sum % 10) % 10 ))
}

if [ ! -s "$PROP" ]; then
  mkdir -p "$(dirname "$PROP")"
  # /data/vendor 在宿主机上是 root:root 0771，容器内 init 会把它改成 radio:radio
  # 0770（见 atmodem.rc 的 post-fs-data）。宿主侧写文件不需要这个权限，但保持
  # owner 一致，避免容器内 atmodemd（user radio）读不到。
  chown 1001:1001 "$(dirname "$PROP")" 2>/dev/null || true
  # ICCID：20 位，中国移动 898600 段
  ICCID="898600$(rand_digits 14)"
  # IMSI：15 位 = 460 + MNC(2) + 10 位；MNC 按机器轮转，五台尽量不撞
  case $((N % 4)) in
    0) MNC=00 ;; 1) MNC=02 ;; 2) MNC=07 ;; 3) MNC=08 ;;
  esac
  IMSI="460${MNC}$(rand_digits 10)"
  # IMEI：15 位，TAC 86123456 段 + 7 位序列 + Luhn 校验位
  IMEI_BODY="8612345$(rand_digits 7)"
  IMEI="${IMEI_BODY}$(luhn_check "$IMEI_BODY")"
  # MSISDN：11 位手机号，按国内常见号段随机
  PREFIXS=(138 139 150 151 152 158 159 182 183 187 188)
  NP=${#PREFIXS[@]}
  MSISDN="${PREFIXS[$((RANDOM % NP))]}$(rand_digits 8)"
  MCCMNC="460${MNC}"

  # 用 printf 逐行写，不用 heredoc：heredoc 里的 $(date) 之类的替换在老 bash +
  # set -u 下有坑，而且写死了也不好做行尾控制。
  {
    printf '# USIM identity for slot1 (generated %s)\n' "$(date -Iseconds)"
    printf 'iccid=%s\n' "$ICCID"
    printf 'imsi=%s\n' "$IMSI"
    printf 'imei=%s\n' "$IMEI"
    printf 'msisdn=%s\n' "$MSISDN"
    printf 'mccmnc=%s\n' "$MCCMNC"
    printf 'oplong=CHINA MOBILE\n'
    printf 'opshort=CMCC\n'
    printf 'spn=CMCC\n'
  } > "$PROP"
  chmod 644 "$PROP"
fi

ICCID=$(sed -n 's/^iccid=//p' "$PROP" | head -n1)
IMEI=$(sed -n 's/^imei=//p' "$PROP" | head -n1)
MSISDN=$(sed -n 's/^msisdn=//p' "$PROP" | head -n1)
echo "$C iccid=$ICCID imei=$IMEI msisdn=$MSISDN prop=$PROP"
