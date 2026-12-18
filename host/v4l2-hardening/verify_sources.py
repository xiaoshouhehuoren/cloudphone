#!/usr/bin/env python3
"""Zero-credential local consistency check for AT & V4L2 hardening sources."""
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V4L2_DIR = ROOT / "cloudphone" / "host" / "v4l2-hardening"
AT_DIR = ROOT / "cloudphone" / "host" / "at-hardening"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_sha256sums(sums_file: Path) -> int:
    count = 0
    for raw in sums_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        expected, rel = line.split(None, 1)
        target = (sums_file.parent / rel.strip()).resolve()
        assert target.is_file(), f"missing file in {sums_file}: {rel}"
        actual = sha256_file(target)
        assert actual == expected, f"SHA256 mismatch for {rel}: expected {expected}, got {actual}"
        count += 1
    assert count > 0, f"empty {sums_file}"
    return count


def main():
    at_cnt = check_sha256sums(AT_DIR / "SHA256SUMS")
    v4l2_cnt = check_sha256sums(V4L2_DIR / "SHA256SUMS")

    rc_host = ROOT / "cloudphone" / "host" / "atmodem.rc"
    rc_build = ROOT / "cloudphone" / "build" / "vendor-init" / "atmodem.rc"
    assert sha256_file(rc_host) == sha256_file(rc_build), "atmodem.rc host/build mismatch"

    hv = (ROOT / "cloudphone" / "build" / "harden-vendor.sh").read_text(encoding="utf-8")
    assert '"-p 9106"' not in hv, "harden-vendor.sh still contains legacy -p 9106"
    assert "/vendor/bin/atmodemd 9106" not in hv, "harden-vendor.sh still contains legacy atmodemd 9106"
    assert '"-s /data/vendor/radio/atmodem.sock"' in hv, "harden-vendor.sh missing Unix socket libargs"
    assert "service vendor.radio-engine /vendor/bin/mtk-radio-engine /data/vendor/radio/atmodem.sock" in hv

    tmpfiles = (ROOT / "cloudphone" / "deploy" / "tmpfiles-g98-video.conf").read_text(encoding="utf-8")
    for line in tmpfiles.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        assert not re.match(r"^z\s+/dev/video", s), f"active tmpfiles z rule found: {s}"

    for name in ("g98-camd-prep.sh", "g98-camd-adopt.sh", "cloudphone_api.py"):
        text = (ROOT / "cloudphone" / "host" / name).read_text(encoding="utf-8")
        assert "/run/g98-v4l2-secure-nodes.lock" in text, f"{name} missing secure-list lock"

    api_text = (ROOT / "cloudphone" / "host" / "cloudphone_api.py").read_text(encoding="utf-8")
    assert "/etc/g98/v4l2-secure-nodes" in api_text, "cloudphone_api.py missing legacy compatibility list"
    assert "LOCK_EX | fcntl.LOCK_NB" in api_text, "cloudphone_api.py missing non-blocking bounded flock"
    assert "secure_list_lock_timeout" in api_text, "cloudphone_api.py missing lock timeout error"
    for name in ("g98-camd-prep.sh", "g98-camd-adopt.sh"):
        text = (ROOT / "cloudphone" / "host" / name).read_text(encoding="utf-8")
        assert '0:1006' in text or 'gid=1006' in text, f"{name} missing universal camera group ownership"
        assert "/etc/g98/v4l2-secure-nodes" not in text, f"{name} still trusts the allow-list"

    wx_dep_path = V4L2_DIR / "wx-start.deployed.sh"
    wx_build_path = ROOT / "cloudphone" / "build" / "wx-start.sh"
    assert sha256_file(wx_dep_path) == sha256_file(wx_build_path), "wx-start.sh build/deployed mismatch"
    wx_dep = wx_dep_path.read_text(encoding="utf-8")
    assert "/run/g98-wx-lifecycle.lock" in wx_dep, "wx-start.deployed.sh missing lifecycle lock"
    assert "/etc/g98/v4l2-secure-nodes" not in wx_dep, "wx-start.deployed.sh still trusts the allow-list"
    assert "local VGID=1006 VMODE=660" in wx_dep, "wx-start.deployed.sh missing universal camera node policy"

    ril_prov = (ROOT / "cloudphone" / "host" / "ril-provision.sh").read_text(encoding="utf-8")
    assert "/vendor/bin/mtk-radio-engine" in ril_prov and "atmodemd.new" not in ril_prov, "ril-provision.sh still deploys legacy atmodemd"
    assert "-s /data/vendor/radio/atmodem.sock" in ril_prov, "ril-provision.sh missing Unix-socket RC guard"

    p3 = (ROOT / "cloudphone" / "host" / "phase3-migrate-one.sh").read_text(encoding="utf-8")
    assert "reset_wx_loops.py" in p3 and "losetup -a" not in p3, "phase3-migrate-one.sh still uses unsafe batch losetup"

    img_sh = (ROOT / "cloudphone" / "build" / "build_rt_v89_image.sh").read_text(encoding="utf-8")
    assert "COPY mtk-radio-engine /vendor/bin/mtk-radio-engine" in img_sh and "COPY atmodem.rc /vendor/etc/init/atmodem.rc" in img_sh

    df = (ROOT / "cloudphone" / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY artifacts/mtk-radio-engine /vendor/bin/mtk-radio-engine" in df and "COPY artifacts/atmodem.rc /vendor/etc/init/atmodem.rc" in df

    print(f"AT_V4L2_SOURCE_CONSISTENCY_OK at_sums={at_cnt} v4l2_sums={v4l2_cnt}")


if __name__ == "__main__":
    main()
