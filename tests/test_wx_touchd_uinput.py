#!/usr/bin/env python3
"""Offline tests for the opt-in uinput backend in build/wx-touchd.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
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
            "        print(json.dumps({'ok': True, 'echo': line}), flush=True)\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def make_bridge(self):
        bridge = self.mod.Bridge(1, backend="uinput", uinput_script=str(self.script))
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


if __name__ == "__main__":
    unittest.main()
