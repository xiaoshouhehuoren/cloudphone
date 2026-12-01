#!/usr/bin/env python3
"""G98 virtual battery simulator.

Drives the fake /sys/class/power_supply/battery nodes and the Android
BatteryService test overrides so the container shows a realistic
discharge / charge cycle instead of a frozen 87% charging state.

The simulator is a host-side daemon.  It survives container restarts
(it only acts once sys.boot_completed=1) and host reboots (systemd unit).
The static battery node in the image still performs the very early boot
seed: this daemon starts later and takes over the visible values.

Configuration (environment or /etc/g98/battery-sim.env):
  G98_BATTERY_CONTAINER       container name, default wx1
  G98_BATTERY_STATE           state json, default /var/lib/g98/battery-sim.json
  G98_BATTERY_INTERVAL        seconds between updates, default 5
  G98_BATTERY_DISCHARGE_PER_MIN  percent per minute while discharging, default 3.0
  G98_BATTERY_CHARGE_PER_MIN     percent per minute while charging, default 5.0
  G98_BATTERY_LOW             switch to charging at/below this %, default 5
  G98_BATTERY_FULL_HOLD       seconds to stay Full at 100%, default 180
"""

import json
import math
import os
import shlex
import signal
import subprocess
import sys
import time

def load_env_file(path):
    """Load KEY=VALUE lines; file values override unit defaults."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key:
                    os.environ[key] = value
    except FileNotFoundError:
        pass
    except Exception as exc:
        print("battery env file %s: %r" % (path, exc), file=sys.stderr, flush=True)


load_env_file(os.environ.get("G98_BATTERY_ENV_FILE", "/etc/g98/battery-sim.env"))

CONTAINER = os.environ.get("G98_BATTERY_CONTAINER", "wx1")
STATE_FILE = os.environ.get("G98_BATTERY_STATE", "/var/lib/g98/battery-sim.json")
INTERVAL = float(os.environ.get("G98_BATTERY_INTERVAL", "5"))
DISCHARGE_PER_MIN = float(os.environ.get("G98_BATTERY_DISCHARGE_PER_MIN", "3.0"))
CHARGE_PER_MIN = float(os.environ.get("G98_BATTERY_CHARGE_PER_MIN", "5.0"))
LOW = float(os.environ.get("G98_BATTERY_LOW", "5"))
FULL_HOLD = float(os.environ.get("G98_BATTERY_FULL_HOLD", "180"))

FULL_CHARGE_UAH = 4000000
DISCHARGE_CURRENT_UA = -520000
CHARGE_CURRENT_UA = 520000

_running = True


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg, flush=True)


def stop(_signum, _frame):
    global _running
    _running = False


def run(cmd, input_text=None, timeout=8):
    try:
        return subprocess.run(
            cmd,
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except Exception as exc:
        return subprocess.CompletedProcess(cmd, 124, "", str(exc))


def container_ready():
    r = run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER], timeout=3)
    if r.returncode != 0 or r.stdout.strip() != "true":
        return False
    r = run(["docker", "exec", CONTAINER, "getprop", "sys.boot_completed"], timeout=5)
    return r.returncode == 0 and r.stdout.strip() == "1"


def read_container_capacity(default=87):
    r = run(["docker", "exec", CONTAINER, "cat", "/sys/class/power_supply/battery/capacity"], timeout=5)
    if r.returncode == 0:
        try:
            return max(0.0, min(100.0, float(r.stdout.strip())))
        except ValueError:
            pass
    return float(default)


def load_state(now):
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        cap = max(0.0, min(100.0, float(data.get("capacity", 87))))
        phase = data.get("phase", "discharging")
        if phase not in ("discharging", "charging", "full"):
            phase = "discharging"
        return {
            "capacity": cap,
            "phase": phase,
            "updated": float(data.get("updated", now)),
            "full_since": float(data.get("full_since", 0)),
        }
    except Exception:
        return {
            "capacity": read_container_capacity(),
            "phase": "discharging",
            "updated": now,
            "full_since": 0,
        }


def save_state(state):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)
    except Exception as exc:
        log("state save failed: %r" % (exc,))


def advance(state, now):
    elapsed = max(0.0, min(300.0, now - float(state.get("updated", now))))
    cap = float(state["capacity"])
    phase = state["phase"]

    if phase == "discharging":
        cap -= DISCHARGE_PER_MIN * elapsed / 60.0
        if cap <= LOW:
            cap = LOW
            phase = "charging"
            log("battery low %.1f%% -> charging" % cap)
    elif phase == "charging":
        cap += CHARGE_PER_MIN * elapsed / 60.0
        if cap >= 100.0:
            cap = 100.0
            phase = "full"
            state["full_since"] = now
            log("battery full -> holding full for %.0fs" % FULL_HOLD)
    else:  # full
        cap = 100.0
        if now - float(state.get("full_since", now)) >= FULL_HOLD:
            phase = "discharging"
            log("full hold elapsed -> discharging")

    state["capacity"] = cap
    state["phase"] = phase
    state["updated"] = now
    return state


def values_for(state, now):
    cap = int(round(state["capacity"]))
    cap = max(0, min(100, cap))
    phase = state["phase"]
    if phase == "charging":
        status = 2          # BATTERY_STATUS_CHARGING
        status_name = "Charging"
        ac = 1
        current_now = CHARGE_CURRENT_UA
        base_temp = 31.0
    elif phase == "full":
        status = 5          # BATTERY_STATUS_FULL
        status_name = "Full"
        ac = 1
        current_now = 0
        base_temp = 29.0
    else:
        status = 3          # BATTERY_STATUS_DISCHARGING
        status_name = "Discharging"
        ac = 0
        current_now = DISCHARGE_CURRENT_UA
        base_temp = 28.5

    temp_tenths = int(round((base_temp + 0.4 * math.sin(now / 600.0)) * 10))
    voltage_now = int(3600000 + 700000 * cap / 100.0)
    charge_counter = int(FULL_CHARGE_UAH * cap / 100.0)

    nodes = {
        "capacity": cap,
        "status": status_name,
        "present": 1,
        "online": ac,
        "current_now": current_now,
        "current_avg": current_now,
        "voltage_now": voltage_now,
        "voltage_max": 4350000,
        "charge_counter": charge_counter,
        "charge_full": FULL_CHARGE_UAH,
        "temp": temp_tenths,
        "health": "Good",
        "technology": "Li-ion",
        "type": "Battery",
        "cycle_count": 120,
    }
    return nodes, status, ac, temp_tenths, charge_counter


def apply_nodes(nodes):
    lines = []
    for key, value in nodes.items():
        lines.append(
            "printf '%%s\\n' %s > /sys/class/power_supply/battery/%s"
            % (shlex.quote(str(value)), key)
        )
    script = "\n".join(lines) + "\n"
    r = run(["docker", "exec", "-i", CONTAINER, "sh", "-s"], input_text=script, timeout=10)
    if r.returncode != 0:
        log("sysfs update failed rc=%s err=%s" % (r.returncode, r.stderr.strip()[:200]))
        return False
    return True


def apply_dumpsys(status, ac, level, temp_tenths, charge_counter):
    cmds = [
        "dumpsys battery set ac %d" % (1 if ac else 0),
        "dumpsys battery set usb 0",
        "dumpsys battery set wireless 0",
        "dumpsys battery set present 1",
        "dumpsys battery set status %d" % status,
        "dumpsys battery set level %d" % level,
        "dumpsys battery set temp %d" % temp_tenths,
        "dumpsys battery set counter %d" % charge_counter,
    ]
    r = run(["docker", "exec", CONTAINER, "sh", "-c", "; ".join(cmds)], timeout=15)
    if r.returncode != 0:
        log("dumpsys update failed rc=%s err=%s" % (r.returncode, r.stderr.strip()[:200]))
        return False
    return True


def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log("battery simulator starting: container=%s interval=%.1fs discharge=%.1f%%/min charge=%.1f%%/min"
        % (CONTAINER, INTERVAL, DISCHARGE_PER_MIN, CHARGE_PER_MIN))
    last_level = None
    last_dumpsys_sig = None
    last_dumpsys_at = 0.0
    while _running:
        now = time.time()
        state = load_state(now)
        if not container_ready():
            # Do not drain while the VM is off; keep the same capacity.
            state["updated"] = now
            save_state(state)
            time.sleep(INTERVAL)
            continue

        state = advance(state, now)
        nodes, status, ac, temp_tenths, charge_counter = values_for(state, now)
        level = int(nodes["capacity"])
        ok = apply_nodes(nodes)
        # sysfs is refreshed every tick; BatteryService test overrides only need
        # to change when the visible level/status/temperature bucket changes.
        dumpsys_sig = (status, ac, level, temp_tenths // 5)
        # Reassert at least once a minute: Android resets test overrides when
        # system_server restarts, and a user can run "dumpsys battery reset".
        if ok and (dumpsys_sig != last_dumpsys_sig or now - last_dumpsys_at >= 60.0):
            if apply_dumpsys(status, ac, level, temp_tenths, charge_counter):
                last_dumpsys_sig = dumpsys_sig
                last_dumpsys_at = now
        save_state(state)

        if last_level != level:
            log("battery level=%d%% status=%s ac=%d temp=%.1fC" %
                (level, nodes["status"], ac, temp_tenths / 10.0))
            last_level = level
        time.sleep(INTERVAL)

    log("battery simulator stopped")


if __name__ == "__main__":
    main()
