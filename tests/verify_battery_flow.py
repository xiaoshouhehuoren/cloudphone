#!/usr/bin/env python3
"""Verify the G98 battery state machine and animation-driving fields."""

import importlib.util
import os
import sys
import time

SIM_PATH = os.environ.get("G98_BATTERY_SIM", "/root/g98-battery-sim.py")

spec = importlib.util.spec_from_file_location("g98_battery_sim", SIM_PATH)
sim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sim)

now = time.time()
profile = dict(sim.DEVICE_PROFILES["matisse"])
profile["device"] = "matisse"
persona = sim.make_persona(123456789, profile)
failures = []


def state(phase, capacity, power_mode, full_since=0):
    return {
        "seed": 123456789,
        "persona": persona,
        "capacity": capacity,
        "phase": phase,
        "updated": now,
        "full_since": full_since,
        "power_mode": power_mode,
    }


def check(label, condition, detail):
    if condition:
        print("[PASS] " + label + ": " + detail)
    else:
        print("[FAIL] " + label + ": " + detail)
        failures.append(label)

# 1. plugged mode: Full stays Full, AC online, no current, warm battery.
sim.POWER_MODE = "plugged"
st = state("full", 100.0, "plugged")
st = sim.advance("wx-test", st, now + 10)
nodes, status, ac, temp, counter = sim.values_for(st, now + 10)
check("plugged-full-hold", st["phase"] == "full" and st["capacity"] == 100.0 and status == 5 and ac == 1 and nodes["current_now"] == 0 and temp >= 300,
      "phase=%s cap=%.1f status=%s ac=%s current=%s temp=%.1fC" % (st["phase"], st["capacity"], status, ac, nodes["current_now"], temp / 10.0))

# 2. plugged mode: a low battery tops up and uses Charging status.
st = state("charging", 50.0, "plugged")
st = sim.advance("wx-test", st, now + 1)
nodes, status, ac, temp, counter = sim.values_for(st, now + 1)
check("plugged-topup-charging", status == 2 and ac == 1 and nodes["current_now"] > 0 and temp >= 315,
      "status=%s ac=%s current=%s temp=%.1fC" % (status, ac, nodes["current_now"], temp / 10.0))

# 3. cycle mode: low -> Charging (animation starts).
sim.POWER_MODE = "cycle"
low = persona["low"]
st = state("discharging", low + 0.001, "cycle")
st = sim.advance("wx-test", st, now + 30)
nodes, status, ac, temp, counter = sim.values_for(st, now + 30)
check("cycle-low-to-charging", st["phase"] == "charging" and status == 2 and ac == 1 and nodes["current_now"] > 0,
      "phase=%s status=%s ac=%s current=%s" % (st["phase"], status, ac, nodes["current_now"]))

# 4. cycle mode: Charging -> Full stops the animation.
st = state("charging", 99.9, "cycle")
st = sim.advance("wx-test", st, now + 20)
nodes, status, ac, temp, counter = sim.values_for(st, now + 20)
check("cycle-charging-to-full", st["phase"] == "full" and status == 5 and ac == 1 and nodes["current_now"] == 0,
      "phase=%s status=%s ac=%s current=%s" % (st["phase"], status, ac, nodes["current_now"]))

# 5. cycle mode: Full hold -> Discharging.
st = state("full", 100.0, "cycle", full_since=now - 10000)
st = sim.advance("wx-test", st, now + 1)
nodes, status, ac, temp, counter = sim.values_for(st, now + 1)
check("cycle-full-to-discharging", st["phase"] == "discharging" and status == 3 and ac == 0 and nodes["current_now"] < 0,
      "phase=%s status=%s ac=%s current=%s" % (st["phase"], status, ac, nodes["current_now"]))

if failures:
    print("RESULT FAIL " + ", ".join(failures))
    sys.exit(1)
print("RESULT PASS (5/5 battery state transitions)")