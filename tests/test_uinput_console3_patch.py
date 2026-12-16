"""Integrity checks for the reviewed uinput-only console3 patch artifact."""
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

    def test_patch_has_only_uinput_hunks(self):
        lines = PATCH.read_text(encoding="utf-8").splitlines()
        hunks = [line for line in lines if line.startswith("@@")]
        added = [
            line[1:]
            for line in lines
            if line.startswith("+") and not line.startswith("+++")
        ]
        joined = "\n".join(added)
        self.assertEqual(len(hunks), 8)
        self.assertEqual(len(hunks), self.manifest["patch"]["hunks"])
        self.assertNotIn("hwsim", joined.lower())
        self.assertNotIn("verify_wifi_phy", joined)
        self.assertIn("G98_TOUCH_BACKEND", joined)
        self.assertIn("G98_TOUCH_CLIPBOARD_HELPER", joined)
        self.assertIn("def touch_backend_for(name):", joined)
        self.assertIn("def _uinput_touch():", joined)

    def test_manifest_records_candidate_not_applied(self):
        self.assertFalse(self.manifest["applied_to_production"])
        self.assertEqual(self.manifest["excluded_repo_changes"]["hunks"], 3)
        self.assertEqual(
            self.manifest["apply_check"]["result"], "applied cleanly"
        )
        self.assertEqual(
            self.manifest["patched_candidate_console3"]["py_compile"], "passed"
        )


if __name__ == "__main__":
    unittest.main()
