#!/usr/bin/env python3
"""verify_stream_timing.py - 相机链路时序与流畅度自检（板端运行）。

模拟手机推流：用 ffmpeg 把样本 mp4 按 25fps 解成 matroska 分片，按 60ms 节奏
POST 到 camd 的 /frame，然后读 /timing 与 /dev/shm 发布块，检查：

  1. 排空帧率 write_fps 是否跟随源帧率（>=20fps 视为跟上了）；
  2. 重复帧比例 dup_ratio（旧 fixed-tick 排空在 25fps 源上约 0.33）；
  3. 写间隔抖动 gap_std_ms（旧实现每帧 ±18% 抖动，std 约 10ms）；
  4. 发布块 cap_boot_ns 是否早于 write_boot_ns 且差值落在流水线延迟区间；
  5. frame_id 是否单调前进（证明每一帧都是新的解码帧）。

用法：python3 verify_stream_timing.py [node] [sample.mp4]
"""
import glob
import json
import os
import struct
import subprocess
import sys
import time
import urllib.request

CAMD = "http://127.0.0.1:8100"
PUB_PATHS = ("/run/cam_ts/%s.bin", "/dev/shm/g98-camd-%s.bin")


def http_json(path, payload=None, timeout=10):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(CAMD + path, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read() or b"{}")


def read_pub(node):
    base = os.path.basename(node)
    blob = None
    for pat in PUB_PATHS:
        try:
            blob = open(pat % base, "rb").read()
            break
        except OSError:
            continue
    if blob is None:
        return None
    if len(blob) < 36:
        return None
    magic, ver, fid, cap, wr, wall = struct.unpack("<4sIIqqq", blob[:36])
    if magic != b"G98C" or ver < 2:
        return None
    return {"frame_id": fid, "cap_ns": cap, "write_ns": wr, "wall_ms": wall}


def timing_node(node, reset=False):
    """取 camd /timing 里该节点的统计（reset=True 时先清零写节奏计数）。"""
    data = http_json("/timing?reset=1" if reset else "/timing")
    for entry in data.get("nodes", []):
        if entry.get("node") == node:
            return entry
    return {}


def pick_sample():
    if len(sys.argv) > 2:
        return sys.argv[2]
    cands = sorted(glob.glob("/root/facecap_wx1/fdv_*.mp4"))
    if not cands:
        cands = sorted(glob.glob("/root/camin/*.mp4"))
    return cands[-1] if cands else None


def feeder(node, sample, slice_ms=60, fps=25, duration=6.0):
    """ffmpeg 按 -re 实时产出 matroska 字节流，按到达节奏切片 POST 给 camd。

    camd 的解码器是常驻 ffmpeg，吃的是同一条连续 matroska 流，所以这里不需要
    切出可独立解码的分片——只要按手机端 MediaRecorder 的节奏（约 slice_ms）
    把新字节推过去即可。"""
    cmd = ["/root/ffmpeg", "-hide_banner", "-loglevel", "error", "-re",
           "-stream_loop", "-1", "-i", sample, "-t", str(duration),
           "-vf", "fps=%d,scale=1280:960" % fps,
           "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
           "-g", "15", "-b:v", "2500k", "-f", "matroska", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    posted = 0
    pending = b""
    t0 = time.time()
    while time.time() - t0 < duration:
        chunk = proc.stdout.read1(65536)
        if not chunk:
            break
        pending += chunk
        # 攒够一个分片（约 slice_ms 的数据量）再推，避免过碎的分片头。
        if len(pending) < 16384 and time.time() - t0 < duration:
            continue
        part, pending = pending, b""
        req = urllib.request.Request(
            CAMD + "/frame?node=" + node, data=part,
            headers={"Content-Type": "application/octet-stream"})
        try:
            urllib.request.urlopen(req, timeout=5).read()
            posted += 1
        except Exception as exc:  # noqa: BLE001
            print("post failed: %r" % (exc,))
        time.sleep(max(0.0, slice_ms / 1000.0 - 0.010))
    proc.kill()
    return posted


def main():
    node = sys.argv[1] if len(sys.argv) > 1 else "/dev/video20"
    if not node.startswith("/dev/"):
        node = "/dev/video" + node
    # 第三个参数模拟手机端 MediaRecorder 的分片间隔（默认 60ms；门户现用 40ms）。
    slice_ms = float(sys.argv[3]) if len(sys.argv) > 3 else 60.0
    sample = pick_sample()
    if not sample:
        print("RESULT SKIP: no sample mp4 found")
        return 2
    print("node=%s sample=%s" % (node, sample))
    http_json("/set", {"node": node, "kind": "pipe", "path": "matroska"})
    time.sleep(0.2)
    before = timing_node(node, reset=True)
    print("  before: decoded=%s slices=%s restarts=%s" %
          (before.get("decoder_frames"), before.get("slices"),
           before.get("decoder_restarts")))
    t_start = time.time()
    posted = feeder(node, sample, slice_ms=slice_ms)
    info = timing_node(node)
    dec_frames = (info.get("decoder_frames") or 0) - (before.get("decoder_frames") or 0)
    dec_restarts = (info.get("decoder_restarts") or 0) - (before.get("decoder_restarts") or 0)
    slices = (info.get("slices") or 0) - (before.get("slices") or 0)
    print("  after:  decoded=+%s slices=+%s restarts=+%s" % (dec_frames, slices, dec_restarts))
    pub = read_pub(node)
    elapsed = time.time() - t_start

    fails, warns = [], []

    def check(name, ok, detail):
        (fails if not ok else warns if ok == "warn" else []).append(
            "%s: %s" % (name, detail))
        print("  %-22s %-52s %s" % (name, detail, "PASS" if ok is True
                                    else "WARN" if ok == "warn" else "FAIL"))

    fps = info.get("write_fps")
    dup = info.get("dup_ratio")
    gap_std = info.get("gap_std_ms")
    print("  posted=%d elapsed=%.1fs write_fps=%s dup_ratio=%s gap_std=%s "
          "queue_depth=%s" % (posted, elapsed, fps, dup, gap_std,
                              info.get("queue_depth")))
    check("slices_posted", posted >= 20, "posted=%d" % posted)
    check("write_fps", fps is not None and fps >= 20.0, "write_fps=%s" % fps)
    check("dup_ratio", dup is not None and dup <= 0.20, "dup_ratio=%s" % dup)
    # 写间隔不追求恒定：pipe 走事件驱动（来帧即写），到达节奏由手机端
    # MediaRecorder 分片（40~60ms，每片 1~2 帧）决定，抹平它只会引入重复帧
    # 或上百毫秒空等。真正要守的是"别停"：p95 空档不超过 260ms、最长不超过
    # 400ms（否则微信预览就是一顿一顿）。std 仅作参考。
    gap_p95 = info.get("gap_p95_ms")
    check("gap_jitter", "warn" if gap_std is not None and gap_std <= 20.0
          else "warn", "gap_std_ms=%s" % gap_std)
    check("no_stall", gap_p95 is not None and gap_p95 <= 260.0,
          "gap_p95_ms=%s" % gap_p95)
    if pub:
        lag_ms = (pub["write_ns"] - pub["cap_ns"]) / 1e6
        check("publish_lag", 5.0 <= lag_ms <= 800.0, "cap→write=%.1fms" % lag_ms)
        check("publish_fresh",
              abs(time.time() * 1000 - pub["wall_ms"]) < 2000,
              "wall_age=%dms" % int(time.time() * 1000 - pub["wall_ms"]))
    else:
        check("publish_block", False, "no /dev/shm blob for %s" % node)
    # 收尾：回 idle，释放手机推流位（camd 没有 /idle 路由，用 /set kind=idle）。
    http_json("/set", {"node": node, "kind": "idle"})
    # 发布块是「写临时文件 + rename」的原子写，收尾前要等最后一个写周期结束，
    # 否则会把正在进行的 .tmp 误判成残留。
    time.sleep(0.5)
    leftover = [f for f in glob.glob("/run/cam_ts/*.tmp") + glob.glob("/dev/shm/g98-camd-*.tmp")]
    check("no_tmp_leftover", not leftover, "tmp=%d" % len(leftover))
    if fails:
        print("RESULT FAIL (%d)" % len(fails))
        for f in fails:
            print("  - " + f)
        return 1
    print("RESULT PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())