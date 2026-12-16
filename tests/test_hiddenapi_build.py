#!/usr/bin/env python3
"""Static contract for the non-production hidden-API image builder."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class HiddenApiBuilderTests(unittest.TestCase):
    def test_builder_is_offline_and_never_retargets_the_source_tag(self):
        text = (ROOT / "build" / "build_hiddenapi_enforced.sh").read_text()
        self.assertIn("docker create", text)
        self.assertIn("docker cp", text)
        self.assertIn('hiddenapi_enforce.py" --root', text)
        self.assertIn('TARGET must differ from BASE', text)
        self.assertNotIn("docker run", text)
        self.assertNotIn("--entrypoint /init", text)
        self.assertIn("docker rm -f", text)


if __name__ == "__main__":
    unittest.main()
