"""Integrity checks for the uinput-only wx-touchd patch artifact."""
import hashlib
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "host" / "uinput-bridge"
PATCH = BRIDGE / "wx-touchd-uinput-only.patch"
MANIFEST = BRIDGE / "wx-touchd-uinput-only.manifest.json"
PRODUCTION_COMMAND = (
    '                 self.name, "sh", "-c", '
    '"app_process /data/local/tmp inputd.InputDaemon",'
)


class WxTouchdPatchTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.lines = PATCH.read_text(encoding="utf-8").splitlines()

    def test_manifest_hashes_match_current_artifacts(self):
        patch_hash = hashlib.sha256(PATCH.read_bytes()).hexdigest()
        repo_hash = hashlib.sha256(
            (ROOT / "build" / "wx-touchd.py").read_bytes()
        ).hexdigest()
        self.assertEqual(patch_hash, self.manifest["patch"]["sha256"])
        self.assertEqual(
            repo_hash, self.manifest["repo_wx_touchd_reference"]["sha256"]
        )

    def test_patch_has_uinput_hunks_and_keeps_inputd_launch(self):
        hunks = [line for line in self.lines if line.startswith("@@")]
        changed = [
            line
            for line in self.lines
            if line.startswith(("+", "-"))
            and not line.startswith(("+++", "---"))
        ]
        joined = "\n".join(changed)
        self.assertEqual(len(hunks), 12)
        self.assertEqual(len(hunks), self.manifest["patch"]["hunks"])
        self.assertNotIn("mtk-console", joined)
        self.assertNotIn('"sh", "-c", "app_process', joined)
        self.assertIn(PRODUCTION_COMMAND, self.lines)
        self.assertIn("--backend", joined)
        self.assertIn("--clipboard-helper", joined)
        self.assertIn("--ready-file", joined)
        self.assertIn("--uinput-device-suffix", joined)
        self.assertIn("DEFAULT_UINPUT_DEVICE_SUFFIX", joined)

    def test_manifest_records_candidate_not_applied(self):
        self.assertFalse(self.manifest["applied_to_production"])
        self.assertEqual(
            self.manifest["excluded_repo_changes"]["hunks_affected"], 1
        )
        self.assertEqual(
            self.manifest["apply_check"]["result"], "applied cleanly"
        )
        self.assertEqual(
            self.manifest["patched_candidate_wx_touchd"]["py_compile"], "passed"
        )
        self.assertIn(
            "app_process", self.manifest["excluded_repo_changes"]["summary"][0]
        )


if __name__ == "__main__":
    unittest.main()
