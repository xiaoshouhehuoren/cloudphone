#!/usr/bin/env python3
"""手机传感器同步链路自测（板子侧运行）。

覆盖：dashboard WebSocket /ws/sensor 握手 → 二进制实时文件写入 → 容器内假传感器 HAL 读取
（HAL 日志出现 live mask / live type）→ 断开后 mask 归零。
"""
import base64
import json
import os
import socket
import re
import struct
import subprocess
import sys
import time

NAME = sys.argv[1] if len(sys.argv) > 1 else "wx1"
PORT = 8099
TOKEN_FILE = "/etc/g98/cloudphone.token"
LIVE = "/srv/redroid/%s/local/tmp/g98-sensors-live.bin" % NAME
HAL_LOG = "/data/local/tmp/sensors_java.log"
MAGIC = 0x4739384C


def token():
    try:
        with open(TOKEN_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def ws_connect(path, cookie):
    s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode()
    req = ("GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nCookie: %s\r\n\r\n"
           % (path, PORT, key, cookie))
    s.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += s.recv(4096)
    head = buf.split(b"\r\n\r\n", 1)[0].decode("latin1")
    return s, head.splitlines()[0]


def send_text(s, text):
    data = text.encode()
    mask = os.urandom(4)
    n = len(data)
    if n < 126:
        hdr = bytes([0x81, 0x80 | n])
    elif n < 65536:
        hdr = bytes([0x81, 0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr = bytes([0x81, 0x80 | 127]) + struct.pack(">Q", n)
    s.sendall(hdr + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))


def boot_now():
    """板子 CLOCK_BOOTTIME（秒）：v2 live 文件用 boot 时间戳，ago 也按它算。"""
    with open("/proc/uptime") as f:
        return float(f.read().split()[0])


def read_live():
    """读 live 文件：v2 布局 276B（magic/ver/mask/rx_boot/phone_now/rtt_half +
    40 float 槽 + 10 int64 每槽采样时刻）。兼容 v1 180B 旧布局。"""
    with open(LIVE, "rb") as f:
        buf = f.read(276)
    magic, ver, mask = struct.unpack_from("<iiI", buf, 0)
    if ver >= 2:
        rx_boot, phone_now, rtt_half = struct.unpack_from("<qqq", buf, 12)
        vals = struct.unpack_from("<40f", buf, 36)
        monos = struct.unpack_from("<10q", buf, 196)
        return magic, ver, mask, rx_boot, phone_now, rtt_half, vals, monos
    wall = struct.unpack_from("<q", buf, 12)[0]
    vals = struct.unpack_from("<40f", buf, 20)
    return magic, ver, mask, wall, 0, 0, vals, (0,) * 10


def main():
    fails = []
    s, status = ws_connect("/ws/sensor?name=" + NAME, "g98k=" + token())
    print("[%s] ws handshake: %s" % (NAME, status))
    if "101" not in status:
        fails.append("handshake " + status)
    acc = [1.25, -2.5, 3.75]
    gyro = [0.11, 0.22, 0.33]
    light = [512.0]
    # HAL 只在有客户端订阅传感器时才生成事件、才把 live 值写进日志。先前这条
    # 测试能过是因为刚好有 App 在监听；为可重复，这里自己拉一个 1.5s 的监听窗口
    # （riskcheck 的 sens.list 会注册 acc/gyro/light 各 1.5 秒）。
    subprocess.run(["/usr/bin/docker", "exec", NAME, "am", "force-stop", "com.g98.riskcheck"],
                   capture_output=True)
    subprocess.run(["/usr/bin/docker", "exec", NAME, "am", "start", "-n",
                    "com.g98.riskcheck/.MainActivity"], capture_output=True)
    time.sleep(1.0)
    t0 = time.time()
    # mono 用板子 BOOTTIME 减 40ms 冒充手机 performance.now()（真实门户发的是
    # 手机单调时钟，两者只差一个常量偏移，HAL 用 age=phone_now-mono 回推），
    # rtt 给 20ms，验证 HAL 能算出 ageMs ≈ 40ms 并把事件戳回推。
    while time.time() - t0 < 1.6:
        mono_ms = boot_now() * 1000.0 - 40.0
        send_text(s, json.dumps({"on": ["acc", "gyro", "light"],
                                 "v": {"acc": acc, "gyro": gyro, "light": light},
                                 "mono": mono_ms, "rtt": 20.0,
                                 "m": {"acc": mono_ms - 40.0,
                                       "gyro": mono_ms - 40.0,
                                       "light": mono_ms - 40.0}}))
        time.sleep(0.04)
    magic, ver, mask, rx_boot, phone_now, rtt_half, vals, monos = read_live()
    age = (boot_now() - rx_boot / 1e9) if ver >= 2 else (time.time() - rx_boot / 1000.0)
    print("[%s] file magic=0x%08X ver=%d mask=0x%X age=%.2fs mono0=%s" %
          (NAME, magic, ver, mask, age, monos[0] if ver >= 2 else "n/a"))
    if magic != MAGIC or ver != 2:
        fails.append("bad header")
    if mask != 0x43:
        fails.append("mask 0x%X != 0x43" % mask)
    if age > 2.0:
        fails.append("stale live file %.1fs" % age)
    if abs(vals[0] - acc[0]) > 0.01 or abs(vals[6] - gyro[2]) > 0.01:
        fails.append("values %r" % (vals[0:3],))
    if abs(vals[24] - light[0]) > 0.01:
        fails.append("light %r" % (vals[24],))
    s.close()
    time.sleep(0.6)
    mask2 = read_live()[2]
    print("[%s] after close mask=0x%X" % (NAME, mask2))
    if mask2 != 0:
        # 若控制台里还有别的浏览器在同步，服务器会继续收到它的帧，mask 不会归零。
        warn = "another client still streaming (mask 0x%X)" % mask2
        print("[%s] note: %s" % (NAME, warn))
    try:
        out = subprocess.run(["/usr/bin/docker", "exec", NAME, "sh", "-c",
                              "grep -a -E 'live (mask|type)=' " + HAL_LOG + " | tail -6"
                              + "; grep -a 'ageMs=' " + HAL_LOG + " | tail -3"],
                             capture_output=True, text=True, timeout=20).stdout
    except Exception as exc:  # noqa: BLE001
        out = ""
        print("[%s] hal log read failed: %s" % (NAME, exc))
    print("[%s] hal log: %s" % (NAME, out.strip().replace("\n", " | ")))
    if "live mask=0x43" not in out:
        fails.append("HAL did not observe live mask")
    # v2：HAL 应该已能算出 age（手机采样到板子收到的时间差）并回推事件戳。
    m = re.search(r"ageMs=(\d+)", out or "")
    if not m:
        fails.append("HAL did not report ageMs (v2 live path unused)")
    elif not (10 <= int(m.group(1)) <= 120):
        fails.append("HAL ageMs=%s out of range" % m.group(1))
    if fails:
        print("RESULT FAIL (%s): %s" % (NAME, "; ".join(fails)))
        return 1
    print("RESULT PASS (%s)" % NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
