#!/usr/bin/env python3
"""Portable unit tests for console3's opt-in uinput socket client."""
import base64
import json
import os
import socket
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import touch_backend as tb  # noqa: E402


class _Server:
    def __init__(self, path, responses):
        self.responses = list(responses)
        self.requests = []
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                raw = self.rfile.readline()
                if not raw:
                    return
                outer.requests.append(json.loads(raw.decode("utf-8")))
                response = outer.responses.pop(0) if outer.responses else {"ok": False}
                if isinstance(response, bytes):
                    self.wfile.write(response)
                else:
                    self.wfile.write((json.dumps(response) + "\n").encode("utf-8"))
                self.wfile.flush()

        self.server = socketserver.ThreadingUnixStreamServer(path, Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "requires Unix-domain sockets")
class TouchBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-touch-client-")
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "wx-touch-1.sock")
        self.client = tb.UinputTouchClient(socket_dir=self.temp.name,
                                           connect_timeout=1, response_timeout=2)

    def test_instance_name_mapping(self):
        self.assertEqual(tb.instance_number("wx1"), 1)
        self.assertEqual(tb.instance_number("wx12"), 12)
        for bad in ("", "wx", "wx0x1", "../wx1", "wx1;id"):
            with self.assertRaises(ValueError):
                tb.instance_number(bad)
        self.assertTrue(self.client.socket_path("wx1").endswith("wx-touch-1.sock"))

    def test_missing_socket_is_not_ready_and_fails_without_spawning(self):
        self.assertFalse(self.client.ready("wx1"))
        ok, err = self.client.send_line("wx1", "T 10 20")
        self.assertFalse(ok)
        self.assertIn("unavailable", err)

    def test_ready_accepts_server_without_sending_a_command(self):
        with _Server(self.path, []) as server:
            self.assertTrue(self.client.ready("wx1"))
            self.assertEqual(server.requests, [])

    def test_send_line_uses_raw_protocol(self):
        with _Server(self.path, [{"ok": True, "line": "T 540 635"}]) as server:
            ok, err = self.client.send_line("wx1", "T 540 635")
            self.assertTrue(ok)
            self.assertEqual(err, "")
            self.assertEqual(server.requests, [{"a": "raw", "line": "T 540 635"}])

    def test_send_line_reports_bridge_failure(self):
        with _Server(self.path, [{"ok": False, "error": "DEVICE_FATAL"}]) as server:
            ok, err = self.client.send_line("wx1", "K 4")
            self.assertFalse(ok)
            self.assertIn("DEVICE_FATAL", err)

    def test_paste_sends_strict_base64_and_reports_helper_failure(self):
        with _Server(self.path, [
            {"ok": True},
            {"ok": False, "error": "helper absent", "code": "CLIPBOARD_FAILED"},
        ]) as server:
            ok, err = self.client.paste("wx1", "中文 ✅")
            self.assertTrue(ok)
            self.assertEqual(err, "")
            ok, err = self.client.paste("wx1", "不应粘贴")
            self.assertFalse(ok)
            self.assertIn("CLIPBOARD_FAILED", err)
            self.assertEqual(server.requests[0]["a"], "paste")
            self.assertEqual(base64.b64decode(server.requests[0]["data"]).decode("utf-8"), "中文 ✅")

    def test_bad_or_oversize_payload_never_contacts_service(self):
        with _Server(self.path, []) as server:
            for text in ("", "x" * (tb.CLIPBOARD_MAX_BYTES + 1)):
                ok, err = self.client.paste("wx1", text)
                self.assertFalse(ok)
                self.assertTrue(err)
            self.assertEqual(server.requests, [])

    def test_invalid_or_truncated_response_is_reported(self):
        with _Server(self.path, [b"not-json\n", b"", b"[" + b"x" * 70000 + b"\n"]) as server:
            ok, err = self.client.send_line("wx1", "T 1 2")
            self.assertFalse(ok)
            self.assertIn("invalid JSON", err)
            ok, err = self.client.send_line("wx1", "T 1 2")
            self.assertFalse(ok)
            self.assertIn("closed", err)
            ok, err = self.client.send_line("wx1", "T 1 2")
            self.assertFalse(ok)
            self.assertIn("too large", err)

    def test_console_default_stays_inputd_and_uinput_is_explicit(self):
        source = (ROOT / "host" / "console3.board.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("G98_TOUCH_BACKEND", "inputd")', source)
        self.assertIn('os.environ.get("G98_TOUCH_BACKEND_BY_INSTANCE", "")', source)
        self.assertIn('if touch_backend_for(name) == "uinput":', source)
        self.assertIn("from touch_backend import UinputTouchClient", source)
        self.assertIn('os.environ.get("G98_TOUCH_CLIPBOARD_HELPER", "")', source)

    def test_parse_instance_backend_map(self):
        self.assertEqual(tb.parse_instance_backend_map(""), {})
        self.assertEqual(
            tb.parse_instance_backend_map(" wx1=uinput, wx2=inputd, "),
            {"wx1": "uinput", "wx2": "inputd"})
        for raw in ("wx1", "wx0=uinput", "bad=uinput", "wx1=adb",
                    "wx1=uinput,wx1=inputd", "wx1=uinput=extra"):
            with self.assertRaises(ValueError):
                tb.parse_instance_backend_map(raw)


class TouchPointMappingTests(unittest.TestCase):
    W, H = 1080, 2400

    def test_uinput_raw_inverse_rotation(self):
        # Values observed on isolated wx6 with IDC touch.orientationAware=1.
        cases = [
            (0, 0.5, 635 / 2400, (540, 635)),
            (90, 1200 / 2400, 625 / 1080, (455, 1200)),
            (180, 0.5, 635 / 2400, (540, 1765)),
            (270, 0.5, 625 / 1080, (625, 1200)),
        ]
        for deg, fx, fy, expected in cases:
            with self.subTest(deg=deg):
                self.assertEqual(
                    tb.touch_point(self.W, self.H, deg, fx, fy, "uinput"),
                    expected)

    def test_uinput_clamps_inclusive_edges(self):
        self.assertEqual(tb.touch_point(self.W, self.H, 0, 1, 1, "uinput"), (1080 - 1, 2400 - 1))
        self.assertEqual(tb.touch_point(self.W, self.H, 90, 0, 0, "uinput"), (1080 - 1, 0))
        self.assertEqual(tb.touch_point(self.W, self.H, 90, 1, 1, "uinput"), (0, 2400 - 1))
        self.assertEqual(tb.touch_point(self.W, self.H, 270, 0, 0, "uinput"), (0, 2400 - 1))
        self.assertEqual(tb.touch_point(self.W, self.H, 270, 1, 1, "uinput"), (1080 - 1, 0))

    def test_logical_backends_use_rotated_display_dimensions(self):
        self.assertEqual(tb.touch_point(self.W, self.H, 0, 0.5, 0.5, "inputd"), (540, 1200))
        self.assertEqual(tb.touch_point(self.W, self.H, 90, 0.5, 625 / 1080, "shell"),
                         (1200, 625))
        self.assertEqual(tb.touch_point(self.W, self.H, 180, 0.5, 0.5, "inputd"), (540, 1200))
        self.assertEqual(tb.touch_point(self.W, self.H, 270, 0.5, 625 / 1080, "logical"),
                         (1200, 625))

    def test_invalid_mapping_inputs(self):
        for args in [
            (0, 2400, 0, 0.5, 0.5, "uinput"),
            (1080, 2400, 45, 0.5, 0.5, "uinput"),
            (1080, 2400, 90, float("nan"), 0.5, "uinput"),
            (1080, 2400, 90, 0.5, float("inf"), "inputd"),
            (1080, 2400, 90, 0.5, 0.5, "adb"),
        ]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                tb.touch_point(*args)


if __name__ == "__main__":
    unittest.main()
