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
    "uinput_systemd.py", "g98-textclient.dex",
)
DEFAULT_SNAPSHOT_SOURCES = {
    "console3": DEFAULT_CONSOLE3,
    "wx_touchd": DEFAULT_WX_TOUCHD,
    "dashboard_unit": DEFAULT_DASHBOARD_UNIT_PATH,
    "wx_touchd_template": DEFAULT_WX_TOUCHD_TEMPLATE_PATH,
    "touch_backend": DEFAULT_TOUCH_BACKEND,
    "helper_apk": str(Path(sd.DEFAULT_INSTALL_DIR) / "g98-texthelper.apk"),
    "client_dex": str(Path(sd.DEFAULT_INSTALL_DIR) / "g98-textclient.dex"),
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


CANDIDATE_FILES = (
    ("console3", "console3.py"),
    ("wx_touchd", "wx-touchd.py"),
    ("uinput_bridge", "uinput_bridge.py"),
    ("uinput_provision", "uinput_provision.py"),
    ("uinput_systemd", "uinput_systemd.py"),
    ("uinput_rollout", "uinput_rollout.py"),
    ("touch_backend", "touch_backend.py"),
    ("helper_apk", "g98-texthelper.apk"),
    ("client_dex", "g98-textclient.dex"),
)
_SUPPORT_DESTINATIONS = (
    ("uinput_bridge", "uinput_bridge.py"),
    ("uinput_provision", "uinput_provision.py"),
    ("uinput_systemd", "uinput_systemd.py"),
    ("uinput_rollout", "uinput_rollout.py"),
    ("client_dex", "g98-textclient.dex"),
)


def _atomic_install_commands(
    source: str,
    destination: str,
    *,
    mode: str = "0644",
    uid: int = 0,
    gid: int = 0,
) -> List[List[str]]:
    """Return commands that stage then atomically rename a regular file."""
    temp = str(destination) + ".g98-uinput-new"
    return [
        ["install", "-m", str(mode), "-o", str(uid), "-g", str(gid),
         str(source), temp],
        ["mv", "-f", temp, str(destination)],
    ]


def _regular_record(path: Path) -> Dict[str, Any]:
    if path.is_symlink():
        return {"present": False, "error": "symlink"}
    if not path.is_file():
        return {"present": False, "error": "not a regular file"}
    try:
        data = path.read_bytes()
    except OSError as exc:
        return {"present": False, "error": str(exc)}
    return {
        "present": True,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }


def _snapshot_baseline(
    snapshot_dir: str,
    *,
    paths: Dict[str, str],
    blockers: List[Dict[str, str]],
) -> Dict[str, Any]:
    """Validate a snapshot and prove it still matches the live sources."""

    def block(code: str, message: str) -> None:
        blockers.append({"code": code, "message": message})

    root = Path(snapshot_dir)
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        block("snapshot_missing", "snapshot manifest is missing: %s" % manifest_path)
        return {"dir": str(root), "manifest_present": False, "files": {}}
    try:
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        block("snapshot_unreadable", "cannot read snapshot manifest: %s" % exc)
        return {"dir": str(root), "manifest_present": False, "files": {}}
    if not isinstance(manifest, dict) or manifest.get("schema") != 1 or \
            manifest.get("kind") != "g98-uinput-production-snapshot":
        block("snapshot_invalid", "unrecognised snapshot manifest: %s" % manifest_path)
        return {"dir": str(root), "manifest_present": False, "files": {}}
    files = manifest.get("files")
    if not isinstance(files, dict):
        block("snapshot_invalid", "snapshot manifest has no files mapping")
        return {"dir": str(root), "manifest_present": False, "files": {}}

    summary: Dict[str, Any] = {}
    for label in sorted(set(REQUIRED_SNAPSHOT_SOURCES) | set(paths)):
        record = files.get(label)
        if not isinstance(record, dict) or not record.get("present"):
            if label in REQUIRED_SNAPSHOT_SOURCES:
                block("snapshot_missing_file", "snapshot lacks required source: %s" % label)
            continue
        backup_rel = str(record.get("backup_path", ""))
        backup = root / backup_rel
        try:
            backup.relative_to(root)
        except ValueError:
            block("snapshot_invalid_path", "snapshot backup escapes root: %s" % backup_rel)
            continue
        if backup.is_symlink() or not backup.is_file():
            block("snapshot_backup_missing", "snapshot backup is missing: %s" % backup)
            continue
        try:
            data = backup.read_bytes()
        except OSError as exc:
            block("snapshot_unreadable", "cannot read snapshot backup %s: %s" % (backup, exc))
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest != record.get("sha256") or len(data) != record.get("bytes"):
            block("snapshot_backup_mismatch",
                  "snapshot backup does not match its manifest: %s" % backup)
            continue
        source_path = str(record.get("source_path", ""))
        if not source_path:
            block("snapshot_invalid", "snapshot source path is empty: %s" % label)
            continue
        if label in paths and os.path.abspath(source_path) != os.path.abspath(paths[label]):
            block("snapshot_path_mismatch",
                  "snapshot source %s is %s, expected %s" % (label, source_path, paths[label]))
            continue
        live = _regular_record(Path(source_path))
        if not live.get("present") or live.get("sha256") != digest:
            block("snapshot_source_drift",
                  "live production source no longer matches snapshot for %s: %s" % (
                      label, source_path))
            continue
        summary[label] = {
            "source_path": source_path,
            "backup_path": str(backup),
            "sha256": digest,
            "bytes": len(data),
            "mode": str(record.get("mode", "0644")),
            "uid": int(record.get("uid", 0)),
            "gid": int(record.get("gid", 0)),
        }
    return {
        "dir": str(root),
        "manifest_present": True,
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "files": summary,
    }


_DASHBOARD_DROPIN_MARKER = (
    "# Managed by G98 uinput switch plan. Keep this file until rollback completes.")
_DASHBOARD_GLOBAL_LINE = "Environment=G98_TOUCH_BACKEND=inputd"
_DASHBOARD_HELPER_LINE = "Environment=G98_TOUCH_CLIPBOARD_HELPER=1"
_DASHBOARD_MAP_PREFIX = "Environment=G98_TOUCH_BACKEND_BY_INSTANCE="
_DASHBOARD_INSTANCE_RE = re.compile(r"^wx([1-9][0-9]*)$")


def _managed_dashboard_map(dropin_dir: Path) -> Dict[str, Any]:
    """Read only the dashboard drop-ins owned by this rollout.

    A later instance gets a lexicographically later ``uinput-wxN.conf`` whose
    per-instance map is the union of all managed maps plus the new instance.
    The existing drop-ins are left untouched so rollback can simply remove the
    new file and keep earlier instances enabled.
    """
    files: List[Dict[str, Any]] = []
    mapping: Dict[str, str] = {}
    errors: List[str] = []
    if not dropin_dir.is_dir():
        return {"files": files, "map": mapping, "errors": errors}
    for path in sorted(dropin_dir.glob("*.conf")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            errors.append("cannot read dashboard drop-in %s: %s" % (path, exc))
            continue
        managed_name = (path.name.startswith("uinput-wx")
                        and path.name.endswith(".conf"))
        if not managed_name:
            if "G98_TOUCH_BACKEND" in text or "G98_TOUCH_CLIPBOARD_HELPER" in text:
                errors.append("unmanaged dashboard touch drop-in: %s" % path)
            continue
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if (not lines or lines[0] != _DASHBOARD_DROPIN_MARKER
                or _DASHBOARD_GLOBAL_LINE not in lines
                or _DASHBOARD_HELPER_LINE not in lines):
            errors.append("unmanaged or modified dashboard uinput drop-in: %s" % path)
            continue
        map_lines = [line for line in lines if line.startswith(_DASHBOARD_MAP_PREFIX)]
        if len(map_lines) != 1:
            errors.append("dashboard uinput drop-in has no single instance map: %s" % path)
            continue
        local: Dict[str, str] = {}
        for item in map_lines[0][len(_DASHBOARD_MAP_PREFIX):].split(","):
            item = item.strip()
            if "=" not in item:
                errors.append("dashboard uinput map entry is malformed: %s" % item)
                continue
            name, backend = (part.strip() for part in item.split("=", 1))
            if not _DASHBOARD_INSTANCE_RE.match(name) or backend not in ("inputd", "uinput"):
                errors.append("dashboard uinput map entry is invalid: %s=%s" % (name, backend))
                continue
            if name in local and local[name] != backend:
                errors.append("dashboard uinput map repeats conflicting %s" % name)
                continue
            local[name] = backend
        for name, backend in local.items():
            if name in mapping and mapping[name] != backend:
                errors.append("dashboard uinput maps conflict for %s" % name)
                continue
            mapping[name] = backend
        files.append({"path": str(path), "name": path.name, "map": local})
    return {"files": files, "map": mapping, "errors": errors}


def switch_plan(
    instance: int,
    *,
    snapshot_dir: str,
    candidate_dir: str,
    runner: Optional[Any] = None,
    install_dir: str = sd.DEFAULT_INSTALL_DIR,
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
    helper_apk: str = "",
    client_dex: str = "",
    wx_touchd_path: str = DEFAULT_WX_TOUCHD,
    dashboard_unit_path: str = DEFAULT_DASHBOARD_UNIT_PATH,
    wx_touchd_template_path: str = DEFAULT_WX_TOUCHD_TEMPLATE_PATH,
) -> Dict[str, Any]:
    """Return a reviewable switch/rollback plan without changing anything.

    This is deliberately only a plan: it validates the backup and candidate
    bundle, runs the existing read-only preflight, and prints ordered argv
    arrays and a dashboard drop-in.  No returned command is executed here.
    """
    instance = sd._instance(instance)
    container = container or "wx%d" % instance
    unit = sd._unit_name(instance, unit_template)
    helper_apk = helper_apk or str(Path(install_dir) / "g98-texthelper.apk")
    client_dex = client_dex or str(Path(install_dir) / "g98-textclient.dex")
    candidate = Path(candidate_dir)
    blockers: List[Dict[str, str]] = []
    candidate_records: Dict[str, Any] = {}

    for label, filename in CANDIDATE_FILES:
        path = candidate / filename
        record = _regular_record(path)
        if not record.get("present"):
            blockers.append({
                "code": "candidate_missing_file",
                "message": "candidate file missing or invalid: %s (%s)" % (
                    path, record.get("error", "missing")),
            })
        else:
            candidate_records[label] = {
                "path": str(path), "sha256": record["sha256"], "bytes": record["bytes"],
            }

    preflight_result = preflight(
        instance, runner=runner, install_dir=str(candidate),
        helper_apk=str(candidate / "g98-texthelper.apk"), state_dir=state_dir,
        console3_path=str(candidate / "console3.py"),
        touch_backend_path=str(candidate / "touch_backend.py"),
        dashboard_unit=dashboard_unit, systemd_dir=systemd_dir,
        unit_template=unit_template, container=container,
        dev_uinput=dev_uinput, sys_input=sys_input, helper_package=helper_package)
    blockers.extend(preflight_result["blockers"])
    warnings = list(preflight_result["warnings"])

    baseline = _snapshot_baseline(
        snapshot_dir,
        paths={
            "console3": console3_path,
            "wx_touchd": wx_touchd_path,
            "dashboard_unit": dashboard_unit_path,
            "wx_touchd_template": wx_touchd_template_path,
            "touch_backend": touch_backend_path,
            "helper_apk": helper_apk,
            "client_dex": client_dex,
        },
        blockers=blockers)

    dashboard_dropin_dir = Path(systemd_dir) / (dashboard_unit + ".d")
    dashboard_dropin = dashboard_dropin_dir / ("uinput-wx%d.conf" % instance)
    if dashboard_dropin.exists() or dashboard_dropin.is_symlink():
        blockers.append({
            "code": "dashboard_dropin_exists",
            "message": "dashboard uinput drop-in already exists: %s" % dashboard_dropin,
        })
    dashboard_configured = preflight_result["checks"]["dashboard"]["touch_env_configured"]
    existing_dashboard = _managed_dashboard_map(dashboard_dropin_dir)
    for message in existing_dashboard["errors"]:
        blockers.append({"code": "dashboard_env_unmanaged", "message": message})
    merged_dashboard_map: Dict[str, str] = {}
    target_name = "wx%d" % instance
    if dashboard_configured:
        if existing_dashboard["files"] and not existing_dashboard["errors"]:
            if existing_dashboard["map"].get(target_name) == "uinput":
                blockers.append({
                    "code": "dashboard_instance_already_enabled",
                    "message": "dashboard already enables uinput for %s" % target_name,
                })
            else:
                merged_dashboard_map = dict(existing_dashboard["map"])
                merged_dashboard_map[target_name] = "uinput"
                latest_name = max(item["name"] for item in existing_dashboard["files"])
                if dashboard_dropin.name <= latest_name:
                    blockers.append({
                        "code": "dashboard_dropin_order",
                        "message": (
                            "new dashboard drop-in %s would not sort after existing "
                            "managed drop-in %s; add instances in ascending order"
                            % (dashboard_dropin.name, latest_name)),
                    })
        elif not existing_dashboard["files"] and not existing_dashboard["errors"]:
            blockers.append({
                "code": "dashboard_env_already_configured",
                "message": (
                    "dashboard has a G98_TOUCH_BACKEND setting but no managed "
                    "uinput-wx*.conf drop-in; review it manually"),
            })
    elif existing_dashboard["files"] and not existing_dashboard["errors"]:
        blockers.append({
            "code": "dashboard_env_not_configured",
            "message": (
                "managed dashboard uinput drop-ins exist but systemd does not "
                "report the touch environment; reload or review it first"),
        })
    if not merged_dashboard_map:
        merged_dashboard_map = {target_name: "uinput"}

    destinations = {label: str(Path(install_dir) / filename)
                    for label, filename in _SUPPORT_DESTINATIONS}
    destinations.update({
        "helper_apk": helper_apk,
        "client_dex": client_dex,
        "touch_backend": touch_backend_path,
        "console3": console3_path,
        "wx_touchd": wx_touchd_path,
    })
    reused_support: List[str] = []
    for label in ("uinput_bridge", "uinput_provision", "uinput_systemd",
                  "uinput_rollout", "helper_apk", "client_dex", "touch_backend"):
        path = Path(destinations[label])
        if path.exists() or path.is_symlink():
            existing = _regular_record(path)
            candidate_record = candidate_records.get(label, {})
            if (existing.get("present")
                    and existing.get("sha256") == candidate_record.get("sha256")):
                reused_support.append(label)
                continue
            if label in ("touch_backend", "helper_apk", "client_dex") and label in baseline["files"]:
                # The snapshot captured it, so it may be replaced and restored.
                continue
            blockers.append({
                "code": "production_support_exists",
                "message": (
                    "production support path already exists with a different "
                    "content hash and is not in the snapshot: %s" % path),
            })

    ready = not blockers
    steps: List[Dict[str, Any]] = []
    rollback_steps: List[Dict[str, Any]] = []
    if ready:
        support_commands: List[List[str]] = []
        for label in ("uinput_bridge", "uinput_provision", "uinput_systemd",
                      "uinput_rollout", "helper_apk", "client_dex", "touch_backend"):
            if label in reused_support:
                continue
            baseline_record = baseline["files"].get(label, {})
            support_commands.extend(_atomic_install_commands(
                candidate_records[label]["path"], destinations[label],
                mode=baseline_record.get("mode", "0644"),
                uid=baseline_record.get("uid", 0),
                gid=baseline_record.get("gid", 0)))
        steps.append({
            "id": "install_support_files",
            "description": "Install support files and the helper APK with staged atomic renames.",
            "commands": support_commands,
        })

        runtime_commands: List[List[str]] = []
        for label in ("wx_touchd", "console3"):
            baseline_record = baseline["files"].get(label, {})
            runtime_commands.extend(_atomic_install_commands(
                candidate_records[label]["path"], destinations[label],
                mode=baseline_record.get("mode", "0644"),
                uid=baseline_record.get("uid", 0),
                gid=baseline_record.get("gid", 0)))
        steps.append({
            "id": "replace_runtime_files",
            "description": "Atomically replace wx-touchd.py and console3.py after the snapshot baseline.",
            "commands": runtime_commands,
        })

        ordered_instances = sorted(
            merged_dashboard_map.items(), key=lambda item: int(item[0][2:]))
        dashboard_content = "\n".join([
            _DASHBOARD_DROPIN_MARKER,
            "[Service]",
            _DASHBOARD_GLOBAL_LINE,
            _DASHBOARD_MAP_PREFIX + ",".join(
                "%s=%s" % item for item in ordered_instances),
            _DASHBOARD_HELPER_LINE,
            "",
        ])
        steps.append({
            "id": "write_dashboard_environment",
            "description": (
                "Write the reviewed dashboard drop-in so wxN opts into uinput "
                "and every previously managed instance keeps its backend."),
            "files": [{"path": str(dashboard_dropin), "mode": "0644",
                       "content": dashboard_content}],
        })

        systemd_script = str(Path(install_dir) / "uinput_systemd.py")
        steps.append({
            "id": "install_touchd_dropin",
            "description": "Install the managed per-instance touchd drop-in (does not start it yet).",
            "commands": [[sd.DEFAULT_PYTHON, systemd_script, "install", str(instance),
                          "--replace", "--systemd-dir", systemd_dir,
                          "--install-dir", install_dir, "--state-dir", state_dir,
                          "--helper-apk", helper_apk,
                          "--client-dex", client_dex,
                          "--unit-template", unit_template]],
        })
        steps.append({
            "id": "enable_and_start_touchd",
            "description": "Enable the instance touchd for boot and start it with the managed drop-in.",
            "commands": [["systemctl", "enable", unit],
                         ["systemctl", "restart", unit]],
        })
        steps.append({
            "id": "restart_dashboard",
            "description": "Restart console3 so it loads the per-instance uinput environment.",
            "commands": [["systemctl", "restart", dashboard_unit]],
        })
        steps.append({
            "id": "verify",
            "description": "Check active units, the uinput registration, and the post-switch preflight.",
            "commands": [
                ["systemctl", "is-active", unit, dashboard_unit],
                ["docker", "exec", container, "sh", "-c",
                 "dumpsys input | grep -E 'g98-%s-(touch|keyboard)'" % container],
                [sd.DEFAULT_PYTHON, str(Path(install_dir) / "uinput_rollout.py"),
                 "preflight", str(instance), "--install-dir", install_dir,
                 "--console3", console3_path, "--touch-backend", touch_backend_path,
                 "--dashboard-unit", dashboard_unit, "--systemd-dir", systemd_dir,
                 "--unit-template", unit_template, "--container", container,
                 "--helper-apk", helper_apk, "--state-dir", state_dir],
            ],
        })

        rollback_steps.append({
            "id": "stop_touchd_while_dropin_present",
            "description": "Stop first so ExecStopPost removes only this rollout's uinput resources.",
            "commands": [["systemctl", "stop", unit]],
        })
        rollback_steps.append({
            "id": "disable_touchd",
            "description": "Restore the baseline disabled/inactive touchd state.",
            "commands": [["systemctl", "disable", unit]],
        })
        rollback_steps.append({
            "id": "uninstall_touchd_dropin",
            "description": "Remove the managed drop-in after cleanup has run.",
            "commands": [[sd.DEFAULT_PYTHON, systemd_script, "uninstall", str(instance),
                          "--systemd-dir", systemd_dir, "--unit-template", unit_template]],
        })
        restore_commands: List[List[str]] = []
        for label in ("console3", "wx_touchd"):
            baseline_record = baseline["files"].get(label, {})
            backup = baseline_record.get("backup_path")
            if backup:
                restore_commands.extend(_atomic_install_commands(
                    backup, destinations[label],
                    mode=baseline_record.get("mode", "0644"),
                    uid=baseline_record.get("uid", 0),
                    gid=baseline_record.get("gid", 0)))
        rollback_steps.append({
            "id": "restore_snapshot_runtime_files",
            "description": "Atomically restore console3.py and wx-touchd.py from the verified snapshot.",
            "commands": restore_commands,
        })
        rollback_steps.append({
            "id": "restore_dashboard",
            "description": (
                "After restoring the runtime files, remove the dashboard env "
                "drop-in, reload units, and restart console3."
            ),
            "remove_files": [str(dashboard_dropin)],
            "commands": [["systemctl", "daemon-reload"],
                         ["systemctl", "restart", dashboard_unit]],
        })
        restore_support: List[List[str]] = []
        remove_support: List[str] = []
        for label in ("uinput_bridge", "uinput_provision", "uinput_systemd",
                      "uinput_rollout", "helper_apk", "client_dex",
                      "touch_backend"):
            baseline_record = baseline["files"].get(label, {})
            backup = baseline_record.get("backup_path")
            if backup:
                restore_support.extend(_atomic_install_commands(
                    backup, destinations[label],
                    mode=baseline_record.get("mode", "0644"),
                    uid=baseline_record.get("uid", 0),
                    gid=baseline_record.get("gid", 0)))
            elif label not in reused_support:
                remove_support.append(destinations[label])
        rollback_steps.append({
            "id": "remove_added_support_files",
            "description": "Remove files added by this rollout and restore snapshotted support files.",
            "commands": restore_support,
            "remove_files": remove_support,
        })

    return {
        "kind": "g98-uinput-production-switch-plan",
        "instance": instance,
        "unit": unit,
        "container": container,
        "ready": ready,
        "blockers": blockers,
        "warnings": warnings,
        "production_changes_made": False,
        "requires_manual_approval": True,
        "snapshot": baseline,
        "candidate": {
            "dir": str(candidate),
            "files": candidate_records,
        },
        "destinations": destinations,
        "dashboard_dropin": str(dashboard_dropin),
        "dashboard_instances": sorted(
            merged_dashboard_map, key=lambda name: int(name[2:])),
        "reused_support": reused_support,
        "steps": steps,
        "rollback_steps": rollback_steps,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "snapshot", "plan"))
    parser.add_argument(
        "instance", nargs="?", type=sd._instance, default=None,
        help="wx instance, 1..99 (required for preflight)")
    parser.add_argument("--install-dir", default=sd.DEFAULT_INSTALL_DIR)
    parser.add_argument("--helper-apk", default="")
    parser.add_argument("--client-dex", default="")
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
    parser.add_argument(
        "--snapshot-dir", default="",
        help="existing production snapshot directory for plan")
    parser.add_argument(
        "--candidate-dir", default="",
        help="candidate bundle directory for plan")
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

    if args.action == "plan":
        if args.instance is None:
            parser.error("instance is required for plan")
        if not args.snapshot_dir or not args.candidate_dir:
            parser.error("--snapshot-dir and --candidate-dir are required for plan")
        try:
            result = switch_plan(
                args.instance, snapshot_dir=args.snapshot_dir,
                candidate_dir=args.candidate_dir, install_dir=args.install_dir,
                state_dir=args.state_dir, console3_path=args.console3_path,
                touch_backend_path=args.touch_backend_path,
                dashboard_unit=args.dashboard_unit, systemd_dir=args.systemd_dir,
                unit_template=args.unit_template, container=args.container,
                dev_uinput=args.uinput_device, sys_input=args.sys_input,
                helper_package=args.helper_package, helper_apk=args.helper_apk,
                client_dex=args.client_dex,
                wx_touchd_path=args.wx_touchd_path,
                dashboard_unit_path=args.dashboard_unit_path,
                wx_touchd_template_path=args.wx_touchd_template_path)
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
        "helper_apk": args.helper_apk or str(
            Path(args.install_dir) / "g98-texthelper.apk"),
        "client_dex": args.client_dex or str(
            Path(args.install_dir) / "g98-textclient.dex"),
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
