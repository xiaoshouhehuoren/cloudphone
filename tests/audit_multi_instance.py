#!/usr/bin/env python3
"""Audit that every running wx* container has an independent simulated identity.

Checks per-instance fields that must be unique, fields that must match the
declared device profile, camera node mapping and camera enumeration.
"""
import json
import os
import re
import subprocess
import sys

DOCKER = "/usr/bin/docker"


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout


def containers():
    out = sh("%s ps --format '{{.Names}}'" % DOCKER)
    return sorted([n for n in out.split() if re.fullmatch(r"wx[0-9]+", n)], key=lambda x: int(x[2:]))


def prop(name, key):
    return sh("%s exec %s getprop %s" % (DOCKER, name, key)).strip()


def setting(name, namespace, key):
    return sh("%s exec %s settings get %s %s" % (DOCKER, name, namespace, key)).strip()


def read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def one(name):
    seed_path = "/srv/redroid/%s/local/tmp/g98-sensors-seed.txt" % name
    try:
        sensor_seed = open(seed_path, "r", encoding="utf-8").read().strip()
    except Exception:
        sensor_seed = ""
    batt = read_json("/var/lib/g98/battery-sim/%s.json" % name)
    gnss = sh("%s exec %s cat /data/local/tmp/g98_gnss.txt" % (DOCKER, name)).strip()
    cam_nodes = prop(name, "vendor.camera.mtk_cam.nodes")
    cam_dump = sh("%s exec %s dumpsys media.camera 2>/dev/null" % (DOCKER, name))
    m = re.search(r"Number of camera devices:\s*(\d+)", cam_dump)
    cameras = int(m.group(1)) if m else -1
    thermal = sh("%s exec %s dumpsys thermalservice 2>/dev/null | grep -m1 'Temperature{' | tr -d '\\r'" % (DOCKER, name)).strip()
    return {
        "name": name,
        "model": prop(name, "ro.product.model"),
        "device": prop(name, "ro.product.device"),
        "fingerprint": prop(name, "ro.build.fingerprint"),
        "serial": prop(name, "ro.serialno"),
        "android_id": setting(name, "secure", "android_id"),
        "boot_id": sh("%s exec %s cat /proc/sys/kernel/random/boot_id" % (DOCKER, name)).strip(),
        "mac": sh("%s exec %s cat /sys/class/net/eth0/address" % (DOCKER, name)).strip(),
        "hostname": prop(name, "net.hostname"),
        "device_name": setting(name, "global", "device_name"),
        "bluetooth_name": setting(name, "secure", "bluetooth_name"),
        "sensor_seed": sensor_seed,
        "battery_seed": batt.get("seed", ""),
        "battery_phase": batt.get("phase", ""),
        "gnss": gnss,
        "camera_nodes": cam_nodes,
        "cameras": cameras,
        "thermal": thermal,
    }


def main():
    names = containers()
    if not names:
        print("no running wx* containers")
        return 1
    rows = [one(n) for n in names]
    bad = []
    # fields that must differ between every instance
    for key in ("serial", "android_id", "boot_id", "mac", "hostname", "sensor_seed", "battery_seed", "gnss"):
        vals = [str(r[key]) for r in rows]
        if any(v in ("", "None", "null", "0") for v in vals):
            bad.append("%s empty: %s" % (key, vals))
        if len(set(vals)) != len(vals):
            bad.append("%s duplicated: %s" % (key, vals))
    for r in rows:
        n = int(r["name"][2:])
        want_nodes = "/dev/video%d,/dev/video%d" % (20 + 2 * (n - 1), 21 + 2 * (n - 1))
        if r["camera_nodes"] != want_nodes:
            bad.append("%s camera_nodes=%r want %r" % (r["name"], r["camera_nodes"], want_nodes))
        if r["cameras"] != 2:
            bad.append("%s cameras=%s want 2" % (r["name"], r["cameras"]))
        if re.fullmatch(r"WX[0-9]+", r["device_name"] or ""):
            bad.append("%s device_name leaks %r" % (r["name"], r["device_name"]))
        want_model = os.environ.get("G98_EXPECT_MODEL", "22041211AC")
        want_device = os.environ.get("G98_EXPECT_DEVICE", "rubens")
        if r["model"] != want_model or r["device"] != want_device:
            bad.append("%s profile %s/%s want %s/%s" % (r["name"], r["model"], r["device"], want_model, want_device))
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    if bad:
        print("RESULT FAIL")
        for b in bad:
            print(" - " + b)
        return 1
    print("RESULT PASS (%d instances, all per-instance fields unique, camera mapping correct)" % len(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
