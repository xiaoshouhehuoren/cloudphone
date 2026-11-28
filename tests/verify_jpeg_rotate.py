#!/usr/bin/env python3
"""Regression: the browser JPEG (webcam) source must be rotated into the
landscape v4l2 buffer.

The HAL advertises sensor.orientation=90, so the YU12 buffer has to hold a
landscape frame that the camera app turns upright.  A phone held upright gives
a portrait <video>; camd therefore has to rotate it (G98 rotate=270) just like
the RTSP path.  Before this test the jpeg filter ignored rotate, and the cloud
phone preview showed the face lying on its side.

Checks:
  * rotate 270 turns the TOP strip of a portrait test card into the LEFT strip;
  * jpeg_one_cmd honours ystretch=1.0 (no 1.7778 pre-stretch for browser JPEG);
  * output is exactly one YU12 frame (1280*960*3/2 bytes).
"""
import importlib.util
import os
import subprocess
import sys

CAM = "/root/g98-camd.py"
FFMPEG = "/root/ffmpeg"
TMP = "/tmp/g98-jpegrot"
W, H = 1280, 960
Y = W * H


def load_camd():
    spec = importlib.util.spec_from_file_location("camdmod", CAM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sh(args):
    return subprocess.run(args, capture_output=True)


def sample(buf, x0, x1, y0, y1):
    n = 0
    acc = [0, 0, 0]
    cw, ch = W // 2, H // 2
    for y in range(y0, y1, 8):
        for x in range(x0, x1, 8):
            i = y * W + x
            j = (y // 2) * cw + (x // 2)
            acc[0] += buf[i]
            acc[1] += buf[Y + j]
            acc[2] += buf[Y + Y // 4 + j]
            n += 1
    return tuple(v // max(1, n) for v in acc)


def main():
    ok = True
    os.makedirs(TMP, exist_ok=True)
    card = os.path.join(TMP, "portrait.jpg")
    r = sh([FFMPEG, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=green:s=480x120",
            "-f", "lavfi", "-i", "color=c=gray:s=480x520",
            "-filter_complex", "[0:v][1:v]vstack", "-frames:v", "1", card])
    if r.returncode != 0:
        print("[FAIL] cannot create test card:", r.stderr.decode()[:200])
        return 1

    camd = load_camd()
    base = sh(camd.jpeg_one_cmd(card, False, 0, 1.0)).stdout
    rot = sh(camd.jpeg_one_cmd(card, False, 270, 1.0)).stdout

    if len(base) != Y * 3 // 2 or len(rot) != Y * 3 // 2:
        print("[FAIL] frame size base=%d rot=%d want %d" %
              (len(base), len(rot), Y * 3 // 2))
        return 1

    top = sample(base, 560, 720, 40, 160)
    left = sample(rot, 40, 200, 400, 560)
    right = sample(rot, 1080, 1240, 400, 560)
    print("base top=%s  rot left=%s right=%s" % (top, left, right))

    diff = max(abs(a - b) for a, b in zip(top, left))
    if diff > 14:
        print("[FAIL] top strip did not move to the left after rotate=270 (d=%d)" % diff)
        ok = False
    if max(abs(a - b) for a, b in zip(left, right)) < 20:
        print("[FAIL] left and right strips are identical; rotation did nothing")
        ok = False

    print("RESULT", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
