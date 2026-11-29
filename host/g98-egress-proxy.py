#!/usr/bin/env python3
"""Per-container transparent egress proxy (TCP + DNS over upstream HTTP CONNECT or SOCKS5).

Designed to run INSIDE a container network namespace via:
  nsenter -t <container_pid> -n python3 /root/g98-egress-proxy.py \
    --container wx1 --listen 127.0.0.1:19000 --dns-listen 0.0.0.0:53 \
    --upstream socks5://172.17.0.1:18082 --dns-upstream 223.5.5.5:53

Key security & fail-closed properties:
- Every upstream socket sets SO_MARK (default 0x200000) so iptables OUTPUT rules
  exempt only this daemon's upstream connections and REJECT/DROP all direct container
  egress (TCP/UDP/IPv6). If the upstream proxy dies, container traffic fails closed
  instead of silently falling back to host direct egress.
- Supports primary + optional backup upstream (automatic failover on dial failure,
  logging every state transition and periodic state telemetry).
- Supports socks5://[user:pass@]host:port and http://[user:pass@]host:port.
- DNS queries (UDP/53 inside netns) are tunneled via DNS-over-TCP through the
  same upstream proxy so DNS resolution cannot leak via host direct network.
"""

import argparse
import asyncio
import base64
import ipaddress
import json
import os
import signal
import socket
import struct
import sys
import time
import urllib.parse

SO_ORIGINAL_DST = 80
SO_MARK = 36
DEFAULT_MARK = 0x200000


def parse_proxy_url(raw: str):
    raw = (raw or "").strip()
    if not raw or raw in ("-", "none", "direct"):
        return None
    if "://" not in raw:
        raw = "http://" + raw
    u = urllib.parse.urlsplit(raw)
    scheme = (u.scheme or "").lower()
    if scheme not in ("http", "socks5", "socks5h"):
        raise ValueError(f"unsupported proxy scheme: {scheme}")
    if not u.hostname or not u.port:
        raise ValueError(f"proxy url missing host/port: {raw}")
    return {
        "raw": raw,
        "scheme": "socks5" if scheme.startswith("socks5") else "http",
        "host": u.hostname,
        "port": int(u.port),
        "user": urllib.parse.unquote(u.username) if u.username is not None else None,
        "password": urllib.parse.unquote(u.password) if u.password is not None else None,
        "redacted": f"{scheme}://{u.hostname}:{u.port}",
    }


def parse_host_port(spec: str, default_port: int):
    spec = spec.strip()
    if ":" in spec:
        h, p = spec.rsplit(":", 1)
        return h, int(p)
    return spec, default_port


def get_original_dst(sock: socket.socket):
    raw = sock.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
    port = struct.unpack("!H", raw[2:4])[0]
    ip = socket.inet_ntoa(raw[4:8])
    return ip, port


class EgressProxy:
    def __init__(self, args):
        self.container = args.container
        self.listen_host, self.listen_port = parse_host_port(args.listen, 19000)
        self.dns_host, self.dns_port = parse_host_port(args.dns_listen, 53)
        self.dns_up_host, self.dns_up_port = parse_host_port(args.dns_upstream, 53)
        self.mark = int(args.mark, 0)
        self.timeout = float(args.timeout)
        self.upstreams = []
        p1 = parse_proxy_url(args.upstream)
        if not p1:
            raise ValueError("primary --upstream is required")
        self.upstreams.append(("primary", p1))
        if args.backup:
            p2 = parse_proxy_url(args.backup)
            if p2:
                self.upstreams.append(("backup", p2))
        self.active_idx = 0
        self.fail_streak = 0
        self.state_file = args.state_file
        self.tcp_ok = 0
        self.tcp_fail = 0
        self.dns_ok = 0
        self.dns_fail = 0
        self.last_error = ""
        self.last_switch_ts = 0.0
        self.started_ts = time.time()
        self.exclude = [
            ipaddress.ip_network(n)
            for n in (args.exclude or ["127.0.0.0/8", "172.17.0.0/16", "169.254.0.0/16", "224.0.0.0/4"])
        ]

    def log(self, *parts):
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        print(f"{ts} [{self.container}]", *parts, file=sys.stderr, flush=True)

    def write_state(self):
        if not self.state_file:
            return
        role, up = self.upstreams[self.active_idx]
        payload = {
            "container": self.container,
            "pid": os.getpid(),
            "started_ts": int(self.started_ts),
            "updated_ts": int(time.time()),
            "active_role": role,
            "active_upstream": up["redacted"],
            "upstreams": [{"role": r, "url": u["redacted"]} for r, u in self.upstreams],
            "dns_upstream": f"{self.dns_up_host}:{self.dns_up_port}",
            "mark": hex(self.mark),
            "tcp_ok": self.tcp_ok,
            "tcp_fail": self.tcp_fail,
            "dns_ok": self.dns_ok,
            "dns_fail": self.dns_fail,
            "fail_streak": self.fail_streak,
            "last_error": self.last_error,
        }
        tmp = self.state_file + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def is_excluded(self, ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return True
        return any(addr in net for net in self.exclude)

    async def _connect_marked(self, host: str, port: int):
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
        if not infos:
            raise OSError(f"cannot resolve {host}:{port}")
        family, stype, proto, _, sockaddr = infos[0]
        sock = socket.socket(family, stype, proto)
        sock.setblocking(False)
        try:
            sock.setsockopt(socket.SOL_SOCKET, SO_MARK, self.mark)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            await asyncio.wait_for(loop.sock_connect(sock, sockaddr), timeout=self.timeout)
            return await asyncio.open_connection(sock=sock)
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    async def _dial_via_upstream(self, up: dict, dst_ip: str, dst_port: int):
        r, w = await self._connect_marked(up["host"], up["port"])
        try:
            if up["scheme"] == "socks5":
                if up["user"] is not None:
                    w.write(b"\x05\x02\x00\x02")
                else:
                    w.write(b"\x05\x01\x00")
                await w.drain()
                ver, method = await asyncio.wait_for(r.readexactly(2), timeout=self.timeout)
                if ver != 5 or method == 0xFF:
                    raise OSError(f"socks5 auth method rejected: {method}")
                if method == 0x02:
                    ub = (up["user"] or "").encode("utf-8")
                    pb = (up["password"] or "").encode("utf-8")
                    w.write(bytes([1, len(ub)]) + ub + bytes([len(pb)]) + pb)
                    await w.drain()
                    _, status = await asyncio.wait_for(r.readexactly(2), timeout=self.timeout)
                    if status != 0:
                        raise OSError(f"socks5 auth failed: {status}")
                w.write(b"\x05\x01\x00\x01" + socket.inet_aton(dst_ip) + struct.pack("!H", dst_port))
                await w.drain()
                head = await asyncio.wait_for(r.readexactly(4), timeout=self.timeout)
                if head[0] != 5 or head[1] != 0:
                    raise OSError(f"socks5 connect failed rep={head[1]}")
                atyp = head[3]
                if atyp == 1:
                    await asyncio.wait_for(r.readexactly(6), timeout=self.timeout)
                elif atyp == 3:
                    ln = (await asyncio.wait_for(r.readexactly(1), timeout=self.timeout))[0]
                    await asyncio.wait_for(r.readexactly(ln + 2), timeout=self.timeout)
                elif atyp == 4:
                    await asyncio.wait_for(r.readexactly(18), timeout=self.timeout)
                return r, w
            else:
                lines = [
                    f"CONNECT {dst_ip}:{dst_port} HTTP/1.1",
                    f"Host: {dst_ip}:{dst_port}",
                    "Proxy-Connection: keep-alive",
                ]
                if up["user"] is not None:
                    tok = base64.b64encode(f"{up['user']}:{up['password'] or ''}".encode("utf-8")).decode("ascii")
                    lines.append(f"Proxy-Authorization: Basic {tok}")
                req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
                w.write(req)
                await w.drain()
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=self.timeout)
                first = head.split(b"\r\n", 1)[0]
                if b" 200 " not in first:
                    raise OSError(f"HTTP CONNECT rejected: {first.decode('latin-1', 'replace')}")
                return r, w
        except Exception:
            w.close()
            try:
                await w.wait_closed()
            except Exception:
                pass
            raise

    async def dial(self, dst_ip: str, dst_port: int):
        order = [self.active_idx] + [i for i in range(len(self.upstreams)) if i != self.active_idx]
        last_exc = None
        for idx in order:
            role, up = self.upstreams[idx]
            try:
                rw = await self._dial_via_upstream(up, dst_ip, dst_port)
                if idx != self.active_idx:
                    old_role, old_up = self.upstreams[self.active_idx]
                    self.active_idx = idx
                    self.last_switch_ts = time.time()
                    self.log(f"FAILOVER {old_role}({old_up['redacted']}) -> {role}({up['redacted']})")
                    self.write_state()
                self.fail_streak = 0
                return rw
            except Exception as exc:
                last_exc = exc
                self.last_error = f"{role}({up['redacted']}): {exc}"
        self.fail_streak += 1
        raise last_exc or OSError("all upstreams failed")

    async def _pipe(self, src: asyncio.StreamReader, dst: asyncio.StreamWriter):
        try:
            while True:
                data = await src.read(65536)
                if not data:
                    break
                dst.write(data)
                await dst.drain()
        except Exception:
            pass
        finally:
            try:
                if dst.can_write_eof():
                    dst.write_eof()
            except Exception:
                pass

    async def handle_tcp(self, cr: asyncio.StreamReader, cw: asyncio.StreamWriter):
        sock = cw.get_extra_info("socket")
        uw = None
        try:
            dst_ip, dst_port = get_original_dst(sock)
            if self.is_excluded(dst_ip):
                ur, uw = await self._connect_marked(dst_ip, dst_port)
            else:
                ur, uw = await self.dial(dst_ip, dst_port)
            self.tcp_ok += 1
            await asyncio.gather(self._pipe(cr, uw), self._pipe(ur, cw))
        except Exception as exc:
            self.tcp_fail += 1
            if self.tcp_fail <= 5 or self.tcp_fail % 20 == 0:
                self.log("tcp error:", exc)
        finally:
            for w in (cw, uw):
                if w is not None:
                    try:
                        w.close()
                    except Exception:
                        pass

    async def handle_dns_query(self, transport, data: bytes, addr):
        uw = None
        try:
            ur, uw = await self.dial(self.dns_up_host, self.dns_up_port)
            uw.write(struct.pack("!H", len(data)) + data)
            await uw.drain()
            raw_len = await asyncio.wait_for(ur.readexactly(2), timeout=self.timeout)
            msg_len = struct.unpack("!H", raw_len)[0]
            resp = await asyncio.wait_for(ur.readexactly(msg_len), timeout=self.timeout)
            transport.sendto(resp, addr)
            self.dns_ok += 1
        except Exception as exc:
            self.dns_fail += 1
            if self.dns_fail <= 5 or self.dns_fail % 20 == 0:
                self.log("dns error:", exc)
        finally:
            if uw is not None:
                try:
                    uw.close()
                except Exception:
                    pass

    async def run(self):
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass

        tcp_srv = await asyncio.start_server(
            self.handle_tcp, host=self.listen_host, port=self.listen_port, reuse_address=True
        )

        proxy = self

        class DnsProto(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.transport = transport

            def datagram_received(self, data, addr):
                asyncio.create_task(proxy.handle_dns_query(self.transport, data, addr))

        dns_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        dns_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        dns_sock.bind((self.dns_host, self.dns_port))
        dns_sock.setblocking(False)
        dns_transport, _ = await loop.create_datagram_endpoint(
            DnsProto, sock=dns_sock
        )
        role, up = self.upstreams[self.active_idx]
        self.log(
            f"ready tcp={self.listen_host}:{self.listen_port} dns={self.dns_host}:{self.dns_port} "
            f"upstream={role}:{up['redacted']} mark={hex(self.mark)}"
        )
        self.write_state()

        async def state_loop():
            while not stop.is_set():
                await asyncio.sleep(5)
                self.write_state()

        st_task = asyncio.create_task(state_loop())
        await stop.wait()
        st_task.cancel()
        tcp_srv.close()
        dns_transport.close()
        self.write_state()


def main():
    ap = argparse.ArgumentParser(description="G98 fail-closed per-container transparent egress proxy")
    ap.add_argument("--container", required=True)
    ap.add_argument("--listen", default="127.0.0.1:19000")
    ap.add_argument("--dns-listen", default="0.0.0.0:53")
    ap.add_argument("--upstream", required=True, help="Primary upstream: socks5://... or http://...")
    ap.add_argument("--backup", default="", help="Optional backup upstream")
    ap.add_argument("--dns-upstream", default="223.5.5.5:53")
    ap.add_argument("--mark", default=hex(DEFAULT_MARK))
    ap.add_argument("--timeout", type=float, default=12.0)
    ap.add_argument("--state-file", default="")
    ap.add_argument("--exclude", action="append", default=[])
    args = ap.parse_args()
    asyncio.run(EgressProxy(args).run())


if __name__ == "__main__":
    main()
