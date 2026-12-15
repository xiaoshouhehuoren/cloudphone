#!/usr/bin/env python3
"""Offline security and destdir rehearsal tests for the G98 repro helpers."""

from __future__ import annotations

from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat as stat_module
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import fetch  # noqa: E402
import sync_cloudphone  # noqa: E402

ANDROID_IMAGE_ID = "sha256:8c550caddf867f10d172d44656d9f3efacbc6a1635182e18648088896f1b3d8f"
ANDROID_ASSET_SHA256 = "349ac9602573137d0ca50eb0564a6489038994d062adf4d1fba81b511e927dd8"
APEX = [
    "com.android.tzdata", "com.android.adservices", "com.android.appsearch",
    "com.android.extservices", "com.android.ipsec", "com.android.media.swcodec",
    "com.android.mediaprovider", "com.android.neuralnetworks",
    "com.android.ondevicepersonalization", "com.android.os.statsd",
    "com.android.scheduling", "com.android.sdkext", "com.android.uwb",
]
HAL = ["android.hardware.thermal@2.0-service.mock", "lar_patch2.so", "lmkd.real", "sensors-hal.dex", "sensors_trace.bin.gz"]
APKS = ["wechat879.apk", "workphone-agent.apk", "workphone-probe.apk"]
KREL = "6.1.99-g98-test"


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def msys_path(path: Path) -> str:
    value = str(path.resolve()).replace("\\", "/")
    if os.name == "nt" and len(value) >= 3 and value[1:3] == ":/":
        return "/" + value[0].lower() + value[2:]
    return value


def find_bash() -> str | None:
    candidates = [os.environ.get("G98_TEST_BASH"), shutil.which("bash")]
    if os.name == "nt":
        candidates.extend([
            "C:/Program Files/Git/bin/bash.exe",
            "C:/Program Files (x86)/Git/bin/bash.exe",
        ])
    for candidate in candidates:
        if not candidate:
            continue
        try:
            result = subprocess.run(
                [candidate, "-n", "bootstrap.sh"], cwd=ROOT,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return candidate
    return None


def write_sums(root: Path, files_manifest: bool = False) -> None:
    if files_manifest:
        (root / "FILES.manifest").write_text("test fixture file inventory\n", encoding="utf-8")
    lines = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS":
            lines.append(digest(path) + "  " + path.relative_to(root).as_posix())
    (root / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_tar(source: Path, destination: Path) -> None:
    mode = "w:gz" if destination.name.endswith(".gz") else "w"
    with tarfile.open(destination, mode) as archive:
        archive.add(source, arcname=".", recursive=True)


def put(root: Path, relative: str, data: bytes | str, mode: int = 0o644) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    path.chmod(mode)


def build_template(root: Path) -> None:
    rootfs = b"\x00" * 1080 + b"\x53\xef" + b"G98 rootfs test fixture\x00" * 64
    put(root, "rootfs.ext4", rootfs)
    put(root, "boot-data/pivot-init", "#!/bin/sh\n# test fixture\n", 0o755)
    put(root, "boot-data/image_locked", b"")
    put(root, "boot-data/image_locked.properties", "target=/srv/redroid/wx5.image_locked\nsize=0\n")
    put(root, "boot-data/rootfs.properties",
        "raw_size_bytes=" + str(len(rootfs)) + "\nsource_sha256=" + hashlib.sha256(rootfs).hexdigest()
        + "\nsource_path=/srv/rootfs/wx5/rootfs.ext4\n")
    put(root, "boot-data/verification.txt", "golden metadata; never copied into Android /data\n")
    for name in HAL:
        put(root, "boot-data/local/hal/" + name, "HAL fixture: " + name + "\n",
            0o755 if name in {"android.hardware.thermal@2.0-service.mock", "lmkd.real"} else 0o644)
    for name in ("futexwake", "inputd.jar", "g98_sensors_trace.bin"):
        put(root, "boot-data/local/tmp/" + name, "static fixture: " + name + "\n",
            0o755 if name == "futexwake" else 0o644)
    (root / "boot-data/local/tmp/.sysmeta/empty_hwsim").mkdir(parents=True)
    image_lines = []
    for index, name in enumerate(APEX):
        payload = bytes([index + 1]) * 4096
        put(root, "boot-data/local/apeximg/" + name + ".img", payload)
        image_lines.append(name + " 1 " + hashlib.sha256(payload).hexdigest())
    put(root, "boot-data/local/apeximg/images.list", "\n".join(image_lines) + "\n")
    write_sums(root)


def build_runtime(root: Path) -> None:
    units = [
        "g98-api.service", "g98-battery-sim.service", "g98-camd.service",
        "g98-camidle.service", "g98-dashboard.service", "g98-mediamtx.service",
        "g98-netup.service", "g98-selinux-policy.service", "g98-thermald.service",
        "g98-wifi-ap.service", "g98-webconsole.service", "g98-zram.service",
        "g98-memlimit.timer", "g98-trim.timer", "g98-wx@.service",
    ]
    for unit in units:
        put(root, "etc/systemd/system/" + unit, "[Unit]\nDescription=test fixture " + unit + "\n")
    put(root, "srv/redroid/wx-start.sh", "#!/bin/sh\n# locked launcher test fixture\n", 0o755)
    for name in (
        "etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf",
        "etc/modules-load.d/g98-egress.conf", "etc/modules-load.d/g98-iptables.conf",
        "etc/modules-load.d/g98_battery.conf", "etc/sysctl.d/99-g98-memory.conf",
        "etc/sysctl.d/99-g98-coredump.conf",
    ):
        put(root, name, "host initialization test fixture: " + name + "\n")
    put(root, "root/webconsole/server.py", "# webconsole test fixture; no credentials\n")
    put(root, "root/webconsole/static/index.html", "test fixture\n")
    put(root, "etc/g98/policy-full3.bin", b"policy fixture\x00")
    put(root, "usr/local/bin/g98-fixture", "#!/bin/sh\nexit 0\n", 0o755)
    write_sums(root, files_manifest=True)


def build_kernel(root: Path) -> None:
    for name in ("vmlinuz-", "uInitrd-", "System.map-", "config-"):
        put(root, "boot/" + name + KREL, "kernel fixture " + name + "\n")
    put(root, "boot/dtb/rockchip/rk3588-g98.dtb", "device-tree fixture\n")
    put(root, "lib/modules/" + KREL + "/modules.dep", "test module inventory\n")
    put(root, "lib/modules/" + KREL + "/kernel/drivers/net/wireless/virtual/mac80211_hwsim.ko", b"\x7fELF fixture; platform parent mtk_wmt_wifi; " + bytes(64))
    put(root, "source/g98-linux.diff", "test source diff\n")
    put(root, "source/.config", "CONFIG_TEST=y\n")
    put(root, "source/source-commit", "f8ef8b6\n")
    write_sums(root, files_manifest=True)


def build_apps(root: Path) -> None:
    for name in APKS:
        put(root, name, "APK test fixture: " + name + "\n")
    write_sums(root)


class FetchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="g98-fetch-test-")
        self.base = Path(self.temporary.name)
        self.source = self.base / "source.bin"
        self.destination = self.base / "downloads"
        self.destination.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def asset(self, payload: bytes, **changes) -> dict:
        self.source.write_bytes(payload)
        value = {
            "role": "test-asset", "name": "asset.bin", "url": self.source.as_uri(),
            "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload),
        }
        value.update(changes)
        return value

    def test_file_download_sha_size_only_dest_and_cached(self) -> None:
        payload = b"locked release asset\x00" * 100
        asset = self.asset(payload)
        result = fetch.download_asset({}, asset, self.destination)
        self.assertEqual(result["status"], "downloaded")
        self.assertEqual((self.destination / "asset.bin").read_bytes(), payload)
        self.assertEqual(result["sha256"], asset["sha256"])
        self.assertEqual(result["size"], len(payload))
        self.source.write_bytes(b"source changed after download")
        cached = fetch.download_asset({}, asset, self.destination)
        self.assertEqual(cached["status"], "cached")
        self.assertEqual((self.destination / "asset.bin").read_bytes(), payload)
        self.assertFalse(list(self.destination.glob("*.part")))

    def test_hash_mismatch_never_creates_final(self) -> None:
        asset = self.asset(b"attacker-controlled bytes", sha256="0" * 64)
        with self.assertRaisesRegex(fetch.FetchError, "SHA-256 mismatch"):
            fetch.download_asset({}, asset, self.destination)
        self.assertFalse((self.destination / "asset.bin").exists())
        self.assertFalse((self.destination / "asset.bin.part").exists())

    def test_size_mismatch_never_creates_final(self) -> None:
        asset = self.asset(b"short", size=6)
        with self.assertRaisesRegex(fetch.FetchError, "size mismatch"):
            fetch.download_asset({}, asset, self.destination)
        self.assertFalse((self.destination / "asset.bin").exists())
        self.assertFalse((self.destination / "asset.bin.part").exists())

    def test_path_traversal_is_rejected(self) -> None:
        manifest = self.base / "manifest.json"
        manifest.write_text(json.dumps({"schema_version": 1, "assets": [{
            "role": "kernel", "name": "../outside.tar.gz", "sha256": "0" * 64,
        }]}), encoding="utf-8")
        with self.assertRaisesRegex(fetch.FetchError, "unsafe asset name|path traversal"):
            fetch.load_manifest(manifest)
        self.assertFalse((self.base / "outside.tar.gz").exists())

    def test_private_key_payload_is_rejected_even_with_valid_hash(self) -> None:
        # Synthetic marker only: this is not a usable key or a real credential.
        payload = b"fixture " + (b"-----BEGIN " + b"PRIVATE KEY-----") + b"\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU=\n"
        asset = self.asset(payload)
        with self.assertRaisesRegex(fetch.FetchError, "private-key material"):
            fetch.download_asset({}, asset, self.destination)
        self.assertFalse((self.destination / "asset.bin").exists())
        self.assertFalse((self.destination / "asset.bin.part").exists())

    def test_pem_labels_without_body_are_not_private_keys(self) -> None:
        labels = b"\x00".join([b"-----BEGIN RSA PRIVATE KEY-----", b"-----BEGIN EC PRIVATE KEY-----",
                               b"-----BEGIN OPENSSH PRIVATE KEY-----"])
        fetch.download_asset({}, self.asset(labels + b"\x00payload"), self.destination)
        self.assertTrue((self.destination / "asset.bin").is_file())

    def test_sensitive_asset_name_is_rejected(self) -> None:
        with self.assertRaisesRegex(fetch.FetchError, "identity data|private keys"):
            fetch.download_asset({}, self.asset(b"x", name="wx-identities.conf"), self.destination)

    def test_atomic_tmp_to_final_promotion(self) -> None:
        payload = b"atomic payload" * 4096
        asset = self.asset(payload)
        events = []
        real_replace = os.replace

        def observe(source, destination) -> None:
            source, destination = Path(source), Path(destination)
            self.assertEqual(source.name, "asset.bin.part")
            self.assertEqual(destination.name, "asset.bin")
            self.assertTrue(source.is_file())
            self.assertFalse(destination.exists())
            self.assertEqual(digest(source), asset["sha256"])
            events.append("replace")
            real_replace(source, destination)

        with mock.patch.object(fetch.os, "replace", side_effect=observe):
            fetch.download_asset({}, asset, self.destination)
        self.assertEqual(events, ["replace"])
        self.assertFalse((self.destination / "asset.bin.part").exists())
        self.assertEqual((self.destination / "asset.bin").read_bytes(), payload)

    def test_resume_requires_matching_206_content_range(self) -> None:
        payload = b"resume-me" * 1000
        asset = self.asset(payload)
        prefix = payload[:123]
        (self.destination / "asset.bin.part").write_bytes(prefix)

        class Response:
            status = 206
            headers = {"Content-Range": "bytes 123-%d/%d" % (len(payload) - 1, len(payload))}
            stream = io.BytesIO(payload[123:])
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def getcode(self): return self.status
            def read(self, size=-1): return self.stream.read(size)

        with mock.patch.object(fetch, "_open_response", return_value=Response()) as opened:
            result = fetch.download_asset({}, asset, self.destination)
        request = opened.call_args.args[0]
        self.assertEqual(request.get_header("Range"), "bytes=123-")
        self.assertEqual(result["status"], "resumed")
        self.assertEqual((self.destination / "asset.bin").read_bytes(), payload)

    def test_transient_read_timeout_is_retried(self) -> None:
        payload = b"flaky-link" * 500
        asset = self.asset(payload)

        class Response:
            status = 200
            headers = {}

            def __init__(self) -> None:
                self.stream = io.BytesIO(payload)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getcode(self):
                return self.status

            def read(self, size=-1):
                return self.stream.read(size)

        attempts = []

        def fake_open(request, timeout):
            attempts.append(request.full_url)
            if len(attempts) == 1:
                raise fetch.socket.timeout("timed out")
            return Response()

        with mock.patch.object(fetch, "_open_response", side_effect=fake_open), \
                mock.patch.object(fetch.time, "sleep", lambda *_: None):
            result = fetch.download_asset({}, asset, self.destination)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(result["status"], "downloaded")
        self.assertEqual((self.destination / "asset.bin").read_bytes(), payload)

    def test_broken_transfer_keeps_part_and_resumes(self) -> None:
        payload = b"resume-after-drop" * 400
        asset = self.asset(payload)
        cut = 300

        class Broken:
            status = 200
            headers = {}

            def __init__(self) -> None:
                self.stream = io.BytesIO(payload[:cut])

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getcode(self):
                return self.status

            def read(self, size=-1):
                chunk = self.stream.read(size)
                if not chunk:
                    raise fetch.socket.timeout("read timed out")
                return chunk

        class Resumed:
            status = 206
            headers = {"Content-Range": "bytes %d-%d/%d" % (cut, len(payload) - 1, len(payload))}

            def __init__(self) -> None:
                self.stream = io.BytesIO(payload[cut:])

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getcode(self):
                return self.status

            def read(self, size=-1):
                return self.stream.read(size)

        queue = [Broken(), Resumed()]
        requests = []

        def fake_open(request, timeout):
            requests.append(request.get_header("Range"))
            return queue.pop(0)

        with mock.patch.object(fetch, "_open_response", side_effect=fake_open), \
                mock.patch.object(fetch.time, "sleep", lambda *_: None):
            result = fetch.download_asset({}, asset, self.destination)
        self.assertEqual(requests, [None, "bytes=%d-" % cut])
        self.assertEqual(result["status"], "resumed")
        self.assertEqual((self.destination / "asset.bin").read_bytes(), payload)

    def test_only_selectors_and_receipt_do_not_leak_token(self) -> None:
        payload = b"selected"
        asset = self.asset(payload)
        manifest = self.base / "manifest.json"
        manifest.write_text(json.dumps({"schema_version": 1, "assets": [asset, {
            "role": "other", "name": "other.bin", "url": self.source.as_uri(),
            "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload),
        }]}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"GH_TOKEN": "test-token-not-a-real-credential"}):
            results = fetch.fetch_selected(manifest, self.destination, ["test-asset"])
        self.assertEqual([item["role"] for item in results], ["test-asset"])
        self.assertFalse((self.destination / "other.bin").exists())
        self.assertNotIn("test-token-not-a-real-credential", json.dumps(results))

    def test_private_release_falls_back_to_api_asset_endpoint(self) -> None:
        payload = b"private release payload" * 32
        asset = {
            "role": "kernel", "name": "kernel.tar.gz", "url": None,
            "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload), "required": True,
        }
        document = {"release": {"repository": "owner/g98-repro", "tag": "v1.0.0"}, "assets": [asset]}
        calls = []

        class Payload:
            status = 200
            headers = {}

            def __init__(self, body: bytes) -> None:
                self.stream = io.BytesIO(body)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getcode(self):
                return self.status

            def read(self, size=-1):
                return self.stream.read(size)

        def fake_open(request, timeout):
            calls.append(request.full_url)
            if len(calls) == 1:
                raise fetch.urllib.error.HTTPError(request.full_url, 404, "not found", None, None)
            if "/releases/tags/v1.0.0" in request.full_url:
                return Payload(json.dumps({"assets": [{"id": 4242, "name": "kernel.tar.gz"}]}).encode("utf-8"))
            return Payload(payload)

        with mock.patch.object(fetch, "_open_response", side_effect=fake_open):
            result = fetch.download_asset(document, asset, self.destination, token="test-token-not-a-real-credential")
        self.assertEqual(calls[0], "https://github.com/owner/g98-repro/releases/download/v1.0.0/kernel.tar.gz")
        self.assertIn("/releases/assets/4242", calls[-1])
        self.assertEqual(result["status"], "downloaded")
        self.assertEqual((self.destination / "kernel.tar.gz").read_bytes(), payload)
        self.assertNotIn("test-token-not-a-real-credential", json.dumps(result))

    def test_optional_asset_without_digest_is_skipped(self) -> None:
        payload = b"kernel bytes"
        self.source.write_bytes(payload)
        required = {"role": "kernel", "name": "kernel.tar.gz", "url": self.source.as_uri(),
                    "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload), "required": True}
        optional = {"role": "base-os", "name": "g98-rk3588-armbian-arm64.img.gz", "url": None,
                    "sha256": None, "size": None, "required": False}
        manifest = self.base / "manifest.json"
        manifest.write_text(json.dumps({"schema_version": 1, "assets": [optional, required]}), encoding="utf-8")
        results = fetch.fetch_selected(manifest, self.destination, [])
        self.assertEqual([item["role"] for item in results], ["kernel"])


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        # The published reproduction tree ships only manifest.example.json and no release lock.
        if not (ROOT / "manifest.json").is_file() or not (ROOT / "lock.json").is_file():
            self.skipTest("release lock is only present in the release tree")

    def test_example_locks_android_and_actual_asset_names(self) -> None:
        document = json.loads((ROOT / "manifest.example.json").read_text(encoding="utf-8"))
        android = next(item for item in document["assets"] if item["role"] == "android-image")
        self.assertEqual(android["name"], "android-13-fuxi-v14-arm64.tar.gz")
        self.assertEqual(android["sha256"], ANDROID_ASSET_SHA256)
        self.assertEqual(android["image_id"], ANDROID_IMAGE_ID)
        self.assertEqual(document["android"]["image_id"], ANDROID_IMAGE_ID)
        self.assertEqual({item["role"] for item in document["assets"]}, {
            "base-os", "android-image", "android-runtime-template", "kernel", "runtime", "apps", "provenance",
        })
        self.assertEqual([item["archive_name"] for item in document["apps"]["packages"]], APKS)

    def test_lock_pins_every_manifest_asset_and_the_base_os(self) -> None:
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        lock = json.loads((ROOT / "lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["schema_version"], 1)
        self.assertEqual(lock["kind"], "g98-rebuild-lock")
        self.assertEqual(lock["release"]["tag"], manifest["release"]["tag"])
        self.assertEqual(lock["android"]["image_id"], manifest["android"]["image_id"])
        locked = {asset["role"]: asset for asset in lock["artifacts"]}
        pinned_roles = {asset["role"] for asset in manifest["assets"]} - {"base-os"}
        self.assertEqual(set(locked), pinned_roles)
        for asset in manifest["assets"]:
            if asset["role"] == "base-os":
                continue
            self.assertEqual(locked[asset["role"]]["name"], asset["name"])
            self.assertEqual(locked[asset["role"]]["sha256"], asset["sha256"])
            self.assertEqual(locked[asset["role"]]["size"], asset["size"])
        base_os = lock["base_os"]
        self.assertEqual(base_os["name"], "g98-rk3588-armbian-arm64.img.gz")
        self.assertRegex(base_os["sha256"], r"^[0-9a-f]{64}$")
        self.assertIsInstance(base_os["size"], int)
        # The base image is flashed separately, so it must not claim a Release URL.
        self.assertFalse(base_os["published"])
        self.assertIsNone(base_os["url"])
        pinned = next(item for item in manifest["assets"] if item["role"] == "base-os")
        self.assertEqual(pinned["sha256"], base_os["sha256"])
        self.assertEqual(pinned["size"], base_os["size"])

    def test_lock_records_a_verified_live_rebuild(self) -> None:
        lock = json.loads((ROOT / "lock.json").read_text(encoding="utf-8"))
        verified = lock["verified"]
        self.assertEqual(verified["verify"], "LIVE PASS")
        self.assertEqual(verified["instances"], 5)
        self.assertRegex(verified["log"]["sha256"], r"^[0-9a-f]{64}$")
        started = datetime.fromisoformat(verified["wipe_started_utc"].replace("Z", "+00:00"))
        finished = datetime.fromisoformat(verified["finished_utc"].replace("Z", "+00:00"))
        self.assertGreater(finished, started)
        self.assertEqual(verified["duration_seconds"], int((finished - started).total_seconds()))


@unittest.skipUnless(find_bash(), "a working Bash is required for shell rehearsal tests")
class BootstrapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bash = find_bash()
        self.temporary = tempfile.TemporaryDirectory(prefix="g98-bootstrap-test-")
        self.base = Path(self.temporary.name)
        self.assets = self.base / "release-assets"
        self.assets.mkdir()
        self.bin = self.base / "test-bin"
        self.bin.mkdir()
        self.command_log = self.base / "host-command.log"
        self.dest = self.base / "target-root"
        self.make_tool_doubles()
        self.manifest = self.base / "manifest.json"
        self.make_release_assets()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def make_tool_doubles(self) -> None:
        python_launcher = "#!/bin/sh\nexec \"" + msys_path(Path(sys.executable)) + "\" \"$@\"\n"
        put(self.bin, "python3", python_launcher, 0o755)
        put(self.bin, "openssl", """#!/bin/sh
key= cert=
while [ "$#" -gt 0 ]; do
  case "$1" in
    -keyout) key=$2; shift 2 ;;
    -out) cert=$2; shift 2 ;;
    *) shift ;;
  esac
done
printf 'destdir-only TLS key placeholder\n' >"$key"
printf 'destdir-only TLS certificate placeholder\n' >"$cert"
""", 0o755)
        banned = """#!/bin/sh
printf '%s\n' "$(basename "$0") $*" >>"$G98_TEST_COMMAND_LOG"
printf 'forbidden host command in destdir: %s\n' "$(basename "$0")" >&2
exit 99
"""
        for name in ("apt-get", "systemctl", "docker", "depmod", "reboot", "shutdown", "systemd-modules-load", "sysctl"):
            put(self.bin, name, banned, 0o755)

    def make_release_assets(self) -> None:
        builders = {
            "android-image": None,
            "android-runtime-template": build_template,
            "kernel": build_kernel,
            "runtime": build_runtime,
            "apps": build_apps,
        }
        document = json.loads((ROOT / "manifest.example.json").read_text(encoding="utf-8"))
        for asset in document["assets"]:
            role = asset["role"]
            if role not in builders:
                continue
            builder = builders[role]
            destination = self.assets / asset["name"]
            if builder is None:
                destination.write_bytes(b"Docker image archive test fixture\x00" * 32)
            else:
                source = self.base / (role + "-source")
                source.mkdir()
                builder(source)
                make_tar(source, destination)
            asset["url"] = destination.as_uri()
            asset["sha256"] = digest(destination)
            asset["size"] = destination.stat().st_size
        self.manifest.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        # Exercise verify.sh's lock.json cross-check: the rehearsal manifest ships a lock in the
        # same directory, and the base image lives in its own lock section, not among artifacts.
        lock = {
            "schema_version": 1,
            "kind": "g98-rebuild-lock",
            "release": document["release"],
            "android": document["android"],
            "artifacts": [
                {key: asset[key] for key in ("role", "name", "sha256", "size")}
                for asset in document["assets"] if asset["role"] != "base-os"
            ],
            "base_os": {"name": "fixture-base.img.gz", "sha256": "ab" * 32, "size": 4096,
                        "published": False, "url": None},
        }
        (self.base / "lock.json").write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")

    def run_bootstrap(self, *extra: str, dest: Path | None = None, manifest: Path | None = None) -> subprocess.CompletedProcess:
        destination = dest or self.dest
        document = manifest or self.manifest
        args = [
            "./bootstrap.sh", "--manifest", msys_path(document),
            "--destdir", msys_path(destination), *extra,
        ]
        command = 'export PATH="$1:$PATH"; shift; exec "$@"'
        env = dict(os.environ)
        env["G98_TEST_COMMAND_LOG"] = msys_path(self.command_log)
        env["G98_REPRO_BASH"] = self.bash
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [self.bash, "-c", command, "repro-test", msys_path(self.bin), *args],
            cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=120,
        )

    def assert_success(self, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, 0, "STDOUT:\n" + result.stdout + "\nSTDERR:\n" + result.stderr)

    @staticmethod
    def wifi_properties() -> str:
        return "\n".join([
            "brand=REPRO_TEST_BRAND", "ssid=REPRO_TEST_SSID", "psk=REPRO_TEST_PSK_CANARY",
            "bssid=02:00:00:00:00:01", "band=g", "channel=6", "width=0",
            "txpower=12", "rssi=-42", "neighbors=2,4,8",
        ]) + "\n"

    @staticmethod
    def modem_properties() -> str:
        return "\n".join([
            "iccid=89860000000000000000", "imsi=REPRO_TEST_IMSI_CANARY",
            "imei=861234500000000", "msisdn=13800000000", "mccmnc=46000",
            "oplong=CHINA MOBILE", "opshort=CMCC", "spn=CMCC",
        ]) + "\n"

    def run_static_python(self, real_layout: bool = False) -> subprocess.CompletedProcess:
        """Run only the embedded static verifier against the temporary root.

        Real layout mode changes only the destdir boolean in the extracted test copy;
        it never executes the shell's live Docker/systemd section or writes outside dest.
        """
        shell = (ROOT / "verify.sh").read_text(encoding="utf-8")
        marker = "python3 - \"$DESTROOT\" \"$MANIFEST\" \"$NO_PROVISION\" \"$SKIP_KERNEL\" <<'PY'\n"
        source = shell.split(marker, 1)[1].split("\nPY\n", 1)[0]
        if real_layout:
            original = "destdir = bool(sys.argv[1])"
            self.assertIn(original, source)
            source = source.replace(original, "destdir = False  # offline real-layout fixture", 1)
        return subprocess.run(
            [sys.executable, "-c", source, str(self.dest), str(self.manifest), "0", "0"],
            text=True, capture_output=True, timeout=45,
        )

    def prepare_real_static_fixture(self) -> None:
        self.assert_success(self.run_bootstrap())
        state = self.dest / "var/lib/g98-repro"
        provision_path = state / "provision.json"
        provision = json.loads(provision_path.read_text(encoding="utf-8"))
        for entry in provision["instances"]:
            entry.pop("apps_staged", None)
            entry["apps_installed"] = True
            entry["packages_installed"] = list(APKS)
        provision_path.write_text(json.dumps(provision, indent=2) + "\n", encoding="utf-8")
        for name in ("runtime.json", "kernel.json"):
            path = state / name
            record = json.loads(path.read_text(encoding="utf-8"))
            record["staged"] = False
            if name == "runtime.json":
                record["daemon_reload"] = True
                record["host_runtime_initialized"] = True
            path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        for index in range(1, 6):
            data = self.dest / ("srv/vmdata/wx%d" % index)
            wifi = data / "local/tmp/g98-wifi.prop"
            modem = data / "vendor/radio/modem.prop"
            modem.parent.mkdir(parents=True, exist_ok=True)
            wifi.write_text(self.wifi_properties(), encoding="utf-8")
            modem.write_text(self.modem_properties(), encoding="utf-8")

    def run_live_python_double(self, failure: str | None = None) -> list[tuple[list[str], dict]]:
        """Execute the live verifier with only in-process command/open doubles."""
        shell = (ROOT / "verify.sh").read_text(encoding="utf-8")
        marker = "python3 - \"$MANIFEST\" \"$NO_PROVISION\" \"$SKIP_KERNEL\" <<'PY'\n"
        source = shell.split(marker, 1)[1].split("\nPY\n", 1)[0]
        document = json.loads(self.manifest.read_text(encoding="utf-8"))
        expected_id = document["android"]["image_id"]
        calls: list[tuple[list[str], dict]] = []
        mountinfo = ["29 1 7:0 / / ro,relatime - ext4 /dev/loop0 ro"]
        mountinfo.extend(
            "40 1 7:%d / /system/apex/%s ro,relatime - ext4 /dev/loop%d ro" % (index, apex, index)
            for index, apex in enumerate(APEX, 1)
        )
        original_open = open

        def fake_open(file, mode="r", *args, **kwargs):
            if str(file) == "/var/lib/g98-repro/runtime.json":
                return io.StringIO(json.dumps({"enabled_units": ["g98-api.service"]}))
            return original_open(file, mode, *args, **kwargs)

        def fake_check_output(args, **kwargs):
            args = list(args)
            calls.append((args, dict(kwargs)))
            if args[:3] == ["docker", "image", "inspect"]:
                return expected_id + "\n"
            if args[0] == "systemctl":
                if args[1] == "is-enabled":
                    if failure == "disabled-managed" and args[2] == "g98-wx@1.service":
                        return "disabled\n"
                    return "enabled\n"
                if args[1] == "is-active":
                    if failure == "inactive-unit" and args[2] == "g98-wx1-rescan.timer":
                        return "inactive\n"
                    return "active\n"
                if args[1] == "show":
                    if args[2] == "--property=ActiveState":
                        if failure == "unsettled-unit" and args[4] == "g98-wx1-ap-recovery.service":
                            return "failed\n"
                        return "inactive\n" if args[4].endswith("-ap-recovery.service") else "active\n"
                    return "loaded\n"
            if args[:2] == ["docker", "inspect"]:
                return json.dumps([{"State": {"Running": True}, "Image": expected_id}])
            if args[:2] == ["docker", "exec"]:
                name = args[2]
                command = args[3:]
                if command == ["cat", "/proc/1/mountinfo"]:
                    return "\n".join(mountinfo) + "\n"
                if command[:2] == ["ip", "-o"]:
                    return "2: wlan0    inet 192.168.99.%d/24 scope global wlan0\n" % (10 + int(name[2:]))
                if command == ["dumpsys", "connectivity"]:
                    if failure == "invalid-network":
                        return "Active default network: 101\nNetworkAgentInfo{ network{101} Transports: CELLULAR VALIDATED }\n"
                    return "Active default network: 101\nNetworkAgentInfo{ network{101} Transports: WIFI Capabilities: INTERNET VALIDATED }\n"
                if command[:2] == ["dumpsys", "package"]:
                    package = next(item for item in document["apps"]["packages"] if item["package"] == command[2])
                    return "versionName=%s\nversionCode=%d minSdk=%d targetSdk=%d\n" % (
                        package["version_name"], package["version_code"], package["min_sdk"], package["target_sdk"],
                    )
                if command[:2] == ["sh", "-c"]:
                    script = command[2]
                    if "ip route get 223.5.5.5" in script:
                        if failure == "no-route":
                            raise subprocess.CalledProcessError(1, args)
                        return "223.5.5.5 via 192.168.99.1 dev wlan0 src 192.168.99.11\n"
                    if "nslookup www.baidu.com 223.5.5.5" in script:
                        if failure == "dns":
                            raise subprocess.CalledProcessError(1, args)
                        return ""
                    if "ping -c 1 -W 3 223.5.5.5" in script:
                        if failure == "public":
                            raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 12))
                        return "1 packets transmitted, 1 received\n"
                    if script.startswith("found=0"):
                        return ""
            raise AssertionError("unexpected live command: %r" % (args,))

        argv = ["verify-live-offline", str(self.manifest), "0", "1"]
        with mock.patch.object(sys, "argv", argv), mock.patch("builtins.open", new=fake_open), \
                mock.patch.object(subprocess, "check_output", new=fake_check_output), mock.patch("builtins.print"):
            if failure:
                expected = {
                    "disabled-managed": "managed unit is not enabled",
                    "unsettled-unit": "present per-instance unit is not settled: g98-wx1-ap-recovery.service (failed)",
                    "invalid-network": "default network is not WIFI+VALIDATED",
                    "no-route": "has no Wi-Fi default route",
                    "dns": "domestic DNS check failed or timed out",
                    "public": "public connectivity check failed or timed out",
                }[failure]
                with self.assertRaises(SystemExit) as caught:
                    exec(compile(source, "<verify-live-offline>", "exec"), {"__name__": "__main__"})
                self.assertIn(expected, str(caught.exception))
            else:
                exec(compile(source, "<verify-live-offline>", "exec"), {"__name__": "__main__"})
        return calls

    def real_resource_functions(self) -> dict:
        shell = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        marker = "# G98_REPRO_REAL_RESOURCE_CHECK\n"
        source = shell.split(marker, 1)[1].split("\nPY\n", 1)[0]
        namespace = {"__name__": "offline_preflight_test"}
        exec(compile(source, "<real-resource-preflight>", "exec"), namespace)
        return namespace

    def test_real_resource_thresholds_parsing_order_and_destdir_bypass(self) -> None:
        functions = self.real_resource_functions()
        gib = functions["GIB"]
        memory_12 = "MemTotal: %d kB\nMemFree: 1 kB\n" % (12 * 1024 ** 2)
        self.assertEqual(functions["parse_memtotal_kib"](memory_12), 12 * 1024 ** 2)
        self.assertEqual(functions["check_resources"](45 * gib, memory_12), 12 * gib)
        self.assertEqual(functions["check_resources"](90 * gib, "MemTotal: %d kB\n" % (16 * 1024 ** 2)), 16 * gib)
        for available, meminfo, expected in (
            (45 * gib - 1, memory_12, "at least 45 GiB free"),
            (45 * gib, "MemTotal: %d kB\n" % (12 * 1024 ** 2 - 1), "at least 12 GiB RAM"),
        ):
            with self.subTest(expected=expected), self.assertRaises(SystemExit) as caught:
                functions["check_resources"](available, meminfo)
            self.assertIn(expected, str(caught.exception))
        for malformed in ("", "MemTotal: twelve kB\n", "MemTotal: 12582912 MB\n", "MemTotal: 1 kB\nMemTotal: 2 kB\n"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                functions["parse_memtotal_kib"](malformed)
        shell = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        preflight = shell.split("preflight() {", 1)[1].split("\nfetch_assets() {", 1)[0]
        branch = preflight.index("  else")
        check = preflight.index("# G98_REPRO_REAL_RESOURCE_CHECK")
        branch_end = preflight.index("  fi", check)
        owner = preflight.index("  assert_new_install")
        assets = preflight.index('  mkdir -p -- "$ASSET_DIR"')
        self.assertLess(branch, check)
        self.assertLess(check, branch_end)
        self.assertLess(branch_end, owner)
        self.assertLess(owner, assets)
        result = self.run_bootstrap("--skip-kernel", "--no-provision")
        self.assert_success(result)
        self.assertIn("destdir rehearsal: host architecture, disk/RAM", result.stdout)
        self.assertNotIn("real preflight: / available=", result.stdout)
        self.assertFalse(self.command_log.exists())

    def test_destdir_forbids_generated_identity_files_without_value_leaks(self) -> None:
        self.assert_success(self.run_bootstrap())
        for relative, content in (
            ("local/tmp/g98-wifi.prop", self.wifi_properties()),
            ("vendor/radio/modem.prop", self.modem_properties()),
        ):
            with self.subTest(relative=relative):
                path = self.dest / "srv/vmdata/wx1" / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                result = self.run_static_python()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("board-generated identity file in rehearsal", result.stderr)
                self.assertNotIn("REPRO_TEST_PSK_CANARY", result.stdout + result.stderr)
                self.assertNotIn("REPRO_TEST_IMSI_CANARY", result.stdout + result.stderr)
                path.unlink()

    def test_real_static_requires_generated_identity_fields_without_value_leaks(self) -> None:
        self.prepare_real_static_fixture()
        self.assert_success(self.run_static_python(real_layout=True))
        for relative, remove, field, canary in (
            ("local/tmp/g98-wifi.prop", "brand=REPRO_TEST_BRAND\n", "brand", "REPRO_TEST_PSK_CANARY"),
            ("vendor/radio/modem.prop", "iccid=89860000000000000000\n", "iccid", "REPRO_TEST_IMSI_CANARY"),
        ):
            with self.subTest(relative=relative):
                path = self.dest / "srv/vmdata/wx1" / relative
                original = path.read_text(encoding="utf-8")
                path.write_text(original.replace(remove, ""), encoding="utf-8")
                result = self.run_static_python(real_layout=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("missing/empty generated property fields", result.stderr)
                self.assertIn(field, result.stderr)
                self.assertNotIn(canary, result.stdout + result.stderr)
                path.write_text(original, encoding="utf-8")

    def test_booted_instance_rootfs_may_drift_but_never_change_size(self) -> None:
        self.prepare_real_static_fixture()
        self.assert_success(self.run_static_python(real_layout=True))
        state = self.dest / "var/lib/g98-repro"
        provision_path = state / "provision.json"
        provision = json.loads(provision_path.read_text(encoding="utf-8"))
        for entry in provision["instances"]:
            entry["rootfs_booted"] = True
        provision_path.write_text(json.dumps(provision, indent=2) + "\n", encoding="utf-8")
        image = self.dest / "srv/rootfs/wx1/rootfs.ext4"
        payload = bytearray(image.read_bytes())
        payload[-1] ^= 0xFF
        image.write_bytes(bytes(payload))
        # Android rewrote a block after first boot: the template hash no longer applies.
        self.assert_success(self.run_static_python(real_layout=True))
        image.write_bytes(bytes(payload) + b"grown")
        result = self.run_static_python(real_layout=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("booted rootfs size mismatch: wx1", result.stderr)


    def test_unpatched_hwsim_module_is_fatal(self) -> None:
        self.prepare_real_static_fixture()
        self.assert_success(self.run_static_python(real_layout=True))
        module = self.dest / "lib/modules" / KREL / "kernel/drivers/net/wireless/virtual/mac80211_hwsim.ko"
        self.assertTrue(module.is_file())
        module.write_bytes(b"\x7fELF unpatched fixture" + bytes(8))
        result = self.run_static_python(real_layout=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lacks the platform-bus fix", result.stderr)

    def test_live_units_wifi_validated_and_bounded_network_offline(self) -> None:
        calls = self.run_live_python_double()
        commands = [args for args, _ in calls]
        for index in range(1, 6):
            self.assertIn(["systemctl", "is-enabled", "g98-wx@%d.service" % index], commands)
            for unit in ("g98-wx%d-ap-recovery.service" % index, "g98-wx%d-rescan.timer" % index):
                self.assertIn(["systemctl", "show", "--property=LoadState", "--value", unit], commands)
                self.assertIn(["systemctl", "is-enabled", unit], commands)
                # The recovery helper legitimately exits after one restore; verify reads ActiveState
                # and only rejects states that are neither active nor inactive.
                self.assertIn(["systemctl", "show", "--property=ActiveState", "--value", unit], commands)
        self.assertTrue(any(args[3:] == ["dumpsys", "connectivity"] for args in commands if args[:2] == ["docker", "exec"]))
        bounded = [
            (args, kwargs) for args, kwargs in calls
            if args[:4] == ["docker", "exec", "wx1", "sh"] and "223.5.5.5" in args[-1] and "route get" not in args[-1]
        ]
        self.assertEqual(len(bounded), 2)
        self.assertTrue(all(kwargs.get("timeout") == 12 for _, kwargs in bounded))
        self.assertTrue(all("timeout 8" in args[-1] for args, _ in bounded))
        for failure in ("disabled-managed", "unsettled-unit", "invalid-network", "no-route", "dns", "public"):
            with self.subTest(failure=failure):
                self.run_live_python_double(failure)

    def test_bash_n(self) -> None:
        for name in ("bootstrap.sh", "verify.sh"):
            result = subprocess.run([self.bash, "-n", name], cwd=ROOT, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, name + ": " + result.stderr)

    def test_full_destdir_isolated_and_same_owner_resume(self) -> None:
        sentinel = self.base / "host-sentinel"
        sentinel.write_text("must remain unchanged", encoding="utf-8")
        result = self.run_bootstrap()
        self.assert_success(result)
        self.assertIn("PASS (destdir rehearsal)", result.stdout)
        self.assertFalse(self.command_log.exists(), self.command_log.read_text() if self.command_log.exists() else "")
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "must remain unchanged")
        for forbidden in ("/etc/g98-repro-test-marker", "/srv/g98-repro-test-marker"):
            self.assertFalse(Path(forbidden).exists())
        state = self.dest / "var/lib/g98-repro"
        owner = json.loads((state / "install-owner.json").read_text(encoding="utf-8"))
        provision = json.loads((state / "provision.json").read_text(encoding="utf-8"))
        self.assertEqual(owner["manifest_sha256"], digest(self.manifest))
        self.assertEqual(provision["owner_id"], owner["install_id"])
        self.assertEqual(len(provision["instances"]), 5)
        # A fresh board has no /srv/redroid/hal; wx-start.sh needs it as the HAL source
        # before the first container boots, so provisioning seeds it from the template.
        for name in ("sensors-hal.dex", "sensors_trace.bin.gz"):
            self.assertEqual(
                (self.dest / "srv/redroid/hal" / name).read_text(),
                (self.dest / "srv/vmdata/wx1/local/hal" / name).read_text(),
            )
        token_path = self.dest / "etc/g98/cloudphone.token"
        token = token_path.read_text(encoding="ascii")
        tls = (self.dest / "etc/g98/tls/console.key").read_bytes()
        seeds = [(self.dest / ("srv/vmdata/wx%d/local/tmp/g98-sensors-seed.txt" % index)).read_text("ascii") for index in range(1, 6)]
        self.assertEqual(len(set(seeds)), 5)
        self.assertEqual(json.loads((state / "kernel.json").read_text())["release"], KREL)
        self.assertTrue((self.dest / "boot" / ("vmlinuz-" + KREL)).is_file())
        self.assertTrue((self.dest / "lib/modules" / KREL / "modules.dep").is_file())
        for name in (
            "etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf",
            "etc/modules-load.d/g98-egress.conf", "etc/modules-load.d/g98-iptables.conf",
            "etc/modules-load.d/g98_battery.conf", "etc/sysctl.d/99-g98-memory.conf",
            "etc/sysctl.d/99-g98-coredump.conf",
        ):
            self.assertTrue((self.dest / name).is_file(), name)
        self.assertTrue(json.loads((state / "image.json").read_text())["host_docker_used"] is False)
        # Rehearsal private material is produced by a test double and never published as an asset.
        self.assertTrue(tls)
        resumed = self.run_bootstrap()
        self.assert_success(resumed)
        self.assertEqual(token_path.read_text(encoding="ascii"), token)
        self.assertEqual((self.dest / "etc/g98/tls/console.key").read_bytes(), tls)
        self.assertEqual(seeds, [(self.dest / ("srv/vmdata/wx%d/local/tmp/g98-sensors-seed.txt" % index)).read_text("ascii") for index in range(1, 6)])
        self.assertFalse(self.command_log.exists())

    def test_runtime_host_initialization_precedes_services(self) -> None:
        source = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        copy_at = source.index("  for directory in root etc usr srv; do")
        modules_at = source.index("    reload_kernel_modules\n")
        sysctl_at = source.index("    sysctl --system\n")
        enable_at = source.index("    systemctl enable docker.service")
        self.assertLess(copy_at, modules_at)
        self.assertLess(modules_at, sysctl_at)
        self.assertLess(sysctl_at, enable_at)
        self.assertIn(
            "    if systemctl is-active --quiet NetworkManager.service; then\n"
            "      # The unmanaged-wlan drop-in only matters where NM owns the radio; a refused reload must not abort the rebuild.\n"
            '      systemctl reload NetworkManager.service || echo "bootstrap: NetworkManager reload failed; continuing" >&2\n'
            "    fi",
            source,
        )
        self.assertNotRegex(source, r"systemctl\s+(?:restart|try-restart)\s+NetworkManager")
        self.assertIn(
            "    # The host Wi-Fi stack creates a per-instance g98-wifi.prop under /srv/vmdata as soon as it runs,\n"
            "    # and provisioning reads that tree as unrecorded instance data. Hold it back until wx1..5 exist.\n"
            "    systemctl stop g98-wifi-ap.service g98-netup.service 2>/dev/null || true\n",
            source,
        )
        self.assertIn('        case "$unit" in g98-wifi-ap.service | g98-netup.service) continue ;; esac\n', source)
        self.assertIn("  systemctl start g98-netup.service 2>/dev/null || true\n", source)
        self.assertIn("  if [[ -n \"${G98_REPRO_ASSET_CACHE:-}\" && -d \"${G98_REPRO_ASSET_CACHE}\" ]]; then\n", source)
        self.assertIn(
            "      # Only enable here: the recovery unit needs g98-wifi-ap.service to be up (Requisite=), and the\n"
            "      # AP is deliberately held back until every instance exists. attach_wifi_network starts them.\n"
            '      [[ -f "/etc/systemd/system/$unit" ]] && systemctl enable "$unit"\n',
            source,
        )
        self.assertIn('      systemctl is-active --quiet "$unit" || systemctl start "$unit" || echo "bootstrap: $unit did not start; continuing" >&2\n', source)
        self.assertLess(source.index("G98_REPRO_ASSET_CACHE"), source.index('"$SCRIPT_DIR/fetch.py" --manifest'))
        verifier = (ROOT / "verify.sh").read_text(encoding="utf-8")
        for name in (
            "etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf",
            "etc/modules-load.d/g98-egress.conf", "etc/modules-load.d/g98-iptables.conf",
            "etc/modules-load.d/g98_battery.conf", "etc/sysctl.d/99-g98-memory.conf",
            "etc/sysctl.d/99-g98-coredump.conf",
        ):
            self.assertIn(name, source)
            self.assertIn(name, verifier)

    def test_reboot_resume_contract_is_fail_closed(self) -> None:
        source = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
        self.assertIn("exit 75", source)
        self.assertIn("reboot-required.json", source)
        self.assertIn("rerun this exact command", source.lower())
        self.assertNotRegex(source, r"(?m)^\s*(reboot|shutdown)\b")
        # A same-owner rerun is exercised dynamically by the full destdir test;
        # the real uname/KREL branch stops before runtime/image/provision with exit 75.
        self.assertLess(source.index("exit 75"), source.index("install_runtime() {"))

    def test_manifest_change_refuses_owned_target_without_modifying_secrets(self) -> None:
        self.assert_success(self.run_bootstrap())
        token_path = self.dest / "etc/g98/cloudphone.token"
        before = token_path.read_bytes()
        owner_before = (self.dest / "var/lib/g98-repro/install-owner.json").read_bytes()
        document = json.loads(self.manifest.read_text(encoding="utf-8"))
        document["source"]["revision"] = "different-manifest-must-not-resume"
        self.manifest.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("install ownership refused", result.stderr)
        self.assertEqual(token_path.read_bytes(), before)
        self.assertEqual((self.dest / "var/lib/g98-repro/install-owner.json").read_bytes(), owner_before)

    def test_unowned_existing_data_is_refused(self) -> None:
        occupied = self.dest / "srv/vmdata/wx1"
        occupied.mkdir(parents=True)
        (occupied / "keep").write_text("do not delete", encoding="utf-8")
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no install-owner.json", result.stderr)
        self.assertEqual((occupied / "keep").read_text(encoding="utf-8"), "do not delete")
        self.assertFalse((self.dest / "var/lib/g98-repro/install-owner.json").exists())
        self.assertFalse(self.command_log.exists())

    def test_archive_path_traversal_is_rejected_inside_destdir(self) -> None:
        document = json.loads(self.manifest.read_text(encoding="utf-8"))
        for asset in document["assets"]:
            if asset["role"] not in {"android-image", "runtime"}:
                asset["required"] = False
        runtime = next(item for item in document["assets"] if item["role"] == "runtime")
        bad_archive = self.assets / "runtime.tar.gz"
        with tarfile.open(bad_archive, "w:gz") as archive:
            payload = b"escape"
            info = tarfile.TarInfo("../escape")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        runtime["url"] = bad_archive.as_uri()
        runtime["sha256"] = digest(bad_archive)
        runtime["size"] = bad_archive.stat().st_size
        self.manifest.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        result = self.run_bootstrap("--skip-kernel", "--no-provision")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("path traversal", result.stderr)
        self.assertFalse((self.base / "escape").exists())
        self.assertFalse((self.dest / "escape").exists())
        self.assertFalse(self.command_log.exists())

    def test_archive_private_material_is_rejected(self) -> None:
        document = json.loads(self.manifest.read_text(encoding="utf-8"))
        for asset in document["assets"]:
            if asset["role"] not in {"android-image", "runtime"}:
                asset["required"] = False
        source = self.base / "bad-runtime-source"
        build_runtime(source)
        put(source, "root/.ssh/config", "Host forbidden\n")
        write_sums(source, files_manifest=True)
        archive_path = self.assets / "runtime.tar.gz"
        make_tar(source, archive_path)
        runtime = next(item for item in document["assets"] if item["role"] == "runtime")
        runtime["sha256"] = digest(archive_path)
        runtime["size"] = archive_path.stat().st_size
        self.manifest.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        result = self.run_bootstrap("--skip-kernel", "--no-provision")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("private material name", result.stderr)
        self.assertFalse((self.dest / "root/.ssh").exists())


class ManifestBuildTests(unittest.TestCase):
    """release/build_manifest.py composes the lock file from a real export tree."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="g98-manifest-test-")
        self.base = Path(self.temp.name)
        sys.path.insert(0, str(Path(__file__).with_name("build_manifest.py").parent))
        import build_manifest

        self.build_manifest = build_manifest
        self.template = {
            "schema_version": 1,
            "release": {"repository": "OWNER/REPO", "tag": "PLACEHOLDER"},
            "source": {"revision": "DEADBEEF", "built_at_utc": "PLACEHOLDER"},
            "android": {"image_ref": "g98/redroid:13", "image_id": "sha256:" + "0" * 64,
                        "instances": ["wx1"]},
            "apps": {"packages": []},
            "assets": [
                {"role": "base-os", "name": "base.img.gz", "url": None, "sha256": None,
                 "size": None, "required": False},
                {"role": "runtime", "name": "runtime.tar.gz", "url": None, "sha256": None,
                 "size": None, "required": True},
                {"role": "provenance", "name": "provenance.tar.gz", "url": None,
                 "sha256": None, "size": None, "required": False},
            ],
        }

    def tearDown(self) -> None:
        sys.path.pop(0)
        self.temp.cleanup()

    def export_dir(self, files: dict[str, bytes]) -> Path:
        root = self.base / "export"
        root.mkdir(parents=True, exist_ok=True)
        lines = []
        for name, data in files.items():
            put(root, name, data)
            lines.append("%s  %s" % (hashlib.sha256(data).hexdigest(), name))
        put(root, "SHA256SUMS", "\n".join(lines) + "\n")
        return root

    def test_fills_digest_and_size(self) -> None:
        root = self.export_dir({"runtime.tar.gz": b"runtime-bytes"})
        manifest = self.build_manifest.build(
            self.template, root, "OWNER/REPO", "v1", "f8ef8b6", "2026-12-13T00:00:00Z")
        runtime = next(item for item in manifest["assets"] if item["role"] == "runtime")
        provenance = next(item for item in manifest["assets"] if item["role"] == "provenance")
        self.assertEqual(runtime["sha256"], hashlib.sha256(b"runtime-bytes").hexdigest())
        self.assertEqual(runtime["size"], len(b"runtime-bytes"))
        self.assertIsNone(runtime["url"])
        self.assertIsNone(provenance["sha256"])
        self.assertEqual(manifest["release"]["tag"], "v1")

    def test_missing_required_asset_is_fatal(self) -> None:
        root = self.export_dir({})
        with self.assertRaises(SystemExit) as caught:
            self.build_manifest.build(
                self.template, root, "OWNER/REPO", "v1", "f8ef8b6", "2026-12-13T00:00:00Z")
        self.assertIn("runtime.tar.gz", str(caught.exception))

    def test_digest_mismatch_is_fatal(self) -> None:
        root = self.export_dir({"runtime.tar.gz": b"runtime-bytes"})
        put(root, "runtime.tar.gz", b"tampered")
        with self.assertRaises(SystemExit) as caught:
            self.build_manifest.build(
                self.template, root, "OWNER/REPO", "v1", "f8ef8b6", "2026-12-13T00:00:00Z")
        self.assertIn("does not match SHA256SUMS", str(caught.exception))


@unittest.skipUnless(shutil.which("git"), "git is not available")
class SyncTests(unittest.TestCase):
    """release/sync_cloudphone.py mirrors exactly what the project would commit."""

    def setUp(self) -> None:
        self.sync = sync_cloudphone
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "project"
        self.source.mkdir()
        put(self.source, ".gitignore", "*.log\nartifacts/\n")
        put(self.source, "README.md", "readme\n")
        put(self.source, "build/wx.sh", "#!/bin/sh\ntrue\n", 0o755)
        put(self.source, "notes.log", "noise\n")
        put(self.source, "artifacts/blob.bin", b"blob\n")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("-c", "user.name=sync", "-c", "user.email=sync@example.invalid",
                 "commit", "-q", "-m", "baseline")
        put(self.source, "later/new.py", "print('new')\n")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=str(self.source), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_copies_tracked_and_added_but_not_ignored(self) -> None:
        dest = self.base / "mirror"
        self.assertEqual(self.sync.main(["--source", str(self.source), "--dest", str(dest)]), 0)
        files = sorted(path.relative_to(dest).as_posix() for path in dest.rglob("*") if path.is_file())
        self.assertEqual(files, [".gitignore", "README.md", "build/wx.sh", "later/new.py"])

    def test_site_identity_table_and_ssh_helpers_are_never_copied(self) -> None:
        put(self.source, "build/wx-identities.conf", "wx1 aa:bb cc dd ee\n")
        put(self.source, "repro/_getscreen3.py", "password = 'not-a-real-one'\n")
        self.git("add", "-A")
        self.git("-c", "user.name=sync", "-c", "user.email=sync@example.invalid",
                 "commit", "-q", "-m", "site files")
        dest = self.base / "mirror"
        self.assertEqual(self.sync.main(["--source", str(self.source), "--dest", str(dest)]), 0)
        self.assertFalse((dest / "build/wx-identities.conf").exists())
        self.assertFalse((dest / "repro/_getscreen3.py").exists())

    def test_destination_inside_source_is_refused(self) -> None:
        dest = self.source / "mirror"
        self.assertEqual(self.sync.main(["--source", str(self.source), "--dest", str(dest)]), 2)
        self.assertFalse(dest.exists())

    def test_non_git_source_is_refused(self) -> None:
        plain = self.base / "plain"
        put(plain, "file.txt", "text\n")
        self.assertEqual(self.sync.main(["--source", str(plain), "--dest", str(self.base / "out")]), 2)

if __name__ == "__main__":
    unittest.main(verbosity=2)
