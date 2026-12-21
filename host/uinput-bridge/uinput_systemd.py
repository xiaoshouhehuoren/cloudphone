#!/usr/bin/env python3
"""Render or manage a per-instance systemd drop-in for the uinput backend.

This tool only manages the G98-owned drop-in file for one ``g98-wx-touchd@N``
instance.  It never edits the template unit, never restarts a service and
never touches the production wx instances by itself.  Activation remains an
explicit operator action after reviewing the rendered drop-in.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, Optional, Sequence

import uinput_bridge as ub


DEFAULT_SYSTEMD_DIR = "/etc/systemd/system"
DEFAULT_INSTALL_DIR = "/srv/redroid"
DEFAULT_STATE_DIR = "/var/lib/g98/uinput-provision"
DEFAULT_PYTHON = "/usr/bin/python3"
DEFAULT_CLIENT_DEX_NAME = "g98-textclient.dex"
DEFAULT_UNIT_TEMPLATE = "g98-wx-touchd@%i.service"
DEFAULT_CONTAINER_UNIT_TEMPLATE = "g98-wx@%i.service"
DROPIN_NAME = "10-g98-uinput.conf"
MANAGED_SUFFIX = ".g98-managed"
_PATH_RE = re.compile(r"^/[A-Za-z0-9._/+@-]+$")
_UNIT_TEMPLATE_RE = re.compile(r"^[A-Za-z0-9_.-]+@%i\.service$")


class SystemdConfigError(RuntimeError):
    """The per-instance drop-in could not be rendered or safely managed."""


def _instance(value: object) -> int:
    try:
        number = int(str(value))
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("instance must be an integer 1..99") from exc
    if not 1 <= number <= 99:
        raise argparse.ArgumentTypeError("instance must be 1..99")
    return number


def _abs_path(value: str, label: str) -> str:
    if not isinstance(value, str) or not _PATH_RE.fullmatch(value):
        raise SystemdConfigError("%s must be an absolute path without spaces or %%" % label)
    return value


def _unit_template(value: str) -> str:
    if not isinstance(value, str) or not _UNIT_TEMPLATE_RE.fullmatch(value):
        raise SystemdConfigError(
            "unit template must look like name@%%i.service: %r" % (value,))
    return value


def _unit_name(instance: int, unit_template: str = DEFAULT_UNIT_TEMPLATE) -> str:
    return _unit_template(unit_template).replace("%i", str(instance))


def _tcp_port(instance: int, value: Optional[int]) -> int:
    port = 18100 + instance if value is None else value
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise SystemdConfigError("tcp port must be an integer 1..65535")
    return port


def _sidecar_path(conf: Path) -> Path:
    return conf.with_name(conf.name + MANAGED_SUFFIX)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def render_dropin(
    instance: int,
    *,
    install_dir: str = DEFAULT_INSTALL_DIR,
    helper_apk: Optional[str] = None,
    state_dir: str = DEFAULT_STATE_DIR,
    python: str = DEFAULT_PYTHON,
    touchd: Optional[str] = None,
    bridge: Optional[str] = None,
    provision: Optional[str] = None,
    client_dex: Optional[str] = None,
    device_suffix: str = "",
    wait: float = 30.0,
    unit_template: str = DEFAULT_UNIT_TEMPLATE,
    container_unit_template: str = DEFAULT_CONTAINER_UNIT_TEMPLATE,
    socket: Optional[str] = None,
    tcp_port: Optional[int] = None,
    ready_file: Optional[str] = None,
    clipboard_helper: bool = True,
) -> str:
    """Return the drop-in text without writing or touching systemd."""
    instance = _instance(instance)
    install_dir = _abs_path(install_dir.rstrip("/") or "/", "install dir")
    python = _abs_path(python, "python")
    if clipboard_helper:
        helper_apk = _abs_path(helper_apk or install_dir + "/g98-texthelper.apk", "helper APK")
        client_dex = _abs_path(
            client_dex or install_dir + "/" + DEFAULT_CLIENT_DEX_NAME,
            "helper client dex")
    state_dir = _abs_path(state_dir.rstrip("/") or "/", "state dir")
    touchd = _abs_path(touchd or install_dir + "/wx-touchd.py", "touchd path")
    bridge = _abs_path(bridge or install_dir + "/uinput_bridge.py", "bridge path")
    provision = _abs_path(provision or install_dir + "/uinput_provision.py", "provision path")
    try:
        ub.validate_device_suffix(device_suffix)
    except ValueError as exc:
        raise SystemdConfigError(str(exc)) from exc
    if not math.isfinite(wait) or wait < 0 or wait > 300:
        raise SystemdConfigError("wait must be within 0..300 seconds")
    unit_name = _unit_name(instance, unit_template)
    container_unit = _unit_name(instance, container_unit_template)
    port = _tcp_port(instance, tcp_port)
    socket_arg = ""
    if socket is not None:
        socket_arg = " --socket %s" % _abs_path(socket, "socket path")
    if ready_file is None:
        ready_file = ((socket + ".ready") if socket is not None
                      else "/run/g98/wx-touch-%d.ready" % instance)
    ready_file = _abs_path(ready_file, "ready file")
    suffix_arg = "--device-suffix=%s" % device_suffix
    uinput_suffix_arg = "--uinput-device-suffix=%s" % device_suffix
    tcp = "127.0.0.1:%d" % port
    if clipboard_helper:
        token_file = _abs_path(
            str(Path(state_dir) / ("wx%d.token" % instance)), "helper token file")
        exec_start = (
            "ExecStart=%s %s %%i --tcp %s%s --uinput-script %s --backend uinput "
            "--clipboard-helper --clipboard-token-file %s %s --ready-file %s"
            % (python, touchd, tcp, socket_arg, bridge, token_file,
               uinput_suffix_arg, ready_file)
        )
        exec_start_post = (
            "ExecStartPost=%s %s up %%i %s --helper-apk %s --client-dex %s "
            "--state-dir %s --wait %s --ready-file %s"
            % (python, provision, suffix_arg, helper_apk, client_dex,
               state_dir, ("%g" % wait), ready_file)
        )
    else:
        exec_start = (
            "ExecStart=%s %s %%i --tcp %s%s --uinput-script %s --backend uinput "
            "%s --ready-file %s"
            % (python, touchd, tcp, socket_arg, bridge,
               uinput_suffix_arg, ready_file)
        )
        exec_start_post = (
            "ExecStartPost=%s %s up %%i %s --state-dir %s --wait %s --ready-file %s"
            % (python, provision, suffix_arg, state_dir, ("%g" % wait), ready_file)
        )
    lines = [
        "# Managed by G98 uinput_systemd.py for %s. Do not edit by hand." % unit_name,
        "[Unit]",
        "# Stop before the container unit is removed (clean up while wxN still",
        "# exists), and start only after its container unit has finished booting.",
        "After=%s" % container_unit,
        "PartOf=%s" % container_unit,
        "",
        "[Service]",
        "ExecStart=",
        exec_start,
        exec_start_post,
        "ExecStopPost=%s %s down %%i %s --state-dir %s --ready-file %s" % (
            python, provision, suffix_arg, state_dir, ready_file),
        "TimeoutStartSec=180",
        "TimeoutStopSec=120",
        "",
    ]
    return "\n".join(lines)


def _require_file(path: str, label: str) -> None:
    if not Path(path).is_file():
        raise SystemdConfigError("%s not found: %s" % (label, path))


def _require_inputs(
    *, touchd: str, bridge: str, provision: str,
    helper_apk: Optional[str] = None,
    client_dex: Optional[str] = None,
) -> None:
    _require_file(touchd, "wx-touchd.py")
    _require_file(bridge, "uinput_bridge.py")
    _require_file(provision, "uinput_provision.py")
    if helper_apk is not None:
        _require_file(helper_apk, "helper APK")
    if client_dex is not None:
        _require_file(client_dex, "helper client dex")


def _paths(
    systemd_dir: str, instance: int,
    unit_template: str = DEFAULT_UNIT_TEMPLATE,
) -> tuple:
    root = Path(_abs_path(systemd_dir.rstrip("/") or "/", "systemd dir"))
    directory = root / (_unit_name(instance, unit_template) + ".d")
    conf = directory / DROPIN_NAME
    return directory, conf, _sidecar_path(conf)


def _read_sidecar(sidecar: Path) -> Dict[str, object]:
    try:
        value = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemdConfigError("managed marker is unreadable: %s" % sidecar) from exc
    if not isinstance(value, dict) or not isinstance(value.get("sha256"), str):
        raise SystemdConfigError("managed marker is malformed: %s" % sidecar)
    return value


def _write_atomic(path: Path, data: bytes) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".g98-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o644)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _reload_systemd() -> None:
    try:
        subprocess.run(["systemctl", "daemon-reload"], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemdConfigError("systemctl daemon-reload failed: %s" % exc) from exc


def install_dropin(
    instance: int,
    *,
    systemd_dir: str = DEFAULT_SYSTEMD_DIR,
    install_dir: str = DEFAULT_INSTALL_DIR,
    helper_apk: Optional[str] = None,
    client_dex: Optional[str] = None,
    state_dir: str = DEFAULT_STATE_DIR,
    python: str = DEFAULT_PYTHON,
    device_suffix: str = "",
    wait: float = 30.0,
    replace: bool = False,
    reload: bool = True,
    unit_template: str = DEFAULT_UNIT_TEMPLATE,
    container_unit_template: str = DEFAULT_CONTAINER_UNIT_TEMPLATE,
    socket: Optional[str] = None,
    tcp_port: Optional[int] = None,
    ready_file: Optional[str] = None,
    clipboard_helper: bool = True,
) -> Dict[str, object]:
    """Install one managed drop-in, refusing unmanaged or modified files."""
    install_dir = _abs_path(install_dir.rstrip("/") or "/", "install dir")
    paths = dict(
        touchd=_abs_path(install_dir + "/wx-touchd.py", "touchd path"),
        bridge=_abs_path(install_dir + "/uinput_bridge.py", "bridge path"),
        provision=_abs_path(install_dir + "/uinput_provision.py", "provision path"),
    )
    if clipboard_helper:
        paths["helper_apk"] = _abs_path(
            helper_apk or install_dir + "/g98-texthelper.apk", "helper APK")
        paths["client_dex"] = _abs_path(
            client_dex or install_dir + "/" + DEFAULT_CLIENT_DEX_NAME,
            "helper client dex")
    _require_inputs(**paths)
    content = render_dropin(
        instance, install_dir=install_dir, helper_apk=paths.get("helper_apk"),
        client_dex=paths.get("client_dex"),
        state_dir=state_dir, python=python, touchd=paths["touchd"],
        bridge=paths["bridge"], provision=paths["provision"],
        device_suffix=device_suffix, wait=wait,
        unit_template=unit_template, container_unit_template=container_unit_template,
        socket=socket, tcp_port=tcp_port,
        ready_file=ready_file, clipboard_helper=clipboard_helper).encode("utf-8")
    digest = _digest(content)
    directory, conf, sidecar = _paths(
        systemd_dir, _instance(instance), unit_template)
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise SystemdConfigError("drop-in path is not a real directory: %s" % directory)
    if conf.is_symlink() or sidecar.is_symlink():
        raise SystemdConfigError("refusing to manage symlinked drop-in files")
    if sidecar.exists() and not conf.is_file():
        raise SystemdConfigError("managed marker exists without drop-in: %s" % sidecar)
    previous = None
    if conf.exists() or conf.is_symlink():
        if not conf.is_file() or not sidecar.is_file():
            raise SystemdConfigError("refusing to overwrite unmanaged drop-in: %s" % conf)
        marker = _read_sidecar(sidecar)
        current = conf.read_bytes()
        if marker.get("sha256") != _digest(current):
            raise SystemdConfigError("managed drop-in was modified; refusing: %s" % conf)
        if current == content:
            return {"changed": False, "installed": True, "path": str(conf)}
        if not replace:
            raise SystemdConfigError(
                "managed drop-in differs; pass --replace to update it: %s" % conf)
        previous = current
    directory.mkdir(parents=True, exist_ok=True)
    _write_atomic(conf, content)
    marker = json.dumps({
        "version": 1, "instance": _instance(instance), "sha256": digest,
    }, sort_keys=True) + "\n"
    try:
        _write_atomic(sidecar, marker.encode("utf-8"))
    except BaseException:
        # A conf without its marker is unmanaged to this tool; do not leave
        # that half-written state behind.
        try:
            if previous is not None:
                _write_atomic(conf, previous)
            else:
                conf.unlink()
        except OSError:
            pass
        raise
    if reload:
        _reload_systemd()
    return {"changed": True, "installed": True, "path": str(conf), "sha256": digest}


def uninstall_dropin(
    instance: int, *, systemd_dir: str = DEFAULT_SYSTEMD_DIR, reload: bool = True,
    unit_template: str = DEFAULT_UNIT_TEMPLATE,
) -> Dict[str, object]:
    """Remove only an unmodified drop-in previously installed by this tool."""
    directory, conf, sidecar = _paths(
        systemd_dir, _instance(instance), unit_template)
    if not conf.exists() and not sidecar.exists():
        return {"removed": False, "path": str(conf)}
    if not conf.is_file() or not sidecar.is_file():
        raise SystemdConfigError(
            "refusing to remove drop-in without a matching managed marker: %s" % conf)
    marker = _read_sidecar(sidecar)
    if marker.get("sha256") != _digest(conf.read_bytes()):
        raise SystemdConfigError(
            "managed drop-in was modified; refusing to remove: %s" % conf)
    conf.unlink()
    sidecar.unlink()
    try:
        directory.rmdir()
    except OSError:
        pass
    if reload:
        _reload_systemd()
    return {"removed": True, "path": str(conf)}


def dropin_status(
    instance: int, *, systemd_dir: str = DEFAULT_SYSTEMD_DIR,
    unit_template: str = DEFAULT_UNIT_TEMPLATE,
) -> Dict[str, object]:
    directory, conf, sidecar = _paths(
        systemd_dir, _instance(instance), unit_template)
    exists = conf.is_file()
    managed = sidecar.is_file()
    matches = False
    if exists and managed:
        try:
            matches = _read_sidecar(sidecar).get("sha256") == _digest(conf.read_bytes())
        except (OSError, SystemdConfigError):
            matches = False
    return {
        "path": str(conf), "installed": exists, "managed": managed,
        "matches_marker": matches, "directory": str(directory),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "install", "uninstall", "status"))
    parser.add_argument("instance", type=_instance, help="systemd instance number 1..99")
    parser.add_argument("--systemd-dir", default=DEFAULT_SYSTEMD_DIR)
    parser.add_argument("--install-dir", default=DEFAULT_INSTALL_DIR)
    parser.add_argument("--helper-apk", default="")
    parser.add_argument("--client-dex", default="")
    parser.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    parser.add_argument("--python", default=DEFAULT_PYTHON)
    parser.add_argument("--device-suffix", default="",
                        help="empty for production device names; pass --device-suffix=-poc for PoC")
    parser.add_argument("--wait", type=float, default=30.0)
    parser.add_argument("--unit-template", default=DEFAULT_UNIT_TEMPLATE,
                        help="unit template containing %%i; default is the production touchd template")
    parser.add_argument("--container-unit-template", default=DEFAULT_CONTAINER_UNIT_TEMPLATE,
                        help="container unit template containing %%i; drop-in orders after it")
    parser.add_argument("--socket", default="",
                        help="optional explicit wx-touchd Unix socket path (for isolated validation)")
    parser.add_argument("--tcp-port", type=int, default=None,
                        help="optional control TCP port; default is 18100 + instance")
    parser.add_argument("--ready-file", default="",
                        help="provisioning marker path; default is the socket path plus .ready")
    parser.add_argument("--replace", action="store_true",
                        help="replace a changed drop-in only if its marker verifies")
    parser.add_argument("--no-reload", action="store_true",
                        help="do not run systemctl daemon-reload")
    parser.add_argument("--no-clipboard-helper", action="store_true",
                        help="disable external clipboard/text helper and helper APK provisioning")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.action == "render":
            print(render_dropin(
                args.instance, install_dir=args.install_dir,
                helper_apk=args.helper_apk or None, state_dir=args.state_dir,
                client_dex=args.client_dex or None,
                python=args.python, device_suffix=args.device_suffix,
                wait=args.wait, unit_template=args.unit_template,
                container_unit_template=args.container_unit_template,
                socket=args.socket or None, tcp_port=args.tcp_port,
                ready_file=args.ready_file or None,
                clipboard_helper=not args.no_clipboard_helper), end="")
        elif args.action == "install":
            result = install_dropin(
                args.instance, systemd_dir=args.systemd_dir,
                install_dir=args.install_dir, helper_apk=args.helper_apk or None,
                client_dex=args.client_dex or None,
                state_dir=args.state_dir, python=args.python,
                device_suffix=args.device_suffix, wait=args.wait,
                replace=args.replace, reload=not args.no_reload,
                unit_template=args.unit_template, socket=args.socket or None,
                container_unit_template=args.container_unit_template,
                tcp_port=args.tcp_port, ready_file=args.ready_file or None,
                clipboard_helper=not args.no_clipboard_helper)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        elif args.action == "uninstall":
            result = uninstall_dropin(
                args.instance, systemd_dir=args.systemd_dir,
                reload=not args.no_reload, unit_template=args.unit_template)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        else:
            print(json.dumps(dropin_status(
                args.instance, systemd_dir=args.systemd_dir,
                unit_template=args.unit_template),
                ensure_ascii=False, sort_keys=True))
    except SystemdConfigError as exc:
        print("uinput_systemd: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
