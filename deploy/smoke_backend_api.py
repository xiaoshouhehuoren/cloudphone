#!/usr/bin/env python3
"""
G98 CloudPhone Backend API v2.0 Smoke Test (zero third-party dependencies).
Run from Aliyun host or inside any XSHHR container on the xshhr Docker bridge:
  python3 smoke_backend_api.py --base-url http://172.18.0.1:19001 --token <TOKEN> --instance wx5
"""
import argparse
import json
import sys
import urllib.error
import urllib.request


def req(method, url, token=None, body=None, timeout=25):
    headers = {}
    if token:
        headers["X-Cloudphone-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def main():
    ap = argparse.ArgumentParser(description="G98 Backend API v2.0 smoke test")
    ap.add_argument("--base-url", default="http://172.18.0.1:19001")
    ap.add_argument("--token", required=True, help="X-Cloudphone-Token value")
    ap.add_argument("--instance", default="wx1", help="Target instance name (e.g. wx1, wx5)")
    ap.add_argument("--skip-portal", action="store_true", help="Skip minting a one-time portal link")
    ap.add_argument("--skip-health-check", action="store_true", help="Skip /api/v1/health/check")
    args = ap.parse_args()

    base = args.base_url.rstrip("/")
    inst = args.instance
    fails = 0

    def check(name, ok, detail):
        nonlocal fails
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}: {detail}")
        if not ok:
            fails += 1

    st, _, raw = req("GET", f"{base}/health")
    j = json.loads(raw.decode()) if st == 200 else {}
    check("GET /health", st == 200 and j.get("ok") is True, f"status={st} version={j.get('version')}")

    st, _, _ = req("GET", f"{base}/api/v1/board", token=None)
    check("Auth reject (no token)", st == 401, f"status={st}")

    st, _, raw = req("GET", f"{base}/api/v1/board", token=args.token)
    j = json.loads(raw.decode()) if st == 200 else {}
    b = j.get("board") if isinstance(j.get("board"), dict) else j
    svcs = b.get("services") or {}
    check(
        "GET /api/v1/board",
        st == 200 and bool(b.get("board_id")) and svcs.get("g98-api") == "active",
        f"status={st} board_id={b.get('board_id')} running={b.get('running')}/{b.get('containers')} tunnel={b.get('tunnel')}",
    )

    st, _, raw = req("GET", f"{base}/api/v1/instances", token=args.token)
    j = json.loads(raw.decode()) if st == 200 else {}
    names = [x.get("name") for x in (j.get("instances") or [])]
    check("GET /api/v1/instances", st == 200 and inst in names, f"status={st} instances={names}")

    st, _, raw = req("GET", f"{base}/api/v1/instances/{inst}/agent", token=args.token)
    j = json.loads(raw.decode()) if st == 200 else {}
    ag = j.get("agent") or {}
    wx = j.get("wechat") or {}
    check(
        f"GET /api/v1/instances/{inst}/agent",
        st == 200 and bool(ag.get("agent_version")),
        f"status={st} rt_mode={ag.get('rt_mode')} agent={ag.get('agent_version')} probe={ag.get('probe_version')} enrolled={ag.get('enrolled')} wechat={wx.get('version')}",
    )

    st, _, raw = req("GET", f"{base}/api/v1/instances/{inst}/screenshot", token=args.token, timeout=20)
    is_png = raw[:8] == b"\x89PNG\r\n\x1a\n"
    check(
        f"GET /api/v1/instances/{inst}/screenshot",
        st == 200 and is_png and len(raw) > 1000,
        f"status={st} bytes={len(raw)} png={is_png}",
    )

    if not args.skip_portal:
        st, _, raw = req(
            "POST",
            f"{base}/api/v1/instances/{inst}/portal-link",
            token=args.token,
            body={"ttl_sec": 300, "one_time": True},
        )
        j = json.loads(raw.decode()) if st == 200 else {}
        url = j.get("url") or ""
        check(
            f"POST /api/v1/instances/{inst}/portal-link",
            st == 200 and j.get("ok") is True and url.startswith("https://"),
            f"status={st} url={url[:56]}...",
        )

    if not args.skip_health_check:
        st, _, raw = req("GET", f"{base}/api/v1/health/check", token=args.token, timeout=45)
        j = json.loads(raw.decode()) if st == 200 else {}
        check(
            "GET /api/v1/health/check",
            st == 200 and j.get("overall") in ("PASS", "WARN", "FAIL") and "checks" in j,
            f"status={st} overall={j.get('overall')} fail={j.get('fail_count')} warn={j.get('warn_count')}",
        )

    print(f"\nSUMMARY: {'PASS' if fails == 0 else 'FAIL'} (fails={fails})")
    sys.exit(0 if fails == 0 else 1)


if __name__ == "__main__":
    main()
