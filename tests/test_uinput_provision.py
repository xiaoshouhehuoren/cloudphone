#!/usr/bin/env python3
"""Portable tests for per-instance uinput container provisioning."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_DIR = ROOT / "host" / "uinput-bridge"
sys.path.insert(0, str(BRIDGE_DIR))
import uinput_bridge as ub  # noqa: E402
import uinput_provision as up  # noqa: E402


class FakeRunner:
    def __init__(self):
        self.cid = "a" * 64
        self.booted = "1"
        self.existing = set()
        self.helper = False
        self.nodes = {}
        self.calls = []
        self.configs = {}
        self.fail_mknod = False
        self.fail_install = False

    def run(self, argv, *, input=None, check=True, timeout=30.0):
        argv = list(argv)
        self.calls.append((argv, input))
        rc, out, err = 0, "", ""
        if argv[:2] == ["docker", "inspect"]:
            out = self.cid
        elif argv[:2] == ["docker", "cp"]:
            pass
        elif argv[:2] == ["docker", "exec"]:
            rest = argv[2:]
            if rest[0] == "-i":
                rest = rest[1:]
            args = rest[1:]
            cmd = args[0]
            if cmd == "getprop":
                out = self.booted
            elif cmd == "test":
                rc = 0 if args[2] in self.existing else 1
            elif cmd == "install":
                for arg in args:
                    if arg.startswith("/"):
                        # install -d creates missing parents as well.
                        path = Path(arg)
                        while str(path) not in ("/", "."):
                            self.existing.add(str(path))
                            path = path.parent
            elif cmd == "sh":
                path = args[-1]
                self.existing.add(path)
                self.configs[path] = input
            elif cmd == "rm":
                for path in args[1:]:
                    if not path.startswith("-"):
                        self.existing.discard(path)
            elif cmd == "rmdir":
                self.existing.discard(args[1])
            elif cmd == "mknod":
                if self.fail_mknod:
                    rc, err = 1, "mknod injected failure"
                else:
                    self.existing.add(args[3])
                    self.nodes[args[3]] = (int(args[5]), int(args[6]))
            elif cmd == "pm":
                sub = args[1]
                if sub == "path":
                    rc = 0 if self.helper else 1
                    out = "package:/data/app/base.apk\n" if self.helper else ""
                elif sub == "install":
                    if self.fail_install:
                        rc, err = 1, "install injected failure"
                    else:
                        self.helper = True
                        out = "Success\n"
                elif sub == "uninstall":
                    self.helper = False
                    out = "Success\n"
        if rc and check:
            raise up.ProvisionError("fake command failed: %s" % " ".join(argv[:4]))
        return subprocess.CompletedProcess(argv, rc, out, err)


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-uinput-prov-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.sys_input = self.base / "sys-input"
        self.state_dir = self.base / "state"
        self.ready_file = self.base / "run" / "wx-touch-1.ready"
        self.runner = FakeRunner()
        self.add_device("event6", "g98-wx1-touch-poc", 13, 70)
        self.add_device("event7", "g98-wx1-keyboard-poc", 13, 71)
        self.provisioner = up.Provisioner(
            1, runner=self.runner, sys_input=str(self.sys_input),
            state_dir=str(self.state_dir), sleeper=lambda _: None,
            clock=lambda: 0.0, ready_file=str(self.ready_file))

    def add_device(self, event, name, major, minor):
        entry = self.sys_input / event / "device"
        entry.mkdir(parents=True, exist_ok=True)
        (entry / "name").write_text(name + "\n", encoding="utf-8")
        (self.sys_input / event / "dev").write_text(
            "%d:%d\n" % (major, minor), encoding="utf-8")

    def make_apk(self):
        apk = self.base / "g98-texthelper.apk"
        apk.write_bytes(b"fake-apk")
        return apk

    def test_device_names_default_and_production_suffix(self):
        self.assertEqual(ub.device_names(1),
                         ("g98-wx1-touch-poc", "g98-wx1-keyboard-poc"))
        self.assertEqual(ub.device_names(3, ""),
                         ("g98-wx3-touch", "g98-wx3-keyboard"))
        for bad in (" bad", "a/b", "-" * 25, "x;id"):
            with self.assertRaises(ValueError):
                ub.validate_device_suffix(bad)
        parser = ub.build_parser()
        self.assertEqual(parser.parse_args(["1"]).device_suffix, "-poc")
        self.assertEqual(
            parser.parse_args(["1", "--device-suffix=-poc"]).device_suffix, "-poc")
        self.assertEqual(parser.parse_args(["1", "--device-suffix", ""]).device_suffix, "")

    def test_up_writes_owned_configs_nodes_and_manifest(self):
        state = self.provisioner.up(wait=0)
        paths = self.provisioner.paths
        self.assertEqual(self.runner.nodes[paths["touch_node"]], (13, 70))
        self.assertEqual(self.runner.nodes[paths["keyboard_node"]], (13, 71))
        self.assertEqual(self.runner.configs[paths["idc"]], ub.idc_text())
        self.assertEqual(self.runner.configs[paths["keylayout"]], ub.key_layout_text())
        self.assertEqual(state["device_suffix"], "-poc")
        self.assertFalse(state["helper"]["installed_by_us"])
        self.assertTrue(self.provisioner.state_path.is_file())
        saved = json.loads(self.provisioner.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["container_id"], "a" * 64)
        self.assertEqual(saved["nodes"]["touch"], paths["touch_node"])
        marker = json.loads(self.ready_file.read_text(encoding="utf-8"))
        self.assertEqual(marker["managed_by"], up.READY_MARKER_KIND)
        self.assertEqual(marker["instance"], 1)
        self.assertEqual(marker["container"], "wx1")
        self.assertEqual(marker["container_id"], "a" * 64)

    def test_up_installs_helper_and_down_uninstalls_only_owned_helper(self):
        state = self.provisioner.up(helper_apk=str(self.make_apk()), wait=0)
        self.assertTrue(self.runner.helper)
        self.assertTrue(state["helper"]["installed_by_us"])
        result = self.provisioner.down()
        self.assertTrue(result["removed"])
        self.assertFalse(self.runner.helper)
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())
        for path in self.provisioner.paths.values():
            self.assertNotIn(path, self.runner.existing)
        self.assertNotIn(up.DEVICES_DIR, self.runner.existing)

    def test_preexisting_helper_is_not_installed_or_uninstalled(self):
        self.runner.helper = True
        state = self.provisioner.up(wait=0)
        self.assertTrue(state["helper"]["preexisting"])
        self.assertFalse(state["helper"]["installed_by_us"])
        self.assertFalse(any("pm" in argv and "install" in argv
                             for argv, _ in self.runner.calls))
        self.provisioner.down()
        self.assertTrue(self.runner.helper)

    def test_refuses_unmanaged_target_without_modifying_container(self):
        target = self.provisioner.paths["idc"]
        self.runner.existing.add(target)
        with self.assertRaisesRegex(up.ProvisionError, "unmanaged container path"):
            self.provisioner.up(wait=0)
        self.assertFalse(self.runner.nodes)
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())
        self.assertFalse(any("mknod" in argv for argv, _ in self.runner.calls))

    def test_failed_mknod_rolls_back_configs_nodes_and_manifest(self):
        self.runner.fail_mknod = True
        with self.assertRaises(up.ProvisionError):
            self.provisioner.up(wait=0)
        self.assertFalse(self.runner.nodes)
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())
        for path in self.provisioner.paths.values():
            self.assertNotIn(path, self.runner.existing)
        self.assertNotIn(up.DEVICES_DIR, self.runner.existing)

    def test_wait_timeout_rolls_back_before_any_node_is_wired(self):
        (self.sys_input / "event7" / "dev").write_text("13:999\n", encoding="utf-8")
        (self.sys_input / "event7" / "device" / "name").write_text(
            "unrelated-device\n", encoding="utf-8")
        with self.assertRaisesRegex(up.ProvisionError, "timed out waiting"):
            self.provisioner.up(wait=0)
        self.assertFalse(self.runner.nodes)
        self.assertFalse(self.provisioner.state_path.exists())
        for path in self.provisioner.paths.values():
            self.assertNotIn(path, self.runner.existing)

    def test_reup_replaces_owned_node_when_host_minor_changes(self):
        self.provisioner.up(wait=0)
        self.add_device("event6", "g98-wx1-touch-poc", 13, 123)
        self.provisioner.up(wait=0)
        self.assertEqual(self.runner.nodes[self.provisioner.paths["touch_node"]],
                         (13, 123))
        self.assertTrue(self.provisioner.state_path.is_file())

    def test_suffix_change_requires_down_and_manifest_is_kept(self):
        self.provisioner.up(wait=0)
        changed = up.Provisioner(
            1, runner=self.runner, sys_input=str(self.sys_input),
            state_dir=str(self.state_dir), device_suffix="")
        with self.assertRaisesRegex(up.ProvisionError, "uses device suffix"):
            changed.up(wait=0)
        self.assertTrue(self.provisioner.state_path.is_file())

    def test_down_discards_stale_manifest_when_container_id_changed(self):
        self.provisioner.up(wait=0)
        self.runner.cid = "b" * 64
        self.runner.calls.clear()
        result = self.provisioner.down()
        self.assertTrue(result["removed"])
        self.assertTrue(result["stale_manifest"])
        self.assertEqual(result["reason"], "container ID changed")
        self.assertFalse(self.provisioner.state_path.exists())
        # Only the inspect probe is allowed; never exec into the new container.
        self.assertEqual(self.runner.calls, [(["docker", "inspect", "-f",
                                              "{{.Id}}", "wx1"], None)])
        self.assertFalse(self.ready_file.exists())
        self.assertIn(self.provisioner.paths["idc"], self.runner.existing)

    def test_down_discards_stale_manifest_when_container_is_missing(self):
        self.provisioner.up(wait=0)
        self.runner.cid = ""
        self.runner.calls.clear()
        result = self.provisioner.down()
        self.assertTrue(result["removed"])
        self.assertTrue(result["stale_manifest"])
        self.assertEqual(result["reason"], "container unavailable")
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertEqual(self.runner.calls, [(["docker", "inspect", "-f",
                                              "{{.Id}}", "wx1"], None)])
        self.assertFalse(self.ready_file.exists())

    def test_ready_file_validation_and_ownership(self):
        for bad in ("relative.ready", "/run/g98/../wx1.ready",
                    "/run/g98/has space.ready", "/run/g98/x;id"):
            with self.assertRaises(ValueError):
                up.Provisioner(1, runner=self.runner,
                               sys_input=str(self.sys_input),
                               state_dir=str(self.state_dir), ready_file=bad)
        self.ready_file.parent.mkdir(parents=True)
        self.ready_file.write_text(json.dumps({
            "version": 1, "managed_by": up.READY_MARKER_KIND,
            "instance": 2, "container": "wx2"}), encoding="utf-8")
        with self.assertRaisesRegex(up.ProvisionError, "not owned by this instance"):
            self.provisioner.up(wait=0)
        self.assertFalse(self.runner.nodes)
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertTrue(self.ready_file.is_file())

    def test_helper_failure_does_not_publish_ready_marker(self):
        self.runner.fail_install = True
        with self.assertRaises(up.ProvisionError):
            self.provisioner.up(helper_apk=str(self.make_apk()), wait=0)
        self.assertFalse(self.ready_file.exists())
        self.assertFalse(self.provisioner.state_path.exists())


if __name__ == "__main__":
    unittest.main()
