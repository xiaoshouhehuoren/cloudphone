#!/usr/bin/env python3
"""Loopback client for the opt-in host-side uinput touch service.

The production console3 process normally owns inputd directly.  When
``G98_TOUCH_BACKEND=uinput`` is selected explicitly, it uses this client to
talk to the already-running ``g98-wx-touchd@N.service`` socket instead.

This module never starts, stops or reconfigures a service, and it never opens
``/dev/uinput`` itself.  The default inputd path in console3 does not import
it.  Keeping the socket client here also makes the production adapter
testable without importing the 8k-line console.
"""

import base64
import binascii
import json
import math
import os
import re
import socket


DEFAULT_SOCKET_DIR = "/run/g98"
CLIPBOARD_MAX_BYTES = 32 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
_NAME_RE = re.compile(r"^wx(\d+)$")


class TouchBackendError(RuntimeError):
    """The uinput touch service could not be reached or returned bad JSON."""


def instance_number(name):
    match = _NAME_RE.match(str(name or ""))
    if not match:
        raise ValueError("not a wxN container name: %r" % (name,))
    return int(match.group(1))


def parse_instance_backend_map(raw):
    """Parse ``wxN=backend,...`` per-instance overrides for console3.

    The default remains the global ``G98_TOUCH_BACKEND`` value.  This helper
    only parses the explicit per-instance map; it never changes any service.
    """
    mapping = {}
    for item in str(raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(
                "G98_TOUCH_BACKEND_BY_INSTANCE entries must be wxN=inputd|uinput")
        name, backend = (part.strip() for part in item.split("=", 1))
        if not re.fullmatch(r"wx[1-9][0-9]*", name):
            raise ValueError(
                "G98_TOUCH_BACKEND_BY_INSTANCE has invalid instance: %r" % name)
        backend = backend.lower()
        if backend not in ("inputd", "uinput"):
            raise ValueError(
                "G98_TOUCH_BACKEND_BY_INSTANCE backend must be inputd or uinput")
        if name in mapping:
            raise ValueError(
                "G98_TOUCH_BACKEND_BY_INSTANCE repeats %s" % name)
        mapping[name] = backend
    return mapping


def touch_point(width, height, rotation, fx, fy, backend="inputd"):
    """Convert normalized logical-screen coordinates to backend touch coordinates.

    ``fx``/``fy`` are fractions of the *current rotated logical display*, as
    produced by the console video overlay.  uinput writes directly into the
    physical panel, so its raw coordinates need the inverse display rotation;
    this is required because the generated IDC sets ``orientationAware = 1``.
    inputd and shell ``input`` expect logical-display coordinates instead.
    """
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError("screen size must be positive")
    try:
        fx = float(fx)
        fy = float(fy)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid normalized coordinates")
    if not (math.isfinite(fx) and math.isfinite(fy)):
        raise ValueError("normalized coordinates must be finite")
    fx = max(0.0, min(1.0, fx))
    fy = max(0.0, min(1.0, fy))
    try:
        deg = int(rotation) % 360
    except (TypeError, ValueError, OverflowError):
        raise ValueError("rotation must be 0, 90, 180 or 270")
    if deg not in (0, 90, 180, 270):
        raise ValueError("rotation must be 0, 90, 180 or 270")
    if backend == "uinput":
        if deg == 0:
            raw_x, raw_y = fx * w, fy * h
        elif deg == 90:
            raw_x, raw_y = (1.0 - fy) * w, fx * h
        elif deg == 180:
            raw_x, raw_y = (1.0 - fx) * w, (1.0 - fy) * h
        else:
            raw_x, raw_y = fy * w, (1.0 - fx) * h
        return max(0, min(w - 1, int(round(raw_x)))), max(0, min(h - 1, int(round(raw_y))))
    if backend not in ("inputd", "logical", "shell"):
        raise ValueError("unknown touch backend: %r" % (backend,))
    lw, lh = (h, w) if deg in (90, 270) else (w, h)
    x = int(round(fx * lw))
    y = int(round(fy * lh))
    return max(0, min(lw - 1, x)), max(0, min(lh - 1, y))


class UinputTouchClient:
    def __init__(self, socket_dir=DEFAULT_SOCKET_DIR,
                 connect_timeout=2.0, response_timeout=35.0):
        self.socket_dir = socket_dir
        self.connect_timeout = float(connect_timeout)
        self.response_timeout = float(response_timeout)

    def socket_path(self, name):
        return os.path.join(self.socket_dir, "wx-touch-%d.sock" % instance_number(name))

    def _connect(self, name, timeout):
        path = self.socket_path(name)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(path)
        except OSError as exc:
            sock.close()
            raise TouchBackendError("uinput touch service unavailable: %s" % exc) from exc
        return sock

    def ready(self, name):
        try:
            sock = self._connect(name, self.connect_timeout)
        except (TouchBackendError, ValueError):
            return False
        sock.close()
        return True

    def _request(self, name, request, timeout=None):
        line = json.dumps(request, ensure_ascii=False, separators=(",", ":"))
        sock = self._connect(name, self.connect_timeout)
        try:
            sock.settimeout(self.response_timeout if timeout is None else timeout)
            sock.sendall((line + "\n").encode("utf-8"))
            chunks = bytearray()
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.extend(chunk)
                if len(chunks) > MAX_RESPONSE_BYTES:
                    raise TouchBackendError("uinput touch response too large")
                if b"\n" in chunk:
                    break
        except TouchBackendError:
            raise
        except OSError as exc:
            raise TouchBackendError("uinput touch request failed: %s" % exc) from exc
        finally:
            sock.close()
        raw = bytes(chunks).split(b"\n", 1)[0].strip()
        if not raw:
            raise TouchBackendError("uinput touch service closed without a response")
        try:
            response = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, UnicodeError) as exc:
            raise TouchBackendError("uinput touch service returned invalid JSON") from exc
        if not isinstance(response, dict):
            raise TouchBackendError("uinput touch service returned a non-object response")
        return response

    def send_line(self, name, line):
        """Send one inputd-compatible raw command and return (ok, error)."""
        line = str(line or "").strip()
        if not line:
            return False, "empty touch command"
        try:
            response = self._request(name, {"a": "raw", "line": line})
        except (TouchBackendError, ValueError) as exc:
            return False, str(exc)
        if response.get("ok") is True:
            return True, ""
        return False, str(response.get("error") or "uinput touch command failed")[:200]

    def paste(self, name, text):
        """Set the clipboard through the helper and paste; never falls back."""
        if not isinstance(text, str) or not text:
            return False, "empty text"
        raw = text.encode("utf-8")
        if len(raw) > CLIPBOARD_MAX_BYTES:
            return False, "text exceeds 32 KiB clipboard limit"
        try:
            payload = base64.b64encode(raw).decode("ascii")
        except (UnicodeEncodeError, binascii.Error) as exc:
            return False, "text is not valid UTF-8: %s" % exc
        try:
            response = self._request(name, {"a": "paste", "data": payload})
        except (TouchBackendError, ValueError) as exc:
            return False, str(exc)
        if response.get("ok") is True:
            return True, ""
        error = str(response.get("error") or "uinput clipboard paste failed")
        code = response.get("code")
        if code:
            error = "%s [%s]" % (error, code)
        return False, error[:200]
