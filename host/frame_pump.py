#!/usr/bin/env python3
"""Repeat the last raw RGB frame at a fixed rate.

screenrecord only emits frames when the display changes; browsers and
encoders need a continuous cadence.  Usage: frame_pump.py WIDTH HEIGHT [FPS]
"""
import os
import sys
import threading
import time


def main():
    if len(sys.argv) < 3:
        raise SystemExit("usage: frame_pump.py WIDTH HEIGHT [FPS] [SEED.rgb]")
    width = int(sys.argv[1])
    height = int(sys.argv[2])
    fps = float(sys.argv[3]) if len(sys.argv) > 3 else 30.0
    seed_path = sys.argv[4] if len(sys.argv) > 4 else ""
    frame_size = width * height * 3
    src = sys.stdin.buffer
    dst = sys.stdout.buffer
    seed = None
    if seed_path:
        try:
            with open(seed_path, "rb") as fh:
                data = fh.read(frame_size + 1)
            if len(data) == frame_size:
                seed = data
        except OSError:
            seed = None
    latest = [seed]
    stopped = threading.Event()

    def reader():
        buf = bytearray()
        while not stopped.is_set():
            try:
                data = os.read(src.fileno(), frame_size * 2)
            except InterruptedError:
                continue
            except Exception:
                break
            if not data:
                # screenrecord exits every ~180s; the supervisor loop restarts
                # it on the same pipe.  Do not treat that gap as EOF, or the
                # reader dies and the viewer freezes on the last frame forever.
                buf.clear()
                time.sleep(0.02)
                continue
            buf.extend(data)
            while len(buf) >= frame_size:
                latest[0] = bytes(buf[:frame_size])
                del buf[:frame_size]
        # Keep pumping the last/seed frame even if screenrecord ends: the
        # WebRTC viewer should freeze, not lose the stream.
        
    threading.Thread(target=reader, daemon=True).start()
    interval = 1.0 / max(1.0, fps)
    next_at = time.monotonic()
    while not stopped.is_set():
        now = time.monotonic()
        if now < next_at:
            time.sleep(min(next_at - now, 0.004))
            continue
        next_at = max(next_at + interval, now)
        frame = latest[0]
        if frame is None:
            if now - next_at > 2.0:
                time.sleep(0.02)
            continue
        try:
            dst.write(frame)
            dst.flush()
        except (BrokenPipeError, OSError):
            break
    stopped.set()


if __name__ == "__main__":
    main()
