#!/usr/bin/env python3
# capd.py NAME W H FPS [SEED] -- capture supervisor for the WebRTC pipeline.
#
# Why this exists: console3.py used
#   while true; do docker exec NAME screenrecord --output-format=raw-frames --size WxH -; sleep 0.1; done | frame_pump.py
# Problems:
#  1) screenrecord self-terminates at kMaxRecordingSeconds=180s. If the child dies
#     mid-frame the pipe delivers a TRUNCATED frame to frame_pump, whose
#     accumulate-and-slice buffer stays misaligned by the residue bytes forever.
#     Every frame after the first restart is shifted -> garbled video that never
#     recovers. That is the periodic stutter the user sees.
#  2) the shell restart adds sleep 0.1 plus docker-exec + screenrecord warm-up,
#     i.e. a visible freeze every ~3 minutes.
#  3) A child whose reader disappears (host-side pipe closed, container paused)
#     blocks forever in write() and pins the board at load 380 -- exactly what
#     happened on 12-08. So the child is killed if it stops producing.
# This supervisor owns the child directly: it only ever consumes whole frames,
# throws away partial tails, respawns immediately, and repeats the last good
# frame at FPS so the downstream ffmpeg input rate stays constant.
import os
import shlex
import signal
import subprocess
import sys
import threading
import time

NAME = sys.argv[1]
W = int(sys.argv[2])
H = int(sys.argv[3])
FPS = max(1, int(sys.argv[4]))
SEED = sys.argv[5] if len(sys.argv) > 5 else None
FS = W * H * 3

# screenrecord 自带 180s 上限，到点自己退出由 reader 拉起；静态画面期间不出帧是正常的。
# 超过 200s 仍活着且无帧才判 wedge，避免静态画面下每 20s 杀一次导致容器内 screenrecord 堆积。
STALL_KILL = float(os.environ.get("CAPD_STALL_KILL", "200"))
STALL_LIMIT = int(os.environ.get("CAPD_STALL_LIMIT", "5"))

stop = threading.Event()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def on_sig(_s, _f):
    stop.set()


signal.signal(signal.SIGTERM, on_sig)
signal.signal(signal.SIGINT, on_sig)

# CAPD_CMD lets the restart/stall path be exercised off-board; on the board this
# is always the docker exec screenrecord line.
if os.environ.get("CAPD_CMD"):
    cmd = shlex.split(os.environ["CAPD_CMD"])
    CLEAN_CMD = shlex.split(os.environ["CAPD_CLEAN_CMD"]) if os.environ.get("CAPD_CLEAN_CMD") else None
else:
    cmd = ["docker", "exec", NAME, "screenrecord", "--output-format=raw-frames",
           "--size", "%dx%d" % (W, H), "-"]
    # 杀掉 docker exec 客户端不会带走容器里的 screenrecord，必须在容器内显式清理。
    CLEAN_CMD = ["docker", "exec", NAME, "pkill", "-9", "-f",
                 "screenrecord --output-format=raw-frames --size %dx%d" % (W, H)]


clean_lock = threading.Lock()
last_clean = [0.0]


def clean_container_child(force=False):
    if not CLEAN_CMD:
        return
    now = time.time()
    with clean_lock:
        if not force and now - last_clean[0] < 1.0:
            return
        last_clean[0] = now
    try:
        subprocess.run(CLEAN_CMD, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=3)
    except Exception:
        pass

latest = [None]
last_frame_at = [time.time()]
proc_ref = [None]
written = [0]
restarts = [0]
dropped = [0]
stalls = [0]
stall_streak = [0]
stall_killed = [False]


def reader():
    while not stop.is_set():
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 bufsize=0)
        except Exception as exc:
            log("capd: spawn failed: %s" % exc)
            time.sleep(0.5)
            continue
        proc_ref[0] = p
        last_frame_at[0] = time.time()
        stall_killed[0] = False
        got = [0]
        was_stall = False
        try:
            buf = bytearray()
            while not stop.is_set():
                # bufsize=0 gives a raw FileIO: read() may return a SHORT read, so
                # accumulate until we own exactly one whole frame.
                chunk = p.stdout.read(FS - len(buf))
                if not chunk:
                    if buf:
                        dropped[0] += 1  # truncated tail, never emit it
                    break
                buf += chunk
                if len(buf) < FS:
                    continue
                with lock:
                    latest[0] = bytes(buf)
                last_frame_at[0] = time.time()
                got[0] += 1
                del buf[:]
        finally:
            proc_ref[0] = None
            was_stall = stall_killed[0]
            stall_killed[0] = False
            try:
                p.kill()
            except Exception:
                pass
            try:
                p.wait(timeout=5)
            except Exception:
                pass
            if was_stall or stop.is_set():
                clean_container_child(force=was_stall)
            restarts[0] += 1
        if not stop.is_set():
            # A child that produced nothing is a broken spawn, not the 180s cap;
            # back off so a stuck container cannot turn into a spawn storm.
            if was_stall:
                stall_streak[0] += 1
                if stall_streak[0] >= STALL_LIMIT:
                    log("capd: %d consecutive silent kills, giving up" % stall_streak[0])
                    stop.set()
                    break
                backoff = min(30.0, 0.5 * (2 ** min(stall_streak[0] - 1, 6)))
            elif got[0]:
                stall_streak[0] = 0
                backoff = 0.05
            else:
                backoff = min(3.0, 0.2 * (2 ** min(restarts[0], 4)))
            log("capd: child exited frames=%d (restart %d), respawn in %.2fs"
                % (got[0], restarts[0], backoff))
            time.sleep(backoff)


def watchdog():
    """Kill a child that stopped producing frames; a wedged docker exec is what
    takes the whole board down, an idle screenrecord never is."""
    while not stop.is_set():
        time.sleep(1.0)
        p = proc_ref[0]
        if p is None or p.poll() is not None:
            continue
        idle = time.time() - last_frame_at[0]
        if idle > STALL_KILL:
            stalls[0] += 1
            stall_killed[0] = True
            log("capd: child silent for %.0fs, killing it" % idle)
            try:
                p.kill()
            except Exception:
                pass
            last_frame_at[0] = time.time()


def writer():
    fd = sys.stdout.buffer
    interval = 1.0 / float(FPS)
    next_at = time.monotonic()
    while not stop.is_set():
        frame = latest[0]
        if frame is None:
            time.sleep(0.005)
            continue
        try:
            fd.write(frame)
            fd.flush()
        except (BrokenPipeError, OSError):
            stop.set()
            break
        written[0] += 1
        next_at += interval
        delay = next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_at = time.monotonic()


if SEED and os.path.exists(SEED):
    try:
        data = open(SEED, "rb").read(FS)
        if len(data) == FS:
            latest[0] = data
    except Exception:
        pass

lock = threading.Lock()
th_r = threading.Thread(target=reader, daemon=True)
th_w = threading.Thread(target=writer, daemon=True)
th_d = threading.Thread(target=watchdog, daemon=True)
th_r.start()
th_w.start()
th_d.start()

t0 = time.time()
while not stop.is_set():
    time.sleep(5.0)
    log("capd: %s %dx%d fps=%d written=%d restarts=%d dropped=%d stalls=%d up=%.0fs"
        % (NAME, W, H, FPS, written[0], restarts[0], dropped[0], stalls[0],
           time.time() - t0))

stop.set()
try:
    p = proc_ref[0]
    if p is not None:
        p.kill()
except Exception:
    pass
clean_container_child(force=True)
try:
    sys.stdout.buffer.flush()
except Exception:
    pass
