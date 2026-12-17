"""Integrity checks for the reviewed uinput + rotation console3 patch artifact."""
import hashlib
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "host" / "uinput-bridge"
PATCH = BRIDGE / "console3-uinput-only.patch"
MANIFEST = BRIDGE / "console3-uinput-only.manifest.json"


class Console3PatchTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_manifest_hashes_match_current_artifacts(self):
        patch_hash = hashlib.sha256(PATCH.read_bytes()).hexdigest()
        repo_hash = hashlib.sha256(
            (ROOT / "host" / "console3.board.py").read_bytes()
        ).hexdigest()
        self.assertEqual(patch_hash, self.manifest["patch"]["sha256"])
        self.assertEqual(
            repo_hash, self.manifest["repo_console3_reference"]["sha256"]
        )

    def test_patch_has_uinput_and_rotation_hunks(self):
        lines = PATCH.read_text(encoding="utf-8").splitlines()
        hunks = [line for line in lines if line.startswith("@@")]
        added = [
            line[1:]
            for line in lines
            if line.startswith("+") and not line.startswith("+++")
        ]
        joined = "\n".join(added)
        self.assertEqual(len(hunks), 13)
        self.assertEqual(len(hunks), self.manifest["patch"]["hunks"])
        self.assertNotIn("hwsim", joined.lower())
        self.assertNotIn("verify_wifi_phy", joined)
        self.assertIn("G98_TOUCH_BACKEND", joined)
        self.assertIn("G98_TOUCH_CLIPBOARD_HELPER", joined)
        self.assertIn("def touch_backend_for(name):", joined)
        self.assertIn("def _uinput_touch():", joined)
        self.assertIn("def touch_display_rotation(name, ttl=0.25):", joined)
        self.assertIn("mCurrentRotation=ROTATION_", joined)
        self.assertIn("from touch_backend import touch_point", joined)
        self.assertIn("rot = touch_display_rotation(", joined)

    def test_manifest_records_applied_candidate(self):
        self.assertTrue(self.manifest["applied_to_production"])
        self.assertEqual(
            self.manifest["applied_at"], "2026-12-17T13:13:48+08:00"
        )
        self.assertEqual(
            self.manifest["applied_instances"],
            ["wx1", "wx2", "wx3", "wx4", "wx5"],
        )
        self.assertEqual(
            self.manifest["patched_candidate_console3"]["sha256"],
            "213be0ee1d2436bfe28e414c80f982924924d49e6acd44389e9d9dd03b3731cb",
        )
        self.assertEqual(self.manifest["excluded_repo_changes"]["hunks"], 3)
        self.assertEqual(
            self.manifest["apply_check"]["result"], "applied cleanly"
        )
        self.assertEqual(
            self.manifest["apply_check"]["resulting_sha256"],
            self.manifest["patched_candidate_console3"]["sha256"],
        )
        self.assertEqual(
            self.manifest["patched_candidate_console3"]["py_compile"], "passed"
        )


if __name__ == "__main__":
    unittest.main()
