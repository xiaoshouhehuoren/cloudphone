#!/usr/bin/env python3
"""Isolated Linux /dev/uinput PoC for the cloudphone input protocol.

Only /dev/uinput is opened by the real backend.  Tests inject fake devices and
never require Linux, root, Android, or a real input device.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import errno
import json
import math
import os
import queue
import re
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

try:
    import fcntl
except ImportError:  # Allows the parser and fake-device tests on non-Linux hosts.
    fcntl = None


UINPUT_PATH = "/dev/uinput"
DEFAULT_SCREEN = (1080, 2400)
DEFAULT_SOCKET_TEMPLATE = "/run/g98/wx-uinput-{n}-poc.sock"
DEFAULT_DEVICE_SUFFIX = "-poc"
DEVICE_SUFFIX_RE = re.compile(r"^[A-Za-z0-9_.-]{0,24}$")
MAX_LINE_BYTES = 64 * 1024
HELPER_CLIENT_DEX = "/data/local/tmp/g98-textclient.dex"
HELPER_CLIENT_CLASS = "com.g98.textclient.G98TextClient"
DEFAULT_INPUTD_JAR = "/srv/redroid/inputd.jar"
INPUTD_CLIENT_SCRIPT = (
    'ZPID=$(pidof zygote64); '
    '[ -n "$ZPID" ] || { echo ERR:Zygote; exit 1; }; '
    'for KV in $(tr "\\000" "\\n" < /proc/$ZPID/environ | '
    'grep -E "^(ANDROID_[A-Z0-9_]+=|BOOTCLASSPATH=|SYSTEMSERVERCLASSPATH=|'
    'STANDALONE_SYSTEMSERVER_JARS=)"); '
    'do export "$KV"; done; '
    'export CLASSPATH=/data/local/tmp/inputd.jar; '
    'exec /system/bin/app_process /data/local/tmp '
    '--nice-name=g98-inputd-clipboard inputd.InputDaemon'
)
HELPER_CLIENT_SCRIPT = (
    'ZPID=$(pidof zygote64); '
    '[ -n "$ZPID" ] || { echo ERR:Zygote; exit 1; }; '
    'for KV in $(tr "\\000" "\\n" < /proc/$ZPID/environ | '
    'grep -E "^(ANDROID_[A-Z0-9_]+=|BOOTCLASSPATH=|SYSTEMSERVERCLASSPATH=|'
    'STANDALONE_SYSTEMSERVER_JARS=)"); '
    'do export "$KV"; done; '
    'export CLASSPATH=$1; shift; '
    'exec /system/bin/app_process /system/bin --nice-name=g98-textclient '
    'com.g98.textclient.G98TextClient "$@"'
)
HELPER_TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
HELPER_TOKEN_MAX_BYTES = 128
HELPER_MAX_TEXT_BYTES = 32 * 1024
HELPER_TIMEOUT_SECONDS = 20.0
HELPER_IME_ID = "com.g98.texthelper/.G98InputMethodService"
SOGOU_IME_ID = "com.sohu.inputmethod.sogou/.SogouIME"
IME_SWITCH_TIMEOUT_SECONDS = 2.0
IME_SWITCH_POLL_SECONDS = 0.05
CURRENT_IME_RE = re.compile(r"^\s*mCurMethodId=(\S+)\s*$", re.MULTILINE)
CURRENT_IME_BINDING_RE = re.compile(
    r"^\s*mCurId=(\S+)\s+mHaveConnection=(true|false)\s+"
    r"mBoundToMethod=(true|false)\b", re.MULTILINE)

EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
SYN_REPORT = 0
BTN_TOUCH = 0x14A
ABS_X = 0x00
ABS_Y = 0x01
ABS_MT_SLOT = 0x2F
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36
ABS_MT_TRACKING_ID = 0x39
INPUT_PROP_DIRECT = 0x01
BUS_VIRTUAL = 0x06
VENDOR_ID = 0x6770
TOUCH_PRODUCT_ID = 0x7574
KEYBOARD_PRODUCT_ID = 0x756B


# Linux generic _IOC encoding (the ABI used by x86 and ARM Linux).
def _ioc(direction: int, kind: int, number: int, size: int) -> int:
    return ((direction << 30) | (size << 16) | (kind << 8) | number)


def _io(kind: int, number: int) -> int:
    return _ioc(0, kind, number, 0)


def _iow(kind: int, number: int, size: int) -> int:
    return _ioc(1, kind, number, size)


_INT_STRUCT = struct.Struct("@i")
_SETUP_STRUCT = struct.Struct("@HHHH80sI")
_ABS_SETUP_STRUCT = struct.Struct("@H2xiiiiii")
_EVENT_STRUCT = struct.Struct("@llHHi")

UI_DEV_CREATE = _io(ord("U"), 1)
UI_DEV_DESTROY = _io(ord("U"), 2)
UI_DEV_SETUP = _iow(ord("U"), 3, _SETUP_STRUCT.size)
UI_ABS_SETUP = _iow(ord("U"), 4, _ABS_SETUP_STRUCT.size)
UI_SET_EVBIT = _iow(ord("U"), 100, _INT_STRUCT.size)
UI_SET_KEYBIT = _iow(ord("U"), 101, _INT_STRUCT.size)
UI_SET_ABSBIT = _iow(ord("U"), 103, _INT_STRUCT.size)
UI_SET_PROPBIT = _iow(ord("U"), 110, _INT_STRUCT.size)


class CommandError(Exception):
    """A request error which can be reported without stopping the daemon."""

    code = "BAD_COMMAND"


class ClipboardUnavailable(CommandError):
    code = "CLIPBOARD_UNAVAILABLE"


def ime_names_equal(left: str, right: str) -> bool:
    """Compare short ``pkg/.Service`` and expanded IME component names."""
    def expand(value: str) -> Optional[str]:
        package, sep, service = value.partition("/")
        if not sep or not package or not service:
            return None
        if service.startswith("."):
            service = package + service
        return package + "/" + service

    return expand(left) is not None and expand(left) == expand(right)


class TextHelperClipboard:
    """Host adapter for the G98 controlled-IME gateway in wxN.

    The per-instance token and Base64 payload are supplied only on stdin to a
    root ``app_process`` client.  That client reaches the helper's
    signature-protected, exported ContentProvider through a narrow framework
    Binder call; neither the token nor the payload is placed in argv/environ.
    Production enables ``persistent`` so one already-started client handles a
    stream of commits instead of paying framework startup for every character.
    Android only delivers input to the selected IME, so persistent production
    calls temporarily select this helper, wait for its input connection, commit
    the text, and restore the user-facing Sogou default in all cases. The
    historical one-shot path remains available for callers and tests that
    inject a ``runner``. Success requires exit 0 (one-shot) and the exact
    ``OK:bytes=<UTF-8 byte count>`` result.
    """

    def __init__(self, instance: int,
                 token_file: str,
                 timeout: float = HELPER_TIMEOUT_SECONDS,
                 runner: Callable[..., object] = subprocess.run,
                 client_dex: str = HELPER_CLIENT_DEX,
                 persistent: bool = False,
                 popen: Callable[..., object] = subprocess.Popen,
                 steady_ime: str = SOGOU_IME_ID,
                 ime_runner: Optional[Callable[..., object]] = None,
                 ime_ready_timeout: float = IME_SWITCH_TIMEOUT_SECONDS,
                 ime_poll_interval: float = IME_SWITCH_POLL_SECONDS):
        if not 1 <= instance <= 99:
            raise ValueError("instance must be 1..99")
        if not token_file:
            raise ValueError("token_file is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if not client_dex:
            raise ValueError("client_dex is required")
        if ime_ready_timeout <= 0:
            raise ValueError("ime_ready_timeout must be positive")
        if ime_poll_interval <= 0:
            raise ValueError("ime_poll_interval must be positive")
        self.instance = instance
        self.container = "wx%d" % instance
        self.token_file = token_file
        self.timeout = timeout
        self.client_dex = client_dex
        self._runner = runner
        self._ime_runner = ime_runner or subprocess.run
        self.persistent = bool(persistent)
        self._popen = popen
        self.steady_ime = steady_ime
        self.ime_ready_timeout = ime_ready_timeout
        self.ime_poll_interval = ime_poll_interval
        self._worker_lock = threading.Lock()
        self._process: Optional[object] = None
        self._responses: Optional["queue.Queue[Optional[str]]"] = None
        self._reader: Optional[threading.Thread] = None

    def _read_token(self) -> str:
        try:
            with open(self.token_file, "rb") as handle:
                data = handle.read(HELPER_TOKEN_MAX_BYTES + 1)
        except OSError as exc:
            raise RuntimeError(
                "cannot read text-helper auth token: %s" % exc) from exc
        if len(data) > HELPER_TOKEN_MAX_BYTES:
            raise RuntimeError("text-helper auth token is too large")
        try:
            token = data.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise RuntimeError("text-helper auth token is not ASCII") from exc
        if not HELPER_TOKEN_RE.fullmatch(token):
            raise RuntimeError("text-helper auth token has an invalid format")
        return token

    def command(self, mode: str = "submit") -> List[str]:
        if mode not in ("status", "submit", "serve"):
            raise ValueError("mode must be status, submit, or serve")
        return [
            "docker", "exec", "-i", self.container,
            "sh", "-c", HELPER_CLIENT_SCRIPT, "sh",
            self.client_dex, mode,
        ]

    def _run(self, mode: str, token: str, text: Optional[str] = None) -> str:
        payload = ""
        if mode == "submit":
            if text is None:
                raise ValueError("text is required for submit")
            payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
        stdin = token + "\n" + (payload + "\n" if payload else "")
        try:
            result = self._runner(
                self.command(mode), input=stdin,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=self.timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                "text-helper client invocation failed: %s" % exc) from exc
        if result.returncode != 0:
            raise RuntimeError(
                "text-helper client exited with status %s" % result.returncode)
        lines = (result.stdout or "").strip().splitlines()
        return lines[-1].strip() if lines else ""

    def status(self) -> str:
        line = self._run("status", self._read_token())
        if not re.fullmatch(r"OK:ready=1;connection=[01]", line):
            raise RuntimeError("text-helper status was not acknowledged: %s" % line)
        return line

    def _ime_command(self, *args: str) -> List[str]:
        return ["docker", "exec", self.container] + list(args)

    def _ime_error(self, completed: object) -> str:
        detail = ((getattr(completed, "stderr", "") or "")
                  or (getattr(completed, "stdout", "") or "")).strip()
        return detail[-240:] if detail else "no diagnostic output"

    def _ime_default(self) -> str:
        try:
            completed = self._ime_runner(
                self._ime_command(
                    "settings", "get", "secure", "default_input_method"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=min(self.timeout, 5.0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                "cannot read current default input method: %s" % exc) from exc
        if completed.returncode != 0:
            raise RuntimeError(
                "cannot read current default input method: %s"
                % self._ime_error(completed))
        value = (completed.stdout or "").strip()
        if value in ("", "null"):
            raise RuntimeError("current default input method is empty")
        return value

    def _ime_set(self, ime_id: str, label: str) -> None:
        try:
            completed = self._ime_runner(
                self._ime_command("ime", "set", ime_id),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=min(self.timeout, 5.0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("cannot select %s: %s" % (label, exc)) from exc
        if completed.returncode != 0:
            raise RuntimeError("cannot select %s: %s"
                               % (label, self._ime_error(completed)))

    def _restore_steady_ime(self) -> None:
        self._ime_set(self.steady_ime, "Sogou IME")
        actual = self._ime_default()
        if not ime_names_equal(actual, self.steady_ime):
            raise RuntimeError(
                "Sogou IME was selected but default input method is %s" % actual)

    def _input_method_state(self) -> Tuple[str, bool]:
        """Read the active IME and whether it is bound to the focused editor.

        The one-shot helper ``status`` command starts an app_process VM and is
        too slow for a readiness poll. Android's own input-method dump is
        cheap and reflects the framework binding we actually need.
        """
        try:
            completed = self._ime_runner(
                self._ime_command("dumpsys", "input_method"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=min(self.timeout, 5.0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                "cannot inspect input method state: %s" % exc) from exc
        if completed.returncode != 0:
            raise RuntimeError(
                "cannot inspect input method state: %s"
                % self._ime_error(completed))
        output = completed.stdout or ""
        method_match = CURRENT_IME_RE.search(output)
        binding_match = CURRENT_IME_BINDING_RE.search(output)
        if method_match is None or binding_match is None:
            raise RuntimeError("input method state is incomplete")
        method = method_match.group(1)
        current = binding_match.group(1)
        connected = binding_match.group(2) == "true"
        bound = binding_match.group(3) == "true"
        return method, connected and bound and ime_names_equal(method, current)

    def _wait_for_helper_connection(self) -> None:
        deadline = time.monotonic() + self.ime_ready_timeout
        last = "not ready"
        while True:
            try:
                method, bound = self._input_method_state()
            except Exception as exc:
                last = str(exc)
            else:
                if bound and ime_names_equal(method, HELPER_IME_ID):
                    return
                last = "method=%s bound=%s" % (method, "true" if bound else "false")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    "text-helper did not bind an input connection within %.2fs (%s)"
                    % (self.ime_ready_timeout, last))
            time.sleep(min(self.ime_poll_interval, remaining))

    def _worker_alive(self) -> bool:
        process = self._process
        return bool(
            process is not None
            and process.poll() is None
            and self._responses is not None
        )

    def _stop_worker_locked(self) -> None:
        process = self._process
        reader = self._reader
        self._process = None
        self._responses = None
        self._reader = None
        if process is not None:
            try:
                if process.stdin is not None:
                    process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=0.2)

    def _start_worker_locked(self) -> None:
        self._stop_worker_locked()
        try:
            process = self._popen(
                self.command("serve"),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                "text-helper persistent client failed to start: %s" % exc) from exc
        responses: "queue.Queue[Optional[str]]" = queue.Queue()

        def pump() -> None:
            stream = process.stdout
            try:
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    responses.put(line.rstrip("\r\n"))
            except Exception:
                pass
            finally:
                responses.put(None)

        reader = threading.Thread(
            target=pump, name="g98-text-helper-reader", daemon=True)
        self._process = process
        self._responses = responses
        self._reader = reader
        reader.start()

    def start(self) -> None:
        """Start the reusable client in the background (persistent mode only)."""
        if not self.persistent:
            return
        # Provisioning may create the per-instance token after the bridge has
        # started (the production ExecStartPost runs after --stdio).  The
        # Java worker reads the token per request, so it can warm up now and
        # the first submit will validate the freshly provisioned token.
        with self._worker_lock:
            if not self._worker_alive():
                self._start_worker_locked()

    def close(self) -> None:
        if not self.persistent:
            return
        with self._worker_lock:
            self._stop_worker_locked()

    def _submit_persistent_locked(self, text: str) -> str:
        token = self._read_token()
        payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
        if not self._worker_alive():
            self._start_worker_locked()
        process = self._process
        responses = self._responses
        try:
            process.stdin.write(token + "\n" + payload + "\n")
            process.stdin.flush()
        except (OSError, ValueError) as exc:
            self._stop_worker_locked()
            raise RuntimeError(
                "text-helper persistent client write failed: %s" % exc) from exc
        try:
            line = responses.get(timeout=self.timeout)
        except queue.Empty as exc:
            self._stop_worker_locked()
            raise RuntimeError(
                "text-helper persistent client timed out") from exc
        if line is None:
            status = process.poll()
            self._stop_worker_locked()
            raise RuntimeError(
                "text-helper persistent client exited%s"
                % ("" if status is None else " with status %s" % status))
        if not (line.startswith("OK:") or line.startswith("ERR:")):
            self._stop_worker_locked()
        return line

    def _submit_persistent(self, text: str) -> str:
        with self._worker_lock:
            return self._submit_persistent_locked(text)

    def _submit_with_steady_ime(self, text: str, raw: bytes) -> bool:
        with self._worker_lock:
            try:
                current = self._ime_default()
                if not ime_names_equal(current, HELPER_IME_ID):
                    self._ime_set(HELPER_IME_ID, "controlled-IME text-helper")
                self._wait_for_helper_connection()
                line = self._submit_persistent_locked(text)
                return self._validate_submit(raw, line)
            finally:
                self._restore_steady_ime()

    @staticmethod
    def _validate_submit(raw: bytes, line: str) -> bool:
        if line == "OK:bytes=%d" % len(raw):
            return True
        if line.startswith("ERR:"):
            raise RuntimeError("text-helper rejected the text: %s" % line)
        if line.startswith("OK:"):
            # Any other positive acknowledgement is not trustworthy.
            raise RuntimeError("text-helper byte count did not match the committed text")
        raise RuntimeError("text-helper did not acknowledge the text commit")

    def __call__(self, text: str) -> bool:
        raw = text.encode("utf-8")
        if len(raw) > HELPER_MAX_TEXT_BYTES:
            return False
        if self.persistent:
            if self.steady_ime:
                return self._submit_with_steady_ime(text, raw)
            line = self._submit_persistent(text)
        else:
            line = self._run("submit", self._read_token(), text)
        return self._validate_submit(raw, line)


class InputdClipboard:
    """Fast P/C path using one persistent root InputDaemon per instance.

    The daemon sets Android's clipboard and injects KEYCODE_PASTE with
    InputManager. It is warmed once at bridge startup (about seven seconds),
    then each paste is a single stdin line and usually returns in roughly
    30 ms. Most importantly, it never changes the default input method, so
    Sogou stays active instead of switching the IME around every character.

    Only Base64 text is written to the root daemon's stdin. The host supplies
    the trusted ``inputd.jar`` with ``docker cp`` before starting the worker.
    """

    def __init__(self, instance: int, jar_path: str = DEFAULT_INPUTD_JAR,
                 timeout: float = HELPER_TIMEOUT_SECONDS,
                 runner: Callable[..., object] = subprocess.run,
                 popen: Callable[..., object] = subprocess.Popen):
        if not 1 <= instance <= 99:
            raise ValueError("instance must be 1..99")
        if not jar_path:
            raise ValueError("jar_path is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.instance = instance
        self.container = "wx%d" % instance
        self.jar_path = jar_path
        self.timeout = timeout
        self._runner = runner
        self._popen = popen
        self._worker_lock = threading.Lock()
        self._process: Optional[object] = None
        self._responses: Optional["queue.Queue[Optional[str]]"] = None
        self._reader: Optional[threading.Thread] = None
        self._ready = False

    def command(self) -> List[str]:
        return [
            "docker", "exec", "-i", self.container,
            "sh", "-c", INPUTD_CLIENT_SCRIPT,
        ]

    def _install_locked(self) -> None:
        try:
            completed = self._runner(
                ["docker", "cp", self.jar_path,
                 "%s:/data/local/tmp/inputd.jar" % self.container],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=min(self.timeout, 15.0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                "cannot install inputd clipboard client: %s" % exc) from exc
        if completed.returncode != 0:
            detail = ((completed.stderr or "") or (completed.stdout or "")).strip()
            raise RuntimeError(
                "cannot install inputd clipboard client: %s"
                % (detail[-240:] if detail else "docker cp failed"))

    def _worker_alive(self) -> bool:
        process = self._process
        return bool(
            process is not None and process.poll() is None
            and self._responses is not None
        )

    def _stop_worker_locked(self) -> None:
        process = self._process
        reader = self._reader
        self._process = None
        self._responses = None
        self._reader = None
        self._ready = False
        if process is not None:
            try:
                if process.stdin is not None:
                    process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=0.2)

    def _start_worker_locked(self) -> None:
        self._stop_worker_locked()
        self._install_locked()
        try:
            process = self._popen(
                self.command(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                "inputd clipboard worker failed to start: %s" % exc) from exc
        responses: "queue.Queue[Optional[str]]" = queue.Queue()

        def pump() -> None:
            stream = process.stdout
            try:
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    responses.put(line.rstrip("\r\n"))
            except Exception:
                pass
            finally:
                responses.put(None)

        reader = threading.Thread(
            target=pump, name="g98-inputd-clipboard-reader", daemon=True)
        self._process = process
        self._responses = responses
        self._reader = reader
        reader.start()
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._stop_worker_locked()
                raise RuntimeError("inputd clipboard worker did not become ready")
            try:
                line = responses.get(timeout=remaining)
            except queue.Empty:
                self._stop_worker_locked()
                raise RuntimeError("inputd clipboard worker did not become ready")
            if line is None:
                status = process.poll()
                self._stop_worker_locked()
                raise RuntimeError(
                    "inputd clipboard worker exited%s"
                    % ("" if status is None else " with status %s" % status))
            if line.strip() == "READY":
                self._ready = True
                return

    def start(self) -> None:
        """Warm the reusable inputd clipboard worker before accepting input."""
        with self._worker_lock:
            if not self._worker_alive() or not self._ready:
                self._start_worker_locked()

    def close(self) -> None:
        with self._worker_lock:
            self._stop_worker_locked()

    def _submit_locked(self, text: str) -> bool:
        if not self._worker_alive() or not self._ready:
            self._start_worker_locked()
        payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
        process = self._process
        responses = self._responses
        try:
            process.stdin.write("P " + payload + "\n")
            process.stdin.flush()
        except (OSError, ValueError) as exc:
            self._stop_worker_locked()
            raise RuntimeError(
                "inputd clipboard write failed: %s" % exc) from exc
        try:
            line = responses.get(timeout=self.timeout)
        except queue.Empty:
            self._stop_worker_locked()
            raise RuntimeError("inputd clipboard timed out")
        if line is None:
            status = process.poll()
            self._stop_worker_locked()
            raise RuntimeError(
                "inputd clipboard worker exited%s"
                % ("" if status is None else " with status %s" % status))
        if line.startswith("PASTE ok=true"):
            return True
        self._stop_worker_locked()
        if line.startswith("PASTE "):
            raise RuntimeError("inputd clipboard failed: %s" % line)
        raise RuntimeError(
            "inputd clipboard did not acknowledge the paste: %s" % line)

    def __call__(self, text: str) -> bool:
        raw = text.encode("utf-8")
        if len(raw) > HELPER_MAX_TEXT_BYTES:
            return False
        with self._worker_lock:
            return self._submit_locked(text)


class UinputError(Exception):
    """A fatal device creation/write/cleanup error."""


@dataclass(frozen=True)
class Command:
    action: str
    x: Optional[int] = None
    y: Optional[int] = None
    keycode: Optional[int] = None
    payload: Optional[str] = None
    text: Optional[str] = None

    def canonical(self) -> str:
        if self.action in ("D", "M", "U", "T"):
            return "%s %d %d" % (self.action, self.x, self.y)
        if self.action == "K":
            return "K %d" % self.keycode
        return "%s %s" % (self.action, self.payload)


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise CommandError("%s must be a finite number" % label)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise CommandError("%s must be a finite number" % label)
    if not math.isfinite(number):
        raise CommandError("%s must be a finite number" % label)
    return number


def _clamp_pixel(value: float, extent: int) -> int:
    return int(round(max(0.0, min(float(extent - 1), value))))


def _json_coordinates(request: Dict[str, object], width: int, height: int) -> Tuple[int, int]:
    # Preserve wx-touchd.py: absolute x/y wins; otherwise fx/fy defaults to 0.5.
    if "x" in request or "y" in request:
        if "x" not in request or "y" not in request:
            raise CommandError("absolute coordinates require both x and y")
        x = _finite_number(request["x"], "x")
        y = _finite_number(request["y"], "y")
    else:
        fx = _finite_number(request.get("fx", 0.5), "fx")
        fy = _finite_number(request.get("fy", 0.5), "fy")
        x = fx * (width - 1)
        y = fy * (height - 1)
    return _clamp_pixel(x, width), _clamp_pixel(y, height)


def _raw_coordinates(parts: Sequence[str], width: int, height: int) -> Tuple[int, int]:
    x = _finite_number(parts[1], "x")
    y = _finite_number(parts[2], "y")
    return _clamp_pixel(x, width), _clamp_pixel(y, height)


def _decode_clipboard(payload: object) -> Tuple[str, str]:
    if not isinstance(payload, str):
        raise CommandError("clipboard payload must be a Base64 string")
    try:
        raw = base64.b64decode(payload.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError):
        raise CommandError("invalid Base64 clipboard payload")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CommandError("clipboard payload is not valid UTF-8")
    return payload, text


def _parse_keycode(value: object) -> int:
    if isinstance(value, bool):
        raise CommandError("bad key code")
    try:
        code = int(value)
    except (TypeError, ValueError, OverflowError):
        raise CommandError("bad key code")
    if isinstance(value, float) and not value.is_integer():
        raise CommandError("bad key code")
    if isinstance(value, str) and not re.fullmatch(r"[+-]?\d+", value.strip()):
        raise CommandError("bad key code")
    if not 0 <= code <= 1000:
        raise CommandError("bad key code")
    return code


def parse_raw(line: str, width: int = DEFAULT_SCREEN[0], height: int = DEFAULT_SCREEN[1]) -> Command:
    """Parse D/M/U/T x y, K android_code, or P/C base64."""
    parts = line.strip().split()
    if not parts:
        raise CommandError("empty command")
    action = parts[0]
    if action in ("D", "M", "U", "T"):
        if len(parts) != 3:
            raise CommandError("%s requires x and y" % action)
        x, y = _raw_coordinates(parts, width, height)
        return Command(action, x=x, y=y)
    if action == "K":
        if len(parts) != 2:
            raise CommandError("K requires one Android keycode")
        return Command("K", keycode=_parse_keycode(parts[1]))
    if action in ("P", "C"):
        if len(parts) != 2:
            raise CommandError("%s requires one Base64 payload" % action)
        payload, text = _decode_clipboard(parts[1])
        return Command(action, payload=payload, text=text)
    raise CommandError("unknown raw command")


def parse_json(line: str, width: int = DEFAULT_SCREEN[0], height: int = DEFAULT_SCREEN[1]) -> Command:
    try:
        request = json.loads(line)
    except (json.JSONDecodeError, RecursionError):
        raise CommandError("invalid JSON")
    if not isinstance(request, dict):
        raise CommandError("JSON request must be an object")
    action_value = request.get("a", "")
    if not isinstance(action_value, str):
        raise CommandError("unknown action")
    action = action_value.lower()
    aliases = {
        "t": "T", "tap": "T",
        "d": "D", "down": "D",
        "m": "M", "move": "M",
        "u": "U", "up": "U",
        "k": "K", "key": "K",
        "p": "P", "paste": "P",
        "c": "C", "clip": "C", "clipboard": "C",
    }
    if action == "raw":
        raw = request.get("line", "")
        if not isinstance(raw, str):
            raise CommandError("raw line must be a string")
        return parse_raw(raw, width, height)
    if action not in aliases:
        raise CommandError("unknown action")
    canonical = aliases[action]
    if canonical in ("D", "M", "U", "T"):
        x, y = _json_coordinates(request, width, height)
        return Command(canonical, x=x, y=y)
    if canonical == "K":
        if "code" not in request:
            raise CommandError("bad key code")
        return Command("K", keycode=_parse_keycode(request["code"]))
    payload_value = request.get("data", request.get("b64"))
    payload, text = _decode_clipboard(payload_value)
    return Command(canonical, payload=payload, text=text)


def parse_line(line: str, width: int = DEFAULT_SCREEN[0], height: int = DEFAULT_SCREEN[1]) -> Command:
    stripped = line.strip()
    if stripped.startswith("{"):
        return parse_json(stripped, width, height)
    return parse_raw(stripped, width, height)


# Android keycode -> (Linux input keycode, Android key-layout label).
# The generated per-device .kl file is required for exact mapping on Android.
_KEY_PAIRS = {
    3: (102, "HOME"), 4: (158, "BACK"), 5: (169, "CALL"),
    17: (522, "STAR"), 18: (523, "POUND"),
    19: (103, "DPAD_UP"), 20: (108, "DPAD_DOWN"),
    21: (105, "DPAD_LEFT"), 22: (106, "DPAD_RIGHT"),
    23: (353, "DPAD_CENTER"), 24: (115, "VOLUME_UP"),
    25: (114, "VOLUME_DOWN"), 26: (116, "POWER"), 27: (212, "CAMERA"),
    28: (355, "CLEAR"), 55: (51, "COMMA"), 56: (52, "PERIOD"),
    57: (56, "ALT_LEFT"), 58: (100, "ALT_RIGHT"),
    59: (42, "SHIFT_LEFT"), 60: (54, "SHIFT_RIGHT"),
    61: (15, "TAB"), 62: (57, "SPACE"), 64: (150, "EXPLORER"),
    65: (155, "ENVELOPE"), 66: (28, "ENTER"), 67: (14, "DEL"),
    68: (41, "GRAVE"), 69: (12, "MINUS"), 70: (13, "EQUALS"),
    71: (26, "LEFT_BRACKET"), 72: (27, "RIGHT_BRACKET"),
    73: (43, "BACKSLASH"), 74: (39, "SEMICOLON"),
    75: (40, "APOSTROPHE"), 76: (53, "SLASH"), 82: (139, "MENU"),
    84: (217, "SEARCH"), 85: (164, "MEDIA_PLAY_PAUSE"),
    86: (166, "MEDIA_STOP"), 87: (163, "MEDIA_NEXT"),
    88: (165, "MEDIA_PREVIOUS"), 89: (168, "MEDIA_REWIND"),
    90: (208, "MEDIA_FAST_FORWARD"), 91: (113, "MUTE"),
    92: (104, "PAGE_UP"), 93: (109, "PAGE_DOWN"),
    111: (1, "ESCAPE"), 112: (111, "FORWARD_DEL"),
    113: (29, "CTRL_LEFT"), 114: (97, "CTRL_RIGHT"),
    115: (58, "CAPS_LOCK"), 116: (70, "SCROLL_LOCK"),
    117: (125, "META_LEFT"), 118: (126, "META_RIGHT"),
    119: (464, "FUNCTION"), 120: (99, "SYSRQ"), 121: (411, "BREAK"),
    124: (110, "INSERT"), 125: (159, "FORWARD"),
    126: (200, "MEDIA_PLAY"), 127: (201, "MEDIA_PAUSE"),
    128: (160, "MEDIA_CLOSE"), 129: (161, "MEDIA_EJECT"),
    130: (167, "MEDIA_RECORD"), 143: (69, "NUM_LOCK"),
    154: (98, "NUMPAD_DIVIDE"), 155: (55, "NUMPAD_MULTIPLY"),
    156: (74, "NUMPAD_SUBTRACT"), 157: (78, "NUMPAD_ADD"),
    158: (83, "NUMPAD_DOT"), 159: (121, "NUMPAD_COMMA"),
    160: (96, "NUMPAD_ENTER"), 161: (117, "NUMPAD_EQUALS"),
    162: (179, "NUMPAD_LEFT_PAREN"), 163: (180, "NUMPAD_RIGHT_PAREN"),
    165: (358, "INFO"), 166: (402, "CHANNEL_UP"), 167: (403, "CHANNEL_DOWN"),
    168: (418, "ZOOM_IN"), 169: (419, "ZOOM_OUT"), 170: (377, "TV"),
    172: (365, "GUIDE"), 173: (366, "DVR"), 174: (156, "BOOKMARK"),
    175: (370, "CAPTIONS"), 176: (141, "SETTINGS"),
    177: (356, "TV_POWER"), 183: (398, "PROG_RED"),
    184: (399, "PROG_GREEN"), 185: (400, "PROG_YELLOW"),
    186: (401, "PROG_BLUE"), 187: (580, "APP_SWITCH"),
    204: (368, "LANGUAGE_SWITCH"), 207: (429, "CONTACTS"),
    208: (397, "CALENDAR"), 209: (391, "MUSIC"), 210: (140, "CALCULATOR"),
    216: (124, "YEN"), 217: (89, "RO"), 219: (583, "ASSIST"),
    220: (224, "BRIGHTNESS_DOWN"), 221: (225, "BRIGHTNESS_UP"),
    223: (142, "SLEEP"), 224: (143, "WAKEUP"),
    229: (405, "LAST_CHANNEL"), 231: (582, "VOICE_ASSIST"),
    233: (388, "TV_TELETEXT"), 262: (138, "HELP"),
    277: (137, "CUT"), 278: (133, "COPY"), 279: (135, "PASTE"),
    284: (204, "ALL_APPS"), 285: (173, "REFRESH"),
}
_KEY_PAIRS[7] = (11, "0")
for _android in range(8, 17):
    _KEY_PAIRS[_android] = (_android - 6, str(_android - 7))
for _offset, _linux in enumerate([
    30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50,
    49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44,
]):
    _KEY_PAIRS[29 + _offset] = (_linux, chr(ord("A") + _offset))
for _index in range(12):
    _KEY_PAIRS[131 + _index] = (59 + _index if _index < 10 else 87 + _index - 10, "F%d" % (_index + 1))
for _android, _linux, _label in [
    (144, 82, "NUMPAD_0"), (145, 79, "NUMPAD_1"), (146, 80, "NUMPAD_2"),
    (147, 81, "NUMPAD_3"), (148, 75, "NUMPAD_4"), (149, 76, "NUMPAD_5"),
    (150, 77, "NUMPAD_6"), (151, 71, "NUMPAD_7"), (152, 72, "NUMPAD_8"),
    (153, 73, "NUMPAD_9"),
]:
    _KEY_PAIRS[_android] = (_linux, _label)

ANDROID_TO_LINUX_KEY = {android: pair[0] for android, pair in _KEY_PAIRS.items()}


def key_layout_text() -> str:
    lines = [
        "# PoC key layout for Vendor_%04x_Product_%04x.kl" % (VENDOR_ID, KEYBOARD_PRODUCT_ID),
        "# Install only in the disposable validation container; see README.md.",
    ]
    for android, (linux, label) in sorted(_KEY_PAIRS.items()):
        lines.append("key %d %s" % (linux, label))
    return "\n".join(lines) + "\n"


def idc_text() -> str:
    return "\n".join([
        "# PoC input device configuration for Vendor_%04x_Product_%04x.idc" % (VENDOR_ID, TOUCH_PRODUCT_ID),
        "touch.deviceType = touchScreen",
        "# Let InputReader rotate the raw panel coordinates with the display.",
        "touch.orientationAware = 1",
        "",
    ])


class UinputDevice:
    """One owned virtual device; never opens an existing event node."""

    def __init__(self, name: str, kind: str, width: int, height: int,
                 keycodes: Sequence[int] = (), path: str = UINPUT_PATH):
        self.name = name
        self.kind = kind
        self.width = width
        self.height = height
        self.keycodes = tuple(sorted(set(keycodes)))
        self.path = path
        self._fd: Optional[int] = None
        self._created = False

    def _ioctl(self, operation: str, request: int, payload: object = 0) -> None:
        if self._fd is None:
            raise UinputError("%s: device is not open" % self.name)
        try:
            fcntl.ioctl(self._fd, request, payload)
        except OSError as exc:
            raise UinputError("%s: %s failed: errno=%s (%s)" % (
                self.name, operation, exc.errno, exc.strerror)) from exc

    def _set_bit(self, operation: str, request: int, bit: int) -> None:
        # UI_SET_*BIT ioctls take the bit number as an immediate integer, not a
        # pointer to an int; packing it makes the kernel read the buffer address
        # as the bit index and fail with EINVAL (verified on 6.18.48-ophub-g98).
        self._ioctl(operation, request, bit)

    def _setup_abs(self, code: int, maximum: int) -> None:
        self._set_bit("UI_SET_ABSBIT(%d)" % code, UI_SET_ABSBIT, code)
        payload = _ABS_SETUP_STRUCT.pack(code, 0, 0, maximum, 0, 0, 0)
        self._ioctl("UI_ABS_SETUP(%d)" % code, UI_ABS_SETUP, payload)

    def create(self) -> None:
        if self.path != UINPUT_PATH:
            raise UinputError("refusing non-uinput path: %s" % self.path)
        if self._fd is not None:
            raise UinputError("%s: create called twice" % self.name)
        if fcntl is None or not sys.platform.startswith("linux"):
            raise UinputError("real uinput devices require Linux with fcntl")
        flags = os.O_WRONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
        try:
            self._fd = os.open(self.path, flags)
            if self.kind == "touch":
                self._set_bit("UI_SET_EVBIT(EV_KEY)", UI_SET_EVBIT, EV_KEY)
                self._set_bit("UI_SET_EVBIT(EV_ABS)", UI_SET_EVBIT, EV_ABS)
                self._set_bit("UI_SET_KEYBIT(BTN_TOUCH)", UI_SET_KEYBIT, BTN_TOUCH)
                self._set_bit("UI_SET_PROPBIT(INPUT_PROP_DIRECT)", UI_SET_PROPBIT, INPUT_PROP_DIRECT)
                self._setup_abs(ABS_X, self.width - 1)
                self._setup_abs(ABS_Y, self.height - 1)
                self._setup_abs(ABS_MT_SLOT, 0)
                self._setup_abs(ABS_MT_POSITION_X, self.width - 1)
                self._setup_abs(ABS_MT_POSITION_Y, self.height - 1)
                self._setup_abs(ABS_MT_TRACKING_ID, 0x7FFFFFFF)
            elif self.kind == "keyboard":
                self._set_bit("UI_SET_EVBIT(EV_KEY)", UI_SET_EVBIT, EV_KEY)
                for code in self.keycodes:
                    self._set_bit("UI_SET_KEYBIT(%d)" % code, UI_SET_KEYBIT, code)
            else:
                raise UinputError("unknown virtual device kind: %s" % self.kind)
            product = TOUCH_PRODUCT_ID if self.kind == "touch" else KEYBOARD_PRODUCT_ID
            encoded_name = self.name.encode("utf-8")[:79]
            setup = _SETUP_STRUCT.pack(BUS_VIRTUAL, VENDOR_ID, product, 1, encoded_name, 0)
            self._ioctl("UI_DEV_SETUP", UI_DEV_SETUP, setup)
            self._ioctl("UI_DEV_CREATE", UI_DEV_CREATE)
            self._created = True
        except Exception as exc:
            try:
                self.close()
            except UinputError:
                pass
            if isinstance(exc, UinputError):
                raise
            raise UinputError("%s: cannot create %s: %s" % (self.name, self.path, exc)) from exc

    def emit(self, event_type: int, code: int, value: int) -> None:
        if self._fd is None or not self._created:
            raise UinputError("%s: device is not created" % self.name)
        now = time.time_ns()
        seconds, remainder = divmod(now, 1_000_000_000)
        packet = _EVENT_STRUCT.pack(seconds, remainder // 1000, event_type, code, value)
        try:
            written = os.write(self._fd, packet)
            if written != len(packet):
                raise OSError(errno.EIO, "short input_event write: %d/%d bytes" % (written, len(packet)))
        except OSError as exc:
            raise UinputError("%s: input_event write failed: errno=%s (%s)" % (
                self.name, exc.errno, exc.strerror)) from exc

    def syn(self) -> None:
        self.emit(EV_SYN, SYN_REPORT, 0)

    def close(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        created, self._created = self._created, False
        errors = []
        if created:
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY, 0)
            except OSError as exc:
                errors.append("UI_DEV_DESTROY errno=%s (%s)" % (exc.errno, exc.strerror))
        try:
            os.close(fd)
        except OSError as exc:
            errors.append("close errno=%s (%s)" % (exc.errno, exc.strerror))
        if errors:
            raise UinputError("%s: %s" % (self.name, "; ".join(errors)))


def validate_device_suffix(suffix: str) -> str:
    """Keep the per-instance device names bounded and shell/arg-safe."""
    if not isinstance(suffix, str) or not DEVICE_SUFFIX_RE.match(suffix):
        raise ValueError("device suffix must match [A-Za-z0-9_.-]{0,24}")
    return suffix


def device_names(instance: int, suffix: str = DEFAULT_DEVICE_SUFFIX) -> Tuple[str, str]:
    validate_device_suffix(suffix)
    return ("g98-wx%d-touch%s" % (instance, suffix),
            "g98-wx%d-keyboard%s" % (instance, suffix))


def create_devices(instance: int, width: int, height: int,
                   suffix: str = DEFAULT_DEVICE_SUFFIX) -> Tuple[UinputDevice, UinputDevice]:
    touch_name, keyboard_name = device_names(instance, suffix)
    touch = UinputDevice(touch_name, "touch", width, height)
    keyboard = UinputDevice(
        keyboard_name, "keyboard", width, height,
        keycodes=tuple(ANDROID_TO_LINUX_KEY.values()),
    )
    try:
        touch.create()
        keyboard.create()
    except Exception:
        for device in (keyboard, touch):
            try:
                device.close()
            except UinputError:
                pass
        raise
    return touch, keyboard


class InputBridge:
    """Thread-safe command executor with one single-touch and one keyboard."""

    def __init__(self, touch: object, keyboard: object,
                 width: int = DEFAULT_SCREEN[0], height: int = DEFAULT_SCREEN[1],
                 clipboard: Optional[Callable[[str], bool]] = None,
                 sleeper: Callable[[float], None] = time.sleep):
        self.touch = touch
        self.keyboard = keyboard
        self.width = width
        self.height = height
        self.clipboard = clipboard
        self.sleeper = sleeper
        self._lock = threading.RLock()
        self._closed = False
        self._touch_active = False
        self._tracking_id = 0
        self._x = 0
        self._y = 0
        self._pressed_keys = set()

    def handle_line(self, line: str) -> Optional[Dict[str, object]]:
        if not line.strip():
            return None
        try:
            command = parse_line(line, self.width, self.height)
            self.execute(command)
            return {
                "ok": True, "line": command.canonical(),
                "w": self.width, "h": self.height,
            }
        except CommandError as exc:
            return {"ok": False, "error": str(exc), "code": exc.code}

    def execute(self, command: Command) -> None:
        with self._lock:
            if self._closed:
                raise UinputError("bridge is closed")
            if command.action == "D":
                if self._touch_active:
                    self._touch_up(self._x, self._y)
                self._touch_down(command.x, command.y)
            elif command.action == "M":
                self._touch_move(command.x, command.y)
            elif command.action == "U":
                self._touch_up(command.x, command.y)
            elif command.action == "T":
                self._touch_down(command.x, command.y)
                try:
                    self.sleeper(0.035)
                finally:
                    self._touch_up(command.x, command.y)
            elif command.action == "K":
                self._key(command.keycode)
            elif command.action in ("P", "C"):
                self._clipboard(command)
            else:
                raise CommandError("unknown action")

    def _frame(self, events: Sequence[Tuple[int, int, int]]) -> None:
        for event_type, code, value in events:
            self.touch.emit(event_type, code, value)
        self.touch.syn()

    @staticmethod
    def _nudge_coordinate(value: int, maximum: int) -> Optional[int]:
        """Return an in-range coordinate that differs from value, if possible."""
        if maximum <= 0:
            return None
        return value + 1 if value < maximum else value - 1

    def _touch_down(self, x: int, y: int) -> None:
        self._tracking_id = (self._tracking_id + 1) & 0x7FFFFFFF
        if self._tracking_id == 0:
            self._tracking_id = 1
        self._touch_active = True
        self._x, self._y = x, y
        # The kernel drops an ABS value identical to the last one on the device
        # (per MT slot for MT axes).  A repeated tap at exactly the previous
        # coordinates would therefore lose its position events and Android
        # would not recognize a fresh touch at that point.  Send a one-pixel
        # pulse before the real coordinates so every down carries a position
        # update, while the frame still ends at exactly x/y.
        x_pulse = self._nudge_coordinate(x, self.width - 1)
        y_pulse = self._nudge_coordinate(y, self.height - 1)
        events = [
            (EV_ABS, ABS_MT_SLOT, 0),
            (EV_ABS, ABS_MT_TRACKING_ID, self._tracking_id),
        ]
        if x_pulse is not None:
            events.append((EV_ABS, ABS_MT_POSITION_X, x_pulse))
        if y_pulse is not None:
            events.append((EV_ABS, ABS_MT_POSITION_Y, y_pulse))
        events.extend([
            (EV_ABS, ABS_MT_POSITION_X, x), (EV_ABS, ABS_MT_POSITION_Y, y),
            (EV_KEY, BTN_TOUCH, 1),
        ])
        if x_pulse is not None:
            events.append((EV_ABS, ABS_X, x_pulse))
        if y_pulse is not None:
            events.append((EV_ABS, ABS_Y, y_pulse))
        events.extend([(EV_ABS, ABS_X, x), (EV_ABS, ABS_Y, y)])
        self._frame(events)

    def _touch_move(self, x: int, y: int) -> None:
        self._x, self._y = x, y
        self._frame([
            (EV_ABS, ABS_MT_SLOT, 0),
            (EV_ABS, ABS_MT_POSITION_X, x), (EV_ABS, ABS_MT_POSITION_Y, y),
            (EV_ABS, ABS_X, x), (EV_ABS, ABS_Y, y),
        ])

    def _touch_up(self, x: int, y: int) -> None:
        self._x, self._y = x, y
        self._frame([
            (EV_ABS, ABS_MT_SLOT, 0),
            (EV_ABS, ABS_MT_POSITION_X, x), (EV_ABS, ABS_MT_POSITION_Y, y),
            (EV_ABS, ABS_MT_TRACKING_ID, -1), (EV_KEY, BTN_TOUCH, 0),
            (EV_ABS, ABS_X, x), (EV_ABS, ABS_Y, y),
        ])
        # Clear only after a complete release frame; close() retries on failure.
        self._touch_active = False

    def _key(self, android_code: int) -> None:
        if android_code not in ANDROID_TO_LINUX_KEY:
            error = CommandError("unsupported Android keycode: %s" % android_code)
            error.code = "UNSUPPORTED_KEY"
            raise error
        linux_code = ANDROID_TO_LINUX_KEY[android_code]
        self._pressed_keys.add(linux_code)
        self.keyboard.emit(EV_KEY, linux_code, 1)
        self.keyboard.syn()
        self.keyboard.emit(EV_KEY, linux_code, 0)
        self.keyboard.syn()
        self._pressed_keys.discard(linux_code)

    def _clipboard(self, command: Command) -> None:
        if self.clipboard is None:
            raise ClipboardUnavailable(
                "controlled-IME text gateway is not configured; no text was committed")
        try:
            accepted = self.clipboard(command.text)
        except Exception as exc:
            error = CommandError("controlled-IME text gateway failed: %s" % exc)
            error.code = "CLIPBOARD_FAILED"
            raise error
        if accepted is not True:
            error = CommandError("controlled-IME text gateway rejected the text")
            error.code = "CLIPBOARD_FAILED"
            raise error

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            errors = []
            if self._touch_active:
                try:
                    self._touch_up(self._x, self._y)
                except Exception as exc:
                    errors.append("touch recovery: %s" % exc)
            for linux_code in sorted(self._pressed_keys):
                try:
                    self.keyboard.emit(EV_KEY, linux_code, 0)
                    self.keyboard.syn()
                except Exception as exc:
                    errors.append("key %d recovery: %s" % (linux_code, exc))
            self._pressed_keys.clear()
            for device in (self.touch, self.keyboard):
                try:
                    device.close()
                except Exception as exc:
                    errors.append(str(exc))
            if errors:
                raise UinputError("cleanup errors: %s" % "; ".join(errors))


def _prepare_socket(path: str) -> None:
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(metadata.st_mode):
        raise UinputError("refusing to replace non-socket path: %s" % path)
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(0.25)
        probe.connect(path)
    except OSError as exc:
        if exc.errno not in (errno.ECONNREFUSED, errno.ENOENT):
            raise UinputError("cannot probe existing socket %s: %s" % (path, exc)) from exc
    else:
        raise UinputError("PoC socket is already in use: %s" % path)
    finally:
        probe.close()
    os.unlink(path)


def _unlink_owned_socket(path: str, identity: Optional[Tuple[int, int]]) -> None:
    if identity is None:
        return
    try:
        metadata = os.lstat(path)
        if stat.S_ISSOCK(metadata.st_mode) and (metadata.st_dev, metadata.st_ino) == identity:
            os.unlink(path)
    except FileNotFoundError:
        pass


class _StopSignal(BaseException):
    """Internal shutdown control flow; cleanup must not report it as an error."""
    pass


_stop_signal_received = False


# Windows lacks UnixStreamServer; tests only need the module to import.
_UnixBase = getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)


class _UnixServer(socketserver.ThreadingMixIn, _UnixBase):
    daemon_threads = True
    allow_reuse_address = True


class _Handler(socketserver.StreamRequestHandler):
    def _fatal(self, exc: Exception) -> None:
        self.server.fatal = True
        print("[uinput-poc] fatal: %s" % exc, file=sys.stderr, flush=True)
        try:
            self.server.bridge.close()
        except Exception as cleanup_error:
            print("[uinput-poc] cleanup: %s" % cleanup_error, file=sys.stderr, flush=True)
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def handle(self) -> None:
        while True:
            raw = self.rfile.readline(MAX_LINE_BYTES + 1)
            if not raw:
                return
            too_long = len(raw) > MAX_LINE_BYTES
            while too_long and not raw.endswith(b"\n"):
                raw = self.rfile.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    break
            try:
                if too_long:
                    response = {"ok": False, "error": "command line too long", "code": "LINE_TOO_LONG"}
                else:
                    line = raw.decode("utf-8", "replace").strip()
                    response = self.server.bridge.handle_line(line)
                    if response is None:
                        continue
            except Exception as exc:
                response = {"ok": False, "error": "fatal device error: %s" % exc, "code": "DEVICE_FATAL"}
                self._fatal(exc)
            self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()
            if self.server.fatal:
                return


def _positive_extent(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 32767:
        raise argparse.ArgumentTypeError("extent must be 1..32767")
    return number


def _instance(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 99:
        raise argparse.ArgumentTypeError("instance must be 1..99")
    return number


def _device_suffix(value: str) -> str:
    try:
        return validate_device_suffix(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("n", nargs="?", type=_instance, help="wx instance number, e.g. 1 for wx1")
    parser.add_argument("--width", type=_positive_extent, default=DEFAULT_SCREEN[0])
    parser.add_argument("--height", type=_positive_extent, default=DEFAULT_SCREEN[1])
    parser.add_argument("--socket", default="", help="isolated PoC Unix socket path")
    parser.add_argument("--stdio", action="store_true", help="use stdin/stdout instead of a Unix socket")
    parser.add_argument(
        "--device-suffix", type=_device_suffix, default=DEFAULT_DEVICE_SUFFIX,
        help="suffix for host uinput device names (default -poc; use --device-suffix=-poc or --device-suffix= for values starting with '-')")
    parser.add_argument(
        "--clipboard-helper", action="store_true",
        help="enable the persistent inputd clipboard and PASTE path on wxN")
    parser.add_argument(
        "--clipboard-token-file", default="",
        help="host-side per-instance text-helper token file (required with --clipboard-helper; the fast inputd path does not need it)")
    parser.add_argument("--print-key-layout", action="store_true", help="print the Android .kl and exit without devices")
    parser.add_argument("--print-idc", action="store_true", help="print the Android .idc and exit without devices")
    return parser


def _stop_handler(_signum: int, _frame: object) -> None:
    global _stop_signal_received
    if _stop_signal_received:
        return
    _stop_signal_received = True
    raise _StopSignal()


def _install_signal_handlers() -> None:
    global _stop_signal_received
    _stop_signal_received = False
    signal.signal(signal.SIGTERM, _stop_handler)
    signal.signal(signal.SIGINT, _stop_handler)


def _run_stdio(bridge: InputBridge) -> int:
    print("READY", flush=True)
    try:
        for raw in sys.stdin:
            if len(raw.encode("utf-8")) > MAX_LINE_BYTES:
                response = {"ok": False, "error": "command line too long", "code": "LINE_TOO_LONG"}
            else:
                response = bridge.handle_line(raw)
            if response is not None:
                print(json.dumps(response, ensure_ascii=False), flush=True)
    except _StopSignal:
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": "fatal device error: %s" % exc, "code": "DEVICE_FATAL"}), flush=True)
        return 1
    return 0


def _main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.print_key_layout:
        sys.stdout.write(key_layout_text())
        return 0
    if args.print_idc:
        sys.stdout.write(idc_text())
        return 0
    if args.n is None:
        build_parser().error("n is required unless printing configuration")
    if not sys.platform.startswith("linux"):
        print("ERROR: real /dev/uinput PoC requires Linux; unit tests are portable", file=sys.stderr)
        return 2
    if args.clipboard_helper and not args.clipboard_token_file:
        print("ERROR: --clipboard-token-file is required with --clipboard-helper", file=sys.stderr)
        return 2
    if args.clipboard_token_file and not args.clipboard_helper:
        print("ERROR: --clipboard-token-file requires --clipboard-helper", file=sys.stderr)
        return 2
    touch = keyboard = clipboard = None
    try:
        touch, keyboard = create_devices(
            args.n, args.width, args.height, suffix=args.device_suffix)
        clipboard = (InputdClipboard(args.n)
                     if args.clipboard_helper else None)
        bridge = InputBridge(
            touch, keyboard, args.width, args.height, clipboard=clipboard)
    except Exception as exc:
        for device in (keyboard, touch):
            if device is not None:
                try:
                    device.close()
                except Exception:
                    pass
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    _install_signal_handlers()
    if clipboard is not None:
        try:
            # Warm the persistent clipboard daemon while the input server starts
            # accepting requests. Failure is non-fatal here: the first P/C will
            # retry and report an explicit CLIPBOARD_FAILED if startup is broken.
            clipboard.start()
        except Exception as exc:
            print("WARNING: inputd clipboard warm-up failed: %s" % exc,
                  file=sys.stderr, flush=True)
    status = 0
    if args.stdio:
        try:
            status = _run_stdio(bridge)
        finally:
            try:
                bridge.close()
            except Exception as exc:
                print("ERROR: cleanup: %s" % exc, file=sys.stderr)
                status = 1
            if clipboard is not None:
                try:
                    clipboard.close()
                except Exception as exc:
                    print("ERROR: cleanup: %s" % exc, file=sys.stderr)
                    status = 1
        return status
    path = args.socket or DEFAULT_SOCKET_TEMPLATE.format(n=args.n)
    server = None
    identity = None
    try:
        parent = os.path.dirname(path) or "."
        os.makedirs(parent, exist_ok=True)
        _prepare_socket(path)
        server = _UnixServer(path, _Handler)
        server.bridge = bridge
        server.fatal = False
        os.chmod(path, 0o600)
        metadata = os.lstat(path)
        identity = (metadata.st_dev, metadata.st_ino)
        print("READY %s" % path, flush=True)
        try:
            server.serve_forever()
        except _StopSignal:
            pass
        if server.fatal:
            status = 1
    except Exception as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        status = 2
    finally:
        if server is not None:
            server.server_close()
        _unlink_owned_socket(path, identity)
        try:
            bridge.close()
        except Exception as exc:
            print("ERROR: cleanup: %s" % exc, file=sys.stderr)
            status = 1
        if clipboard is not None:
            try:
                clipboard.close()
            except Exception as exc:
                print("ERROR: cleanup: %s" % exc, file=sys.stderr)
                status = 1
    return status


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        return _main(argv)
    except _StopSignal:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
