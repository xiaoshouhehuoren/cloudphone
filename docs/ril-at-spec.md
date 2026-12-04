# 虚拟 Modem（AT 模拟器）规格书 — reference-ril / Android 13 / redroid aarch64

> 本文只做本地源码取证（源码已落在 cloudphone/docs/_src/），未接触远程板子与 Docker 容器。
> 目标：自建 TCP AT 模拟器，让 /vendor/bin/hw/rild + libreference-ril.so 认为存在中国移动 USIM、
> 已注册 LTE、信号良好，从而让 TelephonyManager 报 simState=READY、operator=46000 中国移动、网络制式 LTE。

基线：AOSP `android13-release`（aosp-mirror/platform_hardware_ril、platform_frameworks_opt_telephony、
platform_system_core、platform_frameworks_native、platform_hardware_interfaces）。
行号均为该分支下 `hardware/ril/reference-ril/reference-ril.c` 等文件的真实行号。

---

## 0. 结论速查（TL;DR）

| 问题 | 结论 | 依据 |
| --- | --- | --- |
| `-p <port>` 是 client 还是 listen | **主动 connect 的 TCP client**，连到 `localhost:<port>`。所以模拟器必须是 **TCP server（listen）** | `reference-ril.c:3668-3669` `fd = socket_network_client("localhost", s_port, SOCK_STREAM);`；libcutils `socket_network_client_unix.cpp` 注释 `// Connect to the given host and port.` |
| `-d /dev/ttyX` | `open(path, O_RDWR)`；仅当路径以 `/dev/ttyS` 开头时清 termios 的 `l_cflag`（关回显） | `reference-ril.c:3674-3682` |
| `-s <name>` | `socket_local_client(name, ANDROID_SOCKET_NAMESPACE_FILESYSTEM, SOCK_STREAM)`，Android local socket，不是 TCP | `reference-ril.c:3670-3673` |
| libpath / libargs | `vendor.rild.libpath` / `vendor.rild.libargs`（RIL_SHLIB 分支），libargs 按空格切分成 argv，末尾自动追加 `-c 0` | `rild.c:39-43, 195-211` |
| HIDL 服务名 | 基名 `slot`，默认实例 **`slot1`**（clientId=="0" 时不拼接） | `ril_internal.h` `RIL_SERVICE_NAME_BASE "slot"`、`ril.cpp:106-108`、`rild.c:151-154` |
| 注册的接口 | `android.hardware.radio@1.1::IRadio/slot1`（继承链含 1.0） | `ril_service.cpp:8415-8453` `radioService[i]->registerAsService(serviceNames[i])` |
| framework 怎么找 | RILJ 依次试 V1_6→V1_5→…→V1_0 的 `IRadio.getService("slot1", true)` | `RIL.java:268, 587-668` |
| 需要 VINTF manifest 吗 | **不需要**（SELinux disabled 更不需要）。hwservicemanager 只校验 ACL，源码注释明确不强制 | `ServiceManager.cpp:311-335, 395-430` |
| 支持 NR/5G 吗 | **不支持**。`ril.h` 无 `RADIO_TECH_NR`，`reference-ril.c` 全文无 C5GREG/NR5G/EN-DC。最高只能报 LTE(14) | `ril.h:246-265`、全文 grep |
| 命令超时 | 除握手 250ms 外 **全部无限等待**（`timeoutMsec == 0 means infinite timeout`）。漏回终止符 = RIL 永久卡死 | `atchannel.c:672-732` |

---

## 1. rild 启动链路（/vendor/bin/hw/rild）

### 1.1 属性与参数

    rild.c:39  #define LIB_PATH_PROPERTY   "vendor.rild.libpath"   // RIL_SHLIB 分支
    rild.c:40  #define LIB_ARGS_PROPERTY   "vendor.rild.libargs"
    rild.c:42  #define LIB_PATH_PROPERTY   "rild.libpath"          // 非 SHLIB 分支

启动流程（rild.c:101-215）：

1. 解析 `-l <libpath>`、`-c <clientId>`、`--`（`--` 之后全部当成 vendor RIL 的 argv）。
2. `clientId` 缺省为 `"0"`；当 `strncmp(clientId,"0",...) != 0` 时才把服务名拼成 `base+clientId`（rild.c:151-154）→ 默认即 `slot1`。
3. `rilLibPath` 为空则 `property_get("vendor.rild.libpath")`；仍为空 → `goto done`（**静默退出，无任何日志**，这是 no-ril 分支）。
4. `dlopen(rilLibPath, RTLD_NOW)`，失败 `exit(EXIT_FAILURE)`；`dlsym("RIL_Init")` 失败同样 exit。
5. argv 来源：有 `--` 则用命令行剩余参数，否则 `property_get("vendor.rild.libargs")` 后 `make_argv()` 按空格切分。
6. 末尾追加 `-c <clientId>`，`rilArgv[0] = argv[0]`，然后 `funcs = rilInit(&s_rilEnv, argc, rilArgv); RIL_register(funcs);`。

所以两种等效配置：

    # 方式 A：属性（需在 rild 启动前设置）
    setprop vendor.rild.libpath /vendor/lib64/libreference-ril.so
    setprop vendor.rild.libargs "-p 9000"

    # 方式 B：绕过属性直接起（推荐调试用，SELinux disabled 下可直接跑）
    /vendor/bin/hw/rild -l /vendor/lib64/libreference-ril.so -- -p 9000

注：`vendor.rild.libargs` 里写 `-p 9000`，reference-ril 的 `getopt(argc, argv, "p:d:s:c:")` 才能吃到（reference-ril.c:3724）。

### 1.2 `-p` 的确切语义（关键）

    reference-ril.c:3665  for (;;) {
    reference-ril.c:3666      fd = -1;
    reference-ril.c:3667      while (fd < 0) {
    reference-ril.c:3668          if (s_port > 0) {
    reference-ril.c:3669              fd = socket_network_client("localhost", s_port, SOCK_STREAM);
    reference-ril.c:3670          } else if (s_device_socket) {
    reference-ril.c:3671              fd = socket_local_client(s_device_path, ANDROID_SOCKET_NAMESPACE_FILESYSTEM, SOCK_STREAM);
    reference-ril.c:3674          } else if (s_device_path != NULL) {
    reference-ril.c:3675              fd = open (s_device_path, O_RDWR);

`socket_network_client()` 属于 libcutils，实现文件 `system/core/libcutils/socket_network_client_unix.cpp`：

    // Connect to the given host and port.
    // timeout is in seconds (0 for no timeout).
    // Returns a file descriptor or -1 on error.
    int socket_network_client_timeout(const char* host, int port, int type, int timeout, ...)
    { ... getaddrinfo(host, port_str, &hints); ... connect(s, addrs->ai_addr, addrs->ai_addrlen); ... }

结论：**reference-ril 是 client，主动 connect 到 localhost:port**。模拟器必须 `listen()`，不能用 connect 去连 rild。

要点：

- `host` 是字面量 `"localhost"`，`getaddrinfo` 的 `hints.ai_family = AF_UNSPEC`，可能先返回 `::1`。**建议同时 bind 127.0.0.1 与 ::1**（或 bind `::` 并开 v6only=0），否则可能连不上。
- 连接失败时 `perror("opening AT interface. retrying...")` + `sleep(10)` 无限重试（reference-ril.c:3685-3689），所以**先起 rild 后起模拟器也能自愈**（最多等 10s）。
- 连上后：`s_closed = 0; at_open(fd, onUnsolicited); RIL_requestTimedCallback(initializeCallback, NULL, &TIMEVAL_0); sleep(1); waitForClose();`（3692-3706）。
- socket 断开 → `onATReaderClosed()` 置 `s_closed=1`、状态变 UNAVAILABLE；主循环打印 `Re-opening after close` 并重连，**会重新跑一遍 initializeCallback**，模拟器要能接受重复握手。

### 1.3 `-d /dev/ttyX`

    fd = open(s_device_path, O_RDWR);
    if (fd >= 0 && !memcmp(s_device_path, "/dev/ttyS", 9)) {
        tcgetattr(fd, &ios); ios.c_lflag = 0;  // disable ECHO, ICANON, etc...
        tcsetattr(fd, TCSANOW, &ios);
    }

只有 `/dev/ttyS*` 会关回显；其他路径（如 `/dev/pts/N`、`/dev/ttyGS0`）**不关**，模拟器端必须自己保证不回显。

---

## 2. 启动时序：RIL_Init → mainLoop → initializeCallback

### 2.1 RIL_Init 参数解析（reference-ril.c:3715-3760）

    while (-1 != (opt = getopt(argc, argv, "p:d:s:c:"))) {
        case p: s_port = atoi(optarg); if (s_port == 0) { usage(); return NULL; } RLOGI("Opening loopback port %d", s_port);
        case d: s_device_path = optarg;                                  RLOGI("Opening tty device %s", ...);
        case s: s_device_path = optarg; s_device_socket = 1;             RLOGI("Opening socket %s", ...);
        case c: RLOGI("Client id received %s", optarg);   // 只打印，不参与逻辑
    }
    if (s_port < 0 && s_device_path == NULL) { usage(); return NULL; }   // usage: "reference-ril requires: -p <tcp port> or -d /dev/tty_device"

随后 `calloc ModemInfo`、`pthread_create(mainLoop, detach)`、`return &s_callbacks;`。**RIL_Init 本身不发任何 AT**。

### 2.2 initializeCallback 真实 AT 序列（reference-ril.c:3354-3431，顺序即源码顺序）

| # | 指令 | 期望回复 | 说明 / 失败后果 |
| --- | --- | --- | --- |
| 0 | （无 AT）`setRadioState(RADIO_STATE_OFF)` | — | 发 UNSOL RADIO_STATE_CHANGED + UNSOL SIM_STATUS_CHANGED |
| 1 | `ATE0Q0V1`（握手，最多 8 次，每次 250ms） | `OK` | `at_handshake()`；成功后 `sleepMsec(250)` 排空多余 OK |
| 2 | `AT+CTEC?` | `+CTEC: 4,1f` + `OK` | 多模探测。失败则试 `AT+WNAM`；都失败 → 只报 GSM（GPRS） |
| 3 | `AT+CTEC=?` | `+CTEC: 0,1,4` + `OK` | 仅当 2 成功时发；techs 位 = Σ(1<<val) |
| 4 | `ATE0Q0V1` | `OK` | 再次关回显/verbose |
| 5 | `ATS0=0` | `OK` | 关自动应答 |
| 6 | `AT+CMEE=1` | `OK` | 开 `+CME ERROR: <code>` |
| 7 | `AT+CREG=2` | `OK`（或 `ERROR`） | 失败会自动补发 `AT+CREG=1` |
| 8 | `AT+CGREG=1` | `OK` | GPRS 注册事件 |
| 9 | `AT+CCWA=1` | `OK` | 呼叫等待 |
| 10 | `AT+CMOD=0` | `OK` | — |
| 11 | `AT+CMUT=0` | `OK` | — |
| 12 | `AT+CSSN=0,1` | `OK` | — |
| 13 | `AT+COLP=0` | `OK` | — |
| 14 | `AT+CSCS="HEX"` | `OK` | **注意**：之后字符串类响应仍按明文返回（见踩坑 5） |
| 15 | `AT+CUSD=1` | `OK` | — |
| 16 | `AT+CGEREP=1,0` | `OK` | — |
| 17 | `AT+CMGF=0` | `OK` | PDU 模式 |
| 18 | `AT+CFUN?` | `+CFUN: 1` + `OK` | `isRadioOn()>0` 才 `setRadioState(ON)`；**只接受 0/1** |

注意：**源码里没有单独的 `AT+CFUN=1`**。`AT+CFUN=1` 只出现在 `requestRadioPower`（用户/框架亮屏开射频时）。
开机若 `AT+CFUN?` 回 `+CFUN: 0`，radio 会停在 OFF，框架随后发 `RIL_REQUEST_RADIO_POWER(1)` 才走 `AT+CFUN=1`。
两种都可行，推荐直接回 `+CFUN: 1` 缩短链路。

### 2.3 状态机：SIM_READY 到底怎么触发（重要，容易理解错）

    setRadioState(newState) {                       // reference-ril.c:2803-2848
        if (s_closed > 0) newState = RADIO_STATE_UNAVAILABLE;
        if (sState != newState || s_closed > 0) { sState = newState; cond_broadcast; }
        if (sState != oldState) {
            RIL_onUnsolicitedResponse(RIL_UNSOL_RESPONSE_RADIO_STATE_CHANGED, NULL, 0);
            RIL_onUnsolicitedResponse(RIL_UNSOL_RESPONSE_SIM_STATUS_CHANGED, NULL, 0);
            if (sState == RADIO_STATE_ON) onRadioPowerOn();
        }
    }

    onRadioPowerOn() { pollSIMState(NULL); }        // reference-ril.c:412-427
    onSIMReady()   { at_send_command_singleline("AT+CSMS=1", "+CSMS:", NULL);
                     at_send_command("AT+CNMI=1,2,2,1,1", NULL); }   // 430-444

    pollSIMState() {                              // reference-ril.c:3123-3153
        if (sState != RADIO_STATE_UNAVAILABLE) return;   // ← 反向守卫！
        switch (getSIMStatus()) { ... }
    }

**这是本 RIL 最大的语义陷阱**：

- `pollSIMState` 的守卫是 `if (sState != RADIO_STATE_UNAVAILABLE) return;`，而它唯一的调用点是 `onRadioPowerOn()`，
  此时 `sState` 刚刚被置为 `ON` → **`pollSIMState` 立刻 return，一条 `AT+CPIN?` 都不会发**。
- 也就是说：**开机链路上 `AT+CPIN?` 只由框架的 `RIL_REQUEST_GET_SIM_STATUS` 触发**（`getCardStatus() → getSIMStatus() → AT+CPIN?`）。
- 框架被唤醒的时机正是 `setRadioState(ON)` 时发出的 `RIL_UNSOL_RESPONSE_SIM_STATUS_CHANGED`（reference-ril.c:2836）。
- 因此：**模拟器不需要主动发任何 URC 来宣告 SIM 就绪**；只要 `AT+CPIN?` 回 `+CPIN: READY` + `OK`，框架取状态时就变 READY。
- 反面：`AT+CPIN?` 回 `+CME ERROR: 10` → `SIM_ABSENT`（无卡）；回 `+CME ERROR: 3` 或其它 → `SIM_NOT_READY`。
  在 `sState==UNAVAILABLE` 期间若 `getSIMStatus()` 得 `SIM_NOT_READY`，`pollSIMState` 会每秒自旋重试，形成 1Hz 的 `AT+CPIN?` 风暴。

`getCardStatus()`（reference-ril.c:3007-3108）不访问 AT 之外的东西：

- `SIM_ABSENT` → `RIL_CARDSTATE_ABSENT`，`num_apps = 0`；
- 否则 `RIL_CARDSTATE_PRESENT`，`num_apps = 3`；`applications[0]=app_status_array[sim]`（GSM/USIM）、`[1]=[sim+6]`（RUIM）、`[2]=[sim+12]`（ISIM）；
- `SIM_READY(2)` 那一行是 `{ RIL_APPTYPE_USIM, RIL_APPSTATE_READY, RIL_PERSOSUBSTATE_READY, NULL, NULL, 0, RIL_PINSTATE_UNKNOWN, RIL_PINSTATE_UNKNOWN }`（3016-3017）→ 框架据此判 `SIM_STATE_READY`。

---

## 3. AT 通道解析规则（写模拟器必须逐条对齐）

### 3.1 行与终止符

    atchannel.c:477  writeline(): memcpy(s_command, "\r") —— 只发 CR，不发 LF
    atchannel.c:301  findNextEOL(): 遇到 \r 或 \n 断行；"> " 特判（SMS 提示，不要求换行）
    atchannel.c:325  readline(): 跳过行首连续的 \r\n（空行）

→ 模拟器接收侧按 `\r`（兼容 `\n`）切行；发送侧用 `\r\n` 或 `\r` 均可（空行会被跳过）。

### 3.2 终止符集合（strStartsWith 前缀匹配）

    成功： "OK", "CONNECT"
    失败： "ERROR", "+CMS ERROR:", "+CME ERROR:", "NO CARRIER", "NO ANSWER", "NO DIALTONE"

### 3.3 四种等待类型（processLine, atchannel.c:234-292）

| 类型 | 用于 | 收中间行的条件 | 备注 |
| --- | --- | --- | --- |
| NO_RESULT | `at_send_command`、handshake | 不收，所有行当 URC | 中间行一律抛给 onUnsolicited |
| NUMERIC | `at_send_command_numeric`（AT+CIMI / AT+CGSN） | 仅当还没有中间行 且 `isdigit(line[0])` | 裸数字，不能带引号、不能带前缀 |
| SINGLELINE | `at_send_command_singleline` | 仅当还没有中间行 且 `strStartsWith(line, prefix)` | **只收第一行**，第二条同前缀行会变 URC |
| MULTILINE | `at_send_command_multiline`（AT+COPS? 组合、AT+CGACT?、AT+CGDCONT?） | 每行前缀匹配即收 | 多行都必须带同前缀 |

### 3.4 超时（关键）

    atchannel.c:695  // timeoutMsec == 0 means infinite timeout
    at_send_command / singleline / numeric / multiline / sms 全部传 0 → 无限等待
    只有 at_handshake 传 HANDSHAKE_TIMEOUT_MSEC = 250（retry 8 次）

**任务书里说的 20s 超时在本源码中不存在。模拟器只要漏回一个终止符，RIL 命令线程就永久阻塞**（reader 线程还活着，但请求队列不再前进）。

### 3.5 分词（at_tok.c）

- `at_tok_start()`：`strchr(line, 0x3A)` 找第一个冒号并跳过，之后 `skipWhiteSpace`。**没有冒号 = 解析失败**。
- `nextTok()`：先去空白；若以 `"` 开头则取到下一个 `"` 并吞掉紧随的逗号；否则 `strsep(&p, ",")`。
- `at_tok_nextint`：`strtol`；`at_tok_nexthexint`：`strtoul(base 16)`，**接受裸 hex 和 0x 前缀**。
- `at_tok_nextbool`：先按逗号取第一段再判断，**只接受 `0` 或 `1`**，其它一律失败（`+CFUN: 4` 返回 -1；`+CFUN: 1,0` 只会取到 `1`，能过）。
- `at_tok_hasmore`：剩余串非空即真。

---

## 4. 关键指令逐条规格

### 4.1 初始化 / 通用

| 指令 | 期望回复（含终止符） | 解析点 |
| --- | --- | --- |
| `ATE0Q0V1` | `OK` | 握手专用，250ms 超时，必须快 |
| `ATE0` / `ATQ0V1` | `OK` | — |
| `ATS0=0` | `OK` | — |
| `AT+CMEE=1` | `OK` | 之后错误用 `+CME ERROR: <n>` |
| `AT+CREG=2` | `OK` | 设成 2 后 `AT+CREG?` 带 lac/cid |
| `AT+CREG=1` | `OK` | CREG=2 失败时的回退 |
| `AT+CGREG=1` | `OK` | — |
| `AT+CCWA=1` `AT+CMOD=0` `AT+CMUT=0` `AT+CSSN=0,1` `AT+COLP=0` `AT+CUSD=1` `AT+CGEREP=1,0` `AT+CMGF=0` | 各自 `OK` | — |
| `AT+CSCS="HEX"` | `OK` | 只影响部分字符串编码，reference-ril 传的原样字符串仍是明文 |
| `AT+CFUN?` | `+CFUN: 1` + `OK` | `at_tok_nextbool`，首段**只能是 0/1**（`+CFUN: 4` 判失败） |
| `AT+CFUN=1` / `AT+CFUN=0` | `OK` | 失败时 reference-ril 会用 `AT+CFUN?` 复核 |
| `AT+CSMS=1` | `+CSMS: 1,1,1` + `OK` | SINGLELINE，**必须给中间行**，否则 `AT_ERROR_INVALID_RESPONSE` |
| `AT+CNMI=1,2,2,1,1` | `OK` | — |
| `AT+CLCC` | `OK`（0 条中间行即可） | MULTILINE，没有中间行 = 空通话列表 |

### 4.2 SIM 类

| 指令 | 期望回复 | 说明 |
| --- | --- | --- |
| `AT+CPIN?` | `+CPIN: READY` + `OK` | 字符串必须**逐字等于 `READY`**（大小写敏感）。`SIM PIN`/`SIM PUK`/`PH-NET PIN` 有专门含义，其它任何值 → `SIM_ABSENT` |
| `AT+CIMI` | `460001234567890` + `OK` | NUMERIC：**裸数字、不带引号**。成功路径把该行当 `char*` 直接回传 |
| `AT+CGSN` | `860123456789012` + `OK` | 同上，IMEI 15 位 |
| `AT+CRSM=<cmd>,<fileid>,<p1>,<p2>,<p3>[,<data>]` | `+CRSM: <sw1>,<sw2>[,"<hex>"]` + `OK` | 见第 5 章 |
| `AT+CPIN="1234"` | `OK` | 只在框架要求解 PIN 时出现，正常不用解 |

`getSIMStatus()` 完整判定链（reference-ril.c:2928-2998）：

    1) at_send_command_singleline("AT+CPIN?", "+CPIN:", &p_response)
       err != 0                         -> SIM_NOT_READY
    2) at_get_cme_error(p_response):
         CME_SUCCESS(=0)                -> 继续
         CME_SIM_NOT_INSERTED(=10)      -> SIM_ABSENT
         default                        -> SIM_NOT_READY
    3) at_tok_start + at_tok_nextstr 取字符串:
         "READY"        -> SIM_READY
         "SIM PIN"      -> SIM_PIN
         "SIM PUK"      -> SIM_PUK
         "PH-NET PIN"   -> SIM_NETWORK_PERSONALIZATION
         其它           -> SIM_ABSENT

`at_get_cme_error()`（atchannel.c:928-958）判定顺序：`success > 0` 优先（即使同时有 `+CME ERROR:`），
否则 finalResponse 不以 `+CME ERROR:` 开头返回 `CME_ERROR_NON_CME(-1)`，否则取冒号后整数。

### 4.3 网络注册 / 信号 / 运营商

| 指令 | 期望回复 | 解析规则 |
| --- | --- | --- |
| `AT+CREG?` | `+CREG: 2,1,"1A2B","1A2B0001"` + `OK` | 逗号数决定分支，见下 |
| `AT+CGREG?` | `+CGREG: 1,1,"1A2B","1A2B0001",e` + `OK` | 第 5 个字段是 **hex** 的 RAT |
| `AT+CSQ` | `+CSQ: 20,99,0,0,0,0,0,20,60,15,150,10,0,0` + `OK` | 至少 12 个整数，建议 14 个 |
| `AT+COPS=3,0;+COPS?;+COPS=3,1;+COPS?;+COPS=3,2;+COPS?` | 3 行 `+COPS: ...` + `OK` | 必须恰好 3 行 |
| `AT+COPS?` | `+COPS: 0,0,"CHINA MOBILE"` + `OK` | 单行查询选择模式 |
| `AT+COPS=0` | `OK` | 自动选网 |
| `AT+CTEC?` | `+CTEC: 4,1f` + `OK` | 见 4.4 |
| `AT+CTEC=?` | `+CTEC: 0,1,4` + `OK` | 见 4.4 |
| `AT+CTEC=<n>,"<mask>"` | `OK` | 设置首选网络模式 |

#### 4.3.1 注册状态解析（parseRegistrationState, 1328-1437）

按**逗号个数**分支（不是按字段名）：

| 逗号数 | 期望格式 | 解析 |
| --- | --- | --- |
| 0 | `+CREG: <stat>` | resp[0]=stat；resp[1]=resp[2]=-1 |
| 1 | `+CREG: <n>,<stat>` | 跳过 n，resp[0]=stat |
| 2 | `+CREG: <stat>,<lac>,<cid>` | lac/cid 用 **hexint** |
| 3 | `+CREG: <n>,<stat>,<lac>,<cid>` | 同上，跳过 n |
| 4 | `+CGREG: <n>,<stat>,<lac>,<cid>,<networkType>` | 第 5 项用 **hexint**，count=4 |
| >4 | — | 直接 error → RIL_E_GENERIC_FAILURE |

`<lac>`/`<cid>` 用 `at_tok_nexthexint`，带引号也能收（nextTok 会剥引号），所以 TS 27.007 的 `"1A2B"` 写法可用。

**RAT（网络制式）怎么进框架**：

    if (count > 3) asprintf(&responseStr[3], "%d", registration[3]);   // 1510-1511

- `count` 由 `*items = commas + 1` 决定。3 个逗号 → count=4 → 也会写 responseStr[3]，但 `resp[3]` 在 case 3 里从未赋值（calloc 为 0）→ 得到 `"0"`（UNKNOWN）。
- 想让它等于 LTE(14)，必须走 **case 4**（4 个逗号），且第 5 个字段写成 **hex 的 `e`**（因为用 `at_tok_nexthexint` 解析）：

        +CGREG: 1,1,"1A2B","1A2B0001",e      → registration[3] = 0x0e = 14 → responseStr[3] = "14"

  写成十进制 `14` 会被当 hex 解析成 20（不存在的 RAT）。**这是最容易踩的一个坑**。
- 语音侧主要靠 `RIL_REQUEST_VOICE_RADIO_TECH` → `techFromModemType()`（不受 CREG 影响）。

#### 4.3.2 `AT+CSQ` 的字段顺序（不是猜的，是结构体顺序）

`RIL_SignalStrength_v10` 成员顺序 = GW, CDMA, EVDO, LTE_v8, TD_SCDMA，全部 int：

| idx | 字段 | 合法范围 | 建议值 |
| --- | --- | --- | --- |
| 0 | GW.signalStrength (rssi) | 0-31，99=未知 | 20 |
| 1 | GW.bitErrorRate | 0-7，99=未知 | 99 |
| 2 | CDMA.dbm | 正数（=-dBm） | 0 |
| 3 | CDMA.ecio | — | 0 |
| 4 | EVDO.dbm | — | 0 |
| 5 | EVDO.ecio | — | 0 |
| 6 | EVDO.signalNoiseRatio | 0-8 | 0 |
| 7 | LTE.signalStrength | 0-31，99 | 20 |
| 8 | LTE.rsrp | 44-140（=-dBm） | 60 |
| 9 | LTE.rsrq | 3-20（=-dB） | 15 |
| 10 | LTE.rssnr | -200..300（0.1dB） | 150 |
| 11 | LTE.cqi | 0-15 | 10 |
| 12 | LTE.timingAdvance (v8 起) | 0..0x7FFFFFFE，INT_MAX=无效 | 0 |
| 13 | TD_SCDMA.rscp | 25-120 | 0 |

`requestSignalStrength`（987-1026）：`minNumOfElements = sizeof(RIL_SignalStrength_v6)/4 = 12`、
`maxNumOfElements = sizeof(RIL_SignalStrength_v10)/4 = 14`。前 12 个必须都能解析，否则 GENERIC_FAILURE；
回传长度固定 `sizeof(response)` = 14×4 = 56 字节，`ril_service.cpp:3431` 会校验 `responseLen != sizeof(RIL_SignalStrength_v10)` 直接丢弃。
（结构体成员数：GW 2 + CDMA 2 + EVDO 3 + LTE_v8 6 + TD_SCDMA 1 = 14。）

所以最小可用：`+CSQ: 20,99,0,0,0,0,0,20,60,15,150,10,0,0`（14 个）；只给 12 个（到 LTE.cqi 为止）也能过。

#### 4.3.3 `AT+COPS` 组合命令（1555-1630）

一条命令里带 6 个子命令，**必须回 3 行**：

    AT+COPS=3,0;+COPS?;+COPS=3,1;+COPS?;+COPS=3,2;+COPS?
    +COPS: 0,0,"CHINA MOBILE"        <- 长名（format 0）
    +COPS: 0,1,"CMCC"                <- 短名（format 1）
    +COPS: 0,2,"46000"               <- 数字名（format 2）
    OK

解析：`at_tok_start` → `nextint`(跳过 mode) → `hasmore?` → `nextint`(跳过 format) → `hasmore?` → `nextstr`；
`if (i != 3) goto error` —— **行数不是 3 就整体失败**。

注意：只有数字名长度 **恰好 6** 才会 `sscanf("%3d%3d")` 填 `s_mcc/s_mnc`；`"46000"` 只有 5 位 → `s_mcc/s_mnc` 保持 0。
这只影响 `RIL_REQUEST_GET_CELL_INFO_LIST`（2181-2212）里 GSM CellIdentity 的 mcc/mnc（看起来是 0/0），
**不影响** `TelephonyManager.getNetworkOperator()`（那里直接取 response[2] 字符串）。要 CellInfo 好看可写 `"460000"`，但会污染 operator 字符串，建议保持 `"46000"`。

#### 4.3.4 `AT+CTEC`（决定报 GPRS 还是 LTE）

    probeForModemMode() {                                    // 3315-3348
        if (is_multimode_modem(info)) { return; }            // 走 CTEC 分支
        ... AT+WNAM -> CDMA
        info->supportedTechs = MDM_GSM | MDM_WCDMA | MDM_LTE;
        info->currentTech    = MDM_GSM;  RLOGI("Found GSM Modem");
    }

`is_multimode_modem()`（3293-3310）要求 `query_ctec()` **返回 0**（current 与 preferred 都解析成功）**且** `query_supported_techs()` 成功。

位定义（reference-ril.c:79-83）：`MDM_GSM=0x01, MDM_WCDMA=0x02, MDM_CDMA=0x04, MDM_EVDO=0x08, MDM_LTE=0x10`，
即 tech 索引：0=GSM、1=WCDMA、2=CDMA、3=EVDO、4=LTE（`techs |= (1 << val)`）。

**推荐做法（直接报 LTE）**：

    AT+CTEC?   ->  +CTEC: 4,1f        + OK      ; current=4 → MDM_LTE；preferred 是 hex
    AT+CTEC=?  ->  +CTEC: 0,1,4       + OK      ; supportedTechs = 1|2|16 = 0x13
    AT+CTEC=<n>,"<mask>" -> OK                  ; 框架设首选网络模式时

于是 `techFromModemType(4)` = `switch(1<<4)` = `MDM_LTE` → `RADIO_TECH_LTE(14)`。

**保守做法**：`AT+CTEC?` 回 `ERROR`（且 `AT+WNAM` 也 `ERROR`）→ 落到 `Found GSM Modem`，只报 `RADIO_TECH_GPRS(1)`，界面上是 2G。

陷阱：`AT+CTEC?` 成功但 `AT+CTEC=?` 失败时，`is_multimode_modem` 仍返回 1，而 `supportedTechs` 可能是 0（未赋值），
导致 `networkModePossible()` 对所有模式都失败、`AT+CTEC` 设置全被拒。**两条必须一起实现，或一起不支持**。

### 4.4 短信 / 通话类（都可以最简）

| 指令 | 最小回复 |
| --- | --- |
| `AT+CMGS=<len>`（SMS 下发） | 先进 `> ` 提示（若框架发短信），收 PDU 后 `+CMGS: 1` + `OK`；不打算支持就回 `+CME ERROR: 3` |
| `AT+CMGW` / `AT+CMGD=<i>` | `OK`（或 `+CMS ERROR: 322`） |
| `AT+CNMA=1/2` | `OK` |
| `AT+CLCC` | `OK`（空通话列表） |
| `ATD<number>;` | `OK` 或 `NO CARRIER` |
| `ATA` / `AT+CHLD=...` | `OK` |
| `AT+CUSD=2` | `OK` |
| 其它未知指令 | **回 `OK`**（比 `ERROR` 安全，避免触发回退链） |

---

## 5. SIM 文件读取（AT+CRSM）规格

### 5.1 命令构造（reference-ril.c:2052-2100）

    if (p_args->data == NULL)
        asprintf(&cmd, "AT+CRSM=%d,%d,%d,%d,%d", command, fileid, p1, p2, p3);
    else
        asprintf(&cmd, "AT+CRSM=%d,%d,%d,%d,%d,%s", command, fileid, p1, p2, p3, data);
    at_send_command_singleline(cmd, "+CRSM:", &p_response);

**4 参数变体（`AT+CRSM=...` 只到 p3）只在「不写 SIM」时出现**；`UPDATE_BINARY/UPDATE_RECORD` 会带第 6 段 hex data。
两种都必须支持解析，别只按固定 5 段切分。

### 5.2 响应解析（parseSimResponseLine, 346-361）

    at_tok_start()  -> 跳过 "+CRSM:" 的冒号
    at_tok_nextint  -> sw1
    at_tok_nextint  -> sw2
    if (at_tok_hasmore) at_tok_nextstr -> simResponse（hex 字符串，不带 0x）

所以：

    +CRSM: 144,0,"620C000A2FE2040000000000010000"     ; sw1=144(0x90), sw2=0, data
    +CRSM: 144,0                                      ; 无数据也算合法（sw1、sw2 必须有）
    +CRSM: 106,130                                    ; 文件不存在（0x6A82）
    OK

**返回 `+CME ERROR: 3` 是错的**：那会走 finalResponse 错误分支 → `RIL_E_GENERIC_FAILURE`，
而 `+CRSM: 106,130` 是合法解析，框架侧得到 `IccException`，行为更接近真实 SIM。

sw1 成功值（framework `IccIoResult.success()`，IccIoResult.java:215-217）：`0x90`、`0x91`、`0x9E`、`0x9F`。
最常用 `144,0`（0x9000）。`156,XX`（0x61 XX）表示还有数据，框架会再发一次 GET RESPONSE，能不用就不用。

### 5.3 GET_RESPONSE 的 FCP 模板（Android 只认这几个字节）

`IccFileHandler.java:487-515` 的固定布局（共 15 字节，p3=15）：

| 下标 | 含义 | 取值 |
| --- | --- | --- |
| [0] | 0x62 (FCP tag) | 0x62 |
| [1] | 长度 | 0x0C |
| [2..3] | 文件大小（大端，字节） | 如 0x000A |
| [4..5] | fileid | 如 0x2FE2 |
| [6] | 文件类型 | **必须 0x04（EF）** |
| [7..11] | access conditions | 随便（常 0x00） |
| [12] | 文件状态 | 0x01（可用） |
| [13] | 结构 | **0x00 透明 / 0x01 线性定长** |
| [14] | 记录长度（线性定长才有意义） | 如 0x20 |

校验：线性定长文件若 `data[6] != 4` 或 `data[13] != 1` → `IccFileTypeMismatch`；透明文件只校验 `data[6] == 4`。

现成模板：

    # EF_ICCID 2FE2，透明，10 字节，GET_RESPONSE p3=15
    AT+CRSM=192,12258,0,0,15   ->  +CRSM: 144,0,"620C000A2FE2040000000000010000"
    AT+CRSM=176,12258,0,0,10   ->  +CRSM: 144,0,"98681021436587092143"

    # EF_MSISDN 6F40，线性定长，记录长 32，GET_RESPONSE p3=15
    AT+CRSM=192,28480,0,0,15   ->  +CRSM: 144,0,"620C00206F40040000000000010120"
    AT+CRSM=178,28480,1,4,32   ->  +CRSM: 144,0,"<64 个 hex 字符>"     ; p1=记录号，p2=4 绝对模式

### 5.4 模拟器需要实现的文件清单

Android 13 启动时真正会读的（按重要性）：

| fileid | 名称 | 结构 | 建议大小 | 内容 |
| --- | --- | --- | --- | --- |
| 0x2FE2 (12258) | EF_ICCID | 透明 | 10 | BCD，低半字节先行，见 5.5 |
| 0x6FAD (28589) | EF_AD | 透明 | 4 | `00000002`：**data[3] 低半字节必须 =2**，否则 SIMRecords 拿不到 MNC 长度 → operator 数字为 null |
| 0x6F46 (28486) | EF_SPN | 透明 | 16 | `00` + `80` + UCS2BE(中国移动) + `FF` 填充，见 5.6 |
| 0x6F60 (28512) | EF_PLMN_W_ACT | 透明 | 3~ | 可给 `FFFFFFFF`（无） |
| 0x6F05 (28421) | EF_LI | 透明 | 4 | `656E`（en）+ `FFFF` |
| 0x6F40 (28480) | EF_MSISDN | 线性定长 | 32/rec | 可回 `106,130` 或全 FF |
| 0x6F3A (28474) | EF_ADN | 线性定长 | 32/rec | 回 `106,130` 即可 |
| 0x6F07 (28423) | EF_IMSI | 透明 | 9 | 注意：**Android 13 的 IMSI 走 `AT+CIMI`，不读这个文件**；给了也无害 |
| 0x6F42 (28482) | EF_SMSC | 透明 | 12 | 可回 `106,130` |
| 0x6F7E (28542) | EF_LOCI | 透明 | 11 | 任务书要求，实际启动不读，容错给全 FF |
| 0x6F74 (28532) | EF_BCCH | 透明 | 16 | 同上 |
| 0x6F30 (28464) | EF_PLMNsel | 透明 | 24 | 同上 |

未知 fileid 统一回 `+CRSM: 106,130` + `OK`。

### 5.5 EF_ICCID 的 BCD 编码

`IccUtils.bcdToString()`（IccUtils.java:60-92）：每字节**低半字节在前、高半字节在后**，`f` 跳过。
ICCID `89860112345678901234` → 字节对 `89 86 01 12 34 56 78 90 12 34` 逐对交换 →

    98 68 10 21 43 65 87 09 21 43   ->  hex 串 "98681021436587092143"（20 个字符）

### 5.6 EF_SPN 写中文

`IccUtils.adnStringFieldToString(data, offset=1, length)`：若 `data[1] == 0x80` 则按 **UTF-16BE** 解，
否则按 GSM 7-bit unpacked 解。利用这一点可以直接给中文：

    00                        ; byte0 = display condition（0=显示）
    80                        ; byte1 = 0x80 -> UCS2 分支
    4E2D 56FD 79FB 52A8       ; "中国移动"
    FF FF FF FF FF FF FF      ; 补满到文件长度（16 字节）

若不想折腾编码，给 `00` + GSM7 的 ASCII `"CMCC"` + `FF` 填充也可以（`AT+CSCS="HEX"` 不影响这里，
因为 EF_SPN 解析完全在 framework 侧完成）。

---

## 6. HIDL 服务名与注册

### 6.1 名字从哪来

    ril_internal.h   #define RIL_SERVICE_NAME_BASE "slot"
                     #define RIL1_SERVICE_NAME     "slot1"
    ril.cpp:106      char ril_service_name_base[MAX_SERVICE_NAME_LENGTH] = RIL_SERVICE_NAME_BASE;
    ril.cpp:108      char ril_service_name[MAX_SERVICE_NAME_LENGTH]      = RIL1_SERVICE_NAME;
    rild.c:151       if (strncmp(clientId, "0", MAX_CLIENT_ID_LENGTH))
    rild.c:152           snprintf(ril_service_name, ..., "%s%s", ril_service_name_base, clientId);

rild.rc 没带 `-c`，rild.c 默认 `clientId = "0"` → **不拼后缀**，最终注册名就是 **`slot1`**。

### 6.2 注册动作

    ril.cpp:422-463  RIL_register(funcs)
    ril_service.cpp:8415-8453  radio::registerService(...)
        configureRpcThreadpool(1, true);
        radioService[i] = new RadioImpl;  radioService[i]->mSlotId = i;
        RLOGD("registerService: starting android::hardware::radio::V1_1::IRadio %s", serviceNames[i]);
        (void) radioService[i]->registerAsService(serviceNames[i]);

`RadioImpl` 继承 `V1_1::IRadio`，其 interfaceChain 同时包含 `android.hardware.radio@1.1::IRadio`
与父接口 `android.hardware.radio@1.0::IRadio`，因此 `getService` 在 1.0~1.1 任一级都能命中。

### 6.3 framework 侧如何找到

    RIL.java:268    static final String[] HIDL_SERVICE_NAME = { "slot1", "slot2", "slot3" };
    RIL.java:587+   getRadioProxy():
                    for v in [V1_6, V1_5, V1_4, V1_3, V1_2, V1_1, V1_0]:
                        radio = IRadio.getService(HIDL_SERVICE_NAME[mPhoneId], true /* retry */);
                        if (radio != null) break;

所以 hwservicemanager 里出现 `android.hardware.radio@1.0::IRadio/slot1`（或 1.1）即可被找到，
**不需要** 1.6/1.5 等更高版本。

### 6.4 需要 /vendor/etc/vintf/manifest.xml 吗

**不需要。** `hwservicemanager` 的 `ServiceManager::add()`（ServiceManager.cpp:311-335）只做：

    if (!mAcl.canAdd(IBase::descriptor, pidcon)) return false;
    service->interfaceChain([&](chain){ addSuccess = addImpl(name, service, chain, pidcon); });

`addImpl()`（337-430）也只是对 chain 里每个 fqName 做 `mAcl.canAdd()`。真正的 manifest 检查是**条件性**的：

    // ServiceManager.cpp:397-401（原文）
    // Ideally we could require all HALs registered with hwservicemanager to
    // be in the VINTF manifest. However, this would prevent tests from
    // running, ... So, for HIDL, we rely on VTS.
    if (vintf::Transport::EMPTY != getTransport(childFqName, name)) {   // 只有已在 manifest 里才检查父接口
        ... 要求父接口也在 manifest ...
    }

没写 manifest → `getTransport()` 返回 `EMPTY` → 整段跳过 → **注册成功**。SELinux disabled 时 `canAdd` 的 sepolicy 部分也不会拦。

**建议仍然补一条**（成本低，且能让 `getTransport()` 非空、避免各种 VTS/兼容性检查误判）：

    <manifest version="1.0" type="device">
        <hal format="hidl">
            <name>android.hardware.radio</name>
            <transport>hwbinder</transport>
            <version>1.0</version>
            <interface><name>IRadio</name><instance>slot1</instance></interface>
            <version>1.1</version>
            <interface><name>IRadio</name><instance>slot1</instance></interface>
        </hal>
    </manifest>

---

## 7. 最小可行 AT 模拟器响应表

按「收到该行 → 原样回这些行」实现即可跑通。假设模拟器已 `listen` 在 rild 指定的端口。

### 7.1 初始化握手（按顺序出现）

    ATE0Q0V1                ->  OK
    AT+CTEC?                ->  +CTEC: 4,1f  /  OK
    AT+CTEC=?               ->  +CTEC: 0,1,4  /  OK
    ATE0Q0V1                ->  OK
    ATS0=0                  ->  OK
    AT+CMEE=1               ->  OK
    AT+CREG=2               ->  OK
    AT+CGREG=1              ->  OK
    AT+CCWA=1               ->  OK
    AT+CMOD=0               ->  OK
    AT+CMUT=0               ->  OK
    AT+CSSN=0,1             ->  OK
    AT+COLP=0               ->  OK
    AT+CSCS="HEX"           ->  OK
    AT+CUSD=1               ->  OK
    AT+CGEREP=1,0           ->  OK
    AT+CMGF=0               ->  OK
    AT+CFUN?                ->  +CFUN: 1  /  OK

### 7.2 框架侧查询（初始化之后，顺序不固定）

    AT+CPIN?                ->  +CPIN: READY  /  OK
    AT+CIMI                 ->  460001234567890  /  OK          ; 裸数字，无引号
    AT+CGSN                 ->  860123456789012  /  OK          ; 裸数字
    AT+CSQ                  ->  +CSQ: 20,99,0,0,0,0,0,20,60,15,150,10,0,0  /  OK
    AT+CREG?                ->  +CREG: 2,1,"1A2B","1A2B0001"  /  OK
    AT+CGREG?               ->  +CGREG: 1,1,"1A2B","1A2B0001",e  /  OK   ; 第 5 项是 hex
    AT+COPS=3,0;+COPS?;+COPS=3,1;+COPS?;+COPS=3,2;+COPS?
                            ->  +COPS: 0,0,"CHINA MOBILE"
                                +COPS: 0,1,"CMCC"
                                +COPS: 0,2,"46000"
                                OK
    AT+COPS?                ->  +COPS: 0,0,"CHINA MOBILE"  /  OK
    AT+COPS=0               ->  OK
    AT+CSMS=1               ->  +CSMS: 1,1,1  /  OK
    AT+CNMI=1,2,2,1,1       ->  OK
    AT+CLCC                 ->  OK
    AT+CFUN=1               ->  OK
    AT+CFUN=0               ->  OK
    AT+CTEC=<n>,"<mask>"    ->  OK

### 7.3 CRSM（见第 5 章，最小集）

    AT+CRSM=192,12258,0,0,15   ->  +CRSM: 144,0,"620C000A2FE2040000000000010000"  /  OK
    AT+CRSM=176,12258,0,0,10   ->  +CRSM: 144,0,"98681021436587092143"           /  OK
    AT+CRSM=192,28589,0,0,15   ->  +CRSM: 144,0,"620C00046FAD040000000000010000"  /  OK   ; EF_AD
    AT+CRSM=176,28589,0,0,4    ->  +CRSM: 144,0,"00000002"                       /  OK
    AT+CRSM=192,28486,0,0,15   ->  +CRSM: 144,0,"620C00106F46040000000000010000"    /  OK   ; EF_SPN
    AT+CRSM=176,28486,0,0,16   ->  +CRSM: 144,0,"00804E2D56FD79FB52A8FFFFFFFFFFFF" /  OK
    AT+CRSM=<其它 fileid>,...  ->  +CRSM: 106,130  /  OK

（EF_AD 那条 FCP 的 [2..3] 要写 0x0004 = 4 字节，上面已按 4 字节给；EF_SPN 0x0010 = 16 字节。）

### 7.4 可选 URC（空闲时才能发）

    +CREG: 1,"1A2B","1A2B0001"        ; 2 个逗号 -> case 2：<stat>,<lac>,<cid>
    +CGREG: 1,1,"1A2B","1A2B0001","e" ; 4 个逗号 -> case 4：<n>,<stat>,<lac>,<cid>,<networkType(hex)>

发 URC 的前提：`sState != RADIO_STATE_UNAVAILABLE`（onUnsolicited, 3469）。开机的 OFF/ON 过渡期间 URC 会被丢弃，属正常。

---

## 8. 5G / NR 结论

- `hardware/ril/ril.h`（android13-release）`RIL_RadioTechnology` 枚举到 `RADIO_TECH_LTE_CA = 19` 为止，**没有 NR**。
- `reference-ril.c` 全文 grep：无 `C5GREG`、无 `NR5G`、无 `EN-DC`/`CENDC`、无 `RADIO_TECH_NR`。
- `techFromModemType()` 只有 5 个分支（CDMA/EVDO/GSM/WCDMA/LTE），默认返回 -1。
- 结论：**这套 HIDL RIL 最高只能让 framework 看到 LTE(14)**。想显示 5G/NR 必须换成 AIDL radio HAL
  （`android.hardware.radio.network.IRadio` + `RegStateResult`/`NetworkType` 里带 NR），或厂商 RIL 实现。
- 实践口径：在 reference-ril 方案下，把「4G」做对即可，别承诺 NR。

---

## 9. 踩坑清单（按踩到概率排序）

1. **漏回终止符 = 永久卡死**。除握手 250ms 外所有命令无限等待（atchannel.c:695 注释）。任何分支都必须以 `OK` / `ERROR` / `+CME ERROR:` 结尾。
2. **`-p` 是 client**。必须由模拟器 `listen`；`getaddrinfo("localhost")` 可能先解析出 `::1`，建议同时 bind `127.0.0.1` 和 `::1`。
3. **组合命令 `AT+COPS=3,0;+COPS?;...`**：一条命令回 3 行 `+COPS:`，中间不能夹 `OK`，最后只有一个 `OK`；行数不是 3 直接 GENERIC_FAILURE。
4. **URC 不能在命令应答中间插队**。SINGLELINE 只收第一条前缀行（atchannel.c:268-270），若 `AT+CREG?` 等待期间先来一条 `+CREG:` URC，它会被当成应答，真正的应答会被当 URC。规则：**收到命令 → 回完该命令的所有行 → 空闲时才发 URC**。
5. **`AT+CSCS="HEX"` 之后的陷阱**：真实模组可能把 `AT+CPIN?` 的字符串也 hex 化（`5245414459`）。reference-ril 直接和 `"READY"` 比较 → 会把 hex 值判成 `SIM_ABSENT`。**必须回明文 `READY`**。
6. **`AT+CFUN?` 首段只能回 `0` / `1`**：`at_tok_nextbool` 只认 0/1，回 `+CFUN: 4`（真实模组常见的「飞行模式」值）会被判失败 → radio 永远 OFF、框架侧一切查询都 `RADIO_NOT_AVAILABLE`。
7. **`AT+CSQ` 至少 12 个整数（建议 14 个）**：`sizeof(RIL_SignalStrength_v6)/4 = 12`；rig 侧回传长度精确等于 `sizeof(RIL_SignalStrength_v10) = 56`，`ril_service.cpp:3431` 会校验 `responseLen`，长度不符直接丢包。
8. **CGREG 第 5 个字段是 hex**：LTE 要写 `e` 或 `0E`，写 `14` 会变成 20（不存在的 RAT）。
9. **`AT+CTEC?` 与 `AT+CTEC=?` 要么都给，要么都不给**，只给一个会让 `supportedTechs` 落到 0。
10. **NUMERIC 类不能带引号**：`AT+CIMI` / `AT+CGSN` 的应答必须是行首数字（`isdigit(line[0])`），加引号会解析失败 → `GET_IMSI` 返回 GENERIC_FAILURE。
11. **不要回显命令**。虽然 atchannel 对回显有容忍（回显行只会被当 URC 丢弃），但握手 250ms 内多一行会拖慢节奏；`ATE0` 之后更不该回显。
12. **CRSM 的 `data` 段可能缺失**：`AT+CRSM=192,12258,0,0,15` 只有 5 个参数，写类命令是 6 段。解析时按逗号切，不要按固定长度。
13. **`+CRSM` 的 sw1/sw2 必须是整数**：`+CRSM: 144,0`；若只回 `+CRSM: 9000` 会解析失败。
14. **EF_AD 必须 ≥4 字节且 `data[3] & 0x0f ∈ {2,3}`**，否则 `SIMRecords` 拿不到 MNC 长度 → `getOperatorNumeric()` 返回 null → SIM 侧 46000 拿不到。
15. **重连会重跑 initializeCallback**：socket 断开后主循环 `Re-opening after close` 再连，模拟器要幂等（重复 `ATE0Q0V1` 等照样回 OK）。
16. **别在 `sState == UNAVAILABLE` 期间指望 URC 生效**（onUnsolicited:3469 直接 return）。
17. **`pollSIMState` 的守卫是反的**，开机不会自轮询 `AT+CPIN?`；不要为「催」SIM 状态而主动发 `+CPIN` 相关 URC，正确做法是让 `AT+CPIN?` 应答正确。
18. **`AT+CSMS=1` 必须带中间行**：SINGLELINE + 无中间行 = `AT_ERROR_INVALID_RESPONSE`（atchannel.c:794-802）。
19. **rild 静默退出**：`vendor.rild.libpath` 为空时 rild 直接 `goto done`，`logcat` 里只有 `**RIL Daemon Started**` 之后没了。先查这个属性。
20. **模拟器崩了不会自动恢复 RIL**：`at_open` 失败会 `return 0` 结束 mainLoop 线程，此后永不重连，必须重启 rild。

---

## 10. 验收 / 自检

    # 1) 服务是否注册
    lshal | grep -i radio
    service list | grep -i radio

    # 2) rild 日志（能看到 AT 交互）
    logcat -s RILD:R reference-ril:R use-Rlog/RLOG-RIL:V

    # 3) 状态面
    dumpsys telephony.registry | grep -Ei "mSimState|mServiceState|mOperator"
    getprop | grep -Ei "gsm.sim.state|gsm.operator.numeric|gsm.network.type"

    # 4) 期望值
    gsm.sim.state            = READY
    gsm.operator.numeric     = 46000
    gsm.operator.alpha       = CHINA MOBILE / 中国移动
    gsm.network.type         = LTE        (若 CTEC 走 GSM 分支则是 GPRS)

    # 5) 模拟器侧最小连通性验证（rild 未起时先手测）
    printf "ATE0Q0V1\r" | nc 127.0.0.1 9000     # 期望回 OK

---

## 附录 A：源码锚点

| 主题 | 文件:行 |
| --- | --- |
| getopt / `-p` / `-d` / `-s` | reference-ril.c:3724-3759 |
| mainLoop 连接与重连 | reference-ril.c:3655-3709 |
| usage 文案 | reference-ril.c:3645-3653 |
| initializeCallback 全序列 | reference-ril.c:3354-3431 |
| setRadioState / URC | reference-ril.c:2803-2848 |
| onRadioPowerOn / onSIMReady | reference-ril.c:412-444 |
| pollSIMState（反向守卫） | reference-ril.c:3123-3153 |
| getSIMStatus | reference-ril.c:2928-2998 |
| getCardStatus / app_status_array | reference-ril.c:3007-3108 |
| parseRegistrationState | reference-ril.c:1328-1437 |
| requestRegistrationState | reference-ril.c:1441-1513 |
| requestOperator | reference-ril.c:1555-1630 |
| requestSignalStrength | reference-ril.c:987-1026 |
| requestSIM_IO | reference-ril.c:2052-2100 |
| parseSimResponseLine | reference-ril.c:346-361 |
| requestGetCellInfoList | reference-ril.c:2181-2212 |
| techFromModemType | reference-ril.c:2158-2179 |
| probeForModemMode / is_multimode_modem | reference-ril.c:3293-3348 |
| query_ctec / query_supported_techs | reference-ril.c:3236-3291 |
| onUnsolicited | reference-ril.c:3461-3612 |
| atchannel processLine / 等待类型 | atchannel.c:234-292 |
| atchannel 超时（0=无限） | atchannel.c:672-732 |
| at_handshake（250ms×8） | atchannel.c:891-922 |
| at_send_command_singleline 校验 | atchannel.c:785-805 |
| at_tok 分词 | at_tok.c:28-188 |
| rild 属性/dlopen/argv | rild.c:39-43, 129-215 |
| 服务名常量 | ril_internal.h:22-26；ril.cpp:106-108；rild.c:151-154 |
| registerAsService | ril_service.cpp:8415-8453 |
| hwservicemanager add/addImpl | ServiceManager.cpp:311-430 |
| RILJ HIDL 服务名与降级链 | RIL.java:268, 587-668 |
| IccFileHandler FCP 解析 | IccFileHandler.java:487-515, 722-725 |
| IccIoResult.success() | IccIoResult.java:215-217 |
| SIMRecords EF_AD / operator | SIMRecords.java:842-876, 607-625 |
| IccUtils.bcdToString | IccUtils.java:60-92 |
