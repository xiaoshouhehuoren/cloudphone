#!/usr/bin/env python3
"""Portable tests for the read-only uinput production preflight."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import contextlib
import hashlib
import io
import json
import os
import stat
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


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-uinput-snapshot-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.prod = self.base / "prod"
        self.prod.mkdir()
        self.contents = {
            "console3": b"# production console3\n",
            "wx_touchd": b"# production wx-touchd\n",
            "dashboard_unit": b"[Service]\nExecStart=/usr/bin/python3 /root/console3.py\n",
            "wx_touchd_template": b"[Service]\nExecStart=/usr/bin/python3 /srv/redroid/wx-touchd.py %i\n",
            "helper_apk": b"fake-helper-apk",
            "client_dex": b"fake-client-dex",
        }
        self.sources = {
            "console3": str(self.prod / "console3.py"),
            "wx_touchd": str(self.prod / "wx-touchd.py"),
            "dashboard_unit": str(self.prod / "g98-dashboard.service"),
            "wx_touchd_template": str(self.prod / "g98-wx-touchd@.service"),
            "touch_backend": str(self.prod / "missing-touch-backend.py"),
            "helper_apk": str(self.prod / "g98-texthelper.apk"),
            "client_dex": str(self.prod / "g98-textclient.dex"),
        }
        for label in self.contents:
            path = Path(self.sources[label])
            path.write_bytes(self.contents[label])
            os.chmod(path, 0o640)
        self.expected = {
            label: hashlib.sha256(data).hexdigest()
            for label, data in self.contents.items()
        }
        self.output = self.base / "backup"

    def snapshot(self, **overrides):
        values = dict(sources=self.sources, expected_sha256=self.expected)
        values.update(overrides)
        return rollout.snapshot(str(self.output), **values)

    def test_snapshot_copies_required_sources_and_writes_manifest(self):
        manifest = self.snapshot()
        self.assertEqual(
            set(manifest["files"]), set(self.contents))
        self.assertEqual(manifest["missing_optional"], ["touch_backend"])
        self.assertFalse(manifest["source_files_modified"])
        self.assertEqual(manifest["output_dir"], str(self.output.resolve()))
        for label, data in self.contents.items():
            record = manifest["files"][label]
            copied = self.output / record["backup_path"]
            self.assertEqual(copied.read_bytes(), data)
            self.assertEqual(stat.S_IMODE(copied.stat().st_mode), 0o640)
            self.assertEqual(record["sha256"], self.expected[label])
            self.assertEqual(record["bytes"], len(data))
            self.assertEqual(record["source_path"], self.sources[label])
            self.assertEqual(
                record["required"], label in rollout.REQUIRED_SNAPSHOT_SOURCES)
        on_disk = json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["files"], manifest["files"])
        self.assertEqual(on_disk["expected_sha256"], self.expected)
        self.assertFalse(any(self.base.glob("backup.tmp-*")))

    def test_snapshot_refuses_existing_output_without_overwriting(self):
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(rollout.RolloutError, "already exists"):
            self.snapshot()
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")
        self.assertFalse((self.output / "manifest.json").exists())

    def test_snapshot_refuses_hash_mismatch_without_creating_output(self):
        wrong = dict(self.expected)
        wrong["console3"] = "0" * 64
        with self.assertRaisesRegex(rollout.RolloutError, "sha256 mismatch for console3"):
            self.snapshot(expected_sha256=wrong)
        self.assertFalse(self.output.exists())
        self.assertFalse(any(self.base.glob("backup.tmp-*")))

    def test_snapshot_refuses_missing_required_source_without_creating_output(self):
        Path(self.sources["console3"]).unlink()
        with self.assertRaisesRegex(rollout.RolloutError, "missing required source console3"):
            self.snapshot()
        self.assertFalse(self.output.exists())

    def test_snapshot_refuses_symlink_source(self):
        target = self.prod / "real-console3.py"
        target.write_bytes(self.contents["console3"])
        Path(self.sources["console3"]).unlink()
        Path(self.sources["console3"]).symlink_to(target)
        with self.assertRaisesRegex(rollout.RolloutError, "refusing symlink source console3"):
            self.snapshot()
        self.assertFalse(self.output.exists())

    def test_cli_snapshot_writes_manifest(self):
        stdout = io.StringIO()
        argv = [
            "snapshot",
            "--output-dir", str(self.output),
            "--console3", self.sources["console3"],
            "--wx-touchd", self.sources["wx_touchd"],
            "--dashboard-unit-path", self.sources["dashboard_unit"],
            "--wx-touchd-template-path", self.sources["wx_touchd_template"],
            "--touch-backend", self.sources["touch_backend"],
            "--helper-apk", self.sources["helper_apk"],
            "--client-dex", self.sources["client_dex"],
        ]
        for label, digest in self.expected.items():
            argv.extend(["--expect", "%s=%s" % (label, digest)])
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(rollout.main(argv), 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["missing_optional"], ["touch_backend"])
        self.assertTrue((self.output / "manifest.json").is_file())


class SwitchPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-uinput-plan-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.prod = self.base / "prod"
        self.prod.mkdir()
        self.snapshot = self.base / "snapshot"
        self.contents = {
            "console3": b"# production console3\n",
            "wx_touchd": b"# production wx-touchd\n",
            "dashboard_unit": b"[Service]\nExecStart=/usr/bin/python3 /root/console3.py\n",
            "wx_touchd_template": b"[Service]\nExecStart=/usr/bin/python3 /srv/redroid/wx-touchd.py %i\n",
        }
        self.sources = {
            "console3": str(self.prod / "console3.py"),
            "wx_touchd": str(self.prod / "wx-touchd.py"),
            "dashboard_unit": str(self.prod / "g98-dashboard.service"),
            "wx_touchd_template": str(self.prod / "g98-wx-touchd@.service"),
            "touch_backend": str(self.prod / "missing-touch-backend.py"),
        }
        for label, data in self.contents.items():
            Path(self.sources[label]).write_bytes(data)
        Path(self.sources["wx_touchd"]).chmod(0o755)
        expected = {
            label: hashlib.sha256(data).hexdigest()
            for label, data in self.contents.items()
        }
        rollout.snapshot(
            str(self.snapshot), sources=self.sources, expected_sha256=expected)
        self.candidate = self.base / "candidate"
        self.candidate.mkdir()
        self.candidate_files = {
            "console3.py": b'G98_TOUCH_BACKEND = "inputd"\nG98_TOUCH_CLIPBOARD_HELPER = "1"\n',
            "wx-touchd.py": b"# candidate wx-touchd\n",
            "uinput_bridge.py": b"# candidate bridge\n",
            "uinput_provision.py": b"# candidate provision\n",
            "uinput_systemd.py": b"# candidate systemd\n",
            "uinput_rollout.py": b"# candidate rollout\n",
            "touch_backend.py": b"# candidate touch backend\n",
            "g98-texthelper.apk": b"fake-helper-apk",
            "g98-textclient.dex": b"fake-client-dex",
        }
        for name, data in self.candidate_files.items():
            (self.candidate / name).write_bytes(data)
        self.systemd = self.base / "systemd"
        self.systemd.mkdir()
        self.state_dir = self.base / "state"
        self.dev_uinput = self.base / "uinput"
        self.dev_uinput.write_bytes(b"")
        self.sys_input = self.base / "input"
        self.sys_input.mkdir()
        self.runner = FakeRunner()
        self.unit = sd._unit_name(1)
        self.runner.on(
            ("systemctl", "show", self.unit),
            stdout="\n".join([
                "LoadState=loaded", "ActiveState=inactive",
                "FragmentPath=/etc/systemd/system/g98-wx-touchd@.service",
                "DropInPaths=", "ExecStart={ path=/usr/bin/python3 ; }",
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

    def plan(self, instance=1, **overrides):
        values = dict(
            snapshot_dir=str(self.snapshot), candidate_dir=str(self.candidate),
            runner=self.runner, state_dir=str(self.state_dir),
            console3_path=self.sources["console3"],
            touch_backend_path=self.sources["touch_backend"],
            dashboard_unit="g98-dashboard.service",
            systemd_dir=str(self.systemd), unit_template=sd.DEFAULT_UNIT_TEMPLATE,
            container="wx%d" % instance, dev_uinput=str(self.dev_uinput),
            sys_input=str(self.sys_input),
            wx_touchd_path=self.sources["wx_touchd"],
            dashboard_unit_path=self.sources["dashboard_unit"],
            wx_touchd_template_path=self.sources["wx_touchd_template"],
        )
        values.update(overrides)
        return rollout.switch_plan(instance, **values)

    def codes(self, entries):
        return {entry["code"] for entry in entries}

    def test_ready_plan_is_read_only_and_orders_switch_and_rollback(self):
        result = self.plan()
        self.assertTrue(result["ready"], result["blockers"])
        self.assertFalse(result["production_changes_made"])
        self.assertTrue(result["requires_manual_approval"])
        self.assertEqual(
            [step["id"] for step in result["steps"]],
            ["install_support_files", "replace_runtime_files",
             "write_dashboard_environment", "install_touchd_dropin",
             "enable_and_start_touchd", "restart_dashboard", "verify"])
        self.assertEqual(
            [step["id"] for step in result["rollback_steps"]],
            ["stop_touchd_while_dropin_present", "disable_touchd",
             "uninstall_touchd_dropin", "restore_snapshot_runtime_files",
             "restore_dashboard", "remove_added_support_files"])
        self.assertEqual(result["rollback_steps"][0]["commands"],
                         [["systemctl", "stop", self.unit]])
        replace_runtime = result["steps"][1]["commands"]
        self.assertEqual(
            replace_runtime[0][:7], ["install", "-m", "0755", "-o", "0", "-g", "0"])
        self.assertEqual(replace_runtime[2][:7], ["install", "-m", "0644", "-o", "0", "-g", "0"])
        restore_runtime = result["rollback_steps"][3]["commands"]
        self.assertEqual(
            restore_runtime[0][:7], ["install", "-m", "0644", "-o", "0", "-g", "0"])
        self.assertEqual(
            restore_runtime[2][:7], ["install", "-m", "0755", "-o", "0", "-g", "0"])
        self.assertEqual(result["snapshot"]["files"]["wx_touchd"]["mode"], "0755")
        dashboard = result["steps"][2]["files"][0]
        self.assertIn("Environment=G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput",
                      dashboard["content"])
        self.assertEqual(
            result["candidate"]["files"]["helper_apk"]["sha256"],
            hashlib.sha256(b"fake-helper-apk").hexdigest())
        self.assertEqual(len(result["snapshot"]["manifest_sha256"]), 64)
        # Every destination outside the sandbox is a plan command, not a write.
        self.assertEqual(Path(self.sources["console3"]).read_bytes(),
                         self.contents["console3"])
        self.assertFalse((self.base / "redroid").exists())

    def test_plan_blocks_on_snapshot_source_drift_and_missing_candidate(self):
        Path(self.sources["console3"]).write_bytes(b"# changed live production\n")
        result = self.plan()
        self.assertFalse(result["ready"])
        self.assertIn("snapshot_source_drift", self.codes(result["blockers"]))
        self.assertEqual(result["steps"], [])
        Path(self.sources["console3"]).write_bytes(self.contents["console3"])
        (self.candidate / "uinput_bridge.py").unlink()
        result = self.plan()
        self.assertFalse(result["ready"])
        self.assertIn("candidate_missing_file", self.codes(result["blockers"]))
        self.assertIn("missing_file", self.codes(result["blockers"]))

    def test_plan_blocks_on_tampered_snapshot_backup_and_existing_dashboard_dropin(self):
        manifest = json.loads(
            (self.snapshot / "manifest.json").read_text(encoding="utf-8"))
        backup = self.snapshot / manifest["files"]["console3"]["backup_path"]
        backup.write_bytes(b"tampered")
        result = self.plan()
        self.assertFalse(result["ready"])
        self.assertIn("snapshot_backup_mismatch", self.codes(result["blockers"]))
        backup.write_bytes(self.contents["console3"])
        dropin = self.systemd / "g98-dashboard.service.d" / "uinput-wx1.conf"
        dropin.parent.mkdir(parents=True)
        dropin.write_text("# existing\n", encoding="utf-8")
        result = self.plan()
        self.assertFalse(result["ready"])
        self.assertIn("dashboard_dropin_exists", self.codes(result["blockers"]))

    def test_plan_merges_existing_managed_dashboard_map_for_next_instance(self):
        dropin_dir = self.systemd / "g98-dashboard.service.d"
        dropin_dir.mkdir()
        existing = dropin_dir / "uinput-wx1.conf"
        existing.write_text("\n".join([
            rollout._DASHBOARD_DROPIN_MARKER,
            "[Service]",
            rollout._DASHBOARD_GLOBAL_LINE,
            rollout._DASHBOARD_MAP_PREFIX + "wx1=uinput",
            rollout._DASHBOARD_HELPER_LINE,
            "",
        ]), encoding="utf-8")
        self.runner.rules = [
            rule for rule in self.runner.rules
            if rule[0] != ("systemctl", "show", "g98-dashboard.service")
        ]
        self.runner.on(
            ("systemctl", "show", "g98-dashboard.service"),
            stdout=(
                "LoadState=loaded\nActiveState=active\n"
                "Environment=G98_TOUCH_BACKEND=inputd "
                "G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput "
                "G98_TOUCH_CLIPBOARD_HELPER=1\n"))
        unit2 = sd._unit_name(2)
        self.runner.on(
            ("systemctl", "show", unit2),
            stdout="\n".join([
                "LoadState=loaded", "ActiveState=inactive",
                "FragmentPath=/etc/systemd/system/g98-wx-touchd@.service",
                "DropInPaths=", "ExecStart={ path=/usr/bin/python3 ; }",
            ]) + "\n")
        self.runner.on(
            ("docker", "inspect", "-f", "{{.State.Running}}", "wx2"),
            stdout="true\n")
        self.runner.on(
            ("docker", "exec", "wx2", "getprop", "sys.boot_completed"),
            stdout="1\n")
        self.runner.on(
            ("docker", "exec", "wx2", "pm", "path", rollout.DEFAULT_HELPER_PACKAGE),
            returncode=1)
        for target in up.container_paths(2, "").values():
            self.runner.on(
                ("docker", "exec", "wx2", "test", "-e", target), returncode=1)

        shared = self.base / "shared"
        shared.mkdir()
        for name in ("uinput_bridge.py", "uinput_provision.py",
                     "uinput_systemd.py", "uinput_rollout.py",
                     "g98-texthelper.apk", "g98-textclient.dex"):
            (shared / name).write_bytes(self.candidate_files[name])

        result = self.plan(2, install_dir=str(shared))
        self.assertTrue(result["ready"], result["blockers"])
        self.assertEqual(result["dashboard_instances"], ["wx1", "wx2"])
        self.assertEqual(
            result["reused_support"],
             ["uinput_bridge", "uinput_provision", "uinput_systemd",
             "uinput_rollout", "helper_apk", "client_dex"])
        support_commands = result["steps"][0]["commands"]
        self.assertFalse(any(
            str(shared) in argument
            for command in support_commands for argument in command))
        self.assertTrue(any(
            command[-1] == self.sources["touch_backend"]
            for command in support_commands))
        dashboard = result["steps"][2]["files"][0]
        self.assertEqual(
            Path(dashboard["path"]).name, "uinput-wx2.conf")
        self.assertIn(
            "Environment=G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput,wx2=uinput",
            dashboard["content"])
        self.assertIn(
            "uinput-wx2.conf",
            [Path(path).name for path in result["rollback_steps"][4]["remove_files"]])
        removed_support = result["rollback_steps"][5]["remove_files"]
        self.assertFalse(any(str(shared) in path for path in removed_support))
        self.assertIn("wx1=uinput", existing.read_text(encoding="utf-8"))

    def test_plan_blocks_when_dashboard_env_is_not_managed(self):
        self.runner.rules = [
            rule for rule in self.runner.rules
            if rule[0] != ("systemctl", "show", "g98-dashboard.service")
        ]
        self.runner.on(
            ("systemctl", "show", "g98-dashboard.service"),
            stdout=(
                "LoadState=loaded\nActiveState=active\n"
                "Environment=G98_TOUCH_BACKEND_BY_INSTANCE=wx1=uinput\n"))
        result = self.plan()
        self.assertFalse(result["ready"])
        self.assertIn(
            "dashboard_env_already_configured", self.codes(result["blockers"]))

    def test_plan_blocks_on_existing_unbacked_support_path(self):
        production = self.base / "redroid"
        production.mkdir()
        (production / "uinput_bridge.py").write_text("# old support\n", encoding="utf-8")
        result = self.plan(install_dir=str(production))
        self.assertFalse(result["ready"])
        self.assertIn("production_support_exists", self.codes(result["blockers"]))

    def test_parser_accepts_plan_arguments(self):
        args = rollout.build_parser().parse_args([
            "plan", "1", "--snapshot-dir", "s", "--candidate-dir", "c",
            "--install-dir", "/srv/redroid",
        ])
        self.assertEqual(args.action, "plan")
        self.assertEqual(args.snapshot_dir, "s")
        self.assertEqual(args.candidate_dir, "c")


if __name__ == "__main__":
    unittest.main()
