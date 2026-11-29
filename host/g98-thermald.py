#!/usr/bin/env python3
"""G98 RK3588 host dynamic thermal governor & runaway-process watchdog.

Why this exists:
  - Armbian 6.18.48-ophub on BDY G98 exposes no fan cooling_device and only a
    115C critical trip on package-thermal; under sustained load, A76 big cores
    sit at 2.4 GHz (high Vcore) and push SoC temps past 73C+ quickly.
  - This daemon polls /sys/class/thermal/thermal_zone*/temp every 5s and steps
    cpufreq scaling_max_freq across 4 hysteresis tiers so the board stays cool
    without killing Android containers.
  - Every 30s it also reaps orphaned non-TTY debug 'docker exec ... logcat'
    pipelines that have been running > 600s (a real cause of 200%+ CPU leaks).

State is published atomically to /run/g98-thermald.json for g98_health_check.py
and cloudphone_api.py.
"""
import glob
import json
import os
import signal
import subprocess
import sys
import time

POLL_SEC = float(os.environ.get("G98_THERMAL_POLL_SEC", "5"))
WATCHDOG_SEC = float(os.environ.get("G98_WATCHDOG_SEC", "30"))
ORPHAN_MAX_AGE_SEC = int(os.environ.get("G98_ORPHAN_LOGCAT_AGE", "600"))
STATE_PATH = os.environ.get("G98_THERMAL_STATE", "/run/g98-thermald.json")
LOG_PATH = os.environ.get("G98_THERMAL_LOG", "/var/log/g98-thermald.log")

# Tiered RK3588 frequency caps (kHz) with hysteresis.
# policy0 = 4x Cortex-A55 (avail: 1008..1800 MHz)
# policy4/6 = 2+2x Cortex-A76 (avail: 1200..2400 MHz; 2016 MHz is the power/perf sweet spot)
TIERS = [
    # level, name, up_c, down_c, little_khz, big_khz
    (0, "normal",   0.0,  0.0, 1800000, 2016000),
    (1, "warm",    64.0, 58.0, 1608000, 1800000),
    (2, "hot",     70.0, 64.0, 1416000, 1416000),
    (3, "critical", 76.0, 70.0, 1200000, 1200000),
]

POLICIES = {
    "policy0": "little",
    "policy4": "big",
    "policy6": "big",
}

_STOP = False


def _on_sig(signum, _frame):
    global _STOP
    _STOP = True


def _log(msg):
    line = "%s [g98-thermald] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass
    try:
        sys.stdout.write(line)
        sys.stdout.flush()
    except OSError:
        pass


def read_temps():
    temps = {}
    for zp in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
        try:
            with open(os.path.join(zp, "type"), "r", encoding="utf-8") as fh:
                ztype = fh.read().strip()
            with open(os.path.join(zp, "temp"), "r", encoding="utf-8") as fh:
                val = int(fh.read().strip()) / 1000.0
            temps[ztype] = round(val, 2)
        except (OSError, ValueError):
            continue
    return temps


def read_avail_freqs(policy):
    p = "/sys/devices/system/cpu/cpufreq/%s/scaling_available_frequencies" % policy
    try:
        with open(p, "r", encoding="utf-8") as fh:
            return sorted(int(x) for x in fh.read().split() if x.isdigit())
    except OSError:
        return []


def pick_freq(avail, target):
    if not avail:
        return target
    le = [f for f in avail if f <= target]
    return le[-1] if le else avail[0]


def apply_tier(level):
    _, name, _, _, little_khz, big_khz = TIERS[level]
    applied = {}
    for pol, kind in POLICIES.items():
        base = "/sys/devices/system/cpu/cpufreq/%s" % pol
        max_p = os.path.join(base, "scaling_max_freq")
        if not os.path.exists(max_p):
            continue
        avail = read_avail_freqs(pol)
        want = pick_freq(avail, little_khz if kind == "little" else big_khz)
        try:
            with open(max_p, "r", encoding="utf-8") as fh:
                cur = int(fh.read().strip())
        except (OSError, ValueError):
            cur = -1
        if cur != want:
            try:
                with open(max_p, "w", encoding="utf-8") as fh:
                    fh.write(str(want))
            except OSError as exc:
                _log("failed to write %s=%s: %s" % (max_p, want, exc))
        applied[pol] = want
    return name, applied


def next_tier(cur_level, max_temp):
    # Step up immediately when crossing upper thresholds
    target = cur_level
    for lv, _, up_c, _, _, _ in TIERS:
        if lv > target and max_temp >= up_c:
            target = lv
    if target > cur_level:
        return target
    # Step down one level at a time only after dropping below down_c
    while target > 0 and max_temp <= TIERS[target][3]:
        target -= 1
    return target


def reap_orphan_logcats():
    """Terminate orphaned non-TTY 'docker exec ... logcat' processes older than ORPHAN_MAX_AGE_SEC."""
    reaped = []
    try:
        out = subprocess.check_output(
            ["ps", "-eo", "pid=,ppid=,tty=,etimes=,pcpu=,args="],
            text=True, timeout=6
        )
    except Exception:
        return reaped
    for line in out.splitlines():
        parts = line.strip().split(None, 5)
        if len(parts) < 6:
            continue
        pid_s, ppid_s, tty, etimes_s, pcpu_s, args = parts
        if tty != "?":
            continue
        try:
            pid = int(pid_s)
            etimes = int(etimes_s)
            pcpu = float(pcpu_s)
        except ValueError:
            continue
        if etimes < ORPHAN_MAX_AGE_SEC:
            continue
        # Target orphaned 'docker exec wxN logcat' pipelines as well as orphaned container-side
        # 'logcat -b all' readers left behind after a disconnected docker exec session.
        is_orphan_docker_logcat = ("docker exec " in args and "logcat" in args)
        is_orphan_bare_logcat = (args.startswith("logcat ") or args.startswith("/system/bin/logcat ")) and ("-d" not in args.split())
        if (is_orphan_docker_logcat or is_orphan_bare_logcat) and ("facecap" not in args) and ("g98-soak" not in args):
            try:
                os.kill(pid, signal.SIGTERM)
                reaped.append({"pid": pid, "etimes": etimes, "pcpu": pcpu, "args": args[:120]})
                _log("reaped orphan logcat pid=%d age=%ds cpu=%.1f%% cmd=%s" % (pid, etimes, pcpu, args[:120]))
            except OSError:
                pass
    return reaped


def write_state(temps, max_temp, level, tier_name, applied, reaped_total):
    payload = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "temp_max_c": round(max_temp, 2),
        "temps_c": temps,
        "level": level,
        "tier": tier_name,
        "caps_khz": applied,
        "reaped_orphans_total": reaped_total,
    }
    tmp = STATE_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, STATE_PATH)
    except OSError:
        pass


def main():
    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)
    level = 0
    tier_name, applied = apply_tier(level)
    _log("started poll=%.1fs initial_tier=%s caps=%s" % (POLL_SEC, tier_name, applied))
    last_wd = 0.0
    reaped_total = 0

    while not _STOP:
        temps = read_temps()
        max_temp = max(temps.values()) if temps else 0.0
        new_level = next_tier(level, max_temp)
        if new_level != level:
            old_name = TIERS[level][1]
            level = new_level
            tier_name, applied = apply_tier(level)
            _log("temp=%.1fC tier %s -> %s caps=%s" % (max_temp, old_name, tier_name, applied))
        else:
            # Ensure caps stay enforced if anything reset scaling_max_freq
            tier_name, applied = apply_tier(level)

        now = time.monotonic()
        if now - last_wd >= WATCHDOG_SEC:
            last_wd = now
            reaped = reap_orphan_logcats()
            reaped_total += len(reaped)

        write_state(temps, max_temp, level, tier_name, applied, reaped_total)
        time.sleep(POLL_SEC)

    _log("stopping")


if __name__ == "__main__":
    main()
