#!/usr/bin/env python3
"""Offline tests for the opt-in uinput backend in build/wx-touchd.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOUCHD = ROOT / "build" / "wx-touchd.py"


def load_touchd():
    spec = importlib.util.spec_from_file_location("wx_touchd_under_test", TOUCHD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UinputBackendTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_touchd()
        self.temp = tempfile.TemporaryDirectory(prefix="g98-uinput-touchd-")
        self.base = Path(self.temp.name)
        self.script = self.base / "fake_uinput_bridge.py"
        self.script.write_text(
            "import json, sys\n"
            "print('READY', flush=True)\n"
            "for raw in sys.stdin:\n"
            "    line = raw.strip()\n"
            "    if line:\n"
            "        print(json.dumps({'ok': True, 'line': line}), flush=True)\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def make_bridge(self, script=None, **kwargs):
        bridge = self.mod.Bridge(
            1, backend="uinput", uinput_script=str(script or self.script), **kwargs)
        bridge.wait_container = lambda timeout=90: True
        bridge.ensure_jar = lambda: (_ for _ in ()).throw(AssertionError("ensure_jar must not run for uinput"))
        bridge.build_env = lambda: (_ for _ in ()).throw(AssertionError("build_env must not run for uinput"))
        bridge.run = lambda *a, **k: (_ for _ in ()).throw(AssertionError("docker exec must not run for uinput"))
        def fake_refresh():
            bridge.screen = (1080, 2400)
        bridge.refresh_screen = fake_refresh
        return bridge

    def test_uinput_backend_dispatches_without_android_jar(self):
        bridge = self.make_bridge()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bridge.start()
            try:
                resp = bridge.dispatch({"a": "t", "fx": 0.5, "fy": 0.5})
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["line"], "T 540 1200")
                for _ in range(50):
                    if "T 540 1200" in buf.getvalue():
                        break
                    time.sleep(0.05)
                self.assertIn("T 540 1200", buf.getvalue())
            finally:
                bridge.stop()
        self.assertEqual(bridge.proc, None)

    def test_unknown_backend_is_rejected(self):
        with self.assertRaises(ValueError):
            self.mod.Bridge(1, backend="bogus")

    def test_default_backend_remains_inputd(self):
        self.assertEqual(self.mod.Bridge(1).backend, "inputd")

    def test_clipboard_helper_requires_uinput_backend(self):
        with self.assertRaises(ValueError):
            self.mod.Bridge(1, backend="inputd", clipboard_helper=True)
        with self.assertRaisesRegex(ValueError, "requires a token file"):
            self.mod.Bridge(1, backend="uinput", clipboard_helper=True)
        with self.assertRaisesRegex(ValueError, "requires clipboard helper"):
            self.mod.Bridge(1, backend="uinput",
                            clipboard_token_file="/run/g98/wx1.token")

    def test_inputd_rejects_clipboard_actions(self):
        bridge = self.mod.Bridge(1)
        payload = "5Lit5paH"
        self.assertEqual(bridge.dispatch({"a": "raw", "line": "P " + payload})["error"],
                         "invalid raw command")
        resp = bridge.dispatch({"a": "paste", "data": payload})
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["code"], "CLIPBOARD_UNAVAILABLE")

    def test_uinput_accepts_raw_and_json_clipboard_commands(self):
        bridge = self.make_bridge()
        payload = "5Lit5paH"
        with contextlib.redirect_stdout(io.StringIO()):
            bridge.start()
            try:
                resp = bridge.dispatch({"a": "raw", "line": "P " + payload})
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["line"], "P " + payload)
                resp = bridge.dispatch({"a": "paste", "data": payload})
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["line"], "P " + payload)
                resp = bridge.dispatch({"a": "clipboard", "b64": payload})
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["line"], "C " + payload)
            finally:
                bridge.stop()

    def test_invalid_clipboard_payload_is_rejected_before_spawn(self):
        bridge = self.make_bridge()
        self.assertEqual(bridge.dispatch({"a": "raw", "line": "P !!!"})["error"],
                         "invalid raw command")
        self.assertEqual(bridge.dispatch({"a": "paste", "data": "!!! "})["code"],
                         "BAD_COMMAND")
        self.assertIsNone(bridge.proc)

    def test_clipboard_helper_flag_is_forwarded_to_uinput_child(self):
        argv_file = self.base / "argv.json"
        script = self.base / "record_argv.py"
        script.write_text(
            "import json, sys\n"
            "open(%r, 'w', encoding='utf-8').write(json.dumps(sys.argv))\n"
            "print('READY', flush=True)\n"
            "for raw in sys.stdin:\n"
            "    line = raw.strip()\n"
            "    if line:\n"
            "        print(json.dumps({'ok': True, 'line': line}), flush=True)\n" % str(argv_file),
            encoding="utf-8",
        )
        token_file = self.base / "wx1.token"
        token_file.write_text("a" * 64 + "\n", encoding="ascii")
        bridge = self.make_bridge(
            script=script, clipboard_helper=True,
            clipboard_token_file=str(token_file))
        with contextlib.redirect_stdout(io.StringIO()):
            bridge.start()
            try:
                self.assertTrue(bridge.dispatch({"a": "paste", "data": "5Lit5paH"})["ok"])
                argv = json.loads(argv_file.read_text(encoding="utf-8"))
                self.assertIn("--clipboard-helper", argv)
                token_index = argv.index("--clipboard-token-file")
                self.assertEqual(argv[token_index + 1], str(token_file))
                self.assertIn("--stdio", argv)
            finally:
                bridge.stop()

    def test_uinput_error_response_is_returned_to_client(self):
        script = self.base / "error_uinput_bridge.py"
        script.write_text(
            "import json, sys\n"
            "print('READY', flush=True)\n"
            "for raw in sys.stdin:\n"
            "    line = raw.strip()\n"
            "    if line.startswith('P '):\n"
            "        print(json.dumps({'ok': False, 'error': 'helper failed', 'code': 'CLIPBOARD_FAILED'}), flush=True)\n"
            "    elif line:\n"
            "        print(json.dumps({'ok': True, 'line': line}), flush=True)\n",
            encoding="utf-8",
        )
        bridge = self.make_bridge(script=script)
        with contextlib.redirect_stdout(io.StringIO()):
            bridge.start()
            try:
                resp = bridge.dispatch({"a": "paste", "data": "5Lit5paH"})
                self.assertFalse(resp["ok"])
                self.assertEqual(resp["code"], "CLIPBOARD_FAILED")
                self.assertEqual(resp["error"], "helper failed")
            finally:
                bridge.stop()

    def test_uinput_device_suffix_is_forwarded_and_validated(self):
        argv_file = self.base / "argv_suffix.json"
        script = self.base / "record_suffix.py"
        script.write_text(
            "import json, sys\n"
            "open(%r, 'w', encoding='utf-8').write(json.dumps(sys.argv))\n"
            "print('READY', flush=True)\n"
            "for raw in sys.stdin:\n"
            "    line = raw.strip()\n"
            "    if line:\n"
            "        print(json.dumps({'ok': True, 'line': line}), flush=True)\n" % str(argv_file),
            encoding="utf-8",
        )
        bridge = self.make_bridge(script=script, uinput_device_suffix="-poc")
        with contextlib.redirect_stdout(io.StringIO()):
            bridge.start()
            try:
                self.assertTrue(bridge.dispatch({"a": "t", "fx": 0.5, "fy": 0.5})["ok"])
                argv = json.loads(argv_file.read_text(encoding="utf-8"))
                self.assertIn("--device-suffix=-poc", argv)
            finally:
                bridge.stop()
        with self.assertRaises(ValueError):
            self.mod.Bridge(1, backend="uinput", uinput_device_suffix="bad/suffix")

    def test_uinput_response_timeout_is_reported(self):
        script = self.base / "slow_uinput_bridge.py"
        script.write_text(
            "import sys, time\n"
            "print('READY', flush=True)\n"
            "for raw in sys.stdin:\n"
            "    if raw.strip():\n"
            "        time.sleep(5)\n",
            encoding="utf-8",
        )
        bridge = self.make_bridge(script=script, response_timeout=0.05)
        with contextlib.redirect_stdout(io.StringIO()):
            bridge.start()
            try:
                resp = bridge.dispatch({"a": "t", "fx": 0.5, "fy": 0.5})
                self.assertFalse(resp["ok"])
                self.assertEqual(resp["code"], "BRIDGE_TIMEOUT")
                self.assertIsNone(bridge.proc)
            finally:
                bridge.stop()

    def test_ready_marker_must_match_managed_instance_and_bridge_lifecycle(self):
        marker = self.base / "wx-touch-1.ready"
        marker.write_text(json.dumps({
            "version": 1, "managed_by": self.mod.READY_MARKER_KIND,
            "instance": 1, "container": "wx1"}), encoding="utf-8")
        self.assertTrue(self.mod._valid_ready_marker(str(marker), 1))
        self.assertFalse(self.mod._valid_ready_marker(str(marker), 2))
        self.assertTrue(self.mod._wait_for_ready_marker(
            str(marker), 1, 0.1, lambda: True, lambda: None))
        stopped = []
        with self.assertRaisesRegex(RuntimeError, "did not become ready"):
            self.mod._wait_for_ready_marker(
                str(self.base / "missing.ready"), 1, 0.01,
                lambda: True, lambda: stopped.append(True))
        self.assertTrue(stopped)
        marker.write_text("not json", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "bridge exited"):
            self.mod._wait_for_ready_marker(
                str(marker), 1, 1.0, lambda: False, lambda: None)


if __name__ == "__main__":
    unittest.main()
