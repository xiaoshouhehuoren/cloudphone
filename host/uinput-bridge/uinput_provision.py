#!/usr/bin/env python3
"""Provision per-instance container resources for a host uinput bridge.

This tool only wires already-created host uinput devices into one wxN
container and installs the matching Android input configuration.  It does not
start, stop, or restart the host bridge, inputd, console3, or any systemd
unit.  A small host-side manifest records what it owns so ``down`` can remove
only resources created by this tool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

try:
    from . import uinput_bridge as ub
except ImportError:  # Loaded directly from cloudphone/host/uinput-bridge.
    import uinput_bridge as ub


DEFAULT_SYS_INPUT = "/sys/class/input"
DEFAULT_STATE_DIR = "/var/lib/g98/uinput-provision"
HELPER_PACKAGE = "com.g98.texthelper"
HELPER_TEMP_APK = "/data/local/tmp/g98-uinput-texthelper.apk"
HELPER_AUTH_MIN_VERSION = 3
HELPER_APP_DIR = "/data/user/0/%s" % HELPER_PACKAGE
HELPER_TOKEN_FILE = "uinput_auth.token"
HELPER_TOKEN_DIR = HELPER_APP_DIR + "/files"
HELPER_TOKEN_CONTAINER_PATH = HELPER_TOKEN_DIR + "/" + HELPER_TOKEN_FILE
HELPER_TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
DEVICES_DIR = "/data/system/devices"
IDC_DIR = "/data/system/devices/idc"
KEYLAYOUT_DIR = "/data/system/devices/keylayout"
CONTAINER_RE = re.compile(r"^wx[1-9][0-9]?$")
READY_FILE_RE = re.compile(r"^/[A-Za-z0-9._/@+-]+$")
READY_MARKER_KIND = "g98-uinput-provision"


class ProvisionError(RuntimeError):
    """A provisioning precondition, command, or cleanup step failed."""


def _instance(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("instance must be 1..99") from exc
    if not 1 <= number <= 99:
        raise argparse.ArgumentTypeError("instance must be 1..99")
    return number


def _container_for(instance: int) -> str:
    name = "wx%d" % instance
    if not CONTAINER_RE.match(name):
        raise ValueError("invalid container instance: %r" % (instance,))
    return name


def _ready_file(value: Any) -> str:
    if value in (None, ""):
        return ""
    text = str(value)
    if not READY_FILE_RE.fullmatch(text) or ".." in Path(text).parts:
        raise ValueError(
            "ready file must be an absolute path without whitespace or '..'")
    return text


def container_paths(instance: int, suffix: str = ub.DEFAULT_DEVICE_SUFFIX) -> Dict[str, str]:
    """Return the owned container paths for one instance.

    Node names include the instance so two containers' diagnostic listings
    cannot be confused.  IDC/keylayout names follow Android's VID/PID lookup.
    """
    _container_for(instance)
    ub.device_names(instance, suffix)
    return {
        "touch_node": "/dev/input/event-g98-wx%d-touch" % instance,
        "keyboard_node": "/dev/input/event-g98-wx%d-keyboard" % instance,
        "idc": "%s/Vendor_%04x_Product_%04x.idc" % (
            IDC_DIR, ub.VENDOR_ID, ub.TOUCH_PRODUCT_ID),
        "keylayout": "%s/Vendor_%04x_Product_%04x.kl" % (
            KEYLAYOUT_DIR, ub.VENDOR_ID, ub.KEYBOARD_PRODUCT_ID),
    }


def find_host_event(sys_input: str, name: str) -> Optional[Tuple[int, int]]:
    """Return (major, minor) for the single sysfs event with this exact name."""
    matches = []
    for entry in sorted(Path(sys_input).glob("event*")):
        try:
            actual = (entry / "device" / "name").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if actual == name:
            matches.append(entry)
    if not matches:
        return None
    if len(matches) != 1:
        raise ProvisionError("multiple host input devices named %r" % name)
    try:
        major_text, minor_text = (matches[0] / "dev").read_text(
            encoding="utf-8").strip().split(":", 1)
        major, minor = int(major_text), int(minor_text)
    except (OSError, ValueError) as exc:
        raise ProvisionError("invalid sysfs dev entry for %r" % name) from exc
    if major < 0 or minor < 0:
        raise ProvisionError("negative sysfs dev number for %r" % name)
    return major, minor


class CommandRunner:
    """Tiny injectable subprocess boundary used by unit tests."""

    def run(self, argv: Sequence[str], *, input: Optional[str] = None,
            check: bool = True, timeout: float = 30.0) -> subprocess.CompletedProcess:
        try:
            completed = subprocess.run(
                list(argv), input=input, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProvisionError("cannot run %s: %s" % (argv[0], exc)) from exc
        if check and completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise ProvisionError(
                "command failed (rc=%d): %s%s" % (
                    completed.returncode, " ".join(argv[:4]),
                    ": " + detail if detail else ""))
        return completed


class Provisioner:
    """Provision one wxN container; all writes are recorded in a manifest."""

    def __init__(self, instance: int, *, runner: Optional[Any] = None,
                 sys_input: str = DEFAULT_SYS_INPUT,
                 state_dir: str = DEFAULT_STATE_DIR,
                 device_suffix: str = ub.DEFAULT_DEVICE_SUFFIX,
                 ready_file: str = "",
                 sleeper: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.instance = _instance(instance)
        self.container = _container_for(self.instance)
        self.device_suffix = ub.validate_device_suffix(device_suffix)
        self.runner = runner or CommandRunner()
        self.sys_input = sys_input
        self.state_dir = state_dir
        self.ready_file = _ready_file(ready_file)
        self.sleeper = sleeper
        self.clock = clock
        self.paths = container_paths(self.instance, self.device_suffix)

    @property
    def state_path(self) -> Path:
        return Path(self.state_dir) / ("wx%d.json" % self.instance)

    @property
    def token_path(self) -> Path:
        return Path(self.state_dir) / ("wx%d.token" % self.instance)

    def _load_state(self) -> Optional[Dict[str, Any]]:
        path = self.state_path
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ProvisionError("cannot read manifest %s: %s" % (path, exc)) from exc
        try:
            state = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProvisionError("invalid manifest %s: %s" % (path, exc)) from exc
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ProvisionError("unsupported manifest %s" % path)
        if state.get("instance") != self.instance or state.get("container") != self.container:
            raise ProvisionError("manifest %s belongs to another instance" % path)
        return state

    def _write_state(self, state: Dict[str, Any]) -> None:
        directory = Path(self.state_dir)
        try:
            directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=".%s." % self.state_path.name, dir=str(directory))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temp_name, 0o600)
                os.replace(temp_name, str(self.state_path))
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise ProvisionError("cannot write manifest %s: %s" % (self.state_path, exc)) from exc

    def _exec(self, *args: str, input: Optional[str] = None,
              check: bool = True, timeout: float = 30.0) -> subprocess.CompletedProcess:
        argv = ["docker", "exec"]
        if input is not None:
            argv.append("-i")
        argv.extend([self.container, *args])
        return self.runner.run(argv, input=input, check=check, timeout=timeout)

    def _container_id(self) -> str:
        completed = self.runner.run(
            ["docker", "inspect", "-f", "{{.Id}}", self.container], check=False)
        cid = completed.stdout.strip()
        if completed.returncode != 0 or not re.fullmatch(r"[0-9a-f]{64}", cid):
            raise ProvisionError("cannot inspect container %s" % self.container)
        return cid

    def _exists(self, path: str) -> bool:
        return self._exec("test", "-e", path, check=False).returncode == 0

    def _helper_installed(self) -> bool:
        completed = self._exec("pm", "path", HELPER_PACKAGE, check=False)
        return completed.returncode == 0 and "package:" in completed.stdout

    def _helper_info(self) -> Tuple[int, int]:
        completed = self._exec("dumpsys", "package", HELPER_PACKAGE, check=False)
        if completed.returncode != 0:
            raise ProvisionError("cannot inspect text-helper package metadata")
        version = re.search(r"\bversionCode=(\d+)", completed.stdout or "")
        uid = re.search(r"\buserId=(\d+)", completed.stdout or "")
        if version is None or uid is None:
            raise ProvisionError(
                "cannot read text-helper versionCode/userId from dumpsys")
        return int(version.group(1)), int(uid.group(1))

    def _wait_events(self, wait: float, poll: float) -> Dict[str, Tuple[int, int]]:
        touch_name, keyboard_name = ub.device_names(
            self.instance, self.device_suffix)
        deadline = self.clock() + max(0.0, wait)
        while True:
            touch = find_host_event(self.sys_input, touch_name)
            keyboard = find_host_event(self.sys_input, keyboard_name)
            if touch is not None and keyboard is not None:
                return {"touch": touch, "keyboard": keyboard}
            if self.clock() >= deadline:
                missing = [name for name, found in (
                    (touch_name, touch), (keyboard_name, keyboard)) if found is None]
                raise ProvisionError(
                    "timed out waiting for host uinput devices: %s" % ", ".join(missing))
            self.sleeper(poll)

    def _write_container_file(self, path: str, text: str) -> None:
        script = (
            'set -eu\n'
            'umask 022\n'
            'cat > "$1.g98-tmp"\n'
            'chmod 0644 "$1.g98-tmp"\n'
            'mv -f "$1.g98-tmp" "$1"\n'
        )
        self._exec("sh", "-c", script, "sh", path, input=text)

    def _write_helper_token(self, token: str, uid: int) -> None:
        script = (
            'set -eu\n'
            'umask 077\n'
            'app="%s"\n'
            'files="%s"\n'
            'uid="$1"\n'
            'mkdir -p "$files"\n'
            'chown "$uid:$uid" "$app" "$files"\n'
            'chmod 0700 "$app" "$files"\n'
            'tmp="$files/%s.g98-tmp"\n'
            'cat > "$tmp"\n'
            'chown "$uid:$uid" "$tmp"\n'
            'chmod 0600 "$tmp"\n'
            'mv -f "$tmp" "$files/%s"\n'
        ) % (HELPER_APP_DIR, HELPER_TOKEN_DIR, HELPER_TOKEN_FILE,
             HELPER_TOKEN_FILE)
        self._exec("sh", "-c", script, "sh", str(uid), input=token + "\n")

    def _write_host_token(self, token: str) -> None:
        path = self.token_path
        try:
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=".%s." % path.name, dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="ascii") as handle:
                    handle.write(token + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temp_name, 0o600)
                os.replace(temp_name, str(path))
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise ProvisionError(
                "cannot write host helper token %s: %s" % (path, exc)) from exc

    def _remove_host_token(self, state: Dict[str, Any]) -> None:
        if not state.get("helper", {}).get("auth_token_managed"):
            return
        try:
            self.token_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ProvisionError(
                "cannot remove host helper token %s: %s" % (
                    self.token_path, exc)) from exc

    def _ensure_helper_token(self, state: Dict[str, Any]) -> None:
        if not self._helper_installed():
            return
        version, uid = self._helper_info()
        if version < HELPER_AUTH_MIN_VERSION:
            raise ProvisionError(
                "text-helper version %d does not support token authentication; "
                "uninstall it and retry with the current APK" % version)
        helper = state["helper"]
        if self.token_path.exists() and not helper.get("auth_token_managed"):
            raise ProvisionError(
                "refusing to overwrite unmanaged host helper token: %s" % (
                    self.token_path,))
        token = secrets.token_hex(32)
        if not HELPER_TOKEN_RE.fullmatch(token):
            raise ProvisionError("generated helper token has an invalid format")
        helper["auth_token_managed"] = True
        helper["auth_token_sha256"] = hashlib.sha256(
            token.encode("ascii")).hexdigest()
        helper["auth_token_container_path"] = HELPER_TOKEN_CONTAINER_PATH
        # Persist ownership before writing either copy, so a partial write can
        # always be rolled back by _cleanup using the in-memory/on-disk state.
        self._write_state(state)
        self._write_host_token(token)
        self._write_helper_token(token, uid)

    def _ensure_helper(self, state: Dict[str, Any], helper_apk: str) -> None:
        if self._helper_installed():
            # An already-present helper is never upgraded or uninstalled by us.
            version, _ = self._helper_info()
            if version < HELPER_AUTH_MIN_VERSION:
                raise ProvisionError(
                    "existing text-helper version %d does not support token "
                    "authentication; uninstall it and retry with the current APK"
                    % version)
            return
        apk = Path(helper_apk)
        if not apk.is_file():
            raise ProvisionError("helper APK not found: %s" % helper_apk)
        self.runner.run(
            ["docker", "cp", str(apk), "%s:%s" % (self.container, HELPER_TEMP_APK)],
            timeout=60.0)
        try:
            self._exec("pm", "install", "-r", HELPER_TEMP_APK, timeout=120.0)
        finally:
            self._exec("rm", "-f", HELPER_TEMP_APK, check=False)
        if not self._helper_installed():
            raise ProvisionError("helper package is not installed after pm install")
        state["helper"]["installed_by_us"] = True
        state["helper"]["preexisting"] = False
        self._write_state(state)
        version, _ = self._helper_info()
        if version < HELPER_AUTH_MIN_VERSION:
            raise ProvisionError(
                "installed text-helper version %d does not support token "
                "authentication" % version)

    def _cleanup(self, state: Dict[str, Any]) -> None:
        errors = []
        try:
            self._remove_ready_file()
        except ProvisionError as exc:
            errors.append(str(exc))
        paths = []
        paths.extend(state.get("nodes", {}).values())
        for path in state.get("configs", {}).values():
            paths.extend([path, path + ".g98-tmp"])
        for path in paths:
            completed = self._exec("rm", "-f", path, check=False)
            if completed.returncode != 0:
                errors.append("rm %s rc=%d" % (path, completed.returncode))

        helper = state.get("helper", {})
        if helper.get("auth_token_managed"):
            completed = self._exec("rm", "-f", HELPER_TOKEN_CONTAINER_PATH,
                                   check=False)
            if completed.returncode != 0:
                errors.append("rm helper token rc=%d" % completed.returncode)
        if helper.get("installed_by_us") and self._helper_installed():
            completed = self._exec("pm", "uninstall", HELPER_PACKAGE,
                                   check=False, timeout=60.0)
            if completed.returncode != 0:
                errors.append("pm uninstall rc=%d" % completed.returncode)

        try:
            self._remove_host_token(state)
        except ProvisionError as exc:
            errors.append(str(exc))

        for directory in reversed(state.get("created_dirs", [])):
            self._exec("rmdir", directory, check=False)

        if errors:
            raise ProvisionError("cleanup incomplete: " + "; ".join(errors))
        self._remove_state()

    def _remove_state(self) -> None:
        try:
            self.state_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ProvisionError("cannot remove manifest %s: %s" % (self.state_path, exc)) from exc

    def _remove_ready_file(self) -> None:
        if not self.ready_file:
            return
        path = Path(self.ready_file)
        if not path.exists() and not path.is_symlink():
            return
        if path.is_symlink() or not path.is_file():
            raise ProvisionError(
                "refusing to remove unmanaged ready file: %s" % path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ProvisionError(
                "refusing to remove unreadable ready file %s: %s" % (path, exc)) from exc
        if (not isinstance(data, dict)
                or data.get("managed_by") != READY_MARKER_KIND
                or data.get("instance") != self.instance):
            raise ProvisionError(
                "refusing to remove ready file not owned by this instance: %s" % path)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ProvisionError("cannot remove ready file %s: %s" % (path, exc)) from exc

    def _write_ready_file(self, state: Dict[str, Any]) -> None:
        if not self.ready_file:
            return
        path = Path(self.ready_file)
        if path.exists() or path.is_symlink():
            raise ProvisionError("ready file appeared unexpectedly: %s" % path)
        marker = {
            "version": 1,
            "managed_by": READY_MARKER_KIND,
            "instance": self.instance,
            "container": self.container,
            "container_id": state.get("container_id"),
            "device_suffix": self.device_suffix,
        }
        try:
            path.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=".%s." % path.name, dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(marker, handle, ensure_ascii=False, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temp_name, 0o600)
                os.replace(temp_name, str(path))
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise ProvisionError("cannot write ready file %s: %s" % (path, exc)) from exc

    def up(self, helper_apk: str = "", wait: float = 20.0,
           poll: float = 0.25) -> Dict[str, Any]:
        if wait < 0 or poll <= 0:
            raise ProvisionError("wait must be >= 0 and poll must be > 0")
        cid = self._container_id()
        booted = self._exec("getprop", "sys.boot_completed", check=False)
        if booted.returncode != 0 or booted.stdout.strip() != "1":
            raise ProvisionError("container %s is not booted" % self.container)

        state = self._load_state()
        if state is not None:
            if state.get("container_id") != cid:
                raise ProvisionError(
                    "manifest belongs to a different container ID; refusing to reuse it")
            if state.get("device_suffix") != self.device_suffix:
                raise ProvisionError(
                    "manifest uses device suffix %r; run down before changing it"
                    % state.get("device_suffix"))
            if state.get("nodes") != {
                    "touch": self.paths["touch_node"],
                    "keyboard": self.paths["keyboard_node"]}:
                raise ProvisionError("manifest node paths do not match this version")
            self._remove_ready_file()
        else:
            self._remove_ready_file()
            for key in ("touch_node", "keyboard_node", "idc", "keylayout"):
                if self._exists(self.paths[key]):
                    raise ProvisionError(
                        "refusing to overwrite unmanaged container path: %s" % self.paths[key])
            installed = self._helper_installed()
            # ``install -d`` creates missing parents too, so record the whole
            # chain that did not exist before this tool touched the container.
            created_dirs = [
                d for d in (DEVICES_DIR, IDC_DIR, KEYLAYOUT_DIR)
                if not self._exists(d)
            ]
            state = {
                "version": 1,
                "instance": self.instance,
                "container": self.container,
                "container_id": cid,
                "device_suffix": self.device_suffix,
                "nodes": {
                    "touch": self.paths["touch_node"],
                    "keyboard": self.paths["keyboard_node"],
                },
                "configs": {
                    "idc": self.paths["idc"],
                    "keylayout": self.paths["keylayout"],
                },
                "created_dirs": created_dirs,
                "helper": {
                    "package": HELPER_PACKAGE,
                    "installed_by_us": False,
                    "preexisting": installed,
                },
            }
            # From here on these verified-absent targets are owned by the manifest.
            self._write_state(state)

        try:
            self._exec("install", "-d", "-m", "0755", IDC_DIR, KEYLAYOUT_DIR)
            events = self._wait_events(wait, poll)
            self._write_container_file(self.paths["idc"], ub.idc_text())
            self._write_container_file(self.paths["keylayout"], ub.key_layout_text())
            for kind in ("touch", "keyboard"):
                node = self.paths[kind + "_node"]
                major, minor = events[kind]
                self._exec("rm", "-f", node)
                self._exec("mknod", "-m", "0666", node, "c", str(major), str(minor))
            if helper_apk:
                self._ensure_helper(state, helper_apk)
            elif state["helper"]["installed_by_us"] and not self._helper_installed():
                raise ProvisionError(
                    "previously managed helper is missing; pass --helper-apk to restore it")
            self._ensure_helper_token(state)
            self._write_state(state)
            self._write_ready_file(state)
            return state
        except BaseException as exc:
            try:
                self._cleanup(state)
            except Exception as cleanup_exc:
                raise ProvisionError(
                    "provisioning failed (%s); rollback also failed (%s); manifest kept at %s"
                    % (exc, cleanup_exc, self.state_path)) from cleanup_exc
            raise

    def down(self) -> Dict[str, Any]:
        state = self._load_state()
        if state is None:
            self._remove_ready_file()
            return {"removed": False, "container": self.container}
        try:
            cid = self._container_id()
        except ProvisionError:
            # The owning container is already gone. Its namespaced paths died
            # with it, so only the stale manifest remains; never touch a
            # different container that might have reused this wxN name.
            self._remove_ready_file()
            self._remove_host_token(state)
            self._remove_state()
            return {"removed": True, "stale_manifest": True,
                    "container": self.container, "reason": "container unavailable"}
        if state.get("container_id") != cid:
            # The name now belongs to a different container. Do not run any
            # cleanup inside it; discard only our stale ownership record.
            self._remove_ready_file()
            self._remove_host_token(state)
            self._remove_state()
            return {"removed": True, "stale_manifest": True,
                    "container": self.container, "reason": "container ID changed"}
        self._cleanup(state)
        return {"removed": True, "container": self.container}

    def status(self) -> Dict[str, Any]:
        state = self._load_state()
        cid = self._container_id()
        touch_name, keyboard_name = ub.device_names(
            self.instance, self.device_suffix)
        events = {
            "touch": find_host_event(self.sys_input, touch_name),
            "keyboard": find_host_event(self.sys_input, keyboard_name),
        }
        return {
            "instance": self.instance,
            "container": self.container,
            "container_id": cid,
            "manifest": state is not None,
            "host_events": {key: list(value) if value is not None else None
                            for key, value in events.items()},
            "container_paths": {key: self._exists(value)
                                for key, value in self.paths.items()},
            "helper_installed": self._helper_installed(),
            "ready_file": self.ready_file or None,
            "ready_marker": bool(
                self.ready_file and Path(self.ready_file).is_file()),
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "down", "status"))
    parser.add_argument("instance", type=_instance, help="wx instance, 1..99")
    parser.add_argument("--device-suffix", default=ub.DEFAULT_DEVICE_SUFFIX,
                        help="must match the host bridge suffix (default -poc; use --device-suffix=-poc for values starting with '-')")
    parser.add_argument("--helper-apk", default="",
                        help="install this helper APK only if com.g98.texthelper is absent")
    parser.add_argument("--wait", type=float, default=20.0,
                        help="seconds to wait for host uinput devices during up")
    parser.add_argument("--poll", type=float, default=0.25)
    parser.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    parser.add_argument("--sys-input", default=DEFAULT_SYS_INPUT)
    parser.add_argument("--ready-file", default="",
                        help="after helper provisioning write this owned marker so wx-touchd can bind its socket")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        provisioner = Provisioner(
            args.instance, sys_input=args.sys_input, state_dir=args.state_dir,
            device_suffix=args.device_suffix, ready_file=args.ready_file)
        if args.action == "up":
            state = provisioner.up(args.helper_apk, wait=args.wait, poll=args.poll)
            helper = state["helper"]
            helper_state = ("managed" if helper["installed_by_us"] else
                            "preexisting" if helper["preexisting"] else "absent")
            print("provisioned %s: nodes=2 configs=2 helper=%s" % (
                provisioner.container, helper_state))
            if provisioner.ready_file:
                print("ready file: %s" % provisioner.ready_file)
        elif args.action == "down":
            result = provisioner.down()
            print("%s %s" % ("removed" if result["removed"] else "nothing to remove",
                             provisioner.container))
        else:
            print(json.dumps(provisioner.status(), ensure_ascii=False, sort_keys=True))
    except (ProvisionError, ValueError) as exc:
        print("uinput-provision: error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
