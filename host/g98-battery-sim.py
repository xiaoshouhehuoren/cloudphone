#!/usr/bin/env python3
"""G98 multi-container virtual battery simulator.

Drives the fake /sys/class/power_supply/battery nodes and the Android
BatteryService test overrides in every running wx* container, so each VM
shows a model-correct battery.  The production default is a long-term
charger (100% Full, AC online); cycle mode can be enabled for demos.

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
  G98_BATTERY_POWER_MODE       plugged (default) = always on charger, 100% Full with AC online;
                               cycle = realistic K50 idle/usage discharge and charge cycle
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
POWER_MODE = os.environ.get("G98_BATTERY_POWER_MODE", "plugged").strip().lower()
if POWER_MODE not in ("plugged", "cycle"):
    POWER_MODE = "plugged"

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


# Physical profiles of the phones this fleet emulates.  The capacity and
# voltage values are the real K50-family figures, not arbitrary 3.8-4.6Ah
# values; the discharge range is a phone-like 5-15%/hour, not minutes.
DEVICE_PROFILES = {
    "matisse": {
        "name": "Redmi K50 Pro",
        "capacity_uah": 5000000,
        "discharge_min": 0.08,
        "discharge_max": 0.24,
        "charge_min": 4.6,
        "charge_max": 5.8,
        "voltage_empty_uv": 3550000,
        "voltage_full_uv": 4380000,
    },
    "rubens": {
        "name": "Redmi K50",
        "capacity_uah": 5500000,
        "discharge_min": 0.07,
        "discharge_max": 0.22,
        "charge_min": 1.9,
        "charge_max": 2.6,
        "voltage_empty_uv": 3550000,
        "voltage_full_uv": 4380000,
    },
    "fuxi": {
        "name": "Xiaomi 12",
        "capacity_uah": 4500000,
        "discharge_min": 0.08,
        "discharge_max": 0.25,
        "charge_min": 2.2,
        "charge_max": 3.0,
        "voltage_empty_uv": 3500000,
        "voltage_full_uv": 4380000,
    },
}
DEFAULT_PROFILE = {
    "name": "Generic 5000mAh phone",
    "capacity_uah": 5000000,
    "discharge_min": 0.08,
    "discharge_max": 0.24,
    "charge_min": 2.2,
    "charge_max": 3.2,
    "voltage_empty_uv": 3550000,
    "voltage_full_uv": 4380000,
}

_PROFILE_CACHE = {}


def device_profile(name):
    """Return the real battery profile for the phone inside this container."""
    cached = _PROFILE_CACHE.get(name)
    if cached:
        return cached
    r = run(["docker", "exec", name, "getprop", "ro.product.device"], timeout=3)
    dev = r.stdout.strip() if r.returncode == 0 else ""
    profile = dict(DEVICE_PROFILES.get(dev, DEFAULT_PROFILE))
    profile["device"] = dev or "unknown"
    if dev:
        _PROFILE_CACHE[name] = profile
    return profile


def make_persona(seed, profile):
    r = random.Random(seed)
    discharge = round(r.uniform(profile["discharge_min"], profile["discharge_max"]), 3)
    charge = round(r.uniform(profile["charge_min"], profile["charge_max"]), 2)
    # mA == capacity_uAh * %/min / 100 * 60 / 1000
    discharge_current = int(profile["capacity_uah"] * discharge / 100.0 * 60)
    charge_current = int(profile["capacity_uah"] * charge / 100.0 * 60)
    return {
        "seed": seed,
        "profile": profile["name"],
        "device": profile["device"],
        "interval": round(r.uniform(4.0, 6.5), 2),
        "discharge_per_min": discharge,
        "charge_per_min": charge,
        "low": round(r.uniform(8.0, 18.0), 1),
        "full_hold": r.randint(90, 240),
        "discharge_current_ua": -max(30000, discharge_current),
        "charge_current_ua": max(400000, charge_current),
        "full_charge_uah": profile["capacity_uah"],
        "voltage_empty_uv": profile["voltage_empty_uv"],
        "voltage_full_uv": profile["voltage_full_uv"],
        "temp_base_discharge_c": round(r.uniform(25.8, 29.4), 2),
        "temp_charge_offset_c": round(r.uniform(4.8, 6.8), 2),
        "temp_full_offset_c": round(r.uniform(3.2, 4.6), 2),
        "temp_amp_c": round(r.uniform(0.15, 0.55), 2),
        "temp_period_s": r.randint(420, 900),
        "temp_phase": round(r.uniform(0.0, 2.0 * math.pi), 3),
        "cycle_count": r.randint(20, 260),
        "initial_capacity": round(r.uniform(30.0, 96.0), 1),
        "initial_phase": r.choices(["discharging", "charging", "full"], weights=[0.72, 0.20, 0.08], k=1)[0],
    }


def persona_summary(p):
    return (
        "profile=%s device=%s seed=%d interval=%.1fs discharge=%.3f%%/min charge=%.2f%%/min low=%.1f%% "
        "full_hold=%ds dischg_i=%duA chg_i=%duA full_uah=%d "
        "v_empty=%duV v_full=%duV temp_base=%.1fC temp_amp=%.2fC "
        "temp_period=%ds cycle=%d"
        % (
            p.get("profile", "unknown"), p.get("device", "unknown"),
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
    persona = make_persona(seed, device_profile(name))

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

    # The cloud phones live on a charger.  In plugged mode the first start after
    # this option is enabled snaps to 100% Full, then stays there: AC online,
    # no artificial discharge to 5% and no charging-cycle animation.
    if POWER_MODE == "plugged":
        if data.get("power_mode") != "plugged" or phase != "full" or abs(cap - 100.0) > 0.01:
            cap = 100.0
            phase = "full"
            updated = now
            full_since = now
        power_mode = "plugged"
    else:
        if data.get("power_mode") == "plugged":
            # Leaving the charger: begin a realistic discharge from the current level.
            phase = "discharging"
            full_since = 0.0
            updated = now
        power_mode = "cycle"

    return {
        "seed": seed,
        "persona": persona,
        "capacity": cap,
        "phase": phase,
        "updated": updated,
        "full_since": full_since,
        "created": created,
        "power_mode": power_mode,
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

    if POWER_MODE == "plugged":
        # Long-term charger: AC stays connected; top up if below full, then
        # hold 100% Full indefinitely (no transition back to discharging).
        if cap < 99.5:
            phase = "charging"
            load = 1.0 + 0.16 * smooth_noise(seed, "charge_slow", now, 360)
            load = max(0.55, min(1.35, load))
            cap += p["charge_per_min"] * load * elapsed / 60.0
            if cap >= 100.0:
                cap = 100.0
                phase = "full"
                state["full_since"] = now
                log("container %s battery full (plugged) -> holding 100%%" % name)
        else:
            cap = 100.0
            phase = "full"
            if not state.get("full_since"):
                state["full_since"] = now
        state["capacity"] = cap
        state["phase"] = phase
        state["updated"] = now
        return state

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

    # A phone on a charger runs warmer than one on battery.  Keep the
    # long-term-plugged display above ambient: charging ~31-36C, full ~30-34C.
    if phase == "charging":
        base_temp = max(base_temp, 32.0)
    elif phase == "full":
        base_temp = max(base_temp, 31.0)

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


def _atomic_write_cmd(path, value):
    # 原子替换：先写同目录隐藏临时文件再 mv -f，避免 '>' 截断成 0 字节时被 Android healthd
    # 读到空 capacity 并解析为电量 0% 触发 system_server 'shutdown,battery' 强制关机（Exit 130）。
    d, base = path.rsplit("/", 1)
    tmp = "%s/.%s.tmp" % (d, base)
    return "printf '%%s\\n' %s > %s && mv -f %s %s" % (
        shlex.quote(str(value)),
        shlex.quote(tmp),
        shlex.quote(tmp),
        shlex.quote(path),
    )


def apply_nodes(name, nodes, ac=1):
    lines = [
        "mkdir -p /sys/class/power_supply/ac /sys/class/power_supply/usb /sys/class/power_supply/battery",
        _atomic_write_cmd("/sys/class/power_supply/ac/type", "Mains"),
        _atomic_write_cmd("/sys/class/power_supply/ac/online", 1 if ac else 0),
        _atomic_write_cmd("/sys/class/power_supply/usb/type", "USB"),
        _atomic_write_cmd("/sys/class/power_supply/usb/online", 0),
    ]
    for key, value in nodes.items():
        lines.append(_atomic_write_cmd("/sys/class/power_supply/battery/%s" % key, value))
    script = "\n".join(lines) + "\n"
    r = run(["docker", "exec", "-i", name, "sh", "-s"], input_text=script, timeout=12)
    if r.returncode != 0:
        log("container %s sysfs update failed rc=%s err=%s" % (name, r.returncode, r.stderr.strip()[:200]))
        return False
    return True


def sync_battery_service(name, status, ac, level, temp_tenths, charge_counter):
    # 优先通过 dumpsys battery reset 解除 mock 锁死，让 BatteryService 从真实
    # IHealth HAL 同步 sysfs 全量字段（含动态 voltage_now），避免电压永久卡在初值。
    # 仅在 IHealth 尚未识别到电池或 AC 状态不一致时，先重启 health HAL，再回退 set。
    r = run(
        ["docker", "exec", name, "sh", "-c",
         "dumpsys battery reset >/dev/null 2>&1; dumpsys battery | grep -E 'AC powered:|level:|voltage:|status:'"],
        timeout=15,
    )
    ac_str = "AC powered: %s" % ("true" if ac else "false")
    lvl_str = "level: %d" % level
    if r.returncode == 0 and lvl_str in (r.stdout or "") and ac_str in (r.stdout or ""):
        return True
    run(["docker", "exec", name, "sh", "-c",
         "setprop ctl.restart vendor.health-default 2>/dev/null; sleep 1; dumpsys battery reset >/dev/null 2>&1"],
        timeout=15)
    r2 = run(
        ["docker", "exec", name, "sh", "-c",
         "dumpsys battery | grep -E 'AC powered:|level:|voltage:|status:'"],
        timeout=10,
    )
    if r2.returncode == 0 and lvl_str in (r2.stdout or "") and ac_str in (r2.stdout or ""):
        return True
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
        log("container %s dumpsys fallback failed rc=%s err=%s" % (name, r.returncode, r.stderr.strip()[:200]))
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
    ok = apply_nodes(name, nodes, ac=ac)

    # 通过 dumpsys battery reset 让 BatteryService 从 IHealth 重读最新 sysfs（含 voltage_now），
    # 避免 dumpsys battery set 把电压永久冻结在启动初值。
    dumpsys_sig = (status, ac, level, temp_tenths // 5)
    if ok and (dumpsys_sig != ctx.get("dumpsys_sig") or now - ctx.get("dumpsys_at", 0.0) >= 60.0):
        if sync_battery_service(name, status, ac, level, temp_tenths, charge_counter):
            ctx["dumpsys_sig"] = dumpsys_sig
            ctx["dumpsys_at"] = now

    if was_created:
        state["created"] = True
    # Avoid hammering USB rootfs every 4-6.5s in steady plugged mode:
    # persist immediately on creation/phase/capacity change, otherwise every 300s.
    save_sig = (state["phase"], round(state["capacity"], 1), state["power_mode"])
    if was_created or save_sig != ctx.get("saved_sig") or now - ctx.get("saved_at", 0.0) >= 300.0:
        save_state(name, state)
        ctx["saved_sig"] = save_sig
        ctx["saved_at"] = now

    if ctx.get("last_level") != level:
        log("container %s level=%d%% status=%s ac=%d temp=%.1fC cap=%.1f%% seed=%d"
            % (name, level, nodes["status"], ac, temp_tenths / 10.0, state["capacity"], state["seed"]))
        ctx["last_level"] = level


def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log("battery simulator starting: containers=%s state_dir=%s tick=%.1fs mode=%s"
        % (EXPLICIT if EXPLICIT else "auto:" + PREFIX + "*", STATE_DIR, TICK, POWER_MODE))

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
