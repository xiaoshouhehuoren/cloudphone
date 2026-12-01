#!/usr/bin/env python3
"""Verify the G98 dynamic battery simulator.

Run on the board (host side, root).  It checks that:
  - g98-battery-sim.service is active;
  - Android BatteryService and the container sysfs battery node agree;
  - the level moves over several seconds (unless the cycle is holding 100%);
  - status / AC powered are consistent.

Usage:
  python3 verify_battery_sim.py [container] [--wait 20]
"""

import re
import subprocess
import sys
import time

CONTAINER = "wx1"
WAIT = 20


def run(cmd, timeout=10):
    return subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def sh(cmd, timeout=10):
    return run(["sh", "-c", cmd], timeout=timeout)


def get_dumpsys():
    r = run(["docker", "exec", CONTAINER, "dumpsys", "battery"], timeout=15)
    if r.returncode != 0:
        raise RuntimeError("dumpsys battery failed: " + r.stderr.strip())
    text = r.stdout
    def grab(pattern, cast=str):
        m = re.search(pattern, text)
        return cast(m.group(1)) if m else None
    return {
        "level": grab(r"level:\s*(\d+)", int),
        "status": grab(r"status:\s*(\d+)", int),
        "ac": grab(r"AC powered:\s*(true|false)") == "true",
        "temp": grab(r"temperature:\s*(\d+)", int),
        "counter": grab(r"Charge counter:\s*(\d+)", int),
    }


def get_sysfs():
    r = run(["docker", "exec", CONTAINER, "sh", "-c",
             "for f in capacity status current_now voltage_now temp charge_counter; do "
             "printf '%s=' \"$f\"; cat /sys/class/power_supply/battery/$f; done"], timeout=15)
    if r.returncode != 0:
        raise RuntimeError("sysfs read failed: " + r.stderr.strip())
    out = {}
    for line in r.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def active():
    r = run(["systemctl", "is-active", "g98-battery-sim"], timeout=10)
    return r.stdout.strip()


def main():
    global CONTAINER, WAIT
    args = [a for a in sys.argv[1:]]
    if "--wait" in args:
        i = args.index("--wait")
        WAIT = int(args[i + 1])
        del args[i:i + 2]
    if args:
        CONTAINER = args[0]

    failures = []
    svc = active()
    print("service = %s" % svc)
    if svc != "active":
        failures.append("g98-battery-sim.service is not active: %s" % svc)

    d1 = get_dumpsys()
    s1 = get_sysfs()
    print("dumpsys: %s" % d1)
    print("sysfs:   %s" % s1)

    if d1["level"] is None:
        failures.append("cannot parse BatteryService level")
    else:
        try:
            sys_cap = int(s1.get("capacity", "-1"))
        except ValueError:
            sys_cap = -1
        if abs(sys_cap - d1["level"]) > 1:
            failures.append("level mismatch: dumpsys=%s sysfs=%s" % (d1["level"], sys_cap))

    if d1["status"] not in (2, 3, 5):
        failures.append("unexpected battery status %r" % d1["status"])
    if d1["status"] in (2, 5) and not d1["ac"]:
        failures.append("status charging/full but AC powered=false")
    if d1["status"] == 3 and d1["ac"]:
        failures.append("status discharging but AC powered=true")

    print("waiting %ss to observe movement..." % WAIT)
    time.sleep(WAIT)
    d2 = get_dumpsys()
    s2 = get_sysfs()
    print("dumpsys: %s" % d2)
    print("sysfs:   %s" % s2)

    full_hold = d2["level"] == 100 and d2["status"] == 5
    if not full_hold:
        if d2["level"] == d1["level"]:
            failures.append("battery level did not move in %ss (%s%%)" % (WAIT, d2["level"]))
        else:
            delta = d2["level"] - d1["level"]
            direction = "charging" if delta > 0 else "discharging"
            print("level moved %+d%% (%s)" % (delta, direction))
    else:
        print("at 100%% Full; holding, movement not required")

    try:
        sys_cap2 = int(s2.get("capacity", "-1"))
        if abs(sys_cap2 - d2["level"]) > 1:
            failures.append("level mismatch after wait: dumpsys=%s sysfs=%s" % (d2["level"], sys_cap2))
    except ValueError:
        failures.append("cannot parse sysfs capacity")

    if failures:
        print("RESULT FAIL")
        for f in failures:
            print(" - " + f)
        return 1
    print("RESULT PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
