#!/usr/bin/env python3
# g98-vmodem.py -- virtual AT modem for AOSP reference-ril (TCP loopback client)
import socket, sys, threading, time, os

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9101
LOG = sys.argv[2] if len(sys.argv) > 2 else "/tmp/g98-vmodem.log"

ICCID = "89860012345678901234"
IMSI = "460001234567890"
IMEI = "861234567890123"
MSISDN = "13800138000"
SPN = "CMCC"
MCCMNC = "46000"

SIM_FILES = {
    0x2FE2: bytes.fromhex("98680021436587092143"),
    0x6F07: bytes.fromhex("08296021014365870921"),
    0x6FAD: bytes.fromhex("00000002"),
    0x6F46: SPN.encode().hex(),
    0x6F40: "0B91883100143800F0",
    0x6F7E: bytes.fromhex("62000A0140F2" + "00" * 5),
    0x6F74: bytes.fromhex("00"),
    0x6F30: bytes.fromhex("00"),
    0x6FB7: bytes.fromhex("00"),
}

def log(msg):
    with open(LOG, "a") as f:
        f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))

def crsm_response(cmd):
    body = cmd[len("AT+CRSM="):]
    parts = [p.strip().strip('"') for p in body.split(",")]
    try:
        fileid = int(parts[1], 16) if len(parts) > 1 else 0
    except ValueError:
        return "\r\n+CME ERROR: 3\r\n"
    content = SIM_FILES.get(fileid)
    if content is None:
        return 'r\n+CRSM: 106,130\r\n\r\nOK\r\n'.replace('r\n','\r\n',1)
    return 'r\n+CRSM: 144,0,"%s"\r\n\r\nOK\r\n'.replace('r\n','\r\n',1) % (
        content.hex().upper() if isinstance(content, bytes) else content.upper())

def respond(cmd):
    if cmd in ("AT", "ATQ0V1", "ATE0Q0V1", "ATE0", "ATQ0", "ATV1", "ATE1"):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CTEC?"):
        return "\r\n+CTEC: 4,1f\r\n\r\nOK\r\n"
    if cmd.startswith("AT+CTEC="):
        return "\r\n+CTEC: 0,1,4\r\n\r\nOK\r\n"
    if cmd.startswith("AT+CTEC"):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CFUN?"):
        return "\r\n+CFUN: 1\r\n\r\nOK\r\n"
    if cmd.startswith("AT+CFUN="):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CPIN?"):
        return "\r\n+CPIN: READY\r\n\r\nOK\r\n"
    if cmd.startswith("AT+CPIN="):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CSQ"):
        return "\r\n+CSQ: 24,99,0,0,0,0,0,24,60,15,150,10,0,0\r\n\r\nOK\r\n"
    if cmd.startswith("AT+COPS=3,0;+COPS?"):
        return ('\r\n+COPS: 0,0,"CHINA MOBILE"\r\n'
                '+COPS: 0,1,"CMCC"\r\n'
                '+COPS: 0,2,"46000"\r\n\r\nOK\r\n')
    if cmd.startswith("AT+COPS?"):
        return '\r\n+COPS: 0,0,"CHINA MOBILE",7\r\n\r\nOK\r\n'
    if cmd.startswith("AT+COPS="):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CREG?"):
        return '\r\n+CREG: 2,1,"0A21","00C3A3F5",7\r\n\r\nOK\r\n'
    if cmd.startswith("AT+CREG="):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CGREG?"):
        return '\r\n+CGREG: 1,1,"0A21","00C3A3F5",e\r\n\r\nOK\r\n'
    if cmd.startswith("AT+CGREG="):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CEREG?"):
        return '\r\n+CEREG: 1,1,"0A21","00C3A3F5",7\r\n\r\nOK\r\n'
    if cmd.startswith("AT+CEREG="):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CGSN"):
        return "\r\n%s\r\n\r\nOK\r\n" % IMEI
    if cmd.startswith("AT+CIMI"):
        return "\r\n%s\r\n\r\nOK\r\n" % IMSI
    if cmd.startswith("AT+CRSM="):
        return crsm_response(cmd)
    if cmd.startswith("AT+CGDCONT"):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CGACT"):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CGEREP") or cmd.startswith("AT+CNMI") or cmd.startswith("AT+CMGF"):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CLCC"):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CPMS"):
        return '\r\n+CPMS: 0,50,0,50,0,50\r\n\r\nOK\r\n'
    if cmd.startswith("AT+CMGL") or cmd.startswith("AT+CMGD"):
        return "\r\nOK\r\n"
    if cmd.startswith("AT+CSMS"):
        return "\r\n+CSMS: 1,1,1\r\n\r\nOK\r\n"
    if cmd.startswith("AT+CSCA") or cmd.startswith("AT+CSMP"):
        return "\r\nOK\r\n"
    for pfx in ("AT+CCWA", "AT+CMOD", "AT+CMUT", "AT+CSSN", "AT+COLP", "AT+CSCS",
                "AT+CUSD", "AT+CHLD", "AT+CLIP", "AT+VRMP", "AT+W", "AT+C", "ATS0=", "ATS"):
        if cmd.startswith(pfx):
            return "\r\nOK\r\n"
    log("UNKNOWN %s" % cmd)
    return "\r\nOK\r\n"

def handle(conn, addr):
    log("CONNECTED %s" % (addr,))
    buf = b""
    conn.sendall(b"\r\n")
    while True:
        try:
            data = conn.recv(4096)
        except Exception:
            break
        if not data:
            break
        buf += data
        while True:
            idx = min([i for i in (buf.find(b"\r"), buf.find(b"\n"), buf.find(b"\0")) if i >= 0], default=-1)
            if idx < 0:
                break
            line, buf = buf[:idx], buf[idx + 1:]
            cmd = line.strip().decode("utf-8", "replace")
            if not cmd:
                continue
            log("RX %s" % cmd)
            resp = respond(cmd)
            if resp is None:
                continue
            try:
                conn.sendall(resp.encode())
                log("TX %r" % resp)
            except Exception:
                return
            if cmd.startswith("AT+CFUN=1"):
                for u in (b"\r\n+CPIN: READY\r\n",):
                    time.sleep(0.3)
                    try:
                        conn.sendall(u)
                    except Exception:
                        return
    log("DISCONNECTED")
    conn.close()

def main():
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(8)
    log("listening on 127.0.0.1:%d" % PORT)
    while True:
        c, a = srv.accept()
        threading.Thread(target=handle, args=(c, a), daemon=True).start()

if __name__ == "__main__":
    main()
