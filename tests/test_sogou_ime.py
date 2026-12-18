"""Offline regression tests for the Sogou IME provisioning in wx-start.sh."""
import os
import shlex
import subprocess as sp
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
LAUNCH = (ROOT / "build/wx-start.sh").read_text(encoding="utf-8")
SOGOU_ID = "com.sohu.inputmethod.sogou/.SogouIME"
HELPER_ID = "com.g98.texthelper/.G98InputMethodService"
LATIN_ID = "com.android.inputmethod.latin/.LatinIME"


def body(name):
    return LAUNCH.split(name + "() {", 1)[1].split("\n}\n", 1)[0]


FAKE_DOCKER = """#!/bin/bash
set -u
printf '%s\\n' "$*" >> "$FAKE/docker.log"
if [ "${1:-}" != exec ]; then echo unexpected >&2; exit 1; fi
shift 2
cmd="${1:-}"; shift || true
case "$cmd" in
  pm)
    sub="${1:-}"; shift || true
    case "$sub" in
      path)
        if [ -f "$FAKE/installed" ]; then echo "package:/data/app/base.apk"; fi ;;
      install)
        mode=""
        [ -f "$FAKE/install_mode" ] && mode=$(cat "$FAKE/install_mode")
        case "$mode" in
          nonzero) echo "Failure [INSTALL_FAILED_INVALID_APK]" >&2; exit 1 ;;
          zero) echo "Failure [INSTALL_FAILED_INVALID_APK]"; exit 0 ;;
          *) : > "$FAKE/installed"; echo "Success" ;;
        esac ;;
      *) echo unexpected pm "$sub" >&2; exit 1 ;;
    esac ;;
  settings)
    if [ "${1:-}" = get ] && [ "${3:-}" = default_input_method ]; then
      cat "$FAKE/default"
    fi ;;
  ime)
    sub="${1:-}"; shift || true
    case "$sub" in
      enable)
        printf '%s\\n' "$1" >> "$FAKE/enable.calls"
        if [ -f "$FAKE/enable_flaky_once" ]; then
          rm -f "$FAKE/enable_flaky_once"
          echo "Unknown input method $1 cannot be enabled for user #0" >&2
          exit 1
        fi
        if [ -f "$FAKE/enable_nonzero" ]; then
          echo "Error: Could not enable input method" >&2; exit 1
        fi
        printf '%s\\n' "$1" >> "$FAKE/enable.log"
        if [ ! -f "$FAKE/enable_noop" ]; then
          if ! grep -Fxq "$1" "$FAKE/enabled"; then
            printf '%s\\n' "$1" >> "$FAKE/enabled"
          fi
          if [ -f "$FAKE/switch_default" ]; then
            printf '%s\\n' "$1" > "$FAKE/default"
          fi
        fi
        echo "Input method $1 enabled" ;;
      list)
        if [ "${1:-}" = -s ]; then cat "$FAKE/enabled"; fi ;;
      set)
        printf '%s\n' "${1:-}" >> "$FAKE/set.calls"
        if [ -f "$FAKE/set_nonzero" ]; then
          echo "Error: Could not set input method" >&2
          exit 1
        fi
        if [ ! -f "$FAKE/set_noop" ]; then
          printf '%s\n' "$1" > "$FAKE/default"
        fi
        echo "Input method $1 selected" ;;
      *) echo unexpected ime "$sub" >&2; exit 1 ;;
    esac ;;
  rm) exit 0 ;;
  *) echo unexpected docker exec "$cmd" >&2; exit 1 ;;
esac
"""


class SogouImeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "state"
        self.bin_dir = self.tmp / "bin"
        self.apk_dir = self.tmp / "apks"
        self.state.mkdir()
        self.bin_dir.mkdir()
        docker = self.bin_dir / "docker"
        docker.write_text(FAKE_DOCKER, encoding="utf-8")
        docker.chmod(0o755)
        (self.state / "enabled").write_text(
            LATIN_ID + "\n" + HELPER_ID + "\n" + SOGOU_ID + "\n", encoding="utf-8")
        (self.state / "default").write_text(HELPER_ID + "\n", encoding="utf-8")

    def seed_apk(self):
        self.apk_dir.mkdir(exist_ok=True)
        (self.apk_dir / "sogou.apk").write_bytes(b"offline-test-apk")

    def run_ensure(self, tries=1, wait=0):
        script = "\n".join(
            [
                "set -euo pipefail",
                "C=wx1",
                "export FAKE=" + shlex.quote(str(self.state)),
                "export PATH=" + shlex.quote(str(self.bin_dir)) + ':"$PATH"',
                "G98_APK_DIR=" + shlex.quote(str(self.apk_dir)),
                "G98_SOGOU_IME_ENABLE_TRIES=" + shlex.quote(str(tries)),
                "G98_SOGOU_IME_ENABLE_WAIT=" + shlex.quote(str(wait)),
                "cp_file() { printf 'cp %s %s\\n' \"$1\" \"$2\" >> \"$FAKE/cp.log\"; }",
                "ensure_sogou_ime() {" + body("ensure_sogou_ime") + "\n}",
                "ensure_sogou_ime",
            ]
        )
        env = os.environ.copy()
        env.pop("G98_SOGOU_APK", None)
        return sp.run(["bash", "-c", script], text=True, capture_output=True, env=env)

    def enabled(self):
        return (self.state / "enabled").read_text(encoding="utf-8").splitlines()

    def test_installs_enables_and_selects_sogou_default(self):
        self.seed_apk()
        result = self.run_ensure()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.state / "installed").exists())
        self.assertIn(SOGOU_ID, self.enabled())
        self.assertEqual((self.state / "default").read_text(encoding="utf-8").strip(), SOGOU_ID)
        self.assertIn(SOGOU_ID, (self.state / "set.calls").read_text(encoding="utf-8"))
        self.assertIn(SOGOU_ID, (self.state / "enable.log").read_text(encoding="utf-8"))
        cp_log = (self.state / "cp.log").read_text(encoding="utf-8")
        self.assertIn(str(self.apk_dir / "sogou.apk"), cp_log)
        self.assertIn("/data/local/tmp/sogou.apk", cp_log)
        # Second start must not reinstall the already-present package.
        (self.state / "docker.log").write_text("", encoding="utf-8")
        result = self.run_ensure()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.state / "docker.log").read_text(encoding="utf-8")
        self.assertNotIn("pm install", log)
        self.assertIn("ime enable " + SOGOU_ID, log)
        self.assertIn("ime set " + SOGOU_ID, log)
        self.assertEqual(self.enabled().count(SOGOU_ID), 1)

    def test_already_installed_without_apk_only_enables(self):
        (self.state / "installed").touch()
        result = self.run_ensure()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(SOGOU_ID, self.enabled())
        self.assertIn(SOGOU_ID, (self.state / "enable.log").read_text(encoding="utf-8"))
        self.assertEqual((self.state / "default").read_text(encoding="utf-8").strip(), SOGOU_ID)
        self.assertFalse((self.state / "cp.log").exists())
        self.assertNotIn("pm install", (self.state / "docker.log").read_text(encoding="utf-8"))

    def test_missing_apk_fails_without_enabling(self):
        result = self.run_ensure()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing Sogou IME APK", result.stderr)
        self.assertFalse((self.state / "enable.log").exists())

    def test_install_failures_abort_before_enable(self):
        self.seed_apk()
        for mode in ("nonzero", "zero"):
            with self.subTest(mode=mode):
                (self.state / "install_mode").write_text(mode, encoding="utf-8")
                (self.state / "installed").unlink(missing_ok=True)
                result = self.run_ensure()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Sogou IME install", result.stderr)
                self.assertFalse((self.state / "installed").exists())
                self.assertFalse((self.state / "enable.log").exists())

    def test_enable_command_failure_is_reported(self):
        (self.state / "installed").touch()
        (self.state / "enable_nonzero").touch()
        result = self.run_ensure()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Sogou IME enable failed", result.stderr)

    def test_enable_retries_until_newly_installed_ime_is_registered(self):
        self.seed_apk()
        (self.state / "enable_flaky_once").touch()
        result = self.run_ensure(tries=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(SOGOU_ID, self.enabled())
        calls = (self.state / "enable.calls").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], SOGOU_ID)
        self.assertEqual(calls[1], SOGOU_ID)

    def test_enable_success_without_enabled_list_entry_is_rejected(self):
        (self.state / "installed").touch()
        (self.state / "enabled").write_text(
            LATIN_ID + "\n" + HELPER_ID + "\n", encoding="utf-8")
        (self.state / "enable_noop").touch()
        result = self.run_ensure()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing from enabled list", result.stderr)

    def test_selection_failure_is_reported(self):
        (self.state / "installed").touch()
        (self.state / "set_nonzero").touch()
        result = self.run_ensure()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Sogou IME selection failed", result.stderr)
        self.assertNotEqual((self.state / "default").read_text(encoding="utf-8").strip(), SOGOU_ID)

    def test_selection_success_without_readback_change_is_rejected(self):
        (self.state / "installed").touch()
        (self.state / "set_noop").touch()
        result = self.run_ensure()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Sogou IME selection did not stick", result.stderr)
        self.assertNotEqual((self.state / "default").read_text(encoding="utf-8").strip(), SOGOU_ID)

    def test_launch_no_longer_overwrites_default_after_selection(self):
        self.assertIn("\nensure_sogou_ime\n", LAUNCH)
        self.assertNotIn("settings put secure default_input_method", LAUNCH)
        self.assertIn('local pkg=com.sohu.inputmethod.sogou', body("ensure_sogou_ime"))
        self.assertIn('local ime_id="$pkg/.SogouIME"', body("ensure_sogou_ime"))
        self.assertIn("/root/apk/sogou.apk", body("ensure_sogou_ime"))


if __name__ == "__main__":
    unittest.main()
