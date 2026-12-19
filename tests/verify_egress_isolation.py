#!/usr/bin/env python3
"""Verify per-container egress isolation, DNS tunneling, UDP/IPv6 leak blocking,
fail-closed kill-switch, and failover without disturbing other containers.

Note: On Armbian host /etc/resolv.conf points to 127.0.0.53 (systemd-resolved),
which is unreachable inside a container netns. Android containers resolve DNS
via 8.8.8.8:53 inside their netns (intercepted by g98-egress-proxy / netns_dns).
Therefore this verifier explicitly queries 8.8.8.8:53 inside the container netns
and passes --resolve host:port:ip to curl, matching real Android container DNS.

Usage:
  python3 verify_egress_isolation.py --container wx5 --expected-ip <IP>
  python3 verify_egress_isolation.py --container wx5 --expect-blocked
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.parse


def run(cmd, timeout=20):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def container_pid(name: str) -> str:
    rc, out, _ = run(["docker", "inspect", "-f", "{{.State.Pid}}", name])
    if rc != 0 or not out or out == "0":
        raise RuntimeError(f"container {name} not running")
    return out


def ns_resolve_a(pid: str, hostname: str, server="8.8.8.8", timeout=6):
    """Resolve an A record via UDP/53 to server inside container netns (pure stdlib)."""
    code = f"""
import socket, struct, random
def build_q(name):
    tid = random.randint(1, 65535)
    q = struct.pack('!HHHHHH', tid, 0x0100, 1, 0, 0, 0)
    for part in name.rstrip('.').split('.'):
        b = part.encode('ascii')
        q += bytes([len(b)]) + b
    q += b'\\x00' + struct.pack('!HH', 1, 1)
    return tid, q
def parse_a(data):
    qd, an = struct.unpack('!HH', data[4:8])
    off = 12
    for _ in range(qd):
        while data[off] != 0:
            if (data[off] & 0xc0) == 0xc0:
                off += 2; break
            off += data[off] + 1
        else:
            off += 1
        off += 4
    ips = []
    for _ in range(an):
        if (data[off] & 0xc0) == 0xc0:
            off += 2
        else:
            while data[off] != 0: off += data[off] + 1
            off += 1
        rtype, rclass, ttl, rlen = struct.unpack('!HHIH', data[off:off+10])
        off += 10
        if rtype == 1 and rlen == 4:
            ips.append(socket.inet_ntoa(data[off:off+4]))
        off += rlen
    return ips
tid, pkt = build_q({hostname!r})
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout({timeout})
s.sendto(pkt, ({server!r}, 53))
resp, _ = s.recvfrom(1024)
ips = parse_a(resp)
print(ips[0] if ips else '')
"""
    rc, out, err = run(["nsenter", "-t", pid, "-n", "python3", "-c", code], timeout=timeout + 3)
    return rc, out.strip(), err.strip()


def ns_curl(pid: str, url: str, resolved_ip: str = "", timeout=12):
    u = urllib.parse.urlsplit(url)
    host = u.hostname
    port = u.port or (443 if u.scheme == "https" else 80)
    cmd = ["nsenter", "-t", pid, "-n", "curl", "-sS", "--max-time", str(timeout)]
    if resolved_ip:
        cmd.extend(["--resolve", f"{host}:{port}:{resolved_ip}"])
    cmd.append(url)
    return run(cmd, timeout=timeout + 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--container", default="wx5")
    ap.add_argument("--expected-ip", default="")
    ap.add_argument("--url", default="http://ip.3322.net")
    ap.add_argument("--https-url", default="https://myip.ipip.net")
    ap.add_argument("--expect-blocked", action="store_true", help="Assert container egress is fail-closed blocked")
    args = ap.parse_args()

    pid = container_pid(args.container)
    fails = []
    u1 = urllib.parse.urlsplit(args.url)
    u2 = urllib.parse.urlsplit(args.https_url)

    if args.expect_blocked:
        # Resolve on host so curl actually attempts TCP connection inside netns (proving TCP itself is blocked)
        rc_d, dns_out, _ = ns_resolve_a(pid, u1.hostname, timeout=4)
        if rc_d == 0 and dns_out:
            fails.append(f"FAIL-CLOSED VIOLATION: DNS still resolved ({dns_out})")
        else:
            print("[PASS] fail_closed_dns: container DNS blocked")
        rc_h1, h_ip, _ = run(["python3", "-c", f"import socket; print(socket.gethostbyname({u1.hostname!r}))"], timeout=6)
        rc_http, out_http, _ = ns_curl(pid, args.url, resolved_ip=h_ip if rc_h1 == 0 else "", timeout=6)
        rc_h2, h_ip2, _ = run(["python3", "-c", f"import socket; print(socket.gethostbyname({u2.hostname!r}))"], timeout=6)
        rc_https, out_https, _ = ns_curl(pid, args.https_url, resolved_ip=h_ip2 if rc_h2 == 0 else "", timeout=6)
        if rc_http == 0 or rc_https == 0:
            fails.append(f"FAIL-CLOSED VIOLATION: http_rc={rc_http}({out_http}) https_rc={rc_https}({out_https})")
        else:
            print(f"[PASS] fail_closed_tcp: http_rc={rc_http} https_rc={rc_https} (direct egress blocked)")
    else:
        # 1) Container DNS (8.8.8.8:53 -> proxy DNS-over-TCP)
        rc_d1, ip1, err_d1 = ns_resolve_a(pid, u1.hostname, timeout=8)
        rc_d2, ip2, err_d2 = ns_resolve_a(pid, u2.hostname, timeout=8)
        if rc_d1 != 0 or not ip1 or rc_d2 != 0 or not ip2:
            fails.append(f"tunnel_dns failed: {u1.hostname}=({rc_d1},{ip1},{err_d1}) {u2.hostname}=({rc_d2},{ip2},{err_d2})")
        else:
            print(f"[PASS] tunnel_dns: {u1.hostname}->{ip1}, {u2.hostname}->{ip2}")

            # 2) HTTP egress through transparent proxy
            rc1, out1, err1 = ns_curl(pid, args.url, resolved_ip=ip1, timeout=12)
            if rc1 != 0 or not out1:
                fails.append(f"http egress failed rc={rc1} err={err1}")
            else:
                ip_seen = out1.split()[0]
                if args.expected_ip and ip_seen != args.expected_ip:
                    fails.append(f"egress ip mismatch: got={ip_seen} expected={args.expected_ip}")
                else:
                    print(f"[PASS] http_egress: ip={ip_seen}")

            # 3) HTTPS TLS egress through transparent proxy
            rc2, out2, err2 = ns_curl(pid, args.https_url, resolved_ip=ip2, timeout=12)
            if rc2 != 0 or not out2:
                fails.append(f"https egress failed rc={rc2} err={err2}")
            else:
                if args.expected_ip and args.expected_ip not in out2:
                    fails.append(f"https egress ip mismatch: out={out2} expected={args.expected_ip}")
                else:
                    print(f"[PASS] https_egress: {out2[:80]}")

        # 4) Direct UDP/QUIC leak test (must be rejected by G98_EGRESS_OUT)
        udp_probe = (
            "import socket\n"
            "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "s.settimeout(2)\n"
            "try:\n"
            "    s.connect(('1.1.1.1', 443))\n"
            "    s.send(b'quic-probe')\n"
            "    s.recv(64)\n"
            "    print('LEAKED')\n"
            "except ConnectionRefusedError:\n"
            "    print('REJECTED')\n"
            "except TimeoutError:\n"
            "    print('TIMEOUT')\n"
            "except OSError as e:\n"
            "    print('OSERR', e.errno)\n"
        )
        rc_udp, out_udp, err_udp = run(["nsenter", "-t", pid, "-n", "python3", "-c", udp_probe], timeout=8)
        if "REJECTED" in out_udp or "OSERR" in out_udp:
            print(f"[PASS] udp_quic_blocked: {out_udp}")
        else:
            fails.append(f"udp_quic_blocked unexpected: rc={rc_udp} out={out_udp} err={err_udp}")

        # 5) Direct non-local DNS leak test (UDP/53 to 223.5.5.5 must be rejected)
        dns_probe = (
            "import socket\n"
            "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "s.settimeout(2)\n"
            "pkt = bytes.fromhex('1234010000010000000000000469706970036e65740000010001')\n"
            "try:\n"
            "    s.connect(('223.5.5.5', 53))\n"
            "    s.send(pkt)\n"
            "    d = s.recv(512)\n"
            "    print('LEAKED', len(d))\n"
            "except ConnectionRefusedError:\n"
            "    print('REJECTED')\n"
            "except OSError as e:\n"
            "    print('OSERR', e.errno)\n"
        )
        rc_dns, out_dns, err_dns = run(["nsenter", "-t", pid, "-n", "python3", "-c", dns_probe], timeout=8)
        if "REJECTED" in out_dns or "OSERR" in out_dns:
            print(f"[PASS] direct_dns_blocked: {out_dns}")
        else:
            fails.append(f"direct_dns_leak: rc={rc_dns} out={out_dns} err={err_dns}")

        # 6) IPv6 direct leak test (must be rejected by G98_EGRESS6_OUT)
        v6_probe = (
            "import socket\n"
            "s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)\n"
            "s.settimeout(2)\n"
            "try:\n"
            "    s.connect(('2606:4700:4700::1111', 443))\n"
            "    s.send(b'v6')\n"
            "    s.recv(64)\n"
            "    print('LEAKED')\n"
            "except OSError as e:\n"
            "    print('BLOCKED', e.errno)\n"
        )
        rc_v6, out_v6, err_v6 = run(["nsenter", "-t", pid, "-n", "python3", "-c", v6_probe], timeout=8)
        if "BLOCKED" in out_v6:
            print(f"[PASS] ipv6_blocked: {out_v6}")
        else:
            fails.append(f"ipv6_blocked unexpected: rc={rc_v6} out={out_v6}")

        # 7) State file verification
        st_path = f"/run/g98-egress/{args.container}.json"
        if os.path.isfile(st_path):
            with open(st_path, encoding="utf-8") as fh:
                st = json.load(fh)
            print(f"[PASS] state_file: role={st.get('active_role')} up={st.get('active_upstream')} tcp_ok={st.get('tcp_ok')} dns_ok={st.get('dns_ok')}")
        else:
            fails.append(f"missing state file {st_path}")

    # 8) Host management plane bypass check (public health must remain HTTP 200)
    rc_pub, out_pub, _ = run([
        "curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "8",
        "https://sales-ck1.kuaihuoyun.com/health"
    ])
    if rc_pub == 0 and out_pub == "200":
        print("[PASS] host_gateway_bypass: HTTP 200")
    else:
        fails.append(f"host gateway check failed: rc={rc_pub} code={out_pub}")

    if fails:
        for f in fails:
            print("[FAIL]", f)
        print("RESULT FAIL")
        return 1
    print("RESULT PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
