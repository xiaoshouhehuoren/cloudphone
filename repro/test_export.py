#!/usr/bin/env python3
"""Offline tests for export-golden.sh; no board services or real data are touched."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("export-golden.sh").resolve()
KREL = "6.18.0-test"
APEX_NAMES = [
    "com.android.tzdata", "com.android.adservices", "com.android.appsearch",
    "com.android.extservices", "com.android.ipsec", "com.android.media.swcodec",
    "com.android.mediaprovider", "com.android.neuralnetworks",
    "com.android.ondevicepersonalization", "com.android.os.statsd",
    "com.android.scheduling", "com.android.sdkext", "com.android.uwb",
]
STATIC_ASSETS = {
    "local/hal/android.hardware.thermal@2.0-service.mock": 480600,
    "local/hal/lar_patch2.so": 2278240,
    "local/hal/lmkd.real": 71040,
    "local/hal/sensors-hal.dex": 88364,
    "local/hal/sensors_trace.bin.gz": 15070277,
    "local/tmp/futexwake": 709512,
    "local/tmp/g98_sensors_trace.bin": 24504088,
    "local/tmp/inputd.jar": 3819,
}


def put(path: Path, data: bytes | str = b"data", mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode()
    path.write_bytes(data)
    path.chmod(mode)
    return path


def sparse(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        stream.truncate(size)


def bash_path(path: Path | str) -> str:
    """All test trees live beside the script, avoiding host-specific /c or /mnt mapping."""
    return Path(os.path.relpath(str(path), SCRIPT.parent)).as_posix()


def run_bash(
    body: str,
    root: Path | None = None,
    check: bool = True,
    args: list[Path | str] | None = None,
) -> subprocess.CompletedProcess:
    prefix = ""
    if root is not None:
        prefix = (
            "export G98_EXPORT_ROOT=%s G98_EXPORT_KREL=%s G98_EXPORT_HASH_LOG=\n"
            % (shlex.quote(bash_path(root)), shlex.quote(KREL))
        )
    prefix += "source ./%s\n" % SCRIPT.name
    # The packaged Windows Bash drops argv after -c when spawned by Windows Python.
    # Test paths are controlled, space-free relative names, so substitute them directly.
    for index, item in enumerate(args or [], 1):
        replacement = bash_path(item) if isinstance(item, Path) else str(item)
        body = body.replace("$%d" % index, replacement)
    result = subprocess.run(
        ["bash", "-c", prefix + body],
        cwd=SCRIPT.parent,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=120,
    )
    if check and result.returncode:
        raise AssertionError(
            "bash failed (%d)\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (result.returncode, result.stdout, result.stderr)
        )
    return result


class ExportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="g98-export-test-", dir=SCRIPT.parent)
        self.base = Path(self.temp.name)
        self.root = self.base / "fake-root"
        self.root.mkdir()
        self.out = self.base / "out"
        self.out.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_wx5_managed_stop_allows_removed_container(self) -> None:
        mock = self.base / "managed-stop-mock.sh"
        mock.write_text(r'''MOCK_RUNNING=true
systemctl() {
  if [ "$1" = is-active ] && [ "$3" = g98-wx@5.service ]; then return 0; fi
  if [ "$1" = is-active ]; then return 1; fi
  if [ "$1" = stop ] && [ "$2" = g98-wx@5.service ]; then MOCK_RUNNING=absent; return 0; fi
  return 1
}
docker() {
  if [ "$1" = inspect ]; then
    if [ "$MOCK_RUNNING" = absent ]; then printf '\n'; return 1; fi
    printf '%s\n' "$MOCK_RUNNING"
    return 0
  fi
  if [ "$1" = exec ] && [ "$3" = getprop ]; then printf '1\n'; return 0; fi
  if [ "$1" = exec ] && [ "$3" = sync ]; then return 0; fi
  if [ "$1" = stop ]; then MOCK_RUNNING=false; return 0; fi
  return 1
}
e2fsck() { :; }
losetup() { :; }
stop_wx5
[[ $WX5_NEEDS_RESTORE == 1 && $MOCK_RUNNING == absent ]]
''', encoding="utf-8", newline="\n")
        run_bash("source %s\n" % bash_path(mock))

    def test_kernel_collect_single_argument_contract(self) -> None:
        for rel in (
            f"boot/vmlinuz-{KREL}", f"boot/uInitrd-{KREL}",
            f"boot/System.map-{KREL}", f"boot/config-{KREL}",
            f"boot/dtb-{KREL}/board.dtb", f"lib/modules/{KREL}/test.ko",
        ):
            put(self.root / rel, rel)
        source = self.root / "root/kbuild/linux-6.18.y"
        put(source / ".config", "CONFIG_TEST=y\n")
        tracked = put(source / "board.c", "int board = 1;\n")
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        subprocess.run(["git", "-C", str(source), "add", ".config", "board.c"], check=True)
        subprocess.run([
            "git", "-C", str(source), "-c", "user.name=Test", "-c", "user.email={{EMAIL_wnhtnfqw}}",
            "commit", "-q", "-m", "baseline",
        ], check=True)
        tracked.write_text("int board = 2;\n", encoding="utf-8")
        dest = self.out / "kernel"
        run_bash('collect_kernel "$1"', self.root, args=[dest])
        self.assertTrue((dest / f"boot/vmlinuz-{KREL}").is_file())
        self.assertTrue((dest / f"lib/modules/{KREL}/test.ko").is_file())
        self.assertTrue((dest / "source/.config").is_file())
        self.assertIn("board.c", (dest / "source/g98-linux.diff").read_text(encoding="utf-8"))

    def make_required_runtime(self) -> str:
        put(self.root / "etc/g98/policy-full3.bin", "policy")
        wx_start = put(self.root / "srv/redroid/wx-start.sh", "#!/bin/sh\nexit 0\n", 0o755)
        put(self.root / "srv/redroid/wx-touchd.py", "print('touch')\n")
        for rel in (
            "etc/NetworkManager/conf.d/99-g98-unmanaged-wlan.conf",
            "etc/modules-load.d/g98-egress.conf", "etc/modules-load.d/g98-iptables.conf",
            "etc/modules-load.d/g98_battery.conf", "etc/sysctl.d/99-g98-memory.conf",
            "etc/sysctl.d/99-g98-coredump.conf",
        ):
            put(self.root / rel, "# test config\n")
        return hashlib.sha256(wx_start.read_bytes()).hexdigest()

    def test_runtime_allowlist_and_exclusions(self) -> None:
        wx_hash = self.make_required_runtime()
        put(self.root / "root/g98-camd.py", "print('camera')\n", 0o700)
        put(self.root / "root/v4l2keep", "binary")
        put(self.root / "root/persona.py", "PERSONA = {}\n")
        put(self.root / "root/.persona-secret", "private")
        put(self.root / "root/not-allowed.py", "print('no')\n")
        put(self.root / "root/cloudphone.token", "private")
        put(self.root / "root/wx-identities.conf", "private")
        put(self.root / "root/.ssh/id_ed25519", "private")
        put(self.root / "root/artifacts/keep.so", "keep")
        put(self.root / "root/artifacts/old.so.bak", "old")
        put(self.root / "root/artifacts/cloudphone.token", "private")
        put(self.root / "root/artifacts/nested/keep.bin", "keep")
        put(self.root / "root/artifacts/.ssh/config", "private")
        put(self.root / "root/l23-stage2/keep.sh", "exit 0\n")
        put(self.root / "root/l23-stage2/_stage2_gen_domain_permissive.py", "bad")
        put(self.root / "root/l23-stage2/tests/run_regression.sh", "bad")
        put(self.root / "root/l23-stage2/tests/keep.sh", "exit 0\n")
        put(self.root / "root/rt-hooks/hook.so", "hook")
        put(self.root / "root/rt-hooks/trace.log", "log")
        put(self.root / "usr/local/bin/g98-memlimit.sh", "exit 0\n", 0o700)
        put(self.root / "usr/local/bin/g98-tcp-keepalive", "binary", 0o700)
        put(self.root / "usr/local/bin/unrelated", "no")
        put(self.root / "usr/local/sbin/g98-wx5-ap-recovery", "exit 0\n", 0o700)
        put(self.root / "etc/systemd/system/g98-camd.service", "[Service]\nExecStart=/root/g98-camd.py\n")
        put(self.root / "etc/systemd/system/g98-camd.service.d/10-runtime.conf", "[Service]\nLimitNOFILE=4096\n")
        put(self.root / "etc/systemd/system/g98-camd.service.d/20-secret.conf", "private")
        put(self.root / "etc/systemd/system/g98-wx5-ap-recovery.service", "[Service]\n")
        put(self.root / "etc/systemd/system/g98-wx5-rescan.service", "[Service]\n")
        put(self.root / "etc/systemd/system/g98-wx5-rescan.timer", "[Timer]\n")
        put(self.root / "etc/systemd/system/g98-backend-tunnel.service", "[Service]\nUser=private\n")
        put(self.root / "etc/systemd/system/g98-persona-audit.service", "[Service]\n")
        put(self.root / "etc/systemd/system/unrelated.service", "[Service]\n")
        put(self.root / "etc/systemd/system/g98-webconsole.service", "[Service]\nWorkingDirectory=/root/webconsole\n")
        for rel in ("server.py", "static/app.js", "static/index.html", "static/style.css"):
            put(self.root / ("root/webconsole/" + rel), "static code")
        for rel in ("env", "boards.json", "cert.pem", "key.pem", "__pycache__/server.pyc", "server.py.bak"):
            put(self.root / ("root/webconsole/" + rel), "private")
        dest = self.out / "runtime"
        command = (
            "WX_START_SHA256=%s; " % wx_hash
            + 'collect_runtime "$1"; write_manifest "$1" "$1/FILES.manifest"; '
            + 'write_tree_sums "$1"; validate_tree "$1"; validate_sums "$1"'
        )
        run_bash(command, self.root, args=[dest])
        for rel in (
            "root/g98-camd.py", "root/v4l2keep", "root/persona.py", "root/artifacts/keep.so",
            "srv/redroid/wx-touchd.py",
            "root/l23-stage2/tests/keep.sh", "srv/redroid/wx-start.sh",
            "usr/local/bin/g98-tcp-keepalive", "usr/local/sbin/g98-wx5-ap-recovery",
            "etc/systemd/system/g98-camd.service.d/10-runtime.conf",
            "etc/systemd/system/g98-wx5-ap-recovery.service",
            "etc/systemd/system/g98-wx5-rescan.service", "etc/systemd/system/g98-wx5-rescan.timer",
            "etc/systemd/system/g98-webconsole.service", "root/webconsole/server.py",
            "root/webconsole/static/app.js", "root/webconsole/static/index.html",
            "root/webconsole/static/style.css", "FILES.manifest", "SHA256SUMS",
        ):
            self.assertTrue((dest / rel).is_file(), rel)
        self.assertIn("g98-webconsole.service included", (dest / "RUNTIME-SCOPE.txt").read_text())
        self.assertIn("FILES.manifest", (dest / "SHA256SUMS").read_text())
        for rel in (
            "root/not-allowed.py", "root/cloudphone.token", "root/wx-identities.conf", "root/.persona-secret",
            "root/.ssh/id_ed25519", "root/artifacts/old.so.bak",
            "root/artifacts/cloudphone.token", "root/artifacts/.ssh/config",
            "root/l23-stage2/_stage2_gen_domain_permissive.py",
            "root/l23-stage2/tests/run_regression.sh", "root/rt-hooks/trace.log",
            "usr/local/bin/unrelated", "etc/systemd/system/g98-backend-tunnel.service",
            "etc/systemd/system/g98-persona-audit.service",
            "etc/systemd/system/g98-camd.service.d/20-secret.conf",
            "etc/systemd/system/unrelated.service", "root/webconsole/env",
            "root/webconsole/boards.json", "root/webconsole/cert.pem", "root/webconsole/key.pem",
            "root/webconsole/__pycache__/server.pyc", "root/webconsole/server.py.bak",
        ):
            self.assertFalse((dest / rel).exists(), rel)
        result = run_bash(
            "WX_START_SHA256=%s; collect_runtime \"$1\"" % ("0" * 64),
            self.root, check=False, args=[self.out / "bad-pin"],
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("wx-start.sh live SHA256 mismatch", result.stderr)

    def test_webconsole_incomplete_closure_omits_unit(self) -> None:
        wx_hash = self.make_required_runtime()
        put(self.root / "etc/systemd/system/g98-webconsole.service", "[Service]\nWorkingDirectory=/root/webconsole\n")
        put(self.root / "root/webconsole/server.py", "print('console')\n")
        dest = self.out / "runtime"
        run_bash("WX_START_SHA256=%s; collect_runtime \"$1\"; validate_tree \"$1\"" % wx_hash, self.root, args=[dest])
        self.assertFalse((dest / "etc/systemd/system/g98-webconsole.service").exists())
        self.assertFalse((dest / "root/webconsole/server.py").exists())
        self.assertIn("g98-webconsole.service omitted", (dest / "RUNTIME-SCOPE.txt").read_text())

    def test_forbidden_names_fail_closed(self) -> None:
        result = run_bash(
            'copy_one /root/cloudphone.token "$1"',
            self.root,
            check=False,
            args=[self.out / "copied"],
        )
        self.assertNotEqual(result.returncode, 0)
        denied = self.out / "denied"
        put(denied / "g98-tls.key", "not really a key")
        result = run_bash('validate_tree "$1"', check=False, args=[denied])
        self.assertNotEqual(result.returncode, 0)

    def test_secret_content_is_rejected(self) -> None:
        samples = {
            "openssh.bin": b"-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU=\n-----END OPENSSH PRIVATE KEY-----\n",
            "token.conf": b"Environment=CLOUDPHONE_TOKEN=not-for-release-123\n",
            "proxy.conf": b"proxy=http://user:{{PASSWORD_aoh2rvug}}@example.invalid:8080\n",
            "{{PASSWORD_9uqdt3xy}}.py": b"password = 'hardcoded-password'\n",
            "api.conf": b"api_key: abcdef123456\n",
            "bypass.conf": b"token=placeholder password=topsecret\n",
            "wifi.conf": b'wpa_passphrase = "actual-local-secret"\n',
        }
        for name, data in samples.items():
            with self.subTest(name=name):
                case = self.base / ("secret-" + name)
                put(case / "payload.bin", data)
                result = run_bash('validate_tree "$1"', check=False, args=[case])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("secret", result.stderr)

    def test_credential_detector_ignores_call_expressions(self) -> None:
        # 'X-G98-Token': api_token() is a header lookup, not a hard-coded secret.
        case = self.base / "call-expression"
        put(case / "root/console3.py",
            "headers = {'X-G98-Token': api_token()}\n"
            "request = fetch(cloudphone_token=read_token())\n")
        run_bash('validate_tree "$1"', args=[case])

    def test_credential_detector_ignores_self_named_placeholders(self) -> None:
        # A commented config example names the field twice: "token": "token" is not a secret.
        case = self.base / "self-named-placeholder"
        put(case / "root/mediamtx_dir/mediamtx.yml",
            '#   "Auth-Token": "auth-token",\n')
        run_bash('validate_tree "$1"', args=[case])
        leak = self.base / "real-credential"
        put(leak / "root/mediamtx_dir/mediamtx.yml", "Auth-Token: sitetok3n9\n")
        result = run_bash('validate_tree "$1"', check=False, args=[leak])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret", result.stderr)

    def test_binary_image_is_not_assignment_scanned(self) -> None:
        # Android images embed hidl names: android.hidl.token::ITokenManager is not a credential.
        case = self.base / "binary-image"
        put(case / "rootfs.ext4", b"\x00rootfs\x00android.hidl.token::ITokenManager\x00psk:0123456789abcdef\x00")
        run_bash('validate_tree "$1"', args=[case])
        text = self.base / "text-note"
        put(text / "root/notes.txt", "psk:0123456789abcdef\n")
        result = run_bash('validate_tree "$1"', check=False, args=[text])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret", result.stderr)

    def test_pem_labels_without_body_are_not_private_keys(self) -> None:
        # Binary blobs such as ffmpeg embed OpenSSL PEM labels; only a real key has a base64 body.
        labels = b"\x00".join([b"-----BEGIN RSA PRIVATE KEY-----", b"-----BEGIN EC PRIVATE KEY-----",
                               b"-----BEGIN OPENSSH PRIVATE KEY-----"])
        case = self.base / "pem-labels"
        put(case / "root/ffmpeg", labels + b"\x00payload")
        run_bash('validate_tree "$1"', args=[case])

    def test_site_wifi_identity_is_sanitized(self) -> None:
        tree = self.base / "runtime-tree"
        put(tree / "root/g98-wifi-attach.sh",
            "SSID=${G98_WIFI_SSID:-}\nSSID=${SSID:-TP-LINK_X}\nPSK=${PSK:-localsite1}\n")
        run_bash('sanitize_site_identities "$1"', args=[tree])
        text = (tree / "root/g98-wifi-attach.sh").read_text(encoding="utf-8")
        self.assertNotIn("TP-LINK_X", text)
        self.assertNotIn("localsite1", text)
        self.assertIn("SSID=${SSID:-}\n", text)
        self.assertIn("PSK=${PSK:-}\n", text)

    def test_site_wifi_identity_drift_is_fatal(self) -> None:
        tree = self.base / "runtime-tree-drift"
        put(tree / "root/g98-wifi-attach.sh", "PSK=${PSK:-localsite1}\n")
        result = run_bash('sanitize_site_identities "$1"', check=False, args=[tree])
        self.assertNotEqual(result.returncode, 0)

    def test_tar_path_and_link_safety(self) -> None:
        def make_archive(name: str, members: list[tarfile.TarInfo]) -> Path:
            path = self.base / name
            with tarfile.open(path, "w:gz") as archive:
                for member in members:
                    payload = b"safe" if member.isfile() else None
                    archive.addfile(member, io.BytesIO(payload) if payload is not None else None)
            return path

        def regular(name: str) -> tarfile.TarInfo:
            member = tarfile.TarInfo(name)
            member.size = 4
            member.mode = 0o600
            return member

        unsafe = [
            make_archive("traversal.tar.gz", [regular("../escape")]),
            make_archive("absolute.tar.gz", [regular("/etc/passwd")]),
        ]
        link = tarfile.TarInfo("dir/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../../outside"
        unsafe.append(make_archive("link.tar.gz", [link]))
        hard = tarfile.TarInfo("hard")
        hard.type = tarfile.LNKTYPE
        hard.linkname = "/etc/passwd"
        unsafe.append(make_archive("hardlink.tar.gz", [hard]))
        fifo = tarfile.TarInfo("fifo")
        fifo.type = tarfile.FIFOTYPE
        unsafe.append(make_archive("fifo.tar.gz", [fifo]))
        for path in unsafe:
            with self.subTest(path=path.name):
                result = run_bash('validate_archive_metadata "$1"', check=False, args=[path])
                self.assertNotEqual(result.returncode, 0)

        good = self.base / "good.tar.gz"
        with tarfile.open(good, "w:gz") as archive:
            archive.addfile(regular("file.txt"), io.BytesIO(b"safe"))
            link = tarfile.TarInfo("dir/link")
            link.type = tarfile.SYMTYPE
            link.linkname = "../file.txt"
            archive.addfile(link)
        run_bash('validate_archive "$1"', args=[good])

    def test_repeatable_manifest_sums_and_archive(self) -> None:
        src = self.out / "payload"
        put(src / "b.txt", "bravo")
        put(src / "a.txt", "alpha")
        put(src / "sub/c.txt", "charlie")
        command = (
            'write_manifest "$1" "$1/FILES.manifest"; '
            'write_tree_sums "$1"; validate_tree "$1"; validate_sums "$1"; '
            'make_archive "$1" "$2/one.tar.gz"; '
            'make_archive "$1" "$2/two.tar.gz"; '
            'cmp "$2/one.tar.gz" "$2/two.tar.gz"; '
            'validate_archive "$2/one.tar.gz"'
        )
        run_bash(command, args=[src, self.out])
        first = (self.out / "one.tar.gz").read_bytes()
        run_bash(command, args=[src, self.out])
        self.assertEqual(first, (self.out / "one.tar.gz").read_bytes())
        manifest = (src / "FILES.manifest").read_text()
        self.assertEqual(manifest.splitlines(), sorted(manifest.splitlines(), key=lambda row: row.rsplit(" ", 1)[-1]))
        sums = (src / "SHA256SUMS").read_text().splitlines()
        self.assertTrue(any(row.endswith("FILES.manifest") for row in sums))

    def make_apks(self) -> None:
        put(self.root / "srv/redroid/apk/wechat879.apk", "wechat")
        put(self.root / "root/artifacts/workphone-agent.apk", "agent")
        put(self.root / "root/artifacts/workphone-probe.apk", "probe")
        put(self.root / "srv/redroid/apk/not-allowed.apk", "no")

    def test_apps_exact_contract_and_tamper_detection(self) -> None:
        self.make_apks()
        dest = self.out / "apps"
        run_bash(
            'collect_apps "$1"; validate_tree "$1"; validate_apps_layout "$1"',
            self.root,
            args=[dest],
        )
        self.assertEqual(
            {p.name for p in dest.iterdir()},
            {"SHA256SUMS", "wechat879.apk", "workphone-agent.apk", "workphone-probe.apk"},
        )
        put(dest / "wechat879.apk", "tampered")
        result = run_bash('validate_apps_layout "$1"', check=False, args=[dest])
        self.assertNotEqual(result.returncode, 0)

    def make_wx5(self) -> None:
        base = self.root / "srv/vmdata/wx5"
        put(base / "pivot-init", "#!/bin/sh\nexit 0\n", 0o755)
        rows = []
        for name in APEX_NAMES:
            data = ("apex:" + name).encode()
            digest = hashlib.sha256(data).hexdigest()
            put(base / ("local/apeximg/%s.img" % name), data)
            rows.append("%s 1 %s" % (name, digest))
        put(base / "local/apeximg/images.list", "\n".join(rows) + "\n")
        for rel, size in STATIC_ASSETS.items():
            sparse(base / rel, size)
        (base / "local/tmp/.sysmeta/empty_hwsim").mkdir(parents=True)
        for rel in (
            "local/apeximg/mount.log", "local/apeximg/extra.img", "local/accounts.db",
            "local/hal/g98-sensors-seed.txt", "local/tmp/g98-wifi.prop",
            "persona.json", "modem.prop", "local/tmp/not-allowed.bin",
        ):
            put(base / rel, "private")
        put(self.root / "srv/redroid/wx5.image_locked", b"")

    def test_wx5_boot_data_and_template_contract(self) -> None:
        self.make_wx5()
        dest = self.out / "template"
        put(dest / "rootfs.ext4", "rootfs")
        command = (
            'collect_wx5_boot_assets "$1"; write_tree_sums "$1"; '
            'validate_tree "$1"; validate_template_layout "$1"'
        )
        run_bash(command, self.root, args=[dest])
        self.assertEqual({p.name for p in dest.iterdir()}, {"rootfs.ext4", "boot-data", "SHA256SUMS"})
        self.assertTrue((dest / "boot-data/local/tmp/.sysmeta/empty_hwsim").is_dir())
        self.assertTrue((dest / "boot-data/image_locked").is_file())
        self.assertFalse((dest / "boot-data/local/apeximg/extra.img").exists())
        self.assertFalse((dest / "boot-data/local/apeximg/mount.log").exists())
        self.assertFalse((dest / "boot-data/local/accounts.db").exists())
        self.assertFalse((dest / "boot-data/local/tmp/not-allowed.bin").exists())
        self.assertFalse((dest / "boot-data/persona.json").exists())
        self.assertFalse((dest / "boot-data/modem.prop").exists())
        apex = dest / "boot-data/local/apeximg"
        self.assertEqual({p.name for p in apex.iterdir()}, {"images.list"} | {n + ".img" for n in APEX_NAMES})
        put(apex / "extra.img", "extra")
        result = run_bash(
            'write_tree_sums "$1"; validate_template_layout "$1"',
            check=False,
            args=[dest],
        )
        self.assertNotEqual(result.returncode, 0)
        (apex / "extra.img").unlink()
        put(dest / "boot-data/local/accounts.db", "private")
        result = run_bash(
            'write_tree_sums "$1"; validate_template_layout "$1"',
            check=False,
            args=[dest],
        )
        self.assertNotEqual(result.returncode, 0)


    def test_template_preflight_before_managed_stop(self) -> None:
        self.make_wx5()
        put(self.root / "srv/rootfs/wx5/rootfs.ext4", "rootfs")
        stage = self.out / "stage"
        stage.mkdir()
        run_bash('STAGE="$1"; HASH_LOG=; preflight_wx5_assets', self.root, args=[stage])
        self.assertFalse((stage / "wx5-preflight").exists())
        (self.root / "srv/vmdata/wx5/local/hal/android.hardware.thermal@2.0-service.mock").unlink()
        result = run_bash(
            'STAGE="$1"; HASH_LOG=; preflight_wx5_assets', self.root, check=False, args=[stage]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("required regular file missing", result.stderr)


    def test_live_hash_duplicates_and_real_changes(self) -> None:
        log = self.out / "live-hashes"
        output = self.out / "live-sha256.txt"
        log.write_text("a" * 64 + "  /one\n" + "a" * 64 + "  /one\n" + "b" * 64 + "  /two\n")
        run_bash('write_live_hashes "$1" "$2"', args=[log, output])
        self.assertEqual(len(output.read_text().splitlines()), 2)
        log.write_text("a" * 64 + "  /one\n" + "b" * 64 + "  /one\n")
        result = run_bash('write_live_hashes "$1" "$2"', check=False, args=[log, output])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("live file changed during export: /one", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
