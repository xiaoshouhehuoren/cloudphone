#!/usr/bin/env python3
"""Portable tests for per-instance uinput container provisioning."""
from __future__ import annotations

import hashlib
import json
import re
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
        self.helper_version = 4
        self.helper_uid = 10123
        self.install_version = 4
        self.token_input = None
        self.fail_token_write = False
        self.nodes = {}
        self.calls = []
        self.configs = {}
        self.fail_mknod = False
        self.fail_install = False
        self.default_ime = ub.SOGOU_IME_ID
        self.enabled_ime = {up.FALLBACK_IME_ID, ub.SOGOU_IME_ID}
        self.ime_events = []

    def run(self, argv, *, input=None, check=True, timeout=30.0):
        argv = list(argv)
        self.calls.append((argv, input))
        rc, out, err = 0, "", ""
        if argv[:2] == ["docker", "inspect"]:
            out = self.cid
        elif argv[:2] == ["docker", "cp"]:
            target = argv[3]
            if ":" in target:
                self.existing.add(target.split(":", 1)[1])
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
                script = args[2] if len(args) > 2 else ""
                if up.HELPER_TOKEN_FILE in script:
                    if self.fail_token_write:
                        rc, err = 1, "token write injected failure"
                    else:
                        self.existing.add(up.HELPER_TOKEN_CONTAINER_PATH)
                        self.token_input = input
                else:
                    path = args[-1]
                    self.existing.add(path)
                    self.configs[path] = input
                    if len(args) >= 4 and args[-2] != args[-1]:
                        self.existing.discard(args[-2])
            elif cmd == "rm":
                for path in args[1:]:
                    if not path.startswith("-"):
                        self.existing.discard(path)
                        if path == up.HELPER_TOKEN_CONTAINER_PATH:
                            self.token_input = None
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
                        self.helper_version = self.install_version
                        out = "Success\n"
                elif sub == "uninstall":
                    self.helper = False
                    self.token_input = None
                    if self.default_ime == up.HELPER_IME_ID:
                        self.default_ime = ub.SOGOU_IME_ID
                    out = "Success\n"
            elif cmd == "settings":
                if args[1:] == ["get", "secure", "default_input_method"]:
                    out = self.default_ime + "\n"
                else:
                    rc, err = 1, "unsupported settings command"
            elif cmd == "ime":
                self.ime_events.append(args[1:])
                if args[1:] == ["list", "-s"]:
                    out = "\n".join(sorted(self.enabled_ime)) + "\n"
                elif (len(args) == 3 and args[1] == "enable"
                      and args[2] in {up.HELPER_IME_ID, up.FALLBACK_IME_ID,
                                      ub.SOGOU_IME_ID}):
                    self.enabled_ime.add(args[2])
                elif (len(args) == 3 and args[1] == "disable"
                      and args[2] in {up.HELPER_IME_ID, up.FALLBACK_IME_ID,
                                      ub.SOGOU_IME_ID}):
                    self.enabled_ime.discard(args[2])
                elif (len(args) == 3 and args[1] == "set"
                      and args[2] in self.enabled_ime):
                    self.default_ime = args[2]
                else:
                    rc, err = 1, "unsupported ime command"
            elif cmd == "dumpsys" and args[1:] == ["package", up.HELPER_PACKAGE]:
                if self.helper:
                    out = (
                        "Packages:\n  Package [%s]:\n"
                        "    versionCode=%d minSdk=26 targetSdk=35\n"
                        "    userId=%d\n" % (
                            up.HELPER_PACKAGE, self.helper_version,
                            self.helper_uid)
                    )
                else:
                    rc, err = 1, "Unknown package"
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
        apk.with_name("g98-textclient.dex").write_bytes(b"fake-dex")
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
        self.assertTrue(state["helper"]["auth_token_managed"])
        token = state["helper"]["auth_token_sha256"]
        self.assertEqual(len(token), 64)
        self.assertEqual(
            state["helper"]["auth_token_sha256"],
            hashlib.sha256(self.runner.token_input.strip().encode()).hexdigest())
        self.assertRegex(self.runner.token_input, r"^[0-9a-f]{64}\n$")
        self.assertEqual(self.provisioner.token_path.read_text(encoding="ascii"),
                         self.runner.token_input)
        self.assertEqual(self.provisioner.token_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(state["helper"]["auth_token_container_path"],
                         up.HELPER_TOKEN_CONTAINER_PATH)
        self.assertIn(up.HELPER_TOKEN_CONTAINER_PATH, self.runner.existing)
        self.assertIn(up.HELPER_CLIENT_DEX, self.runner.existing)
        self.assertEqual(
            state["client_dex"]["sha256"], hashlib.sha256(b"fake-dex").hexdigest())
        self.assertEqual(self.runner.default_ime, ub.SOGOU_IME_ID)
        self.assertIn(up.HELPER_IME_ID, self.runner.enabled_ime)
        self.assertEqual(
            state["ime"]["previous_default"], ub.SOGOU_IME_ID)
        self.assertFalse(state["ime"]["helper_was_enabled"])
        result = self.provisioner.down()
        self.assertTrue(result["removed"])
        self.assertFalse(self.runner.helper)
        self.assertIsNone(self.runner.token_input)
        self.assertFalse(self.provisioner.token_path.exists())
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())
        for path in self.provisioner.paths.values():
            self.assertNotIn(path, self.runner.existing)
        self.assertNotIn(up.DEVICES_DIR, self.runner.existing)
        self.assertEqual(self.runner.default_ime, ub.SOGOU_IME_ID)
        self.assertNotIn(up.HELPER_CLIENT_DEX, self.runner.existing)

    def test_preexisting_helper_is_not_installed_or_uninstalled(self):
        self.runner.helper = True
        self.runner.enabled_ime.add(up.HELPER_IME_ID)
        self.runner.default_ime = up.HELPER_IME_ID
        state = self.provisioner.up(helper_apk=str(self.make_apk()), wait=0)
        self.assertTrue(state["helper"]["preexisting"])
        self.assertFalse(state["helper"]["installed_by_us"])
        self.assertFalse(any("pm" in argv and "install" in argv
                             for argv, _ in self.runner.calls))
        self.assertRegex(self.runner.token_input, r"^[0-9a-f]{64}\n$")
        self.assertTrue(self.provisioner.token_path.is_file())
        self.provisioner.down()
        self.assertTrue(self.runner.helper)
        self.assertIsNone(self.runner.token_input)
        self.assertFalse(self.provisioner.token_path.exists())
        self.assertEqual(self.runner.default_ime, ub.SOGOU_IME_ID)
        self.assertIn(up.HELPER_IME_ID, self.runner.enabled_ime)
        self.assertNotIn(up.HELPER_CLIENT_DEX, self.runner.existing)

    def test_old_preexisting_helper_is_refused_and_left_untouched(self):
        self.runner.helper = True
        self.runner.helper_version = 1
        with self.assertRaisesRegex(up.ProvisionError, "text-helper version 1"):
            self.provisioner.up(wait=0)
        self.assertTrue(self.runner.helper)
        self.assertFalse(self.provisioner.token_path.exists())
        self.assertFalse(self.runner.token_input)
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())
        for path in self.provisioner.paths.values():
            self.assertNotIn(path, self.runner.existing)

    def test_v2_preexisting_helper_without_permission_is_refused(self):
        self.runner.helper = True
        self.runner.helper_version = 2
        with self.assertRaisesRegex(up.ProvisionError, "text-helper version 2"):
            self.provisioner.up(wait=0)
        self.assertTrue(self.runner.helper)
        self.assertFalse(self.provisioner.token_path.exists())
        self.assertFalse(self.runner.token_input)
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())

    def test_installed_old_helper_is_uninstalled_on_rollback(self):
        self.runner.install_version = 1
        with self.assertRaisesRegex(up.ProvisionError, "installed text-helper version 1"):
            self.provisioner.up(helper_apk=str(self.make_apk()), wait=0)
        self.assertFalse(self.runner.helper)
        self.assertFalse(self.provisioner.token_path.exists())
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())

    def test_refuses_unmanaged_host_token_and_keeps_it(self):
        self.runner.helper = True
        self.provisioner.token_path.parent.mkdir(parents=True, mode=0o700)
        self.provisioner.token_path.write_text("not-ours\n", encoding="ascii")
        with self.assertRaisesRegex(up.ProvisionError, "unmanaged host helper token"):
            self.provisioner.up(wait=0)
        self.assertEqual(self.provisioner.token_path.read_text(encoding="ascii"),
                         "not-ours\n")
        self.assertFalse(self.runner.token_input)
        self.assertTrue(self.runner.helper)
        self.assertFalse(self.provisioner.state_path.exists())
        for path in self.provisioner.paths.values():
            self.assertNotIn(path, self.runner.existing)

    def test_reup_rotates_token_and_updates_manifest(self):
        first = self.provisioner.up(helper_apk=str(self.make_apk()), wait=0)
        first_token = self.runner.token_input
        second = self.provisioner.up(wait=0)
        second_token = self.runner.token_input
        self.assertNotEqual(first_token, second_token)
        self.assertEqual(self.provisioner.token_path.read_text(encoding="ascii"),
                         second_token)
        self.assertNotEqual(first["helper"]["auth_token_sha256"],
                            second["helper"]["auth_token_sha256"])
        self.assertEqual(
            second["helper"]["auth_token_sha256"],
            hashlib.sha256(second_token.strip().encode()).hexdigest())
        self.assertRegex(second_token, r"^[0-9a-f]{64}\n$")
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", second_token.strip()))

    def test_failed_container_token_write_rolls_back_both_copies_and_helper(self):
        self.runner.fail_token_write = True
        with self.assertRaises(up.ProvisionError):
            self.provisioner.up(helper_apk=str(self.make_apk()), wait=0)
        self.assertFalse(self.runner.helper)
        self.assertIsNone(self.runner.token_input)
        self.assertNotIn(up.HELPER_TOKEN_CONTAINER_PATH, self.runner.existing)
        self.assertFalse(self.provisioner.token_path.exists())
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertFalse(self.ready_file.exists())

    def test_stale_down_removes_only_host_token_and_never_touches_new_container(self):
        self.provisioner.up(helper_apk=str(self.make_apk()), wait=0)
        self.assertTrue(self.provisioner.token_path.is_file())
        self.runner.cid = "b" * 64
        self.runner.calls.clear()
        result = self.provisioner.down()
        self.assertTrue(result["stale_manifest"])
        self.assertFalse(self.provisioner.token_path.exists())
        self.assertFalse(self.provisioner.state_path.exists())
        self.assertEqual(self.runner.calls, [(["docker", "inspect", "-f",
                                              "{{.Id}}", "wx1"], None)])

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
