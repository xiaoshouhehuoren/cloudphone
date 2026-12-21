#!/usr/bin/env python3
"""Portable tests for the per-instance uinput systemd drop-in manager."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_DIR = ROOT / "host" / "uinput-bridge"
sys.path.insert(0, str(BRIDGE_DIR))
import uinput_systemd as sd  # noqa: E402


class SystemdDropinTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-uinput-systemd-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.systemd = self.base / "systemd"
        self.install = self.base / "redroid"
        self.install.mkdir()
        self.apk = self.base / "g98-texthelper.apk"
        self.apk.write_bytes(b"fake-apk")
        for name in ("wx-touchd.py", "uinput_bridge.py", "uinput_provision.py",
                     "g98-textclient.dex"):
            (self.install / name).write_text("# test\n", encoding="utf-8")
        self.conf = self.systemd / "g98-wx-touchd@1.service.d" / sd.DROPIN_NAME

    def install_args(self, **overrides):
        values = dict(
            systemd_dir=str(self.systemd), install_dir=str(self.install),
            helper_apk=str(self.apk), state_dir="/var/lib/g98/uinput-provision",
            python="/usr/bin/python3", device_suffix="", wait=30.0,
            replace=False, reload=False)
        values.update(overrides)
        return values

    def test_render_overrides_service_and_wires_lifecycle(self):
        text = sd.render_dropin(1)
        lines = text.splitlines()
        self.assertIn("[Unit]", lines)
        self.assertIn("After=g98-wx@1.service", lines)
        self.assertIn("PartOf=g98-wx@1.service", lines)
        self.assertLess(lines.index("After=g98-wx@1.service"),
                        lines.index("[Service]"))
        self.assertIn("ExecStart=", lines)
        self.assertIn(
            "ExecStart=/usr/bin/python3 /srv/redroid/wx-touchd.py %i "
            "--tcp 127.0.0.1:18101 --uinput-script /srv/redroid/uinput_bridge.py "
            "--backend uinput --clipboard-helper "
            "--clipboard-token-file /var/lib/g98/uinput-provision/wx1.token "
            "--uinput-device-suffix= --ready-file /run/g98/wx-touch-1.ready", lines)
        self.assertIn(
            "ExecStartPost=/usr/bin/python3 /srv/redroid/uinput_provision.py up %i "
            "--device-suffix= --helper-apk /srv/redroid/g98-texthelper.apk "
            "--client-dex /srv/redroid/g98-textclient.dex "
            "--state-dir /var/lib/g98/uinput-provision --wait 30 "
            "--ready-file /run/g98/wx-touch-1.ready", lines)
        self.assertIn(
            "ExecStopPost=/usr/bin/python3 /srv/redroid/uinput_provision.py down %i "
            "--device-suffix= --state-dir /var/lib/g98/uinput-provision "
            "--ready-file /run/g98/wx-touch-1.ready", lines)
        self.assertIn("TimeoutStartSec=180", lines)
        self.assertIn("TimeoutStopSec=120", lines)
        self.assertNotIn("G98_TOUCH_BACKEND", text)

    def test_render_dashed_suffix_uses_equals_arguments(self):
        text = sd.render_dropin(7, device_suffix="-poc", wait=12.5)
        self.assertIn("--uinput-device-suffix=-poc", text)
        self.assertIn("--device-suffix=-poc", text)
        self.assertIn("127.0.0.1:18107", text)
        self.assertIn("--wait 12.5", text)

    def test_render_without_clipboard_helper_omits_helper_flags(self):
        text = sd.render_dropin(2, clipboard_helper=False)
        lines = text.splitlines()
        self.assertIn(
            "ExecStart=/usr/bin/python3 /srv/redroid/wx-touchd.py %i "
            "--tcp 127.0.0.1:18102 --uinput-script /srv/redroid/uinput_bridge.py "
            "--backend uinput --uinput-device-suffix= "
            "--ready-file /run/g98/wx-touch-2.ready", lines)
        self.assertIn(
            "ExecStartPost=/usr/bin/python3 /srv/redroid/uinput_provision.py up %i "
            "--device-suffix= --state-dir /var/lib/g98/uinput-provision --wait 30 "
            "--ready-file /run/g98/wx-touch-2.ready", lines)
        self.assertNotIn("--clipboard-helper", text)
        self.assertNotIn("--clipboard-token-file", text)
        self.assertNotIn("--helper-apk", text)
        self.assertNotIn("--client-dex", text)

    def test_render_isolated_unit_template_socket_and_tcp_port(self):
        text = sd.render_dropin(
            10, unit_template="g98-uinput-poc@%i.service",
            container_unit_template="g98-uinput-poc@%i.service",
            socket="/run/g98/wx-touch-10-poc.sock", tcp_port=18191)
        self.assertIn("for g98-uinput-poc@10.service.", text)
        self.assertIn("After=g98-uinput-poc@10.service", text)
        self.assertIn("PartOf=g98-uinput-poc@10.service", text)
        self.assertIn(
            "ExecStart=/usr/bin/python3 /srv/redroid/wx-touchd.py %i "
            "--tcp 127.0.0.1:18191 --socket /run/g98/wx-touch-10-poc.sock "
            "--uinput-script /srv/redroid/uinput_bridge.py "
            "--backend uinput --clipboard-helper "
            "--clipboard-token-file /var/lib/g98/uinput-provision/wx10.token "
            "--uinput-device-suffix= "
            "--ready-file /run/g98/wx-touch-10-poc.sock.ready", text)
        # Ports must remain valid five-digit ports for instances >= 10.
        self.assertIn("127.0.0.1:18110", sd.render_dropin(10))

    def test_token_file_follows_state_dir_and_instance(self):
        text = sd.render_dropin(
            6, state_dir="/var/lib/g98/uinput-console3-poc")
        self.assertIn(
            "--clipboard-token-file /var/lib/g98/uinput-console3-poc/wx6.token",
            text)
        self.assertIn(
            "ExecStartPost=/usr/bin/python3 /srv/redroid/uinput_provision.py up %i "
            "--device-suffix= --helper-apk /srv/redroid/g98-texthelper.apk "
            "--client-dex /srv/redroid/g98-textclient.dex "
            "--state-dir /var/lib/g98/uinput-console3-poc", text)

    def test_render_rejects_bad_inputs(self):
        for kwargs in (
            {"device_suffix": " bad"},
            {"install_dir": "/srv/redroid;rm"},
            {"install_dir": "relative"},
            {"python": "/usr/bin/python3%n"},
            {"wait": float("nan")},
            {"wait": -1},
            {"wait": 301},
            {"unit_template": "g98-wx-touchd@.service"},
            {"unit_template": "g98-wx-touchd@%i.service;rm"},
            {"container_unit_template": "g98-wx@.service"},
            {"container_unit_template": "g98-wx@%i.service;rm"},
            {"socket": "relative.sock"},
            {"ready_file": "relative.ready"},
            {"ready_file": "/run/g98/x;rm"},
            {"tcp_port": 0},
            {"tcp_port": 65536},
            {"tcp_port": True},
        ):
            with self.assertRaises(sd.SystemdConfigError):
                sd.render_dropin(1, **kwargs)

    def test_install_is_idempotent_and_status_tracks_marker(self):
        result = sd.install_dropin(1, **self.install_args())
        self.assertTrue(result["changed"])
        self.assertTrue(result["installed"])
        self.assertTrue(self.conf.is_file())
        self.assertIn("[Service]", self.conf.read_text(encoding="utf-8"))
        again = sd.install_dropin(1, **self.install_args())
        self.assertFalse(again["changed"])
        status = sd.dropin_status(1, systemd_dir=str(self.systemd))
        self.assertTrue(status["installed"])
        self.assertTrue(status["managed"])
        self.assertTrue(status["matches_marker"])
        self.assertEqual(status["path"], str(self.conf))

    def test_render_uses_explicit_ready_file(self):
        text = sd.render_dropin(2, ready_file="/run/g98/custom-ready.json")
        self.assertEqual(text.count("--ready-file /run/g98/custom-ready.json"), 3)
        self.assertNotIn("/run/g98/wx-touch-2.ready", text)

    def test_install_refuses_unmanaged_dropin(self):
        self.conf.parent.mkdir(parents=True)
        self.conf.write_text("# manual override\n", encoding="utf-8")
        with self.assertRaisesRegex(sd.SystemdConfigError, "unmanaged"):
            sd.install_dropin(1, **self.install_args())
        self.assertEqual(self.conf.read_text(encoding="utf-8"), "# manual override\n")
        with self.assertRaisesRegex(sd.SystemdConfigError, "without a matching managed marker"):
            sd.uninstall_dropin(1, systemd_dir=str(self.systemd), reload=False)
        self.assertTrue(self.conf.exists())

    def test_changed_managed_dropin_requires_replace_and_protects_edits(self):
        sd.install_dropin(1, **self.install_args())
        with self.assertRaisesRegex(sd.SystemdConfigError, "differs"):
            sd.install_dropin(1, **self.install_args(device_suffix="-poc"))
        replaced = sd.install_dropin(
            1, **self.install_args(device_suffix="-poc", replace=True))
        self.assertTrue(replaced["changed"])
        self.assertIn("--device-suffix=-poc", self.conf.read_text(encoding="utf-8"))
        with self.conf.open("a", encoding="utf-8") as handle:
            handle.write("# operator edit\n")
        with self.assertRaisesRegex(sd.SystemdConfigError, "modified"):
            sd.install_dropin(1, **self.install_args(
                device_suffix="-poc", replace=True))
        with self.assertRaisesRegex(sd.SystemdConfigError, "modified"):
            sd.uninstall_dropin(1, systemd_dir=str(self.systemd), reload=False)
        self.assertTrue(self.conf.exists())

    def test_uninstall_removes_only_owned_dropin_and_keeps_other_files(self):
        sd.install_dropin(1, **self.install_args())
        other = self.conf.parent / "20-local.conf"
        other.write_text("# other\n", encoding="utf-8")
        result = sd.uninstall_dropin(1, systemd_dir=str(self.systemd), reload=False)
        self.assertTrue(result["removed"])
        self.assertFalse(self.conf.exists())
        self.assertTrue(other.is_file())
        self.assertTrue(self.conf.parent.is_dir())
        self.assertFalse(sd.dropin_status(
            1, systemd_dir=str(self.systemd))["installed"])
        again = sd.uninstall_dropin(1, systemd_dir=str(self.systemd), reload=False)
        self.assertFalse(again["removed"])

    def test_install_requires_all_staged_files(self):
        (self.install / "uinput_provision.py").unlink()
        with self.assertRaisesRegex(sd.SystemdConfigError, "uinput_provision.py"):
            sd.install_dropin(1, **self.install_args())
        self.assertFalse(self.conf.exists())

    def test_isolated_unit_install_and_uninstall_use_its_own_dropin_dir(self):
        template = "g98-uinput-poc@%i.service"
        result = sd.install_dropin(
            3, unit_template=template, socket="/run/g98/wx-touch-3-poc.sock",
            container_unit_template=template,
            tcp_port=18193, **self.install_args())
        self.assertTrue(result["changed"])
        isolated = self.systemd / "g98-uinput-poc@3.service.d" / sd.DROPIN_NAME
        self.assertEqual(result["path"], str(isolated))
        self.assertFalse(self.conf.parent.exists())
        status = sd.dropin_status(
            3, systemd_dir=str(self.systemd), unit_template=template)
        self.assertTrue(status["installed"])
        self.assertTrue(status["matches_marker"])
        removed = sd.uninstall_dropin(
            3, systemd_dir=str(self.systemd), reload=False, unit_template=template)
        self.assertTrue(removed["removed"])
        self.assertFalse(isolated.parent.exists())


if __name__ == "__main__":
    unittest.main()
