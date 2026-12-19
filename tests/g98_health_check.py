#!/usr/bin/env python3
"""Read-only, non-intrusive one-click health check for G98 (wx1..wx5).

Safe to run while wx1 WeChat or live sessions are active: never stops apps,
never switches camera sources, never restarts services.

Usage:
  python3 /root/tests/g98_health_check.py            # human-readable report
  python3 /root/tests/g98_health_check.py --json     # JSON report
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request

CONTAINERS = ["wx1", "wx2", "wx3", "wx4", "wx5"]
REQ_SERVICES = ["g98-camd", "g98-dashboard", "g98-cam-tunnel", "g98-mediamtx", "g98-thermald"]
OPT_SERVICES = ["g98-facecap-wx1"]
PUBLIC_HEALTH_URL = os.environ.get(
    "G98_PUBLIC_HEALTH_URL", "https://sales-ck1.kuaihuoyun.com/health"
)


def run_cmd(args, timeout=10):
    try:
        p = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=timeout
        )
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:  # noqa: BLE001
        return -1, "", str(exc)


class Checker:
    def __init__(self):
        self.items = []

    def add(self, status, target, name, detail):
        self.items.append({
            "status": status,
            "target": target,
            "check": name,
            "detail": detail,
        })

    def check_services(self):
        for svc in REQ_SERVICES:
            rc, out, _ = run_cmd(["systemctl", "is-active", svc], timeout=5)
            st = out.strip() or "unknown"
            self.add("PASS" if rc == 0 and st == "active" else "FAIL",
                     "host", f"service:{svc}", st)
        for svc in OPT_SERVICES:
            rc, out, _ = run_cmd(["systemctl", "is-active", svc], timeout=5)
            st = out.strip() or "inactive"
            self.add("PASS" if rc == 0 and st == "active" else "WARN",
                     "host", f"service_opt:{svc}", st)

    def check_host_resources(self):
        mem = {}
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    k, v = line.split(":", 1)
                    mem[k.strip()] = int(v.strip().split()[0])  # kB
        except OSError as exc:
            self.add("FAIL", "host", "memory", str(exc))
            return

        avail_mb = mem.get("MemAvailable", 0) // 1024
        total_mb = mem.get("MemTotal", 0) // 1024
        swap_used_mb = (mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) // 1024
        if avail_mb >= 1024:
            st = "PASS"
        elif avail_mb >= 700:
            st = "WARN"
        else:
            st = "FAIL"
        self.add(st, "host", "memory",
                 f"avail={avail_mb}MB/{total_mb}MB swap_used={swap_used_mb}MB")

        try:
            tmp_du = shutil.disk_usage("/tmp")
            tmp_used_mb = tmp_du.used // (1024 * 1024)
            self.add("PASS" if tmp_used_mb < 512 else "WARN",
                     "host", "tmpfs:/tmp", f"used={tmp_used_mb}MB")
        except OSError:
            pass

        try:
            root_du = shutil.disk_usage("/")
            pct = root_du.used * 100.0 / max(1, root_du.total)
            free_gb = root_du.free / (1024 ** 3)
            self.add("PASS" if pct < 85 else ("WARN" if pct < 92 else "FAIL"),
                     "host", "disk:/", f"used={pct:.1f}% free={free_gb:.1f}GB")
        except OSError:
            pass

        temps = []
        for idx in range(8):
            p = f"/sys/class/thermal/thermal_zone{idx}/temp"
            if os.path.exists(p):
                try:
                    with open(p, "r", encoding="utf-8") as fh:
                        temps.append(int(fh.read().strip()) / 1000.0)
                except (OSError, ValueError):
                    pass
        if temps:
            mx = max(temps)
            td_note = ""
            try:
                with open("/run/g98-thermald.json", "r", encoding="utf-8") as fh:
                    td = json.load(fh)
                td_note = f" tier={td.get('tier', '?')}"
            except (OSError, ValueError):
                pass
            self.add("PASS" if mx < 72 else ("WARN" if mx < 82 else "FAIL"),
                     "host", "thermal", f"max={mx:.1f}C{td_note}")

        try:
            with open("/proc/loadavg", "r", encoding="utf-8") as fh:
                la = fh.read().split()[:3]
            l1 = float(la[0])
            self.add("PASS" if l1 < 12 else ("WARN" if l1 < 20 else "FAIL"),
                     "host", "loadavg", " ".join(la))
        except (OSError, ValueError):
            pass

    def check_processes_and_dmesg(self, running_count):
        rc, out, _ = run_cmd(["pgrep", "-fc", "g98-camd.py"], timeout=5)
        cnt = int(out.strip()) if rc in (0, 1) and out.strip().isdigit() else -1
        self.add("PASS" if cnt == 1 else "FAIL", "host", "proc:g98-camd", f"count={cnt}")

        rc_d, out_d, _ = run_cmd(["pgrep", "-fc", r"^python3 /root/netns_dns\.py"], timeout=5)
        rc_e, out_e, _ = run_cmd(["pgrep", "-fc", r"^python3 /root/g98-egress-proxy\.py"], timeout=5)
        dcnt = int(out_d.strip()) if rc_d in (0, 1) and out_d.strip().isdigit() else 0
        ecnt = int(out_e.strip()) if rc_e in (0, 1) and out_e.strip().isdigit() else 0
        tot = dcnt + ecnt
        st = "PASS" if tot == running_count else "WARN"
        self.add(st, "host", "proc:netns_egress",
                 f"total={tot} (direct_dns={dcnt} proxy={ecnt}) expected={running_count}")

        rc, out, _ = run_cmd(["ps", "-eo", "pcpu,comm"], timeout=5)
        if rc == 0:
            prov_cpus = []
            for line in out.splitlines()[1:]:
                parts = line.split(None, 1)
                if len(parts) == 2 and "provider@2.4" in parts[1]:
                    try:
                        prov_cpus.append(float(parts[0]))
                    except ValueError:
                        pass
            mx = max(prov_cpus) if prov_cpus else 0.0
            self.add("PASS" if mx < 25.0 else "WARN",
                     "host", "camera_provider_cpu",
                     f"count={len(prov_cpus)} max={mx:.1f}%")

        rc, out, _ = run_cmd(["dmesg"], timeout=8)
        if rc == 0:
            oom = len(re.findall(r"Out of memory:|Killed process ", out))
            wd = len(re.findall(r"NETDEV WATCHDOG", out))
            iommu = len(re.findall(r"IOMMU.*fault|SMMU.*fault|Unhandled context fault", out, re.I))
            st = "PASS" if (oom == 0 and wd == 0 and iommu == 0) else "WARN"
            self.add(st, "host", "dmesg_faults",
                     f"oom={oom} netdev_watchdog={wd} iommu_fault={iommu}")

    def check_endpoints(self):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8100/state", timeout=5) as r:
                data = json.loads(r.read().decode())
            nodes = data.get("nodes", [])
            n_cnt = len(nodes)
            errs = sum(int(n.get("errors", 0)) for n in nodes if isinstance(n, dict))
            self.add("PASS" if n_cnt >= 10 and errs == 0 else "WARN",
                     "host", "endpoint:camd", f"nodes={n_cnt} errors={errs}")
        except Exception as exc:  # noqa: BLE001
            self.add("FAIL", "host", "endpoint:camd", str(exc))

        try:
            with urllib.request.urlopen("http://127.0.0.1:8099/", timeout=5) as r:
                code = r.status
            self.add("PASS" if code == 200 else "FAIL",
                     "host", "endpoint:dashboard", f"HTTP {code}")
        except Exception as exc:  # noqa: BLE001
            self.add("FAIL", "host", "endpoint:dashboard", str(exc))

        try:
            with urllib.request.urlopen(PUBLIC_HEALTH_URL, timeout=8) as r:
                code = r.status
            self.add("PASS" if code == 200 else "FAIL",
                     "gateway", "endpoint:public_health", f"HTTP {code}")
        except Exception as exc:  # noqa: BLE001
            self.add("FAIL", "gateway", "endpoint:public_health", str(exc))

    def check_containers(self):
        rc, out, _ = run_cmd(
            ["docker", "ps", "--format", "{{.Names}}\t{{.Status}}"], timeout=10
        )
        running = {}
        if rc == 0:
            for line in out.splitlines():
                if "\t" in line:
                    n, s = line.split("\t", 1)
                    running[n.strip()] = s.strip()

        identities = {}
        running_wx = 0
        for name in CONTAINERS:
            if name not in running:
                self.add("FAIL", name, "container", "not running")
                continue
            running_wx += 1
            self.add("PASS", name, "container", running[name])

            cmd = (
                "boot=$(getprop sys.boot_completed); "
                "cams=$(dumpsys media.camera 2>/dev/null | awk '/Number of camera devices:/{s=$0} END{print s}'); "
                "mm=$(pidof com.tencent.mm); "
                "aid=$(settings get secure android_id 2>/dev/null); "
                "ser=$(getprop ro.serialno); "
                "mac=$(cat /sys/class/net/eth0/address 2>/dev/null); "
                "fake=$(dumpsys sensorservice 2>/dev/null | grep -ic 'Fake ' || true); "
                "fmq=$(logcat -d -t 200 2>/dev/null | grep -c 'pointer has become misaligned' || true); "
                "prov=$(md5sum /vendor/bin/hw/android.hardware.camera.provider@2.4-service 2>/dev/null | cut -d' ' -f1); "
                "echo BOOT=$boot; echo CAMS=$cams; echo MM=$mm; "
                "echo AID=$aid; echo SER=$ser; echo MAC=$mac; echo FAKE_SENS=$fake; echo FMQ_ERR=$fmq; echo PROV_MD5=$prov"
            )
            rc, out, err = run_cmd(["docker", "exec", name, "sh", "-c", cmd], timeout=12)
            if rc != 0:
                self.add("FAIL", name, "exec", err.strip() or f"rc={rc}")
                continue
            kv = {}
            for line in out.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    kv[k.strip()] = v.strip().replace("\r", "")

            self.add("PASS" if kv.get("BOOT") == "1" else "FAIL",
                     name, "boot_completed", kv.get("BOOT", ""))

            m_cam = re.search(r"(\d+)\s*$", kv.get("CAMS", ""))
            cam_n = int(m_cam.group(1)) if m_cam else -1
            self.add("PASS" if cam_n == 2 else "FAIL",
                     name, "camera_devices", f"count={cam_n}")

            mm_pid = kv.get("MM", "")
            self.add("PASS" if mm_pid else "WARN",
                     name, "wechat_pid", mm_pid or "not running")

            fake_n = int(kv.get("FAKE_SENS", "0") or "0")
            self.add("PASS" if fake_n == 0 else "FAIL",
                     name, "sensors_real_names", f"fake_matches={fake_n}")

            fmq_n = int(kv.get("FMQ_ERR", "0") or "0")
            self.add("PASS" if fmq_n == 0 else "FAIL",
                     name, "sensors_fmq_aligned", f"misaligned_recent={fmq_n}")

            prov_md5 = kv.get("PROV_MD5", "")
            self.add("PASS" if prov_md5 == "3669358d211bf39fb8143b363b4ff017" else "FAIL",
                     name, "camera_provider_hi_fix", f"md5={prov_md5 or 'missing'}")

            identities[name] = {
                "aid": kv.get("AID", ""),
                "ser": kv.get("SER", ""),
                "mac": kv.get("MAC", ""),
            }

        for field in ("aid", "ser", "mac"):
            by_val = {}
            for name, info in identities.items():
                val = info.get(field, "")
                if val:
                    by_val.setdefault(val, []).append(name)
            dups = {v: ns for v, ns in by_val.items() if len(ns) > 1}
            if dups:
                detail = "; ".join(f"{','.join(ns)}={v}" for v, ns in dups.items())
                self.add("WARN", "fleet", f"unique:{field}", f"duplicate: {detail}")
            else:
                self.add("PASS", "fleet", f"unique:{field}", f"{len(by_val)}/{len(identities)} unique")

        return running_wx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args()

    ts = datetime.datetime.now().isoformat(timespec="seconds")
    chk = Checker()
    chk.check_services()
    chk.check_host_resources()
    running_wx = chk.check_containers()
    chk.check_processes_and_dmesg(running_wx)
    chk.check_endpoints()

    fails = [i for i in chk.items if i["status"] == "FAIL"]
    warns = [i for i in chk.items if i["status"] == "WARN"]
    overall = "FAIL" if fails else ("WARN" if warns else "PASS")

    if args.json:
        print(json.dumps({
            "timestamp": ts,
            "overall": overall,
            "fail_count": len(fails),
            "warn_count": len(warns),
            "checks": chk.items,
        }, ensure_ascii=False, indent=2))
    else:
        print(f"=== G98 HEALTH CHECK [{ts}] overall={overall} fail={len(fails)} warn={len(warns)} ===")
        for it in chk.items:
            print(f"[{it['status']:4s}] {it['target']:8s} {it['check']:24s} {it['detail']}")

    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
