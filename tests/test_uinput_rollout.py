#!/usr/bin/env python3
"""Portable tests for the read-only uinput production preflight."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_DIR = ROOT / "host" / "uinput-bridge"
sys.path.insert(0, str(BRIDGE_DIR))
import uinput_provision as up  # noqa: E402
import uinput_rollout as rollout  # noqa: E402
import uinput_systemd as sd  # noqa: E402


class FakeRunner:
    def __init__(self):
        self.calls = []
        self.rules = []

    def on(self, prefix, *, stdout="", returncode=0, stderr=""):
        self.rules.append((
            tuple(prefix),
            subprocess.CompletedProcess([], returncode, stdout, stderr),
        ))

    def run(self, argv, *, timeout=15.0):
        self.calls.append(list(argv))
        for prefix, completed in self.rules:
            if tuple(argv[:len(prefix)]) == prefix:
                return completed
        raise AssertionError("unexpected command: %r" % (argv,))


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-uinput-rollout-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.install = self.base / "redroid"
        self.install.mkdir()
        for name in rollout.REQUIRED_INSTALL_FILES:
            (self.install / name).write_text("# staged\n", encoding="utf-8")
        self.apk = self.install / "g98-texthelper.apk"
        self.apk.write_bytes(b"fake-apk")
        self.console3 = self.base / "console3.py"
        self.console3.write_text(
            'TOUCH_BACKEND = os.environ.get("G98_TOUCH_BACKEND", "inputd")\n'
            'TOUCH_CLIPBOARD_HELPER = os.environ.get("G98_TOUCH_CLIPBOARD_HELPER", "")\n',
            encoding="utf-8")
        self.touch_backend = self.base / "touch_backend.py"
        self.touch_backend.write_text("# staged\n", encoding="utf-8")
        self.systemd = self.base / "systemd"
        self.systemd.mkdir()
        self.state_dir = self.base / "state"
        self.dev_uinput = self.base / "uinput"
        self.dev_uinput.write_bytes(b"")
        self.sys_input = self.base / "input"
        self.sys_input.mkdir()
        self.unit = sd._unit_name(1)
        self.runner = FakeRunner()
        self.runner.on(
            ("systemctl", "show", self.unit),
            stdout="\n".join([
                "LoadState=loaded", "ActiveState=inactive",
                "FragmentPath=/etc/systemd/system/g98-wx-touchd@.service",
                "DropInPaths=", "ExecStart={ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 /srv/redroid/wx-touchd.py 1 ; }",
            ]) + "\n")
        self.runner.on(
            ("systemctl", "show", "g98-dashboard.service"),
            stdout="LoadState=loaded\nActiveState=active\nEnvironment=G98_RTC_FPS=30\n")
        self.runner.on(
            ("docker", "inspect", "-f", "{{.State.Running}}", "wx1"),
            stdout="true\n")
        self.runner.on(
            ("docker", "exec", "wx1", "getprop", "sys.boot_completed"),
            stdout="1\n")
        self.runner.on(
            ("docker", "exec", "wx1", "pm", "path", rollout.DEFAULT_HELPER_PACKAGE),
            returncode=1)
        for target in up.container_paths(1, "").values():
            self.runner.on(
                ("docker", "exec", "wx1", "test", "-e", target), returncode=1)

    def preflight(self, **overrides):
        values = dict(
            runner=self.runner, install_dir=str(self.install),
            state_dir=str(self.state_dir), console3_path=str(self.console3),
            touch_backend_path=str(self.touch_backend),
            dashboard_unit="g98-dashboard.service", systemd_dir=str(self.systemd),
            dev_uinput=str(self.dev_uinput), sys_input=str(self.sys_input),
        )
        values.update(overrides)
        return rollout.preflight(1, **values)

    def codes(self, entries):
        return {entry["code"] for entry in entries}

    def test_clean_staged_host_is_ready_with_manual_switch_warnings(self):
        result = self.preflight()
        self.assertTrue(result["ready"])
        self.assertEqual(result["blockers"], [])
        warnings = self.codes(result["warnings"])
        self.assertIn("dashboard_env_not_configured", warnings)
        self.assertNotIn("dropin_already_installed", warnings)
        checks = result["checks"]
        self.assertTrue(all(checks["required_files"].values()))
        self.assertTrue(checks["console3"]["has_touch_backend_marker"])
        self.assertTrue(checks["console3"]["has_clipboard_marker"])
        self.assertTrue(checks["touch_backend"]["exists"])
        self.assertTrue(checks["container"]["running"])
        self.assertTrue(checks["container"]["boot_completed"])
        self.assertFalse(checks["container"]["helper_installed"])
        self.assertEqual(checks["unit"]["active_state"], "inactive")

    def test_reports_missing_staging_console_markers_and_touch_backend(self):
        (self.install / "uinput_provision.py").unlink()
        self.apk.unlink()
        self.console3.write_text("# old production console3\n", encoding="utf-8")
        self.touch_backend.unlink()
        result = self.preflight()
        self.assertFalse(result["ready"])
        blockers = self.codes(result["blockers"])
        self.assertIn("missing_file", blockers)
        self.assertIn("missing_helper_apk", blockers)
        self.assertIn("console3_no_uinput_hooks", blockers)
        self.assertIn("touch_backend_missing", blockers)
        message = next(
            item["message"] for item in result["blockers"]
            if item["code"] == "console3_no_uinput_hooks")
        self.assertIn("G98_TOUCH_BACKEND", message)
        self.assertIn("G98_TOUCH_CLIPBOARD_HELPER", message)
        self.assertFalse(result["checks"]["required_files"]["uinput_provision.py"])
        self.assertFalse(result["checks"]["console3"]["has_touch_backend_marker"])

    def test_refuses_unmanaged_and_modified_dropins(self):
        dropin_dir = self.systemd / (self.unit + ".d")
        dropin_dir.mkdir()
        dropin = dropin_dir / sd.DROPIN_NAME
        dropin.write_text("# manual\n", encoding="utf-8")
        result = self.preflight()
        self.assertFalse(result["ready"])
        self.assertIn("unmanaged_dropin", self.codes(result["blockers"]))

        dropin.unlink()
        args = dict(
            systemd_dir=str(self.systemd), install_dir=str(self.install),
            helper_apk=str(self.apk), state_dir=str(self.state_dir),
            reload=False)
        sd.install_dropin(1, **args)
        result = self.preflight()
        self.assertTrue(result["ready"])
        self.assertIn("dropin_already_installed", self.codes(result["warnings"]))
        with dropin.open("a", encoding="utf-8") as handle:
            handle.write("# operator edit\n")
        result = self.preflight()
        self.assertFalse(result["ready"])
        self.assertIn("modified_dropin", self.codes(result["blockers"]))

    def test_reports_container_not_running_without_docker_exec(self):
        self.runner.rules = [
            rule for rule in self.runner.rules
            if rule[0] != ("docker", "inspect", "-f", "{{.State.Running}}", "wx1")
        ]
        self.runner.on(
            ("docker", "inspect", "-f", "{{.State.Running}}", "wx1"),
            stdout="false\n")
        result = self.preflight()
        self.assertFalse(result["ready"])
        self.assertIn("container_not_running", self.codes(result["blockers"]))
        self.assertFalse(result["checks"]["container"]["running"])
        self.assertFalse(any(
            call[:3] == ["docker", "exec", "wx1"] for call in self.runner.calls))

    def test_warns_about_existing_helper_paths_devices_and_manifest(self):
        self.runner.rules = [
            rule for rule in self.runner.rules
            if rule[0] != ("docker", "exec", "wx1", "pm", "path", rollout.DEFAULT_HELPER_PACKAGE)
        ]
        self.runner.on(
            ("docker", "exec", "wx1", "pm", "path", rollout.DEFAULT_HELPER_PACKAGE),
            stdout="package:/data/app/.../base.apk\n")
        target = up.container_paths(1, "")["idc"]
        self.runner.rules = [
            rule for rule in self.runner.rules
            if rule[0] != ("docker", "exec", "wx1", "test", "-e", target)
        ]
        self.runner.on(("docker", "exec", "wx1", "test", "-e", target), returncode=0)
        (self.sys_input / "g98-wx1-touch").mkdir()
        self.state_dir.mkdir()
        (self.state_dir / "wx1.json").write_text("{}", encoding="utf-8")
        result = self.preflight()
        self.assertTrue(result["ready"])
        warnings = self.codes(result["warnings"])
        self.assertIn("helper_already_installed", warnings)
        self.assertIn("existing_target_paths", warnings)
        self.assertIn("existing_uinput_devices", warnings)
        self.assertIn("existing_manifest", warnings)
        self.assertEqual(result["checks"]["container"]["existing_target_paths"], ["idc"])
        self.assertEqual(result["checks"]["uinput"]["existing_devices"], ["g98-wx1-touch"])

    def test_reports_systemctl_failure_and_active_dashboard_env(self):
        self.runner.rules = [
            rule for rule in self.runner.rules
            if rule[0] != ("systemctl", "show", self.unit)
        ]
        self.runner.on(
            ("systemctl", "show", self.unit), returncode=1, stderr="Failed to connect to bus")
        self.runner.rules = [
            rule for rule in self.runner.rules
            if rule[0] != ("systemctl", "show", "g98-dashboard.service")
        ]
        self.runner.on(
            ("systemctl", "show", "g98-dashboard.service"),
            stdout='LoadState=loaded\nActiveState=active\nEnvironment="G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput"\n')
        result = self.preflight()
        self.assertFalse(result["ready"])
        blockers = self.codes(result["blockers"])
        self.assertIn("systemctl_failed", blockers)
        warnings = self.codes(result["warnings"])
        self.assertIn("dashboard_already_configured", warnings)

    def test_helper_env_regex_handles_plain_and_quoted_values(self):
        self.assertTrue(rollout._has_touch_env("G98_TOUCH_BACKEND=uinput"))
        self.assertTrue(rollout._has_touch_env('FOO=1 "G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput"'))
        self.assertFalse(rollout._has_touch_env("G98_RTC_FPS=30"))
        self.assertFalse(rollout._has_touch_env("XG98_TOUCH_BACKEND=uinput"))


if __name__ == "__main__":
    unittest.main()
