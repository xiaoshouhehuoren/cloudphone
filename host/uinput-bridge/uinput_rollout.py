#!/usr/bin/env python3
"""Preflight and backup helpers for the uinput production rollout.

The preflight action is read-only: it never edits systemd, starts services,
installs packages or changes containers.  The snapshot action copies the
reviewed production files into a new backup directory and never changes the
source files or any service.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import uinput_provision as up
import uinput_systemd as sd


DEFAULT_CONSOLE3 = "/root/console3.py"
DEFAULT_TOUCH_BACKEND = "/root/touch_backend.py"
DEFAULT_WX_TOUCHD = "/srv/redroid/wx-touchd.py"
DEFAULT_DASHBOARD_UNIT_PATH = "/etc/systemd/system/g98-dashboard.service"
DEFAULT_WX_TOUCHD_TEMPLATE_PATH = "/etc/systemd/system/g98-wx-touchd@.service"
DEFAULT_DASHBOARD_UNIT = "g98-dashboard.service"
DEFAULT_DEV_UINPUT = "/dev/uinput"
DEFAULT_SYS_INPUT = "/sys/class/input"
DEFAULT_HELPER_PACKAGE = "com.g98.texthelper"
REQUIRED_INSTALL_FILES = (
    "wx-touchd.py", "uinput_bridge.py", "uinput_provision.py",
    "uinput_systemd.py",
)
DEFAULT_SNAPSHOT_SOURCES = {
    "console3": DEFAULT_CONSOLE3,
    "wx_touchd": DEFAULT_WX_TOUCHD,
    "dashboard_unit": DEFAULT_DASHBOARD_UNIT_PATH,
    "wx_touchd_template": DEFAULT_WX_TOUCHD_TEMPLATE_PATH,
    "touch_backend": DEFAULT_TOUCH_BACKEND,
}
REQUIRED_SNAPSHOT_SOURCES = (
    "console3", "wx_touchd", "dashboard_unit", "wx_touchd_template",
)
_TOUCH_ENV_RE = re.compile(r'(?:^|[\s"])G98_TOUCH_BACKEND(?:_BY_INSTANCE)?=')
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class RolloutError(RuntimeError):
    """A preflight command could not be executed."""


class CommandRunner:
    """Tiny injectable subprocess boundary used by unit tests."""

    def run(self, argv: Sequence[str], *, timeout: float = 15.0) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RolloutError("cannot run %s: %s" % (argv[0], exc)) from exc


def _run(runner: Any, argv: Sequence[str], timeout: float = 15.0):
    try:
        return runner.run(list(argv), timeout=timeout), None
    except RolloutError as exc:
        return None, str(exc)


def _show(runner: Any, unit: str, properties: Sequence[str], timeout: float = 15.0):
    argv = ["systemctl", "show", unit]
    for prop in properties:
        argv.extend(["-p", prop])
    completed, error = _run(runner, argv, timeout)
    if error is not None:
        return None, error
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        return None, "systemctl show %s failed (rc=%d): %s" % (
            unit, completed.returncode, detail or "no output")
    values: Dict[str, str] = {}
    for line in (completed.stdout or "").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values, None


def _has_touch_env(environment: str) -> bool:
    return bool(_TOUCH_ENV_RE.search(environment or ""))


def preflight(
    instance: int,
    *,
    runner: Optional[Any] = None,
    install_dir: str = sd.DEFAULT_INSTALL_DIR,
    helper_apk: str = "",
    state_dir: str = sd.DEFAULT_STATE_DIR,
    console3_path: str = DEFAULT_CONSOLE3,
    touch_backend_path: str = DEFAULT_TOUCH_BACKEND,
    dashboard_unit: str = DEFAULT_DASHBOARD_UNIT,
    systemd_dir: str = sd.DEFAULT_SYSTEMD_DIR,
    unit_template: str = sd.DEFAULT_UNIT_TEMPLATE,
    container: str = "",
    dev_uinput: str = DEFAULT_DEV_UINPUT,
    sys_input: str = DEFAULT_SYS_INPUT,
    helper_package: str = DEFAULT_HELPER_PACKAGE,
) -> Dict[str, Any]:
    """Return a JSON-serializable report; nothing is modified."""
    instance = sd._instance(instance)
    runner = runner or CommandRunner()
    unit = sd._unit_name(instance, unit_template)
    container = container or "wx%d" % instance
    helper_apk = helper_apk or str(Path(install_dir) / "g98-texthelper.apk")
    blockers: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    def block(code: str, message: str) -> None:
        blockers.append({"code": code, "message": message})

    def warn(code: str, message: str) -> None:
        warnings.append({"code": code, "message": message})

    required_files = {}
    for name in REQUIRED_INSTALL_FILES:
        path = Path(install_dir) / name
        present = path.is_file()
        required_files[name] = present
        if not present:
            block("missing_file", "missing staged file: %s" % path)

    helper = Path(helper_apk)
    try:
        helper_size = helper.stat().st_size if helper.is_file() else 0
    except OSError:
        helper_size = 0
    if helper_size <= 0:
        block("missing_helper_apk", "helper APK is missing or empty: %s" % helper)

    console = Path(console3_path)
    try:
        console_text = console.read_text(encoding="utf-8", errors="replace") if console.is_file() else ""
    except OSError:
        console_text = ""
    console_exists = console.is_file()
    backend_marker = "G98_TOUCH_BACKEND" in console_text
    clipboard_marker = "G98_TOUCH_CLIPBOARD_HELPER" in console_text
    if not console_exists:
        block("console3_missing", "deployed console3 was not found: %s" % console)
    else:
        missing = []
        if not backend_marker:
            missing.append("G98_TOUCH_BACKEND")
        if not clipboard_marker:
            missing.append("G98_TOUCH_CLIPBOARD_HELPER")
        if missing:
            block(
                "console3_no_uinput_hooks",
                "deployed console3 lacks required uinput opt-in markers: %s" % ", ".join(missing))

    touch_backend = Path(touch_backend_path)
    touch_backend_present = touch_backend.is_file()
    if not touch_backend_present:
        block("touch_backend_missing", "console3 touch backend helper is missing: %s" % touch_backend)

    unit_values, unit_error = _show(
        runner, unit, ("LoadState", "ActiveState", "FragmentPath", "DropInPaths", "ExecStart"))
    if unit_error is not None:
        block("systemctl_failed", unit_error)
        unit_values = {}
    else:
        if unit_values.get("LoadState") != "loaded":
            block(
                "unit_not_loaded",
                "target unit %s is not loaded (LoadState=%s)" % (
                    unit, unit_values.get("LoadState", "unknown")))
        if unit_values.get("ActiveState") == "active":
            warn(
                "unit_already_active",
                "target unit %s is already active; review before restarting it" % unit)

    dashboard_values, dashboard_error = _show(
        runner, dashboard_unit, ("LoadState", "ActiveState", "Environment"))
    dashboard_active = False
    dashboard_env = False
    if dashboard_error is not None:
        block("dashboard_inspect_failed", dashboard_error)
        dashboard_values = {}
    else:
        dashboard_env = _has_touch_env(dashboard_values.get("Environment", ""))
        dashboard_active = dashboard_values.get("ActiveState") == "active"
        if dashboard_values.get("LoadState") != "loaded":
            block(
                "dashboard_not_loaded",
                "dashboard unit %s is not loaded (LoadState=%s)" % (
                    dashboard_unit, dashboard_values.get("LoadState", "unknown")))
        elif not dashboard_active:
            block(
                "dashboard_not_active",
                "dashboard unit %s is not active (ActiveState=%s)" % (
                    dashboard_unit, dashboard_values.get("ActiveState", "unknown")))
        if dashboard_env:
            warn(
                "dashboard_already_configured",
                "dashboard environment already contains a G98_TOUCH_BACKEND setting")
        else:
            warn(
                "dashboard_env_not_configured",
                "dashboard environment does not yet enable uinput; add it only in the reviewed switch step")

    dropin = sd.dropin_status(
        instance, systemd_dir=systemd_dir, unit_template=unit_template)
    if dropin["installed"] and not dropin["managed"]:
        block("unmanaged_dropin", "unmanaged drop-in exists: %s" % dropin["path"])
    elif dropin["installed"] and not dropin["matches_marker"]:
        block("modified_dropin", "managed drop-in was modified: %s" % dropin["path"])
    elif dropin["installed"]:
        warn("dropin_already_installed", "managed drop-in is already installed: %s" % dropin["path"])
    elif dropin["managed"]:
        block("orphan_dropin_marker", "managed drop-in marker exists without its drop-in")

    manifest = Path(state_dir) / ("wx%d.json" % instance)
    manifest_present = manifest.is_file()
    if manifest_present:
        warn(
            "existing_manifest",
            "provisioning manifest already exists; review existing state before a new up: %s" % manifest)

    uinput_device = Path(dev_uinput)
    try:
        device_present = uinput_device.exists()
    except OSError:
        device_present = False
    if not device_present:
        block("uinput_device_missing", "host uinput device is missing: %s" % uinput_device)

    try:
        existing_devices = sorted(p.name for p in Path(sys_input).glob("g98-*"))
    except OSError:
        existing_devices = []
    if existing_devices:
        warn(
            "existing_uinput_devices",
            "existing G98 uinput devices found: %s" % ", ".join(existing_devices))

    container_info: Dict[str, Any] = {
        "name": container, "running": False, "boot_completed": False,
        "helper_installed": False, "existing_target_paths": [],
    }
    inspected, inspect_error = _run(
        runner, ["docker", "inspect", "-f", "{{.State.Running}}", container])
    if inspect_error is not None:
        block("docker_unavailable", inspect_error)
    elif inspected.returncode != 0:
        detail = (inspected.stderr or inspected.stdout or "").strip()
        block(
            "container_inspect_failed",
            "cannot inspect container %s (rc=%d): %s" % (
                container, inspected.returncode, detail or "no output"))
    else:
        container_info["running"] = (inspected.stdout or "").strip().lower() == "true"
        if not container_info["running"]:
            block("container_not_running", "container %s is not running" % container)

    if container_info["running"]:
        booted, boot_error = _run(
            runner, ["docker", "exec", container, "getprop", "sys.boot_completed"])
        if boot_error is not None:
            block("docker_exec_failed", boot_error)
        else:
            container_info["boot_completed"] = (
                booted.returncode == 0 and (booted.stdout or "").strip() == "1")
            if not container_info["boot_completed"]:
                block("container_not_booted", "container %s is not booted" % container)

        if container_info["boot_completed"]:
            package, package_error = _run(
                runner, ["docker", "exec", container, "pm", "path", helper_package])
            if package_error is not None:
                block("docker_exec_failed", package_error)
            else:
                container_info["helper_installed"] = bool(
                    package.returncode == 0 and (package.stdout or "").strip())
                if container_info["helper_installed"]:
                    warn(
                        "helper_already_installed",
                        "helper package is already installed; provisioning will not remove a preexisting helper")

            target_paths = up.container_paths(instance, "")
            for label, target in sorted(target_paths.items()):
                present, test_error = _run(
                    runner, ["docker", "exec", container, "test", "-e", target])
                if test_error is not None:
                    block("docker_exec_failed", test_error)
                    break
                if present.returncode == 0:
                    container_info["existing_target_paths"].append(label)
            if container_info["existing_target_paths"]:
                warn(
                    "existing_target_paths",
                    "container already has target uinput paths: %s" % ", ".join(
                        container_info["existing_target_paths"]))

    checks = {
        "install_dir": install_dir,
        "required_files": required_files,
        "helper_apk": {"path": str(helper), "exists": helper_size > 0, "size": helper_size},
        "console3": {
            "path": str(console), "exists": console_exists,
            "has_touch_backend_marker": backend_marker,
            "has_clipboard_marker": clipboard_marker,
        },
        "touch_backend": {"path": str(touch_backend), "exists": touch_backend_present},
        "unit": {
            "name": unit, "load_state": unit_values.get("LoadState", ""),
            "active_state": unit_values.get("ActiveState", ""),
            "fragment_path": unit_values.get("FragmentPath", ""),
        },
        "dashboard": {
            "unit": dashboard_unit, "load_state": dashboard_values.get("LoadState", ""),
            "active_state": dashboard_values.get("ActiveState", ""),
            "touch_env_configured": dashboard_env, "active": dashboard_active,
        },
        "dropin": dropin,
        "manifest_present": manifest_present,
        "uinput": {
            "device_path": str(uinput_device), "device_present": device_present,
            "existing_devices": existing_devices,
        },
        "container": container_info,
    }
    return {
        "instance": instance,
        "ready": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
    }


def _normalise_expected(expected_sha256: Optional[Dict[str, str]]) -> Dict[str, str]:
    normalised: Dict[str, str] = {}
    for label, digest in (expected_sha256 or {}).items():
        value = str(digest).strip().lower()
        if not _SHA256_RE.fullmatch(value):
            raise RolloutError("invalid expected sha256 for %s: %r" % (label, digest))
        normalised[str(label)] = value
    return normalised


def _parse_expect_args(items: Sequence[str]) -> Dict[str, str]:
    expected: Dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise RolloutError("--expect must be LABEL=SHA256: %r" % item)
        label, digest = item.split("=", 1)
        label = label.strip()
        if not label:
            raise RolloutError("--expect has an empty label: %r" % item)
        if label in expected:
            raise RolloutError("duplicate --expect label: %s" % label)
        expected[label] = digest.strip()
    return _normalise_expected(expected)


def snapshot(
    output_dir: str,
    *,
    sources: Optional[Dict[str, str]] = None,
    expected_sha256: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Copy the reviewed production files into a new backup directory.

    No source file or service is modified.  The backup is assembled in a
    sibling temporary directory and renamed into place only after every
    required source has been read and verified.
    """
    if not str(output_dir).strip():
        raise RolloutError("snapshot output directory is required")
    output = Path(output_dir)
    if output.exists():
        raise RolloutError("snapshot output already exists: %s" % output)
    merged = dict(DEFAULT_SNAPSHOT_SOURCES)
    if sources:
        unknown_sources = set(sources) - set(merged)
        if unknown_sources:
            raise RolloutError(
                "unknown snapshot source labels: %s" % ", ".join(sorted(unknown_sources)))
        merged.update({label: str(path) for label, path in sources.items()})
    expected = _normalise_expected(expected_sha256)
    unknown_expected = set(expected) - set(merged)
    if unknown_expected:
        raise RolloutError(
            "expected hashes reference unknown snapshot labels: %s" % (
                ", ".join(sorted(unknown_expected))))

    errors: List[str] = []
    captured = []
    missing_optional: List[str] = []
    for label in sorted(merged):
        source = Path(merged[label])
        required = label in REQUIRED_SNAPSHOT_SOURCES
        if not source.exists():
            if required:
                errors.append("missing required source %s: %s" % (label, source))
            elif label in expected:
                errors.append("expected source is missing %s: %s" % (label, source))
            else:
                missing_optional.append(label)
            continue
        if source.is_symlink():
            errors.append("refusing symlink source %s: %s" % (label, source))
            continue
        if not source.is_file():
            errors.append("source is not a regular file %s: %s" % (label, source))
            continue
        try:
            data = source.read_bytes()
            info = source.stat()
        except OSError as exc:
            errors.append("cannot read %s (%s): %s" % (label, source, exc))
            continue
        digest = hashlib.sha256(data).hexdigest()
        if label in expected and expected[label] != digest:
            errors.append(
                "sha256 mismatch for %s: expected %s, got %s" % (
                    label, expected[label], digest))
            continue
        backup_name = "files/%s__%s" % (label, source.name)
        record = {
            "present": True,
            "required": required,
            "source_path": str(source),
            "backup_path": backup_name,
            "sha256": digest,
            "bytes": len(data),
            "mode": format(stat.S_IMODE(info.st_mode), "04o"),
            "uid": info.st_uid,
            "gid": info.st_gid,
        }
        captured.append((label, record, data, stat.S_IMODE(info.st_mode)))

    if errors:
        raise RolloutError("snapshot refused: " + "; ".join(errors))

    parent = output.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RolloutError("cannot create snapshot parent %s: %s" % (parent, exc)) from exc
    if output.exists():
        raise RolloutError("snapshot output already exists: %s" % output)

    temp_dir: Optional[Path] = None
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix=output.name + ".tmp-", dir=str(parent)))
        (temp_dir / "files").mkdir()
        files_manifest: Dict[str, Any] = {}
        for label, record, data, mode in captured:
            destination = temp_dir / record["backup_path"]
            destination.write_bytes(data)
            os.chmod(destination, mode)
            files_manifest[label] = record
        manifest = {
            "schema": 1,
            "kind": "g98-uinput-production-snapshot",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "hostname": socket.gethostname(),
            "output_dir": str(output.resolve()),
            "required_sources": list(REQUIRED_SNAPSHOT_SOURCES),
            "files": files_manifest,
            "missing_optional": missing_optional,
            "expected_sha256": expected,
            "source_files_modified": False,
        }
        (temp_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        os.chmod(temp_dir, 0o700)
        os.replace(str(temp_dir), str(output))
        temp_dir = None
        return manifest
    except OSError as exc:
        raise RolloutError("cannot write snapshot %s: %s" % (output, exc)) from exc
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "snapshot"))
    parser.add_argument(
        "instance", nargs="?", type=sd._instance, default=None,
        help="wx instance, 1..99 (required for preflight)")
    parser.add_argument("--install-dir", default=sd.DEFAULT_INSTALL_DIR)
    parser.add_argument("--helper-apk", default="")
    parser.add_argument("--state-dir", default=sd.DEFAULT_STATE_DIR)
    parser.add_argument("--console3", dest="console3_path", default=DEFAULT_CONSOLE3)
    parser.add_argument("--touch-backend", dest="touch_backend_path", default=DEFAULT_TOUCH_BACKEND)
    parser.add_argument("--dashboard-unit", default=DEFAULT_DASHBOARD_UNIT)
    parser.add_argument("--systemd-dir", default=sd.DEFAULT_SYSTEMD_DIR)
    parser.add_argument("--unit-template", default=sd.DEFAULT_UNIT_TEMPLATE)
    parser.add_argument("--container", default="", help="container name; default is wxN")
    parser.add_argument("--uinput-device", default=DEFAULT_DEV_UINPUT)
    parser.add_argument("--sys-input", default=DEFAULT_SYS_INPUT)
    parser.add_argument("--helper-package", default=DEFAULT_HELPER_PACKAGE)
    parser.add_argument(
        "--output-dir", default="",
        help="new directory for a snapshot backup; must not already exist")
    parser.add_argument(
        "--expect", action="append", default=[], metavar="LABEL=SHA256",
        help="require a source sha256 in a snapshot; may be repeated")
    parser.add_argument("--wx-touchd", dest="wx_touchd_path", default=DEFAULT_WX_TOUCHD)
    parser.add_argument(
        "--dashboard-unit-path", default=DEFAULT_DASHBOARD_UNIT_PATH)
    parser.add_argument(
        "--wx-touchd-template-path", default=DEFAULT_WX_TOUCHD_TEMPLATE_PATH)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.action == "preflight":
        if args.instance is None:
            parser.error("instance is required for preflight")
        try:
            result = preflight(
                args.instance, install_dir=args.install_dir,
                helper_apk=args.helper_apk, state_dir=args.state_dir,
                console3_path=args.console3_path,
                touch_backend_path=args.touch_backend_path,
                dashboard_unit=args.dashboard_unit, systemd_dir=args.systemd_dir,
                unit_template=args.unit_template, container=args.container,
                dev_uinput=args.uinput_device, sys_input=args.sys_input,
                helper_package=args.helper_package)
        except (RolloutError, sd.SystemdConfigError, up.ProvisionError) as exc:
            print("uinput_rollout: %s" % exc, file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0 if result["ready"] else 1

    if not args.output_dir:
        parser.error("--output-dir is required for snapshot")
    sources = {
        "console3": args.console3_path,
        "wx_touchd": args.wx_touchd_path,
        "dashboard_unit": args.dashboard_unit_path,
        "wx_touchd_template": args.wx_touchd_template_path,
        "touch_backend": args.touch_backend_path,
    }
    try:
        expected = _parse_expect_args(args.expect)
        result = snapshot(
            args.output_dir, sources=sources, expected_sha256=expected)
    except (RolloutError, sd.SystemdConfigError, up.ProvisionError) as exc:
        print("uinput_rollout: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
