"""离线验证触摸热路径不再同步执行 dumpsys。"""
import importlib.util
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "host"
sys.path.insert(0, str(HOST))
SPEC = importlib.util.spec_from_file_location("console_board_touch_hot", HOST / "console3.board.py")
console = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(console)


class TouchRotationHotPathTests(unittest.TestCase):
    def setUp(self):
        console.TOUCH_ROT_CACHE.clear()
        with console._TOUCH_ROT_STATE_LOCK:
            console._TOUCH_ROT_PENDING.clear()

    def tearDown(self):
        # 等测试启动的后台刷新退出，避免影响下一个用例。
        deadline = time.time() + 2
        while time.time() < deadline:
            with console._TOUCH_ROT_STATE_LOCK:
                if not console._TOUCH_ROT_PENDING:
                    break
            time.sleep(0.005)

    def test_fresh_cache_does_not_call_dumpsys(self):
        console.TOUCH_ROT_CACHE["wx2"] = (time.time(), 90)
        with patch.object(console, "dexec", side_effect=AssertionError("hot path called dexec")):
            t0 = time.monotonic()
            for _ in range(100):
                self.assertEqual(console.touch_rotation_for_input("wx2"), 90)
            self.assertLess(time.monotonic() - t0, 0.1)

    def test_stale_cache_returns_old_value_while_one_background_refresh_runs(self):
        console.TOUCH_ROT_CACHE["wx2"] = (time.time() - 5.0, 90)
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_read(name):
            calls.append(name)
            entered.set()
            if not release.wait(2):
                raise AssertionError("test failed to release background refresh")
            return 270

        with patch.object(console, "_read_touch_display_rotation", side_effect=slow_read):
            t0 = time.monotonic()
            self.assertEqual(console.touch_rotation_for_input("wx2"), 90)
            self.assertLess(time.monotonic() - t0, 0.1)
            self.assertTrue(entered.wait(1.0), "background refresh was not started")
            for _ in range(20):
                self.assertEqual(console.touch_rotation_for_input("wx2"), 90)
            self.assertEqual(calls, ["wx2"])
            self.assertIn("wx2", console._TOUCH_ROT_PENDING)
            release.set()
            deadline = time.time() + 2
            while "wx2" in console._TOUCH_ROT_PENDING and time.time() < deadline:
                time.sleep(0.005)
            self.assertNotIn("wx2", console._TOUCH_ROT_PENDING)
            self.assertEqual(console.TOUCH_ROT_CACHE["wx2"][1], 270)

    def test_explicit_display_refresh_still_fetches_and_updates_cache(self):
        console.TOUCH_ROT_CACHE["wx2"] = (time.time(), 0)
        with patch.object(console, "_read_touch_display_rotation", return_value=90) as read:
            self.assertEqual(console.touch_display_rotation("wx2", ttl=0.0), 90)
            self.assertEqual(console.touch_display_rotation("wx2", ttl=0.0), 90)
            self.assertEqual(read.call_count, 2)
        self.assertEqual(console.TOUCH_ROT_CACHE["wx2"][1], 90)

    def test_transient_read_failure_keeps_last_good_rotation(self):
        old = time.time() - 5.0
        console.TOUCH_ROT_CACHE["wx2"] = (old, 270)
        with patch.object(console, "_read_touch_display_rotation", return_value=None):
            self.assertEqual(console.touch_display_rotation("wx2", ttl=0.0), 270)
            self.assertEqual(console.touch_rotation_for_input("wx2"), 270)
        self.assertEqual(console.TOUCH_ROT_CACHE["wx2"], (old, 270))

    def test_parse_rotation_degrees_and_failure(self):
        with patch.object(console, "dexec", return_value=(0, "mCurrentRotation=ROTATION_90\n", "")):
            self.assertEqual(console._read_touch_display_rotation("wx2"), 90)
        with patch.object(console, "dexec", return_value=(1, "", "docker failed")):
            self.assertIsNone(console._read_touch_display_rotation("wx2"))
        with patch.object(console, "dexec", side_effect=TimeoutError("timeout")):
            self.assertIsNone(console._read_touch_display_rotation("wx2"))

    def test_touch_handlers_use_nonblocking_rotation(self):
        source = (HOST / "console3.board.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count("rot = touch_rotation_for_input(name) if use_uinput else 0"), 5)
        self.assertIn('rot = touch_display_rotation(name, ttl=0.0)\n            vw, vh', source)
        self.assertNotIn('ttl=0.0 if m in ("D", "T")', source)


if __name__ == "__main__":
    unittest.main()
