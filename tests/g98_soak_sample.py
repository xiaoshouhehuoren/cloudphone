#!/usr/bin/env python3
"""G98 P1 72-hour stability soak sampler & summary reporter.

Append one compact JSONL telemetry sample from g98_health_check.py --json plus
per-container RSS/restart counts and egress state, or print a rolling summary.

Usage:
  python3 g98_soak_sample.py                        # append one sample to /var/log/g98-soak/samples.jsonl
  python3 g98_soak_sample.py --summary              # summarize collected soak window
"""

import argparse
import datetime
import json
import os
import subprocess
import sys

DEFAULT_LOG = "/var/log/g98-soak/samples.jsonl"
HEALTH_BIN = "/root/tests/g98_health_check.py"


def run_cmd(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:
        return 1, "", str(exc)


def collect_sample():
    rc, out, err = run_cmd([sys.executable, HEALTH_BIN, "--json"], timeout=45)
    if not out.strip():
        raise RuntimeError(f"health check empty output rc={rc} err={err}")
    hc = json.loads(out)

    # Extract concise metrics for fast trend aggregation
    by_key = {(c["target"], c["check"]): c for c in hc.get("checks", [])}
    c_restarts = {}
    rc2, out2, _ = run_cmd(
        ["docker", "inspect", "-f", "{{.Name}} {{.RestartCount}} {{.State.StartedAt}}",
         "wx1", "wx2", "wx3", "wx4", "wx5"],
        timeout=10,
    )
    if rc2 == 0:
        for line in out2.splitlines():
            parts = line.strip().split()
            if len(parts) >= 3:
                cname = parts[0].lstrip("/")
                c_restarts[cname] = {"restarts": int(parts[1]), "started_at": parts[2]}

    egress = {}
    eg_dir = "/run/g98-egress"
    if os.path.isdir(eg_dir):
        for fn in sorted(os.listdir(eg_dir)):
            if fn.endswith(".json"):
                try:
                    with open(os.path.join(eg_dir, fn), encoding="utf-8") as f:
                        d = json.load(f)
                    egress[fn[:-5]] = {
                        "role": d.get("active_role"),
                        "upstream": d.get("active_upstream"),
                        "tcp_ok": d.get("tcp_ok"),
                        "tcp_fail": d.get("tcp_fail"),
                        "dns_ok": d.get("dns_ok"),
                        "dns_fail": d.get("dns_fail"),
                    }
                except Exception:
                    pass

    return {
        "ts": hc.get("timestamp") or datetime.datetime.now().isoformat(timespec="seconds"),
        "overall": hc.get("overall"),
        "fail_count": hc.get("fail_count", 0),
        "warn_count": hc.get("warn_count", 0),
        "memory": by_key.get(("host", "memory"), {}).get("detail", ""),
        "tmpfs": by_key.get(("host", "tmpfs:/tmp"), {}).get("detail", ""),
        "disk": by_key.get(("host", "disk:/"), {}).get("detail", ""),
        "thermal": by_key.get(("host", "thermal"), {}).get("detail", ""),
        "loadavg": by_key.get(("host", "loadavg"), {}).get("detail", ""),
        "provider_cpu": by_key.get(("host", "camera_provider_cpu"), {}).get("detail", ""),
        "dmesg_faults": by_key.get(("host", "dmesg_faults"), {}).get("detail", ""),
        "public_health": by_key.get(("gateway", "endpoint:public_health"), {}).get("detail", ""),
        "fails": [c for c in hc.get("checks", []) if c["status"] == "FAIL"],
        "warns": [c for c in hc.get("checks", []) if c["status"] == "WARN"],
        "containers": c_restarts,
        "egress": egress,
    }


def summarize(log_path: str):
    if not os.path.isfile(log_path):
        print(f"No soak log found at {log_path}")
        return 1
    rows = []
    with open(log_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    if not rows:
        print("Soak log is empty")
        return 1
    first_ts, last_ts = rows[0]["ts"], rows[-1]["ts"]
    fails = sum(1 for r in rows if r.get("fail_count", 0) > 0)
    warns = sum(1 for r in rows if r.get("warn_count", 0) > 0)
    import re
    avails, temps = [], []
    for r in rows:
        m = re.search(r"avail=(d+)MB", r.get("memory", ""))
        if m:
            avails.append(int(m.group(1)))
        t = re.search(r"max=([0-9.]+)C", r.get("thermal", ""))
        if t:
            temps.append(float(t.group(1)))
    started_sets = {}
    for r in rows:
        for c, info in r.get("containers", {}).items():
            started_sets.setdefault(c, set()).add(info.get("started_at", ""))
    recreated = {c: len(s) - 1 for c, s in started_sets.items() if len(s) > 1}
    print(f"=== G98 SOAK SUMMARY ===")
    print(f"samples={len(rows)} window={first_ts} .. {last_ts}")
    print(f"samples_with_fail={fails} samples_with_warn={warns}")
    if avails:
        print(f"mem_avail_mb: min={min(avails)} avg={sum(avails)//len(avails)} max={max(avails)}")
    if temps:
        print(f"thermal_c:    min={min(temps):.1f} max={max(temps):.1f}")
    print(f"container_restarts_in_window={recreated or 'none'}")
    print(f"latest: overall={rows[-1].get('overall')} mem=[{rows[-1].get('memory')}] dmesg=[{rows[-1].get('dmesg_faults')}]")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()
    if args.summary:
        return summarize(args.log)
    sample = collect_sample()
    os.makedirs(os.path.dirname(args.log), exist_ok=True)
    with open(args.log, "a", encoding="utf-8") as f:
        f.write(json.dumps(sample, ensure_ascii=False) + "\n")
    print(f"SOAK_SAMPLE_OK ts={sample['ts']} overall={sample['overall']} fail={sample['fail_count']} warn={sample['warn_count']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
