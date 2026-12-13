#!/usr/bin/env python3
"""G98 云手机标准运维接口（供 XSHHR 后端经受限反向隧道安全对接）

鉴权: 请求头 X-Cloudphone-Token 必须匹配 /etc/g98/cloudphone.token
监听: 127.0.0.1:8098 (默认可由环境变量 G98_API_BIND / G98_API_PORT 覆盖)
日志: /var/log/g98-api.log
版本: 2.0 (支持安全启停+网络/相机自恢复、一次性远程门户链接、Agent 诊断/预置、只读体检)
"""
import hmac
import http.client
import json
import os
import re
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

BIND_HOST = os.environ.get("G98_API_BIND", "0.0.0.0")
PORT = int(os.environ.get("G98_API_PORT", "8098"))
DASHBOARD_PORT = int(os.environ.get("G98_DASHBOARD_PORT", "8099"))
TOKEN_FILE = "/etc/g98/cloudphone.token"
TUNNEL_ENV_FILE = "/etc/g98/backend-tunnel.env"
LOG_PATH = "/var/log/g98-api.log"
AGENT_PKG = "com.salespartner.workphone.agent"
PROBE_PKG = "com.salespartner.workphone.wechatprobe"
WECHAT_PKG = "com.tencent.mm"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
WX_RE = re.compile(r"^wx([0-9]+)$")
CRED_RE = re.compile(r"^[A-Za-z0-9_.:-]{4,128}$")
URL_RE = re.compile(r"^https?://[A-Za-z0-9._:/?&=%+-]{4,256}$")
VIDEO_NODE_RE = re.compile(r"^/dev/video[0-9]{1,2}$")
AGENT_DATA = "/data/data/" + AGENT_PKG
API_VERSION = "2.0"

TRACKED_SERVICES = (
    "g98-api",
    "g98-camd",
    "g98-dashboard",
    "g98-backend-tunnel",
    "g98-cam-tunnel",
    "g98-netup",
    "g98-mediamtx",
)


def read_env_file(path):
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return data


def board_id():
    env = read_env_file(TUNNEL_ENV_FILE)
    return os.environ.get("G98_BOARD_ID") or env.get("G98_BOARD_ID") or os.uname().nodename


def api_token():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def log(line):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S") + " " + line + "\n")
    except OSError:
        pass


def sh(args, timeout=25):
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as e:
        return 127, "", str(e)


def shb(args, timeout=40):
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 124, b"", "timeout"
    except OSError as e:
        return 127, b"", str(e)


def dexec(name, cmd, timeout=25):
    return sh(["docker", "exec", name, "sh", "-c", cmd], timeout=timeout)


def camera_nodes_for(name):
    m = WX_RE.match(name)
    if not m:
        return None, None
    n = int(m.group(1))
    bp = 20 + 2 * (n - 1)
    return f"/dev/video{bp}", f"/dev/video{bp + 1}"


def list_containers():
    rc, out, _ = sh(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.State}}\t{{.Image}}\t{{.Status}}\t{{.ID}}"])
    if rc != 0:
        return []
    rows = []
    for line in out.splitlines():
        f = line.split("\t")
        if len(f) < 4:
            continue
        if "redroid" not in f[2]:
            continue
        bp, fp = camera_nodes_for(f[0])
        row = {
            "name": f[0],
            "state": f[1],
            "image": f[2],
            "uptime": f[3],
            "container_id": f[4] if len(f) > 4 else None,
        }
        if bp:
            row["camera_nodes"] = [bp, fp]
        rows.append(row)
    rows.sort(key=lambda r: r["name"])
    return rows


def container_info(name):
    rc, out, _ = sh([
        "docker", "inspect", name, "--format",
        "{{.State.Status}}|{{.State.Running}}|{{.State.StartedAt}}|{{.Config.Image}}|{{.Image}}|{{.HostConfig.Binds}}",
    ])
    if rc != 0:
        return None
    parts = out.strip().split("|")
    j = {
        "name": name,
        "status": parts[0],
        "running": parts[1] == "true",
        "started_at": parts[2],
        "image": parts[3] if len(parts) > 3 else "",
        "image_id": parts[4] if len(parts) > 4 else "",
        "binds": parts[5] if len(parts) > 5 else "",
    }
    j["data_dir"] = ""
    if len(parts) > 5:
        raw = parts[5].strip().strip("[]")
        for item in raw.split(" "):
            item = item.strip().strip(",")
            if ":" not in item:
                continue
            src, dst = item.split(":", 1)
            if dst == "/data":
                j["data_dir"] = src
                break
            if not j["data_dir"] and src.startswith("/srv/"):
                j["data_dir"] = src
    bp, fp = camera_nodes_for(name)
    if bp:
        j["camera_nodes"] = [bp, fp]
    if j["running"]:
        rc2, out2, _ = sh(
            ["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}", name],
            timeout=15,
        )
        if rc2 == 0 and out2.strip():
            s = out2.strip().split("|")
            j["cpu"] = s[0]
            j["mem"] = s[1] if len(s) > 1 else ""
            j["mem_percent"] = s[2] if len(s) > 2 else ""
    return j


# 微信登录界面（出现这些 Activity 表示停在登录/注册流程，一定未登录）
WECHAT_LOGIN_UI_TOKENS = (
    "LoginPasswordUI", "LoginUI", "LoginSmsUI", "LoginByMobileUI",
    "LoginSelectAccountUI", "LoginIndepPass", "AccountAuthenticatingUI",
    "RegByMobile", "RegSetInfoUI", "RegByMobileSetPwdUI",
)


def wechat_state(name):
    """微信真实登录状态。

    历史实现只看 auth_info_key_prefs.xml 是否存在，这个文件在登出/掉线后仍会留在
    磁盘上（_auth_key 被清空），导致“手机没登录但状态显示已登录”。现在改为同时判定：
      1) 微信进程是否在跑；
      2) auth_info_key_prefs.xml 里的 _auth_key 是否非空（登录凭据实际存在）；
      3) 前台 Activity 是否仍是登录/注册界面。
    """
    st = {
        "package": WECHAT_PKG,
        "version": None,
        "logged_in": False,
        "state": "unknown",
        "top_activity": None,
        "auth_key_present": False,
        "processes": [],
    }
    rc, out, _ = dexec(name, "dumpsys package %s | grep -m1 versionName" % WECHAT_PKG)
    if rc == 0 and "=" in out:
        st["version"] = out.strip().split("=", 1)[1]

    # 登录凭据：文件存在不代表登录，必须 _auth_key 非空
    rc, prefs, _ = dexec(
        name, "cat /data/data/%s/shared_prefs/auth_info_key_prefs.xml 2>/dev/null" % WECHAT_PKG
    )
    has_file = rc == 0 and "<map" in (prefs or "")
    m = re.search(r'<string name="_auth_key">([^<]*)</string>', prefs or "")
    auth_key = (m.group(1).strip() if m else "")
    st["auth_key_present"] = bool(auth_key)
    if not has_file:
        st["auth_key_present"] = False

    rc, out, _ = dexec(name, "dumpsys activity activities | grep -m1 topResumedActivity")
    if rc == 0 and out.strip():
        mm = re.search(r"ActivityRecord\{\S+ u0 ([\w./$]+)", out) or re.search(r"u0 ([\w./$]+)", out)
        st["top_activity"] = mm.group(1) if mm else out.strip()[:120]

    rc, out, _ = dexec(name, "ps -A -o NAME 2>/dev/null || ps -A")
    if rc == 0:
        st["processes"] = sorted({l.strip().split()[-1] for l in out.splitlines() if WECHAT_PKG in l})

    running = bool(st["processes"])
    login_ui = bool(st["top_activity"]) and any(
        tok in st["top_activity"] for tok in WECHAT_LOGIN_UI_TOKENS
    )
    st["login_ui"] = login_ui

    if not running:
        st["logged_in"] = False
        st["state"] = "not_running"
    elif login_ui:
        st["logged_in"] = False
        st["state"] = "login_ui"
    elif st["auth_key_present"]:
        st["logged_in"] = True
        st["state"] = "logged_in"
    else:
        st["logged_in"] = False
        st["state"] = "logged_out"
    return st


def camera_state(name):
    st = {"nodes_prop": None, "devices": 0, "active_clients": 0}
    rc, out, _ = dexec(name, "getprop vendor.camera.mtk_cam.nodes")
    if rc == 0:
        st["nodes_prop"] = out.strip() or None
    rc, out, _ = dexec(name, "dumpsys media.camera 2>/dev/null | awk '/Device [0-9]+ is|Active Camera Clients/{if(n<12){print;n++}}'")
    if rc == 0:
        st["devices"] = len(re.findall(r"Device [0-9]+ is", out))
        st["open_devices"] = len(re.findall(r"Device [0-9]+ is open", out))
    return st


def agent_state(name):
    st = {
        "package": AGENT_PKG,
        "enrolled": False,
        "device_id": None,
        "credential_id": None,
        "api_base": None,
        "agent_version": None,
        "agent_version_code": None,
        "probe_version": None,
        "probe_version_code": None,
        "rt_mode": "unknown",
        "rt_boot": None,
        "state": None,
    }
    rc, out, _ = dexec(name, "cat %s/shared_prefs/workphone_device_identity.xml 2>/dev/null" % AGENT_DATA)
    if rc == 0:
        m = re.search(r"wpdev_[0-9a-f]{8,}", out)
        st["device_id"] = m.group(0) if m else None
    rc, out, _ = dexec(name, "cat %s/shared_prefs/workphone_native_v4_enrollment.xml 2>/dev/null" % AGENT_DATA)
    if rc == 0:
        m = re.search(r"wpcred_[0-9a-zA-Z_-]{8,}", out)
        st["credential_id"] = m.group(0) if m else None
        m = re.search(r'name="api_base">([^<]+)<', out)
        st["api_base"] = m.group(1) if m else None
        st["enrolled"] = bool(st["credential_id"] and st["device_id"])
    for pkg, vkey, ckey in (
        (AGENT_PKG, "agent_version", "agent_version_code"),
        (PROBE_PKG, "probe_version", "probe_version_code"),
    ):
        rc, out, _ = dexec(name, "dumpsys package %s | grep -E 'versionName=|versionCode=' | head -4" % pkg)
        if rc == 0:
            mv = re.search(r"versionName=([^\s]+)", out)
            mc = re.search(r"versionCode=([0-9]+)", out)
            if mv:
                st[vkey] = mv.group(1)
            if mc:
                st[ckey] = int(mc.group(1))
    rc, out, _ = dexec(
        name,
        "if [ -f /system_ext/etc/salespartner/rt.dex ]; then echo pure_rt_v2; "
        "elif [ -f /system/lib64/libsalespartner_rt.so ]; then echo legacy_rt_v1; else echo none; fi",
    )
    if rc == 0 and out.strip():
        st["rt_mode"] = out.strip()
    rc, out, _ = dexec(
        name,
        "logcat -d -v brief -t 500 2>/dev/null | grep -E 'SalesPartner-HookRuntime|rt_status=' | tail -2",
    )
    if rc == 0 and out.strip():
        st["rt_boot"] = out.strip().splitlines()[-1][:240]
    rc, out, _ = dexec(name, "logcat -d -v brief -t 400 2>/dev/null | grep -E 'from=|to=|probe_state' | tail -2")
    raw = out.strip().replace("\n", " | ")[:300] if rc == 0 else ""
    if not st["enrolled"]:
        st["state"] = "not_enrolled"
    elif raw:
        st["state"] = raw
    else:
        st["state"] = "no_recent_log"
    st["state_source"] = "logcat" if raw else "derived"
    return st


def wait_boot_completed(name, timeout_sec=45):
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        rc, out, _ = dexec(name, "getprop sys.boot_completed", timeout=6)
        if rc == 0 and out.strip() == "1":
            return True
        time.sleep(1.5)
    return False


def _adopt_camera_for_unlocked(name):
    bp, fp = camera_nodes_for(name)
    if not bp:
        return {"ok": False, "reason": "no_camera_node_mapping"}
    secure = False
    try:
        with open("/etc/g98/v4l2-secure-nodes", encoding="utf-8") as f:
            secure = name in {line.strip() for line in f}
    except FileNotFoundError:
        pass
    except OSError:
        return {"ok": False, "reason": "secure_list_unreadable"}
    if not secure:
        try:
            for node in (bp, fp):
                st = os.stat(node)
                if st.st_uid == 0 and st.st_gid == 1006 and (st.st_mode & 0o777) == 0o660:
                    return {"ok": False, "reason": "secure_list_required_for_hardened_node"}
        except OSError:
            return {"ok": False, "reason": "video_node_stat_failed"}
    gid, mode = ("1006", "660") if secure else ("44", "666")
    operations = []
    operations.append(sh(["chown", "0:" + gid, bp, fp], timeout=5)[0])
    operations.append(sh(["chmod", mode, bp, fp], timeout=5)[0])
    operations.append(dexec(name, f"setprop vendor.camera.mtk_cam.nodes {bp},{fp}", timeout=10)[0])
    operations.append(dexec(name, f"chown 0:{gid} {bp} {fp}; chmod {mode} {bp} {fp}", timeout=10)[0])
    dexec(name, "am force-stop com.android.camera2", timeout=10)
    operations.append(dexec(name, "setprop ctl.restart vendor.camera-provider-2-4-legacy", timeout=10)[0])
    time.sleep(2.0)
    operations.append(dexec(name, "setprop ctl.restart cameraserver", timeout=10)[0])
    cam = {}
    for _ in range(30):
        time.sleep(1.0)
        cam = camera_state(name)
        if cam.get("devices", 0) == 2:
            break
    modes = sh(["stat", "-c", "%u:%g:%a", bp, fp], timeout=5)[1].split()
    expected = "0:" + gid + ":" + mode
    prop = dexec(name, "getprop vendor.camera.mtk_cam.nodes", timeout=10)[1].strip()
    ok = all(rc == 0 for rc in operations) and cam.get("devices", 0) == 2 and modes == [expected, expected] and prop == bp + "," + fp
    return {"ok": ok, "operations_ok": all(rc == 0 for rc in operations), "secure": secure, "nodes": [bp, fp], "devices": cam.get("devices", 0), "modes": modes, "property": prop}


SECURE_LIST_LOCK_PATH = "/run/g98-v4l2-secure-nodes.lock"
SECURE_LIST_LOCK_TIMEOUT = float(os.environ.get("G98_V4L2_LOCK_TIMEOUT", "30"))


def adopt_camera_for(name, lock_timeout=None):
    """Serialize secure-list reads and all resulting node writes with rollback/prep/adopt."""
    import errno
    import fcntl
    timeout = SECURE_LIST_LOCK_TIMEOUT if lock_timeout is None else max(0.0, float(lock_timeout))
    deadline = time.monotonic() + timeout
    try:
        with open(SECURE_LIST_LOCK_PATH, "a+b") as lock:
            fd = lock.fileno()
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                        raise
                    if time.monotonic() >= deadline:
                        return {
                            "ok": False,
                            "reason": "secure_list_lock_timeout",
                            "timeout_sec": timeout,
                        }
                    time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
            return _adopt_camera_for_unlocked(name)
    except OSError as exc:
        return {"ok": False, "reason": "secure_list_lock_failed", "detail": str(exc)[:160]}


def restore_net_for(name):
    if not os.path.isfile("/root/g98-netup.sh"):
        return {"ok": False, "reason": "g98-netup.sh_missing"}
    rc, out, err = sh(["/bin/bash", "/root/g98-netup.sh", name], timeout=25)
    return {"ok": rc == 0, "exit_code": rc, "detail": (out + err).strip()[-200:]}


def wake_screen_for(name):
    rc, _, err = dexec(name, "input keyevent 224; svc power stayon true", timeout=10)
    return {"ok": rc == 0, "detail": err.strip()[-120:]}


def mint_portal_link(name, node=None, facing="environment", include_png=False):
    if not node:
        bp, _ = camera_nodes_for(name)
        node = bp or "/dev/video20"
    if not VIDEO_NODE_RE.match(node):
        return 400, {"error": "bad_node", "detail": node}
    if facing not in ("environment", "user"):
        facing = "environment"
    qs = urlencode({"name": name, "node": node, "facing": facing})
    conn = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", DASHBOARD_PORT, timeout=15)
        conn.request("GET", f"/api/cam/qr?{qs}", headers={"Cookie": f"g98k={api_token()}"})
        resp = conn.getresponse()
        raw = resp.read()
        data = json.loads(raw.decode("utf-8", "replace"))
        if resp.status != 200 or not data.get("ok"):
            return resp.status if resp.status >= 400 else 502, {
                "error": "portal_mint_failed",
                "detail": data,
            }
        out = {
            "ok": True,
            "instance": name,
            "board_id": board_id(),
            "url": data.get("url"),
            "expires_in": data.get("expires_in", 300),
            "node": data.get("node", node),
            "facing": data.get("facing", facing),
        }
        if include_png and data.get("png"):
            out["png"] = data["png"]
        return 200, out
    except Exception as e:
        return 502, {"error": "dashboard_unreachable", "detail": str(e)}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def services_status():
    res = {}
    for svc in TRACKED_SERVICES:
        rc, out, _ = sh(["systemctl", "is-active", f"{svc}.service"], timeout=5)
        res[svc] = out.strip() or ("active" if rc == 0 else "unknown")
    return res


class H(BaseHTTPRequestHandler):
    server_version = "g98-cloudphone/" + API_VERSION

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _err(self, code, msg, detail=None):
        self._json({"error": msg, "detail": detail}, code)

    def _auth(self):
        want = api_token()
        if not want:
            self._err(503, "token_not_configured")
            return False
        got = self.headers.get("X-Cloudphone-Token", "")
        if not hmac_compare(got, want):
            self._err(401, "unauthorized")
            return False
        return True

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1024 * 1024:
                return None, "payload_too_large"
            body = self.rfile.read(n) if n else b""
            return (json.loads(body.decode("utf-8")) if body else {}), None
        except Exception as e:
            return None, str(e)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path.rstrip("/") or "/"
        if p == "/health":
            return self._json({
                "ok": True,
                "service": "g98-cloudphone-api",
                "version": API_VERSION,
                "board_id": board_id(),
                "ts": int(time.time()),
            })
        if not self._auth():
            return
        log("GET " + u.path)
        if p == "/api/v1/board":
            return self._board()
        if p == "/api/v1/health/check":
            return self._health_check()
        if p == "/api/v1/instances":
            rows = list_containers()
            if q.get("detail", ["0"])[0] == "1":
                enriched = []
                for r in rows:
                    d = container_info(r["name"])
                    if d and d.get("running"):
                        d["wechat"] = wechat_state(r["name"])
                        d["agent"] = agent_state(r["name"])
                    enriched.append(dict(r, detail=d))
                rows = enriched
            return self._json({"board_id": board_id(), "instances": rows, "count": len(rows)})
        m = re.match(r"^/api/v1/instances/([^/]+)$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            info = container_info(name)
            if not info:
                return self._err(404, "instance_not_found", name)
            if info.get("running"):
                info["wechat"] = wechat_state(name)
                info["agent"] = agent_state(name)
                info["camera"] = camera_state(name)
            return self._json(info)
        m = re.match(r"^/api/v1/instances/([^/]+)/agent$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            info = container_info(name)
            if not info or not info.get("running"):
                return self._err(409, "instance_not_running", name)
            return self._json({
                "board_id": board_id(),
                "instance": name,
                "agent": agent_state(name),
                "wechat": wechat_state(name),
            })
        m = re.match(r"^/api/v1/instances/([^/]+)/screenshot$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            rc, data, err = shb(["docker", "exec", name, "screencap", "-p"])
            if rc != 0 or not data:
                return self._err(502, "screenshot_failed", err[-200:])
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        m = re.match(r"^/api/v1/instances/([^/]+)/logs$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            lines = q.get("lines", ["100"])[0]
            if not lines.isdigit() or int(lines) > 2000:
                return self._err(400, "bad_lines")
            src = q.get("source", ["logcat"])[0]
            cmd = "logcat -d -v time -t %s" % lines
            rc, out, _ = dexec(name, cmd, timeout=30)
            return self._json({"instance": name, "source": src, "lines": out.splitlines()[-int(lines):]})
        return self._err(404, "not_found", u.path)

    def do_POST(self):
        u = urlparse(self.path)
        p = u.path.rstrip("/")
        if not self._auth():
            return
        target = re.match(r'^/api/v1/instances/(wx[1-5])/', p)
        if target:
            import fcntl
            with open('/run/g98-reset-' + target.group(1) + '.lock', 'a') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return self._err(409, 'reset_in_progress')
                return self._post_instance(p)
        return self._post_instance(p)

    def _post_instance(self, p):
        payload, err = self._read_json()
        if err is not None:
            return self._err(400, "bad_json", err)

        m = re.match(r"^/api/v1/instances/([^/]+)/actions$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            action = (payload or {}).get("action")
            if action not in ("start", "stop", "restart", "recam", "wake"):
                return self._err(400, "bad_action", action)
            log("POST action=%s instance=%s" % (action, name))
            if action == "recam":
                cam = adopt_camera_for(name)
                return self._json({"ok": cam.get("ok", False), "action": action, "instance": name, "camera": cam})
            if action == "wake":
                wk = wake_screen_for(name)
                return self._json({"ok": wk.get("ok", False), "action": action, "instance": name, "wake": wk})
            rc, _, stderr = sh(["docker", action, name], timeout=90)
            result = {
                "ok": rc == 0,
                "action": action,
                "instance": name,
                "exit_code": rc,
                "stderr": stderr[-300:] if rc else "",
            }
            if rc == 0 and action in ("start", "restart"):
                wait_boot = bool((payload or {}).get("wait_boot", True))
                if wait_boot:
                    booted = wait_boot_completed(name, timeout_sec=int((payload or {}).get("boot_timeout", 45)))
                    result["boot_completed"] = booted
                    result["net_restored"] = restore_net_for(name)
                    result["camera_adopted"] = adopt_camera_for(name) if booted else {"ok": False, "reason": "boot_timeout"}
                    result["wake"] = wake_screen_for(name) if booted else {"ok": False}
                    result["ok"] = bool(booted and result["camera_adopted"].get("ok"))
            result["state"] = container_info(name)
            return self._json(result)

        m = re.match(r"^/api/v1/instances/([^/]+)/portal-link$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            node = (payload or {}).get("node")
            facing = (payload or {}).get("facing") or "environment"
            include_png = bool((payload or {}).get("include_png", False))
            log("POST portal-link instance=%s node=%s facing=%s" % (name, node or "auto", facing))
            code, res = mint_portal_link(name, node=node, facing=facing, include_png=include_png)
            return self._json(res, code)

        m = re.match(r"^/api/v1/instances/([^/]+)/agent/provision$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            cred = str((payload or {}).get("credential_id") or "").strip()
            api_base = str((payload or {}).get("api_base") or "").strip()
            if not CRED_RE.match(cred):
                return self._err(400, "bad_credential_id")
            if not URL_RE.match(api_base):
                return self._err(400, "bad_api_base")
            log("POST agent/provision instance=%s" % name)
            rc, out, stderr = sh(
                ["docker", "exec", name, "/system/bin/rt-provision.sh", cred, api_base],
                timeout=35,
            )
            return self._json({
                "ok": rc == 0,
                "instance": name,
                "exit_code": rc,
                "output": (out + stderr).strip()[-400:],
                "agent": agent_state(name),
            }, 200 if rc == 0 else 502)

        m = re.match(r"^/api/v1/instances/([^/]+)/agent/actions$", p)
        if m:
            name = m.group(1)
            if not self._valid(name):
                return
            act = (payload or {}).get("action")
            if act not in ("start_service", "restart_service"):
                return self._err(400, "bad_agent_action", act)
            log("POST agent/actions=%s instance=%s" % (act, name))
            if act == "restart_service":
                dexec(name, f"am force-stop {AGENT_PKG}", timeout=10)
                time.sleep(1.0)
            rc, out, stderr = dexec(
                name,
                f"am start-foreground-service -n {AGENT_PKG}/.WorkPhoneAgentService",
                timeout=15,
            )
            return self._json({
                "ok": rc == 0,
                "instance": name,
                "action": act,
                "output": (out + stderr).strip()[-300:],
                "agent": agent_state(name),
            }, 200 if rc == 0 else 502)

        return self._err(404, "not_found", p)

    def _valid(self, name):
        if not NAME_RE.match(name):
            self._err(400, "bad_instance_name", name)
            return False
        rc, _, _ = sh(["docker", "inspect", name, "--format", "{{.Name}}"])
        if rc != 0:
            self._err(404, "instance_not_found", name)
            return False
        return True

    def _health_check(self):
        script = "/root/tests/g98_health_check.py"
        if not os.path.isfile(script):
            return self._err(501, "health_check_script_missing", script)
        rc, out, err = sh(["python3", script, "--json"], timeout=45)
        try:
            data = json.loads(out)
        except Exception:
            return self._err(502, "health_check_parse_failed", (err or out)[-300:])
        data["board_id"] = board_id()
        return self._json(data, 200 if rc in (0, 1) else 502)

    def _board(self):
        mem = {}
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    mem[k] = int(v.strip().split()[0]) // 1024
        except OSError:
            pass
        load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
        rc, out, _ = sh(["df", "-h", "/", "--output=size,used,avail,pcent"])
        disk = out.strip().splitlines()[-1] if rc == 0 and out.strip() else ""
        rc, dver, _ = sh(["docker", "version", "--format", "{{.Server.Version}}"])
        rows = list_containers()
        running = sum(1 for r in rows if r["state"] == "running")
        tun = read_env_file(TUNNEL_ENV_FILE)
        return self._json({
            "board": {
                "board_id": board_id(),
                "api_version": API_VERSION,
                "hostname": os.uname().nodename,
                "load": list(load),
                "mem_total_mb": mem.get("MemTotal"),
                "mem_avail_mb": mem.get("MemAvailable"),
                "swap_total_mb": mem.get("SwapTotal"),
                "swap_free_mb": mem.get("SwapFree"),
                "disk": disk,
                "docker": dver.strip(),
                "containers": len(rows),
                "running": running,
                "services": services_status(),
                "tunnel": {
                    "host": tun.get("G98_TUNNEL_HOST"),
                    "bind": tun.get("G98_TUNNEL_BIND"),
                    "remote_port": int(tun["G98_TUNNEL_REMOTE_PORT"]) if tun.get("G98_TUNNEL_REMOTE_PORT", "").isdigit() else None,
                },
            }
        })

    def log_message(self, *a):
        pass


def hmac_compare(a, b):
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--check":
        print("board_id:", board_id())
        print("token:", "set" if api_token() else "MISSING")
        print("containers:", [c["name"] for c in list_containers()])
        sys.exit(0)
    ThreadingHTTPServer((BIND_HOST, PORT), H).serve_forever()
