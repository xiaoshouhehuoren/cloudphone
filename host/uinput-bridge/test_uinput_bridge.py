#!/usr/bin/env python3
"""Portable tests; no test opens /dev/uinput or any event node."""
import base64
import queue
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import uinput_bridge as ub


class FakeDevice:
    def __init__(self):
        self.events = []
        self.close_count = 0
        self.fail_at = None
        self.emit_count = 0

    def emit(self, event_type, code, value):
        self.emit_count += 1
        if self.emit_count == self.fail_at:
            raise ub.UinputError("injected emit failure")
        self.events.append((event_type, code, value))

    def syn(self):
        self.events.append((ub.EV_SYN, ub.SYN_REPORT, 0))

    def close(self):
        self.close_count += 1

    def frames(self):
        frames = []
        current = []
        for event in self.events:
            if event[:2] == (ub.EV_SYN, ub.SYN_REPORT):
                frames.append(current)
                current = []
            else:
                current.append(event)
        if current:
            frames.append(current)
        return frames


class KernelDedupDevice(FakeDevice):
    """Fake device that applies Linux input-core duplicate ABS filtering."""

    def __init__(self):
        super().__init__()
        self.abs_state = {}

    def emit(self, event_type, code, value):
        if event_type == ub.EV_ABS:
            if self.abs_state.get(code) == value:
                return
            self.abs_state[code] = value
        super().emit(event_type, code, value)


class BridgeTestCase(unittest.TestCase):
    def setUp(self):
        self.touch = FakeDevice()
        self.keyboard = FakeDevice()
        self.sleeps = []
        self.bridge = ub.InputBridge(
            self.touch, self.keyboard, sleeper=self.sleeps.append,
        )

    def tearDown(self):
        self.bridge.close()

    def assertOK(self, line):
        response = self.bridge.handle_line(line)
        self.assertIsNotNone(response)
        self.assertTrue(response["ok"], response)
        return response


class ParsingTests(BridgeTestCase):
    def test_json_absolute_coordinates_take_precedence(self):
        command = ub.parse_json('{"a":"down","x":5.4,"y":6.6,"fx":1,"fy":1}')
        self.assertEqual((command.action, command.x, command.y), ("D", 5, 7))

    def test_json_normalized_defaults_and_center(self):
        command = ub.parse_json('{"a":"t"}')
        self.assertEqual((command.x, command.y), (540, 1200))
        partial = ub.parse_json('{"a":"m","fx":0,"fy":1}')
        self.assertEqual((partial.x, partial.y), (0, 2399))

    def test_coordinate_boundaries_and_clamping(self):
        cases = [
            ("T -100 9999", (0, 2399)),
            ('{"a":"t","fx":-1,"fy":2}', (0, 2399)),
            ('{"a":"t","x":1079.4,"y":2399.4}', (1079, 2399)),
            ('{"a":"t","x":0,"y":0}', (0, 0)),
        ]
        for line, expected in cases:
            with self.subTest(line=line):
                command = ub.parse_line(line)
                self.assertEqual((command.x, command.y), expected)

    def test_raw_alias_and_keycode(self):
        command = ub.parse_json('{"a":"raw","line":"T 12 34"}')
        self.assertEqual((command.action, command.x, command.y), ("T", 12, 34))
        key = ub.parse_json('{"a":"key","code":"4"}')
        self.assertEqual((key.action, key.keycode), ("K", 4))

    def test_raw_subpixel_coordinates_round_like_existing_python_bridge(self):
        command = ub.parse_raw("M 1.2 3.6")
        self.assertEqual((command.x, command.y), (1, 4))

    def test_blank_line_is_ignored(self):
        self.assertIsNone(self.bridge.handle_line("  \n"))
        self.assertEqual(self.touch.events, [])

    def test_invalid_input_never_emits(self):
        invalid = [
            "nonsense", "t 1 2", "T 1", "T 1 2 3", "T nan 2", "T inf 2",
            "K", "K -1", "K 1001", "K 1.5", "P", "P %%%",
            "[]", "{bad json}", '{"a":4}', '{"a":"unknown"}',
            '{"a":"t","x":1}', '{"a":"t","x":true,"y":2}',
            '{"a":"t","fx":"nan"}', '{"a":"k"}',
            '{"a":"k","code":true}', '{"a":"k","code":1.5}',
            '{"a":"raw","line":3}', '{"a":"p","data":"%%%"}',
            '{"a":"c","data":"/+A="}', '{"a":"p","data":null}',
        ]
        for line in invalid:
            with self.subTest(line=line):
                response = self.bridge.handle_line(line)
                self.assertIsNotNone(response)
                self.assertFalse(response["ok"], response)
                self.assertIn("error", response)
        self.assertEqual(self.touch.events, [])
        self.assertEqual(self.keyboard.events, [])


class TouchEventTests(BridgeTestCase):
    def test_down_move_up_frames(self):
        self.assertOK("D 10 20")
        self.assertOK("M 30 40")
        self.assertOK("U 30 40")
        frames = self.touch.frames()
        self.assertEqual(len(frames), 3)
        down, move, up = frames
        self.assertIn((ub.EV_ABS, ub.ABS_MT_TRACKING_ID, 1), down)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_POSITION_X, 10), down)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_POSITION_Y, 20), down)
        self.assertIn((ub.EV_KEY, ub.BTN_TOUCH, 1), down)
        self.assertIn((ub.EV_ABS, ub.ABS_X, 10), down)
        self.assertIn((ub.EV_ABS, ub.ABS_Y, 20), down)
        self.assertNotIn((ub.EV_ABS, ub.ABS_MT_TRACKING_ID, 1), move)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_POSITION_X, 30), move)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_POSITION_Y, 40), move)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_TRACKING_ID, -1), up)
        self.assertIn((ub.EV_KEY, ub.BTN_TOUCH, 0), up)

    def test_tracking_ids_change_between_contacts(self):
        self.assertOK("D 1 1")
        self.assertOK("U 1 1")
        self.assertOK("D 2 2")
        self.assertOK("U 2 2")
        tracking = [
            value
            for frame in self.touch.frames()
            for event_type, code, value in frame
            if (event_type, code) == (ub.EV_ABS, ub.ABS_MT_TRACKING_ID) and value >= 0
        ]
        self.assertEqual(tracking, [1, 2])

    def test_repeated_down_recovers_previous_contact(self):
        self.assertOK("D 1 1")
        self.assertOK("D 2 2")
        frames = self.touch.frames()
        self.assertEqual(len(frames), 3)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_TRACKING_ID, -1), frames[1])
        self.assertIn((ub.EV_ABS, ub.ABS_MT_TRACKING_ID, 2), frames[2])

    def test_repeated_same_coordinate_down_retransmits_position(self):
        device = KernelDedupDevice()
        bridge = ub.InputBridge(
            device, self.keyboard, sleeper=self.sleeps.append,
        )
        self.assertTrue(bridge.handle_line("D 10 20")["ok"])
        self.assertTrue(bridge.handle_line("U 10 20")["ok"])
        self.assertTrue(bridge.handle_line("D 10 20")["ok"])
        down = device.frames()[-1]
        self.assertIn((ub.EV_ABS, ub.ABS_MT_POSITION_X, 10), down)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_POSITION_Y, 20), down)
        self.assertIn((ub.EV_ABS, ub.ABS_X, 10), down)
        self.assertIn((ub.EV_ABS, ub.ABS_Y, 20), down)

    def test_down_position_pulse_respects_bounds(self):
        for width, height, x, y in (
            (1080, 2400, 0, 0),
            (1080, 2400, 1079, 2399),
            (1080, 2400, 1079, 0),
            (1080, 2400, 0, 2399),
            (1, 1, 0, 0),
        ):
            with self.subTest(width=width, height=height, x=x, y=y):
                device = FakeDevice()
                bridge = ub.InputBridge(device, self.keyboard,
                                        width=width, height=height)
                self.assertTrue(bridge.handle_line("D %d %d" % (x, y))["ok"])
                frame = device.frames()[-1]
                xs = [value for event_type, code, value in frame
                      if (event_type, code) == (ub.EV_ABS, ub.ABS_MT_POSITION_X)]
                ys = [value for event_type, code, value in frame
                      if (event_type, code) == (ub.EV_ABS, ub.ABS_MT_POSITION_Y)]
                self.assertEqual(xs[-1], x)
                self.assertEqual(ys[-1], y)
                self.assertTrue(all(0 <= value < width for value in xs))
                self.assertTrue(all(0 <= value < height for value in ys))

    def test_tap_preserves_35ms_delay(self):
        response = self.assertOK('{"a":"tap","fx":0.5,"fy":0.5}')
        self.assertEqual(response["line"], "T 540 1200")
        self.assertEqual(response["w"], 1080)
        self.assertEqual(response["h"], 2400)
        self.assertEqual(self.sleeps, [0.035])
        self.assertEqual(len(self.touch.frames()), 2)

    def test_tap_releases_when_sleep_is_interrupted(self):
        def interrupted(_delay):
            raise RuntimeError("interrupted")
        self.bridge.sleeper = interrupted
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.bridge.execute(ub.Command("T", x=1, y=2))
        frames = self.touch.frames()
        self.assertEqual(len(frames), 2)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_TRACKING_ID, -1), frames[-1])

    def test_close_releases_active_touch_and_destroys_devices(self):
        self.assertOK("D 100 200")
        self.bridge.close()
        self.assertIn(
            (ub.EV_ABS, ub.ABS_MT_TRACKING_ID, -1),
            self.touch.frames()[-1],
        )
        self.assertEqual(self.touch.close_count, 1)
        self.assertEqual(self.keyboard.close_count, 1)
        self.bridge.close()
        self.assertEqual(self.touch.close_count, 1)
        self.assertEqual(self.keyboard.close_count, 1)

    def test_failed_release_is_retried_by_close(self):
        self.assertOK("D 1 2")
        before_failure = self.touch.emit_count
        self.touch.fail_at = before_failure + 1
        with self.assertRaises(ub.UinputError):
            self.bridge.handle_line("U 1 2")
        self.assertTrue(self.bridge._touch_active)
        self.bridge.close()
        self.assertFalse(self.bridge._touch_active)
        self.assertIn((ub.EV_ABS, ub.ABS_MT_TRACKING_ID, -1), self.touch.frames()[-1])


class KeyAndClipboardTests(BridgeTestCase):
    def test_android_keycodes_map_to_linux_down_up(self):
        self.assertOK('{"a":"k","code":4}')
        self.assertOK("K 66")
        self.assertEqual(self.keyboard.events, [
            (ub.EV_KEY, 158, 1), (ub.EV_SYN, ub.SYN_REPORT, 0),
            (ub.EV_KEY, 158, 0), (ub.EV_SYN, ub.SYN_REPORT, 0),
            (ub.EV_KEY, 28, 1), (ub.EV_SYN, ub.SYN_REPORT, 0),
            (ub.EV_KEY, 28, 0), (ub.EV_SYN, ub.SYN_REPORT, 0),
        ])

    def test_letter_mapping_is_not_linear_linux_keycode_arithmetic(self):
        self.assertEqual(ub.ANDROID_TO_LINUX_KEY[29], 30)  # A
        self.assertEqual(ub.ANDROID_TO_LINUX_KEY[30], 48)  # B
        self.assertEqual(ub.ANDROID_TO_LINUX_KEY[54], 44)  # Z

    def test_unmapped_key_fails_without_events(self):
        for code in (0, 999):
            response = self.bridge.handle_line("K %d" % code)
            self.assertFalse(response["ok"])
            self.assertEqual(response["code"], "UNSUPPORTED_KEY")
        self.assertEqual(self.keyboard.events, [])

    def test_failed_key_up_is_released_on_close(self):
        self.keyboard.fail_at = 2
        with self.assertRaises(ub.UinputError):
            self.bridge.handle_line("K 4")
        self.bridge.close()
        self.assertEqual(self.keyboard.events[-2:], [
            (ub.EV_KEY, 158, 0), (ub.EV_SYN, ub.SYN_REPORT, 0),
        ])

    def test_clipboard_requires_independent_adapter(self):
        payload = base64.b64encode("你好".encode("utf-8")).decode("ascii")
        for action in ("P", "C"):
            response = self.bridge.handle_line("%s %s" % (action, payload))
            self.assertFalse(response["ok"])
            self.assertEqual(response["code"], "CLIPBOARD_UNAVAILABLE")
        self.assertEqual(self.keyboard.events, [])

    def test_clipboard_adapter_commits_without_paste_key(self):
        texts = []
        self.bridge.clipboard = lambda text: texts.append(text) or True
        payload = base64.b64encode("你好".encode("utf-8")).decode("ascii")
        self.assertOK("C %s" % payload)
        self.assertEqual(self.keyboard.events, [])
        self.assertOK('{"a":"paste","data":"%s"}' % payload)
        self.assertEqual(texts, ["你好", "你好"])
        # Controlled-IME commitText inserts text directly; no synthetic paste key.
        self.assertEqual(self.keyboard.events, [])

    def test_rejected_clipboard_never_sends_paste_key(self):
        self.bridge.clipboard = lambda _text: False
        payload = base64.b64encode(b"text").decode("ascii")
        response = self.bridge.handle_line("P %s" % payload)
        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "CLIPBOARD_FAILED")
        self.assertEqual(self.keyboard.events, [])


class UinputWriteTests(unittest.TestCase):
    def _open_fake_fd(self):
        device = ub.UinputDevice("write-test", "keyboard", 1080, 2400)
        device._fd = 123
        device._created = True
        return device

    def test_set_bit_passes_immediate_integer(self):
        device = ub.UinputDevice("bit-test", "touch", 1080, 2400)
        device._fd = 42
        calls = []
        fake_fcntl = type("F", (), {"ioctl": staticmethod(lambda fd, req, arg: calls.append((fd, req, arg)))})
        with mock.patch.object(ub, "fcntl", fake_fcntl):
            device._set_bit("UI_SET_EVBIT(EV_KEY)", ub.UI_SET_EVBIT, ub.EV_KEY)
        self.assertEqual(calls, [(42, ub.UI_SET_EVBIT, ub.EV_KEY)])
        self.assertIsInstance(calls[0][2], int)

    def test_emit_packs_one_complete_native_input_event(self):
        device = self._open_fake_fd()
        with mock.patch.object(ub.os, "write", return_value=ub._EVENT_STRUCT.size) as write:
            device.emit(ub.EV_KEY, 158, 1)
        self.assertEqual(write.call_count, 1)
        fd, packet = write.call_args[0]
        self.assertEqual(fd, 123)
        self.assertEqual(len(packet), ub._EVENT_STRUCT.size)
        _sec, _usec, event_type, code, value = ub._EVENT_STRUCT.unpack(packet)
        self.assertEqual((event_type, code, value), (ub.EV_KEY, 158, 1))

    def test_short_input_event_write_is_fatal_not_split(self):
        device = self._open_fake_fd()
        with mock.patch.object(ub.os, "write", return_value=ub._EVENT_STRUCT.size - 1) as write:
            with self.assertRaisesRegex(ub.UinputError, "short input_event write"):
                device.emit(ub.EV_KEY, 158, 1)
        self.assertEqual(write.call_count, 1)


class ConfigurationAndSafetyTests(unittest.TestCase):
    def test_real_backend_rejects_event_nodes_before_platform_checks(self):
        for path in ("/dev/input/event0", "/tmp/not-uinput"):
            with self.subTest(path=path):
                device = ub.UinputDevice("safety-test", "touch", 1080, 2400, path=path)
                with self.assertRaisesRegex(ub.UinputError, "refusing non-uinput path"):
                    device.create()

    def test_generated_android_input_configuration(self):
        layout = ub.key_layout_text()
        self.assertIn("Vendor_6770_Product_756b.kl", layout)
        self.assertIn("key 158 BACK", layout)
        self.assertIn("key 353 DPAD_CENTER", layout)
        self.assertIn("key 135 PASTE", layout)
        idc = ub.idc_text()
        self.assertIn("Vendor_6770_Product_7574.idc", idc)
        self.assertIn("touch.deviceType = touchScreen", idc)
        self.assertIn("touch.orientationAware = 1", idc)

    def test_linux_key_mapping_is_one_to_one(self):
        linux_codes = list(ub.ANDROID_TO_LINUX_KEY.values())
        self.assertEqual(len(linux_codes), len(set(linux_codes)))

    def test_native_uinput_setup_layout_sizes(self):
        self.assertEqual(ub._SETUP_STRUCT.size, 92)
        self.assertEqual(ub._ABS_SETUP_STRUCT.size, 28)
        self.assertIn(ub._EVENT_STRUCT.size, (16, 24))


class DeviceNameTests(unittest.TestCase):
    def test_default_suffix_and_production_suffix(self):
        self.assertEqual(ub.device_names(1),
                         ("g98-wx1-touch-poc", "g98-wx1-keyboard-poc"))
        self.assertEqual(ub.device_names(12, ""),
                         ("g98-wx12-touch", "g98-wx12-keyboard"))

    def test_invalid_suffix_is_rejected(self):
        for bad in (" bad", "a/b", "-" * 25, "x;id", None):
            with self.subTest(suffix=bad):
                with self.assertRaises(ValueError):
                    ub.validate_device_suffix(bad)

    def test_parser_defaults_to_poc_and_accepts_empty_suffix(self):
        parser = ub.build_parser()
        self.assertEqual(parser.parse_args(["1"]).device_suffix, "-poc")
        self.assertEqual(
            parser.parse_args(["1", "--device-suffix=-poc"]).device_suffix, "-poc")
        self.assertEqual(
            parser.parse_args(["1", "--device-suffix", ""]).device_suffix, "")

    def test_create_devices_uses_requested_suffix(self):
        created = []

        class FakeUinputDevice:
            def __init__(self, name, kind, width, height, keycodes=()):
                created.append((name, kind))

            def create(self):
                pass

        with mock.patch.object(ub, "UinputDevice", FakeUinputDevice):
            devices = ub.create_devices(2, 100, 200, suffix="")
        self.assertEqual(len(devices), 2)
        self.assertEqual(created, [
            ("g98-wx2-touch", "touch"), ("g98-wx2-keyboard", "keyboard")])


class TextHelperClipboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-helper-token-")
        self.addCleanup(self.temp.cleanup)
        self.token = "a" * 64
        self.token_file = Path(self.temp.name) / "wx1.token"
        self.token_file.write_text(self.token + "\n", encoding="ascii")

    def fake_runner(self, stdout="", returncode=0, error=None):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            if error is not None:
                raise error
            return subprocess.CompletedProcess(command, returncode, stdout, "")

        return runner, calls

    def fake_ime_runner(self, default=ub.SOGOU_IME_ID, connections=None,
                        fail_sets=(), fail_read=False):
        state = {
            "default": default,
            "connections": list(connections or ["1"]),
            "fail_sets": set(fail_sets),
            "fail_read": fail_read,
            "sets": [],
            "status_polls": 0,
            "calls": [],
        }

        def runner(command, **kwargs):
            state["calls"].append((command, kwargs))
            if command[0:2] != ["docker", "exec"]:
                self.fail("unexpected IME command: %r" % (command,))
            if command[-3:] == ["get", "secure", "default_input_method"]:
                if state["fail_read"]:
                    return subprocess.CompletedProcess(
                        command, 1, "", "settings failed")
                return subprocess.CompletedProcess(
                    command, 0, state["default"] + "\n", "")
            if command[-3:-1] == ["ime", "set"]:
                target = command[-1]
                state["sets"].append(target)
                if target in state["fail_sets"]:
                    return subprocess.CompletedProcess(
                        command, 1, "", "injected ime set failure")
                state["default"] = target
                return subprocess.CompletedProcess(
                    command, 0, "Input method selected\n", "")
            if command[-1] == "status":
                self.assertEqual(command[:4], ["docker", "exec", "-i", "wx1"])
                state["status_polls"] += 1
                connection = (state["connections"].pop(0)
                              if len(state["connections"]) > 1
                              else state["connections"][0])
                return subprocess.CompletedProcess(
                    command, 0,
                    "OK:ready=1;connection=%s\n" % connection, "")
            if command[-2:] == ["dumpsys", "input_method"]:
                state["status_polls"] += 1
                connection = (state["connections"].pop(0)
                              if len(state["connections"]) > 1
                              else state["connections"][0])
                method = state["default"]
                connected = "true" if connection == "1" else "false"
                bound = connected
                return subprocess.CompletedProcess(
                    command, 0,
                    "  mCurMethodId=%s\n"
                    "  mCurId=%s mHaveConnection=%s mBoundToMethod=%s "
                    "mVisibleBound=true\n" % (method, method, connected, bound),
                    "")
            self.fail("unexpected fake IME command: %r" % (command,))

        return runner, state

    def test_helper_client_uses_stdin_and_checks_ack(self):
        text = "G98 中文提交 ✅ 结束"
        raw = text.encode("utf-8")
        ack = "OK:bytes=%d\n" % len(raw)
        runner, calls = self.fake_runner(stdout=ack)
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), timeout=7, runner=runner)
        self.assertIs(helper(text), True)
        command, kwargs = calls[0]
        self.assertEqual(command[:5], ["docker", "exec", "-i", "wx1", "sh"])
        self.assertEqual(command[5], "-c")
        self.assertIn("exec /system/bin/app_process", command[6])
        self.assertIn(ub.HELPER_CLIENT_CLASS, command[6])
        self.assertIn("BOOTCLASSPATH=", command[6])
        self.assertEqual(command[7:], ["sh", ub.HELPER_CLIENT_DEX, "submit"])
        encoded = base64.b64encode(raw).decode("ascii")
        self.assertEqual(kwargs["input"].splitlines(), [self.token, encoded])
        flattened = " ".join(command)
        self.assertNotIn(self.token, flattened)
        self.assertNotIn(encoded, flattened)
        self.assertNotIn("am broadcast", flattened)
        self.assertEqual(kwargs["timeout"], 7)
        self.assertEqual(kwargs["text"], True)

    def test_helper_status_uses_stdin_and_accepts_ok(self):
        runner, calls = self.fake_runner(stdout="OK:ready=1;connection=1\n")
        helper = ub.TextHelperClipboard(
            3, token_file=str(self.token_file), runner=runner)
        self.assertEqual(
            helper.status(), "OK:ready=1;connection=1")
        command, kwargs = calls[0]
        self.assertEqual(command[3], "wx3")
        self.assertEqual(command[-1], "status")
        self.assertEqual(kwargs["input"], self.token + "\n")

    def test_helper_rejects_oversize_text_without_running_docker(self):
        runner, calls = self.fake_runner()
        helper = ub.TextHelperClipboard(
            2, token_file=str(self.token_file), runner=runner)
        self.assertIs(helper("x" * (ub.HELPER_MAX_TEXT_BYTES + 1)), False)
        self.assertEqual(calls, [])

    def test_helper_failure_and_bad_ack_are_reported_as_clipboard_failure(self):
        cases = [
            self.fake_runner(returncode=1),
            self.fake_runner(stdout="ERR:Unauthorized\n"),
            self.fake_runner(stdout="OK:0\n"),
            self.fake_runner(stdout="OK:1\n"),
            self.fake_runner(stdout="unexpected output\n"),
            self.fake_runner(stdout=""),
            self.fake_runner(error=subprocess.TimeoutExpired(["docker"], 1)),
            self.fake_runner(error=OSError("docker missing")),
        ]
        for runner, _calls in cases:
            with self.subTest(runner=runner):
                bridge = ub.InputBridge(
                    FakeDevice(), FakeDevice(),
                    clipboard=ub.TextHelperClipboard(
                        1, token_file=str(self.token_file), runner=runner),
                )
                response = bridge.handle_line("P dGV4dA==")
                self.assertFalse(response["ok"])
                self.assertEqual(response["code"], "CLIPBOARD_FAILED")
                self.assertEqual(bridge.keyboard.events, [])

    def test_helper_status_failure_is_reported(self):
        for runner, _calls in (
            self.fake_runner(stdout="ERR:Unauthorized\n"),
            self.fake_runner(stdout="OK:0\n"),
            self.fake_runner(returncode=2),
        ):
            with self.subTest(runner=runner):
                with self.assertRaises(RuntimeError):
                    ub.TextHelperClipboard(
                        1, token_file=str(self.token_file),
                        runner=runner).status()

    def test_input_method_state_reads_framework_binding_without_helper_status(self):
        ime_runner, state = self.fake_ime_runner(
            default=ub.HELPER_IME_ID, connections=["0", "1"])
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), ime_runner=ime_runner)
        self.assertEqual(
            helper._input_method_state(), (ub.HELPER_IME_ID, False))
        self.assertEqual(
            helper._input_method_state(), (ub.HELPER_IME_ID, True))
        self.assertEqual(state["sets"], [])
        self.assertEqual(state["status_polls"], 2)
        self.assertEqual(
            [call[0][-2:] for call in state["calls"]],
            [["dumpsys", "input_method"], ["dumpsys", "input_method"]])

    def test_input_method_state_requires_the_helper_client_to_be_bound(self):
        output = (
            "  mCurMethodId=%s\n"
            "  mCurId=%s mHaveConnection=true mBoundToMethod=true "
            "mVisibleBound=true\n" % (ub.HELPER_IME_ID, ub.SOGOU_IME_ID)
        )
        runner, _calls = self.fake_runner(stdout=output)
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), ime_runner=runner)
        self.assertEqual(
            helper._input_method_state(), (ub.HELPER_IME_ID, False))

    def test_input_method_state_rejects_incomplete_or_failed_dump(self):
        for runner, _calls in (
            self.fake_runner(stdout="  mCurMethodId=%s\n" % ub.HELPER_IME_ID),
            self.fake_runner(returncode=1),
            self.fake_runner(error=subprocess.TimeoutExpired(["docker"], 1)),
        ):
            with self.subTest(runner=runner):
                helper = ub.TextHelperClipboard(
                    1, token_file=str(self.token_file), ime_runner=runner)
                with self.assertRaisesRegex(
                        RuntimeError, "input method state"):
                    helper._input_method_state()

    def test_clipboard_helper_is_opt_in(self):
        parser = ub.build_parser()
        self.assertFalse(parser.parse_args(["1"]).clipboard_helper)
        self.assertTrue(parser.parse_args(["1", "--clipboard-helper"]).clipboard_helper)
        self.assertEqual(parser.parse_args([
            "1", "--clipboard-helper", "--clipboard-token-file", "/run/t.json"
        ]).clipboard_token_file, "/run/t.json")

    def test_helper_reads_token_lazily_and_rejects_invalid_token_file(self):
        runner, calls = self.fake_runner(stdout="OK:bytes=1\n")
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), runner=runner)
        self.assertTrue(helper("x"))
        self.assertEqual(calls[0][1]["input"].splitlines()[0], self.token)
        rotated = "b" * 64
        self.token_file.write_text(rotated, encoding="ascii")
        self.assertTrue(helper("x"))
        self.assertEqual(calls[1][1]["input"].splitlines()[0], rotated)
        for value in ("", "not-hex\n", "a" * 63 + "\n", "A" * 64):
            with self.subTest(value=value):
                self.token_file.write_text(value, encoding="ascii")
                with self.assertRaisesRegex(RuntimeError, "invalid format"):
                    helper("x")
        self.token_file.unlink()
        with self.assertRaisesRegex(RuntimeError, "cannot read"):
            helper("x")
        self.assertEqual(len(calls), 2)

    def test_helper_requires_token_file_argument(self):
        with self.assertRaisesRegex(ValueError, "token_file is required"):
            ub.TextHelperClipboard(1, token_file="")

    def test_helper_requires_client_dex_argument(self):
        with self.assertRaisesRegex(ValueError, "client_dex is required"):
            ub.TextHelperClipboard(
                1, token_file=str(self.token_file), client_dex="")

    def test_ime_names_compare_short_and_expanded_components(self):
        self.assertTrue(ub.ime_names_equal(
            ub.SOGOU_IME_ID, "com.sohu.inputmethod.sogou/"
            "com.sohu.inputmethod.sogou.SogouIME"))
        self.assertTrue(ub.ime_names_equal(
            ub.HELPER_IME_ID, "com.g98.texthelper/"
            "com.g98.texthelper.G98InputMethodService"))
        self.assertFalse(ub.ime_names_equal(
            ub.HELPER_IME_ID, ub.SOGOU_IME_ID))
        self.assertFalse(ub.ime_names_equal("", ub.SOGOU_IME_ID))
        self.assertFalse(ub.ime_names_equal("broken", ub.SOGOU_IME_ID))

    def test_persistent_switches_to_helper_waits_for_connection_and_restores_sogou(self):
        ime_runner, state = self.fake_ime_runner(
            default=ub.SOGOU_IME_ID, connections=["0", "1"])
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            runner=ime_runner, ime_runner=ime_runner)
        text = "G98 中文"
        raw = text.encode("utf-8")
        with mock.patch.object(
                helper, "_submit_persistent_locked",
                return_value="OK:bytes=%d" % len(raw)) as submit:
            self.assertTrue(helper(text))
        self.assertEqual(state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID])
        self.assertEqual(state["default"], ub.SOGOU_IME_ID)
        self.assertEqual(state["status_polls"], 2)
        submit.assert_called_once_with(text)

    def test_persistent_already_on_helper_still_restores_sogou(self):
        ime_runner, state = self.fake_ime_runner(default=ub.HELPER_IME_ID)
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            runner=ime_runner, ime_runner=ime_runner)
        with mock.patch.object(
                helper, "_submit_persistent_locked",
                return_value="OK:bytes=1"):
            self.assertTrue(helper("x"))
        self.assertEqual(state["sets"], [ub.SOGOU_IME_ID])
        self.assertEqual(state["default"], ub.SOGOU_IME_ID)

    def test_persistent_restores_sogou_when_helper_rejects_text(self):
        ime_runner, state = self.fake_ime_runner(default=ub.SOGOU_IME_ID)
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            runner=ime_runner, ime_runner=ime_runner)
        with mock.patch.object(
                helper, "_submit_persistent_locked",
                return_value="ERR:IME_NOT_READY"):
            with self.assertRaisesRegex(RuntimeError, "rejected the text"):
                helper("x")
        self.assertEqual(state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID])
        self.assertEqual(state["default"], ub.SOGOU_IME_ID)

    def test_persistent_does_not_submit_or_leave_helper_selected_when_binding_times_out(self):
        ime_runner, state = self.fake_ime_runner(
            default=ub.SOGOU_IME_ID, connections=["0"])
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            runner=ime_runner, ime_runner=ime_runner,
            ime_ready_timeout=0.1, ime_poll_interval=0.01)
        with mock.patch.object(helper, "_submit_persistent_locked") as submit:
            with self.assertRaisesRegex(RuntimeError, "did not bind an input connection"):
                helper("x")
        self.assertEqual(submit.call_count, 0)
        self.assertEqual(state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID])
        self.assertEqual(state["default"], ub.SOGOU_IME_ID)
        self.assertGreaterEqual(state["status_polls"], 2)

    def test_persistent_reports_helper_selection_failure_and_restores_sogou(self):
        ime_runner, state = self.fake_ime_runner(
            default=ub.SOGOU_IME_ID, fail_sets={ub.HELPER_IME_ID})
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            runner=ime_runner, ime_runner=ime_runner)
        with mock.patch.object(helper, "_submit_persistent_locked") as submit:
            with self.assertRaisesRegex(RuntimeError, "cannot select controlled-IME text-helper"):
                helper("x")
        self.assertEqual(submit.call_count, 0)
        self.assertEqual(state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID])
        self.assertEqual(state["default"], ub.SOGOU_IME_ID)

    def test_persistent_reports_restore_failure_after_successful_commit(self):
        ime_runner, state = self.fake_ime_runner(
            default=ub.SOGOU_IME_ID, fail_sets={ub.SOGOU_IME_ID})
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            runner=ime_runner, ime_runner=ime_runner)
        with mock.patch.object(
                helper, "_submit_persistent_locked",
                return_value="OK:bytes=1"):
            with self.assertRaisesRegex(RuntimeError, "cannot select Sogou IME"):
                helper("x")
        self.assertEqual(state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID])
        self.assertEqual(state["default"], ub.HELPER_IME_ID)

    def test_persistent_client_reuses_worker_and_updates_token(self):
        created = []

        class FakeStdin:
            def __init__(self, process):
                self.process = process
                self.buffer = ""
                self.closed = False

            def write(self, text):
                self.buffer += text
                while "\n" in self.buffer:
                    line, self.buffer = self.buffer.split("\n", 1)
                    if self.process.pending_token is None:
                        self.process.pending_token = line
                        continue
                    token, self.process.pending_token = self.process.pending_token, None
                    payload = line
                    self.process.requests.append((token, payload))
                    if base64.b64decode(payload) != b"hang":
                        self.process.stdout.push(
                            "OK:bytes=%d" % len(base64.b64decode(payload)))

            def flush(self):
                pass

            def close(self):
                if self.closed:
                    return
                self.closed = True
                self.process.returncode = 0
                self.process.stdout.push(None)

        class FakeStdout:
            def __init__(self):
                self.lines = queue.Queue()

            def push(self, line):
                self.lines.put(line)

            def readline(self):
                line = self.lines.get()
                return "" if line is None else line + "\n"

        class FakePopen:
            def __init__(self, command, **kwargs):
                self.command = command
                self.kwargs = kwargs
                self.returncode = None
                self.pending_token = None
                self.requests = []
                self.stdout = FakeStdout()
                self.stdin = FakeStdin(self)

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    raise subprocess.TimeoutExpired(self.command, timeout)
                return self.returncode

            def terminate(self):
                self.returncode = -15

            def kill(self):
                self.returncode = -9

        def popen(command, **kwargs):
            process = FakePopen(command, **kwargs)
            created.append(process)
            return process

        ime_runner, ime_state = self.fake_ime_runner()
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            popen=popen, timeout=1, runner=ime_runner, ime_runner=ime_runner)
        # systemd's ExecStartPost provisions the token after --stdio starts.
        self.token_file.unlink()
        helper.start()
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].command[-1], "serve")
        self.assertEqual(created[0].command[:5], ["docker", "exec", "-i", "wx1", "sh"])
        self.assertNotIn(self.token, " ".join(created[0].command))
        self.assertEqual(created[0].requests, [])
        self.token_file.write_text(self.token, encoding="ascii")
        self.assertTrue(helper("G98 中文"))
        self.assertTrue(helper("second"))
        self.assertEqual(ime_state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID] * 2)
        self.assertEqual(ime_state["default"], ub.SOGOU_IME_ID)
        self.assertEqual(ime_state["status_polls"], 2)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(created[0].requests), 2)
        self.assertEqual(
            base64.b64decode(created[0].requests[1][1]).decode("utf-8"), "second")
        rotated = "b" * 64
        self.token_file.write_text(rotated, encoding="ascii")
        self.assertTrue(helper("x"))
        self.assertEqual(created[0].requests[-1][0], rotated)
        self.assertEqual(ime_state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID] * 3)
        self.assertEqual(ime_state["default"], ub.SOGOU_IME_ID)
        helper.close()
        helper.close()
        self.assertEqual(created[0].returncode, 0)

    def test_persistent_timeout_stops_worker_and_next_call_restarts(self):
        created = []

        class Pipe:
            def __init__(self, process):
                self.process = process
                self.lines = queue.Queue()

            def readline(self):
                line = self.lines.get()
                return "" if line is None else line + "\n"

            def write(self, text):
                for line in text.splitlines():
                    if not hasattr(self, "token") and line not in (
                            base64.b64encode(b"hang").decode("ascii"),
                            base64.b64encode(b"ok").decode("ascii")):
                        self.token = line
                        continue
                    payload = line
                    if base64.b64decode(payload) == b"hang":
                        continue
                    self.process.stdout.lines.put(
                        "OK:bytes=%d" % len(base64.b64decode(payload)))

            def flush(self):
                pass

            def close(self):
                self.closed = True

        class FakePopen:
            def __init__(self, command, **kwargs):
                self.command = command
                self.returncode = None
                self.closed = False
                self.stdout = Pipe(self)
                self.stdin = Pipe(self)

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    self.returncode = 0 if self.stdin.closed else -1
                return self.returncode

            def terminate(self):
                self.returncode = -15

            def kill(self):
                self.returncode = -9

        def popen(command, **kwargs):
            process = FakePopen(command, **kwargs)
            created.append(process)
            return process

        ime_runner, ime_state = self.fake_ime_runner()
        helper = ub.TextHelperClipboard(
            1, token_file=str(self.token_file), persistent=True,
            popen=popen, timeout=0.5, runner=ime_runner, ime_runner=ime_runner)
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            helper("hang")
        self.assertEqual(ime_state["default"], ub.SOGOU_IME_ID)
        self.assertEqual(len(created), 1)
        self.assertTrue(helper("ok"))
        self.assertEqual(len(created), 2)
        self.assertEqual(ime_state["sets"], [ub.HELPER_IME_ID, ub.SOGOU_IME_ID] * 2)
        self.assertEqual(ime_state["default"], ub.SOGOU_IME_ID)
        helper.close()


class InputdClipboardTests(unittest.TestCase):
    """The Sogou-preserving P/C path uses a reusable root inputd process."""

    def fake_popen(self, replies=None, ready=True, exit_before_ready=False):
        created = []
        pending = iter(replies or [])

        class Stdout:
            def __init__(self):
                self.lines = queue.Queue()

            def readline(self):
                line = self.lines.get()
                return "" if line is None else line + "\n"

        class Stdin:
            def __init__(self, process):
                self.process = process
                self.closed = False

            def write(self, text):
                if self.closed or self.process.returncode is not None:
                    raise BrokenPipeError("fake inputd stdin closed")
                for line in text.splitlines():
                    self.process.requests.append(line)
                    try:
                        response = next(pending)
                    except StopIteration:
                        response = "PASTE ok=true pkg=root len=1"
                    if callable(response):
                        response = response(line)
                    if response is not None:
                        self.process.stdout.lines.put(response)

            def flush(self):
                pass

            def close(self):
                if self.closed:
                    return
                self.closed = True
                if self.process.returncode is None:
                    self.process.returncode = 0
                self.process.stdout.lines.put(None)

        class Process:
            def __init__(self, command, kwargs):
                self.command = command
                self.kwargs = kwargs
                self.returncode = None
                self.requests = []
                self.stdout = Stdout()
                self.stdin = Stdin(self)
                if exit_before_ready:
                    self.returncode = 1
                    self.stdout.lines.put(None)
                elif ready:
                    self.stdout.lines.put("READY")

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    raise subprocess.TimeoutExpired(self.command, timeout)
                return self.returncode

            def terminate(self):
                self.returncode = -15

            def kill(self):
                self.returncode = -9

        def popen(command, **kwargs):
            process = Process(command, kwargs)
            created.append(process)
            return process

        return popen, created

    def fake_runner(self, returncode=0):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, returncode, "", "docker cp failed")

        return runner, calls

    def test_fast_clipboard_reuses_inputd_and_never_switches_ime(self):
        popen, created = self.fake_popen()
        runner, calls = self.fake_runner()
        clipboard = ub.InputdClipboard(3, runner=runner, popen=popen, timeout=1)
        self.addCleanup(clipboard.close)
        clipboard.start()
        clipboard.start()
        self.assertEqual(len(created), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0][0],
            ["docker", "cp", ub.DEFAULT_INPUTD_JAR,
             "wx3:/data/local/tmp/inputd.jar"],
        )
        process = created[0]
        self.assertEqual(
            process.command[:6],
            ["docker", "exec", "-i", "wx3", "sh", "-c"],
        )
        self.assertEqual(process.command[6], ub.INPUTD_CLIENT_SCRIPT)
        self.assertIn("ANDROID_[A-Z0-9_]+=", process.command[6])
        self.assertIn("BOOTCLASSPATH=", process.command[6])
        self.assertIn("app_process /data/local/tmp", process.command[6])
        self.assertIn(ub.DEFAULT_INPUTD_JAR, calls[0][0][2])
        text = "G98 中文输入✓"
        self.assertIs(clipboard(text), True)
        self.assertIs(clipboard("second"), True)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(process.requests), 2)
        for request, expected in zip(process.requests, (text, "second")):
            self.assertTrue(request.startswith("P "))
            self.assertEqual(
                base64.b64decode(request[2:]).decode("utf-8"), expected)
        self.assertNotIn("ime", " ".join(calls[0][0]).lower())

    def test_fast_clipboard_rejects_oversize_text_and_invalid_arguments(self):
        popen, created = self.fake_popen()
        runner, calls = self.fake_runner()
        clipboard = ub.InputdClipboard(1, runner=runner, popen=popen)
        self.assertIs(clipboard("x" * (ub.HELPER_MAX_TEXT_BYTES + 1)), False)
        self.assertEqual(created, [])
        self.assertEqual(calls, [])
        for overrides in (
            {"instance": 0}, {"instance": 100}, {"instance": 1, "jar_path": ""},
            {"instance": 1, "timeout": 0},
        ):
            kwargs = {"instance": 1}
            kwargs.update(overrides)
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    ub.InputdClipboard(**kwargs)

    def test_fast_clipboard_install_failure_is_explicit(self):
        popen, created = self.fake_popen()
        runner, _calls = self.fake_runner(returncode=1)
        clipboard = ub.InputdClipboard(1, runner=runner, popen=popen)
        with self.assertRaisesRegex(RuntimeError, "cannot install inputd clipboard client"):
            clipboard.start()
        self.assertEqual(created, [])

        def failing_popen(command, **kwargs):
            raise OSError("docker unavailable")

        runner, _calls = self.fake_runner()
        clipboard = ub.InputdClipboard(1, runner=runner, popen=failing_popen)
        with self.assertRaisesRegex(RuntimeError, "worker failed to start"):
            clipboard.start()

    def test_fast_clipboard_exit_or_readiness_timeout_is_explicit(self):
        popen, _created = self.fake_popen(exit_before_ready=True)
        runner, _calls = self.fake_runner()
        clipboard = ub.InputdClipboard(1, runner=runner, popen=popen, timeout=0.5)
        with self.assertRaisesRegex(RuntimeError, "worker exited with status 1"):
            clipboard.start()

        popen, _created = self.fake_popen(ready=False)
        clipboard = ub.InputdClipboard(1, runner=runner, popen=popen, timeout=0.05)
        with self.assertRaisesRegex(RuntimeError, "did not become ready"):
            clipboard.start()

    def test_fast_clipboard_bad_ack_reports_failure_without_typing(self):
        popen, created = self.fake_popen(replies=[
            "PASTE ok=false pkg=root len=1",
            "PASTE ok=true pkg=root len=1",
        ])
        runner, _calls = self.fake_runner()
        clipboard = ub.InputdClipboard(1, runner=runner, popen=popen, timeout=0.5)
        self.addCleanup(clipboard.close)
        bridge = ub.InputBridge(
            FakeDevice(), FakeDevice(), clipboard=clipboard,
        )
        response = bridge.handle_line("P " + base64.b64encode(b"bad").decode("ascii"))
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["code"], "CLIPBOARD_FAILED")
        self.assertEqual(bridge.keyboard.events, [])
        self.assertIs(clipboard("good"), True)
        self.assertEqual(len(created), 2)
        self.assertEqual(created[0].requests,
                         ["P " + base64.b64encode(b"bad").decode("ascii")])
        self.assertEqual(created[1].requests,
                         ["P " + base64.b64encode(b"good").decode("ascii")])

    def test_fast_clipboard_timeout_stops_worker_and_next_call_restarts(self):
        popen, created = self.fake_popen(replies=[None])
        runner, _calls = self.fake_runner()
        clipboard = ub.InputdClipboard(1, runner=runner, popen=popen, timeout=0.05)
        self.addCleanup(clipboard.close)
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            clipboard("hang")
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].returncode, 0)
        self.assertIs(clipboard("ok"), True)
        self.assertEqual(len(created), 2)
        self.assertEqual(
            created[1].requests,
            ["P " + base64.b64encode(b"ok").decode("ascii")],
        )


class ShutdownSignalTests(unittest.TestCase):
    def setUp(self):
        ub._stop_signal_received = False

    def tearDown(self):
        ub._stop_signal_received = False

    def test_stop_handler_only_raises_once(self):
        with self.assertRaises(ub._StopSignal):
            ub._stop_handler(signal.SIGTERM, None)
        ub._stop_handler(signal.SIGTERM, None)
        self.assertTrue(ub._stop_signal_received)

    def test_bridge_close_does_not_wrap_stop_signal(self):
        class InterruptingDevice(FakeDevice):
            def close(self):
                raise ub._StopSignal()

        touch = InterruptingDevice()
        keyboard = FakeDevice()
        bridge = ub.InputBridge(touch, keyboard)
        with self.assertRaises(ub._StopSignal):
            bridge.close()
        self.assertTrue(bridge._closed)

    def test_main_returns_zero_for_stop_signal(self):
        with mock.patch.object(ub, "_main", side_effect=ub._StopSignal()):
            self.assertEqual(ub.main([]), 0)


if __name__ == "__main__":
    unittest.main()
