#!/usr/bin/env python3
"""Verify the G98 multi-container dynamic battery simulator.

Checks every running wx* container (or the ones named on the command line):
  - g98-battery-sim.service is active;
  - each container has its own state file with a distinct random seed and
    distinct per-container parameters;
  - Android BatteryService and the container sysfs battery node agree;
  - the level moves over the wait window (unless it is at 100%% Full).

Usage:
  python3 verify_battery_sim.py                 # all running wx* containers
  python3 verify_battery_sim.py wx1 wx2 --wait 35
"""

import glob
import json
import os
import re
import subprocess
import sys
import time

WAIT = 35
STATE_DIR = os.environ.get("G98_BATTERY_STATE_DIR", "/var/lib/g98/battery-sim")


def run(cmd, timeout=15):
    return subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def list_containers():
    r = run(["docker", "ps", "--format", "{{.Names}}"], timeout=8)
    names = [x.strip() for x in r.stdout.splitlines() if x.strip()]
    return [n for n in names if re.match(r"^wx\d+$", n)]


def dumpsys(name):
    r = run(["docker", "exec", name, "dumpsys", "battery"], timeout=20)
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


def sysfs(name):
    r = run(["docker", "exec", name, "sh", "-c",
             "for f in capacity status current_now voltage_now temp charge_counter; do "
             "printf '%s=' \"$f\"; cat /sys/class/power_supply/battery/$f; done"], timeout=20)
    if r.returncode != 0:
        raise RuntimeError("sysfs read failed: " + r.stderr.strip())
    out = {}
    for line in r.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def state_of(name):
    path = os.path.join(STATE_DIR, name + ".json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        p = data.get("persona", {})
        return {
            "path": path,
            "seed": data.get("seed"),
            "discharge": p.get("discharge_per_min"),
            "charge": p.get("charge_per_min"),
            "low": p.get("low"),
            "cycle": p.get("cycle_count"),
        }
    except Exception:
        return {"path": path, "seed": None}


def active():
    r = run(["systemctl", "is-active", "g98-battery-sim"], timeout=10)
    return r.stdout.strip()


def main():
    global WAIT
    args = list(sys.argv[1:])
    if "--wait" in args:
        i = args.index("--wait")
        WAIT = int(args[i + 1])
        del args[i:i + 2]
    names = args if args else list_containers()
    if not names:
        print("RESULT FAIL: no running wx* containers")
        return 1

    failures = []
    svc = active()
    print("service = %s" % svc)
    if svc != "active":
        failures.append("g98-battery-sim.service is not active: %s" % svc)

    before = {}
    states = {}
    for name in names:
        try:
            before[name] = (dumpsys(name), sysfs(name))
            states[name] = state_of(name)
            print("[%s] dumpsys: %s" % (name, before[name][0]))
            print("[%s] sysfs:   %s" % (name, before[name][1]))
            if not states[name]["seed"]:
                failures.append("%s has no simulator state/seed (%s)" % (name, states[name]["path"]))
            else:
                print("[%s] random: seed=%s discharge=%s%%/min charge=%s%%/min low=%s%% cycle=%s"
                      % (name, states[name]["seed"], states[name]["discharge"],
                         states[name]["charge"], states[name]["low"], states[name]["cycle"]))
        except Exception as exc:
            failures.append("%s initial read failed: %r" % (name, exc))

    # Distinctness of independent container personalities.
    seeds = [s["seed"] for s in states.values() if s.get("seed")]
    dis = [s.get("discharge") for s in states.values() if s.get("discharge") is not None]
    if len(seeds) != len(set(seeds)):
        failures.append("duplicate seeds across containers: %s" % seeds)
    if len(dis) > 1 and len(set(dis)) != len(dis):
        failures.append("duplicate discharge rates across containers: %s" % dis)
    if len(seeds) > 1:
        print("distinct seeds=%s, distinct discharge=%s" % (len(set(seeds)) == len(seeds), len(set(dis)) == len(dis)))

    print("waiting %ss to observe movement..." % WAIT)
    time.sleep(WAIT)

    for name in names:
        if name not in before:
            continue
        try:
            d2 = dumpsys(name)
            s2 = sysfs(name)
            print("[%s] after: %s" % (name, d2))
            print("[%s] sysfs: %s" % (name, s2))
            d1, s1 = before[name]
            if d1["level"] is None or d2["level"] is None:
                failures.append("%s cannot parse BatteryService level" % name)
            else:
                try:
                    c1 = int(s1.get("capacity", "-1"))
                    c2 = int(s2.get("capacity", "-1"))
                except ValueError:
                    c1 = c2 = -1
                if abs(c1 - d1["level"]) > 1:
                    failures.append("%s level mismatch: dumpsys=%s sysfs=%s" % (name, d1["level"], c1))
                if abs(c2 - d2["level"]) > 1:
                    failures.append("%s level mismatch after wait: dumpsys=%s sysfs=%s" % (name, d2["level"], c2))
                if d2["status"] not in (2, 3, 5):
                    failures.append("%s unexpected status %r" % (name, d2["status"]))
                if d2["status"] in (2, 5) and not d2["ac"]:
                    failures.append("%s charging/full but AC=false" % name)
                if d2["status"] == 3 and d2["ac"]:
                    failures.append("%s discharging but AC=true" % name)
                full_hold = d2["level"] == 100 and d2["status"] == 5
                if full_hold:
                    print("[%s] at 100%% Full; movement not required" % name)
                elif d2["level"] == d1["level"]:
                    failures.append("%s level did not move in %ss (%s%%)" % (name, WAIT, d2["level"]))
                else:
                    print("[%s] level moved %+d%%" % (name, d2["level"] - d1["level"]))
        except Exception as exc:
            failures.append("%s final read failed: %r" % (name, exc))

    if failures:
        print("RESULT FAIL")
        for f in failures:
            print(" - " + f)
        return 1
    print("RESULT PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
