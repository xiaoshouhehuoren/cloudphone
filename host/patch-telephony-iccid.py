import re, sys
# telephony-common patch v3
#
# 背景：本机 libril 只注册 HIDL radio@1.1，而 CardStatus.iccid 是 radio@1.2 才有的字段，
# 所以 RILJ 永远拿不到 ICCID -> SubscriptionInfoUpdater 报 "handleSimLoaded: IccID null"
# -> 不建 subscription -> defaultSubId=-1。
#
# v1 注入编译期常量（五台同卡，强指纹）。v2 改读 persist.vendor.g98.iccid，但属性名
# 里的项目标记会出现在 getprop 全量输出里 —— 微信/风控 app 都能读到。v3 改用 AOSP 原生
# 就存在的 persist.vendor.radio.iccid（真机由 vendor RIL 写入），语义一致且无可疑字符串。
P = '/root/jt/tcomp/smali/com/android/internal/telephony/RadioResponse.smali'
PROP_NEW = 'persist.vendor.radio.iccid'
PROP_V2 = 'persist.vendor.g98.iccid'
PROP_V1 = '89860012345678901234'

src = open(P).read()

if PROP_NEW in src:
    print('ALREADY_PATCHED_V3'); sys.exit(0)

# --- 从 v2 升起：只把属性名换掉（常量默认值保留，补丁失效时仍能跑起来）---
if src.count(PROP_V2) == 1:
    src = src.replace(PROP_V2, PROP_NEW)
    open(P, 'w').write(src)
    print('PATCHED_V3_FROM_V2')
    sys.exit(0)

# --- 从 v1 升起：把固定常量换成属性读取 ---
V1 = '    const-string v1, "%s"\n    iput-object v1, p2, Lcom/android/internal/telephony/uicc/IccCardStatus;->iccid:Ljava/lang/String;' % PROP_V1
NEW = """    # read this container's own emulated ICCID (see host/sim-identity.sh).
    const-string v1, "%s"
    const-string v2, "%s"
    invoke-static {v1, v2}, Landroid/os/SystemProperties;->get(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    iput-object v1, p2, Lcom/android/internal/telephony/uicc/IccCardStatus;->iccid:Ljava/lang/String;""" % (PROP_NEW, PROP_V1)
if src.count(V1) == 1:
    src = src.replace(V1, NEW)
    open(P, 'w').write(src)
    print('PATCHED_V3_FROM_V1')
    sys.exit(0)

# --- 全新打补丁：锚在 SlotPortMapping 注入之后 ---
marker = '    iput-object v1, p2, Lcom/android/internal/telephony/uicc/IccCardStatus;->mSlotPortMapping:Lcom/android/internal/telephony/uicc/IccSlotPortMapping;'
n = src.count(marker)
assert n == 1, 'marker count %d' % n
src = src.replace(marker, marker + '\n\n' + NEW)
open(P, 'w').write(src)
print('PATCHED_V3_FRESH')
