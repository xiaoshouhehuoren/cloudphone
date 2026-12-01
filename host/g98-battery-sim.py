#!/usr/bin/env python3
"""G98 multi-container virtual battery simulator.

Drives the fake /sys/class/power_supply/battery nodes and the Android
BatteryService test overrides in every running wx* container, so each VM
shows an independent, realistic discharge / charge cycle.

Every container gets its own persistent random seed and personality:
  - initial capacity / phase
  - discharge and charge rate
  - low-battery threshold and full-hold duration
  - charge / discharge current, full charge capacity
  - empty / full voltage curve
  - temperature baseline, amplitude, period and phase
  - cycle count, update interval

The seed is stored in the state file, so restarting the daemon or the
container keeps the same "battery personality" forever.  A newly opened
container gets a freshly generated seed and therefore visibly different
values from its siblings.

Configuration (environment or /etc/g98/battery-sim.env):
  G98_BATTERY_CONTAINERS       comma list; empty = auto-discover running wx*
  G98_BATTERY_CONTAINER_PREFIX prefix for auto-discovery, default wx
  G98_BATTERY_STATE_DIR        per-container state dir, default /var/lib/g98/battery-sim
  G98_BATTERY_STATE            legacy single-file state for wx1 migration
  G98_BATTERY_INTERVAL         scheduler tick seconds, default 1
  G98_BATTERY_PRESERVE_CURRENT 1 = new state starts at current sysfs capacity
"""

import hashlib
import json
import math
import os
import random
import secrets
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

EXPLICIT = [x.strip() for x in os.environ.get("G98_BATTERY_CONTAINERS", "").split(",") if x.strip()]
if not EXPLICIT and os.environ.get("G98_BATTERY_CONTAINER"):
    EXPLICIT = [os.environ["G98_BATTERY_CONTAINER"].strip()]
PREFIX = os.environ.get("G98_BATTERY_CONTAINER_PREFIX", "wx")
STATE_DIR = os.environ.get("G98_BATTERY_STATE_DIR", "/var/lib/g98/battery-sim")
LEGACY_STATE = os.environ.get("G98_BATTERY_STATE", "/var/lib/g98/battery-sim.json")
TICK = float(os.environ.get("G98_BATTERY_INTERVAL", "1"))
PRESERVE_CURRENT = os.environ.get("G98_BATTERY_PRESERVE_CURRENT", "0") == "1"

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


def is_battery_container(name):
    return name.startswith(PREFIX) and name[len(PREFIX):].isdigit()


def list_containers():
    if EXPLICIT:
        return EXPLICIT
    r = run(["docker", "ps", "--format", "{{.Names}}"], timeout=5)
    if r.returncode != 0:
        return []
    names = [line.strip() for line in r.stdout.splitlines() if line.strip()]
    return [n for n in names if is_battery_container(n)]


def state_path(name):
    return os.path.join(STATE_DIR, name + ".json")


def container_ready(name):
    r = run(["docker", "inspect", "-f", "{{.State.Running}}", name], timeout=3)
    if r.returncode != 0 or r.stdout.strip() != "true":
        return False
    r = run(["docker", "exec", name, "getprop", "sys.boot_completed"], timeout=5)
    return r.returncode == 0 and r.stdout.strip() == "1"


def read_container_capacity(name, default=87.0):
    r = run(["docker", "exec", name, "cat", "/sys/class/power_supply/battery/capacity"], timeout=5)
    if r.returncode == 0:
        try:
            return max(0.0, min(100.0, float(r.stdout.strip())))
        except ValueError:
            pass
    return float(default)


def unit(seed, salt, bucket):
    """Deterministic uniform [0,1) value for a seed/salt/time bucket."""
    digest = hashlib.blake2s(("%s|%s|%s" % (seed, salt, bucket)).encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 18446744073709551615.0


def smooth_noise(seed, salt, now, period):
    """Smooth deterministic noise in [-1,1], changing over period seconds."""
    x = now / float(period)
    idx = int(math.floor(x))
    frac = x - idx
    smooth = frac * frac * (3.0 - 2.0 * frac)
    a = unit(seed, salt, idx)
    b = unit(seed, salt, idx + 1)
    return (a * (1.0 - smooth) + b * smooth) * 2.0 - 1.0


def make_persona(seed):
    r = random.Random(seed)
    return {
        "seed": seed,
        "interval": round(r.uniform(4.0, 6.5), 2),
        "discharge_per_min": round(r.uniform(2.1, 4.9), 2),
        "charge_per_min": round(r.uniform(3.6, 7.8), 2),
        "low": round(r.uniform(4.0, 9.0), 1),
        "full_hold": r.randint(120, 300),
        "discharge_current_ua": -r.randint(420000, 680000),
        "charge_current_ua": r.randint(420000, 680000),
        "full_charge_uah": r.randint(3800000, 4600000),
        "voltage_empty_uv": r.randint(3540000, 3720000),
        "voltage_full_uv": r.randint(4240000, 4390000),
        "temp_base_discharge_c": round(r.uniform(25.8, 30.6), 2),
        "temp_charge_offset_c": round(r.uniform(1.2, 3.4), 2),
        "temp_full_offset_c": round(r.uniform(0.0, 1.5), 2),
        "temp_amp_c": round(r.uniform(0.12, 0.68), 2),
        "temp_period_s": r.randint(300, 900),
        "temp_phase": round(r.uniform(0.0, 2.0 * math.pi), 3),
        "cycle_count": r.randint(35, 420),
        "initial_capacity": round(r.uniform(30.0, 96.0), 1),
        "initial_phase": r.choices(["discharging", "charging", "full"], weights=[0.72, 0.20, 0.08], k=1)[0],
    }


def persona_summary(p):
    return (
        "seed=%d interval=%.1fs discharge=%.2f%%/min charge=%.2f%%/min low=%.1f%% "
        "full_hold=%ds dischg_i=%duA chg_i=%duA full_uah=%d "
        "v_empty=%duV v_full=%duV temp_base=%.1fC temp_amp=%.2fC "
        "temp_period=%ds cycle=%d"
        % (
            p["seed"], p["interval"], p["discharge_per_min"], p["charge_per_min"], p["low"],
            p["full_hold"], p["discharge_current_ua"], p["charge_current_ua"],
            p["full_charge_uah"], p["voltage_empty_uv"], p["voltage_full_uv"],
            p["temp_base_discharge_c"], p["temp_amp_c"], p["temp_period_s"], p["cycle_count"],
        )
    )


def load_state(name, now):
    path = state_path(name)
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}

    if not data:
        # One-time migration from the old single-container state file.
        if name == PREFIX + "1" and os.path.exists(LEGACY_STATE):
            try:
                with open(LEGACY_STATE, "r", encoding="utf-8") as f:
                    legacy = json.load(f)
                data = {
                    "capacity": legacy.get("capacity", 87),
                    "phase": legacy.get("phase", "discharging"),
                    "updated": now,
                    "full_since": legacy.get("full_since", 0),
                }
                log("container %s migrated legacy state %s" % (name, LEGACY_STATE))
            except Exception:
                data = {}

    seed = data.get("seed")
    if not isinstance(seed, int) or seed <= 0:
        seed = secrets.randbits(63)
        log("container %s new random seed %d" % (name, seed))
    persona = make_persona(seed)

    if "capacity" in data:
        cap = max(0.0, min(100.0, float(data.get("capacity", 87))))
        phase = data.get("phase", "discharging")
        if phase not in ("discharging", "charging", "full"):
            phase = "discharging"
        updated = float(data.get("updated", now))
        full_since = float(data.get("full_since", 0))
        created = bool(data.get("created", True))
    else:
        if PRESERVE_CURRENT:
            cap = read_container_capacity(name, persona["initial_capacity"])
        else:
            cap = persona["initial_capacity"]
        phase = persona["initial_phase"]
        updated = now
        full_since = now if phase == "full" else 0.0
        created = False

    return {
        "seed": seed,
        "persona": persona,
        "capacity": cap,
        "phase": phase,
        "updated": updated,
        "full_since": full_since,
        "created": created,
    }


def save_state(name, state):
    path = state_path(name)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as exc:
        log("container %s state save failed: %r" % (name, exc))


def advance(name, state, now):
    p = state["persona"]
    elapsed = max(0.0, min(300.0, now - float(state.get("updated", now))))
    cap = float(state["capacity"])
    phase = state["phase"]
    seed = state["seed"]

    if phase == "discharging":
        # Real usage is not constant: smooth minute-scale load variation plus
        # a small fast component, unique to this container's seed.
        load = 1.0 + 0.30 * smooth_noise(seed, "discharge_slow", now, 300) + 0.08 * smooth_noise(seed, "discharge_fast", now, 45)
        load = max(0.35, min(1.85, load))
        cap -= p["discharge_per_min"] * load * elapsed / 60.0
        if cap <= p["low"]:
            cap = p["low"]
            phase = "charging"
            log("container %s battery low %.1f%% -> charging (load=%.2f)" % (name, cap, load))
    elif phase == "charging":
        load = 1.0 + 0.22 * smooth_noise(seed, "charge_slow", now, 360) + 0.06 * smooth_noise(seed, "charge_fast", now, 50)
        load = max(0.40, min(1.70, load))
        cap += p["charge_per_min"] * load * elapsed / 60.0
        if cap >= 100.0:
            cap = 100.0
            phase = "full"
            state["full_since"] = now
            log("container %s battery full -> holding full for %ds" % (name, p["full_hold"]))
    else:
        cap = 100.0
        if now - float(state.get("full_since", now)) >= p["full_hold"]:
            phase = "discharging"
            log("container %s full hold elapsed -> discharging" % name)

    state["capacity"] = cap
    state["phase"] = phase
    state["updated"] = now
    return state


def values_for(state, now):
    p = state["persona"]
    seed = state["seed"]
    cap = max(0, min(100, int(round(state["capacity"]))))
    phase = state["phase"]

    if phase == "charging":
        status = 2
        status_name = "Charging"
        ac = 1
        current_now = p["charge_current_ua"]
        # Current tapers above 90%, like a real charger.
        if cap > 90:
            current_now = int(current_now * max(0.12, (100 - cap) / 10.0))
        base_temp = p["temp_base_discharge_c"] + p["temp_charge_offset_c"]
    elif phase == "full":
        status = 5
        status_name = "Full"
        ac = 1
        current_now = 0
        base_temp = p["temp_base_discharge_c"] + p["temp_full_offset_c"]
    else:
        status = 3
        status_name = "Discharging"
        ac = 0
        current_now = p["discharge_current_ua"]
        base_temp = p["temp_base_discharge_c"]

    # Per-container temperature curve plus random slow drift.
    temp_c = (
        base_temp
        + p["temp_amp_c"] * math.sin(2.0 * math.pi * now / float(p["temp_period_s"]) + p["temp_phase"])
        + 0.12 * smooth_noise(seed, "temp_slow", now, 90)
    )
    temp_tenths = int(round(temp_c * 10))

    # Per-container voltage curve plus a few mV of load noise.
    span = p["voltage_full_uv"] - p["voltage_empty_uv"]
    voltage_now = int(p["voltage_empty_uv"] + span * cap / 100.0 + 6000 * smooth_noise(seed, "voltage", now, 55))

    # Current also wobbles a little on top of the base value.
    if current_now:
        current_now = int(current_now * (0.94 + 0.12 * unit(seed, "current", int(now // 7))))

    charge_counter = int(p["full_charge_uah"] * cap / 100.0)
    nodes = {
        "capacity": cap,
        "status": status_name,
        "present": 1,
        "online": ac,
        "current_now": current_now,
        "current_avg": current_now,
        "voltage_now": voltage_now,
        "voltage_max": p["voltage_full_uv"] + 10000,
        "charge_counter": charge_counter,
        "charge_full": p["full_charge_uah"],
        "temp": temp_tenths,
        "health": "Good",
        "technology": "Li-ion",
        "type": "Battery",
        "cycle_count": p["cycle_count"],
    }
    return nodes, status, ac, temp_tenths, charge_counter


def apply_nodes(name, nodes):
    lines = []
    for key, value in nodes.items():
        lines.append(
            "printf '%%s\\n' %s > /sys/class/power_supply/battery/%s"
            % (shlex.quote(str(value)), key)
        )
    script = "\n".join(lines) + "\n"
    r = run(["docker", "exec", "-i", name, "sh", "-s"], input_text=script, timeout=12)
    if r.returncode != 0:
        log("container %s sysfs update failed rc=%s err=%s" % (name, r.returncode, r.stderr.strip()[:200]))
        return False
    return True


def apply_dumpsys(name, status, ac, level, temp_tenths, charge_counter):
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
    r = run(["docker", "exec", name, "sh", "-c", "; ".join(cmds)], timeout=20)
    if r.returncode != 0:
        log("container %s dumpsys update failed rc=%s err=%s" % (name, r.returncode, r.stderr.strip()[:200]))
        return False
    return True


def process_container(name, ctx, now):
    state = load_state(name, now)
    if not ctx.get("persona_logged"):
        log("container %s persona: %s" % (name, persona_summary(state["persona"])))
        ctx["persona_logged"] = True

    if not container_ready(name):
        # Do not drain a stopped/booting VM; keep capacity unchanged.
        state["updated"] = now
        save_state(name, state)
        return

    was_created = not state.get("created")
    state = advance(name, state, now)
    nodes, status, ac, temp_tenths, charge_counter = values_for(state, now)
    level = int(nodes["capacity"])
    ok = apply_nodes(name, nodes)

    # BatteryService test overrides only need updating when visible values
    # change; reassert at least once a minute (system_server restart / manual
    # "dumpsys battery reset").
    dumpsys_sig = (status, ac, level, temp_tenths // 5)
    if ok and (dumpsys_sig != ctx.get("dumpsys_sig") or now - ctx.get("dumpsys_at", 0.0) >= 60.0):
        if apply_dumpsys(name, status, ac, level, temp_tenths, charge_counter):
            ctx["dumpsys_sig"] = dumpsys_sig
            ctx["dumpsys_at"] = now

    if was_created:
        state["created"] = True
    save_state(name, state)

    if ctx.get("last_level") != level:
        log("container %s level=%d%% status=%s ac=%d temp=%.1fC cap=%.1f%% seed=%d"
            % (name, level, nodes["status"], ac, temp_tenths / 10.0, state["capacity"], state["seed"]))
        ctx["last_level"] = level


def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log("battery simulator starting: containers=%s state_dir=%s tick=%.1fs"
        % (EXPLICIT if EXPLICIT else "auto:" + PREFIX + "*", STATE_DIR, TICK))

    contexts = {}
    last_discovery = 0.0
    containers = []
    while _running:
        now = time.time()
        if now - last_discovery >= 10.0:
            new_list = list_containers()
            for name in new_list:
                if name not in contexts:
                    # Stagger the first update so siblings never tick together.
                    st = load_state(name, now)
                    # Persist immediately: otherwise the first worker pass would
                    # see no state file and generate a second, different seed.
                    save_state(name, st)
                    offset = unit(st["seed"], "startup_phase", 0) * st["persona"]["interval"]
                    contexts[name] = {"next_at": now + offset, "last_level": None,
                                      "dumpsys_sig": None, "dumpsys_at": 0.0,
                                      "persona_logged": False}
                    log("container %s discovered, seed=%d" % (name, st["seed"]))
            containers = new_list
            last_discovery = now

        for name in containers:
            ctx = contexts.get(name)
            if not ctx or now < ctx.get("next_at", 0.0):
                continue
            try:
                process_container(name, ctx, now)
            except Exception as exc:
                log("container %s process error: %r" % (name, exc))
            st = load_state(name, time.time())
            ctx["next_at"] = time.time() + st["persona"]["interval"]

        time.sleep(TICK)

    log("battery simulator stopped")


if __name__ == "__main__":
    main()
