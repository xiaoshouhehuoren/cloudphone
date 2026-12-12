#!/usr/bin/env python3
"""Automated unit tests for bounded V4L2 secure-list lock in cloudphone_api.py."""
import errno
import fcntl
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

API_PATH = Path(__file__).resolve().parent.parent / "cloudphone_api.py"


def load_api():
    spec = importlib.util.spec_from_file_location("cloudphone_api_test", str(API_PATH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_exclusive_hold_and_release():
    api = load_api()
    with tempfile.TemporaryDirectory() as td:
        lock_path = os.path.join(td, "secure.lock")
        api.SECURE_LIST_LOCK_PATH = lock_path
        observed = {}

        def fake_unlocked(name):
            with open(lock_path, "a+b") as probe:
                try:
                    fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    observed["held"] = False
                except OSError as exc:
                    observed["held"] = exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK)
            observed["name"] = name
            return {"ok": True, "secure": True, "nodes": ["/dev/video20", "/dev/video21"]}

        api._adopt_camera_for_unlocked = fake_unlocked
        res = api.adopt_camera_for("wx1", lock_timeout=2.0)
        assert res["ok"] is True, res
        assert observed.get("held") is True, observed
        assert observed.get("name") == "wx1", observed

        with open(lock_path, "a+b") as probe:
            fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe.fileno(), fcntl.LOCK_UN)


def test_bounded_timeout_when_contended():
    api = load_api()
    with tempfile.TemporaryDirectory() as td:
        lock_path = os.path.join(td, "secure.lock")
        api.SECURE_LIST_LOCK_PATH = lock_path
        called = []
        api._adopt_camera_for_unlocked = lambda name: (called.append(name), {"ok": True})[1]

        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import fcntl, sys, time; "
                    "f = open(sys.argv[1], 'a+b'); "
                    "fcntl.flock(f.fileno(), fcntl.LOCK_EX); "
                    "print('LOCKED', flush=True); "
                    "time.sleep(5)"
                ),
                lock_path,
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert holder.stdout.readline().strip() == "LOCKED"
            t0 = time.monotonic()
            res = api.adopt_camera_for("wx1", lock_timeout=0.35)
            elapsed = time.monotonic() - t0
            assert res["ok"] is False, res
            assert res["reason"] == "secure_list_lock_timeout", res
            assert 0.30 <= elapsed < 1.5, f"unexpected elapsed={elapsed:.3f}s"
            assert called == [], f"unlocked helper should not run on timeout: {called}"
        finally:
            holder.terminate()
            holder.wait(timeout=5)


def test_succeeds_after_brief_contention():
    api = load_api()
    with tempfile.TemporaryDirectory() as td:
        lock_path = os.path.join(td, "secure.lock")
        api.SECURE_LIST_LOCK_PATH = lock_path
        api._adopt_camera_for_unlocked = lambda name: {"ok": True, "name": name}

        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import fcntl, sys, time; "
                    "f = open(sys.argv[1], 'a+b'); "
                    "fcntl.flock(f.fileno(), fcntl.LOCK_EX); "
                    "print('LOCKED', flush=True); "
                    "time.sleep(0.25); "
                    "fcntl.flock(f.fileno(), fcntl.LOCK_UN)"
                ),
                lock_path,
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert holder.stdout.readline().strip() == "LOCKED"
            t0 = time.monotonic()
            res = api.adopt_camera_for("wx2", lock_timeout=2.0)
            elapsed = time.monotonic() - t0
            assert res == {"ok": True, "name": "wx2"}, res
            assert 0.20 <= elapsed < 1.5, f"unexpected elapsed={elapsed:.3f}s"
        finally:
            holder.wait(timeout=5)


if __name__ == "__main__":
    test_exclusive_hold_and_release()
    test_bounded_timeout_when_contended()
    test_succeeds_after_brief_contention()
    print("API_LOCK_BOUNDED_WAIT_TESTS_OK")
